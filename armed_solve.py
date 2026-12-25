#!/usr/bin/env python3
# ARMED solve v1 (2026-12-25): baseline-контур.
# Исторический разрез: implied p_home из close-кэфов (v3-universe, нормировка
# пары) против фактического исхода — Brier, log-loss, калибровка по децилям.
# Эталон для будущего модельного edge: модель признаётся готовой, только
# если бьёт этот бейслайн. Будущий разрез: сводка расписания (без edge —
# модуля прогноза в проекте пока нет).
import json
import math
import os
from collections import defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
UNI = os.path.join(BASE, "data", "armed_universe.jsonl")
SCHED = os.path.join(BASE, "data", "schedule.jsonl")
OUT = os.path.join(BASE, "data", "armed_baseline.json")


def load_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def implied_probs(odds):
    """close-кэфы обеих сторон -> (p_home, p_away), нормировка пары."""
    try:
        oh = odds["home"]["close"]["odds"]
        oa = odds["away"]["close"]["odds"]
    except (KeyError, TypeError):
        return None
    if not oh or not oa or oh <= 1.0 or oa <= 1.0:
        return None
    ih, ia = 1.0 / oh, 1.0 / oa
    s = ih + ia
    return ih / s, ia / s


def main():
    uni = load_jsonl(UNI)
    nba = [r for r in uni if r["league"] == "nba"]

    hist = []
    skipped = defaultdict(int)
    for r in nba:
        p = implied_probs(r.get("odds") or {})
        oc = r.get("outcome") or {}
        hg, ag = oc.get("home_goals"), oc.get("away_goals")
        if p is None or hg is None or ag is None:
            skipped["no_odds_or_outcome"] += 1
            continue
        hist.append({"match_id": r["match_id"], "date": r["date"],
                     "p_home": p[0], "y": 1.0 if hg > ag else 0.0})

    n = len(hist)
    report = {"nba_hist_n": n, "skipped": dict(skipped)}
    if n:
        brier = sum((h["p_home"] - h["y"]) ** 2 for h in hist) / n
        eps = 1e-12
        ll = -sum(h["y"] * math.log(max(h["p_home"], eps)) +
                  (1 - h["y"]) * math.log(max(1 - h["p_home"], eps))
                  for h in hist) / n
        hw = sum(h["y"] for h in hist) / n
        brier_const = sum((hw - h["y"]) ** 2 for h in hist) / n
        report.update({
            "brier": round(brier, 4),
            "logloss": round(ll, 4),
            "home_win_rate": round(hw, 3),
            "brier_random5050": 0.25,
            "brier_const_home": round(brier_const, 4),
        })

        hist.sort(key=lambda h: h["p_home"])
        bins = []
        for i in range(10):
            chunk = hist[i * n // 10:(i + 1) * n // 10]
            if not chunk:
                continue
            bins.append({
                "p_mean": round(sum(h["p_home"] for h in chunk) / len(chunk), 3),
                "y_rate": round(sum(h["y"] for h in chunk) / len(chunk), 3),
                "n": len(chunk),
            })
        report["calibration_deciles"] = bins

        # глазная проверка: implied-фавориты с p>=0.70 — сколько промахнули
        fav = [h for h in hist if h["p_home"] >= 0.70]
        if fav:
            report["fav070_n"] = len(fav)
            report["fav070_hit_rate"] = round(
                sum(h["y"] for h in fav) / len(fav), 3)

    sched = load_jsonl(SCHED)
    report["schedule_rows"] = len(sched)
    report["future_note"] = ("модуль прогноза отсутствует — будущие матчи "
                             "без edge-оценки; бейслайн готов к сравнению")

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"ARMED-SOLVE: baseline written -> {OUT}")


if __name__ == "__main__":
    main()
