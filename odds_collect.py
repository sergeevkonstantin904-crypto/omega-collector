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

K3.5 4B-fix2:
  1) ALIAS_EN_RU: ESPN displayName -> краткое русское имя как в
     schedule.jsonl. Поиск матча — по нормализованному имени, без учёта
     даты (ESPN даты смещены по ET). При совпадении match_key считается
     ОТ СТРОКИ РАСПИСАНИЯ (гарантированно согласован с match_id) и
     печатается "MATCHKEY <sha1> <-> <match_id>"; при несовпадении —
     "ESPN {date} {home} vs {away}: UNLINKED" и match_key от ESPN-имён
     (запись не блокируется).
  2) Окно дат: ESPN фильтрует по ET-дате, поэтому для каждой даты D
     окна опрашиваются D и D-1; события дедуплицируются по event id
     (set) ДО разбора — в статистику/odds_log событие попадает один раз,
     дубликаты URL-ответов в raw допустимы (сырой архив).
  3) Диагностика moneyline: при отсутствии moneyline печатаются
     o.get('moneyline'), o.get('details'), ключи homeTeamOdds и
     homeTeamOdds.moneyLine; если moneyline заполнен (словарь
     {"home": "-160", "away": "+140"} или строка "BOS -150") — читаем
     оттуда и конвертируем american_to_decimal; если только
     spread/total — odds_absent (h2h не выдумываем), но с видимыми
     значениями в логе.

K3.5 4B-fix3b: живая структура o['moneyline'] — это
  {"home": {"close": {"odds": "-102"}, "open": {"odds": "+100"}},
   "away": {"close": {"odds": "-116"}, "open": {"odds": "-119"}}}
Парсер: _ml_side(side_obj) -> (val, status): close, если не пусто/OFF ->
status "open"; иначе open -> status "suspended"; иначе (None, None).
Статус стороны; если стороны расходятся — "suspended" (осторожнее) с
печатью расхождения. open НИКОГДА не записывается как "open".
Старые ветки (dict со строковыми home/away, строка "BOS -150") —
fallback после нового. Это закрывает и GSW-Nuggets (close=OFF,
open=+114/-135): запись с market_status="suspended" честна.

K3.5 4B-fix3c: диагностика moneyline урезана до значений:
  "ESPN {date} {home} vs {away}: ml_diag close=(h,a) open=(h,a)
   details={details}"
— без ссылок DraftKings/tracking. Строки MATCHKEY и UNLINKED не
тронуты.

K3.5 4B-fix4:
  1) sources_ok = число ИСТОЧНИКОВ, успешно ответивших за цикл
     (espn: хотя бы один fetch ок; kalshi/polymarket: markets>0),
     максимум 3. Флаги espn_ok/kalshi_ok/poly_ok в run_once;
     инкременты sources_ok по событиям убраны.
  2) Диагностика алиасов: в начале run_once — одна строка
     "SCHED_NORM: <отсортированный список уникальных norm_team(home/away)
     всех строк schedule.jsonl>"; в UNLINKED-ветке — вычисленные нормы:
     "ESPN {date} {home} vs {away}: UNLINKED (norm: {nh} vs {na})".
  3) Троттлинг raw: data/raw_tracker.json — словарь
     {"{source}|{date}": last_ts_iso}; перед _write_raw, если
     (utcnow - last_ts) < 3600 c — запись пропускается и это видно в
     логе "RAW-SKIP {source} {date}"; после успешной записи last_ts
     обновляется; трекер сохраняется в конце цикла и коммитится
     (git add data/ его подхватывает). Троттлинг единый для всех трёх
     источников. odds_log и heartbeat НЕ троттлятся — там каждая строка
     нужна.

