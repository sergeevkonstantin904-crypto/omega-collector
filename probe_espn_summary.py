#!/usr/bin/env python3
"""probe_espn_summary.py — разведка: содержит ли ESPN summary
(pickcenter) кэфы завершённых матчей.

Берёт 3 event id с прошедших дат (10.12, 15.12, 20.12 ET) из
scoreboard, фетчит summary, печатает:
  - есть ли ключ pickcenter, его длину;
  - первые 2 элемента pickcenter целиком ([:1500]);
  - все ключи первого элемента (список, чтобы видеть доступные поля
    без разового вываливания);
Решение о парсере z2_backfill v2 — по этому выводу. Файл read-only,
ничего не пишет в data/.
"""
import json
import sys
import urllib.request
from datetime import datetime, timezone

BASE = os_path = "."
ESPN_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                     "basketball/nba/scoreboard?dates={date}")
SUMMARY_URL_TEMPLATE = ("https://site.api.espn.com/apis/site/v2/sports/"
                        "basketball/nba/summary?event={eid}")
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json,*/*;q=0.8",
    "Connection": "close",
}


def _fetch(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def main():
    for et_date in ("20261210", "20261215", "20261220"):
        print("=" * 60)
        print(f"PROBE date={et_date}")
        try:
            data = _fetch(ESPN_URL_TEMPLATE.format(date=et_date))
        except Exception as exc:
            print(f"  scoreboard fetch-failed: {exc!r}")
            continue
        events = data.get("events") or []
        if not events:
            print("  scoreboard: events=0")
            continue
        ev = events[0]
        eid = ev.get("id") or ev.get("uid") or ""
        title = ev.get("shortName") or ev.get("name") or ""
        print(f"  event id={eid} name={title!r}")
        try:
            s = _fetch(SUMMARY_URL_TEMPLATE.format(eid=eid))
        except Exception as exc:
            print(f"  summary fetch-failed: {exc!r}")
            continue
        print(f"  summary top-level keys: {sorted(s.keys())}")
        pc = s.get("pickcenter") or []
        print(f"  pickcenter: len={len(pc)}")
        for i, item in enumerate(pc[:2]):
            print(f"  pickcenter[{i}] keys: "
                  f"{sorted(item.keys()) if isinstance(item, dict) else type(item)}")
            print(f"  pickcenter[{i}] value: "
                  f"{json.dumps(item, ensure_ascii=False)[:1500]}")
        if not pc:
            # иногда кэфы лежат в odds или article — смотрим candidates
            for cand in ("odds", "broadcasts", "notes"):
                if s.get(cand):
                    print(f"  fallback key {cand!r} present, "
                          f"len={len(s[cand]) if hasattr(s[cand], '__len__') else '?'}")


if __name__ == "__main__":
    sys.exit(main())
