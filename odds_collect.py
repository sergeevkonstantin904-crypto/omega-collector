#!/usr/bin/env python3
r"""odds_collect.py — cron 4B: сбор кэфов в data/odds_log.jsonl.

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
  KALSHI-GAME-COUNT по KXNBAGAME; POLY-TAG-NBA (events?tag_slug=nba);
  локальный фильтр _POLY_NBA_TEAM_MARKERS удалён.

K3.5 4B-step4 (KALSHI MAPPING + Polymarket разведка игр, одна итерация):
  Серия KXNBAGAME найдена (56 рынков; тикер
  KXNBAGAME-26DEC23GSWLAC-LAC = дата 2026-12-23 + три-коды + сторона).
  1) KALSHI MAPPING (первые живые кэфы от второго источника):
     a) разбор тикера регуляркой:
        ^KXNBAGAME-(\d{2})([A-Z]{3})(\d{2})([A-Z]+)-([A-Z]+)$
        G1=YY (20YY), G2=MON (JAN..DEC), G3=DD, G4=пара три-кодов,
        G5=чья победа рынок (три-код стороны).
     b) TRICODE_RU — NBA-стандарт (сверен с SCHED_NORM); три-код вне
        таблицы -> "KALSHI-UNKNOWN-TRICODE: XXX" (не валидируем).
     c) привязка: team1/team2 из три-кодов -> TRICODE_RU -> norm_team
        -> _find_schedule_matches_all (все совпадения по именам, без
        фильтра по дате). Дизамбигуация по дате: выбирается строка,
        чья _date_iso(kickoff) входит в {date_iso, date_iso+1д}
        (UTC-дата равна ET-дате тикера или на день больше — поздние
        матчи 22:00 ET = 03:00 UTC следующего дня). Если ни одна не
        входит в допуск — первая совпавшая + KALSHI-DATE-MISMATCH
        (не валит, счётчик mismatches). Если совпадений по именам нет
        — KALSHI-SKIP как раньше.
     d) цена: yes_bid_dollars -> float p (0<p<=1); decimal =
        round(1.0/p, 4). market_status="open". yes_bid — консервативная
        наблюдаемая цена (price_class=observed); yes_ask не используем,
        mid не выдумываем.
     e) side: если side_code == три-код home команды -> "home", иначе
        "away". Каждая строка odds_log пишется по своей паре
        рынок+сторона.
     f) диагностика один раз за прогон:
        "KALSHI-MAP: written=N skipped=M unknown_tricodes=K mismatches=C
         rematch_resolved=R date_skips=D".
  2) POLYMARKET — разведка игр внутри тега (один раз за прогон).
  3) ESPN, sources_ok, heartbeat, raw-троттлинг, SHA-цепочка — не
     тронуты.

K3.5 4B-fix5 (два хвоста, одна итерация):
  1) PHX/PHO: три-код Финикса добавлен в TRICODE_RU ("PHX": "Финикс",
     "PHO": "Финикс" — исторический алиас, значения совпадают).
  2) Kalshi fallback /series?limit=1000 УДАЛЁН; при markets==0 —
     "KALSHI-GAME-COUNT: 0 (no markets)" и return 0.
  3) Polymarket — разведка игр по чанкам offset 50/100 (под флагом
     poly_nba); при нулях — "POLY-GAME: none-in-150-total".

K3.5 4B-fix6 (последняя итерация по Polymarket):
  1) POLYMARKET — сканируем тег глубже и фильтруем по окну:
     a) запросы /events?closed=false&tag_slug=nba&limit=50 с offset
        150, 200, 250, 300, 400 (по одному разу за прогон). Для
        каждого печатается только счётчик. OFFSET50/OFFSET100 из fix5
        заменены на 150/200; offset=0 оставлен как POLY-TAG-NBA.
     b) ФИЛЬТР ХИТОВ УЖЕСТОЧЁН (_poly_filter_games): событие — игра
        окна, если (1) в слаге есть дата YYYY-MM-DD И эта дата входит
        в {schedule_dates} (множество дат окна передаётся в probe),
        И (2) первый рынок события НЕ разрешён: outcomePrices не
        '["1", "0"]' / '["0", "1"]' (строковое сравнение).
     c) Для живых хитов (до 5 за прогон):
        "POLY-LIVE-HIT: slug=... title=... markets=N markets_open=M"
        + по ПЕРВОМУ неразрешённому рынку: "POLY-LIVE-MKT: question=...
        outcomes=... outcomePrices=... bestBid=... bestAsk=...
        clobTokenIds(первые 40 символов)".
     d) если по всем офсетам живых игр нет — "POLY-LIVE: none-in-N",
        N — фактическое число просмотренных событий (fix7b). ВЫВОД
        (финальный вердикт fix6): тег nba исчерпан (167 событий, живых
        игр нет) — игры недоступны в бесплатном Gamma-фиде, фьючерсы —
        отдельная задача 0.7.

K3.5 4B-fix7 (техобслуживание):
  1) Ротация heartbeat: при записи в HEARTBEAT_PATH перед append —
     если файл существует и число строк в нём превышает 5000:
     переименовать текущий файл в heartbeat-YYYY-MM.jsonl.gz
     (gzip-сжать; месяц из первой строки ts или из текущей даты UTC),
     начать новый файл с пустого листа. Проверка при каждом запуске
     (cron каждые 5 минут), сжатие — только когда достигнут порог, не
     каждый раз. Валидатор validate_odds_store.py НЕ трогается (он
     читает только последний файл по текущему имени).
  2) Чистка raw_tracker: в _load_raw_tracker удаляются записи, чей
     last_ts старше 7 дней (сравнение по now_epoch). Лог одного раза
     за прогон: "RAW-TRACKER-PRUNE: removed=N kept=M".
  3) Мелкое: константа _RESOLVED_PRICES и функции
     _poly_event_is_resolved/_poly_slug_date/_poly_filter_games/
     _poly_report_live_hits НЕ удаляются (пригодятся для 0.7 —
     фьючерсы Polymarket; фильтр зовётся всегда).
  4) Всё прочее не тронуто.

K3.5 4B-fix7b (2026-12-22, вторая приёмка):
  1) N1 FIX: ротация heartbeat — архив heartbeat-YYYY-MM.jsonl.gz
     ПОПОЛНЯЕТСЯ новым gzip-member (multi-member append), а не
     перезаписывается. Вторая ротация в месяце не теряет первый архив.
  2) N9 FIX: "KALSHI-GAME-COUNT" печатается один раз за прогон;
     "POLY-LIVE: none-in-N" — N вычисляется из числа событий.
  3) Полевой парсер (ESPN moneyline) НЕ тронут.

K3.5 4B-fix7c (2026-12-22, fix live-блоаута POR-BKN):
  KALSHI-DATE-SKIP: в _kalshi_series_probe fallback "srow = matches[0]"
  УДАЛЁН. Если ни одна строка расписания не попадает в окно
  {дата тикера, +1 день} — тикер СКИПАЕТСЯ со счётчиком date_skips и
  печатью "KALSHI-DATE-SKIP {ticker}". Раньше тикер игры 21.12 (live,
  POR-BKN) молча привязывался к будущей игре 30.12 (те же команды в
  расписании), и live-цены разгромного матча (76ц -> 2ц за два тика)
  загрязняли серию будущего матча. Исторический мусор чистит
  consumer-side: closing_line v4.4 (fdate-фильтр, tolerance 1 день
  под сдвиг ESPN ET/UTC). SHA-цепочка append-only — записи из истории
  не удаляются.
  Всё прочее (ESPN moneyline, A1, Z2-patch, троттлинг, ротация) — не
  тронуто.

K3.5 4B-fix8 (2026-12-22, fix ESPN-линковки реваншей):
  LINK-DATE-REJECT: _find_schedule_match получил опциональный
  kickoff. С kickoff среди ВСЕХ совпадений по именам выбирается
  строка, чья дата kickoff входит в окно {D-1, D, D+1} (D — UTC-дата
  kickoff ESPN). Если ни одна не входит — None: событие печатает
  "ESPN ...: LINK-DATE-REJECT ... -> UNLINKED" и match_key
  строится от ESPN-имён (не цепляется к чужой игре). Прецедент
  (audit_fdate v2): матчи 21.12 (POR-BKN, MIA-CHI) цеплялись к
  реваншам 30.12/24.12 тех же команд — тикеры были валидные, но
  линковка брала первую попавшуюся пару команд. Kalshi-аналог
  закрыт fix7c (KALSHI-DATE-SKIP).
  Затронуты: _kickoff_date (новый), _find_schedule_match,
  _find_match_id, _extract_espn_odds. Всё прочее не тронуто.

K3.5 4B-fix9 (2026-12-22, честный счётчик KALSHI-MAP):
  mismatches инкрементится ТОЛЬКО когда дата выбранной строки
  РЕАЛЬНО отличается от даты тикера. Правильная дизамбигуация
  реванша с совпадающей датой (прецедент WASCLE:
  sched=2026-12-27 ticker=2026-12-27) печатается как
  KALSHI-REMATCH-RESOLVED и в mismatches НЕ входит.
  Диагностика KALSHI-MAP дополнена rematch_resolved=R.
  Затронута только _kalshi_series_probe. Всё прочее не тронуто.

K3.5 4B-fix10 (2026-12-22, чистка tipoffs):
  save_tipoff вызывается ТОЛЬКО при успешной линковке к строке
  расписания (srow is not None). Раньше tipoffs.jsonl пополнялся
  и UNLINKED-событиями с ESPN-синтезированным match_key — эти
  записи closing_line не использует (шум, несогласованный с
  расписанием). Уже записанные UNLINKED-строки в tipoffs.jsonl
  не удаляются (append-only политика) — вреда от них нет, но и
  новых не будет.
  Затронута только _extract_espn_odds. Всё прочее не тронуто.

K3.5 A1-fix (персистентность связок):
  save_link(match_key, match_id) — append в data/match_links.jsonl
  с dedup по match_key (файл читается при старте модуля). Вызовы
  добавлены: ESPN-ветка при линковке к строке расписания и
  KALSHI-MAP при привязке тикера. Файл подхватывается git add data/.

Z2-patch (2026-12-21):
  1) data/tipoffs.jsonl: save_tipoff(match_key, kickoff) в ESPN-ветке
     _extract_espn_odds — время старта матча для клоузинга Z2
     (closing_line.py v2 читает этот файл). Дедуп по match_key.
  2) Латентность источников: _note_fetch замеряет время каждого fetch
     (espn/kalshi/polymarket); итог за цикл — в heartbeat как
     hb["source_metrics"] {latency_ms, status ok/degraded/down,
     calls, fails} + строки SRC-METRIC в логе; status=down ->
     запись в health_odds.jsonl.

Пишет:
  data/odds_log.jsonl        (SHA-цепочка, resolution_seconds=300)
  data/heartbeat.jsonl       (append, без цепочки; ротация >5000 строк
                              в heartbeat-YYYY-MM.jsonl.gz, N1: append
                              multi-member; Z2-patch: + source_metrics)
  data/raw/YYYY-MM-DD.jsonl.gz (multi-member gzip append, сырые ответы;
                              троттлинг 1 раз в час на (source,date))
  data/raw_tracker.json      (last_ts по {source}|{date}; чистка >7 дней)
  data/match_links.jsonl     (A1: match_key -> match_id)
  data/tipoffs.jsonl         (Z2-patch: match_key -> время старта ESPN,
                              fix10: только линкованные матчи)
  data/health_odds.jsonl     (журнал odds-контура, НЕ data/health.jsonl —
                              отдельный, чтобы не было гонки с collect)
Окно дат — по data/schedule.jsonl (уникальные даты kickoff).
"""
from __future__ import annotations
import hashlib
import gzip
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
MATCH_LINKS_PATH = os.path.join(DATA_DIR, "match_links.jsonl")
TIPOFFS_PATH = os.path.join(DATA_DIR, "tipoffs.jsonl")  # Z2-patch

