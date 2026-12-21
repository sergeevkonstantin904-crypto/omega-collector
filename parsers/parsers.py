"""parsers/parsers.py — парсеры источников omega-collector v2.

Каждый парсер — чистая функция: (html_text) -> list[dict-записей].
Ошибки формата (битые метки времени, пустые тексты) -> ParseError.
Без сети, без случайности.

Двухслойная схема:
  1) класс-паттерны фикстур — детерминированный путь для SC-контрактов;
  2) живой fallback по фактической структуре страниц.
Все записи проходят через _liveize: событие, игрок и клуб дозаполняются
живым слоем triggers (classify_live / extract_player_any / extract_club)
только там, где основной слой вернул unknown/пустоту. Фикстуры не меняются.

K3.1-M+1: strip_tail (хвосты «| N» до text_hash), refine_event.
K3.2: _liveize заполняет team через extract_club (точность важнее полноты).

K3.5-fix1 (клоны): strip_tail расширен — «| N», «показать больше…»,
  «Архив новостей…», приклеенное время перед кавычками соседней новости,
  голые счётчики в хвосте («…колена 5»). Один заголовок = одна запись.
K3.5-fix2 (роль-паттерн): _enhance_roles — «роль «Клуб» Имя»,
  «Имя («Клуб»)», ««Клуб» лишился/ась Имя», bare «матч «Клуба»»,
  ««Клуб» ожидает». Соперник («с «Клубом»», «против «Клуба»») не
  атрибутируется как свой клуб. Гвард: имя клуба в поле player очищается.
K3.5-fix3 (дедуп): текст нормализуется strip_tail до text_hash — ключ
  стабилен между прогонами, клоны гасятся без изменений dedup.py.
K3.5-fix2b: клубные словари локальные (triggers.club_norm/KNOWN_CLUBS в
  репозитории нет — AttributeError на GATE 65e077f); getattr-путь оставлен.
"""
from __future__ import annotations

import html as html_mod
import re
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List

from nlp import triggers


class ParseError(Exception):
    pass


_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

_MONTHS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
           "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}

_STOP = ("реклама", "промо", "все новости", "показать ещё", "главные новости",
         "все статьи", "матч-центр", "меню", "подписаться", "уведомления",
         "смотреть онлайн", "прямая трансляция", "ставки", "все результаты")

# K3.5-fix1: lookahead рвёт склейку и на кавычке « — соседняя новость
# («20:10 «Баскония»…») становится отдельной записью, а не хвостом чужой.
_TIME_TITLE = re.compile(
    r"(\d{2}:\d{2})\s+(.+?)(?=\s*\d{2}:\d{2}\s+[А-ЯЁA-Z«]|\Z)", re.S)

# K3.5-fix1: семейство хвостов ленты, отрезается ДО text_hash.
_TAIL_COUNTER = re.compile(r"\s*\|\s*\d+.*$", re.S)        # «… | 7» + хвост
_TAIL_GLUED = re.compile(r"\s+\d{1,2}:\d{2}\s*«.*$", re.S) # «… 13 23:15 «Партизан»…»
_TAIL_SHOWMORE = re.compile(r"\s*показать больше.*$", re.S)
_TAIL_ARCHIVE = re.compile(r"\s*Архив новостей.*$", re.S)
_TAIL_BARENUM = re.compile(r"(?:\s+\d{1,3})+$")             # «…колена 5»


def _clean(s: str) -> str:
    return triggers.HTML_TAG.sub("", s or "").strip()


def _plain(s: str) -> str:
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    return html_mod.unescape(re.sub(r"<[^>]+>", " ", s))


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


_GLUE_MIN_POS = 40  # приклеенный хвост всегда стоит после длинного заголовка


def strip_tail(text: str) -> str:
    """K3.5-fix1: отрезает счётчики комментариев, приклеенные чужие заголовки
    и голые счётчики в хвосте. Применяется ДО text_hash — ключ дедупа
    становится стабильным между прогонами (K3.5-fix3).

    _TAIL_GLUED применяется позиционно (>= _GLUE_MIN_POS): метка времени
    в начале заголовка источника («Рубрика 14:34 «Интер»…») — легитимна,
    резать её нельзя; приклеенный следом заголовок — всегда после длинного
    текста предыдущей новости."""
    t = text or ""
    for rx in (_TAIL_COUNTER, _TAIL_SHOWMORE, _TAIL_ARCHIVE):
        t = rx.sub("", t)
    m = _TAIL_GLUED.search(t)
    if m and m.start() >= _GLUE_MIN_POS:
        t = t[:m.start()]
    t = _TAIL_BARENUM.sub("", t)
    return t.strip()