K3.5 4B-step1 (ТЗ 0.5/0.6, разведка структуры рынков; шаг 2 — mapping):
  В лог печатаются СЭМПЛЫ фактических объектов рынков Kalshi и
  Polymarket (не более 3 на дату; даты с уже напечатанной структурой
  скипаются по флагу "структура уже печаталась"), поля цены — целиком,
  и ОДИН объект ЦЕЛИКОМ (json.dumps(..., ensure_ascii=False)[:2000])
  первого рынка первого ненулевого ответа за цикл (один раз за прогон,
  не на каждую дату). В odds_log при этом ничего не пишется — это
  разведка. raw-троттлинг, sources_ok, heartbeat не затронуты.
  Форматы:
    "KALSHI-SAMPLE {date} [{i}]: ticker={ticker!r} title={title!r}
     keys={sorted(market.keys())[:15]}"
    "KALSHI-PRICE {ticker!r}: {поля с price/bid/ask/result}"
    "POLY-SAMPLE {date} [{i}]: question={question!r} slug={slug!r}
     keys={sorted(market.keys())[:15]}"
    "POLY-PRICE {slug/question!r}: {поля с price/outcome/clob}"

TODO(следующий мажорный фикс, НЕ делать сейчас):
  - heartbeat.jsonl растёт на ~288 строк/день без ротации — добавить
    месячную ротацию в gzip (heartbeat-YYYY-MM.jsonl.gz).
  - data/raw_tracker.json со временем чистить: записи старше 7 дней
    удалять (при загрузке/сохранении трекера).

Пишет:
  data/odds_log.jsonl        (SHA-цепочка, resolution_seconds=300)
  data/heartbeat.jsonl       (append, без цепочки)
  data/raw/YYYY-MM-DD.jsonl.gz (multi-member gzip append, сырые ответы;
                              троттлинг 1 раз в час на (source,date))
  data/raw_tracker.json      (last_ts по {source}|{date})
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
RAW_TRACKER_PATH = os.path.join(DATA_DIR, "raw_tracker.json")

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

RAW_THROTTLE_SECONDS = 3600  # 1 раз в час на (source, date)

# ESPN displayName -> краткое русское имя как в schedule.jsonl.
# Стартовый словарь (сверен по транслитам match_id); значения, которых
# нет в расписании, дадут UNLINKED в логе — тогда правим алиас, а не
# таблицу транслита core/odds.py.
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


def _schedule_rows() -> List[Dict]:
    return schema.load(SCHEDULE_PATH) if os.path.exists(SCHEDULE_PATH) else []


# ---- raw_tracker (fix4: троттлинг raw 1 раз в час на (source,date)) ----

