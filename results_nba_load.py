#!/usr/bin/env python3
"""results_nba_load.py — NBA results loader v3.

v2 опирался на data/raw/*.jsonl.gz, но снапшоты собираются кроном кэфов
ДО старта матчей: status.state там всегда "pre"/"in", "post" не бывает.
Отсюда post_events=0 в каждом прогоне и невозможность записать хоть один
результат. v3 сам ходит в открытый ESPN scoreboard за последние
RESULTS_DAYS прошедших дат (тот же эндпоинт, что и расписание) и
вычленяет финальные счёта. Разбор сырых снапшотов сохранён как второй
источник — уже собранное не пропадает.

Идемпотентность: повторные прогоны пишут только новые match_id.
Маркеры: NBA-RAW / NBA-FETCH / RESULTS-NBA / NBA-SOURCES /
NBA-UNKNOWN-TEAM / RESULTS-CHECK nba.
"""
import glob
import gzip
import json
import os
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone

OUT = "data/results_nba.jsonl"
ESPN_URL = ("https://site.api.espn.com/apis/site/v2/sports/"
            "basketball/nba/scoreboard?dates={date}")
ESPN_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json,*/*;q=0.8",
    "Connection": "close",
}
RESULTS_DAYS = 65  # v3.1: старт сезона 2026-10-22 — бэкфилл всей истории сезона (~450 матчей)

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
    """NBA-сезон из даты матча: месяцы июль-декабрь -> YYYY-YY+1;
    январь-июнь -> YYYY-1-YY. Пустая/битая дата -> ''."""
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
    """Если запись оборачивает JSON в строку 'body' — распаковать."""
    if isinstance(obj, dict) and isinstance(obj.get("body"), str):
        try:
            return json.loads(obj["body"])
        except json.JSONDecodeError:
            return None
    return obj


def iter_events(obj):
    """Рекурсивно отдаёт event-подобные словари (status + competitions)."""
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


def _score_int(v):
    """Счёт ESPN: строка '112', число или {'value': 112.0} -> int или None."""
    if isinstance(v, dict):
        v = v.get("value", v.get("displayValue", ""))
    try:
        return int(str(v).strip())
    except (ValueError, TypeError):
        return None


def extract_result(e):
    """Финальный счёт (state == post) из ESPN event или None."""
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
        nm = (team.get("displayName") or team.get("name")
              or team.get("abbreviation") or "")
        score = _score_int(comp.get("score"))
        if score is None:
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


def add_result(r, existing, seen_new, unknown, new_records):
    """Добавить финальный результат, если он новый. -> True если добавлен."""
    date, home, away = r
    hn = TEAM_MAP.get(home[0])
    an = TEAM_MAP.get(away[0])
    if hn is None or an is None:
        unknown[home[0] if hn is None else away[0]] = 1
        return False
    ymd = date[:10].replace("-", "") if len(date) >= 10 else ""
    if not ymd:
        return False
    match_id = f"nba-{ymd}-{hn}-{an}"
    if match_id in existing or match_id in seen_new:
        return False
    seen_new.add(match_id)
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
    return True


def load_raw(files, existing, seen_new, unknown, new_records, seen_sources):
    """Второй источник: разбор сырых снапшотов (post там редкость, но
    уже собранное не пропадаем)."""
    matched_records = post_events = total = 0
    debug_shown = 0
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
                            print(f"NBA-DEBUG: non-json line in {path}: "
                                  f"{line[:120]!r}")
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
                        if add_result(r, existing, seen_new, unknown,
                                      new_records):
                            total += 1
                    if matched:
                        matched_records += 1
                    elif not src and debug_shown < 5:
                        print(f"NBA-DEBUG: unrecognized record shape in "
                              f"{path}: {line[:200]!r}")
                        debug_shown += 1
        except OSError as exc:
            print(f"NBA-DEBUG: cannot read {path}: {exc}")
    return matched_records, post_events, total


def fetch_past_days(existing, seen_new, unknown, new_records):
    """Главный источник v3: ESPN scoreboard за последние RESULTS_DAYS дат."""
    today = datetime.now(timezone.utc).date()
    days_ok = days_fail = fetched_events = 0
    for offset in range(RESULTS_DAYS + 1):
        date = today - timedelta(days=offset)
        url = ESPN_URL.format(date=date.strftime("%Y%m%d"))
        req = urllib.request.Request(url, headers=ESPN_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            days_fail += 1
            print(f"NBA-FETCH {date}: fetch-failed {exc!r}")
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            days_fail += 1
            print(f"NBA-FETCH {date}: bad json")
            continue
        day_new = 0
        for e in iter_events(payload):
            r = extract_result(e)
            if r is None:
                continue
            fetched_events += 1
            if add_result(r, existing, seen_new, unknown, new_records):
                day_new += 1
        days_ok += 1
        print(f"NBA-FETCH {date}: post_events_seen={fetched_events} "
              f"new={day_new}")
    print(f"NBA-FETCH: days_ok={days_ok} days_failed={days_fail}")
    return fetched_events


def main():
    files = sorted(glob.glob("data/raw/*.jsonl.gz"))
    print(f"NBA-RAW: files={len(files)}"
          + ("" if files else " (ok — v3 не зависит от raw, идёт прямым fetch)"))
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
    new_records = []
    seen_new = set()
    unknown = {}
    seen_sources = {}
    matched_records = post_events = raw_total = 0
    if files:
        matched_records, post_events, raw_total = load_raw(
            files, existing, seen_new, unknown, new_records, seen_sources)
    fetched = fetch_past_days(existing, seen_new, unknown, new_records)
    written = len(new_records)
    if new_records:
        with open(OUT, "a", encoding="utf-8") as f:
            for r in new_records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print("NBA-DEBUG: sample new match_id: " +
              ", ".join(r["match_id"] for r in new_records[:3]))
    print(f"RESULTS-NBA: matched={matched_records} post_events={post_events} "
          f"raw_total={raw_total} fetched={fetched} written={written}")
    if seen_sources:
        print("NBA-SOURCES: " + ", ".join(
            f"{k}={v}" for k, v in sorted(seen_sources.items())))
    for t in sorted(unknown):
        print(f"NBA-UNKNOWN-TEAM: {t}")
    if os.path.exists(OUT):
        n = sum(1 for ln in open(OUT, encoding="utf-8") if ln.strip())
        print(f"RESULTS-CHECK nba: records={n}")
    else:
        print("RESULTS-CHECK nba: no results yet (fetch failed everywhere)")


if __name__ == "__main__":
    main()
