"""parsers/schedule.py — источники расписания матчей НБА.

K3.4-fix4 (живой прогон 2026-12-18T07:32Z): спортивная секция «Календарь»
на Sports.ru рендерится JavaScript-ом — в сыром HTML, который забирает
раннер, её нет (diag: days=0 sep=0 calendar-word=0). Источник расписания
заменён на официальный JSON НБА: data.nba.net/prod/v2/{date}/scoreboard.json.

Два парсера:
  - parse_sportsru_schedule(html_text, year) — прежний HTML-парсер,
    остаётся для фикстуры и SCH-чеков (страничная семантика разбора пар);
  - parse_nba_scoreboard(json_text) — новый JSON-парсер: вход — текст
    одной суточной сводки НБА, выход — те же dict-матчи
    {match_id, home, away, kickoff, league}.

Маппинг EN->RU фиксированной таблицей (точность важнее полноты):
неизвестный клуб -> матч отбрасывается (match_links не получит мусор).
kickoff — точный UTC-таймстамп игры из JSON (gameTimeUtc), поэтому
допущение «полдень» больше не нужно для этого источника.
"""
from __future__ import annotations

import html as html_mod
import json
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from nlp import triggers

# --- Общий инструментарий ---------------------------------------------------

_MONTHS_RU = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5,
              "июня": 6, "июля": 7, "августа": 8, "сентября": 9,
              "октября": 10, "ноября": 11, "декабря": 12}

_DAY_HEADER_RE = re.compile(
    r"(?:суббота|воскресенье|понедельник|вторник|среда|четверг|пятница)\s*,?\s*"
    r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа"
    r"|сентября|октября|ноября|декабря)",
    re.IGNORECASE)

_SEP_UPCOMING_RE = re.compile(r"[–—−-]\s*:\s*[–—−-]")
_SEP_FINISHED_RE = re.compile(r"\d{1,3}\s*:\s*\d{1,3}")
_CLUB_WORD_RE = re.compile(r"[А-ЯЁа-яё][А-ЯЁа-яё\-]*")
_CLUB_RUN_RE = re.compile(r"[А-ЯЁа-яё\-]+")


def _plain(s: str) -> str:
    """HTML -> плоский текст: теги в пробелы, сущности раскручены."""
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    return html_mod.unescape(re.sub(r"<[^>]+>", " ", s))


def _slug(club: str) -> str:
    """Каноническое имя -> латинский slug для match_id."""
    s = triggers.translit((club or "").lower())
    s = re.sub(r"[^a-z-]+", "-", s)
    return re.sub(r"-+", "-", s).strip("-") or "x"


def _kickoff_at(ts: str) -> Optional[str]:
    """ISO-таймстамп из JSON -> 'YYYY-MM-DDTHH:MM:SSZ' (None при ошибке)."""
    t = (ts or "").strip()
    if not t:
        return None
    cand = t.replace("Z", "+0000")
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z"):
        try:
            dt = datetime.strptime(cand, fmt)
        except ValueError:
            continue
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def _kickoff(day: int, month: int, year: int) -> Optional[str]:
    try:
        datetime(year, month, day)
    except ValueError:
        return None
    return "%04d-%02d-%02dT12:00:00Z" % (year, month, day)


def _stem_for(lower_text: str) -> Tuple[Optional[str], str]:
    for stem in triggers._CLUB_STEM_ORDER:
        if lower_text.startswith(stem):
            return triggers.CLUB_STEMS[stem], stem
    return None, ""


def _club_before(text: str, lo: int, hi: int) -> Optional[str]:
    chunk = text[max(lo, hi - 200):hi]
    words = _CLUB_WORD_RE.findall(chunk)
    for n in (2, 1):
        if len(words) >= n:
            cand = " ".join(words[-n:]).lower()
            club, stem = _stem_for(cand)
            if club and (n == 1 or len(stem) > len(words[-1])):
                return club
    return None


def _club_after(text: str, start: int) -> Tuple[Optional[str], int]:
    n = len(text)
    i = start
    while i < n and text[i].isspace():
        i += 1
    seg = text[i:i + 120]
    if not seg:
        return None, start
    club, stem = _stem_for(seg.lower())
    if not club:
        return None, start
    consumed = len(stem)
    m_run = _CLUB_RUN_RE.match(seg)
    if m_run and m_run.end() > consumed:
        consumed = m_run.end()
    return club, i + consumed


