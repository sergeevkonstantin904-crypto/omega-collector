#!/usr/bin/env python3
# A1 v2: NBA results loader from data/raw snapshots (dated files, mixed sources).
# Unwraps espn records of shape {"source": ..., "body": "<json string>"}.
# Writes final scores (state == post) into data/results_nba.jsonl.
# Idempotent: re-runs write nothing new.
# Self-diagnosing: prints samples when nothing parses.
#
# v2 (2026-12-21):
#   1. FIX: TEAM_MAP slug forms aligned with schedule match_id —
#      golden-steyt / nyu-york / novyy-orlean / san-antonio (with hyphen),
#      full names and tricodes. v1 wrote ids that never match schedule
#      universe ids (silent join loss on first played games).
#   2. FIX: season derived from match date (NBA year starts in July),
#      was hardcoded "2025-26" while live ESPN data is season 2026-27.
#   3. DEBUG: new-record sample line printed for cross-check vs schedule.
import glob
import gzip
import json
import os
import unicodedata

OUT = "data/results_nba.jsonl"

TEAM_MAP = {
    "Atlanta Hawks": "atlanta", "Boston Celtics": "boston",
    "Brooklyn Nets": "bruklin", "Charlotte Hornets": "sharlott",
    "Chicago Bulls": "chikago", "Cleveland Cavaliers": "klivlend",
    "Dallas Mavericks": "dallas", "Denver Nuggets": "denver",
    "Detroit Pistons": "detroyt", "Golden State Warriors": "golden-steyt",
    "Houston Rockets": "khyuston", "Indiana Pacers": "indiana",
    "LA Clippers": "klippers", "Los Angeles Clippers": "klippers",
    "Los Angeles Lakers": "leykers", "LA Lakers": "leykers",
    "Miami Heat": "mayami", "Memphis Grizzlies": "memfis",
    "Milwaukee Bucks": "miluoki", "Minnesota Timberwolves": "minnesota",
    "New Orleans Pelicans": "novyy-orlean", "New York Knicks": "nyu-york",
    "Oklahoma City Thunder": "oklakhoma", "Orlando Magic": "orlando",
    "Philadelphia 76ers": "filadelfiya", "Phoenix Suns": "finiks",
    "Portland Trail Blazers": "portlend", "Sacramento Kings": "sakramento",
    "San Antonio Spurs": "san-antonio", "Toronto Raptors": "toronto",
    "Utah Jazz": "yuta", "Washington Wizards": "vashington",
    "ATL": "atlanta", "BOS": "boston", "BKN": "bruklin",
    "CHA": "sharlott", "CHI": "chikago", "CLE": "klivlend",
    "DAL": "dallas", "DEN": "denver", "DET": "detroyt",
    "GSW": "golden-steyt", "HOU": "khyuston", "IND": "indiana",
    "LAC": "klippers", "LAL": "leykers", "MIA": "mayami",
    "MEM": "memfis", "MIL": "miluoki", "MIN": "minnesota",
    "NOP": "novyy-orlean", "NYK": "nyu-york", "OKC": "oklakhoma",
    "ORL": "orlando", "PHI": "filadelfiya", "PHX": "finiks",
    "POR": "portlend", "SAC": "sakramento", "SAS": "san-antonio",
    "TOR": "toronto", "UTA": "yuta", "WAS": "vashington",
}


def slugify(name):
    s = unicodedata.normalize("NFD", name)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    for ch in [".", "'", "\u2019"]:
        s = s.replace(ch, "")
    s = s.replace(" ", "-")
    return s


def season_from_ymd(ymd):
    """v2: NBA-сезон из даты матча: YYYY-MM, месяцы июль-декабрь ->
    YYYY-YY+1; январь-июнь -> YYYY-1-YY. Пустая/битая дата -> ''."""
    if not (isinstance(ymd, str) and len(ymd) == 8 and ymd.isdigit()):
        return ""
    y = int(ymd[:4])
    m = int(ymd[4:6])
    if m >= 7:
        return f"{y}-{(y + 1) % 100:02d}"
    return f"{y - 1}-{y % 100:02d}"


def get_source(obj):
    if not isinstance(obj, dict):
        return ""
    for key in ("source", "src", "provider", "book"):
        v = obj.get(key)
        if isinstance(v, str):
            return v.lower()
        if isinstance(v, dict):
            name = v.get("name") or v.get("id") or ""
            if isinstance(name, str) and name:
                return name.lower()
    return ""


def unwrap(obj):
    """If the record wraps JSON in a 'body' string, parse it out."""
    if isinstance(obj, dict) and isinstance(obj.get("body"), str):
        try:
            return json.loads(obj["body"])
        except json.JSONDecodeError:
            return None
    return obj


