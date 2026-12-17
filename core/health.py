"""core/health.py — журнал здоровья конвейера.

Записи: parse_error (битая фикстура/страница), source_unavailable (сеть).
Чистое ядро: без сети, без случайности; время приходит снаружи.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Dict, List

ALLOWED = {"parse_error", "source_unavailable", "collect_start", "collect_done"}


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def append(path: str, entry: Dict, ts=None) -> Dict:
    """Дописывает запись журнала.

    ts=None и уже заданное поле entry["ts"] — поле сохраняется как есть
    (демо-режим детерминирован: ts пустой). Без ts и без передачи — utcnow().
    """
    if not os.path.dirname(path):
        os.makedirs(".", exist_ok=True)
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    e = dict(entry)
    if not e.get("event"):
        raise ValueError("health entry requires 'event'")
    if e.get("event") not in ALLOWED:
        raise ValueError(f"unknown health event: {e['event']!r}")
    if ts is not None:
        e["ts"] = ts
    if "ts" not in e:
        e["ts"] = utcnow()
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n")
    return e


def read(path: str) -> List[Dict]:
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def events(path: str, event_type: str) -> List[Dict]:
    return [e for e in read(path) if e.get("event") == event_type]
