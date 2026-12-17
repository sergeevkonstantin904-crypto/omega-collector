"""parsers/parsers.py — парсеры источников omega-collector v2.

Каждый парсер — чистая функция: (html_text) -> list[dict-записей].
Ошибки формата (битые метки времени, пустые тексты) -> ParseError.
Без сети, без времени, без случайности.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Callable, Dict, List

from nlp import triggers


class ParseError(Exception):
    pass


_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

_MONTHS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
           "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}


def _clean(s: str) -> str:
    return triggers.HTML_TAG.sub("", s or "").strip()


def extract_player(text: str) -> str:
    m = triggers.PLAYER_TRIGGER_RE.match(text or "")
    return m.group(1).strip() if m else ""


def _make_record(source: str, ts: str, text: str, league: str = "") -> Dict:
    text = _clean(text)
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
    return out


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
    return out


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
    return out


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
        out.append(_make_record("telegram", tm.group(1), _clean(tx.group(1))))
    return out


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
        out.append(rec)
    return out


PARSERS: Dict[str, Callable] = {
    "sportsru": parse_sportsru,
    "bbref": parse_bbref,
    "championat": parse_championat,
    "sportsexpress": parse_sportsexpress,
    "telegram": parse_telegram,
    "vtb": parse_vtb,
}