def _load_raw_tracker() -> Dict[str, str]:
    if not os.path.exists(RAW_TRACKER_PATH):
        return {}
    try:
        with open(RAW_TRACKER_PATH, encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            return {str(k): str(v) for k, v in d.items()}
    except (ValueError, OSError):
        pass
    return {}


def _save_raw_tracker(tracker: Dict[str, str]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = RAW_TRACKER_PATH + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(tracker, fh, ensure_ascii=False, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, RAW_TRACKER_PATH)


def _raw_allowed(tracker: Dict[str, str], source: str, date: str,
                 ts: str, now_epoch: float) -> bool:
    """True, если с последней записи (source,date) прошло >= throttle."""
    key = "{0}|{1}".format(source, date)
    last = tracker.get(key)
    if not last:
        return True
    try:
        last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return True
    if last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=timezone.utc)
    age = now_epoch - last_dt.timestamp()
    return age >= RAW_THROTTLE_SECONDS


def _write_raw(ts: str, source: str, url: str, status, body, day: str,
               tracker: Dict[str, str], now_epoch: float) -> None:
    """Пишет raw-строку в gzip дня, если троттлинг разрешает.

    При пропуске — печать "RAW-SKIP {source} {date}" и без записи.
    После успешной записи обновляет tracker["{source}|{day}"] = ts.
    """
    if not _raw_allowed(tracker, source, day, ts, now_epoch):
        print("RAW-SKIP {0} {1}".format(source, day))
        return
    path = os.path.join(RAW_DIR, day + ".jsonl.gz")
    odds_mod.append_raw(path, odds_mod.raw_line(ts, source, url, status, body))
    tracker["{0}|{1}".format(source, day)] = ts


def _ru_alias(espn_name: str) -> str:
    """ESPN displayName -> русское краткое имя (как в расписании).

    Точное совпадение по словарю; иначе — исходное имя (UNLINKED покажет
    расхождение). Сравнение имён при поиске матча — по norm_team().
    """
    return ALIAS_EN_RU.get(espn_name, espn_name)


def _norm_espn_name(espn_name: str) -> str:
    return odds_mod.norm_team(_ru_alias(espn_name))


def _norm_sched_name(name: str) -> str:
    return odds_mod.norm_team(name or "")


def _find_schedule_match(sched_rows: List[Dict], home_espn: str,
                         away_espn: str) -> Optional[Dict]:
    """Ищет строку расписания по нормализованным home/away БЕЗ учёта даты.

    Возвращает строку расписания или None. Сначала точное совпадение
    (home, away); затем — по совпадению обоих имён в любом порядке
    (home/away не путаем: ESPN homeAway задаёт сторону).
    """
    nh = _norm_espn_name(home_espn)
    na = _norm_espn_name(away_espn)
    if not nh or not na:
        return None
    for r in sched_rows:
        if (_norm_sched_name(r.get("home")) == nh and
                _norm_sched_name(r.get("away")) == na):
            return r
    # сторона могла не совпасть (ESPN homeAway) — ищем по паре без порядка
    for r in sched_rows:
        rh = _norm_sched_name(r.get("home"))
        ra = _norm_sched_name(r.get("away"))
        if rh and ra and {rh, ra} == {nh, na}:
            return r
    return None


def _ml_side(side_obj) -> tuple:
    """(val, status) из стороны moneyline: close -> open -> None.

    close не пусто/OFF -> (close_odds, "open");
    иначе open не пусто/OFF -> (open_odds, "suspended");
    иначе (None, None). open НИКОГДА не возвращается как "open".
    """
    if not isinstance(side_obj, dict):
        return None, None
    close_odds = (side_obj.get("close") or {}).get("odds")
    if close_odds not in (None, "", "OFF"):
        return close_odds, "open"
    open_odds = (side_obj.get("open") or {}).get("odds")
    if open_odds not in (None, "", "OFF"):
        return open_odds, "suspended"
    return None, None


def _parse_moneyline_field(o: Dict, home_espn: str,
                           away_espn: str) -> tuple:
    """Пытается вытащить moneyline из o['moneyline'].

    Новый формат (fix3b): {"home": {"close": {"odds": "..."},
    "open": {"odds": "..."}}, "away": {...}}. Возвращает
    (home_ml, away_ml, status, diag_str). Fallback: dict со строковыми
    home/away и строка "BOS -150". Если ничего — (None, None, None, diag).
    """
    ml = o.get("moneyline")
    diag = _ml_diag(o, ml)
    if isinstance(ml, dict):
        # новый формат: home/away — объекты с close/open
        if isinstance(ml.get("home"), dict) or isinstance(ml.get("away"), dict):
            h, sh = _ml_side(ml.get("home"))
            a, sa = _ml_side(ml.get("away"))
            if h is not None and a is not None:
                if sh == sa:
                    status = sh
                else:
                    status = "suspended"  # осторожнее; расхождение — в лог
                    print("ESPN moneyline status mismatch: home={0} "
                          "away={1} -> suspended".format(sh, sa))
                return h, a, status, diag
            return None, None, None, diag
        # старый формат: {"home": "-160", "away": "+140"}
        h = ml.get("home")
        a = ml.get("away")
        if h is not None and a is not None:
            return h, a, "open", diag
        return None, None, None, diag
    if isinstance(ml, str) and ml.strip():
        # строка "BOS -150" / "BOS -150, LAL +130"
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
            return found[h_tag], found[a_tag], "open", diag
        if len(found) == 2:
            vals = list(found.values())
            return vals[0], vals[1], "open", diag
    return None, None, None, diag


def _ml_diag(o: Dict, ml) -> str:
    """Короткая диагностика moneyline: close=(h,a) open=(h,a) details.

    fix3c: только значения, без ссылок DraftKings/tracking и без ключей
    homeTeamOdds. Формат:
      close=(h,a) open=(h,a) details={details}
    """
    def _one(side_obj):
        if isinstance(side_obj, dict):
            c = (side_obj.get("close") or {}).get("odds")
            op = (side_obj.get("open") or {}).get("odds")
            return c, op
        return None, None
    if isinstance(ml, dict) and (
            isinstance(ml.get("home"), dict) or
            isinstance(ml.get("away"), dict)):
        hc, ho = _one(ml.get("home"))
        ac, ao = _one(ml.get("away"))
        return "close=({0},{1}) open=({2},{3}) details={4!r}".format(
            hc, ac, ho, ao, o.get("details"))
    return "close=(None,None) open=(None,None) details={0!r}".format(
        o.get("details"))


def _extract_espn_odds(body, date: str, sched_rows: List[Dict],
                       ts: str, stats: Dict, seen_ids: set) -> Dict:
    """Из ESPN scoreboard JSON -> строки odds_log (moneyline -> decimal).

    События дедуплицируются по event id ДО разбора (окно D/D-1 может
    вернуть одно событие дважды; в статистику оно попадает один раз).
    Возвращает per-date диагностику {'events','with_odds','absent'}.
    """
    diag = {"events": 0, "with_odds": 0, "absent": 0}
    try:
        data = json.loads(body)
    except ValueError:
        diag["absent"] = 1
        stats["odds_absent"] += 1
        print("ESPN {0}: odds_absent (bad json)".format(date))
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "odds_espn",
                                   "detail": "parse: bad json {0}".format(date)})
        return diag
    events = data.get("events") or []
    fresh = []
    for ev in events:
        eid = ev.get("id") or ev.get("uid") or ""
        if eid and eid in seen_ids:
            continue
        if eid:
            seen_ids.add(eid)
        fresh.append(ev)
    diag["events"] = len(fresh)
    if not fresh:
        print("ESPN {0}: events=0 (all dup or none)".format(date))
        return diag
    for ev in fresh:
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
        home_espn = ((home.get("team") or {}).get("displayName") or
                     home.get("team", {}).get("name") or "")
        away_espn = ((away.get("team") or {}).get("displayName") or
                     away.get("team", {}).get("name") or "")
        kickoff = comp.get("date") or ev.get("date") or ""
        srow = _find_schedule_match(sched_rows, home_espn, away_espn)
        if srow is not None:
            # match_key от строки расписания — согласован с match_id
            mk = odds_mod.match_key_from_schedule_row(srow)
            print("MATCHKEY {0} <-> {1}".format(mk, srow.get("match_id")))
        else:
            # не нашли — считаем от ESPN-имён (не блокируем запись);
            # fix4: в UNLINKED печатаем вычисленные нормы для правки алиасов
            mk = odds_mod.match_key("NBA", kickoff,
                                    _ru_alias(home_espn),
                                    _ru_alias(away_espn))
            print("ESPN {0} {1} vs {2}: UNLINKED (norm: {3} vs {4})".format(
                date, home_espn, away_espn,
                _norm_espn_name(home_espn), _norm_espn_name(away_espn)))
        odds_list = comp.get("odds") or []
        if not odds_list:
            diag["absent"] += 1
            stats["odds_absent"] += 1
            print("ESPN {0} {1} vs {2}: odds_absent (no odds field)".format(
                date, home_espn, away_espn))
            continue
        o = odds_list[0]
        home_odds_obj = o.get("homeTeamOdds") or {}
        away_odds_obj = o.get("awayTeamOdds") or {}
        home_ml = home_odds_obj.get("moneyLine")
        away_ml = away_odds_obj.get("moneyLine")
        status = "open"
        if home_ml is None or away_ml is None:
            # диагностика moneyline (п.3, fix3c) — коротко
            diag_str = _ml_diag(o, o.get("moneyline"))
            print("ESPN {0} {1} vs {2}: ml_diag {3}".format(
                date, home_espn, away_espn, diag_str))
            # fix3b: новый парсер структуры close/open (+ fallback)
            hm, am, st, _ = _parse_moneyline_field(o, home_espn, away_espn)
            if hm is None or am is None:
                diag["absent"] += 1
                stats["odds_absent"] += 1
                print("ESPN {0} {1} vs {2}: odds_absent (no moneyline, "
                      "spread/total only)".format(date, home_espn, away_espn))
                continue
            home_ml, away_ml, status = hm, am, (st or "open")
        h_dec = odds_mod.american_to_decimal(home_ml)
        a_dec = odds_mod.american_to_decimal(away_ml)
        if h_dec is None or a_dec is None:
            diag["absent"] += 1
            stats["odds_absent"] += 1
            print("ESPN {0} {1} vs {2}: odds_absent (bad moneyline {3}/{4})"
                  .format(date, home_espn, away_espn, home_ml, away_ml))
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
                "market_status": status,
                "betDelay": None,
                "suspendReason": None,
                "price_class": "observed",
                "field_source": "api",
                "schema_version": odds_mod.SCHEMA_VERSION,
                "resolution_seconds": odds_mod.RESOLUTION_SECONDS,
            }
            odds_mod.append_odds(ODDS_PATH, row)
            stats["odds_rows"] += 1
        # sources_ok по событиям НЕ инкрементится (fix4): считается в run_once
    print("ESPN {0}: events={1}, with_odds={2}, absent={3}".format(
        date, diag["events"], diag["with_odds"], diag["absent"]))
    return diag


