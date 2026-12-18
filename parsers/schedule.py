"""parsers/schedule.py — парсер расписания матчей со страницы баскетбола
Sports.ru (https://www.sports.ru/basketball/).

Чистая функция: (html_text, year) -> list[dict-матчей]. Без сети, без времени.

K3.4-fix (живой прогон 2026-12-18T06:58Z): реальный HTML страницы
минифицирован — почти весь в одну строку, поэтому прежний токен-парсер
(разбор по splitlines) возвращал 0 матчей. Теперь разбор ПОЗИЦИОННЫЙ:
маркеры (заголовок дня, прошедший счёт, разделитель «– : –») ищутся
регэкспами по всему тексту с \\s+ между элементами — это работает и на
минифицированном HTML, и на многострочной фикстуре.

Семантика:
  - заголовок дня («суббота 19 декабря») задаёт текущую игровую дату;
  - прошедший счёт («93 : 106») просто сдвигает курсор — пары с ним
    в расписание не попадают;
  - «– : –» замыкает пару: home — последний клубный токен до разделителя,
    away — клубный токен сразу после него (учитываются и двухсловные
    названия: «Новый Орлеан», «Голден Стэйт» через стемы CLUB_STEMS);
  - непонятый клуб -> пара отбрасывается (точность важнее полноты).

kickoff = полдень UTC игрового дня (точное время страница не отдаёт;
окно 72ч в match_links покрывает типовые вечерние старты с запасом —
это допущение, не факт). Год — параметр, вызывающий подставляет текущий
UTC-год. Перезапись schedule.jsonl каждый прогон: прошедшие дни уходят сами.
"""
from __future__ import annotations

import html as html_mod
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from nlp import triggers

_MONTHS_RU = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5,
              "июня": 6, "июля": 7, "августа": 8, "сентября": 9,
              "октября": 10, "ноября": 11, "декабря": 12}

# Заголовок дня: «суббота 19 декабря» / «пятница, 18 декабря».
# Без якорей ^$: работает и на минифицированном HTML.
_DAY_HEADER_RE = re.compile(
    r"(?:суббота|воскресенье|понедельник|вторник|среда|четверг|пятница)\s*,?\s*"
    r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа"
    r"|сентября|октября|ноября|декабря)",
    re.IGNORECASE)

# Будущий матч: «– : –» (тире/дефис/минус в любом начертании).
_SEP_UPCOMING_RE = re.compile(r"[–—−-]\s*:\s*[–—−-]")
# Прошедший матч: счёт «93 : 106» (а также метки времени «08:58» — вреда нет,
# они только сдвигают курсор).
_SEP_FINISHED_RE = re.compile(r"\d{1,3}\s*:\s*\d{1,3}")

# Слова-кандидаты в клуб: кириллица + дефис, с заглавной или строчной.
_CLUB_WORD_RE = re.compile(r"[А-ЯЁа-яё][А-ЯЁа-яё\-]*")
# Максимальный клубный «прогон» (одиночный токен с дефисами) для consumed.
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


def _kickoff(day: int, month: int, year: int) -> Optional[str]:
    """Полдень UTC игрового дня; невалидная дата (31 февраля) -> None."""
    try:
        datetime(year, month, day)
    except ValueError:
        return None
    return "%04d-%02d-%02dT12:00:00Z" % (year, month, day)


def _stem_for(lower_text: str) -> Tuple[Optional[str], str]:
    """Префиксный поиск стема клуба. -> (канон, стем) или (None, "")."""
    for stem in triggers._CLUB_STEM_ORDER:
        if lower_text.startswith(stem):
            return triggers.CLUB_STEMS[stem], stem
    return None, ""


def _club_before(text: str, lo: int, hi: int) -> Optional[str]:
    """Последний клубный токен (1-2 слова) перед разделителем.

    Двухсловный кандидат («Новый Орлеан») принимается, только если
    совпавший стем длиннее последнего слова (иначе «Юта Бруклин»
    превратилась бы в связку двух клубов).
    """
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
    """Клубный токен сразу после разделителя. -> (канон, позиция конца).

    consumed = максимум из длины стема и длины максимального прогона
    кириллицы+дефисов (чтобы «Оклахома-Сити» съедалась целиком).
    """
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
    """Будущие матчи страницы -> список {match_id, home, away, kickoff, league}.

    Позиционный разбор: маркеры по всему тексту, пары собираются курсором.
    Выход отсортирован по (kickoff, match_id), детерминирован.
    """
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
        # kind == "u": разделитель будущего матча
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
