"""core/match_links.py — связка availability-записей с расписанием матчей.

Чистые функции: без сети, без времени, без случайности.

K3.3 (match_links): связывает availability-записи (контракт K5.3) с матчами
из data/schedule.jsonl. Связь = (dedup_key, match_id, side), окно WINDOW_HOURS
до kickoff. Порог ARMED N7 (>=100 матчей со связками) мониторится функцией
armed_stats; финальное определение порога — за ядром R8.4.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, List

WINDOW_HOURS = 72


def _parse_ts(value):
    """ISO-метка -> aware-datetime или None (битая метка — не ValueError)."""
    try:
        dt = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_schedule(path: str) -> List[Dict]:
    """data/schedule.jsonl -> отсортированный список матчей (по kickoff).

    Битые строки пропускаются (не ValueError). Отсутствующий файл — [].
    """
    rows = []
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                ko = _parse_ts(d.get("kickoff"))
                if ko is None or not d.get("match_id"):
                    continue
                rows.append({
                    "match_id": d["match_id"],
                    "home": d.get("home") or "",
                    "away": d.get("away") or "",
                    "league": d.get("league") or "",
                    "kickoff": ko,
                })
    rows.sort(key=lambda m: (m["kickoff"], m["match_id"]))
    return rows


def link_records(records: List[Dict], schedule: List[Dict],
                 window_hours: int = WINDOW_HOURS) -> List[Dict]:
    """Связывает availability-записи с матчами.

    Связь, только если club записи совпал с home ИЛИ away матча и метка
    записи легла в окно [kickoff - WINDOW_HOURS, kickoff). Соперник и
    записи вне окна не связываются. Клуб-с-двумя-матчами в окне —
    ближайший по kickoff. Запись без club, с битым ts — пропуск.
    Выход детерминирован: сортировка (match_id, dedup_key, side).
    """
    window = timedelta(hours=window_hours)
    out = []
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        club = rec.get("club")
        if not club:
            continue
        ts = _parse_ts(rec.get("ts_published"))
        if ts is None:
            continue
        best = None
        for m in schedule:
            if club != m.get("home") and club != m.get("away"):
                continue
            ko = m.get("kickoff")
            if not isinstance(ko, datetime):
                continue
            if not (ko - window <= ts < ko):
                continue
            if best is None or ko < best["kickoff"]:
                best = m
        if best is None:
            continue
        out.append({
            "match_id": best["match_id"],
            "side": "home" if club == best["home"] else "away",
            "dedup_key": rec.get("dedup_key", ""),
            "player": rec.get("player", ""),
            "club": club,
        })
    out.sort(key=lambda x: (x["match_id"], x["dedup_key"], x["side"]))
    return out


def armed_stats(links: List[Dict]) -> Dict:
    """Мониторинг порога ARMED N7: матчи со связками и обеими сторонами."""
    by_match: Dict[str, set] = {}
    for l in links or []:
        by_match.setdefault(l["match_id"], set()).add(l["side"])
    both = sum(1 for sides in by_match.values()
               if "home" in sides and "away" in sides)
    return {"matches": len(by_match), "links": len(links), "both_sided": both}


def write_links(path: str, links: List[Dict]) -> None:
    """Атомарная перезапись data/match_links.jsonl (tmp + os.replace)."""
    if not path:
        return
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        for l in links:
            fh.write(json.dumps(l, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp_path, path)
