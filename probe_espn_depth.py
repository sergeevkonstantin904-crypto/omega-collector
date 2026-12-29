#!/usr/bin/env python3
"""E1 probe: глубина ESPN scoreboard/pickcenter для завершённых матчей NBA.

Сезоны: 2021/22, 2023/24, 2025/26 (канва E1) + текущий 2026/27 (частичный, до сегодня).
Сэмплирование: каждый 7-й день сезона + первый и последний день сезона.
Для каждой даты: число events/completed в scoreboard; для каждой даты с completed>0 —
pickcenter из summary первого события (есть/нет, длина).
Отчёт: data/probe_espn_depth.jsonl (append, по сезону + ошибки) + SUMMARY в stdout.
Запуск: python3 probe_espn_depth.py [--full]   # --full: ежедневный перебор вместо недельного
"""
import json, sys, time, urllib.request
from datetime import date, timedelta
from pathlib import Path

SEASONS = [
    ("2021/22", date(2021, 10, 19), date(2022, 4, 10)),
    ("2023/24", date(2023, 10, 24), date(2024, 4, 14)),
    ("2025/26", date(2025, 10, 21), date(2026, 4, 12)),
    ("2026/27", date(2026, 10, 21), date.today()),  # текущий — частичный по построению
]
BASE_SB = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d}"
BASE_SUM = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={eid}"

def get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "omega-probe/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def sample_dates(start, end, full=False):
    step = 1 if full else 7
    ds, d = [], start
    while d <= end:
        ds.append(d)
        d += timedelta(days=step)
    if not full and end not in ds:
        ds.append(end)
    return ds

def main():
    full = "--full" in sys.argv
    out = Path("data/probe_espn_depth.jsonl")
    out.parent.mkdir(exist_ok=True)
    report = []
    for label, s, e in SEASONS:
        dates = sample_dates(s, e, full)
        n_dates_with = n_events = n_completed = 0
        pick_checks = pick_hits = pick_max = 0
        first_with = last_with = None
        for d in dates:
            ds = d.strftime("%Y%m%d")
            try:
                data = get(BASE_SB.format(d=ds))
            except Exception as ex:
                report.append({"season": label, "date": ds, "error": str(ex)[:120]})
                continue
            events = data.get("events") or []
            completed = sum(1 for ev in events
                            if ((ev.get("status") or {}).get("type") or {}).get("completed"))
            if not events:
                continue
            n_dates_with += 1
            n_events += len(events)
            n_completed += completed
            if first_with is None:
                first_with = ds
            last_with = ds
            if completed > 0:
                eid = (events[0] or {}).get("id")
                if eid:
                    try:
                        sdata = get(BASE_SUM.format(eid=eid))
                        pc = sdata.get("pickcenter") or []
                        pick_checks += 1
                        pick_hits += 1 if pc else 0
                        pick_max = max(pick_max, len(pc))
                    except Exception as ex:
                        report.append({"season": label, "date": ds,
                                       "event": eid, "error": str(ex)[:120]})
            time.sleep(0.3)
        print(f"[{label}] dates={len(dates)} with_events={n_dates_with} "
              f"events={n_events} completed={n_completed} "
              f"first={first_with} last={last_with} "
              f"pickcenter: checks={pick_checks} hits={pick_hits} max_len={pick_max}")
        report.append({"marker": "E1-DEPTH", "season": label, "mode": "full" if full else "weekly",
                       "dates": len(dates), "with_events": n_dates_with,
                       "events": n_events, "completed": n_completed,
                       "first": first_with, "last": last_with,
                       "pickcenter_checks": pick_checks, "pickcenter_hits": pick_hits,
                       "pickcenter_max_len": pick_max})
    with out.open("a", encoding="utf-8") as f:
        for rec in report:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"E1-DEPTH-SUMMARY: seasons=4 mode={'full' if full else 'weekly'} errors={len(report)}")

if __name__ == "__main__":
    main()