def parse_sportsru_schedule(html_text: str, year: int = 2026) -> List[Dict]:
    """Прежний HTML-парсер (фикстура + SCH-чеки). Без изменений семантики."""
    text = _plain(html_text)
    markers = []
    for m in _DAY_HEADER_RE.finditer(text):
        markers.append((m.start(), "d", m))
    for m in _SEP_FINISHED_RE.finditer(text):
        markers.append((m.start(), "s", m))
    for m in _SEP_UPCOMING_RE.finditer(text):
        markers.append((m.start(), "u", m))
    markers.sort(key=lambda x: x[0])

    out: List[Dict] = []
    seen = set()
    cursor = 0
    cur_day: Optional[Tuple[int, int]] = None
    for pos, kind, m in markers:
        if kind == "d":
            cur_day = (int(m.group(1)), _MONTHS_RU[m.group(2).lower()])
            cursor = m.end()
            continue
        if kind == "s":
            cursor = max(cursor, m.end())
            continue
        home = _club_before(text, cursor, pos)
        away, end_pos = _club_after(text, m.end())
        cursor = max(cursor, end_pos)
        if cur_day is None or not home or not away or home == away:
            continue
        ko = _kickoff(cur_day[0], cur_day[1], year)
        if not ko:
            continue
        mid = "nba-%s-%s-%s" % (ko[:10].replace("-", ""),
                                _slug(home), _slug(away))
        if mid in seen:
            continue
        seen.add(mid)
        out.append({"match_id": mid, "home": home, "away": away,
                    "kickoff": ko, "league": "NBA"})
    out.sort(key=lambda x: (x["kickoff"], x["match_id"]))
    return out


# --- K3.4-fix4: JSON-парсер официальной сводки НБА ---------------------------

# Фиксированный маппинг EN -> каноническое русское имя (как в CLUB_STEMS).
# Пополняется только осознанно: неизвестный клуб -> матч отбрасывается.
NBA_TEAM_RU = {
    "BOS": "Бостон", "BKN": "Бруклин", "NYK": "Нью-Йорк", "PHI": "Филадельфия",
    "TOR": "Торонто", "CHI": "Чикаго", "CLE": "Кливленд", "DET": "Детройт",
    "IND": "Индиана", "MIL": "Милуоки", "ATL": "Атланта", "CHA": "Шарлотт",
    "MIA": "Майами", "ORL": "Орландо", "WAS": "Вашингтон",
    "DEN": "Денвер", "MIN": "Миннесота", "OKC": "Оклахома",
    "POR": "Портленд", "UTA": "Юта", "GSW": "Голден Стэйт",
    "LAC": "Клипперс", "LAL": "Лейкерс", "PHX": "Финикс", "SAC": "Сакраменто",
    "DAL": "Даллас", "HOU": "Хьюстон", "MEM": "Мемфис",
    "NOP": "Новый Орлеан", "SAS": "Сан-Антонио",
}


def parse_nba_scoreboard(json_text: str) -> List[Dict]:
    """JSON суточной сводки НБА -> список матчей {match_id, home, away,
    kickoff, league}.

    Ожидаемая структура (data.nba.net/prod/v2/{date}/scoreboard.json):
      {"games": [{"homeTeam": {"teamCode"/"triCode": ...},
                  "awayTeam": {...},
                  "startTimeUTC": "YYYY-MM-DDTHH:MM:00Z", ...}, ...]}

    Приоритет имён: teamCode (городская форма: «Golden State») ->
    triCode (трёхбуквенный: GSW) -> маппинг NBA_TEAM_RU. Неизвестный
    клуб -> матч отбрасывается. kickoff — точный UTC-таймстамп.
    """
    try:
        data = json.loads(json_text or "")
    except (ValueError, TypeError):
        return []
    games = data.get("games") if isinstance(data, dict) else None
    if not isinstance(games, list):
        return []
    out: List[Dict] = []
    seen = set()
    for g in games:
        if not isinstance(g, dict):
            continue
        home_t, away_t = g.get("homeTeam"), g.get("awayTeam")
        if not isinstance(home_t, dict) or not isinstance(away_t, dict):
            continue

        def _ru(team: Dict) -> str:
            for key in ("teamCode", "triCode"):
                val = team.get(key)
                if isinstance(val, str) and val:
                    if val.upper() in NBA_TEAM_RU:
                        return NBA_TEAM_RU[val.upper()]
                    # Городская форма («Golden State», «Portland») — по стему
                    canon, _stem = _stem_for(val.lower().replace(" ", "-"))
                    if canon:
                        return canon
            return ""

        home, away = _ru(home_t), _ru(away_t)
        if not home or not away or home == away:
            continue
        ko = _kickoff_at(g.get("startTimeUTC") or g.get("startTime"))
        if not ko:
            continue
        mid = "nba-%s-%s-%s" % (ko[:10].replace("-", ""),
                                _slug(home), _slug(away))
        if mid in seen:
            continue
        seen.add(mid)
        out.append({"match_id": mid, "home": home, "away": away,
                    "kickoff": ko, "league": "NBA"})
    out.sort(key=lambda x: (x["kickoff"], x["match_id"]))
    return out
