"""nlp/triggers.py — классификация событий и транслитерация имён.

Чистые функции: без сети, без времени, без случайности.

Важно: порядок правил имеет значение — отрицания («не в заявке») проверяются
раньше общего паттерна заявки («в заявке»), иначе «не в заявке» классифицируется
как roster_in.

Живой слой (live): classify_live и extract_player_any включаются ТОЛЬКО
там, где основной слой вернул unknown/пустое имя. Поведение на фикстурах
не меняется: всё, что классифицировалось и извлекалось раньше,
классифицируется и извлекается так же.

K3.1-M+1 (чистка атрибуции, по живому прогону 2026-12-18T04:50Z):
  - _TEAM_STOP пополнен НБА/НХЛ-географией (Калгари, Филадельфия, Тампы...);
  - _VERB_RE дополнен «провел/сыграл матч» и «может сыграть» — имя у глагола
    извлекается и в возвратных заголовках;
  - refine_event: возврат после травмы — НЕ недоступность (roster_in),
    склейка «возврат + out-сигнал» -> unknown (skip в run_collect).
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

# --- Транслитерация -------------------------------------------------------

_CYR_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

KNOWN_MAP = {"швед": "Shved"}  # швед -> Shved

_CYR_RE = re.compile(r"[а-яёА-ЯЁ]")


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
    (EVENT_PREVIEW_DISABLED, re.compile(r"превью\s+отключен", re.IGNORECASE)),
    (EVENT_ROSTER_OUT, re.compile(r"не\s+вош[её]л\s+в\s+заявку|не\s+в\s+заявке|остался\s+в\s+запасе", re.IGNORECASE)),
    (EVENT_ROSTER_OUT, re.compile(r"\bruled out\b|\bnot in the roster\b|\bremoved from\b", re.IGNORECASE)),
    (EVENT_ROSTER_IN, re.compile(r"вош[её]л\s+в\s+заявку|добавлен\s+в\s+заявку|вернулся\s+в\s+состав", re.IGNORECASE)),
    (EVENT_ROSTER_IN, re.compile(r"\breturns to\b|\badded to\b|\blisted in\b", re.IGNORECASE)),
    (EVENT_INJURY, re.compile(r"травм|поврежден|вне\s+строя", re.IGNORECASE)),
    (EVENT_INJURY, re.compile(r"\binjur|\bout with\b|\bwill miss\b", re.IGNORECASE)),
]

# Правила ВТБ: свой порядок, «не в заявке» — раньше «в заявке».
_VTB_RULES: List[Tuple[str, re.Pattern]] = [
    (EVENT_ROSTER_OUT, re.compile(r"не\s+в\s+заявке\s+ВТБ|не\s+вош[её]л\s+в\s+заявку\s+ВТБ", re.IGNORECASE)),
    (EVENT_ROSTER_IN, re.compile(r"вернулся\s+в\s+состав\s+ВТБ|в\s+заявке\s+ВТБ", re.IGNORECASE)),
    (EVENT_INJURY, re.compile(r"травм|поврежден|вне\s+строя", re.IGNORECASE)),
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

# --- Refine: возврат после травмы — НЕ недоступность -------------------------

# K5.3: AVAIL_WEIGHT держит только веса недоступности («out»/«doubtful»).
# «Провел 1-й матч после травмы» / «может сыграть» — игрок ДОСТУПЕН: база
# ловит слово «травм» и ставит injury, refine снимает ложную недоступность.
# Если в тексте одновременно есть возврат и явный out-сигнал (склеенные
# заголовки, живой прогон 2026-12-18: «Кучеров может сыграть… Василевский
# не выйдет») — атрибуция неоднозначна -> unknown (skip в run_collect).
_RETURN_RE = re.compile(
    r"провел\s+(?:первый\s+|1-?й\s+)?матч|"
    r"сыграл\s+(?:первый\s+|1-?й\s+)?матч|"
    r"может\s+сыграть|вернулся\s+после\s+травм|восстановился|"
    r"вернулся\s+в\s+строй|back\s+in\s+the\s+lineup|"
    r"returned\s+from\s+injur", re.IGNORECASE)

_OUT_SIGNAL_RE = re.compile(
    r"не\s+выйдет\b|не\s+сыграет\b|не\s+в\s+заявке|"
    r"не\s+вош[её]л\s+в\s+заявку|пропустит\b|выбыл\b|вне\s+строя|"
    r"вне\s+игры|ruled\s+out|will\s+miss|out\s+with", re.IGNORECASE)


def refine_event(event: str, text: str) -> str:
    """Живой слой поверх базовой классификации (входит только в injury).

    Возврат («провел матч после травмы», «может сыграть», «вернулся после
    травмы») -> roster_in. Возврат + out-сигнал в одном тексте -> unknown
    (запись уйдёт в skip, в ядро не попадёт). Фикстуры не задеваются:
    их тексты не содержат пар «возврат + недоступность».
    """
    t = text or ""
    if event != EVENT_INJURY:
        return event
    if not _RETURN_RE.search(t):
        return event
    if _OUT_SIGNAL_RE.search(t):
        return EVENT_UNKNOWN
    return EVENT_ROSTER_IN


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
    r"^\s*([А-ЯЁA-Zа-яё\w][\wа-яёА-ЯЁ -]{1,40}?)"
    r"\s+(?:пропустит|травм|травмирован|вне строя|не в заявке|не вош[её]л|вернулся|добавлен|остался|listed|ruled|added|returns|out with|will miss)\b",
    re.IGNORECASE,
)

# Клубы/команды/города, часто стоящие в кавычках — не имена игроков.
# Список открытый: пополняется по факту живых прогонов (аудит records.jsonl).
_TEAM_STOP = frozenset({
    "зенит", "спартак", "цска", "динамо", "локомотив", "краснодар", "ростов",
    "урал", "ахмат", "сочи", "рубин", "крылья", "балтика", "факел", "парнас",
    "ак барс", "металлург", "магнитка", "авангард", "салават", "юлаев",
    "трактор", "ска", "северсталь", "адмирал", "амур", "барыс", "нефтехимик",
    "акрон", "спартак москвы", "торпедо", "витязь", "куньлунь",
    "бавария", "баварцы", "реал", "барселона", "атлетико", "манчестер",
    "ливерпуль", "арсенал", "челси", "тоттенхэм", "сити", "юнайтед",
    "ювентус", "интер", "милан", "наполи", "рома", "лацио", "аталянт",
    "байер", "дортмунд", "псж", "лилль", "коринтианс", "коринтианса",
    "тампа", "тампы", "тэйксперс", "калгари", "эдмонтон", "вегас",
    "колорадо", "торонто", "монреаль", "вашингтон", "филадельфия", "флорида",
    "буффало", "детройт", "оттава", "виннипег", "сан-хосе", "аннахайм",
    "анахайм", "сент-луис", "нэшвилл", "сиэтл", "каролина", "питтсбург",
    "коламбус", "нью-йорк", "нью-джерси", "лейкерс", "вокерс", "кливленд",
    "бостон", "милуоки", "финикс", "даллас", "майами", "денвер", "оклахома",
    "миннесота", "уникс", "парма", "енисей", "самара", "нян", "маккаби",
    "фенербахче", "панатинаикос", "олимпиакос", "бруклин", "клипперс",
    "сакраменто", "орландо", "индиана", "шарлотт", "атланта", "нью-орлеан",
    "пеликанс", "юта", "портленд", "чикаго", "мемфис", "голден",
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
    "нападающий", "защитник", "вратарь", "форвард", "хавбек",
    "полузащитник", "голкипер",
})

_QUOTED_RE = re.compile(r"«([^»]{2,40})»")

# Имя непосредственно перед глаголом-триггером («Кучеров может вернуться»).
_VERB_RE = (r"(?:может\s+)?(?:пропуст\w+|не\s+сыгра\w+|выбыл\w*|"
            r"травмирован\w*|получил\s+травм\w*|повредил\w*|верн\w+|"
            r"дисквалифиц\w*|отстран\w*|включ\w+|приступил|"
            r"провел\s+(?:первый\s+|1-?й\s+)?матч|"
            r"сыграл\s+(?:первый\s+|1-?й\s+)?матч|может\s+сыграть)")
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
