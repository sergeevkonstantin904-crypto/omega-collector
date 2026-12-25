#!/usr/bin/env python3
# ARMED: build candidate universe = results (outcomes) + pre-match odds.
# Joins via data/match_links.jsonl (hash matchkey -> slug match_id).
# Writes data/armed_universe.jsonl. Idempotent: full rewrite, stable output.
#
# v2 (2026-12-22): D5 parsed-timestamp comparison; D11 skip counters.
# v2.1 (2026-12-22): N3 — мёртвая _NUM_RE=None убрана; числовая строка
#   ts ("1700000000") теперь парсится как epoch (консистентно с
#   closing_line v4); счётчик ts_unparseable сохранён.
# v2.2 (2026-12-22): JOIN-FIX — хеш->слаг резолвится также из
#   data/schedule.jsonl (match_links покрывал только окно текущего
#   прогона, исторические матчи 10-21.12 остались без линков).
# v2.2.1 (2026-12-22): FIX — load_links возвращает кортеж из 4 значений;
#   диагностика ARMED-DEBUG sched sample.
# v2.3 (2026-12-22): SCHED-HASH — строки schedule.jsonl НЕ содержат
#   match_key; хеш вычисляется на месте через
#   core.odds.match_key_from_schedule_row(r).
# v2.4 (2026-12-22): BACKFILL-JOIN — data/backfill_odds.jsonl добавлен
# v3 (2026-12-25): side-aware join — обе стороны (home/away), open/close по ts тиков,
#   pre-match фильтр ts<=kickoff, счётчики joined_full / post_kickoff_dropped.
#   в ODDS_FILES. Причина: бэкфилл ESPN summary написал 372 тика
#   (93 матча x 2 стороны x open/close) в отдельный файл, но armed
#   его не читал — ARMED-JOIN остался 10 вместо ~93. closing_line
#   файл уже подхватывал (глоб data/*odds*.jsonl), armed — нет.
import json
import os
import re
import sys
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

try:
    from core import odds as odds_mod  # noqa: E402
except Exception as _exc:  # pragma: no cover
    odds_mod = None
    print(f"ARMED-ERROR: core.odds import failed: {_exc!r} — "
          f"sched-hash fallback недоступен")

RESULT_FILES = [
    ("epl", "data/results_epl.jsonl"),
    ("esp", "data/results_esp.jsonl"),
    ("ita", "data/results_ita.jsonl"),
    ("ger", "data/results_ger.jsonl"),
    ("fra", "data/results_fra.jsonl"),
    ("nba", "data/results_nba.jsonl"),
]
# v2.4: + backfill_odds.jsonl (исторические ESPN open/close, 10-21.12)
ODDS_FILES = ["data/records.jsonl", "data/odds_log.jsonl",
              "data/backfill_odds.jsonl"]
LINKS_FILE = "data/match_links.jsonl"
SCHED_FILE = "data/schedule.jsonl"
OUT = "data/armed_universe.jsonl"
HEX40 = set("0123456789abcdef")

_NUM_RE = re.compile(r"-?\d+(\.\d+)?")


