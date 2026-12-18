"""parsers/parsers.py — парсеры источников omega-collector v2.

Каждый парсер — чистая функция: (html_text) -> list[dict-записей].
Ошибки формата (битые метки времени, пустые тексты) -> ParseError.
Без сети, без случайности.

Двухслойная схема:
  1) класс-паттерны фикстур — детерминированный путь для SC-контрактов;
  2) живой fallback по фактической структуре страниц.
Все записи проходят через _liveize: событие и игрок дозаполняются
живым слоем triggers (classify_live / extract_player_any) только там,
где основной слой вернул unknown/пустоту. Фикстуры не меняются.

K3.1-M+1 (чистка атрибуции, по живому прогону 2026-12-18T04:50Z):
  - strip_tail: хвосты «| N» (счётчик комментариев) и приклеенные чужие
    заголовки отрезаются ДО text_hash — иначе dedup не ловит повторы
    одной новости («| 1»/«| 4»/«| 7» проходили как разные записи);
  - _liveize/_liveize_vtb вызывают triggers.refine_event: возврат после
    травмы не считается недоступностью.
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

_TIME_TITLE = re.compile(
    r"(\d{2}:\d{2})\s+(.+?)(?=\s*\d{2}:\d{2}\s+[А-ЯЁA-Z]|\Z)", re.S)


def _clean(s: str) -> str:
    return triggers.HTML_TAG.sub("", s or "").strip()


def _plain(s: str) -> str:
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    return html_mod.unescape(re.sub(r"<[^>]+>", " ", s))


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


# Хвосты лент: «| N» (счётчик комментариев) и приклеенные следом чужие
# заголовки. Отрезаем всё от первого «| N» — ДО text_hash, иначе dedup
# не ловит повторы одной новости («| 1»/«| 4»/«| 7» проходили как разные
# записи — обход дедупликации, найден на живом прогоне 2026-12-18).
_TAIL_RE = re.compile(r"\s*\|\s*\d+.*$", re.S)


def strip_tail(text: str) -> str:
    """Отрезает хвост «| N…»: счётчик комментариев и приклеенный контекст."""
    return _TAIL_RE.sub("", text or "").strip()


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
    """Живой слой: дозаполняет event_type и player без сдвига контрактов."""
    if rec.get("event_type") == triggers.EVENT_UNKNOWN:
        rec["event_type"] = triggers.classify_live(rec["text"])
    if not rec.get("player"):
        rec["player"] = triggers.extract_player_any(rec["text"])
    rec["event_type"] = triggers.refine_event(rec["event_type"], rec["text"])
    return rec


def _liveize_vtb(rec: Dict) -> Dict:
    """Как _liveize, но приоритет у ВТБ-правил («не в заявке ВТБ» и т.п.)."""
    if rec.get("event_type") == triggers.EVENT_UNKNOWN:
        rec["event_type"] = (triggers.classify_vtb(rec["text"])
                             if triggers.classify_vtb(rec["text"]) != triggers.EVENT_UNKNOWN
                             else triggers.classify_live(rec["text"]))
    if not rec.get("player"):
        rec["player"] = triggers.extract_player_any(rec["text"])
    rec["event_type"] = triggers.refine_event(rec["event_type"], rec["text"])
    return rec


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
