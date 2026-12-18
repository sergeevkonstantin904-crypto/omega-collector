"""nlp/triggers.py — классификация событий и транслитерация имён.

Чистые функции: без сети, без времени, без случайности.

Важно: порядок правил имеет значение — отрицания («не в заявке») проверяются
раньше общего паттерна заявки («в заявке»), иначе «не в заявке» классифицируется
как roster_in.

Живой слой (live): classify_live и extract_player_any включаются ТОЛЬКО
там, где основной слой вернул unknown/пустое имя. Поведение на фикстурах
не меняется: всё, что классифицировалось и извлекалось раньше,
классифицируется и извлекается так же.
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

# --- Живой слой: правила только для previously-unknown ----------------------

# roster_in раньше injury: «вернётся после травмы» — это возвращение.
_LIVE_RULES: List[Tuple[str, re.Pattern]] = [
    (EVENT_ROSTER_IN, re.compile(
        r"верн[её]тся\s+в\s+состав|вернулся\s+в\s+состав|"
        r"включ[её]н\s+в\s+заявку|снова\s+тренируется\s+с\s+командой|"
        r"приступил\s+к\s+тренировкам", re.IGNORECASE)),
    (EVENT_ROSTER_OUT, re.compile(
        r"дисквалифиц|отстран[её]н|не\s+включ[её]н\s+в\s+заявку|"
        r"покинул\s+команду", re.IGNORECASE)),
    (EVENT_INJURY, re.compile(
        r"не\s+сыграет|не\s+сыгра\w+|из-за\s+травм|из-за\s+проблем|"
        r"выбыл|повредил|перен[её]с\s+операцию|пропустит|пропуст\w+|"
        r"травмирован|вне\s+игры|лечение\s+займёт", re.IGNORECASE)),
]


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


def classify_live(text: str) -> str:
    """Живой слой: основной классификатор первым, живые правила — дозаполнение.

    Всё, что основной слой уже классифицировал, остаётся как было —
    fixture-контракты не сдвигаются ни на одно значение.
    """
    t = text or ""
    base = classify_event(t)
    if base != EVENT_UNKNOWN:
        return base
    for label, rx in _LIVE_RULES:
        if rx.search(t):
            return label
    return EVENT_UNKNOWN


# --- Извлечение игрока: основной слой + живой слой ---------------------------

HTML_TAG = re.compile(r"<[^>]+>")

PLAYER_TRIGGER_RE = re.compile(
    r"^\s*([\u0410-\u042f\u0401\u0430-\u044f\u0451\w][\w\u0430-\u044f\u0451\u0410-\u042f\u0401 -]{1,40}?)"
    r"\s+(?:\u043f\u0440\u043e\u043f\u0443\u0441\u0442\u0438\u0442|\u0442\u0440\u0430\u0432\u043c|\u0442\u0440\u0430\u0432\u043c\u0438\u0440\u043e\u0432\u0430\u043d|\u0432\u043d\u0435 \u0441\u0442\u0440\u043e\u044f|\u043d\u0435 \u0432 \u0437\u0430\u044f\u0432\u043a\u0435|\u043d\u0435 \u0432\u043e\u0448[\u0435\u0451]\u043b|\u0432\u0435\u0440\u043d\u0443\u043b\u0441\u044f|\u0434\u043e\u0431\u0430\u0432\u043b\u0435\u043d|\u043e\u0441\u0442\u0430\u043b\u0441\u044f|listed|ruled|added|returns|out with|will miss)\b",
    re.IGNORECASE,
)

# Клубы/команды/города, часто стоящие в кавычках — не имена игроков.
# Список открытый: пополняется по факту, если классификатор начнёт
# принимать клуб за игрока (увидим в translit_pending.txt).
_TEAM_STOP = frozenset({
    "зенит", "спартак", "цска", "динамо", "локомотив", "краснодар", "ростов",
    "урал", "ахмат", "сочи", "рубин", "крылья", "балтика", "факел", "парнас",
    "ак барс", "металлург", "магнитка", "авангард", "салават", "юлаев",
    "трактор", "ска", "северсталь", "адмирал", "амур", "барыс", "нефтехимик",
    "акрон", "спартак москвы", "торпедо", "витязь", "куньлунь",
    "бавария", "баварцы", "реал", "барселона", "атлетико", "манчестер",
    "ливерпуль", "арсенал", "челси", "тоттенхэм", "сити", "юнайтед",
    "ювентус", "интер", "милан", "наполи", "рома", "лацио", "аталянт",
    "байер", "дортмунд", "псж", "лилль", "тампа", "тампы", "тэйксперс",
    "лейкерс", "вокерс", "кливленд", "бостон", "милуоки", "финикс", "даллас",
    "майами", "денвер", "оклахома", "миннесота", "уникс", "парма", "енисей",
    "самара", "нян", "маккаби", "фенербахче", "панатинаикос", "олимпиакос",
    "сборная", "сборной",
})

# Слова-не-имена: должности, общие существительные, служебные слова.
_WORD_STOP = frozenset({
    "клуб", "команда", "тренер", "игрок", "игрока", "матч", "матча",
    "сезон", "сезона", "лига", "сегодня", "новости", "новость", "промо",
    "реклама", "хоккей", "футбол", "баскетбол", "турнир", "стадион",
    "президент", "гендиректор", "штаб", "состав", "заявка", "травма",
    "травмы", "травму", "трансфер", "контракт", "дисквалификация",
    "интервью", "комментарий", "обзор", "прогноз", "ставки", "итоги",
    "тур", "туры", "раунд", "плей-офф", "плейофф", "драфт", "трансляция",
    "группа", "встреча", "камбэк", "дебют", "продление", "контракта",
})

_QUOTED_RE = re.compile(r"«([^»]{2,40})»")

# Имя непосредственно перед глаголом-триггером («Кучеров может вернуться»).
_VERB_RE = (r"(?:может\s+)?(?:пропуст\w+|не\s+сыгра\w+|выбыл\w*|"
            r"травмирован\w*|получил\s+травм\w*|повредил\w*|верн\w+|"
            r"дисквалифиц\w*|отстран\w*|включ\w+|приступил)")
_VERB_BEFORE_RE = re.compile(
    r"\b([А-ЯЁA-Z][а-яёa-z-]{2,}(?:\s+[А-ЯЁA-Z][а-яёa-z-]{2,})?)\s+" + _VERB_RE,
    re.IGNORECASE,
)
# Имя сразу после глагола («травмой выбыл Олисе» — редкая, но живая форма).
_VERB_AFTER_RE = re.compile(
    _VERB_RE + r"\s+((?:не\s+)?[А-ЯЁA-Z][а-яёa-z-]{2,}(?:\s+[А-ЯЁA-Z][а-яёa-z-]{2,})?)",
    re.IGNORECASE,
)


def extract_player(text: str) -> str:
    m = PLAYER_TRIGGER_RE.match(text or "")
    return m.group(1).strip() if m else ""


def _ok_name(cand: str) -> bool:
    c = (cand or "").strip()
    if not c or c.lower() in _TEAM_STOP or c.lower() in _WORD_STOP:
        return False
    words = c.split()
    if not 1 <= len(words) <= 2:
        return False
    for w in words:
        if not re.match(r"^[А-ЯЁA-Z][а-яёa-z-]{2,}$", w):
            return False
    return True


def extract_player_any(text: str) -> str:
    """Живое извлечение игрока: основной слой первым, затем эвристики.

    Порядок: 1) PLAYER_TRIGGER_RE (fixture-контракт), 2) имя у глагола,
    3) имя в кавычках-ёлочках вне стоп-списка клубов.
    Ничего не нашлось — пустая строка (запись отбракует run_collect).
    """
    t = (text or "").strip()
    base = extract_player(t)
    if base:
        return base
    m = _VERB_BEFORE_RE.search(t) or _VERB_AFTER_RE.search(t)
    if m:
        cand = m.group(1).strip()
        if _ok_name(cand):
            return cand
    for cand in _QUOTED_RE.findall(t):
        if _ok_name(cand):
            return cand
    return ""