KALSHI_BASE = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_URL = KALSHI_BASE + "/markets?series_ticker=KXNBA&status=open&limit=200"
KALSHI_GAME_URL = (KALSHI_BASE +
                   "/markets?series_ticker=KXNBAGAME&status=open&limit=200")
POLYMARKET_BASE = "https://gamma-api.polymarket.com"
POLYMARKET_URL = POLYMARKET_BASE + "/markets?closed=false&limit=500"
POLY_TAG_EVENTS_URL = (POLYMARKET_BASE +
                       "/events?closed=false&tag_slug=nba&limit=50")
POLY_TAG_EVENTS_OFFSET150_URL = (POLYMARKET_BASE +
                                 "/events?closed=false&tag_slug=nba&limit=50&offset=150")
POLY_TAG_EVENTS_OFFSET200_URL = (POLYMARKET_BASE +
                                 "/events?closed=false&tag_slug=nba&limit=50&offset=200")
POLY_TAG_EVENTS_OFFSET250_URL = (POLYMARKET_BASE +
                                 "/events?closed=false&tag_slug=nba&limit=50&offset=250")
POLY_TAG_EVENTS_OFFSET300_URL = (POLYMARKET_BASE +
                                 "/events?closed=false&tag_slug=nba&limit=50&offset=300")
POLY_TAG_EVENTS_OFFSET400_URL = (POLYMARKET_BASE +
                                 "/events?closed=false&tag_slug=nba&limit=50&offset=400")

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
ENABLE_ODDPAPI = os.environ.get("ENABLE_ODDPAPI", "1") not in ("0", "false", "False", "")
ODDPAPI_TOURNAMENT_IDS = [x for x in os.environ.get(
    "ODDPAPI_TOURNAMENT_IDS", "132,48539,44375,35416,30396,35494").split(",")
    if x.strip()]
ODDPAPI_BOOKS = [x for x in os.environ.get("ODDPAPI_BOOKS", "pinnacle").split(",")
                 if x.strip()]
ODDPAPI_DAILY_BUDGET = int(os.environ.get("ODDPAPI_DAILY_BUDGET", "240"))
RAW_THROTTLE_SECONDS = 3600  # 1 раз в час на (source, date)
RAW_TRACKER_MAX_AGE_DAYS = 7  # fix7: чистка записей старше 7 дней
HEARTBEAT_ROTATE_LINES = 5000  # fix7: порог ротации heartbeat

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
    "Los Angeles Clippers": "Клипперс",
}