# K3.5-fix2: роль-паттерны. Порядок важен: специфичные раньше общих.
_ROLE_CLUB_NAME = re.compile(
    r"(?:защитник|защитника|нападающий|нападающего|центровой|центрового|"
    r"форвард|форварда|полузащитник|полузащитника)\s+«([^»]+)»\s+"
    r"([А-ЯЁA-Z][\wа-яё\-']*(?:\s+[А-ЯЁA-Z][\wа-яё\-']*)*)", re.I)
_ROLE_CLUB_LOST = re.compile(
    r"«([^»]+)»\s+лишил(?:ся|ась)\s+"
    r"([А-ЯЁA-Z][\wа-яё\-']*(?:\s+[А-ЯЁA-Z][\wа-яё\-']*)*)")
_ROLE_NAME_CLUB = re.compile(
    r"([А-ЯЁA-Z][\wа-яё\-']*(?:\s+[А-ЯЁA-Z][\wа-яё\-']*)*)\s*\((«[^»]+»)\)")
_ROLE_CLUB_EXPECTS = re.compile(r"«([^»]+)»\s+ожидает")
_ROLE_MATCH_QUOTED = re.compile(r"матч\s+«([^»]+)»")

# K3.5-fix2b: клубные словари — локальные, без зависимости от nlp.triggers.
# (если позже в triggers появятся club_norm/KNOWN_CLUBS — getattr-путь
#  подхватит их автоматически.)
_CLUB_NORM = {  # встреченные в лентах формы -> канон
    "Милана": "Милан", "Милане": "Милан", "Милан": "Милан",
    "Денвером": "Денвер", "Денвера": "Денвер", "Денвер": "Денвер",
    "Кливлендом": "Кливленд", "Кливленда": "Кливленд", "Кливленд": "Кливленд",
    "Ютой": "Юта", "Юты": "Юта",
    "Тампы": "Тампа", "Тампой": "Тампа", "Тампа": "Тампа",
    "Торонто": "Торонто", "Орландо": "Орландо", "Калгари": "Калгари",
    "Тандер": "Тандер",
    "Басконии": "Баскония", "Баскония": "Баскония",
    "Бешикташа": "Бешикташ", "Бешикташ": "Бешикташ",
    "Панатинаикоса": "Панатинаикос", "Панатинаикос": "Панатинаикос",
    "Филадельфии": "Филадельфия", "Филадельфией": "Филадельфия",
    "УНИКСа": "УНИКС", "УНИКС": "УНИКС",
    "Сиэтлом": "Сиэтл", "Сиэтла": "Сиэтл",
    "Каролины": "Каролина",
    "Шарлотта": "Шарлотт", "Шарлотт": "Шарлотт",
    "Дубая": "Дубай", "Дубаем": "Дубай",
    "Наполи": "Наполи", "Коринтианса": "Коринтианс",
}
_CLUB_WORDS = set(_CLUB_NORM) | set(_CLUB_NORM.values())

_STOP_NAME = {"после", "из-за", "на", "в", "до", "за", "и", "с", "к", "от"}


def _club_norm(name: str) -> str:
    fn = getattr(triggers, "club_norm", None)
    if fn is not None:
        return fn(name)
    w = (name or "").strip().strip("«»").strip()
    return _CLUB_NORM.get(w, w)


def _is_club_word(s: str) -> bool:
    w = (s or "").strip().strip("«»").strip()
    return w in _CLUB_WORDS


def _trim_name(s: str) -> str:
    """Обрезает захват имени по первому служебному слову."""
    out = []
    for w in (s or "").replace("(", " ").split():
        w2 = w.strip(",.«»")
        if re.match(r"^[А-ЯЁA-Z]", w2) and w2.lower() not in _STOP_NAME:
            out.append(w2)
            if len(out) >= 3:
                break
        else:
            break
    return " ".join(out)


