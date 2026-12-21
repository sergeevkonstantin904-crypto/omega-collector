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

K3.5 4B-step1 (разведка структуры рынков):
  СЭМПЛЫ фактических объектов рынков Kalshi и Polymarket (не более 3
  на дату; даты с уже напечатанной структурой скипаются по флагу),
  поля цены целиком, ОДИН объект ЦЕЛИКОМ ([:2000]) первого рынка
  первого ненулевого ответа за цикл (один раз за прогон). В odds_log
  ничего не пишется — разведка.

K3.5 4B-step2 (разведка правильных эндпоинтов):
  По выводам step1. Разведка точечная, ОДИН РАЗ ЗА ПРОГОН (не за дату).
  step2-fix: _poly_nba_probe защищён ОДНИМ флагом
  printed_flags["poly_nba"] на ВЕСЬ остаток функции.

K3.5 4B-step3 (прямые запросы по сериям/тегам):
  (а) Kalshi /events?limit=50 — прогнозные рынки без матчей NBA;
  эвристика "первый не-KXNBA" снята; (б) Polymarket тег nba — фьючерсы.
  KALSHI-GAME-COUNT по KXNBAGAME; fallback /series?limit=1000 (фильтр
  'NBA') -> KALSHI-SERIES-NBA; POLY-TAG-NBA (events?tag_slug=nba) +
  fallback markets?tag_slug=nba; локальный фильтр _POLY_NBA_TEAM_MARKERS
  удалён.

K3.5 4B-step4 (KALSHI MAPPING + Polymarket разведка игр, одна итерация):
  Серия KXNBAGAME найдена (56 рынков; тикер
  KXNBAGAME-26DEC23GSWLAC-LAC = дата 2026-12-23 + три-коды + сторона).
  1) KALSHI MAPPING (первые живые кэфы от второго источника):
     a) разбор тикера регуляркой:
        ^KXNBAGAME-(\d{2})([A-Z]{3})(\d{2})([A-Z]+)-([A-Z]+)$
        G1=YY (20YY), G2=MON (JAN..DEC), G3=DD, G4=пара три-кодов
        (например GSWLAC), G5=чья победа рынок (три-код стороны).
     b) TRICODE_RU — NBA-стандарт (сверен с SCHED_NORM); три-код вне
        таблицы -> "KALSHI-UNKNOWN-TRICODE: XXX" (не валидируем).
     c) привязка: team1/team2 из три-кодов -> TRICODE_RU -> norm_team
        -> _find_schedule_match(sched_rows, team1_ru, team2_ru). Если
        матч найден — side suffix определяет сторону: если suffix ==
        три-код home команды -> side "home"; иначе (== away) -> "away".
        Каждая строка odds_log пишется по своей паре рынок+сторона.
        Если матч не найден (вне окна расписания) — НЕ пишем, печатаем
        "KALSHI-SKIP {ticker}: outside schedule window" (счётчик).
     d) цена: yes_bid_dollars -> float p (0<p<=1); decimal =
        round(1.0/p, 4). market_status="open" (рынки отфильтрованы
        status=open). Строка: {match_key (от расписания), ts,
        source:"kalshi", source_feed_id:ticker, market:"h2h",
        odds:decimal, side:"home"/"away", market_status:"open",
        betDelay:None, suspendReason:None, price_class:"observed",
        field_source:"api", schema_version, resolution_seconds}.
        yes_bid — консервативная наблюдаемая цена (price_class=observed);
        yes_ask не используем, mid не выдумываем.
     e) объём: пишем ТОЛЬКО рынки, чья дата входит в окно
        _schedule_dates() (иначе за цикл — сотни строк по 56 матчам
        на неделю вперёд). Диагностика один раз за прогон:
        "KALSHI-MAP: written=N skipped=M unknown_tricodes=K".
     f) probe больше не печатает GAME-SAMPLE; fallback /series оставлен
        НА ОДИН прогон (если KXNBAGAME вдруг N=0 — печатается
        KALSHI-SERIES-NBA как раньше; после первого успешного mapping
        fallback можно удалить целиком).
  2) POLYMARKET — разведка игр внутри тега (один раз за прогон):
     a) из 50 событий tag_slug=nba ЛОКАЛЬНО отфильтровать события, чей
        slug содержит "vs" ИЛИ дату YYYY-MM-DD; для совпавших (до 5):
        "POLY-GAME-HIT: slug=... title=... markets=N" + если есть
        markets — по первому рынку: question, outcomePrices, bestBid,
        bestAsk.
     b) если ничего — "POLY-GAME: none-in-tag-50" (факт).
     c) сэмплы фьючерсов POLY-TAG-NBA больше не печатаются; строка
        "POLY-TAG-NBA: N events" оставлена.
  3) ESPN, sources_ok, heartbeat, raw-троттлинг, SHA-цепочка — не
     тронуты.