# K3.5 4B-step4: NBA-трикоды -> краткое русское имя как в schedule.jsonl.
# Сверено с SCHED_NORM. Трикод вне таблицы -> KALSHI-UNKNOWN-TRICODE.
# fix5: добавлены PHX (Финикс) и PHO (исторический алиас).
TRICODE_RU = {
    "ATL": "Атланта", "BOS": "Бостон", "BKN": "Бруклин",
    "CHA": "Шарлотт", "CHI": "Чикаго", "CLE": "Кливленд",
    "DAL": "Даллас", "DEN": "Денвер", "DET": "Детройт",
    "GSW": "Голден Стейт", "HOU": "Хьюстон", "IND": "Индиана",
    "LAC": "Клипперс", "LAL": "Лейкерс", "MEM": "Мемфис",
    "MIA": "Майами", "MIL": "Милуоки", "MIN": "Миннесота",
    "NOP": "Новый Орлеан", "NYK": "Нью-Йорк", "OKC": "Оклахома",
    "ORL": "Орландо", "PHI": "Филадельфия", "PHX": "Финикс",
    "PHO": "Финикс", "POR": "Портленд",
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

# Маркер даты в слаге события Polymarket: YYYY-MM-DD.
_POLY_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

# fix6: разрешённые outcomePrices (строковое сравнение) — событие
# считается завершённым/разрешённым и НЕ печатается. НЕ удалять —
# пригодится для 0.7 (фьючерсы Polymarket).
_RESOLVED_PRICES = ('["1", "0"]', '["0", "1"]')

# K3.5 A1-fix: dedup-набор match_key из существующего match_links.jsonl.
_LINKS_SEEN: set = set()
if os.path.exists(MATCH_LINKS_PATH):
    try:
        with open(MATCH_LINKS_PATH, encoding="utf-8") as _fh:
            for _line in _fh:
                _s = _line.strip()
                if not _s:
                    continue
                try:
                    _v = json.loads(_s).get("match_key")
                except ValueError:
                    continue
                if _v:
                    _LINKS_SEEN.add(_v)
    except OSError:
        pass

# Z2-patch: дедуп-набор match_key из существующего tipoffs.jsonl.
_TIPOFFS_SEEN: set = set()
if os.path.exists(TIPOFFS_PATH):
    try:
        with open(TIPOFFS_PATH, encoding="utf-8") as _fh:
            for _line in _fh:
                _s = _line.strip()
                if not _s:
                    continue
                try:
                    _v = json.loads(_s).get("match_key")
                except ValueError:
                    continue
                if _v:
                    _TIPOFFS_SEEN.add(_v)
    except OSError:
        pass


def save_link(match_key: str, match_id: str) -> None:
    """K3.5 A1-fix: пишет связку {match_key, match_id} в
    data/match_links.jsonl. Идемпотентно: повторные match_key
    (в пределах прогона и по файлу) не пишутся."""
    if not match_key or not match_id:
        return
    if match_key in _LINKS_SEEN:
        return
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(MATCH_LINKS_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"match_key": match_key,
                                 "match_id": match_id},
                                ensure_ascii=False) + "\n")
        _LINKS_SEEN.add(match_key)
    except OSError:
        pass


def save_tipoff(match_key: str, kickoff_raw: str) -> None:
    """Z2-patch: пишет {match_key, tipoff} в data/tipoffs.jsonl.
    kickoff_raw — строка ESPN (ISO с Z), closing_line.py парсит её как есть.
    Дедуп по match_key: первое записанное значение канонично (перенос
    матча не обновит время — осознанное упрощение).
    fix10: вызывается только для линкованных матчей (см. докстринг)."""
    if not match_key or not kickoff_raw:
        return
    if match_key in _TIPOFFS_SEEN:
        return
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(TIPOFFS_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"match_key": match_key,
                                 "tipoff": kickoff_raw},
                                ensure_ascii=False) + "\n")
        _TIPOFFS_SEEN.add(match_key)
    except OSError:
        pass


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


# Z2-patch: латентность источников (mean по циклу + статус в heartbeat).
_SOURCE_METRICS: Dict[str, Dict[str, float]] = {}


def _note_fetch(source: str, started: float, failed: bool = False) -> None:
    _m = _SOURCE_METRICS.setdefault(
        source, {"n": 0.0, "sum_ms": 0.0, "fail": 0.0})
    _m["n"] += 1
    _m["sum_ms"] += (time.time() - started) * 1000.0
    if failed:
        _m["fail"] += 1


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


def _nba_dates() -> List[str]:
    """Даты окна, в которые есть НЕ-BBL матчи.

    BBL-only даты не идут в espn/kalshi/polymarket дата-цикл:
    их кэфы несёт только oddpapi-блок. Запасная логика «не-bbl»
    вместо строгой проверки league=="nba" — на случай, если
    ESPN-строки расписания несут league не строго "nba"."""
    rows = schema.load(SCHEDULE_PATH) if os.path.exists(SCHEDULE_PATH) else []
    nba, bbl = set(), set()
    for r in rows:
        d = odds_mod._date_iso(r.get("kickoff") or "")
        if not d:
            continue
        if (r.get("league") or "").lower() == "bbl":
            bbl.add(d)
        else:
            nba.add(d)
    return sorted(nba - bbl)


# ---- raw_tracker (fix4: троттлинг; fix7: чистка >7 дней) ----

def _load_raw_tracker(now_epoch: float = None) -> Dict[str, str]:
    """Читает data/raw_tracker.json; fix7: удаляет записи, чей last_ts
    старше 7 дней (сравнение по now_epoch). Лог:
    "RAW-TRACKER-PRUNE: removed=N kept=M" (один раз за прогон —
    вызывается один раз в run_once)."""
    if not os.path.exists(RAW_TRACKER_PATH):
        return {}
    try:
        with open(RAW_TRACKER_PATH, encoding="utf-8") as fh:
            d = json.load(fh)
        if not isinstance(d, dict):
            return {}
        d = {str(k): str(v) for k, v in d.items()}
    except (ValueError, OSError):
        return {}
    if now_epoch is None:
        now_epoch = time.time()
    cutoff = now_epoch - RAW_TRACKER_MAX_AGE_DAYS * 86400
    kept: Dict[str, str] = {}
    removed = 0
    for k, v in d.items():
        try:
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt.timestamp() >= cutoff:
                kept[k] = v
            else:
                removed += 1
        except (ValueError, AttributeError):
            # битая метка — считаем протухшей
            removed += 1
    if removed:
        print("RAW-TRACKER-PRUNE: removed={0} kept={1}".format(
            removed, len(kept)))
    return kept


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


def _kickoff_date(kickoff: str):
    """fix8: UTC-дата kickoff строки ESPN ('2026-12-22T00:30Z' ->
    date(2026,12,22)); пустое/битое -> None."""
    if not kickoff:
        return None
    try:
        dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.date()


