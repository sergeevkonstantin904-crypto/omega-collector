#!/usr/bin/env python3
"""odds_collect.py — cron 4B: сбор кэфов в data/odds_log.jsonl.

Источники первой итерации (без ключей, graceful-фейл):
  - ESPN scoreboard JSON (тот же URL/headers, что в run_collect.py):
    кэфы из competitions[].odds; если нет — odds_absent в heartbeat.
  - Kalshi public API (флаг ENABLE_KALSHI, default true).
  - Polymarket Gamma (флаг ENABLE_POLYMARKET, default true).
Любая ошибка fetch/разбора -> odds_absent по каждой дате окна, прогон
не падает; ошибки источника дублируются в health_odds.jsonl через
_health_once (стиль run_collect.py, локальная копия с count).

Диагностика ESPN (K3.5 4B-fix): после успешного fetch печатается
per-date "ESPN {date}: events={n}, with_odds={k}, absent={m}"; при
events=0 — "odds_absent (no events)"; по каждому матчу без кэфов —
"ESPN {date} {home} vs {away}: odds_absent (no odds field)";
в конце — разложение absent по источникам (ESPN/Kalshi/Polymarket),
чтобы сумма в SUMMARY сходилась.

Пишет:
  data/odds_log.jsonl        (SHA-цепочка, resolution_seconds=300)
  data/heartbeat.jsonl       (append, без цепочки)
  data/raw/YYYY-MM-DD.jsonl.gz (multi-member gzip append, сырые ответы)
  data/health_odds.jsonl     (журнал odds-контура, НЕ data/health.jsonl —
                              отдельный, чтобы не было гонки с collect)
Окно дат — по data/schedule.jsonl (уникальные даты kickoff).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List, Optional

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from core import odds as odds_mod  # noqa: E402
from core import schema  # noqa: E402
from core import health as health_mod  # noqa: E402
from core import match_links  # noqa: E402

DATA_DIR = os.path.join(BASE, "data")
ODDS_PATH = os.path.join(DATA_DIR, "odds_log.jsonl")
HEARTBEAT_PATH = os.path.join(DATA_DIR, "heartbeat.jsonl")
HEALTH_PATH = os.path.join(DATA_DIR, "health_odds.jsonl")
SCHEDULE_PATH = os.path.join(DATA_DIR, "schedule.jsonl")
RAW_DIR = os.path.join(DATA_DIR, "raw")

ESPN_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                     "basketball/nba/scoreboard?dates={date}")
KALSHI_URL = "https://api.elections.kalshi.com/trade-api/v2/markets"
POLYMARKET_URL = "https://gamma-api.polymarket.com/markets"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json,*/*;q=0.8",
    "Connection": "close",
}

ENABLE_KALSHI = os.environ.get("ENABLE_KALSHI", "1") not in ("0", "false", "False", "")
ENABLE_POLYMARKET = os.environ.get("ENABLE_POLYMARKET", "1") not in ("0", "false", "False", "")


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _health_once(path: str, entry: Dict) -> None:
    """Копия поведения _health_once из run_collect.py (fix5b): повтор
    тройки (event, parser, detail) -> count += 1, atomic replace."""
    key = (entry.get("event"), entry.get("parser"), entry.get("detail"))
    lines = []
    found = False
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                s = line.rstrip("\n")
                if not s.strip():
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    lines.append((s, None))
                    continue
                if not found and (obj.get("event"), obj.get("parser"),
                                  obj.get("detail")) == key:
                    obj["count"] = int(obj.get("count", 1)) + 1
                    found = True
                lines.append((None, obj))
    except FileNotFoundError:
        lines = []
    if found:
        tmp = path + ".tmp." + str(os.getpid())
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            for raw, obj in lines:
                if obj is not None:
                    fh.write(json.dumps(obj, ensure_ascii=False,
                                        sort_keys=True) + "\n")
                else:
                    fh.write(raw + "\n")
        os.replace(tmp, path)
        return
    e = dict(entry)
    e["count"] = 1
    health_mod.append(path, e)


def _fetch(url: str):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _schedule_dates() -> List[str]:
    """Уникальные даты kickoff из schedule.jsonl -> ['YYYY-MM-DD', ...]."""
    rows = schema.load(SCHEDULE_PATH) if os.path.exists(SCHEDULE_PATH) else []
    dates = set()
    for r in rows:
        d = odds_mod._date_iso(r.get("kickoff") or "")
        if d:
            dates.add(d)
    return sorted(dates)


def _schedule_rows_by_date() -> Dict[str, List[Dict]]:
    rows = schema.load(SCHEDULE_PATH) if os.path.exists(SCHEDULE_PATH) else []
    out: Dict[str, List[Dict]] = {}
    for r in rows:
        d = odds_mod._date_iso(r.get("kickoff") or "")
        if d:
            out.setdefault(d, []).append(r)
    return out


def _write_raw(ts: str, source: str, url: str, status, body, day: str) -> None:
    path = os.path.join(RAW_DIR, day + ".jsonl.gz")
    odds_mod.append_raw(path, odds_mod.raw_line(ts, source, url, status, body))


def _extract_espn_odds(body, date: str, sched_rows: List[Dict],
                       ts: str, stats: Dict) -> Dict:
    """Из ESPN scoreboard JSON -> строки odds_log (moneyline -> decimal).

    Сырой ответ уже в raw. Кэфы: competitions[].odds[].homeTeamOdds/
    awayTeamOdds (moneyline, американский). Нет moneyline -> odds_absent.
    Возвращает per-date диагностику {'events','with_odds','absent'} и
    печатает её (требование ТЗ: per-source odds_absent по каждой дате с
    обоснованием, а не догадкой auditor'а).
    """
    diag = {"events": 0, "with_odds": 0, "absent": 0}
    try:
        data = json.loads(body)
    except ValueError:
        diag["absent"] = len(sched_rows) or 1
        stats["odds_absent"] += diag["absent"]
        print("ESPN {0}: odds_absent (bad json, scheduled={1})".format(
            date, len(sched_rows)))
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "odds_espn",
                                   "detail": "parse: bad json {0}".format(date)})
        return diag
    events = data.get("events") or []
    diag["events"] = len(events)
    if not events:
        diag["absent"] = len(sched_rows) or 1
        stats["odds_absent"] += diag["absent"]
        print("ESPN {0}: odds_absent (no events, scheduled={1})".format(
            date, len(sched_rows)))
        return diag
    for ev in events:
        comps = ev.get("competitions") or []
        if not comps:
            continue
        comp = comps[0]
        competitors = comp.get("competitors") or []
        home = next((c for c in competitors
                     if c.get("homeAway") == "home"), None)
        away = next((c for c in competitors
                     if c.get("homeAway") == "away"), None)
        if not home or not away:
            continue
        home_name = ((home.get("team") or {}).get("displayName") or
                     home.get("team", {}).get("name") or "")
        away_name = ((away.get("team") or {}).get("displayName") or
                     away.get("team", {}).get("name") or "")
        kickoff = comp.get("date") or ev.get("date") or ""
        league = "NBA"
        mk = odds_mod.match_key(league, kickoff, home_name, away_name)
        mid = _find_match_id(sched_rows, home_name, away_name, kickoff)
        if mid:
            print("MATCHKEY {0} <-> {1}".format(mk, mid))
        odds_list = comp.get("odds") or []
        if not odds_list:
            diag["absent"] += 1
            stats["odds_absent"] += 1
            print("ESPN {0} {1} vs {2}: odds_absent (no odds field)".format(
                date, home_name, away_name))
            continue
        o = odds_list[0]
        home_ml = ((o.get("homeTeamOdds") or {}).get("moneyLine"))
        away_ml = ((o.get("awayTeamOdds") or {}).get("moneyLine"))
        if home_ml is None or away_ml is None:
            # только spread/total без moneyline -> h2h не найден
            diag["absent"] += 1
            stats["odds_absent"] += 1
            print("ESPN {0} {1} vs {2}: odds_absent (no moneyline, "
                  "odds fields: {3})".format(
                      date, home_name, away_name,
                      sorted(k for k in o.keys() if k != "odds")))
            continue
        h_dec = odds_mod.american_to_decimal(home_ml)
        a_dec = odds_mod.american_to_decimal(away_ml)
        if h_dec is None or a_dec is None:
            diag["absent"] += 1
            stats["odds_absent"] += 1
            print("ESPN {0} {1} vs {2}: odds_absent (bad moneyline "
                  "{3}/{4})".format(date, home_name, away_name,
                                    home_ml, away_ml))
            continue
        diag["with_odds"] += 1
        for side, val in (("home", h_dec), ("away", a_dec)):
            row = {
                "match_key": mk,
                "ts": ts,
                "source": "espn",
                "source_feed_id": ESPN_URL_TEMPLATE.format(date=date.replace("-", "")),
                "market": "h2h",
                "odds": val,
                "side": side,
                "market_status": "open",
                "betDelay": None,
                "suspendReason": None,
                "price_class": "observed",
                "field_source": "api",
                "schema_version": odds_mod.SCHEMA_VERSION,
                "resolution_seconds": odds_mod.RESOLUTION_SECONDS,
            }
            odds_mod.append_odds(ODDS_PATH, row)
            stats["odds_rows"] += 1
        stats["sources_ok"] += 1
    print("ESPN {0}: events={1}, with_odds={2}, absent={3}".format(
        date, diag["events"], diag["with_odds"], diag["absent"]))
    return diag


def _find_match_id(sched_rows: List[Dict], home: str, away: str,
                   kickoff: str) -> Optional[str]:
    for r in sched_rows:
        if (r.get("home") == home and r.get("away") == away):
            return r.get("match_id")
    return None


def _kalshi_once(date: str, ts: str, stats: Dict) -> None:
    if not ENABLE_KALSHI:
        print("KALSHI {0}: disabled".format(date))
        return
    url = KALSHI_URL + "?series_ticker=KXNBA&status=open&limit=200"
    try:
        status, body = _fetch(url)
    except Exception as exc:
        stats["odds_absent"] += 1
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "odds_kalshi",
                                   "detail": "fetch {0}: {1!r}".format(
                                       date, exc)[:300]})
        print("KALSHI {0}: fetch-failed {1!r}".format(date, exc))
        return
    _write_raw(ts, "kalshi", url, status, body, date)
    try:
        data = json.loads(body)
        markets = data.get("markets") or []
    except ValueError:
        markets = []
    if not markets:
        stats["odds_absent"] += 1
        print("KALSHI {0}: odds_absent (markets=0)".format(date))
        return
    # TODO(0.7): сопоставление рынков Kalshi с match_key — отдельная
    # итерация; в этой итерации только фиксация наличия рынка.
    stats["odds_absent"] += 1
    print("KALSHI {0}: markets={1} (mapping pending, odds_absent)".format(
        date, len(markets)))


def _polymarket_once(date: str, ts: str, stats: Dict) -> None:
    if not ENABLE_POLYMARKET:
        print("POLYMARKET {0}: disabled".format(date))
        return
    url = POLYMARKET_URL + "?closed=false&limit=200"
    try:
        status, body = _fetch(url)
    except Exception as exc:
        stats["odds_absent"] += 1
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "odds_polymarket",
                                   "detail": "fetch {0}: {1!r}".format(
                                       date, exc)[:300]})
        print("POLYMARKET {0}: fetch-failed {1!r}".format(date, exc))
        return
    _write_raw(ts, "polymarket", url, status, body, date)
    try:
        data = json.loads(body)
        markets = data if isinstance(data, list) else (data.get("markets") or [])
    except ValueError:
        markets = []
    if not markets:
        stats["odds_absent"] += 1
        print("POLYMARKET {0}: odds_absent (markets=0)".format(date))
        return
    stats["odds_absent"] += 1
    print("POLYMARKET {0}: markets={1} (mapping pending, odds_absent)".format(
        date, len(markets)))


def run_once() -> Dict:
    t0 = time.time()
    ts = utcnow()
    tick = ts
    stats = {"odds_rows": 0, "odds_absent": 0, "sources_ok": 0,
             "sources_total": 3}
    breakdown = {"espn": 0, "kalshi": 0, "polymarket": 0}
    dates = _schedule_dates()
    by_date = _schedule_rows_by_date()
    matches_observed = sum(len(v) for v in by_date.values())
    if not dates:
        print("ODDS: no schedule dates")
    for date in dates:
        url = ESPN_URL_TEMPLATE.format(date=date.replace("-", ""))
        sched_rows = by_date.get(date, [])
        absent_before = stats["odds_absent"]
        try:
            status, body = _fetch(url)
        except Exception as exc:
            n_absent = len(sched_rows) or 1
            stats["odds_absent"] += n_absent
            breakdown["espn"] += n_absent
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": "odds_espn",
                                       "detail": "fetch {0}: {1!r}".format(
                                           date, exc)[:300]})
            print("ESPN {0}: odds_absent (fetch-failed {1!r}, scheduled={2})".format(
                date, exc, len(sched_rows)))
            _kalshi_once(date, ts, stats)
            _polymarket_once(date, ts, stats)
            continue
        _write_raw(ts, "espn", url, status, body, date)
        _extract_espn_odds(body, date, sched_rows, ts, stats)
        breakdown["espn"] += stats["odds_absent"] - absent_before
        before2 = stats["odds_absent"]
        _kalshi_once(date, ts, stats)
        breakdown["kalshi"] += stats["odds_absent"] - before2
        before3 = stats["odds_absent"]
        _polymarket_once(date, ts, stats)
        breakdown["polymarket"] += stats["odds_absent"] - before3
    cycle_ms = int((time.time() - t0) * 1000)
    hb = odds_mod.heartbeat_row(
        tick=tick, ts=ts, matches_observed=matches_observed,
        sources_ok=stats["sources_ok"], sources_total=stats["sources_total"],
        clock_sanity_violations=0, cycle_duration_ms=cycle_ms)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(HEARTBEAT_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(hb, ensure_ascii=False, sort_keys=True) + "\n")
    stale = odds_mod.heartbeat_stale(HEARTBEAT_PATH)
    if stale:
        # HR-STALE — предупреждение, не падение (лимит Actions и т.п.):
        # печать в лог + health-запись, exit 0.
        print(stale)
        age_h = _hb_age_hours(HEARTBEAT_PATH)
        _health_once(HEALTH_PATH, {"event": "heartbeat_stale",
                                   "parser": "odds",
                                   "detail": "age {0:.1f}h".format(age_h)})
    res = dict(stats)
    res["cycle_duration_ms"] = cycle_ms
    res["breakdown"] = breakdown
    res["summary"] = ("ODDS tick={0} matches={1} rows={2} absent={3} "
                      "sources_ok={4}/{5} absent_by_source=espn:{6}/"
                      "kalshi:{7}/polymarket:{8}").format(
        tick, matches_observed, stats["odds_rows"],
        stats["odds_absent"], stats["sources_ok"],
        stats["sources_total"], breakdown["espn"], breakdown["kalshi"],
        breakdown["polymarket"])
    print(res["summary"])
    return res


def _hb_age_hours(path: str) -> float:
    rows = odds_mod.load_heartbeat(path)
    if not rows:
        return 0.0
    try:
        dt = datetime.fromisoformat(
            (rows[-1].get("ts") or "").replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0


def main(argv=None) -> int:
    os.makedirs(DATA_DIR, exist_ok=True)
    run_once()
    return 0


if __name__ == "__main__":
    sys.exit(main())
