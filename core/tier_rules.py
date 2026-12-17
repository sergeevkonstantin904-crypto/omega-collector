"""core/tier_rules.py — тирование источников и разрешение конфликтов.

T1 — приоритетные источники; при конфликте (одинаковый player+event_type)
остаётся запись с наименьшим номером тира.
"""
from __future__ import annotations

from typing import Dict, List

SOURCE_TIERS: Dict[str, int] = {
    "sportsru": 1,
    "bbref": 1,
    "championat": 2,
    "sportsexpress": 2,
    "vtb": 2,
    "telegram": 3,
}
DEFAULT_TIER = 3


def tier_of(source: str) -> int:
    return SOURCE_TIERS.get((source or "").lower(), DEFAULT_TIER)


def resolve_conflicts(records: List[Dict]) -> List[Dict]:
    """Группировка по (player, event_type); в группе остаётся запись с лучшим тиром.

    Порядок групп сохраняется по первому появлению.
    """
    best: Dict = {}
    order: List = []
    for rec in records:
        key = (rec.get("player", ""), rec.get("event_type", ""))
        if key not in best:
            best[key] = rec
            order.append(key)
        elif tier_of(rec.get("source")) < tier_of(best[key].get("source")):
            best[key] = rec
    return [best[k] for k in order]
