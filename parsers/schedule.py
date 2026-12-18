"""parsers/schedule.py — парсер расписания матчей со страницы баскетбола
Sports.ru (https://www.sports.ru/basketball/).

Чистая функция: (html_text, year) -> list[dict-матчей]. Без сети, без времени.

K3.4: расписание нужно match_links (K3.3) для связки availability-записей
с матчами. Из страницы берутся ТОЛЬКО будущие матчи: пары вида
«Команда / – : – / Команда» (без счёта). Пары со счётом («100 : 108») —
прошедшие, отбрасываются: их клубы не должны попадать в будущие пары,
поэтому парсер разбирает страницу по токенам-строкам и «съедает» соседей
прошедшего счёта (см. цикл в parse_sportsru_schedule). Точное время старта
страница не отдаёт — kickoff назначается полуднем UTC игрового дня
(окно 72ч в match_links покрывает типовые вечерние старты с запасом;
это допущение, не факт).

Клубы канонизируются через triggers._canonical_club (словарь CLUB_STEMS):
«Оклахома-Сити» -> «Оклахома», «Голден Стэйт» -> «Голден Стэйт». Непонятый
клуб -> матч отбрасывается (точность важнее полноты, как в K3.2).

Год — параметр (секция «19 декабря» без года); вызывающий подставляет
текущий UTC-год. Рекомендуемая перезапись schedule.jsonl каждый прогон:
прошедшие дни уходят сами.

Ограничение: страница может содержать календари других баскетбольных
турниров (ВТБ, Евролига) — известные клубы оттуда получат league="NBA"
ошибочно. Это известная неточность; фильтр по турниру — следующая
итерация, если живой прогон покажет примеси.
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

# Заголовок дня — ровно одна строка: «суббота 19 декабря». Якоря ^$:
# совпадение только на целом токене (строке после strip).
_DAY_HEADER_RE = re.compile(
    r"^(?:суббота|воскресенье|понедельник|вторник|среда|четверг|пятница)\s+"
    r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа"
    r"|сентября|октября|ноября|декабря)$",
    re.IGNORECASE)

# Будущий матч: отдельная строка «– : –» (тире/дефис в любом начертании).
_SEP_UPCOMING_RE = re.compile(r"^[–—-]\s*:\s*[–—-]$")
# Прошедший матч: отдельная строка со счётом «100 : 108».
_SEP_FINISHED_RE = re.compile(r"^\d{1,3}\s*:\s*\d{1,3}$")
# Токен-клуб: с заглавной буквы, кириллица/пробел/дефис, до 30 символов.
# Строки длиннее, с цифрами, с двоеточием («08:58Видео...») не матчатся.
_CLUB_TOKEN_RE = re.compile(r"^[А-ЯЁ][А-ЯЁа-яё \-]{1,29}$")


def _plain(s: str) -> List[str]:
    """HTML -> список непустых строк-токенов (strip каждой строки)."""
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    text = html_mod.unescape(re.sub(r"<[^>]+>", " ", s))
    return [line.strip() for line in text.splitlines() if line.strip()]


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


def parse_sportsru_schedule(html_text: str, year: int = 2026) -> List[Dict]:
    """Будущие матчи страницы -> список {match_id, home, away, kickoff, league}.

    Разбор по токенам-строкам:
      - заголовок дня задаёт текущую игровую дату (и сбрасывает pending);
      - токен-клуб становится pending (кандидатом в home);
      - второй клуб подряд замещает pending (так заканчиваются прошедшие
        пары: «Торонто, 93:106, Сан-Антонио, Мемфис, ...» — Сан-Антонио
        был away предыдущей пары, Мемфис — home следующей);
      - прошедший счёт («93 : 106») сбрасывает pending — его клубы в
        будущие пары не попадают;
      - «– : –» замыкает пару (pending, следующий клуб) и перепрыгивает
        через него (away текущей пары не становится home следующей);
      - непонятый клуб -> пара отбрасывается.
    Выход отсортирован по (kickoff, match_id), детерминирован.
    """
    tokens = _plain(html_text)
    cur_day: Optional[Tuple[int, int]] = None
    pending: Optional[str] = None
    out: List[Dict] = []
    seen = set()
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i]
        m = _DAY_HEADER_RE.match(t.lower())
        if m:
            day, month = int(m.group(1)), _MONTHS_RU[m.group(2)]
            cur_day = (day, month)
            pending = None
            i += 1
            continue
        if _SEP_UPCOMING_RE.fullmatch(t):
            nxt = tokens[i + 1] if i + 1 < n else ""
            if (pending is not None and cur_day is not None
                    and _CLUB_TOKEN_RE.fullmatch(nxt)):
                home = triggers._canonical_club(pending)
                away = triggers._canonical_club(nxt)
                ko = _kickoff(cur_day[0], cur_day[1], year)
                if home and away and home != away and ko:
                    mid = "nba-%s-%s-%s" % (ko[:10].replace("-", ""),
                                            _slug(home), _slug(away))
                    if mid not in seen:
                        seen.add(mid)
                        out.append({"match_id": mid, "home": home,
                                    "away": away, "kickoff": ko,
                                    "league": "NBA"})
                i += 2
                pending = None
            else:
                pending = None
                i += 1
            continue
        if _SEP_FINISHED_RE.fullmatch(t):
            pending = None
            i += 1
            continue
        if _CLUB_TOKEN_RE.fullmatch(t):
            pending = t
        i += 1
    out.sort(key=lambda x: (x["kickoff"], x["match_id"]))
    return out
