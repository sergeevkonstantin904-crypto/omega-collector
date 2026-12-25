#!/usr/bin/env python3
# ARMED elo v1 (2026-12-25): walk-forward Elo over nba-111.
# Рейтинги обновляются строго по ходу времени (пре-гейм прогноз), свип
# K/HCA, бленд модель+implied. Эталон — brier=0.2259 из armed_baseline.json.
# ВАЖНО: выбор гиперпараметров по той же выборке (n=111) — риск подгонки;
# в отчёте помечено. Увеличение выборки = следующий обязательный шаг.
import json
import math
import os
from collections import defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
UNI = os.path.join(BASE, "data", "armed_universe.jsonl")
OUT = os.path.join(BASE, "data", "armed_elo_report.json")
BASELINE_BRIER = 0.2259  # armed_baseline.json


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


def implied_home(odds):
    try:
        oh = odds["home"]["close"]["odds"]
        oa = odds["away"]["close"]["odds"]
    except (KeyError, TypeError):
        return None
    if not oh or not oa or oh <= 1.0 or oa <= 1.0:
        return None
    ih, ia = 1.0 / oh, 1.0 / oa
    return ih / (ih + ia)


def brier(pairs):
    return sum((p - y) ** 2 for p, y, _ in pairs) / len(pairs)


def run_elo(rows, k, hca):
    ratings = defaultdict(lambda: 1500.0)
    preds = []
    for r in rows:
        eh, ea = ratings[r["home"]], ratings[r["away"]]
        p_model = 1.0 / (1.0 + 10.0 ** (-((eh + hca) - ea) / 400.0))
        p_impl = r["p_impl"]
        preds.append((p_model, r["y"], p_impl))
        ratings[r["home"]] += k * (r["y"] - p_model)
        ratings[r["away"]] += k * ((1.0 - r["y"]) - (1.0 - p_model))
    return preds, ratings


def main():
    uni = load_jsonl(UNI)
    rows = []
    for r in uni:
        if r["league"] != "nba":
            continue
        p = implied_home(r.get("odds") or {})
        oc = r.get("outcome") or {}
        hg, ag = oc.get("home_goals"), oc.get("away_goals")
        if p is None or hg is None or ag is None:
            continue
        rows.append({"home": r["home"], "away": r["away"],
                     "date": r["date"], "ko": r.get("kickoff_utc") or "",
                     "p_impl": p, "y": 1.0 if hg > ag else 0.0})
    rows.sort(key=lambda r: (r["date"], r["ko"]))
    n = len(rows)
    hw = sum(r["y"] for r in rows) / n
    print(f"rows={n} home_win_rate={hw:.3f}")

    ks = (8, 16, 24, 32, 48)
    hcas = (50, 75, 100, 125)
    sweep = []
    for k in ks:
        for hca in hcas:
            preds, _ = run_elo(rows, k, hca)
            sweep.append({"k": k, "hca": hca, "brier_model": round(brier(preds), 4)})
    sweep.sort(key=lambda x: x["brier_model"])
    best = sweep[0]
    preds, ratings = run_elo(rows, best["k"], best["hca"])

    blends = []
    for w in range(0, 11):
        w = w / 10.0
        bp = [(w * p + (1 - w) * pi, y, pi) for p, y, pi in preds]
        blends.append({"w_model": round(w, 1), "brier": round(brier(bp), 4)})
    blends.sort(key=lambda x: x["brier"])
    best_blend = blends[0]
    pure_impl = next(b for b in blends if b["w_model"] == 0.0)

    report = {
        "n": n,
        "baseline_brier": BASELINE_BRIER,
        "brier_const_home": round(sum((hw - r["y"]) ** 2 for r in rows) / n, 4),
        "sweep_top5": sweep[:5],
        "best": best,
        "overfit_note": "гиперпараметры выбраны на той же выборке (in-sample)",
        "blend_top5": blends[:5],
        "best_blend": best_blend,
        "pure_implied_blend": pure_impl,
        "verdict": ("model+implied beats implied"
                    if best_blend["brier"] < pure_impl["brier"]
                    else "model adds no signal over implied"),
        "ratings_top5": sorted(ratings.items(), key=lambda x: -x[1])[:5],
        "ratings_bottom5": sorted(ratings.items(), key=lambda x: x[1])[:5],
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"ARMED-ELO: report written -> {OUT}")


if __name__ == "__main__":
    main()
