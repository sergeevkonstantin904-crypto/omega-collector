"""parsers/schedule.py — источники расписания матчей НБА.

K3.4-fix5 (живые прогоны 2026-12-18T07:32Z и 07:38Z):
  - календарь на Sports.ru рендерится JavaScript-ом: в сыром HTML его
    нет (diag: days=0 sep=0 calendar-word=0 при len=907k) — источник
    Sports.ru окончательно мёртв для расписаний;
  - data.nba.net мёртв: SSL-сертификат не валиден для домена
    (Hostname mismatch) — fetch отклоняется.

Действующий источник: открытый JSON ESPN —
  https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD

Два парсера:
  - parse_sportsru_schedule(html_text, year) — прежний HTML-парсер,
    остаётся для фикстуры и SCH-чеков (страничная семантика разбора пар);
  - parse_nba_scoreboard(json_text) — ESPN-JSON: события -> матчи
    {match_id, home, away, kickoff, league}. Клубы маппятся кодами
    команд фиксированной таблицей NBA_TEAM_RU (BOS -> Бостон).
    Неизвестный клуб -> матч отбрасывается (в match_links не попадает
    мусор). kickoff — точный ISO-таймстамп из event.date.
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
    """ISO-таймстамп -> 'YYYY-MM-DDTHH:MM:SSZ' (None при ошибке).

    Покрывает ESPN-форматы: '2026-12-19T00:00Z' и '2026-12-19T00:00:00Z',
    в том числе с ненулевым смещением ('-0500').
    """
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


# --- ESPN-JSON парсер (действующий источник расписаний) ----------------------

# Фиксированный маппинг кодов команд НБА -> каноническое русское имя
# (как в CLUB_STEMS). Пополняется только осознанно: неизвестный код ->
# матч отбрасывается.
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
    """JSON ESPN-сводки -> список матчей {match_id, home, away, kickoff, league}.

    Ожидаемая структура (scoreboard?dates=YYYYMMDD):
      {"events": [{"date": "2026-12-19T00:00Z",
                   "competitions": [{"competitors": [
                       {"homeAway": "home", "team": {"abbreviation": "CHA"}},
                       {"homeAway": "away", "team": {"abbreviation": "OKC"}}]}]},
                  ...]}

    Клуб по team.abbreviation через NBA_TEAM_RU; неизвестный код -> матч
    отбрасывается. kickoff — точный UTC-таймстамп из event.date.
    """
    try:
        data = json.loads(json_text or "")
    except (ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    events = data.get("events")
    if not isinstance(events, list):
        return []
    out: List[Dict] = []
    seen = set()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        comps = ev.get("competitions")
        if not isinstance(comps, list) or not comps:
            continue
        comp = comps[0]
        if not isinstance(comp, dict):
            continue
        home = away = ""
        for c in comp.get("competitors") or []:
            if not isinstance(c, dict):
                continue
            team = c.get("team")
            if not isinstance(team, dict):
                continue
            code = team.get("abbreviation")
            ru = NBA_TEAM_RU.get(code.upper(), "") if isinstance(code, str) else ""
            if c.get("homeAway") == "home" and ru:
                home = ru
            elif c.get("homeAway") == "away" and ru:
                away = ru
        if not home or not away or home == away:
            continue
        ko = _kickoff_at(ev.get("date"))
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
