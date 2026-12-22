#!/usr/bin/env python3
"""z2_backfill_espn.py — бэкфилл ESPN open/close для исторических матчей NBA.

Зачем: результаты 10-21.12 есть (results_nba.jsonl, 93 матча), кэфов нет —
сбор odds_collect начался, когда эти игры уже прошли, и окно расписания
сдвинулось на будущее. ARMED-JOIN по ним невозможен без кэфов.

Что делает:
  1) собирает ET-даты целевого периода из results_nba.jsonl
     (UTC-kickoff D и D-1 — ESPN scoreboard датируется по ET);
  2) state-файл data/backfill_state.json: каждая ET-дата фетчится ОДИН
     раз (cron каждые 5 минут — без state это 26 фетчей на прогон);
  3) для каждого события ESPN: команды -> ALIAS_EN_RU -> norm_team ->
     строгий матч по (home, away) + дата в пределах ±1 дня от kickoff
     results; перестановка команд НЕ принимается (swap-риск);
  4) moneyline: live-структура o['moneyline'] {home/away: {close, open}}
     даёт и open, и close; fallback homeTeamOdds.moneyLine — только
     текущая цена (трактуется как close, последняя известная);
  5) записи в data/backfill_odds.jsonl через core.odds.append_odds
     (SHA-цепочка, price_class="backfill"), по два снапшота на сторону:
     open ts = kickoff, close ts = kickoff + 60с — СИНТЕТИЧЕСКИЙ ts
     (реального времени тика у бэкфилла нет; честность несёт
     price_class="backfill"). Разнос в 60с нужен, чтобы тики легли в
     один день и не слились в один tick. Если доступен только один
     ценовой уровень (close=OFF), он пишется на close_ts как последняя
     известная цена. market_status всегда "open": бэкфилл — запись
     букмекера, а не live-статус рынка;
  6) связки {match_key, match_id} дозаписываются в
     data/match_links.jsonl с дедупом — это закрывает ARMED-JOIN
     исторических матчей (armed_prepare v2.3 резолвит по links);
  7) tipoffs для бэкфилла НЕ пишутся: closing_line с tipoff обрежет
     серию до одного тика (close-окно), move станет нулевым.
     closing_line.py изменений не требует: его глоб
     data/*odds*.jsonl подхватывает backfill_odds.jsonl автоматически.

Idempotent: state + дедуп по (match_key, ts, side) в существующем файле.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from core import odds as odds_mod  # noqa: E402

RESULT_NBA = "data/results_nba.jsonl"
OUT_PATH = "data/backfill_odds.jsonl"
LINKS_PATH = "data/match_links.jsonl"
STATE_PATH = "data/backfill_state.json"

ESPN_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                     "basketball/nba/scoreboard?dates={date}")

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json,*/*;q=0.8",
    "Connection": "close",
}

# Копия ALIAS_EN_RU из odds_collect.py (единая таблица разрешена,
# вторая таблица транслита — нет; алиасы ESPN — та же таблица).
ALIAS_EN_RU = {
    "Washington Wizards": "Вашингтон",
    "Toronto Raptors": "Торонто",
    "Oklahoma City Thunder": "Оклахома",
    "Detroit Pistons": "Детройт",
    "Golden State Warriors": "Голден Стейт",
    "Dallas Mavericks": "Даллас",
    "Atlanta Hawks": "Атланта",
    "Orlando Magic": "Орландо",
    "Charlotte Hornets": "Шарлотт",
    "Cleveland Cavaliers": "Кливленд",
    "Boston Celtics": "Бостон",
    "Portland Trail Blazers": "Портленд",
    "Brooklyn Nets": "Бруклин",
    "San Antonio Spurs": "Сан-Антонио",
    "Miami Heat": "Майами",
    "Chicago Bulls": "Чикаго",
    "New York Knicks": "Нью-Йорк",
    "Utah Jazz": "Юта",
    "Philadelphia 76ers": "Филадельфия",
    "Houston Rockets": "Хьюстон",
    "Memphis Grizzlies": "Мемфис",
    "Milwaukee Bucks": "Милуоки",
    "Minnesota Timberwolves": "Миннесота",
    "New Orleans Pelicans": "Новый Орлеан",
    "Phoenix Suns": "Финикс",
    "Indiana Pacers": "Индиана",
    "Los Angeles Lakers": "Лейкерс",
    "Denver Nuggets": "Денвер",
    "Sacramento Kings": "Сакраменто",
    "LA Clippers": "Клипперс",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fetch(url: str):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def norm_espn(display: str) -> str:
    return odds_mod.norm_team(ALIAS_EN_RU.get(display or "", display or ""))


def _kick_dt(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _ml_open_close(side_obj):
    """Live-структура ESPN moneyline: {close: {odds}, open: {odds}} ->
    (open_val, close_val); None там, где OFF/пусто."""
    if not isinstance(side_obj, dict):
        return None, None
    c = (side_obj.get("close") or {}).get("odds")
    op = (side_obj.get("open") or {}).get("odds")
    cv = c if c not in (None, "", "OFF") else None
    ov = op if op not in (None, "", "OFF") else None
    return ov, cv


def _parse_moneyline_field(o, home_espn: str, away_espn: str):
    """Копия логики odds_collect: строковый/плоский fallback.
    Возвращает (h, a, status) — только текущие цены."""
    ml = o.get("moneyline")
    if isinstance(ml, dict):
        if isinstance(ml.get("home"), dict) or isinstance(ml.get("away"), dict):
            # live-структура: отдаём close (последнюю известную)
            oh, cvh = _ml_open_close(ml.get("home"))
            oa, cva = _ml_open_close(ml.get("away"))
            hv = cvh if cvh is not None else oh
            av = cva if cva is not None else oa
            if hv is not None and av is not None:
                return hv, av, "open"
            return None, None, None
        h = ml.get("home")
        a = ml.get("away")
        if h is not None and a is not None:
            return h, a, "open"
        return None, None, None
    if isinstance(ml, str) and ml.strip():
        parts = [p.strip() for p in ml.split(",") if p.strip()]
        found = {}
        for p in parts:
            toks = p.split()
            if len(toks) >= 2:
                found[toks[0].upper()] = toks[-1]

        def _tag(name: str) -> str:
            words = [w for w in name.replace(".", " ").split() if w]
            if len(words) >= 2:
                return (words[0][0] + words[-1][0]).upper()
            return words[0][:3].upper() if words else ""

        h_tag = _tag(home_espn)
        a_tag = _tag(away_espn)
        if h_tag in found and a_tag in found:
            return found[h_tag], found[a_tag], "open"
        if len(found) == 2:
            vals = list(found.values())
            return vals[0], vals[1], "open"
    return None, None, None


def load_jsonl(path: str):
    recs = []
    if not os.path.exists(path):
        return recs
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return recs


def _load_state() -> dict:
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d, dict):
                return d
        except (ValueError, OSError):
            pass
    return {}


def _save_state(state: dict) -> None:
    tmp = STATE_PATH + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, STATE_PATH)


def _existing_keys() -> set:
    keys = set()
    if os.path.exists(OUT_PATH):
        with open(OUT_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(r, dict):
                    keys.add((r.get("match_key"), r.get("ts"),
                              r.get("side")))
    return keys


def _load_link_keys() -> set:
    keys = set()
    if os.path.exists(LINKS_PATH):
        with open(LINKS_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(r, dict) and r.get("match_key"):
                    keys.add(r["match_key"])
    return keys


def _append_link(match_key: str, match_id: str, seen: set) -> None:
    if not match_key or not match_id or match_key in seen:
        return
    os.makedirs(os.path.dirname(LINKS_PATH) or ".", exist_ok=True)
    with open(LINKS_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"match_key": match_key,
                             "match_id": match_id},
                            ensure_ascii=False) + "\n")
    seen.add(match_key)


def _row(mk: str, ts: str, side: str, dec: float, feed_url: str) -> dict:
    return {
        "match_key": mk,
        "ts": ts,
        "source": "espn",
        "source_feed_id": feed_url,
        "market": "h2h",
        "odds": dec,
        "side": side,
        "market_status": "open",   # см. докстринг: запись букмекера
        "betDelay": None,
        "suspendReason": None,
        "price_class": "backfill",
        "field_source": "api",
        "schema_version": odds_mod.SCHEMA_VERSION,
        "resolution_seconds": odds_mod.RESOLUTION_SECONDS,
    }


def main() -> int:
    now = utcnow()
    results = load_jsonl(RESULT_NBA)
    if not results:
        print("BACKFILL-ERROR: results_nba.jsonl пуст или отсутствует")
        return 1

    # Индекс results по (norm_home, norm_away); sides — только строго.
    index = {}
    for r in results:
        kd = _kick_dt(r.get("kickoff_utc"))
        if kd is None:
            continue
        nh = odds_mod.norm_team(r.get("home") or "")
        na = odds_mod.norm_team(r.get("away") or "")
        if not nh or not na:
            continue
        index.setdefault((nh, na), []).append(
            {"row": r, "kick": kd,
             "mk": odds_mod.match_key(r.get("league") or "nba",
                                      r.get("kickoff_utc") or "",
                                      r.get("home") or "",
                                      r.get("away") or "")})

    state = _load_state()
    target_dates = set()
    for r in results:
        kd = _kick_dt(r.get("kickoff_utc"))
        if kd is None:
            continue
        d = kd.date()
        target_dates.add(d.isoformat())
        target_dates.add((d - timedelta(days=1)).isoformat())
    todo = sorted(target_dates - set(state.keys()))
    print(f"BACKFILL-PLAN: result_rows={len(results)} "
          f"et_dates_total={len(target_dates)} todo={len(todo)}")
    if not todo:
        print("BACKFILL-SKIP: all dates done")
        return 0

    seen_ids = set()
    existing = _existing_keys()
    link_keys = _load_link_keys()
    n_events = n_matched = n_unmatched = n_no_odds = 0
    n_rows = n_links = 0
    matched_keys = set()
    written_this_run = 0

    for et_date in todo:
        url = ESPN_URL_TEMPLATE.format(date=et_date.replace("-", ""))
        try:
            _status, body = _fetch(url)
        except Exception as exc:
            print(f"BACKFILL-FETCH-FAIL {et_date}: {exc!r} — дата не "
                  f"помечена выполненной, будет повторена")
            continue
        try:
            data = json.loads(body)
        except ValueError:
            print(f"BACKFILL-BAD-JSON {et_date} — дата не помечена")
            continue
        events = data.get("events") or []
        for ev in events:
            eid = ev.get("id") or ev.get("uid") or ""
            if eid and eid in seen_ids:
                continue
            if eid:
                seen_ids.add(eid)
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
            home_disp = ((home.get("team") or {}).get("displayName") or
                         home.get("team", {}).get("name") or "")
            away_disp = ((away.get("team") or {}).get("displayName") or
                         away.get("team", {}).get("name") or "")
            nh = norm_espn(home_disp)
            na = norm_espn(away_disp)
            if not nh or not na:
                continue
            n_events += 1
            ev_kd = _kick_dt(comp.get("date") or ev.get("date") or "")
            cands = []
            for c in index.get((nh, na), []):
                if ev_kd is not None and \
                        abs((c["kick"].date() - ev_kd.date()).days) <= 1:
                    cands.append(c)
            if not cands:
                n_unmatched += 1
                continue
            if len(cands) > 1:
                print(f"BACKFILL-AMBIGUOUS {nh}/{na}: {len(cands)} "
                      f"кандидатов в окне ±1д — скип")
                n_unmatched += 1
                continue
            c = cands[0]
            n_matched += 1
            mk = c["mk"]
            matched_keys.add(mk)
            kickoff = c["kick"]
            ts_open = kickoff.strftime("%Y-%m-%dT%H:%M:%SZ")
            ts_close = (kickoff + timedelta(seconds=60)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            _append_link(mk, c["row"].get("match_id", ""), link_keys)
            n_links += 1

            odds_list = comp.get("odds") or []
            if not odds_list:
                n_no_odds += 1
                continue
            o = odds_list[0]
            home_obj = o.get("homeTeamOdds") or {}
            away_obj = o.get("awayTeamOdds") or {}
            h_ml = home_obj.get("moneyLine")
            a_ml = away_obj.get("moneyLine")
            close_h, close_a = h_ml, a_ml
            open_h = open_a = None
            ml = o.get("moneyline")
            if isinstance(ml, dict) and (
                    isinstance(ml.get("home"), dict) or
                    isinstance(ml.get("away"), dict)):
                oh, cvh = _ml_open_close(ml.get("home"))
                oa, cva = _ml_open_close(ml.get("away"))
                open_h, open_a = oh, oa
                if close_h is None and cvh is not None:
                    close_h = cvh
                if close_a is None and cva is not None:
                    close_a = cva
            elif close_h is None or close_a is None:
                hm, am, _st = _parse_moneyline_field(o, home_disp,
                                                     away_disp)
                if hm is not None and am is not None:
                    close_h, close_a = hm, am
            h_open = odds_mod.american_to_decimal(open_h) \
                if open_h is not None else None
            h_close = odds_mod.american_to_decimal(close_h) \
                if close_h is not None else None
            a_open = odds_mod.american_to_decimal(open_a) \
                if open_a is not None else None
            a_close = odds_mod.american_to_decimal(close_a) \
                if close_a is not None else None
            if h_close is None and h_open is None and \
                    a_close is None and a_open is None:
                n_no_odds += 1
                continue
            for side, (dv, ov) in (("home", (h_close, h_open)),
                                   ("away", (a_close, a_open))):
                if dv is not None and ov is not None:
                    for ts, val in ((ts_open, ov), (ts_close, dv)):
                        key = (mk, ts, side)
                        if key in existing:
                            continue
                        rec = odds_mod.append_odds(OUT_PATH,
                                                   _row(mk, ts, side,
                                                        val, url))
                        existing.add(key)
                        n_rows += 1
                elif dv is not None:
                    key = (mk, ts_close, side)
                    if key not in existing:
                        odds_mod.append_odds(
                            OUT_PATH, _row(mk, ts_close, side, dv, url))
                        existing.add(key)
                        n_rows += 1
                elif ov is not None:
                    # close=OFF: последняя известная цена — open
                    key = (mk, ts_close, side)
                    if key not in existing:
                        odds_mod.append_odds(
                            OUT_PATH, _row(mk, ts_close, side, ov, url))
                        existing.add(key)
                        n_rows += 1
        state[et_date] = now
        print(f"BACKFILL-DATE {et_date}: events={len(events)} "
              f"(processed)")
    _save_state(state)
    print(f"BACKFILL-DONE: matched={n_matched} unmatched={n_unmatched} "
          f"no_odds={n_no_odds} rows_written={n_rows} "
          f"links_written={n_links} matches={len(matched_keys)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
