#!/usr/bin/env python3
# ARMED: build candidate universe = results (outcomes) + pre-match odds.
# Joins via data/match_links.jsonl (hash matchkey -> slug match_id).
# Writes data/armed_universe.jsonl. Idempotent: full rewrite, stable output.
import glob
import gzip
import json
import os

RESULT_FILES = [
    ("epl", "data/results_epl.jsonl"),
    ("esp", "data/results_esp.jsonl"),
    ("ita", "data/results_ita.jsonl"),
    ("ger", "data/results_ger.jsonl"),
    ("fra", "data/results_fra.jsonl"),
    ("nba", "data/results_nba.jsonl"),
]
ODDS_FILES = ["data/records.jsonl", "data/odds_log.jsonl"]
LINKS_FILE = "data/match_links.jsonl"
OUT = "data/armed_universe.jsonl"
HEX40 = set("0123456789abcdef")


def load_jsonl(path):
    recs = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        recs.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return recs


def find_hash_key(r):
    for k in ("matchkey", "match_key", "dedup_key", "key", "id"):
        v = r.get(k)
        if isinstance(v, str) and len(v) == 40 and all(c in HEX40 for c in v):
            return v
    return None


def find_slug(r):
    for k in ("match_id", "slug", "schedule_key", "match_slug"):
        v = r.get(k)
        if isinstance(v, str) and v:
            return v
    return None


def load_links():
    """Build hash -> slug mapping from match_links.jsonl."""
    links = {}
    n = 0
    sample = None
    if os.path.exists(LINKS_FILE):
        for r in load_jsonl(LINKS_FILE):
            if not isinstance(r, dict):
                continue
            n += 1
            h = find_hash_key(r)
            s = find_slug(r)
            if h and s:
                links[h] = s
            if sample is None:
                sample = json.dumps(r, ensure_ascii=False)[:220]
    print(f"ARMED-LINKS: records={n} mapped={len(links)}")
    if n > 0 and len(links) == 0 and sample:
        print(f"ARMED-DEBUG links sample: {sample}")
    return links


def odds_index():
    """Build slug_or_hash -> latest odds record. Diagnoses shape."""
    idx = {}
    ok = no_id = 0
    sample = None
    for path in ODDS_FILES:
        if not os.path.exists(path):
            continue
        for r in load_jsonl(path):
            if not isinstance(r, dict):
                continue
            h = find_hash_key(r)
            if h is None:
                no_id += 1
                continue
            ok += 1
            if sample is None:
                sample = json.dumps(r, ensure_ascii=False)[:220]
            ts = str(r.get("tick") or r.get("ts") or r.get("timestamp") or "")
            cur = idx.get(h)
            if cur is None or ts >= cur[0]:
                idx[h] = (ts, r)
    print(f"ARMED-ODDS: records_ok={ok} records_no_id={no_id}")
    if sample:
        print(f"ARMED-DEBUG odds record sample: {sample}")
    return idx


def main():
    universe = []
    counts = {}
    for league, path in RESULT_FILES:
        recs = load_jsonl(path)
        counts[league] = len(recs)
        for r in recs:
            hg = r.get("home_goals")
            ag = r.get("away_goals")
            universe.append({
                "match_id": r.get("match_id", ""),
                "league": league,
                "season": r.get("season", ""),
                "date": r.get("date") or (r.get("kickoff_utc") or "")[:10],
                "kickoff_utc": r.get("kickoff_utc", ""),
                "wk": r.get("wk", -1),
                "home": r.get("home", ""),
                "away": r.get("away", ""),
                "outcome": {
                    "home_goals": hg, "away_goals": ag,
                    "total": (hg + ag) if hg is not None and ag is not None else None,
                    "margin": (hg - ag) if hg is not None and ag is not None else None,
                },
                "odds": {},
            })
    print("ARMED-RESULTS: " + ", ".join(f"{k}={v}" for k, v in counts.items()))

    links = load_links()
    idx = odds_index()

    # two ways to join: direct slug key, or hash key resolved via links
    by_slug = {}
    for h, (ts, rec) in idx.items():
        slug = links.get(h)
        if slug:
            cur = by_slug.get(slug)
            if cur is None or ts >= cur[0]:
                by_slug[slug] = (ts, rec)
        else:
            cur = by_slug.get(h)
            if cur is None or ts >= cur[0]:
                by_slug[h] = (ts, rec)
    print(f"ARMED-LINKS: odds keys resolved to slugs={len(by_slug)} of {len(idx)}")

    joined = 0
    for u in universe:
        hit = by_slug.get(u["match_id"])
        if hit:
            u["odds"] = hit[1]
            joined += 1
    print(f"ARMED-JOIN: joined={joined}/{len(universe)}")
    if joined == 0 and idx:
        some_odds = next(iter(idx.keys()), "")
        some_uni = universe[0]["match_id"] if universe else ""
        print(f"ARMED-DEBUG odds_key_sample: {some_odds!r}")
        print(f"ARMED-DEBUG universe_id_sample: {some_uni!r}")

    with open(OUT, "w", encoding="utf-8") as f:
        for u in universe:
            f.write(json.dumps(u, ensure_ascii=False) + "\n")
    print(f"ARMED-CHECK: universe={len(universe)} joined={joined} out={OUT}")


if __name__ == "__main__":
    main()
