#!/usr/bin/env python3
"""z2_backfill_espn.py v2.1 — бэкфилл ESPN close/open для исторических
матчей NBA через summary/pickcenter.

v2.1 (2026-12-22, вторая приёмка, два фикса):
  1) TS-FIX (критично): v2 писала close-тик на kickoff+60с — ПОСЛЕ
     tipoff. closing_line (H5) берёт только тики до tipoff
     (pre = [x for x in day if x[0] < tp]) — close-тик отфильтровался,
     серией оставался один open-тик, CLV считал клоуз по опен-линии.
     Теперь: ts_open = kickoff - 3600с, ts_close = kickoff - 60с —
     оба тика СТРОГО до tipoff, серия из двух тиков честна.
  2) STATE V3: префикс "summary2|"; при первом запуске v3 (нет ни
     одного summary2|-ключа) выходной файл data/backfill_odds.jsonl
     СБРАСЫВАЕТСЯ целиком — в нём 372 v2-тика с неправильным ts
     (после tipoff). Файл принадлежит только этому скрипту, поэтому
     полный reset безопасен; SHA-цепочка файла начинается с GENESIS
     заново (отдельная цепочка, основной odds_log не затрагивается).
  3) Счётчик matched: в v2 потерян инкремент n_matched += 1 (лог
     показывал matched=0 при matches=93). Исправлен — косметика.

v2 (2026-12-22, по probe-espn-summary):
  Probe подтвердил: ESPN summary (pickcenter, провайдер DraftKings)
  ХРАНИТ moneyLine завершённых матчей, тогда как scoreboard поле odds
  для прошедших игр удаляет (v1 дала no_odds=93 при matched=93).

  1) Источник кэфов — summary?event={id} (pickcenter[0]) для каждого
     события scoreboard прошедшей даты.
  2) source_feed_id = "summary/{et_date}/{event_id}" — fdate для
     closing_line (parse_date_from_slug берёт первые 8 цифр) будет
     ET-датой; чистый event id дал бы ложные 8 цифр.
  3) Цены: pickcenter[0]["homeTeamOdds"]["moneyLine"] /
     ["awayTeamOdds"]["moneyLine"] — КЛОУЗ (финальная) линия. Если
     pickcenter[0]["moneyline"] — live-структура
     {home/away: {close: {odds}, open: {odds}}} — извлекаются ОБА
     уровня (open+close, два тика). Иначе — один клоуз-тик (последняя
     известная цена). market_status всегда "open" (запись букмекера,
     не live-статус).
  4) Синтетический ts (осознанное упрощение): честность несёт
     price_class="backfill". Серия из одного тика -> move=None (не
     попадает в SUSPECT: движения линии у нас нет по построению).
  5) Матчинг: по (norm_home, norm_away) из scoreboard + окно ±1 день
     от kickoff results; перестановка НЕ принимается. Команды берутся
     из СКОРБОРДА (homeAway), не из summary.
  6) Линки {match_key, match_id} дозаписываются в match_links.jsonl
     с дедупом — ARMED-JOIN исторических матчей.
  7) tipoffs НЕ пишутся: у бэкфилл-матчей tp=None, closing_line
     использует всю серию (оба тика) — окно H5 не режет, near_tipoff
     не определяется (честно: реального расстояния до старта нет).
  8) Idempotent: state по датам + дедуп по (match_key, ts, side).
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
STATE_PREFIX = "summary2|"   # v2.1: state v3

ESPN_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                     "basketball/nba/scoreboard?dates={date}")
SUMMARY_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                        "basketball/nba/summary?event={eid}")

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json,*/*;q=0.8",
    "Connection": "close",
}

# Алиасы ESPN displayName -> краткое русское имя как в schedule.jsonl.
# Копия ALIAS_EN_RU из odds_collect.py (единая таблица алиасов —
# вторая таблица транслита запрещена; алиасы ESPN — та же таблица).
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


def _fetch_json(url: str):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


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


def _ml_live_open_close(side_obj):
    """Live-структура {close: {odds}, open: {odds}} -> (open, close)."""
    if not isinstance(side_obj, dict):
        return None, None
    c = (side_obj.get("close") or {}).get("odds")
    op = (side_obj.get("open") or {}).get("odds")
    cv = c if c not in (None, "", "OFF") else None
    ov = op if op not in (None, "", "OFF") else None
    return ov, cv


def _pick_ml_from_pc(pc_item):
    """v2: (open_h, close_h, open_a, close_a) из pickcenter-элемента.
    Приоритет: live-структура pickcenter["moneyline"] (обе цены),
    иначе homeTeamOdds/awayTeamOdds.moneyLine (клоуз)."""
    if not isinstance(pc_item, dict):
        return None, None, None, None
    open_h = close_h = open_a = close_a = None
    ml = pc_item.get("moneyline")
    if isinstance(ml, dict) and (isinstance(ml.get("home"), dict) or
                                 isinstance(ml.get("away"), dict)):
        open_h, close_h = _ml_live_open_close(ml.get("home"))
        open_a, close_a = _ml_live_open_close(ml.get("away"))
    h_obj = pc_item.get("homeTeamOdds") or {}
    a_obj = pc_item.get("awayTeamOdds") or {}
    if close_h is None:
        close_h = h_obj.get("moneyLine")
    if close_a is None:
        close_a = a_obj.get("moneyLine")
    return open_h, close_h, open_a, close_a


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
        "market_status": "open",   # запись букмекера, не live-статус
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

    # Индекс results по (norm_home, norm_away); строго (без swap).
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
    # v2.1: state v3 — префикс summary2|; пометки v1/v2 игнорируются.
    done = {k[len(STATE_PREFIX):] for k in state.keys()
            if k.startswith(STATE_PREFIX)}
    if not done:
        # Первый запуск v3: выходной файл может содержать v2-тики с
        # неправильным ts (close после tipoff) — полный reset.
        # Файл принадлежит только этому скрипту, цепочка начинается
        # с GENESIS заново; основной odds_log не затрагивается.
        if os.path.exists(OUT_PATH):
            os.remove(OUT_PATH)
            print("BACKFILL-RESET: data/backfill_odds.jsonl сброшен "
                  "(v2-тики с ts после tipoff — TS-FIX v2.1)")
    todo = sorted(target_dates - done)
    print(f"BACKFILL-PLAN v2.1: result_rows={len(results)} "
          f"et_dates_total={len(target_dates)} "
          f"done_summary2={len(done)} todo={len(todo)}")
    if not todo:
        print("BACKFILL-SKIP: all summary dates done")
        return 0

    existing = _existing_keys()
    link_keys = _load_link_keys()
    seen_ids = set()
    n_events = n_matched = n_unmatched = n_no_pc = n_no_ml = 0
    n_rows = n_links = 0
    matched_keys = set()

    for et_date in todo:
        url = ESPN_URL_TEMPLATE.format(date=et_date.replace("-", ""))
        try:
            data = _fetch_json(url)
        except Exception as exc:
            print(f"BACKFILL-FETCH-FAIL {et_date}: {exc!r} — дата не "
                  f"помечена, будет повторена")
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
            mk = c["mk"]
            n_matched += 1  # v2.1: инкремент восстановлен (косметика)
            matched_keys.add(mk)
            kickoff = c["kick"]
            _append_link(mk, c["row"].get("match_id", ""), link_keys)
            n_links += 1

            # v2: кэфы из summary (pickcenter)
            s_url = SUMMARY_URL_TEMPLATE.format(eid=eid)
            fid = "summary/{0}/{1}".format(et_date.replace("-", ""), eid)
            try:
                sdata = _fetch_json(s_url)
            except Exception as exc:
                print(f"BACKFILL-SUMMARY-FAIL {et_date} {nh}/{na} "
                      f"(event={eid}): {exc!r} — матч скипнут, дата "
                      f"всё равно помечается")
                continue
            pc_list = sdata.get("pickcenter") or []
            if not pc_list:
                n_no_pc += 1
                continue
            pc = pc_list[0]
            provider = (pc.get("provider") or {}).get("name") or ""
            open_h, close_h, open_a, close_a = _pick_ml_from_pc(pc)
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
                n_no_ml += 1
                continue
            # v2.1 TS-FIX: оба тика СТРОГО до tipoff (closing_line H5
            # берёт только pre-tipoff тики). open за час, close за минуту.
            ts_open = (kickoff - timedelta(seconds=3600)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            ts_close = (kickoff - timedelta(seconds=60)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            for side, (dv, ov) in (("home", (h_close, h_open)),
                                   ("away", (a_close, a_open))):
                if dv is not None and ov is not None:
                    # live-структура: оба тика (open + close)
                    for ts, val in ((ts_open, ov), (ts_close, dv)):
                        key = (mk, ts, side)
                        if key in existing:
                            continue
                        odds_mod.append_odds(OUT_PATH,
                                             _row(mk, ts, side, val, fid))
                        existing.add(key)
                        n_rows += 1
                elif dv is not None:
                    key = (mk, ts_close, side)
                    if key not in existing:
                        odds_mod.append_odds(
                            OUT_PATH, _row(mk, ts_close, side, dv, fid))
                        existing.add(key)
                        n_rows += 1
                elif ov is not None:
                    key = (mk, ts_close, side)
                    if key not in existing:
                        odds_mod.append_odds(
                            OUT_PATH, _row(mk, ts_close, side, ov, fid))
                        existing.add(key)
                        n_rows += 1
        state[STATE_PREFIX + et_date] = now
        print(f"BACKFILL-DATE {et_date}: events={len(events)} (processed)")
    _save_state(state)
    print(f"BACKFILL-DONE v2.1: events={n_events} matched={n_matched} "
          f"unmatched={n_unmatched} no_pickcenter={n_no_pc} "
          f"no_moneyline={n_no_ml} rows_written={n_rows} "
          f"links_written={n_links} matches={len(matched_keys)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