def _find_schedule_match(sched_rows: List[Dict], home_espn: str,
                         away_espn: str, kickoff: str = None) -> Optional[Dict]:
    """fix8 (LINK-DATE-REJECT): дизамбигуация по дате.

    Без kickoff — прежнее поведение: первое совпадение по именам
    (прямой порядок home/away, затем перестановка).
    С kickoff (строка ESPN): среди ВСЕХ совпадений по именам
    выбирается строка, чья _date_iso(kickoff) входит в окно
    {D-1, D, D+1}, где D — UTC-дата kickoff ESPN (UTC >= ET, поэтому
    окно симметрично с запасом). Если ни одна не входит — None:
    вызывающий код печатает LINK-DATE-REJECT и НЕ привязывает
    к чужой игре. Прецедент: матч 21.12 (POR-BKN, MIA-CHI) цеплялся
    к реваншам 30.12/24.12 тех же команд.
    """
    nh = _norm_espn_name(home_espn)
    na = _norm_espn_name(away_espn)
    if not nh or not na:
        return None
    matched = []
    for r in sched_rows:
        if (_norm_sched_name(r.get("home")) == nh and
                _norm_sched_name(r.get("away")) == na):
            matched.append(r)
    if not matched:
        for r in sched_rows:
            rh = _norm_sched_name(r.get("home"))
            ra = _norm_sched_name(r.get("away"))
            if rh and ra and {rh, ra} == {nh, na}:
                matched.append(r)
    if not matched:
        return None
    if kickoff is None:
        return matched[0]
    d_espn = _kickoff_date(kickoff)
    if d_espn is None:
        return matched[0]
    from datetime import timedelta
    allowed = {d_espn - timedelta(days=1), d_espn,
               d_espn + timedelta(days=1)}
    for r in matched:
        d_sched = odds_mod._date_iso(r.get("kickoff") or "")
        if not d_sched:
            continue
        try:
            ds = datetime.strptime(d_sched, "%Y-%m-%d").date()
        except ValueError:
            continue
        if ds in allowed:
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
        # fix8: линковка с дизамбигуацией по дате kickoff
        srow = _find_schedule_match(sched_rows, home_espn, away_espn,
                                    kickoff=kickoff)
        if srow is not None:
            mk = odds_mod.match_key_from_schedule_row(srow)
            print("MATCHKEY {0} <-> {1}".format(mk, srow.get("match_id")))
            save_link(mk, srow.get("match_id"))  # K3.5 A1-fix
            save_tipoff(mk, kickoff)  # Z2-patch; fix10: только линкованные
        else:
            nm = _find_schedule_match(sched_rows, home_espn, away_espn)
            if nm is not None:
                print("ESPN {0} {1} vs {2}: LINK-DATE-REJECT (sched={3} "
                      "vs espn_kickoff_date={4}) -> UNLINKED".format(
                          date, home_espn, away_espn,
                          odds_mod._date_iso(nm.get("kickoff") or ""),
                          _kickoff_date(kickoff)))
            else:
                print("ESPN {0} {1} vs {2}: UNLINKED (norm: {3} vs {4})".format(
                    date, home_espn, away_espn,
                    _norm_espn_name(home_espn), _norm_espn_name(away_espn)))
            mk = odds_mod.match_key("NBA", kickoff,
                                    _ru_alias(home_espn),
                                    _ru_alias(away_espn))
            # fix10: tipoff для UNLINKED не пишется — ключ не согласован
            # с расписанием, closing_line его не использует (шум).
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
    srow = _find_schedule_match(sched_rows, home, away, kickoff=kickoff)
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
                  rematch_resolved=R date_skips=D
      KALSHI-SKIP {ticker}: outside schedule window
      KALSHI-UNKNOWN-TRICODE: XXX
      KALSHI-REMATCH-RESOLVED {ticker}: sched={d} ticker={date_iso} —
          реванш тех же команд, выбрана строка с совпадающей датой (fix9)
      KALSHI-DATE-MISMATCH {ticker}: sched={d} ticker={date_iso} —
          только при РЕАЛЬНОМ расхождении дат (fix9)
      KALSHI-DATE-SKIP {ticker}: sched-first={d} ticker={date_iso}
    fix5: fallback /series?limit=1000 УДАЛЁН; при markets==0 —
    "KALSHI-GAME-COUNT: 0 (no markets)" и return 0.
    fix7b (N9): печать KALSHI-GAME-COUNT — ровно одна за прогон.
    fix7c: fallback "srow = matches[0]" УДАЛЁН — тикер, чья дата не
    попадает в окно {date_iso, date_iso+1д} ни для одной строки
    расписания, СКИПАЕТСЯ (KALSHI-DATE-SKIP, счётчик date_skips),
    а не привязывается к чужой игре. Прецедент: live-игра POR-BKN
    21.12 (тикер KXNBAGAME-26DEC21PORBKN-*) привязалась к будущей
    игре 30.12 и залила её серию live-ценами.
    step4-fix: дата тикера — ET, окно расписания — UTC; дизамбигуация
    по {date_iso, date_iso+1д} через _find_schedule_matches_all.
    fix9 (2026-12-22): счётчик mismatches инкрементится ТОЛЬКО когда
    дата выбранной строки реально отличается от даты тикера. Раньше
    любая дизамбигуация реванша (даже с совпадающей датой, напр.
    WASCLE sched=2026-12-27 ticker=2026-12-27) печаталась как
    KALSHI-DATE-MISMATCH — лог вводил в заблуждение.
    K3.5 A1-fix: при привязке пишется связка save_link(mk, match_id).
    """
    if printed_flags.get("kalshi_series"):
        return None
    printed_flags["kalshi_series"] = True
    markets = []
    try:
        # retry x3 с паузами 2/4с: kalshi рвёт коннекты на первом заходе
        status, body = None, None
        for _att in range(3):
            try:
                status, body = _fetch(KALSHI_GAME_URL)
                break
            except Exception as _exc:  # noqa: BLE001
                if _att == 2:
                    raise
                print("KALSHI-GAME-COUNT: retry {0}/2 after {1!r}"
                      .format(_att + 1, _exc))
                time.sleep(2 * (_att + 1))
        data = json.loads(body)
        markets = data.get("markets") or []
    except Exception as exc:
        print("KALSHI-GAME-COUNT: fetch-failed {0!r}".format(exc))
        markets = []
    if not markets:
        # fix7b (N9): одна строка вместо двух (count + "no markets")
        print("KALSHI-GAME-COUNT: 0 (no markets)")
        return 0
    print("KALSHI-GAME-COUNT: {0}".format(len(markets)))
    written = 0
    skipped = 0
    unknown_tricodes = 0
    mismatches = 0
    rematch_resolved = 0  # fix9
    date_skips = 0  # fix7c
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
        matches = _find_schedule_matches_all(sched_rows, ru1, ru2)
        if not matches:
            skipped += 1
            print("KALSHI-SKIP {0}: outside schedule window".format(ticker))
            continue
        allowed = {date_iso, _next_date(date_iso)}
        srow = None
        for r in matches:
            d = odds_mod._date_iso(r.get("kickoff") or "")
            if d in allowed:
                srow = r
                break
        if srow is None:
            # fix7c: fallback matches[0] УДАЛЁН. Тикер вне окна даты
            # расписания не привязывается к чужой игре — live-цены
            # прошедшего матча не попадают в серию будущего.
            date_skips += 1
            print("KALSHI-DATE-SKIP {0}: sched-first={1} ticker={2}".format(
                ticker,
                odds_mod._date_iso(matches[0].get("kickoff") or ""),
                date_iso))
            continue
        if srow is not matches[0] and len(matches) > 1:
            d = odds_mod._date_iso(srow.get("kickoff") or "")
            if d == date_iso:
                # fix9: реванш с СОВПАДАЮЩЕЙ датой — корректная
                # дизамбигуация, не mismatch
                rematch_resolved += 1
                print("KALSHI-REMATCH-RESOLVED {0}: sched={1} "
                      "ticker={2}".format(ticker, d, date_iso))
            else:
                mismatches += 1
                print("KALSHI-DATE-MISMATCH {0}: sched={1} "
                      "ticker={2}".format(ticker, d, date_iso))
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
        save_link(mk, srow.get("match_id"))  # K3.5 A1-fix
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
          "mismatches={3} rematch_resolved={4} date_skips={5}".format(
              written, skipped, unknown_tricodes, mismatches,
              rematch_resolved, date_skips))
    return written


# ---- step4/fix6: POLYMARKET разведка живых игр окна (один раз за прогон) ----

# ---- feed-3: polymarket moneyline mapping (tag events) ----

_POLY_SLUG_RE = re.compile(
    r"^nba-([a-z]{3})-([a-z]{3})-(\d{4}-\d{2}-\d{2})$")


def _poly_parse_slug(slug: str):
    """nba-cle-orl-2027-01-07 -> ('CLE', 'ORL', '2027-01-07'); иначе None."""
    m = _POLY_SLUG_RE.match(slug or "")
    if not m:
        return None
    return m.group(1).upper(), m.group(2).upper(), m.group(3)


def _poly_outcome_prices(market: Dict):
    """outcomePrices (JSON-строка) -> [float, float] или None."""
    prices = market.get("outcomePrices")
    if not isinstance(prices, str):
        return None
    try:
        vals = json.loads(prices)
    except ValueError:
        return None
    if not isinstance(vals, list):
        return None
    out = []
    for v in vals:
        try:
            out.append(float(v))
        except (TypeError, ValueError):
            return None
    return out or None


def _poly_map(events: List[Dict], ts: str, stats: Dict,
              sched_rows: List[Dict]) -> int:
    """Фид-3: moneyline-события Polymarket -> строки журнала.

    Слаг nba-XXX-YYY-YYYY-MM-DD: пара три-кодов и дата (ET-конвенция,
    как у тикеров kalshi) -> окно {дата, дата+1} (шаблон fix7c/step4).
    Сторона: positional-допущение outcomes[0] <-> первый три-код слага —
    подтвердить кросс-сверкой с kalshi-рядами того же match_key.
    Кэф: decimal = 1/price (вероятность исхода).
    Возвращает число записанных строк."""
    written = 0
    skipped = 0
    unknown_tricodes = 0
    for ev in events:
        slug = ev.get("slug") or ""
        parsed = _poly_parse_slug(slug)
        if parsed is None:
            skipped += 1
            continue
        code1, code2, date_iso = parsed
        ru1 = TRICODE_RU.get(code1)
        ru2 = TRICODE_RU.get(code2)
        for c in (code1, code2):
            if c not in TRICODE_RU:
                unknown_tricodes += 1
                print("POLY-UNKNOWN-TRICODE: {0}".format(c))
        if ru1 is None or ru2 is None:
            skipped += 1
            continue
        mkts = ev.get("markets")
        if not (isinstance(mkts, list) and mkts):
            skipped += 1
            continue
        m = mkts[0]
        outcomes = m.get("outcomes")
        if isinstance(outcomes, str):
            try:
                outcomes = json.loads(outcomes)
            except ValueError:
                outcomes = None
        if not (isinstance(outcomes, list) and len(outcomes) == 2):
            skipped += 1
            continue
        prices = _poly_outcome_prices(m)
        if prices is None or len(prices) != 2:
            skipped += 1
            continue
        matches = _find_schedule_matches_all(sched_rows, ru1, ru2)
        if not matches:
            skipped += 1
            print("POLY-SKIP {0}: outside schedule window".format(slug))
            continue
        allowed = {date_iso, _next_date(date_iso)}
        srow = None
        for r in matches:
            d = odds_mod._date_iso(r.get("kickoff") or "")
            if d in allowed:
                srow = r
                break
        if srow is None:
            skipped += 1
            print("POLY-DATE-SKIP {0}: sched-first={1} slug-date={2}".format(
                slug,
                odds_mod._date_iso(matches[0].get("kickoff") or ""),
                date_iso))
            continue
        home_ru = srow.get("home") or ""
        mk = odds_mod.match_key_from_schedule_row(srow)
        save_link(mk, srow.get("match_id"))  # K3.5 A1-fix
        sides = []
        for i, code in enumerate((code1, code2)):
            p = prices[i]
            if not (0 < p < 1):
                continue
            side = "home" if TRICODE_RU.get(code) == home_ru else "away"
            sides.append((side, code, round(1.0 / p, 4)))
        for side, code, decimal in sides:
            row = {
                "match_key": mk,
                "ts": ts,
                "source": "polymarket",
                "source_feed_id": slug,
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
        if sides:
            print("POLY-MAP {0}: {1} -> {2}".format(
                slug, mk,
                " ".join("{0}:{1}={2}".format(c, sd, dc)
                         for sd, c, dc in sides)))
    print("POLY-MAP: written={0} skipped={1} unknown_tricodes={2}".format(
        written, skipped, unknown_tricodes))
    return written


def _poly_event_is_resolved(ev: Dict) -> bool:
    """fix6: событие разрешено, если outcomePrices первого рынка равен
    '["1", "0"]' / '["0", "1"]' (строковое сравнение). НЕ удалять —
    пригодится для 0.7 (фьючерсы Polymarket)."""
    mkts = ev.get("markets")
    if not isinstance(mkts, list) or not mkts:
        return False
    m0 = mkts[0]
    prices = m0.get("outcomePrices")
    if isinstance(prices, str):
        return prices.strip() in _RESOLVED_PRICES
    return False


def _poly_slug_date(slug: str) -> Optional[str]:
    m = _POLY_DATE_RE.search(slug or "")
    return m.group(0) if m else None


def _poly_filter_games(events: List[Dict],
                       schedule_dates: set) -> List[Dict]:
    """fix6: ужесточённый фильтр живых игр окна.

    Событие — игра окна, если (1) в слаге есть дата YYYY-MM-DD и она
    входит в schedule_dates, И (2) первый рынок события НЕ разрешён
    (outcomePrices не '["1", "0"]'/'["0", "1"]'). До 5 совпавших.
    НЕ удалять — пригодится для 0.7.
    """
    hits = []
    for ev in events:
        slug = ev.get("slug") or ""
        d = _poly_slug_date(slug)
        if not d:
            continue
        if schedule_dates and d not in schedule_dates:
            continue
        if _poly_event_is_resolved(ev):
            continue
        hits.append(ev)
        if len(hits) >= 5:
            break
    return hits


def _poly_report_live_hits(hits: List[Dict]) -> None:
    """fix6: POLY-LIVE-HIT + POLY-LIVE-MKT по первому неразрешённому
    рынку (outcomes/outcomePrices/bestBid/bestAsk/clobTokenIds[:40]).
    НЕ удалять — пригодится для 0.7."""
    for ev in hits:
        mkts = ev.get("markets")
        if not isinstance(mkts, list):
            mkts = []
        markets_open = sum(1 for m in mkts if m.get("closed") is False)
        print("POLY-LIVE-HIT: slug={0!r} title={1!r} markets={2} "
              "markets_open={3}".format(
                  ev.get("slug"), ev.get("title"), len(mkts), markets_open))
        live_m = None
        for m in mkts:
            prices = m.get("outcomePrices")
            if not (isinstance(prices, str) and
                    prices.strip() in _RESOLVED_PRICES):
                live_m = m
                break
        if live_m is None:
            continue
        clob = live_m.get("clobTokenIds")
        clob_str = clob if isinstance(clob, str) else json.dumps(
            clob, ensure_ascii=False)
        print("POLY-LIVE-MKT: question={0!r} outcomes={1!r} "
              "outcomePrices={2!r} bestBid={3!r} bestAsk={4!r} "
              "clobTokenIds={5!r}".format(
                  live_m.get("question"), live_m.get("outcomes"),
                  live_m.get("outcomePrices"), live_m.get("bestBid"),
                  live_m.get("bestAsk"), (clob_str or "")[:40]))


def _poly_fetch_events(url: str):
    try:
        status, body = _fetch(url)
        data = json.loads(body)
        events = data if isinstance(data, list) else (data.get("events") or [])
        return events, None
    except Exception as exc:
        return [], exc


def _poly_nba_probe(markets: List[Dict], printed_flags: Dict,
                    stats: Dict, schedule_dates: set = None) -> None:
    """POLY-TAG-NBA (events?tag_slug=nba): чанки offset 0/150/200/250/
    300/400 (fix6).

    Фильтр живых игр окна — _poly_filter_games (дата в schedule_dates
    + неразрешённый первый рынок). До 5 POLY-LIVE-HIT + POLY-LIVE-MKT.
    Если по всем офсетам живых игр нет — "POLY-LIVE: none-in-N", где
    N — фактическое число просмотренных событий (fix7b: вместо
    константы "350").
    Всё под одним флагом printed_flags["poly_nba"] (один раз за прогон).
    """
    if printed_flags.get("poly_nba"):
        return
    printed_flags["poly_nba"] = True
    schedule_dates = schedule_dates or set()

    chunks = [
        ("POLY-TAG-NBA", POLY_TAG_EVENTS_URL),
        ("POLY-TAG-OFFSET150", POLY_TAG_EVENTS_OFFSET150_URL),
        ("POLY-TAG-OFFSET200", POLY_TAG_EVENTS_OFFSET200_URL),
        ("POLY-TAG-OFFSET250", POLY_TAG_EVENTS_OFFSET250_URL),
        ("POLY-TAG-OFFSET300", POLY_TAG_EVENTS_OFFSET300_URL),
        ("POLY-TAG-OFFSET400", POLY_TAG_EVENTS_OFFSET400_URL),
    ]
    all_events: List[Dict] = []
    for label, url in chunks:
        evs, err = _poly_fetch_events(url)
        if err:
            print("{0}: fetch-failed {1!r}".format(label, err))
        print("{0}: {1}".format(label, len(evs)))
        all_events.extend(evs)

    hits = _poly_filter_games(all_events, schedule_dates)
    if hits:
        _poly_report_live_hits(hits)
    else:
        # fix7b: фактическое число просмотренных событий
        print("POLY-LIVE: none-in-{0}".format(len(all_events)))
    print("POLY: got {0}".format(len(markets)))


def _kalshi_once(date: str, ts: str, stats: Dict, tracker: Dict[str, str],
                 now_epoch: float, printed_flags: Dict,
                 sched_rows: List[Dict], schedule_dates: set) -> bool:
    """Возвращает True, если Kalshi успешно ответил с markets>0."""
    if not ENABLE_KALSHI:
        print("KALSHI {0}: disabled".format(date))
        return False
    url = KALSHI_URL
    _t0 = time.time()  # Z2-patch
    try:
        status, body = None, None
        for _att in range(3):
            try:
                status, body = _fetch(url)
                break
            except Exception as _exc:  # noqa: BLE001
                if _att == 2:
                    raise
                print("KALSHI {0}: retry {1}/2 after {2!r}"
                      .format(date, _att + 1, _exc))
                time.sleep(2 * (_att + 1))
    except Exception as exc:
        _note_fetch("kalshi", _t0, failed=True)  # Z2-patch
        stats["odds_absent"] += 1
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "odds_kalshi",
                                   "detail": "fetch {0}: {1!r}".format(
                                       date, exc)[:300]})
        print("KALSHI {0}: fetch-failed {1!r}".format(date, exc))
        return False
    _note_fetch("kalshi", _t0)  # Z2-patch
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
    _kalshi_series_probe(printed_flags, stats, ts, sched_rows,
                         schedule_dates)
    stats["odds_absent"] += 1
    print("KALSHI {0}: markets={1} (mapping done, odds_absent)".format(
        date, len(markets)))
    return True


def _polymarket_once(date: str, ts: str, stats: Dict,
                     tracker: Dict[str, str], now_epoch: float,
                     printed_flags: Dict, schedule_dates: set) -> bool:
    """Фид-3: tag-events moneyline Polymarket.

    Один полный цикл за прогон (printed_flags["poly_fed"]): фетч
    базового чанка (фьючерсы — отфильтруются слаг-парсером) и
    offset150 (матчи), маппинг событий к расписанию. Повторные
    date-вызовы — no-op (те же URL, повторный фетч бессмыслен).
    Возвращает True, если записан хотя бы один ряд."""
    if not ENABLE_POLYMARKET:
        print("POLYMARKET {0}: disabled".format(date))
        return False
    if printed_flags.get("poly_fed"):
        print("POLYMARKET {0}: fed earlier this run (once-per-run)".format(
            date))
        return False
    printed_flags["poly_fed"] = True
    sched_rows = _schedule_rows()
    all_events: List[Dict] = []
    fetch_ok = False
    for url in (POLY_TAG_EVENTS_URL, POLY_TAG_EVENTS_OFFSET150_URL):
        _t0 = time.time()  # Z2-patch
        try:
            status, body = _fetch(url)
        except Exception as exc:
            _note_fetch("polymarket", _t0, failed=True)  # Z2-patch
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": "odds_polymarket",
                                       "detail": "fetch {0}: {1!r}".format(
                                           date, exc)[:300]})
            print("POLYMARKET {0}: fetch-failed {1!r}".format(date, exc))
            continue
        _note_fetch("polymarket", _t0)  # Z2-patch
        _write_raw(ts, "polymarket", url, status, body, date, tracker,
                   now_epoch)
        try:
            data = json.loads(body)
        except ValueError:
            data = []
        evs = data if isinstance(data, list) else (data.get("events") or [])
        all_events.extend(evs)
        fetch_ok = True
    if not fetch_ok:
        stats["odds_absent"] += 1
        return False
    if not all_events:
        stats["odds_absent"] += 1
        print("POLYMARKET: odds_absent (no events)")
        return False
    game_events = []
    for ev in all_events:
        slug = ev.get("slug") or ""
        if not _POLY_SLUG_RE.match(slug):
            continue  # фьючерсы и не-матчевые события
        if _poly_event_is_resolved(ev):
            continue
        game_events.append(ev)
    mapped = _poly_map(game_events, ts, stats, sched_rows)
    print("POLYMARKET: games={0} mapped={1} ({2})".format(
        len(game_events), mapped,
        "mapping done" if mapped else "nothing mapped"))
    return mapped > 0


def _query_date(date: str, sched_rows: List[Dict], ts: str,
                stats: Dict, seen_ids: set, breakdown: Dict,
                tracker: Dict[str, str], now_epoch: float) -> bool:
    url = ESPN_URL_TEMPLATE.format(date=date.replace("-", ""))
    absent_before = stats["odds_absent"]
    _t0 = time.time()  # Z2-patch
    try:
        status, body = _fetch(url)
    except Exception as exc:
        _note_fetch("espn", _t0, failed=True)  # Z2-patch
        stats["odds_absent"] += 1
        breakdown["espn"] += 1
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "odds_espn",
                                   "detail": "fetch {0}: {1!r}".format(
                                       date, exc)[:300]})
        print("ESPN {0}: odds_absent (fetch-failed {1!r})".format(date, exc))
        return False
    _note_fetch("espn", _t0)  # Z2-patch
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


# ---- fix7/fix7b: ротация heartbeat (>5000 строк ->
#      heartbeat-YYYY-MM.jsonl.gz, N1: multi-member append) ----

def _heartbeat_month(path: str) -> str:
    """Месяц для имени архива: из ts первой строки файла, иначе
    текущая дата UTC -> 'YYYY-MM'."""
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                ts = obj.get("ts") or ""
                if isinstance(ts, str) and len(ts) >= 7 and ts[4] == "-":
                    return ts[:7]
                break
    except OSError:
        pass
    return datetime.now(timezone.utc).strftime("%Y-%m")

_ODDPAPI_MARKET_MAP = {"moneyline": "h2h", "total": "total", "spread": "spread"}

# BBL 2026/27: имя Pinnacle -> краткое русское, как в schedule.jsonl.
PAPI_BBL_EN_RU = {
    "Bristol Flyers": "Бристоль",
    "Sheffield Sharks": "Шеффилд",
    "Leicester Riders": "Лестер",
    "Newcastle Eagles": "Ньюкасл",
    "Liverpool": "Ливерпуль",
    "Caledonia Gladiators": "Каледония",
    "Cheshire Phoenix": "Чешир",
    "Manchester Basketball": "Манчестер",
    "Surrey 89ers": "Суррей",
    "London Lions": "Лондон",
}

_PAPI_PART_NAMES = None


def _papi_participant_name(pid) -> str:
    """Имя участника OddsPapi по id из data/oddpapi_participants.json.
    Файл читается один раз за прогон; нет файла/нет id — пустая строка."""
    global _PAPI_PART_NAMES
    if _PAPI_PART_NAMES is None:
        names = {}
        try:
            with open(os.path.join(DATA_DIR, "oddpapi_participants.json"),
                      encoding="utf-8") as f:
                raw = json.load(f).get("participants", {})
            for k, v in raw.items():
                nm = v.get("name") if isinstance(v, dict) else v
                if nm:
                    names[str(k)] = str(nm)
        except (OSError, ValueError):
            pass
        _PAPI_PART_NAMES = names
    return _PAPI_PART_NAMES.get(str(pid), "")


def _oddpapi_quota_check(today: str) -> Dict:
    """Дневной счётчик запросов OddsPapi: data/oddpapi_quota.json."""
    qpath = os.path.join(DATA_DIR, "oddpapi_quota.json")
    quota = {"date": today, "spent": 0}
    try:
        with open(qpath, encoding="utf-8") as fh:
            saved = json.load(fh)
        if isinstance(saved, dict) and saved.get("date") == today:
            quota = saved
    except (OSError, ValueError):
        pass
    return quota


def _oddpapi_quota_save(quota: Dict) -> None:
    qpath = os.path.join(DATA_DIR, "oddpapi_quota.json")
    tmp = qpath + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(quota, fh, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, qpath)


def _oddpapi_once(ts: str, stats: Dict, tracker: Dict[str, str],
                  now_epoch: float) -> bool:
    """OddsPapi prematch-батч. 1 запрос = (лиги) x (одна книга).

    Возвращает True, если хотя бы одна книга вернула строки кэфов.
    Graceful-фейл как у Kalshi: любая ошибка — odds_absent + health,
    прогон не падает. Матч-линкинг отложен: в fixture нет имён команд
    (только participant1Id/participant2Id), match_key синтетический.
    """
    if not ENABLE_ODDPAPI:
        print("ODDPAPI: disabled")
        return False
    api_key = os.environ.get("ODDS_PAPI_API_KEY", "")
    if not api_key:
        stats["odds_absent"] += 1
        print("ODDPAPI: no ODDS_PAPI_API_KEY")
        return False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    quota = _oddpapi_quota_check(today)
    # batch-прот-зал: 1 запрос = чанк из <=5 лиг на одну книгу
    _papi_chunks = (len(ODDPAPI_TOURNAMENT_IDS) + 4) // 5
    # +1: раз в сутки BBL-календарь (_bbl_matches) делает свой запрос
    need = len(ODDPAPI_BOOKS) * max(1, _papi_chunks) + 1
    if quota["spent"] + need > ODDPAPI_DAILY_BUDGET:
        print("ODDPAPI: budget {0}+{1}>{2} — skip".format(
            quota["spent"], need, ODDPAPI_DAILY_BUDGET))
        return False
    try:
        from feeds.oddpapi_feed import collect_oddpapi
    except Exception as exc:  # noqa: BLE001
        stats["odds_absent"] += 1
        print("ODDPAPI: import-failed {0!r}".format(exc))
        return False
    written = 0
    sched_rows = _schedule_rows()
    _papi_link_cache = {}
    for book in ODDPAPI_BOOKS:
        _t0 = time.time()
        try:
            df = collect_oddpapi(api_key, ODDPAPI_TOURNAMENT_IDS,
                                 bookmaker=book)
        except Exception as exc:  # noqa: BLE001
            _note_fetch("oddpapi", _t0, failed=True)
            stats["odds_absent"] += 1
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": "odds_oddpapi",
                                       "detail": "collect {0}: {1!r}".format(
                                           book, exc)[:300]})
            print("ODDPAPI {0}: fetch-failed {1!r}".format(book, exc))
            continue
        quota["spent"] += 1
        _note_fetch("oddpapi", _t0)
        if df.empty:
            stats["odds_absent"] += 1
            print("ODDPAPI {0}: odds_absent (0 rows)".format(book))
            continue
        for _, r in df.iterrows():
            line = r["line"]
            if line is not None and line == line:  # NaN-гвард
                line_val = float(line)
            else:
                line_val = None
            fid_s = str(r["fixture_id"])
            if fid_s not in _papi_link_cache:
                _papi_link_cache[fid_s] = None
                n1_ = PAPI_BBL_EN_RU.get(
                    _papi_participant_name(r.get("p1_id")),
                    _papi_participant_name(r.get("p1_id")))
                n2_ = PAPI_BBL_EN_RU.get(
                    _papi_participant_name(r.get("p2_id")),
                    _papi_participant_name(r.get("p2_id")))
                if n1_ and n2_:
                    srow = _find_schedule_match(
                        sched_rows, n1_, n2_,
                        kickoff=str(r.get("start_time") or ""))
                    if srow is not None:
                        mk_live = odds_mod.match_key_from_schedule_row(srow)
                        _papi_link_cache[fid_s] = mk_live
                        save_link(mk_live, srow.get("match_id"))
            mk = _papi_link_cache[fid_s] or hashlib.sha1(
                ("oddpapi:" + fid_s).encode("utf-8")
            ).hexdigest()
            row = {
                "match_key": mk,
                "ts": ts,
                "source": "oddpapi",
                "source_feed_id": "oddpapi:{0}:{1}".format(
                    book, r["fixture_id"]),
                "market": _ODDPAPI_MARKET_MAP[r["kind"]],
                "odds": float(r["price"]),
                "side": str(r["side"]),
                "market_status": "suspended" if r["suspended"] else "open",
                "betDelay": None,
                "suspendReason": None,
                "price_class": "observed",
                "field_source": "api",
                "schema_version": odds_mod.SCHEMA_VERSION,
                "resolution_seconds": odds_mod.RESOLUTION_SECONDS,
                "line": line_val,
            }
            odds_mod.append_odds(ODDS_PATH, row)
            written += 1
            stats["odds_rows"] += 1
        print("ODDPAPI {0}: rows={1}".format(book, len(df)))
    _oddpapi_quota_save(quota)
    return written > 0
def _heartbeat_rotate_if_needed(path: str) -> None:
    """fix7: при каждом запуске — если файл существует и число строк в
    нём превышает HEARTBEAT_ROTATE_LINES (5000): сжать текущий файл в
    heartbeat-YYYY-MM.jsonl.gz (gzip) и начать новый пустой файл.
    Сжатие — только при достижении порога, не каждый раз.
    fix7b (N1): если архив месяца УЖЕ существует — текущий файл
    дописывается в него как НОВЫЙ gzip-member (multi-member append),
    архив не перезаписывается. Вторая ротация в том же месяце не
    теряет первый архив.
    Валидатор validate_odds_store.py не трогается (читает только
    последний файл по текущему имени).
    """
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as fh:
            n = sum(1 for line in fh if line.strip())
    except OSError:
        return
    if n <= HEARTBEAT_ROTATE_LINES:
        return
    month = _heartbeat_month(path)
    archive = os.path.join(DATA_DIR, "heartbeat-{0}.jsonl.gz".format(month))
    tmp_gz = archive + ".tmp." + str(os.getpid())
    try:
        # fix7b (N1): если архив уже есть — копируем его во временный
        # файл, затем дописываем текущий файл как новый gzip-member.
        if os.path.exists(archive):
            with open(archive, "rb") as src_a, open(tmp_gz, "wb") as dst_a:
                while True:
                    chunk = src_a.read(65536)
                    if not chunk:
                        break
                    dst_a.write(chunk)
        # "ab" = append нового gzip-member (мультичленный архив)
        with gzip.open(tmp_gz, "ab") as dst, open(path, "rb") as src:
            while True:
                chunk = src.read(65536)
                if not chunk:
                    break
                dst.write(chunk)
        os.replace(tmp_gz, archive)
    except OSError as exc:
        print("HEARTBEAT-ROTATE: gzip-failed {0!r}".format(exc))
        try:
            if os.path.exists(tmp_gz):
                os.remove(tmp_gz)
        except OSError:
            pass
        return
    # начать новый пустой файл
    try:
        with open(path, "w", encoding="utf-8"):
            pass
    except OSError as exc:
        print("HEARTBEAT-ROTATE: reset-failed {0!r}".format(exc))
        return
    print("HEARTBEAT-ROTATE: lines={0} -> {1} (append)".format(
        n, os.path.basename(archive)))


def run_once() -> Dict:
    t0 = time.time()
    now_epoch = t0
    ts = utcnow()
    tick = ts
    stats = {"odds_rows": 0, "odds_absent": 0, "sources_ok": 0,
             "sources_total": 4}
    breakdown = {"espn": 0, "kalshi": 0, "polymarket": 0, "oddpapi": 0}
    dates = _schedule_dates()
    schedule_dates = set(dates)
    sched_rows = _schedule_rows()
    matches_observed = len(sched_rows)
    seen_ids = set()
    tracker = _load_raw_tracker(now_epoch)  # fix7: чистка >7 дней
    espn_ok = False
    kalshi_ok = False
    poly_ok = False
    oddpapi_ok = False
    printed_flags: Dict = {}
    print(_sched_norm_line(sched_rows))
    if not dates:
        print("ODDS: no schedule dates")
    for date in _nba_dates():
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
                            printed_flags, schedule_dates):
            poly_ok = True
        breakdown["polymarket"] += stats["odds_absent"] - before3
    before4 = stats["odds_absent"]
    if _oddpapi_once(ts, stats, tracker, now_epoch):
        oddpapi_ok = True
    breakdown["oddpapi"] += stats["odds_absent"] - before4
    stats["sources_ok"] = (int(espn_ok) + int(kalshi_ok) + int(poly_ok)
                           + int(oddpapi_ok))
    _save_raw_tracker(tracker)
    cycle_ms = int((time.time() - t0) * 1000)
    hb = odds_mod.heartbeat_row(
        tick=tick, ts=ts, matches_observed=matches_observed,
        sources_ok=stats["sources_ok"], sources_total=stats["sources_total"],
        clock_sanity_violations=0, cycle_duration_ms=cycle_ms)
    # Z2-patch: латентность/статус источников -> heartbeat
    src_hb = {}
    for _src in ("espn", "kalshi", "polymarket", "oddpapi"):
        _m = _SOURCE_METRICS.get(_src)
        if not _m or not _m["n"]:
            continue
        _mean_ms = _m["sum_ms"] / _m["n"]
        if _m["fail"] == 0:
            _st = "ok"
        elif _m["fail"] >= _m["n"]:
            _st = "down"
        else:
            _st = "degraded"
        src_hb[_src] = {"latency_ms": int(round(_mean_ms)),
                        "status": _st,
                        "calls": int(_m["n"]),
                        "fails": int(_m["fail"])}
        print("SRC-METRIC: {0} latency={1:.0f}ms calls={2} fails={3} "
              "status={4}".format(_src, _mean_ms, int(_m["n"]),
                                  int(_m["fail"]), _st))
        if _st == "down":
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": "odds_" + _src,
                                       "detail": "all calls failed"})
    if src_hb:
        hb["source_metrics"] = src_hb
    os.makedirs(DATA_DIR, exist_ok=True)
    # fix7: ротация heartbeat перед append (порог 5000 строк)
    _heartbeat_rotate_if_needed(HEARTBEAT_PATH)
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
                      "kalshi:{7}/polymarket:{8}/oddpapi:{9}").format(
        tick, matches_observed, stats["odds_rows"],
        stats["odds_absent"], stats["sources_ok"],
        stats["sources_total"], breakdown["espn"], breakdown["kalshi"],
        breakdown["polymarket"], breakdown["oddpapi"])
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