def _find_match_id(sched_rows: List[Dict], home: str, away: str,
                   kickoff: str) -> Optional[str]:
    """Совместимость: поиск match_id по ESPN-именам (алиас -> расписание)."""
    srow = _find_schedule_match(sched_rows, home, away)
    return srow.get("match_id") if srow else None


# ---- разведка структуры рынков (K3.5 4B-step1, ТЗ 0.5/0.6) ----

_KALSHI_PRICE_HINTS = ("price", "bid", "ask", "result")
_POLY_PRICE_HINTS = ("price", "outcome", "clob")


def _price_fields(market: Dict, hints) -> Dict:
    """Поля объекта рынка, чьи ключи содержат подсказки цены/исхода."""
    out = {}
    for k, v in market.items():
        kl = k.lower()
        if any(h in kl for h in hints):
            out[k] = v
    return out


def _kalshi_recon(markets: List[Dict], date: str,
                  printed_struct_dates: set, printed_full: List[bool]) -> None:
    """KALSHI-SAMPLE (не более 3 на дату, скип по структуре) + PRICE +
    один полный объект первого рынка первого ненулевого ответа за цикл.
    Разведка: в odds_log ничего не пишется.
    """
    if not markets:
        return
    # один объект целиком — один раз за прогон
    if not printed_full[0]:
        printed_full[0] = True
        first = markets[0]
        print("KALSHI-FULL: " + json.dumps(first, ensure_ascii=False)[:2000])
    # sample по дате: не более 3; если структура (набор ключей) уже
    # печаталась — скип
    shown = 0
    for i, m in enumerate(markets[:3]):
        keys = tuple(sorted(m.keys())[:15])
        sig = (date, keys)
        if sig in printed_struct_dates:
            continue
        printed_struct_dates.add(sig)
        print("KALSHI-SAMPLE {0} [{1}]: ticker={2!r} title={3!r} keys={4}".format(
            date, i, m.get("ticker"), m.get("title"), list(keys)))
        pf = _price_fields(m, _KALSHI_PRICE_HINTS)
        if pf:
            print("KALSHI-PRICE {0!r}: {1}".format(
                m.get("ticker"), json.dumps(pf, ensure_ascii=False, sort_keys=True)))
        shown += 1
        if shown >= 3:
            break