K3.5 4B-step4-fix (фильтр дат в Kalshi mapping — ОБЯЗАТЕЛЬНО):
  Дата в тикере KXNBAGAME — ET (26DEC23 = 2026-12-23), а окно
  schedule_dates — по kickoff в UTC. Поздние матчи (22:00 ET = 03:00
  UTC следующего дня) дают ET-дату на день МЕНЬШЕ UTC-даты расписания
  и уходили в "outside schedule window" — терялась половина матчей.
  Правка в _kalshi_series_probe:
    1) проверка `if date_iso not in schedule_dates: skip` УБРАНА
       целиком (объём и так ограничен: _find_schedule_match ищет
       только по строкам окна расписания; рынки за его пределами матч
       не найдут).
    2) дизамбигуация по дате: собрать ВСЕ строки расписания, где
       {norm(home), norm(away)} == {ru1, ru2} (порядок home/away мог
       не совпасть) — helper _find_schedule_matches_all; из совпавших
       выбрать строку, чья _date_iso(kickoff) входит в
       {date_iso, date_iso + 1 день} (UTC-дата равна ET-дате или на
       день больше). Если ни одна не входит в допуск — взять первую
       совпавшую и печатать
       "KALSHI-DATE-MISMATCH {ticker}: sched={d} ticker={date_iso}"
       (не валит; счётчик mismatches). Если совпадений по именам нет —
       KALSHI-SKIP как раньше.
    3) остальное (цена, side, запись, TRICODE_RU, UNKNOWN-TRICODE) —
       без изменений. В KALSHI-MAP добавлен счётчик:
       written=N skipped=M unknown_tricodes=K mismatches=C.
    4) schedule_dates как параметр probe больше не нужен (оставлен
       неиспользуемым в сигнатуре для совместимости вызова).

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
import re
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

KALSHI_BASE = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_URL = KALSHI_BASE + "/markets?series_ticker=KXNBA&status=open&limit=200"
KALSHI_GAME_URL = (KALSHI_BASE +
                   "/markets?series_ticker=KXNBAGAME&status=open&limit=200")
KALSHI_SERIES_URL = KALSHI_BASE + "/series?limit=1000"
POLYMARKET_BASE = "https://gamma-api.polymarket.com"
POLYMARKET_URL = POLYMARKET_BASE + "/markets?closed=false&limit=500"
POLY_TAG_EVENTS_URL = (POLYMARKET_BASE +
                       "/events?closed=false&tag_slug=nba&limit=50")
POLY_TAG_MKTS_URL = (POLYMARKET_BASE +
                     "/markets?closed=false&tag_slug=nba&limit=100")

ESPN_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                     "basketball/nba/scoreboard?dates={date}")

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

# K3.5 4B-step4: NBA-трикоды -> краткое русское имя как в schedule.jsonl.
# Сверено с SCHED_NORM. Трикод вне таблицы -> KALSHI-UNKNOWN-TRICODE.
TRICODE_RU = {
    "ATL": "Атланта", "BOS": "Бостон", "BKN": "Бруклин",
    "CHA": "Шарлотт", "CHI": "Чикаго", "CLE": "Кливленд",
    "DAL": "Даллас", "DEN": "Денвер", "DET": "Детройт",
    "GSW": "Голден Стейт", "HOU": "Хьюстон", "IND": "Индиана",
    "LAC": "Клипперс", "LAL": "Лейкерс", "MEM": "Мемфис",
    "MIA": "Майами", "MIL": "Милуоки", "MIN": "Миннесота",
    "NOP": "Новый Орлеан", "NYK": "Нью-Йорк", "OKC": "Оклахома",
    "ORL": "Орландо", "PHI": "Филадельфия", "POR": "Портленд",
    "SAS": "Сан-Антонио", "SAC": "Сакраменто", "TOR": "Торонто",
    "UTA": "Юта", "WAS": "Вашингтон",
}

