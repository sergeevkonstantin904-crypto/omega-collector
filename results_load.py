#!/usr/bin/env python3
# A1: multi-league FBref results loader (epl, esp, ita, ger, fra)
# Idempotent: re-runs write nothing new (skipped == total).
# Purges records with teams outside the league dictionary (e.g. playoff legs).
import csv
import json
import os
import unicodedata

LEAGUES = [
    ("epl", "data/fbref/epl-2025-26-results.csv", "data/results_epl.jsonl", (20, 38)),
    ("esp", "data/fbref/esp-2025-26-results.csv", "data/results_esp.jsonl", (20, 38)),
    ("ita", "data/fbref/ita-2025-26-results.csv", "data/results_ita.jsonl", (20, 38)),
    ("ger", "data/fbref/ger-2025-26-results.csv", "data/results_ger.jsonl", (18, 34)),
    ("fra", "data/fbref/fra-2025-26-results.csv", "data/results_fra.jsonl", (18, 34)),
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
ITA_TEAMS = [
    "Atalanta", "Bologna", "Cagliari", "Como", "Cremonese",
    "Fiorentina", "Genoa", "Hellas Verona", "Inter", "Juventus",
    "Lazio", "Lecce", "Milan", "Napoli", "Parma", "Pisa",
    "Roma", "Sassuolo", "Torino", "Udinese",
]
GER_TEAMS = [
    "Augsburg", "Bayern Munich", "Borussia Dortmund",
    "Borussia Mönchengladbach", "Eintracht Frankfurt", "Freiburg",
    "Hamburger SV", "Heidenheim", "Hoffenheim", "Köln", "Mainz 05",
    "RB Leipzig", "St Pauli", "Union Berlin", "Werder Bremen",
    "Wolfsburg", "Stuttgart", "Leverkusen",
    "Bayern München", "Borussia M'gladbach", "FC Köln", "1. FC Köln",
    "VfB Stuttgart", "SC Freiburg", "TSG Hoffenheim",
    "Bayer Leverkusen", "Bayer 04 Leverkusen", "1. FSV Mainz 05",
    "St. Pauli", "Dortmund", "Frankfurt", "Gladbach",
]
# Names exactly as FBref writes them in the Ligue 1 2025-26 schedule CSV.
FRA_TEAMS = [
    "Paris SG", "Marseille", "Monaco", "Lille", "Lyon", "Nice",
    "Lens", "Rennes", "Strasbourg", "Brest", "Toulouse", "Nantes",
    "Auxerre", "Le Havre", "Angers", "Metz", "Lorient", "Paris FC",
    # accepted variants
    "Paris S-G", "Paris Saint-Germain", "PSG", "Angers SCO",
    "Stade Rennais", "Havre AC", "Le Havre AC", "RC Lens",
    "LOSC Lille", "OL",
]
TEAM_SETS = {
    "epl": set(EPL_TEAMS),
    "esp": set(ESP_TEAMS),
    "ita": set(ITA_TEAMS),
    "ger": set(GER_TEAMS),
    "fra": set(FRA_TEAMS),
}

NEEDED = ["Wk", "Day", "Date", "Time", "Home", "Score", "Away"]


def find_header(rows):
    for i, row in enumerate(rows):
        cells = [c.strip() for c in row]
        if "Wk" in cells and "Date" in cells and "Home" in cells:
            colmap = {name: cells.index(name) for name in NEEDED if name in cells}
            if len(colmap) == len(NEEDED):
                return i, colmap
    return None, None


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


def load_existing(path, known_teams):
    """Read existing records; drop those with unknown teams (playoff legs)."""
    if not os.path.exists(path):
        return [], set()
    kept = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("home") in known_teams and r.get("away") in known_teams:
                kept.append(r)
    return kept, {r["match_id"] for r in kept}


def load_league(prefix, csv_path, out_path, known_teams, expected):
    if not os.path.exists(csv_path):
        print(f"RESULTS-WARN {prefix}: no file {csv_path}, skipped")
        return
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    header_idx, colmap = find_header(rows)
    if header_idx is None:
        print(f"RESULTS-FAIL {prefix}: header row 'Wk...Date...Home...Score' not found")
        for r in rows[:3]:
            print(f"RESULTS-DEBUG {prefix}: {r!r}")
        return
    existing, existing_ids = load_existing(out_path, known_teams)
    if os.path.exists(out_path):
        with open(out_path, "r", encoding="utf-8") as f:
            n_before = sum(1 for line in f if line.strip())
    else:
        n_before = 0
    purged = n_before - len(existing)
    total = written = skipped = 0
    unknown_teams = set()
    new_records = []
    for row in rows[header_idx + 1:]:
        if len(row) <= max(colmap.values()):
            continue
        wk = row[colmap["Wk"]].strip()
        date = row[colmap["Date"]].strip()
        time_f = row[colmap["Time"]].strip()
        home = row[colmap["Home"]].strip()
        away = row[colmap["Away"]].strip()
        score = row[colmap["Score"]].strip()
        if not date or not home or not away or not score:
            continue
        if date.count("-") != 2 or len(date) != 10:
            continue
        parsed = parse_score(score)
        if parsed is None:
            continue
        hg, ag = parsed
        if home not in known_teams:
            unknown_teams.add(home)
        if away not in known_teams:
            unknown_teams.add(away)
        if home not in known_teams or away not in known_teams:
            continue
        total += 1
        local, utc7 = parse_time(time_f)
        d = date.replace("-", "")
        match_id = f"{prefix}-{d}-{slugify(home)}-{slugify(away)}"
        if match_id in existing_ids:
            skipped += 1
            continue
        new_records.append({
            "match_id": match_id,
            "league": prefix,
            "season": "2025-26",
            "wk": int(wk) if wk.isdigit() else -1,
            "date": date,
            "kickoff_local": local,
            "kickoff_utc7": utc7,
            "home": home,
            "away": away,
            "home_goals": hg,
            "away_goals": ag,
        })
        existing_ids.add(match_id)
        written += 1
    all_records = existing + new_records
    if new_records or purged > 0:
        with open(out_path, "w", encoding="utf-8") as f:
            for r in all_records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"RESULTS-LOAD {prefix}: total={total} written={written} skipped={skipped}")
    if purged > 0:
        print(f"RESULTS-PURGE {prefix}: removed {purged} records with unknown teams")
    for t in sorted(unknown_teams):
        print(f"RESULTS-UNKNOWN-TEAM {prefix}: {t}")
    if total == 0:
        for r in rows[header_idx + 1:header_idx + 4]:
            print(f"RESULTS-DEBUG {prefix}: {r!r}")
    if not all_records:
        print(f"RESULTS-CHECK {prefix} skipped: no results yet")
        return
    exp_teams, exp_games = expected
    teams = {}
    weeks = set()
    for r in all_records:
        teams[r["home"]] = teams.get(r["home"], 0) + 1
        teams[r["away"]] = teams.get(r["away"], 0) + 1
        weeks.add(r["wk"])
    n_teams = len(teams)
    each = all(v == exp_games for v in teams.values()) if teams else False
    each_s = str(exp_games) if each else "MISMATCH"
    print(f"RESULTS-CHECK {prefix} teams={n_teams} each={each_s} weeks={len(weeks)}")
    if n_teams != exp_teams or not each or len(weeks) < exp_games:
        print(f"RESULTS-FAIL {prefix}: counts mismatch, inspect data/fbref CSV")
        for t in sorted(teams):
            print(f"RESULTS-TEAMS {prefix}: {t}={teams[t]}")


def main():
    for prefix, csv_path, out_path, expected in LEAGUES:
        load_league(prefix, csv_path, out_path, TEAM_SETS[prefix], expected)


if __name__ == "__main__":
    main()