def iter_events(obj):
    """Recursively yield event-like dicts (with status + competitions)."""
    if isinstance(obj, dict):
        if "events" in obj and isinstance(obj["events"], list):
            for e in obj["events"]:
                yield from iter_events(e)
        elif "competitions" in obj and "status" in obj:
            yield obj
        for key in ("leagues", "league", "sports"):
            v = obj.get(key)
            if v is not None:
                yield from iter_events(v)
    elif isinstance(obj, list):
        for e in obj:
            yield from iter_events(e)


def extract_result(e):
    if not isinstance(e, dict):
        return None
    comps = e.get("competitions") or []
    if not comps:
        return None
    c = comps[0]
    competitors = c.get("competitors") or []
    home = away = None
    for comp in competitors:
        ha = comp.get("homeAway")
        team = comp.get("team") or {}
        nm = team.get("displayName") or team.get("name") or team.get("abbreviation") or ""
        try:
            score = int(str(comp.get("score", "")).strip())
        except ValueError:
            return None
        if ha == "home":
            home = (nm, score)
        elif ha == "away":
            away = (nm, score)
    if not home or not away:
        return None
    state = ((e.get("status") or {}).get("type") or {}).get("state", "")
    if state != "post":
        return None
    return e.get("date") or "", home, away


def main():
    files = sorted(glob.glob("data/raw/*.jsonl.gz"))
    print(f"NBA-RAW: files={len(files)}")
    if not files:
        print("NBA-DEBUG: no raw files found")
        return
    existing = set()
    if os.path.exists(OUT):
        with open(OUT, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        existing.add(json.loads(line)["match_id"])
                    except (json.JSONDecodeError, KeyError):
                        pass
    total = written = skipped = 0
    unknown = {}
    post_events = 0
    seen_sources = {}
    debug_shown = 0
    matched_records = 0
    new_records = []
    for path in files:
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        if debug_shown < 3:
                            print(f"NBA-DEBUG: non-json line in {path}: {line[:120]!r}")
                            debug_shown += 1
                        continue
                    src = get_source(obj)
                    if src:
                        seen_sources[src] = seen_sources.get(src, 0) + 1
                    if src and src != "espn":
                        continue
                    inner = unwrap(obj)
                    if inner is None:
                        if debug_shown < 3:
                            print(f"NBA-DEBUG: body not parseable in {path}")
                            debug_shown += 1
                        continue
                    matched = False
                    for e in iter_events(inner):
                        matched = True
                        r = extract_result(e)
                        if r is None:
                            continue
                        post_events += 1
                        date, home, away = r
                        hn = TEAM_MAP.get(home[0])
                        an = TEAM_MAP.get(away[0])
                        if hn is None or an is None:
                            unknown[home[0] if hn is None else away[0]] = 1
                            continue
                        total += 1
                        ymd = date[:10].replace("-", "") if len(date) >= 10 else ""
                        if not ymd:
                            continue
                        match_id = f"nba-{ymd}-{hn}-{an}"
                        if match_id in existing:
                            skipped += 1
                            continue
                        new_records.append({
                            "match_id": match_id,
                            "league": "nba",
                            "season": season_from_ymd(ymd),
                            "kickoff_utc": date,
                            "home": hn,
                            "away": an,
                            "home_goals": home[1],
                            "away_goals": away[1],
                        })
                        existing.add(match_id)
                        written += 1
                    if matched:
                        matched_records += 1
                    elif not src and debug_shown < 5:
                        print(f"NBA-DEBUG: unrecognized record shape in {path}: {line[:200]!r}")
                        debug_shown += 1
        except OSError as exc:
            print(f"NBA-DEBUG: cannot read {path}: {exc}")
    if new_records:
        with open(OUT, "a", encoding="utf-8") as f:
            for r in new_records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print("NBA-DEBUG: sample new match_id: " +
              ", ".join(r["match_id"] for r in new_records[:3]))
    print(f"RESULTS-NBA: matched={matched_records} post_events={post_events} "
          f"total={total} written={written} skipped={skipped}")
    if seen_sources:
        print("NBA-SOURCES: " + ", ".join(
            f"{k}={v}" for k, v in sorted(seen_sources.items())))
    for t in sorted(unknown):
        print(f"NBA-UNKNOWN-TEAM: {t}")
    if post_events == 0 and debug_shown == 0:
        try:
            with gzip.open(files[0], "rt", encoding="utf-8") as f:
                sample = next((ln for ln in f if ln.strip()), "")
            if sample:
                print(f"NBA-DEBUG: sample record: {sample[:300]!r}")
        except Exception:
            pass
    if os.path.exists(OUT):
        n = sum(1 for ln in open(OUT, encoding="utf-8") if ln.strip())
        print(f"RESULTS-CHECK nba: records={n}")
    else:
        print("RESULTS-CHECK nba: no results yet (no finished games in window)")


if __name__ == "__main__":
    main()
