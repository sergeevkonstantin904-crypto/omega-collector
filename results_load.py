#!/usr/bin/env python3
# A1: multi-league FBref results loader (epl, esp)
# Idempotent: re-runs write nothing new (skipped == total).
import csv
import io
import json
import os
import unicodedata

LEAGUES = [
    ("epl", "data/fbref/epl-2025-26-results.csv", "data/results_epl.jsonl"),
    ("esp", "data/fbref/esp-2025-26-results.csv", "data/results_esp.jsonl"),
]

EPL_TEAMS = [
    "Liverpool", "Bournemouth", "Aston Villa", "Newcastle", "Brighton",
    "Fulham", "Tottenham", "Burnley", "Sunderland", "West Ham",
    "Wolves", "Manchester City", "Chelsea", "Crystal Palace",
    "Nottingham", "Brentford", "Manchester Utd", "Leeds United",
    "Everton", "Arsenal",
]
ESP_TEAMS = [
    "Barcelona", "Real Madrid", "Villarreal", "Atlético Madrid",
    "Real Betis", "Celta Vigo", "Getafe", "Rayo Vallecano", "Valencia",
    "Real Sociedad", "Espanyol", "Athletic Club", "Sevilla", "Alavés",
    "Elche", "Levante", "Osasuna", "Mallorca", "Girona", "Oviedo",
]
TEAM_SETS = {"epl": set(EPL_TEAMS), "esp": set(ESP_TEAMS)}


def slugify(name):
    s = unicodedata.normalize("NFD", name)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    for ch in [".", "'", "\u2019"]:
        s = s.replace(ch, "")
    s = s.replace(" ", "-")
    return s


def parse_score(field):
    if field is None:
        return None
    field = field.strip()
    for sep in ["\u2013", "-"]:
        if sep in field:
            parts = field.split(sep)
            if len(parts) != 2:
                return None
            try:
                h, a = int(parts[0].strip()), int(parts[1].strip())
            except ValueError:
                return None
            if h < 0 or a < 0:
                return None
            return h, a
    return None


def parse_time(field):
    if not field:
        return "", ""
    field = field.strip()
    local = field.split(" ")[0]
    utc7 = ""
    if "(" in field and ")" in field:
        utc7 = field[field.index("(") + 1:field.index(")")].strip()
    return local, utc7


def load_existing_ids(path):
    if not os.path.exists(path):
        return set()
    ids = set()
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ids.add(json.loads(line)["match_id"])
            except (json.JSONDecodeError, KeyError):
                continue
    return ids


def load_league(prefix, csv_path, out_path, known_teams):
    if not os.path.exists(csv_path):
        print(f"RESULTS-WARN {prefix}: no file {csv_path}, skipped")
        return
    existing = load_existing_ids(out_path)
    total = written = skipped = 0
    unknown_teams = set()
    records = []
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        for row in reader:
            if not row or len(row) < 7:
                continue
            wk, day, date, time_f, home, score, away = row[:7]
            if not date or not home or not away or not score:
                continue
            if date.count("-") != 2 or len(date) != 10:
                continue  # garbage UI rows
            parsed = parse_score(score)
            if parsed is None:
                continue
            hg, ag = parsed
            if home not in known_teams or away not in known_teams:
                unknown_teams.add(home if home not in known_teams else away)
                continue
            total += 1
            local, utc7 = parse_time(time_f)
            d = date.replace("-", "")
            match_id = f"{prefix}-{d}-{slugify(home)}-{slugify(away)}"
            if match_id in existing:
                skipped += 1
                continue
            records.append({
                "match_id": match_id,
                "league": prefix,
                "season": "2025-26",
                "wk": int(wk) if wk.strip().isdigit() else -1,
                "date": date,
                "kickoff_local": local,
                "kickoff_utc7": utc7,
                "home": home,
                "away": away,
                "home_goals": hg,
                "away_goals": ag,
            })
            existing.add(match_id)
            written += 1
    if records:
        with open(out_path, "a", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"RESULTS-LOAD {prefix}: total={total} written={written} skipped={skipped}")
    for t in sorted(unknown_teams):
        print(f"RESULTS-UNKNOWN-TEAM {prefix}: {t}")
    # validation
    teams = {}
    weeks = set()
    with open(out_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            teams.setdefault(r["home"], 0)
            teams[r["home"]] += 1
            teams.setdefault(r["away"], 0)
            teams[r["away"]] += 1
            weeks.add(r["wk"])
    n_teams = len(teams)
    each = all(v == 38 for v in teams.values()) if teams else False
    print(f"RESULTS-CHECK {prefix} teams={n_teams} each={'38' if each else 'MISMATCH'} "
          f"weeks={len(weeks)}")
    if n_teams != 20 or not each or len(weeks) != 38:
        print(f"RESULTS-FAIL {prefix}: counts mismatch, inspect data/fbref CSV")


def main():
    for prefix, csv_path, out_path in LEAGUES:
        load_league(prefix, csv_path, out_path, TEAM_SETS[prefix])


if __name__ == "__main__":
    main()