def _enhance_roles(rec: Dict) -> Dict:
    """K3.5-fix2: пары игрок+клуб из живых заголовков; соперник не трогается.

    Правит только записи, где player пуст или совпадает с именем клуба
    (гвард «Калгари»/«Тандер»/«Милана») — чужое не перезаписывает.
    """
    text = rec.get("text", "")
    player = rec.get("player", "")
    team = rec.get("team", "")
    if player and _is_club_word(player):
        player = ""
    if not player:
        for rx, g_club, g_name, need_known in (
                (_ROLE_CLUB_NAME, 1, 2, False),
                (_ROLE_CLUB_LOST, 1, 2, False),
                (_ROLE_NAME_CLUB, 2, 1, True)):
            m = rx.search(text)
            if not m:
                continue
            if need_known and not _is_club_word(m.group(g_club)):
                continue
            name = _trim_name(m.group(g_name))
            if not name:
                continue
            player = name
            team = _club_norm(m.group(g_club))
            break
    if not team:
        m = _ROLE_CLUB_EXPECTS.search(text)
        if m:
            team = _club_norm(m.group(1))
        else:
            for mm in _ROLE_MATCH_QUOTED.finditer(text):
                if mm.start() >= 2 and text[mm.start() - 2:mm.start()] == "с ":
                    continue  # «матч с «Клубом»» — соперник
                team = _club_norm(mm.group(1))
                break
    rec["player"], rec["team"] = player, team
    return rec


