#!/usr/bin/env python3
# ARMED: build candidate universe = results (outcomes) + pre-match odds.
# Joins via data/match_links.jsonl (hash matchkey -> slug match_id).
# Writes data/armed_universe.jsonl. Idempotent: full rewrite, stable output.
#
# v2 (2026-12-22, по триажу ревью):
#   D5 FIX: тики сравниваются как распарсенные datetime, а не строки.
#   Раньше сравнение было лексикографическим: "2026-12-22T10:00:00Z" vs
#   "2026-12-22 10:00:00" дали бы неверный порядок. Теперь ISO-строки
#   парсятся; нераспознанный ts считается самым старым (datetime.min)
#   со счётчиком n_ts_bad. Разрешение ничьих (равные тики) сохранено:
#   побеждает запись позже по файлу, как и раньше.
#   D11 FIX: load_jsonl считает пропущенные строки (пустые/битый JSON)
#   и печатает счётчик — молчаливой потери данных больше нет.
#   Формат вывода не менялся: armed_universe.jsonl остаётся стабильным.
import json
import os
from datetime import datetime, timezone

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

_NUM_RE = None  # числовые ts не встречаются в odds_log; ISO — основной путь


def parse_ts(v):
    """v2 (D5): строковый/числовой ts -> aware datetime UTC; None, если
    распознать не удалось."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            a = abs(float(v))
            if a >= 1e18:
                return datetime.fromtimestamp(float(v) / 1e9, tz=timezone.utc)
            if a >= 1e14:
                return datetime.fromtimestamp(float(v) / 1e6, tz=timezone.utc)
            if a >= 1e11:
                return datetime.fromtimestamp(float(v) / 1e3, tz=timezone.utc)
            return datetime.fromtimestamp(float(v), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(v).strip()
    s = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_jsonl(path):
    """v2 (D11): счётчик пропусков печатается, если >0."""
    recs = []
    n_skip = 0
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    n_skip += 1
                    continue
                try:
                    recs.append(json.loads(line))
                except json.JSONDecodeError:
                    n_skip += 1
    if n_skip:
        print(f"ARMED-SKIP {path}: skipped={n_skip}")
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
    """Build slug_or_hash -> latest odds record. Diagnoses shape.
    v2 (D5): тики сравниваются как datetime, не как строки."""
    idx = {}
    ok = no_id = 0
    n_ts_bad = 0
    ts_formats = set()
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
            ts_raw = r.get("tick") or r.get("ts") or r.get("timestamp")
            ts_dt = parse_ts(ts_raw)
            if ts_dt is None:
                n_ts_bad += 1
            else:
                # короткая диагностика формата (первый маркер до 'T')
                ts_formats.add("ISO-T" if "T" in str(ts_raw or "")
                               else "other")
            if ts_dt is None:
                ts_dt = datetime.min.replace(tzinfo=timezone.utc)
            cur = idx.get(h)
            if cur is None or ts_dt >= cur[0]:   # ничья: позже по файлу, как v1
                idx[h] = (ts_dt, r)
    print(f"ARMED-ODDS: records_ok={ok} records_no_id={no_id} "
          f"ts_unparseable={n_ts_bad}")
    if len(ts_formats) > 1:
        print(f"ARMED-WARN ts-formats={sorted(ts_formats)} — в данных "
              f"несколько форматов тика, D5-фикс обрабатывает их корректно")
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