def _poly_recon(markets: List[Dict], date: str,
                printed_struct_dates: set, printed_full: List[bool]) -> None:
    """POLY-SAMPLE (не более 3 на дату, скип по структуре) + цены +
    один полный объект первого рынка первого ненулевого ответа за цикл.
    Разведка: в odds_log ничего не пишется.
    """
    if not markets:
        return
    if not printed_full[0]:
        printed_full[0] = True
        first = markets[0]
        print("POLY-FULL: " + json.dumps(first, ensure_ascii=False)[:2000])
    shown = 0
    for i, m in enumerate(markets[:3]):
        keys = tuple(sorted(m.keys())[:15])
        sig = (date, keys)
        if sig in printed_struct_dates:
            continue
        printed_struct_dates.add(sig)
        print("POLY-SAMPLE {0} [{1}]: question={2!r} slug={3!r} keys={4}".format(
            date, i, m.get("question"), m.get("slug"), list(keys)))
        pf = _price_fields(m, _POLY_PRICE_HINTS)
        if pf:
            print("POLY-PRICE {0!r}: {1}".format(
                m.get("slug") or m.get("question"),
                json.dumps(pf, ensure_ascii=False, sort_keys=True)))
        shown += 1
        if shown >= 3:
            break


def _kalshi_once(date: str, ts: str, stats: Dict, tracker: Dict[str, str],
                 now_epoch: float, printed_struct: set,
                 printed_full: List[bool]) -> bool:
    """Возвращает True, если Kalshi успешно ответил с markets>0."""
    if not ENABLE_KALSHI:
        print("KALSHI {0}: disabled".format(date))
        return False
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
        return False
    _write_raw(ts, "kalshi", url, status, body, date, tracker, now_epoch)
    try:
        data = json.loads(body)
        markets = data.get("markets") or []
    except ValueError:
        markets = []
    if not markets:
        stats["odds_absent"] += 1
        print("KALSHI {0}: odds_absent (markets=0)".format(date))
        return False
    # step1: разведка структуры рынков (в odds_log не пишем)
    _kalshi_recon(markets, date, printed_struct, printed_full)
    # TODO(0.7 mapping): сопоставление рынков Kalshi с match_key —
    # шаг 2, по фактам из KALSHI-SAMPLE/PRICE/FULL.
    stats["odds_absent"] += 1
    print("KALSHI {0}: markets={1} (mapping pending, odds_absent)".format(
        date, len(markets)))
    return True