def _hhmm_to_ts(hhmm: str, now: datetime = None) -> str:
    """«ЧЧ:ММ» (московское время источников) -> ISO-метка UTC.

    Если время «впереди» текущего UTC — считаем его вчерашним.
    """
    now = now or datetime.now(timezone.utc)
    msk = now + timedelta(hours=3)
    cand = msk.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:5]),
                       second=0, microsecond=0)
    if cand > msk:
        cand -= timedelta(days=1)
    return (cand - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_ts(value: str) -> str:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ParseError("bad ts: %r" % value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_player(text: str) -> str:
    m = triggers.PLAYER_TRIGGER_RE.match(text or "")
    return m.group(1).strip() if m else ""


def _liveize(rec: Dict) -> Dict:
    """Живой слой: дозаполняет event_type, player и team без сдвига контрактов."""
    if rec.get("event_type") == triggers.EVENT_UNKNOWN:
        rec["event_type"] = triggers.classify_live(rec["text"])
    if not rec.get("player"):
        rec["player"] = triggers.extract_player_any(rec["text"])
    if not rec.get("team"):
        rec["team"] = triggers.extract_club(rec["text"])
    rec["event_type"] = triggers.refine_event(rec["event_type"], rec["text"])
    return _enhance_roles(rec)


def _liveize_vtb(rec: Dict) -> Dict:
    """Как _liveize, но приоритет у ВТБ-правил («не в заявке ВТБ» и т.п.)."""
    if rec.get("event_type") == triggers.EVENT_UNKNOWN:
        rec["event_type"] = (triggers.classify_vtb(rec["text"])
                             if triggers.classify_vtb(rec["text"]) != triggers.EVENT_UNKNOWN
                             else triggers.classify_live(rec["text"]))
    if not rec.get("player"):
        rec["player"] = triggers.extract_player_any(rec["text"])
    if not rec.get("team"):
        rec["team"] = triggers.extract_club(rec["text"])
    rec["event_type"] = triggers.refine_event(rec["event_type"], rec["text"])
    return _enhance_roles(rec)


def _make_record(source: str, ts: str, text: str, league: str = "") -> Dict:
    text = strip_tail(_clean(text))
    if not text:
        raise ParseError(f"{source}: empty text")
    if not _TS_RE.match(ts or ""):
        raise ParseError(f"{source}: bad timestamp: {ts!r}")
    try:
        datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ParseError(f"{source}: bad timestamp: {ts!r}")
    return {
        "source": source,
        "event_type": triggers.classify_event(text),
        "player": extract_player(text),
        "team": "",
        "league": league,
        "ts": ts,
        "text": text,
    }


def _parse_time_titles(plain: str, source: str) -> List[Dict]:
    """Живой fallback: строки «ЧЧ:ММ Заголовок» без привязки к классам."""
    out = []
    for hhmm, raw in _TIME_TITLE.findall(plain):
        title = _squash(re.sub(r"\|\d+\s*$", "", raw))
        title = re.sub(r"^\d{1,2}\s+\d{1,2}\s+", "", title)  # счёт «2 3» у СЭ
        title = re.sub(r"^\d{1,2}\s+(?=\s*«)", "", title)    # счёт «2 «МЮ»…» у СЭ
        if not (10 <= len(title) <= 300):
            continue
        if " / " in title and len(title) < 45:
            continue  # рубрика-заглушка перед дублем времени (СЭ)
        low = title.lower()
        if any(w in low for w in _STOP):
            continue
        if "Тур " in title or re.match(r"^\d{2}\.\d{2}\.\d{4}", title):
            continue  # строки тур-таблиц (championat)
        try:
            out.append(_liveize(_make_record(source, _hhmm_to_ts(hhmm), title)))
        except ParseError:
            continue
    return out


# --- sportsru --------------------------------------------------------------

_SPORTSRU_ITEM = re.compile(r'<div class="news-item">(.*?)</div>', re.S)
_SPORTSRU_TIME = re.compile(r'<time datetime="([^"]+)"')
_SPORTSRU_TITLE = re.compile(r'<a class="news-item__name"[^>]*>(.*?)</a>', re.S)


def parse_sportsru(html_text: str) -> List[Dict]:
    out = []
    for chunk in _SPORTSRU_ITEM.findall(html_text or ""):
        tm = _SPORTSRU_TIME.search(chunk)
        title = _SPORTSRU_TITLE.search(chunk)
        if not tm or not title:
            raise ParseError("sportsru: missing time/title")
        out.append(_make_record("sportsru", tm.group(1), _clean(title.group(1))))
    if out:
        return [_liveize(r) for r in out]
    return _parse_time_titles(_plain(html_text), "sportsru")


# --- bbref -----------------------------------------------------------------

_BBREF_ITEM = re.compile(r'<div class="player-news">(.*?)</div>', re.S)
_BBREF_DATE = re.compile(r'<span class="date">([^<]+)</span>')
_BBREF_TEXT = re.compile(r'<a href="[^"]*">(.*?)</a>', re.S)


def _en_date(value: str) -> str:
    m = re.match(r"^([A-Z][a-z]{2})\s+(\d{1,2}),\s*(\d{4})$", value or "")
    if not m or m.group(1) not in _MONTHS:
        raise ParseError(f"bbref: bad en-date: {value!r}")
    return "{0}-{1:02d}-{2:02d}T00:00:00Z".format(m.group(3), _MONTHS[m.group(1)], int(m.group(2)))


def parse_bbref(html_text: str) -> List[Dict]:
    out = []
    for chunk in _BBREF_ITEM.findall(html_text or ""):
        dm = _BBREF_DATE.search(chunk)
        tx = _BBREF_TEXT.search(chunk)
        if not dm or not tx:
            raise ParseError("bbref: missing date/text")
        out.append(_make_record("bbref", _en_date(dm.group(1).strip()), _clean(tx.group(1))))
    if out:
        return [_liveize(r) for r in out]
    # живой fallback: заголовки новостей со ссылками в раздел /news/
    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    out = []
    for title in re.findall(r'<a href="[^"]*?/news/[^"]*"[^>]*>([^<]{15,200})</a>',
                            html_text or ""):
        try:
            out.append(_liveize(_make_record("bbref", today, _clean(title))))
        except ParseError:
            continue
    return out


# --- championat ------------------------------------------------------------

_CH_ITEM = re.compile(r"<tr>(.*?)</tr>", re.S)
_CH_DATE = re.compile(r'<td class="news-date">([^<]+)</td>')
_CH_TITLE = re.compile(r'<td class="news-title">.*?<a[^>]*>(.*?)</a>', re.S)


def _ru_date(value: str) -> str:
    m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", value or "")
    if not m:
        raise ParseError(f"championat: bad ru-date: {value!r}")
    return "{0}-{1}-{2}T00:00:00Z".format(m.group(3), m.group(2), m.group(1))


def parse_championat(html_text: str) -> List[Dict]:
    out = []
    for chunk in _CH_ITEM.findall(html_text or ""):
        dm = _CH_DATE.search(chunk)
        tx = _CH_TITLE.search(chunk)
        if not dm or not tx:
            continue  # строки-заголовки таблицы без новостей пропускаем
        out.append(_make_record("championat", _ru_date(dm.group(1).strip()), _clean(tx.group(1))))
    if out:
        return [_liveize(r) for r in out]
    return _parse_time_titles(_plain(html_text), "championat")


# --- sportsexpress ---------------------------------------------------------

_SE_ITEM = re.compile(r'<article class="news-feed__item">(.*?)</article>', re.S)
_SE_DATE = re.compile(r'<span class="news-feed__item__date">([^<]+)</span>')
_SE_TITLE = re.compile(r'<h3 class="news-feed__item__title">.*?<a[^>]*>(.*?)</a>', re.S)


def _iso_date(value: str) -> str:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", value or "")
    if not m:
        raise ParseError(f"sportsexpress: bad date: {value!r}")
    return "{0}T00:00:00Z".format(m.group(0))


def parse_sportsexpress(html_text: str) -> List[Dict]:
    out = []
    for chunk in _SE_ITEM.findall(html_text or ""):
        dm = _SE_DATE.search(chunk)
        tx = _SE_TITLE.search(chunk)
        if not dm or not tx:
            raise ParseError("sportsexpress: missing date/title")
        out.append(_make_record("sportsexpress", _iso_date(dm.group(1).strip()), _clean(tx.group(1))))
    if out:
        return [_liveize(r) for r in out]
    return _parse_time_titles(_plain(html_text), "sportsexpress")


# --- telegram --------------------------------------------------------------

_TG_MSG = re.compile(r'<div class="tgme_widget_message" data-post="([^"]+)"(.*?)(?=<div class="tgme_widget_message"|</body>)', re.S)
_TG_TIME = re.compile(r'<time datetime="([^"]+)"')
_TG_TEXT = re.compile(r'<div class="tgme_widget_message_text">(.*?)(?=<div class="tgme_widget_message_text">|</div>)', re.S)


def parse_telegram(html_text: str) -> List[Dict]:
    out = []
    for post_id, chunk in _TG_MSG.findall(html_text or ""):
        tm = _TG_TIME.search(chunk)
        tx = _TG_TEXT.search(chunk)
        if not tm or not tx:
            raise ParseError("telegram[{0}]: missing time/text".format(post_id))
        try:
            ts = _norm_ts(tm.group(1))
        except ParseError:
            raise ParseError("telegram[{0}]: bad timestamp: {1!r}".format(post_id, tm.group(1)))
        out.append(_make_record("telegram", ts, _clean(tx.group(1))))
    return [_liveize(r) for r in out]


# --- vtb -------------------------------------------------------------------

_VTB_ITEM = re.compile(r'<div class="vtb-news">(.*?)</div>', re.S)
_VTB_TIME = re.compile(r'<time datetime="([^"]+)"')
_VTB_TEXT = re.compile(r'<p class="vtb-news__text">(.*?)</p>', re.S)


def parse_vtb(html_text: str) -> List[Dict]:
    out = []
    for chunk in _VTB_ITEM.findall(html_text or ""):
        tm = _VTB_TIME.search(chunk)
        tx = _VTB_TEXT.search(chunk)
        if not tm or not tx:
            raise ParseError("vtb: missing time/text")
        rec = _make_record("vtb", tm.group(1), _clean(tx.group(1)), league="VTB")
        rec["event_type"] = triggers.classify_vtb(rec["text"])
        out.append(_liveize_vtb(rec))
    if out:
        return out
    # живой fallback: пары <time datetime> + следующий заголовок-ссылка
    out = []
    for ts, title in re.findall(
            r'<time datetime="([^"]+)"[^>]*>.*?<a[^>]*>([^<]{10,200})</a>',
            html_text or "", re.S):
        try:
            rec = _make_record("vtb", _norm_ts(ts), _clean(title), league="VTB")
        except ParseError:
            continue
        rec["event_type"] = triggers.classify_vtb(rec["text"])
        out.append(_liveize_vtb(rec))
    return out


PARSERS: Dict[str, Callable] = {
    "sportsru": parse_sportsru,
    "bbref": parse_bbref,
    "championat": parse_championat,
    "sportsexpress": parse_sportsexpress,
    "telegram": parse_telegram,
    "vtb": parse_vtb,
}
