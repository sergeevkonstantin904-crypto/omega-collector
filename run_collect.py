#!/usr/bin/env python3
"""run_collect.py — точка входа omega-collector v2.

Режимы:
  --demo   : прогон по локальным фикстурам (без сети, детерминирован)
  без флагов : живой fetch источников (SOURCE_URLS), ошибки -> health-журнал
  --once   : одиночная итерация (для шедулера)

Выход: data/records.jsonl (хеш-цепочка), data/health.jsonl,
data/translit_pending.txt (кириллические имена без соответствия),
data/availability.jsonl (проекция на контракт ядра R8.4 K5.3, полная перезапись),
data/schedule.jsonl (K3.4: расписание будущих матчей, полная перезапись),
data/match_links.jsonl (K3.3: связка availability-записей с расписанием).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from core import dedup, schema  # noqa: E402
from core import fetch_live  # noqa: E402
from core import health as health_mod  # noqa: E402
from core import match_links  # noqa: E402
from core.bridge import convert_records  # noqa: E402
from nlp import triggers  # noqa: E402
from parsers.parsers import PARSERS, ParseError  # noqa: E402
from parsers.schedule import (parse_sportsru_schedule,  # noqa: E402
                              _DAY_HEADER_RE, _SEP_UPCOMING_RE,
                              _SEP_FINISHED_RE)

DATA_DIR = os.path.join(BASE, "data")
RECORDS_PATH = os.path.join(DATA_DIR, "records.jsonl")
HEALTH_PATH = os.path.join(DATA_DIR, "health.jsonl")
TRANSLIT_PATH = os.path.join(DATA_DIR, "translit_pending.txt")
AVAILABILITY_PATH = os.path.join(DATA_DIR, "availability.jsonl")
SCHEDULE_PATH = os.path.join(DATA_DIR, "schedule.jsonl")
SCHEDULE_DEBUG_PATH = os.path.join(DATA_DIR, "schedule_debug.txt")
SCHEDULE_URL = "https://www.sports.ru/basketball/"
SCHEDULE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "*/*;q=0.8"),
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Connection": "close",
}
FIXTURE_DIR = os.path.join(BASE, "fixtures")

FIXTURE_SOURCE = {
    "sportsru": "sportsru",
    "bad_sportsru": "sportsru",
    "bbref": "bbref",
    "championat": "championat",
    "sportsexpress": "sportsexpress",
    "telegram_dup": "telegram",
    "telegram_injury": "telegram",
    "telegram_preview_disabled": "telegram",
    "vtb": "vtb",
}

SOURCE_URLS = {
    "sportsru": "https://www.sports.ru/news/",
    "bbref": "https://www.basketball-reference.com/",
    "championat": "https://www.championat.com/",
    "sportsexpress": "https://www.sport-express.ru/news/",
    "telegram": "https://t.me/s/vtbleague",
    "vtb": "https://vtb-league.com/",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _health_once(path: str, entry: Dict) -> None:
    """Пишет событие в health-журнал по указанному пути, если такого ещё нет.

    Ключ сравнения — (event, parser, detail), без ts, чтобы повторы
    не размножались от прогона к прогону.
    """
    key = (entry.get("event"), entry.get("parser"), entry.get("detail"))
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    old = json.loads(line)
                except Exception:
                    continue
                if (old.get("event"), old.get("parser"),
                        old.get("detail")) == key:
                    return
    except FileNotFoundError:
        pass
    health_mod.append(path, entry)


def _absorb(rec: Dict, stats: Dict) -> None:
    """Кладёт запись в хранилище или отбраковывает её.

    Отбраковка (в счётчик skip, валидатор не видит):
      - event_type == 'unknown' — нет сигнала для модели;
      - player == '' — событие нельзя атрибуцировать игроку/команде,
        КРОМЕ preview_disabled: контракт схемы разрешает пустой player
        для превью (test_player_not_required_for_preview), такую запись
        отбраковывать нельзя.
    """
    et = rec.get("event_type")
    if et == "unknown" or (not rec.get("player") and et != "preview_disabled"):
        stats["skip"] = stats.get("skip", 0) + 1
        return
    rec["text_hash"] = dedup.text_hash(rec["text"])
    if schema.append(RECORDS_PATH, rec) == "new":
        stats["new"] += 1
    else:
        stats["dup"] += 1


def _write_translit_pending() -> None:
    names = sorted({r["player"] for r in schema.load(RECORDS_PATH)
                    if triggers.needs_translit(r["player"])})
    with open(TRANSLIT_PATH, "w", encoding="utf-8") as fh:
        fh.write("\n".join(names) + ("\n" if names else ""))


def _write_availability_projection(records: List[Dict], ts_collected: str,
                                   out_path: str) -> int:
    """Проекция хранилища на контракт ядра R8.4 (K5.3), не журнал.

    Полная перезапись availability.jsonl текущим records.jsonl: порядок
    сохранён, неконвертируемые (None) и пустые-player отфильтрованы внутри
    convert_records. Пустой прогон -> файл существует и пуст. Хеш-цепочка
    остаётся только на records.jsonl; validate_store.py не трогается.
    Возвращает число записей в проекции (только для SUMMARY).
    """
    conv = convert_records(records, ts_collected)
    with open(out_path, "w", encoding="utf-8") as fh:
        for item in conv:
            fh.write(json.dumps(item, ensure_ascii=False, sort_keys=True)
                     + "\n")
    return len(conv)


def _write_schedule(matches: List[Dict]) -> None:
    """Атомарная перезапись data/schedule.jsonl (tmp + os.replace)."""
    tmp_path = SCHEDULE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        for m in matches:
            fh.write(json.dumps(m, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp_path, SCHEDULE_PATH)


def _decode_html(raw: bytes, charset: str = "") -> str:
    """Декодирование HTML с выбором кодировки.

    Порядок: 1) charset из заголовка Content-Type, если указан;
    2) utf-8; 3) cp1251. Выбор между (2) и (3) — по числу кириллических
    символов в результате.
    """
    candidates = []
    if charset:
        candidates.append(charset)
    candidates += ["utf-8", "cp1251"]
    best, best_cyr = "", -1
    for enc in candidates:
        try:
            text = raw.decode(enc, errors="replace")
        except Exception:
            continue
        cyr = sum(1 for ch in text if "а" <= ch.lower() <= "я" or ch in "ёЁ")
        if cyr > best_cyr:
            best, best_cyr = text, cyr
    return best


def _fetch_schedule_html() -> str:
    """Прямой fetch страницы расписания с браузерными заголовками.

    Не зависит от fetch_live: urllib + UA браузера + таймаут 30с.
    Возвращает готовый декодированный текст.
    """
    req = urllib.request.Request(SCHEDULE_URL, headers=SCHEDULE_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
        ctype = resp.headers.get("Content-Type", "") or ""
        charset = ""
        for part in ctype.split(";"):
            part = part.strip()
            if part.lower().startswith("charset="):
                charset = part.split("=", 1)[1].strip('"\' ')
        return _decode_html(raw, charset)


def _schedule_diag(html_text: str) -> str:
    """Счётчики маркеров на декодированной странице — одна строка фактов."""
    plain = html_text
    days = len(_DAY_HEADER_RE.findall(plain))
    seps = len(_SEP_UPCOMING_RE.findall(plain))
    scores = len(_SEP_FINISHED_RE.findall(plain))
    return ("diag days={0} sep={1} score={2} len={3} calendar-word={4}").format(
        days, seps, scores, len(plain), int("алендарь" in plain))


def _refresh_schedule() -> None:
    """K3.4: fetch страницы баскетбола Sports.ru -> parse -> перезапись.

    Любая неудача НЕ рвёт связки: health-запись + печать причины прямо
    в лог прогона. При parse-0 декодированная страница сохраняется в
    data/schedule_debug.txt (committed ботом) — фактический материал
    для разбора, что реально отдаёт раннеру Sports.ru.
    """
    try:
        html_text = _fetch_schedule_html()
    except Exception as exc:
        detail = "fetch: " + repr(exc)
        print("SCHEDULE: fetch-failed ({0})".format(detail))
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "schedule",
                                   "detail": detail})
        return
    try:
        with open(SCHEDULE_DEBUG_PATH, "w", encoding="utf-8") as fh:
            fh.write(html_text)
    except Exception:
        pass  # debug-файл не критичен для прогона
    print("SCHEDULE: {0}".format(_schedule_diag(html_text)))
    matches = parse_sportsru_schedule(
        html_text, year=datetime.now(timezone.utc).year)
    if not matches:
        detail = "parse: 0 schedule records"
        print("SCHEDULE: parse-0 (структура страницы не совпала с ожидаемой)")
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "schedule",
                                   "detail": detail})
        return
    _write_schedule(matches)
    print("SCHEDULE: matches={0}".format(len(matches)))


def _link_and_write(avail_path: str, data_dir: str) -> None:
    """K3.3: связка availability-записей с расписанием матчей.

    Пустое/отсутствующее расписание — не ошибка: links пуст,
    match_links.jsonl перезаписывается пустым (атомарно).
    """
    schedule_path = os.path.join(data_dir, "schedule.jsonl")
    links_path = os.path.join(data_dir, "match_links.jsonl")
    sched = match_links.load_schedule(schedule_path)
    avail_rows = []
    if os.path.exists(avail_path):
        with open(avail_path, encoding="utf-8") as fh:
            avail_rows = [json.loads(line) for line in fh if line.strip()]
    links = match_links.link_records(avail_rows, sched)
    match_links.write_links(links_path, links)
    st = match_links.armed_stats(links)
    print("MATCHLINKS: matches={0} links={1} both_sided={2}".format(
        st["matches"], len(links), st["both_sided"]))


def run_demo(root: str = BASE) -> Dict:
    records_path = os.path.join(root, "data", "records.jsonl")
    health_path = os.path.join(root, "data", "health.jsonl")
    avail_path = os.path.join(root, "data", "availability.jsonl")
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    stats = {"ok": 0, "new": 0, "err": 0, "dup": 0, "skip": 0, "avail": 0}
    for fname in sorted(os.listdir(FIXTURE_DIR)):
        if not fname.endswith(".html"):
            continue
        src = FIXTURE_SOURCE.get(fname[:-5])
        if src is None:
            continue
        with open(os.path.join(FIXTURE_DIR, fname), encoding="utf-8") as fh:
            html_text = fh.read()
        try:
            recs = PARSERS[src](html_text)
        except ParseError as exc:
            stats["err"] += 1
            _health_once(health_path, {"event": "parse_error", "parser": src,
                                       "src": fname, "detail": str(exc),
                                       "ts": ""})
            continue
        stats["ok"] += 1
        for rec in recs:
            rec2 = dict(rec)
            et = rec2.get("event_type")
            if et == "unknown" or (not rec2.get("player")
                                   and et != "preview_disabled"):
                stats["skip"] += 1
                continue
            rec2["text_hash"] = dedup.text_hash(rec2["text"])
            if schema.append(records_path, rec2) == "new":
                stats["new"] += 1
            else:
                stats["dup"] += 1
    names = sorted({r["player"] for r in schema.load(records_path)
                    if triggers.needs_translit(r["player"])})
    with open(os.path.join(root, "data", "translit_pending.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(names) + ("\n" if names else ""))
    stats["avail"] = _write_availability_projection(
        schema.load(records_path), utcnow(), avail_path)
    _link_and_write(avail_path, os.path.join(root, "data"))
    summary = ("SUMMARY collect demo ok={0} new={1} err={2} dup={3} "
               "skip={4} avail={5}").format(
        stats["ok"], stats["new"], stats["err"], stats["dup"],
        stats["skip"], stats["avail"])
    res = dict(stats)
    res["summary"] = summary
    print(summary)
    return res


def run_live() -> Dict:
    stats = {"ok": 0, "new": 0, "err": 0, "dup": 0, "skip": 0, "avail": 0}
    for src in sorted(PARSERS):
        try:
            html_text = fetch_live.fetch(SOURCE_URLS[src])
        except fetch_live.FetchError as exc:
            stats["err"] += 1
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": src,
                                       "detail": "fetch: " + repr(exc)})
            continue
        try:
            recs = PARSERS[src](html_text)
        except ParseError as exc:
            stats["err"] += 1
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": src,
                                       "detail": "parse: " + repr(exc)})
            continue
        stats["ok"] += 1
        if not recs:
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": src,
                                       "detail": "empty: parser returned 0 records"})
            continue
        for rec in recs:
            _absorb(rec, stats)
    _refresh_schedule()
    _write_translit_pending()
    stats["avail"] = _write_availability_projection(
        schema.load(RECORDS_PATH), utcnow(), AVAILABILITY_PATH)
    _link_and_write(AVAILABILITY_PATH, DATA_DIR)
    res = dict(stats)
    res["summary"] = ("SUMMARY collect live {0} ok={1} new={2} err={3} "
                      "dup={4} skip={5} avail={6}").format(
        utcnow(), stats["ok"], stats["new"], stats["err"],
        stats["dup"], stats["skip"], stats["avail"])
    print(res["summary"])
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="run_collect")
    ap.add_argument("--once", action="store_true", help="одиночная итерация")
    ap.add_argument("--demo", action="store_true", help="прогон по фикстурам")
    args = ap.parse_args(argv)
    os.makedirs(DATA_DIR, exist_ok=True)
    if args.demo:
        run_demo(BASE)
    else:
        run_live()
    return 0


if __name__ == "__main__":
    sys.exit(main())