# Регулярка тикера KXNBAGAME: YY + MON + DD + пара три-кодов + сторона.
_KALSHI_TICKER_RE = re.compile(
    r"^KXNBAGAME-(\d{2})([A-Z]{3})(\d{2})([A-Z]+)-([A-Z]+)$")

_MONTHS = {
    "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04", "MAY": "05",
    "JUN": "06", "JUL": "07", "AUG": "08", "SEP": "09", "OCT": "10",
    "NOV": "11", "DEC": "12",
}

# Маркеры игр Polymarket внутри тега nba: 'vs' или дата YYYY-MM-DD.
_POLY_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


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
                 now_epoch: float) -> bool:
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
    return (now_epoch - last_dt.timestamp()) >= RAW_THROTTLE_SECONDS


def _write_raw(ts: str, source: str, url: str, status, body, day: str,
               tracker: Dict[str, str], now_epoch: float) -> None:
    if not _raw_allowed(tracker, source, day, now_epoch):
        print("RAW-SKIP {0} {1}".format(source, day))
        return
    path = os.path.join(RAW_DIR, day + ".jsonl.gz")
    odds_mod.append_raw(path, odds_mod.raw_line(ts, source, url, status, body))
    tracker["{0}|{1}".format(source, day)] = ts


def _ru_alias(espn_name: str) -> str:
    return ALIAS_EN_RU.get(espn_name, espn_name)


def _norm_espn_name(espn_name: str) -> str:
    return odds_mod.norm_team(_ru_alias(espn_name))


def _norm_sched_name(name: str) -> str:
    return odds_mod.norm_team(name or "")


def _find_schedule_match(sched_rows: List[Dict], home_espn: str,
                         away_espn: str) -> Optional[Dict]:
    nh = _norm_espn_name(home_espn)
    na = _norm_espn_name(away_espn)
    if not nh or not na:
        return None
    for r in sched_rows:
        if (_norm_sched_name(r.get("home")) == nh and
                _norm_sched_name(r.get("away")) == na):
            return r
    for r in sched_rows:
        rh = _norm_sched_name(r.get("home"))
        ra = _norm_sched_name(r.get("away"))
        if rh and ra and {rh, ra} == {nh, na}:
            return r
    return None


def _find_schedule_matches_all(sched_rows: List[Dict], ru1: str,
                               ru2: str) -> List[Dict]:
    """step4-fix: ВСЕ строки расписания, где {norm(home), norm(away)} ==
    {norm(ru1), norm(ru2)} (порядок home/away мог не совпасть)."""
    n1 = _norm_sched_name(ru1)
    n2 = _norm_sched_name(ru2)
    if not n1 or not n2:
        return []
    out = []
    for r in sched_rows:
        rh = _norm_sched_name(r.get("home"))
        ra = _norm_sched_name(r.get("away"))
        if rh and ra and {rh, ra} == {n1, n2}:
            out.append(r)
    return out


def _next_date(date_iso: str) -> str:
    """YYYY-MM-DD -> следующий день; битая -> ''."""
    try:
        dt = datetime.strptime(date_iso, "%Y-%m-%d")
    except (ValueError, TypeError):
        return ""
    from datetime import timedelta
    return (dt + timedelta(days=1)).strftime("%Y-%m-%d")


def _ml_side(side_obj) -> tuple:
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
    ml = o.get("moneyline")
    diag = _ml_diag(o, ml)
    if isinstance(ml, dict):
        if isinstance(ml.get("home"), dict) or isinstance(ml.get("away"), dict):
            h, sh = _ml_side(ml.get("home"))
            a, sa = _ml_side(ml.get("away"))
            if h is not None and a is not None:
                if sh == sa:
                    status = sh
                else:
                    status = "suspended"
                    print("ESPN moneyline status mismatch: home={0} "
                          "away={1} -> suspended".format(sh, sa))
                return h, a, status, diag
            return None, None, None, diag
        h = ml.get("home")
        a = ml.get("away")
        if h is not None and a is not None:
            return h, a, "open", diag
        return None, None, None, diag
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
            return found[h_tag], found[a_tag], "open", diag
        if len(found) == 2:
            vals = list(found.values())
            return vals[0], vals[1], "open", diag
    return None, None, None, diag


