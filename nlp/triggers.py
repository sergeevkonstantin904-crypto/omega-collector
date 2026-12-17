"""nlp/triggers.py — классификация событий и транслитерация имён.

Чистые функции: без сети, без времени, без случайности.

Важно: порядок правил имеет значение — отрицания («не в заявке») проверяются
раньше общего паттерна заявки («в заявке»), иначе «не в заявке» классифицируется
как roster_in.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

# --- Транслитерация -------------------------------------------------------

_CYR_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "\u0451": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

KNOWN_MAP = {"\u0448\u0432\u0435\u0434": "Shved"}  # швед -> Shved

_CYR_RE = re.compile(r"[\u0430-\u044f\u0451\u0410-\u042f\u0401]")


def is_cyrillic(text: str) -> bool:
    return bool(_CYR_RE.search(text or ""))


def _case_like(src: str, dst: str) -> str:
    if src.isupper():
        return dst.upper()
    if src[:1].isupper():
        return dst[:1].upper() + dst[1:]
    return dst


def translit(text: str) -> str:
    """Посимвольная транслитерация с учётом регистра."""
    if not is_cyrillic(text):
        return text
    out = []
    for ch in text:
        low = ch.lower()
        if low in _CYR_TO_LAT:
            out.append(_case_like(ch, _CYR_TO_LAT[low]))
        else:
            out.append(ch)
    return "".join(out)


def known_match(token: str) -> Optional[str]:
    return KNOWN_MAP.get((token or "").lower().strip())


def needs_translit(name: str) -> bool:
    """True, если имя кириллическое и без известного соответствия."""
    n = (name or "").strip()
    return bool(n) and is_cyrillic(n) and known_match(n) is None


# --- Классификация событий -------------------------------------------------

EVENT_INJURY = "injury"
EVENT_ROSTER_OUT = "roster_out"
EVENT_ROSTER_IN = "roster_in"
EVENT_PREVIEW_DISABLED = "preview_disabled"
EVENT_UNKNOWN = "unknown"

# Порядок правил важен: отрицания — раньше общего паттерна заявки.
_RULES: List[Tuple[str, re.Pattern]] = [
    (EVENT_PREVIEW_DISABLED, re.compile(r"\u043f\u0440\u0435\u0432\u044c\u044e\s+\u043e\u0442\u043a\u043b\u044e\u0447\u0435\u043d", re.IGNORECASE)),
    (EVENT_ROSTER_OUT, re.compile(r"\u043d\u0435\s+\u0432\u043e\u0448[\u0435\u0451]\u043b\s+\u0432\s+\u0437\u0430\u044f\u0432\u043a\u0443|\u043d\u0435\s+\u0432\s+\u0437\u0430\u044f\u0432\u043a\u0435|\u043e\u0441\u0442\u0430\u043b\u0441\u044f\s+\u0432\s+\u0437\u0430\u043f\u0430\u0441\u0435", re.IGNORECASE)),
    (EVENT_ROSTER_OUT, re.compile(r"\bruled out\b|\bnot in the roster\b|\bremoved from\b", re.IGNORECASE)),
    (EVENT_ROSTER_IN, re.compile(r"\u0432\u043e\u0448[\u0435\u0451]\u043b\s+\u0432\s+\u0437\u0430\u044f\u0432\u043a\u0443|\u0434\u043e\u0431\u0430\u0432\u043b\u0435\u043d\s+\u0432\s+\u0437\u0430\u044f\u0432\u043a\u0443|\u0432\u0435\u0440\u043d\u0443\u043b\u0441\u044f\s+\u0432\s+\u0441\u043e\u0441\u0442\u0430\u0432", re.IGNORECASE)),
    (EVENT_ROSTER_IN, re.compile(r"\breturns to\b|\badded to\b|\blisted in\b", re.IGNORECASE)),
    (EVENT_INJURY, re.compile(r"\u0442\u0440\u0430\u0432\u043c|\u043f\u043e\u0432\u0440\u0435\u0436\u0434\u0435\u043d|\u0432\u043d\u0435\s+\u0441\u0442\u0440\u043e\u044f", re.IGNORECASE)),
    (EVENT_INJURY, re.compile(r"\binjur|\bout with\b|\bwill miss\b", re.IGNORECASE)),
]

# Правила ВТБ: свой порядок, «не в заявке» — раньше «в заявке».
_VTB_RULES: List[Tuple[str, re.Pattern]] = [
    (EVENT_ROSTER_OUT, re.compile(r"\u043d\u0435\s+\u0432\s+\u0437\u0430\u044f\u0432\u043a\u0435\s+\u0412\u0422\u0411|\u043d\u0435\s+\u0432\u043e\u0448[\u0435\u0451]\u043b\s+\u0432\s+\u0437\u0430\u044f\u0432\u043a\u0443\s+\u0412\u0422\u0411", re.IGNORECASE)),
    (EVENT_ROSTER_IN, re.compile(r"\u0432\u0435\u0440\u043d\u0443\u043b\u0441\u044f\s+\u0432\s+\u0441\u043e\u0441\u0442\u0430\u0432\s+\u0412\u0422\u0411|\u0432\s+\u0437\u0430\u044f\u0432\u043a\u0435\s+\u0412\u0422\u0411", re.IGNORECASE)),
    (EVENT_INJURY, re.compile(r"\u0442\u0440\u0430\u0432\u043c|\u043f\u043e\u0432\u0440\u0435\u0436\u0434\u0435\u043d|\u0432\u043d\u0435\s+\u0441\u0442\u0440\u043e\u044f", re.IGNORECASE)),
]

HTML_TAG = re.compile(r"<[^>]+>")

PLAYER_TRIGGER_RE = re.compile(
    r"^\s*([\u0410-\u042f\u0401\u0430-\u044f\u0451\w][\w\u0430-\u044f\u0451\u0410-\u042f\u0401 -]{1,40}?)"
    r"\s+(?:\u043f\u0440\u043e\u043f\u0443\u0441\u0442\u0438\u0442|\u0442\u0440\u0430\u0432\u043c|\u0442\u0440\u0430\u0432\u043c\u0438\u0440\u043e\u0432\u0430\u043d|\u0432\u043d\u0435 \u0441\u0442\u0440\u043e\u044f|\u043d\u0435 \u0432 \u0437\u0430\u044f\u0432\u043a\u0435|\u043d\u0435 \u0432\u043e\u0448[\u0435\u0451]\u043b|\u0432\u0435\u0440\u043d\u0443\u043b\u0441\u044f|\u0434\u043e\u0431\u0430\u0432\u043b\u0435\u043d|\u043e\u0441\u0442\u0430\u043b\u0441\u044f|listed|ruled|added|returns|out with|will miss)\b",
    re.IGNORECASE,
)


def classify_event(text: str) -> str:
    t = text or ""
    for label, rx in _RULES:
        if rx.search(t):
            return label
    return EVENT_UNKNOWN


def classify_vtb(text: str) -> str:
    """Классификация для ВТБ-канала: «не в заявке» раньше «в заявке»."""
    t = text or ""
    for label, rx in _VTB_RULES:
        if rx.search(t):
            return label
    return classify_event(t)
