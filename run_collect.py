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
data/match_links.jsonl (K3.3: MERGE — существующие строки сохраняются,
новые добавляются с дедупом; файл разделяют два продюсера:
cron-odds пишет match_key->match_id, collect — dedup_key->match_id).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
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
from parsers.schedule import parse_nba_scoreboard  # noqa: E402

DATA_DIR = os.path.join(BASE, "data")
RECORDS_PATH = os.path.join(DATA_DIR, "records.jsonl")
HEALTH_PATH = os.path.join(DATA_DIR, "health.jsonl")
TRANSLIT_PATH = os.path.join(DATA_DIR, "translit_pending.txt")
AVAILABILITY_PATH = os.path.join(DATA_DIR, "availability.jsonl")
SCHEDULE_PATH = os.path.join(DATA_DIR, "schedule.jsonl")
SCHEDULE_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                         "basketball/nba/scoreboard?dates={date}")
SCHEDULE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json,*/*;q=0.8",
    "Connection": "close",
}
# K3.4-fix6: окно 9 дней (было 7). ESPN фильтрует по ET-дате: вечерние
# матчи ET-даты D лежат в UTC D+1, поэтому окно today..+7 покрывало
# только до ~UTC D+8; крайние матчи уходили в UNLINKED (лог cron-odds:
# "ESPN 2026-12-30 ... UNLINKED"). today..+9 закрывает ET-хвост.
SCHEDULE_DAYS_AHEAD = 21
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

# K3.5: sportsru переключён с общей ленты на баскетбольную —
# /basketball/ отдаёт плотный поток NBA/ВТБ-новостей с клубами в тексте,
# а не 267 skip-записей из всех видов спорта разом. Формат заголовков
# (время + текст + хвост «| N») тот же, что парсер уже разбирает.
SOURCE_URLS = {
    "sportsru": "https://www.sports.ru/basketball/",
    "bbref": "https://www.basketball-reference.com/",
    "championat": "https://www.championat.com/",
    "sportsexpress": "https://www.sport-express.ru/news/",
    "telegram": "https://t.me/s/vtbleague",
    "vtb": "https://vtb-league.com/",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _health_once(path: str, entry: Dict) -> None:
    """K3.5-fix5b: повтор той же тройки (event, parser, detail) -> count += 1.

    При совпадении тройки новая строка не добавляется: инкрементируется
    поле count в существующей строке (если поля нет — считаем, что было 1),
    файл перезаписывается целиком через tmp + os.replace (atomic replace:
    краш между чтением и записью не теряет строки). Порядок остальных строк
    сохраняется; нераспарсенные строки сохраняются как есть. Первая
    регистрация отказа по новой тройке — append с count = 1.
    """
    key = (entry.get("event"), entry.get("parser"), entry.get("detail"))
    lines = []  # список (raw_or_None, parsed_or_None)
    found = False
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                s = line.rstrip("\n")
                if not s.strip():
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    lines.append((s, None))
                    continue
                if not found and (obj.get("event"), obj.get("parser"),
                                  obj.get("detail")) == key:
                    obj["count"] = int(obj.get("count", 1)) + 1
                    found = True
                lines.append((None, obj))
    except FileNotFoundError:
        lines = []

    if found:
        tmp_path = path + ".tmp." + str(os.getpid())
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as fh:
            for raw, obj in lines:
                if obj is not None:
                    fh.write(json.dumps(obj, ensure_ascii=False,
                                        sort_keys=True) + "\n")
                else:
                    fh.write(raw + "\n")
        os.replace(tmp_path, path)
        return

    e = dict(entry)
    e["count"] = 1
    health_mod.append(path, e)


def _absorb(rec: Dict, stats: Dict) -> None:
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
    conv = convert_records(records, ts_collected)
    with open(out_path, "w", encoding="utf-8") as fh:
        for item in conv:
            fh.write(json.dumps(item, ensure_ascii=False, sort_keys=True)
                     + "\n")
    return len(conv)


def _write_schedule(matches: List[Dict]) -> None:
    tmp_path = SCHEDULE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        for m in matches:
            fh.write(json.dumps(m, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp_path, SCHEDULE_PATH)


def _fetch_json(url: str) -> str:
    req = urllib.request.Request(url, headers=SCHEDULE_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


BBL_TOURNAMENT_ID = "44375"
BBL_FIXTURES_CACHE = os.path.join(DATA_DIR, "oddpapi_fixtures_bbl.json")
BBL_FIXTURES_TTL = 24 * 3600.0

# BBL 2026/27: английское имя участника OddsPapi -> краткое русское,
# как в schedule.jsonl (10 команд сезона).
BBL_EN_RU = {
    "Bristol Flyers": "Бристоль",
    "Sheffield Sharks": "Шеффилд",
    "Leicester Riders": "Лестер",
    "Newcastle Eagles": "Ньюкасл",
    "Liverpool": "Ливерпуль",
    "Caledonia Gladiators": "Каледония",
    "Cheshire Phoenix": "Чешир",
    "Manchester Basketball": "Манчестер",
    "Surrey 89ers": "Суррей",
    "London Lions": "Лондон",
}


def _bbl_matches() -> List[Dict]:
    """BBL-расписание из кэша fixtures OddsPapi.

    Кэш обновляется не чаще раза в 24ч (1 запрос квоты); при живом кэше
    прогон бесплатный. Пишутся только fixture со statusId == 0
    (статус 3 у Newcastle-Lions 29.12 — перенесён/отменён; дубль слота).
    """
    import urllib.request
    import urllib.parse
    import time as _time
    today = datetime.now(timezone.utc).date()
    fresh = (os.path.exists(BBL_FIXTURES_CACHE) and
             (_time.time() - os.path.getmtime(BBL_FIXTURES_CACHE))
             < BBL_FIXTURES_TTL)
    if not fresh and os.environ.get("ODDS_PAPI_API_KEY"):
        try:
            url = ("https://api.oddspapi.io/v4/fixtures?"
                   + urllib.parse.urlencode({
                       "apiKey": os.environ["ODDS_PAPI_API_KEY"],
                       "tournamentId": BBL_TOURNAMENT_ID}))
            req = urllib.request.Request(url, headers={
                "User-Agent": "omega-collector/schedule-bbl/1.0",
                "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read().decode())
            with open(BBL_FIXTURES_CACHE + ".tmp", "w",
                      encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(BBL_FIXTURES_CACHE + ".tmp", BBL_FIXTURES_CACHE)
        except Exception as exc:  # noqa: BLE001
            print("SCHEDULE bbl: fetch-failed {0!r}".format(exc))
    if not os.path.exists(BBL_FIXTURES_CACHE):
        return []
    try:
        with open(BBL_FIXTURES_CACHE, encoding="utf-8") as f:
            fx = json.load(f)
    except (OSError, ValueError):
        return []
    names = {}
    try:
        with open(os.path.join(DATA_DIR, "oddpapi_participants.json"),
                  encoding="utf-8") as f:
            raw = json.load(f).get("participants", {})
        for k, v in raw.items():
            names[str(k)] = v.get("name") if isinstance(v, dict) else v
    except (OSError, ValueError):
        return []
    out: List[Dict] = []
    seen_ids: set = set()
    for f in fx:
        st = f.get("startTime") or ""
        if not st or st[:10] < today.isoformat():
            continue
        if f.get("statusId") != 0:
            continue
        h = names.get(str(f.get("participant1Id")), "")
        a = names.get(str(f.get("participant2Id")), "")
        rh, ra = BBL_EN_RU.get(h), BBL_EN_RU.get(a)
        if not rh or not ra:
            continue
        mid = "bbl-" + str(f.get("fixtureId", ""))
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        out.append({"match_id": mid, "home": rh, "away": ra,
                    "kickoff": st, "league": "bbl"})
    return out


def _refresh_schedule() -> None:
    """K3.4-fix5: JSON ESPN за окно дат -> parse -> перезапись.

    История источников: Sports.ru календарь рендерится JS-ом (в сыром
    HTML его нет), data.nba.net мёртв (SSL Hostname mismatch). Действующий
    источник — открытый ESPN scoreboard. Каждая дата — отдельный fetch;
    отказ части дат не рвёт прогон. Полный отказ -> schedule.jsonl не
    трогается (связки не рвутся), health-запись, печать в лог.
    """
    today = datetime.now(timezone.utc).date()
    all_matches: List[Dict] = []
    seen: set = set()
    ok_days, fail_details = 0, []
    for offset in range(SCHEDULE_DAYS_AHEAD + 1):
        date = today + timedelta(days=offset)
        url = SCHEDULE_URL_TEMPLATE.format(date=date.strftime("%Y%m%d"))
        try:
            json_text = _fetch_json(url)
        except Exception as exc:
            fail_details.append("{0}: fetch {1}".format(date, repr(exc)))
            print("SCHEDULE date={0}: fetch-failed".format(date))
            continue
        matches = parse_nba_scoreboard(json_text)
        print("SCHEDULE date={0}: games={1}".format(date, len(matches)))
        if not matches:
            fail_details.append("{0}: parse-0".format(date))
            continue
        ok_days += 1
        for m in matches:
            if m["match_id"] not in seen:
                seen.add(m["match_id"])
                all_matches.append(m)
    if not all_matches:
        detail = "schedule: no data in window (" + "; ".join(fail_details) + ")"
        print("SCHEDULE: matches=0 ({0})".format(detail[:300]))
        _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                   "parser": "schedule",
                                   "detail": detail[:300]})
        return
    bbl = _bbl_matches()
    for m in bbl:
        if m["match_id"] not in seen:
            seen.add(m["match_id"])
            all_matches.append(m)
    if bbl:
        print("SCHEDULE bbl: matches={0}".format(len(bbl)))
    _write_schedule(all_matches)
    print("SCHEDULE: matches={0} (days ok={1})".format(len(all_matches), ok_days))


def _mixed_stats(links: List[Dict]) -> Dict:
    """Статистика по смешанному файлу линков (fix armed_stats KeyError).

    Файл match_links.jsonl содержит два формата:
      - новостные связки: {match_id, side, dedup_key, player, club};
      - хэш-связки cron-odds: {match_key, match_id} — поля side нет.
    match_links.armed_stats() безусловно читает l["side"] и падает на
    хэш-связках. Здесь считаем сами: matches/links по ВСЕМ записям,
    both_sided — только по записям с полем side (новостной формат,
    для которого метрика ARMED N7 и имеет смысл).
    """
    by_match: Dict[str, set] = {}
    for l in links:
        mid = l.get("match_id") or ""
        if not mid:
            continue
        by_match.setdefault(mid, set())
        if l.get("side"):
            by_match[mid].add(l["side"])
    both = sum(1 for sides in by_match.values()
               if "home" in sides and "away" in sides)
    return {"matches": len(by_match), "links": len(links), "both_sided": both}


def _link_and_write(avail_path: str, data_dir: str) -> None:
    """K3.3-merge: MERGE вместо полной перезаписи.

    Файл match_links.jsonl разделяют два продюсера с разными форматами:
      - cron-odds (odds_collect.save_link) аппендит связки
        match_key -> match_id (хэши кэфов, нужны armed_prepare);
      - collect (эта функция) пишет связки dedup_key -> match_id
        (новости -> матч).
    Полная перезапись затирала бы чужой формат (ночь «вечером 57,
    утром 0» — это перезапись пустым прогоном collect). Теперь:
    существующие строки сохраняются как есть, новые новостные связки
    добавляются с дедупом по (dedup_key, match_id, side). Пустой
    результат линковки не затирает непустой файл и не создаёт
    пустого файла. Запись — атомарная (tmp + os.replace).
    Статистика считается через _mixed_stats (устойчиво к обоим
    форматам; match_links.armed_stats падает на хэш-связках без side).
    """
    schedule_path = os.path.join(data_dir, "schedule.jsonl")
    links_path = os.path.join(data_dir, "match_links.jsonl")
    sched = match_links.load_schedule(schedule_path)
    avail_rows = []
    if os.path.exists(avail_path):
        with open(avail_path, encoding="utf-8") as fh:
            avail_rows = [json.loads(line) for line in fh if line.strip()]
    links = match_links.link_records(avail_rows, sched)

    existing: List[str] = []
    if os.path.exists(links_path):
        with open(links_path, encoding="utf-8") as fh:
            existing = [line.rstrip("\n") for line in fh if line.strip()]

    seen_keys = set()
    parsed = []
    for raw in existing:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        parsed.append(d)
        seen_keys.add((d.get("dedup_key", ""), d.get("match_id", ""),
                       d.get("side", "")))
    kept = len(existing)
    new_added = 0
    for l in links:
        key = (l.get("dedup_key", ""), l.get("match_id", ""),
               l.get("side", ""))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        existing.append(json.dumps(l, ensure_ascii=False, sort_keys=True))
        new_added += 1

    os.makedirs(os.path.dirname(links_path) or ".", exist_ok=True)
    tmp_path = links_path + ".tmp." + str(os.getpid())
    with open(tmp_path, "w", encoding="utf-8") as fh:
        for raw in existing:
            fh.write(raw + "\n")
    os.replace(tmp_path, links_path)

    parsed.extend(links)
    st = _mixed_stats(parsed)
    print("MATCHLINKS: kept={0} new={1} total={2} matches={3} "
          "both_sided={4}".format(kept, new_added, len(existing),
                                  st["matches"], st["both_sided"]))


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
            print("SOURCE-FAIL: {0} fetch: {1}".format(src, str(exc)[:200]))
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": src,
                                       "detail": "fetch: " + repr(exc)})
            continue
        try:
            recs = PARSERS[src](html_text)
        except ParseError as exc:
            stats["err"] += 1
            print("SOURCE-FAIL: {0} parse: {1}".format(src, str(exc)[:200]))
            _health_once(HEALTH_PATH, {"event": "source_unavailable",
                                       "parser": src,
                                       "detail": "parse: " + repr(exc)})
            continue
        stats["ok"] += 1
        if not recs:
            print("SOURCE-EMPTY: {0} parser returned 0 records".format(src))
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
