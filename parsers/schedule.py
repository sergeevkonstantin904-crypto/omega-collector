"""parsers/schedule.py — парсер расписания матчей со страницы баскетбола
Sports.ru (https://www.sports.ru/basketball/).

Чистая функция: (html_text, year) -> list[dict-матчей]. Без сети, без времени.

K3.4: расписание нужно match_links (K3.3) для связки availability-записей
с матчами. Из страницы берутся ТОЛЬКО будущие матчи: пары вида
«Команда \n – : – \n Команда» (без счёта). Пары со счётом («93 : 106») —
прошедшие, отбрасываются. Точное время старта страница не отдаёт —
kickoff назначается полуднем UTC игрового дня (окно 72ч в match_links
покрывает типовые вечерние старты с запасом; это допущение, не факт).

Клубы канонизируются через triggers._canonical_club (словарь CLUB_STEMS):
«Оклахома-Сити» -> «Оклахома», «Голден Стэйт» -> «Голден Стэйт». Непонятый
клуб -> матч отбрасывается (точность важнее полноты, как в K3.2).

Год — параметр (секция «19 декабря» без года); вызывающий подставляет
текущий UTC-год. Рекомендуемая перезапись schedule.jsonl каждый прогон:
прошедшие дни уходят сами.
"""
from __future__ import annotations

import html as html_mod
import re
from typing import Dict, List, Optional, Tuple

from nlp import triggers

_MONTHS_RU = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5,
              "июня": 6, "июля": 7, "августа": 8, "сентября": 9,
              "октября": 10, "ноября": 11, "декабря": 12}

# Заголовок дня: «суббота 19 декабря» / «пятница 18 декабря».
_DAY_HEADER_RE = re.compile(
    r"суббота|воскресенье|понедельник|вторник|среда|четверг|пятница\s+"
    r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября"
    r"|октября|ноября|декабря)",
    re.IGNORECASE)

# Будущий матч: «Команда \n – : – \n Команда \n». Пары со счётом
# («93 : 106») не матчатся — цифры не входят в чередование [–-].
_PAIR_RE = re.compile(
    r"([А-ЯЁ][а-яёА-ЯЁ \-]{1,29}?)\s*[–\-]\s*:\s*[–\-]\s*\n\s*"
    r"([А-ЯЁ][а-яёА-ЯЁ \-]{1,29}?)\s*\n",
    re.M)


def _plain(s: str) -> str:
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    return html_mod.unescape(re.sub(r"<[^>]+>", " ", s))


def _slug(club: str) -> str:
    """Каноническое имя -> латинский slug для match_id."""
    s = triggers.translit((club or "").lower())
    s = re.sub(r"[^a-z-]+", "-", s)
    return re.sub(r"-+", "-", s).strip("-") or "x"


def _parse_day(m) -> Optional[Tuple[int, int]]:
    day, mon_ru = int(m.group(1)), m.group(2).lower()
    month = _MONTHS_RU.get(mon_ru)
    return (day, month) if month else None


def parse_sportsru_schedule(html_text: str, year: int = 2026) -> List[Dict]:
    """Будущие матчи страницы -> список {match_id, home, away, kickoff, league}.

    Пары группируются под ближайшим выше по тексту заголовком дня.
    Прошедшие (со счётом) и матчи с непонятым/одинаковым клубом — пропуск.
    Выход отсортирован по (kickoff, match_id), детерминирован.
    """
    text = _plain(html_text)
    marks = []
    for m in _DAY_HEADER_RE.finditer(text):
        marks.append((m.start(), "d", m))
    for m in _PAIR_RE.finditer(text):
        marks.append((m.start(), "p", m))
    marks.sort(key=lambda x: x[0])

    cur_day: Optional[Tuple[int, int]] = None
    out = []
    for _, kind, m in marks:
        if kind == "d":
            cur_day = _parse_day(m)
            continue
        if cur_day is None:
            continue
        home = triggers._canonical_club(m.group(1))
        away = triggers._canonical_club(m.group(2))
        if not home or not away or home == away:
            continue
        day, month = cur_day
        kickoff = "%04d-%02d-%02dT12:00:00Z" % (year, month, day)
        match_id = "nba-%04d%02d%02d-%s-%s" % (year, month, day,
                                               _slug(home), _slug(away))
        out.append({"match_id": match_id, "home": home, "away": away,
                    "kickoff": kickoff, "league": "NBA"})
    out.sort(key=lambda x: (x["kickoff"], x["match_id"]))
    return out