def _polymarket_once(date: str, ts: str, stats: Dict,
                     tracker: Dict[str, str], now_epoch: float,
                     printed_struct: set,
                     printed_full: List[bool]) -> bool:
    """Возвращает True, если Polymarket успешно ответил с markets>0."""
    if not ENABLE_POLYMARKET:
        print("POLYMARKET {0}: disabled".format(date))
        return False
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
        return False
    _write_raw(ts, "polymarket", url, status, body, date, tracker, now_epoch)
    try:
        data = json.loads(body)
        markets = data if isinstance(data, list) else (data.get("markets") or [])
    except ValueError:
        markets = []
    if not markets:
        stats["odds_absent"] += 1
        print("POLYMARKET {0}: odds_absent (markets=0)".format(date))
        return False
    # step1: разведка структуры рынков (в odds_log не пишем)
    _poly_recon(markets, date, printed_struct, printed_full)
    stats["odds_absent"] += 1
    print("POLYMARKET {0}: markets={1} (mapping pending, odds_absent)".format(
        date, len(markets)))
    return True


def _query_date(date: str, sched_rows: List[Dict], ts: str,
                stats: Dict, seen_ids: set, breakdown: Dict,
                tracker: Dict[str, str], now_epoch: float) -> bool:
    """Один опрос ESPN за дату. Возвращает True, если fetch ок."""
    url = ESPN_URL_TEMPLATE.format(date=date.replace("-", ""))
    absent_before = stats["odds_absent"]
    try:
        status, body = _fetch(url)
    except Exception as exc:
        stats["odds_absent"] += 1
        breakdown["espn"] += 1
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "odds_espn",
                                   "detail": "fetch {0}: {1!r}".format(
                                       date, exc)[:300]})
        print("ESPN {0}: odds_absent (fetch-failed {1!r})".format(date, exc))
        return False
    _write_raw(ts, "espn", url, status, body, date, tracker, now_epoch)
    _extract_espn_odds(body, date, sched_rows, ts, stats, seen_ids)
    breakdown["espn"] += stats["odds_absent"] - absent_before
    return True


