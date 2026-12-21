#!/usr/bin/env python3
# ARMED: build candidate universe = results (outcomes) + pre-match odds.
# Reads data/results_*.jsonl and odds snapshots in data/.
# Writes data/armed_universe.jsonl. Idempotent: full rewrite, stable output.
# Self-diagnosing: lists data stores if join fails.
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
OUT = "data/armed_universe.jsonl"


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


def find_odds_files():
    pats = ["data/odds*.jsonl", "data/odds*.jsonl.gz", "data/*odds*.jsonl",
            "data/*odds*.jsonl.gz", "data/*.jsonl"]
    found = []
    for p in pats:
        for f in sorted(glob.glob(p)):
            base = os.path.basename(f)
            if base.startswith("results_") or base.startswith("armed_"):
                continue
            if f not in found:
                found.append(f)
    return found


def odds_index(odds_files):
    """Build match_id -> latest pre-match odds snapshot. Diagnoses shape."""
    idx = {}
    shape_counts = {}
    sample_shown = 0
    for path in odds_files:
        opener = gzip.open if path.endswith(".gz") else open
        try:
            with opener(path, "rt", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(r, dict):
                        continue
                    # candidate id fields
                    mid = None
                    for k in ("match_id", "matchId", "matchkey", "match_key",
                              "key", "id"):
                        v = r.get(k)
                        if isinstance(v, str) and (
                                v.startswith(("nba-", "epl-", "esp-",
                                              "ita-", "ger-", "fra-"))
                                or len(v) >= 16):
                            mid = v
                            break
                    if mid is None:
                        shape_counts["no_id"] = shape_counts.get("no_id", 0) + 1
                        if sample_shown < 2:
                            print(f"ARMED-DEBUG odds record (no id) in {path}: "
                                  f"{json.dumps(r, ensure_ascii=False)[:220]}")
                            sample_shown += 1
                        continue
                    # timestamp preference: keep latest snapshot per id
                    ts = r.get("tick") or r.get("ts") or r.get("timestamp") or ""
                    cur = idx.get(mid)
                    if cur is None or str(ts) >= str(cur[0]):
                        idx[mid] = (str(ts), r)
                    shape_counts["ok"] = shape_counts.get("ok", 0) + 1
        except OSError as exc:
            print(f"ARMED-DEBUG cannot read {path}: {exc}")
    return idx, shape_counts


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
                "kickoff_utc7": r.get("kickoff_utc7", ""),
                "kickoff_utc": r.get("kickoff_utc", ""),
                "wk": r.get("wk", -1),
                "home": r.get("home", ""),
                "away": r.get("away", ""),
                "outcome": {"home_goals": hg, "away_goals": ag,
                            "total": (hg + ag) if hg is not None and ag is not None else None,
                            "margin": (hg - ag) if hg is not None and ag is not None else None},
                "odds": {},  # filled after join
            })
    print("ARMED-RESULTS: " + ", ".join(f"{k}={v}" for k, v in counts.items()))

    odds_files = find_odds_files()
    print(f"ARMED-ODDS: files={len(odds_files)} "
          f"names={[os.path.basename(f) for f in odds_files]}")
    joined = 0
    if odds_files:
        idx, shapes = odds_index(odds_files)
        print(f"ARMED-ODDS: records_ok={shapes.get('ok', 0)} "
              f"records_no_id={shapes.get('no_id', 0)}")
        for u in universe:
            hit = idx.get(u["match_id"])
            if hit:
                u["odds"] = hit[1]
                joined += 1
        print(f"ARMED-JOIN: joined={joined}/{len(universe)}")
        if joined == 0 and shapes.get("ok", 0) > 0:
            # show one odds id and one universe id for diagnosis
            some_odds = next(iter(idx.keys()), "")
            some_uni = universe[0]["match_id"] if universe else ""
            print(f"ARMED-DEBUG odds_id_sample: {some_odds!r}")
            print(f"ARMED-DEBUG universe_id_sample: {some_uni!r}")
    else:
        listing = sorted(os.path.basename(f) for f in glob.glob("data/*"))
        print(f"ARMED-DEBUG data/ contents: {listing}")

    with open(OUT, "w", encoding="utf-8") as f:
        for u in universe:
            f.write(json.dumps(u, ensure_ascii=False) + "\n")
    print(f"ARMED-CHECK: universe={len(universe)} joined={joined} out={OUT}")


if __name__ == "__main__":
    main()