def _ml_diag(o: Dict, ml) -> str:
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
            mk = odds_mod.match_key_from_schedule_row(srow)
            print("MATCHKEY {0} <-> {1}".format(mk, srow.get("match_id")))
        else:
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
            diag_str = _ml_diag(o, o.get("moneyline"))
            print("ESPN {0} {1} vs {2}: ml_diag {3}".format(
                date, home_espn, away_espn, diag_str))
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
    print("ESPN {0}: events={1}, with_odds={2}, absent={3}".format(
        date, diag["events"], diag["with_odds"], diag["absent"]))
    return diag


def _find_match_id(sched_rows: List[Dict], home: str, away: str,
                   kickoff: str) -> Optional[str]:
    srow = _find_schedule_match(sched_rows, home, away)
    return srow.get("match_id") if srow else None


# ---- step4: KALSHI MAPPING (тикер -> match_key -> odds_log) ----

def _parse_kalshi_ticker(ticker: str):
    """^KXNBAGAME-YY MON DD <pair>-<side> -> (date_iso, pair, side) | None.

    side — три-код стороны, чья победа рынок. pair — 6 букв (два
    три-кода). date_iso = 20YY-MM-DD (ET-дата тикера). None — тикер
    не матчевый.
    """
    m = _KALSHI_TICKER_RE.match(ticker or "")
    if not m:
        return None
    yy, mon, dd, pair, side = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
    mm = _MONTHS.get(mon)
    if not mm:
        return None
    return ("20{0}-{1}-{2}".format(yy, mm, dd), pair, side)