def _sched_norm_line(sched_rows: List[Dict]) -> str:
    """fix4: эталон имён расписания — уникальные norm_team(home/away)."""
    norms = set()
    for r in sched_rows:
        h = _norm_sched_name(r.get("home"))
        a = _norm_sched_name(r.get("away"))
        if h:
            norms.add(h)
        if a:
            norms.add(a)
    return "SCHED_NORM: " + ", ".join(sorted(norms))


def run_once() -> Dict:
    t0 = time.time()
    now_epoch = t0
    ts = utcnow()
    tick = ts
    stats = {"odds_rows": 0, "odds_absent": 0, "sources_ok": 0,
             "sources_total": 3}
    breakdown = {"espn": 0, "kalshi": 0, "polymarket": 0}
    dates = _schedule_dates()
    sched_rows = _schedule_rows()
    matches_observed = len(sched_rows)
    seen_ids = set()
    tracker = _load_raw_tracker()
    espn_ok = False
    kalshi_ok = False
    poly_ok = False
    # step1: флаги разведки (структура уже печаталась; полный объект — раз)
    printed_kalshi_struct = set()
    printed_poly_struct = set()
    printed_kalshi_full = [False]
    printed_poly_full = [False]
    # fix4: эталон имён расписания — один раз в начале
    print(_sched_norm_line(sched_rows))
    if not dates:
        print("ODDS: no schedule dates")
    for date in dates:
        # п.2: ESPN фильтрует по ET-дате; опрашиваем D и D-1,
        # дедуп по event id до разбора (одно событие — один раз).
        if _query_date(date, sched_rows, ts, stats, seen_ids, breakdown,
                       tracker, now_epoch):
            espn_ok = True
        prev = _prev_date(date)
        if prev and _query_date(prev, sched_rows, ts, stats, seen_ids,
                                breakdown, tracker, now_epoch):
            espn_ok = True
        before2 = stats["odds_absent"]
        if _kalshi_once(date, ts, stats, tracker, now_epoch,
                        printed_kalshi_struct, printed_kalshi_full):
            kalshi_ok = True
        breakdown["kalshi"] += stats["odds_absent"] - before2
        before3 = stats["odds_absent"]
        if _polymarket_once(date, ts, stats, tracker, now_epoch,
                            printed_poly_struct, printed_poly_full):
            poly_ok = True
        breakdown["polymarket"] += stats["odds_absent"] - before3
    # fix4: sources_ok = число ИСТОЧНИКОВ (максимум 3), не событий
    stats["sources_ok"] = int(espn_ok) + int(kalshi_ok) + int(poly_ok)
    # fix4: трекер сохраняется в конце цикла (git add data/ его подхватит)
    _save_raw_tracker(tracker)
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


def _prev_date(date: str) -> Optional[str]:
    """YYYY-MM-DD -> предыдущая дата (UTC); битая -> None."""
    try:
        dt = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return None
    from datetime import timedelta
    return (dt - timedelta(days=1)).strftime("%Y-%m-%d")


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