def _ts_from_epoch(v):
    """v2.1 (N3): секунды/мс/мкс/нс; отрицательные -> None."""
    if v < 0:
        return None
    try:
        a = abs(v)
        if a >= 1e18:
            return datetime.fromtimestamp(v / 1e9, tz=timezone.utc)
        if a >= 1e14:
            return datetime.fromtimestamp(v / 1e6, tz=timezone.utc)
        if a >= 1e11:
            return datetime.fromtimestamp(v / 1e3, tz=timezone.utc)
        return datetime.fromtimestamp(v, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def parse_ts(v):
    """v2 (D5): строковый/числовой ts -> aware datetime UTC.
    v2.1 (N3): числовая строка трактуется как epoch."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return _ts_from_epoch(float(v))
    s = str(v).strip()
    if _NUM_RE.fullmatch(s):
        return _ts_from_epoch(float(s))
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


def _sched_row_hash(r):
    """v2.3: match_key строки расписания, вычисленный той же функцией,
    которой odds_collect вычислял хеш при записи кэфов."""
    if odds_mod is None:
        return None
    try:
        h = odds_mod.match_key_from_schedule_row(r)
    except Exception as exc:
        print(f"ARMED-ERROR: match_key_from_schedule_row failed: {exc!r}")
        return None
    if isinstance(h, str) and len(h) == 40 and all(c in HEX40 for c in h):
        return h
    return None


def load_links():
    """Build hash -> slug mapping.

    v2.2: источник 1 — match_links.jsonl; источник 2 — schedule.jsonl,
    ДОПОЛНЯЕТ недостающие (match_links приоритетен).
    v2.3: для строк schedule без match_key хеш вычисляется через
    core.odds.match_key_from_schedule_row.
    Возвращает (links, n_from_links, n_from_sched, n_sched_no_key).
    """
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
    n_from_links = len(links)
    print(f"ARMED-LINKS: records={n} mapped={n_from_links}")
    if n > 0 and len(links) == 0 and sample:
        print(f"ARMED-DEBUG links sample: {sample}")

    n_from_sched = 0
    n_sched_no_key = 0
    if os.path.exists(SCHED_FILE):
        sched_rows = load_jsonl(SCHED_FILE)
        for r in sched_rows:
            if not isinstance(r, dict):
                continue
            h = find_hash_key(r)
            if h is None:
                h = _sched_row_hash(r)  # v2.3
            s = find_slug(r)
            if not h:
                n_sched_no_key += 1
                continue
            if h not in links and s:
                links[h] = s
                n_from_sched += 1
        print(f"ARMED-SCHED-MAP: added_from_schedule={n_from_sched} "
              f"no_key_rows={n_sched_no_key} total_sched={len(sched_rows)}")
        if n_from_sched == 0 and sched_rows and odds_mod is not None:
            r0 = sched_rows[0]
            h0 = _sched_row_hash(r0)
            print(f"ARMED-DEBUG sched row[0]: hash_computed={h0!r} "
                  f"slug={find_slug(r0)!r} home={r0.get('home')!r} "
                  f"kickoff={r0.get('kickoff')!r}")
    else:
        print("ARMED-SCHED-MAP: schedule.jsonl отсутствует (fallback "
              "не выполнен)")
    return (links, n_from_links, n_from_sched, n_sched_no_key)


def odds_index():
    """v3: side-aware multi-tick index: (hash, side) -> [ticks].
    v2.4: читает и backfill_odds.jsonl (BACKFILL-JOIN)."""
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
                continue
            ts_formats.add("ISO-T" if "T" in str(ts_raw or "") else "other")
            idx.setdefault((h, r.get("side") or "unknown"), []).append((ts_dt, r))
    print(f"ARMED-ODDS: records_ok={ok} records_no_id={no_id} "
          f"ts_unparseable={n_ts_bad} side_keys={len(idx)}")
    if len(ts_formats) > 1:
        print(f"ARMED-WARN ts-formats={sorted(ts_formats)} — в данных "
              f"несколько форматов тика, D5-фикс обрабатывает их корректно")
    if sample:
        print(f"ARMED-DEBUG odds record sample: {sample}")
    return idx


def _slim_tick(rec):
    return {"ts": rec.get("ts") or rec.get("tick"),
            "odds": rec.get("odds"),
            "source": rec.get("source"),
            "price_class": rec.get("price_class")}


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

    links, _n_links, _n_sched, _n_nok = load_links()
    idx = odds_index()

    # v3: side-aware — тики собираются по (slug, side); slug = links.get(h) or h
    by_slug = {}
    for (h, side), ticks in idx.items():
        slug = links.get(h) or h
        by_slug.setdefault(slug, {}).setdefault(side, []).extend(ticks)
    print(f"ARMED-LINKS: odds keys resolved to slugs={len(by_slug)} of {len(idx)}")

    joined = joined_full = 0
    joined_by_league = {}
    unmatched_nba = 0
    post_dropped = 0
    for u in universe:
        hit = by_slug.get(u["match_id"])
        if not hit:
            if u["league"] == "nba":
                unmatched_nba += 1
            continue
        ko = parse_ts(u.get("kickoff_utc"))
        odds = {}
        for side in ("home", "away"):
            ticks = hit.get(side) or []
            pre = [t for t in ticks if ko is None or t[0] <= ko]
            post_dropped += len(ticks) - len(pre)
            if not pre:
                continue
            pre.sort(key=lambda t: t[0])
            odds[side] = {"open": _slim_tick(pre[0][1]),
                          "close": _slim_tick(pre[-1][1])}
        if not odds:
            if u["league"] == "nba":
                unmatched_nba += 1
            continue
        u["odds"] = odds
        joined += 1
        if len(odds) == 2:
            joined_full += 1
        joined_by_league[u["league"]] = joined_by_league.get(u["league"], 0) + 1
    print(f"ARMED-JOIN: joined={joined}/{len(universe)} "
          f"joined_full={joined_full} "
          f"by_league={json.dumps(joined_by_league, ensure_ascii=False)} "
          f"post_kickoff_dropped={post_dropped}")
    if unmatched_nba:
        print(f"ARMED-WARN: nba_unmatched={unmatched_nba} — NBA-результаты "
              f"без кэфов (матч не был в окне сбора или odds нет)")
    if joined == 0 and idx:
        some_odds = next(iter(idx.keys()), "")
        some_uni = universe[0]["match_id"] if universe else ""
        print(f"ARMED-DEBUG odds_key_sample: {some_odds!r}")
        print(f"ARMED-DEBUG universe_id_sample: {some_uni!r}")

    with open(OUT, "w", encoding="utf-8") as f:
        for u in universe:
            f.write(json.dumps(u, ensure_ascii=False) + "\n")
    print(f"ARMED-CHECK: universe={len(universe)} joined={joined} joined_full={joined_full} "
          f"post_kickoff_dropped={post_dropped} out={OUT}")


if __name__ == "__main__":
    main()