def _kalshi_series_probe(printed_flags: Dict, stats: Dict, ts: str,
                         sched_rows: List[Dict],
                         schedule_dates: set = None) -> Optional[int]:
    """KALSHI MAPPING: KXNBAGAME -> odds_log (yes_bid_dollars -> decimal).

    Один раз за прогон. Возвращает число записанных строк (или None,
    если probe уже выполнялся). Диагностика:
      KALSHI-MAP: written=N skipped=M unknown_tricodes=K mismatches=C
      KALSHI-SKIP {ticker}: outside schedule window
      KALSHI-UNKNOWN-TRICODE: XXX
      KALSHI-DATE-MISMATCH {ticker}: sched={d} ticker={date_iso}
    Fallback /series оставлен на один прогон (только если KXNBAGAME N=0).

    step4-fix: дата тикера — ET, окно расписания — UTC. Проверка
    `date_iso in schedule_dates` УБРАНА; вместо неё — _find_schedule_
    matches_all + дизамбигуация по {date_iso, date_iso+1д} (UTC-дата
    равна ET-дате или на день больше). Ни одна не входит в допуск ->
    первая совпавшая + KALSHI-DATE-MISMATCH (не валит).
    schedule_dates больше не используется (оставлен в сигнатуре для
    совместимости вызова).
    """
    if printed_flags.get("kalshi_series"):
        return None
    printed_flags["kalshi_series"] = True
    markets = []
    try:
        status, body = _fetch(KALSHI_GAME_URL)
        data = json.loads(body)
        markets = data.get("markets") or []
    except Exception as exc:
        print("KALSHI-GAME-COUNT: fetch-failed {0!r}".format(exc))
        markets = []
    print("KALSHI-GAME-COUNT: {0}".format(len(markets)))
    if not markets:
        # fallback на один прогон (если KXNBAGAME вдруг N=0)
        try:
            status, body = _fetch(KALSHI_SERIES_URL)
            data = json.loads(body)
            series = data.get("series") or data.get("data") or []
        except Exception as exc:
            print("KALSHI-SERIES-NBA: fetch-failed {0!r}".format(exc))
            series = []
        nba = []
        for s in series:
            if not isinstance(s, dict):
                continue
            t = (s.get("series_ticker") or s.get("ticker") or "")
            if "nba" in t.lower():
                nba.append(t)
        print("KALSHI-SERIES-NBA: " + ", ".join(nba[:20]))
        return 0
    written = 0
    skipped = 0
    unknown_tricodes = 0
    mismatches = 0
    for m in markets:
        ticker = m.get("ticker") or ""
        parsed = _parse_kalshi_ticker(ticker)
        if parsed is None:
            skipped += 1
            continue
        date_iso, pair, side_code = parsed
        if len(pair) != 6:
            skipped += 1
            continue
        code1, code2 = pair[:3], pair[3:]
        ru1 = TRICODE_RU.get(code1)
        ru2 = TRICODE_RU.get(code2)
        for c in (code1, code2):
            if c not in TRICODE_RU:
                unknown_tricodes += 1
                print("KALSHI-UNKNOWN-TRICODE: {0}".format(c))
        if ru1 is None or ru2 is None:
            skipped += 1
            continue
        if side_code not in TRICODE_RU:
            unknown_tricodes += 1
            print("KALSHI-UNKNOWN-TRICODE: {0}".format(side_code))
            skipped += 1
            continue
        # step4-fix: все совпадения по именам (без фильтра по дате)
        matches = _find_schedule_matches_all(sched_rows, ru1, ru2)
        if not matches:
            skipped += 1
            print("KALSHI-SKIP {0}: outside schedule window".format(ticker))
            continue
        # дизамбигуация по дате: UTC-дата == ET-дате или на день больше
        allowed = {date_iso, _next_date(date_iso)}
        srow = None
        for r in matches:
            d = odds_mod._date_iso(r.get("kickoff") or "")
            if d in allowed:
                srow = r
                break
        if srow is None:
            srow = matches[0]
            mismatches += 1
            d = odds_mod._date_iso(srow.get("kickoff") or "")
            print("KALSHI-DATE-MISMATCH {0}: sched={1} ticker={2}".format(
                ticker, d, date_iso))
        # сторона: side_code == три-код home команды -> home, иначе away
        home_ru = srow.get("home") or ""
        if TRICODE_RU.get(side_code) == home_ru:
            side = "home"
        else:
            side = "away"
        p = m.get("yes_bid_dollars")
        try:
            p = float(p)
        except (TypeError, ValueError):
            skipped += 1
            continue
        if not (0 < p <= 1):
            skipped += 1
            continue
        decimal = round(1.0 / p, 4)
        mk = odds_mod.match_key_from_schedule_row(srow)
        row = {
            "match_key": mk,
            "ts": ts,
            "source": "kalshi",
            "source_feed_id": ticker,
            "market": "h2h",
            "odds": decimal,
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
        written += 1
        stats["odds_rows"] += 1
    print("KALSHI-MAP: written={0} skipped={1} unknown_tricodes={2} "
          "mismatches={3}".format(written, skipped, unknown_tricodes,
                                  mismatches))
    return written


# ---- step4: POLYMARKET разведка игр внутри тега (один раз за прогон) ----

def _poly_nba_probe(markets: List[Dict], printed_flags: Dict,
                    stats: Dict) -> None:
    """POLY-TAG-NBA (events?tag_slug=nba): N events + разведка игр.

    Из 50 событий локально отфильтровываются события, чей slug содержит
    'vs' ИЛИ дату YYYY-MM-DD; для совпавших (до 5) — POLY-GAME-HIT
    (slug, title, markets=N; по первому рынку question, outcomePrices,
    bestBid, bestAsk). Если ничего — POLY-GAME: none-in-tag-50.
    Сэмплы фьючерсов POLY-TAG-NBA больше не печатаются (структура
    известна), строка POLY-TAG-NBA: N events оставлена.
    Всё под одним флагом printed_flags["poly_nba"] (один раз за прогон).
    """
    if printed_flags.get("poly_nba"):
        return
    printed_flags["poly_nba"] = True
    n_events = 0
    events = []
    try:
        status, body = _fetch(POLY_TAG_EVENTS_URL)
        data = json.loads(body)
        events = data if isinstance(data, list) else (data.get("events") or [])
        n_events = len(events)
    except Exception as exc:
        print("POLY-TAG-NBA: fetch-failed {0!r}".format(exc))
        n_events = 0
    print("POLY-TAG-NBA: {0} events".format(n_events))
    game_hits = []
    for ev in events:
        slug = (ev.get("slug") or "")
        if "vs" in slug.lower() or _POLY_DATE_RE.search(slug):
            game_hits.append(ev)
            if len(game_hits) >= 5:
                break
    if game_hits:
        for ev in game_hits:
            mkts = ev.get("markets")
            n_mkts = len(mkts) if isinstance(mkts, list) else None
            print("POLY-GAME-HIT: slug={0!r} title={1!r} markets={2}".format(
                ev.get("slug"), ev.get("title"), n_mkts))
            if isinstance(mkts, list) and mkts:
                m0 = mkts[0]
                print("POLY-GAME-MKT: question={0!r} outcomePrices={1!r} "
                      "bestBid={2!r} bestAsk={3!r}".format(
                          m0.get("question"), m0.get("outcomePrices"),
                          m0.get("bestBid"), m0.get("bestAsk")))
    else:
        print("POLY-GAME: none-in-tag-50")
    print("POLY: got {0}".format(len(markets)))


def _kalshi_once(date: str, ts: str, stats: Dict, tracker: Dict[str, str],
                 now_epoch: float, printed_flags: Dict,
                 sched_rows: List[Dict], schedule_dates: set) -> bool:
    """Возвращает True, если Kalshi успешно ответил с markets>0."""
    if not ENABLE_KALSHI:
        print("KALSHI {0}: disabled".format(date))
        return False
    url = KALSHI_URL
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
    # step4: KALSHI MAPPING (один раз за прогон; пишет odds_log)
    _kalshi_series_probe(printed_flags, stats, ts, sched_rows,
                         schedule_dates)
    stats["odds_absent"] += 1
    print("KALSHI {0}: markets={1} (mapping done, odds_absent)".format(
        date, len(markets)))
    return True


def _polymarket_once(date: str, ts: str, stats: Dict,
                     tracker: Dict[str, str], now_epoch: float,
                     printed_flags: Dict) -> bool:
    """Возвращает True, если Polymarket успешно ответил с markets>0."""
    if not ENABLE_POLYMARKET:
        print("POLYMARKET {0}: disabled".format(date))
        return False
    url = POLYMARKET_URL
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
    # step4: разведка игр внутри тега (один раз за прогон, весь блок под флагом)
    _poly_nba_probe(markets, printed_flags, stats)
    stats["odds_absent"] += 1
    print("POLYMARKET {0}: markets={1} (mapping pending, odds_absent)".format(
        date, len(markets)))
    return True


def _query_date(date: str, sched_rows: List[Dict], ts: str,
                stats: Dict, seen_ids: set, breakdown: Dict,
                tracker: Dict[str, str], now_epoch: float) -> bool:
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
    schedule_dates = set(dates)
    sched_rows = _schedule_rows()
    matches_observed = len(sched_rows)
    seen_ids = set()
    tracker = _load_raw_tracker()
    espn_ok = False
    kalshi_ok = False
    poly_ok = False
    # step4: флаги разведки/mapping — один раз за ПРОГОН (не за дату)
    printed_flags: Dict = {}
    print(_sched_norm_line(sched_rows))
    if not dates:
        print("ODDS: no schedule dates")
    for date in dates:
        if _query_date(date, sched_rows, ts, stats, seen_ids, breakdown,
                       tracker, now_epoch):
            espn_ok = True
        prev = _prev_date(date)
        if prev and _query_date(prev, sched_rows, ts, stats, seen_ids,
                                breakdown, tracker, now_epoch):
            espn_ok = True
        before2 = stats["odds_absent"]
        if _kalshi_once(date, ts, stats, tracker, now_epoch, printed_flags,
                        sched_rows, schedule_dates):
            kalshi_ok = True
        breakdown["kalshi"] += stats["odds_absent"] - before2
        before3 = stats["odds_absent"]
        if _polymarket_once(date, ts, stats, tracker, now_epoch,
                            printed_flags):
            poly_ok = True
        breakdown["polymarket"] += stats["odds_absent"] - before3
    stats["sources_ok"] = int(espn_ok) + int(kalshi_ok) + int(poly_ok)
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
