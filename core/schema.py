"""core/schema.py — хранилище записей с хеш-цепочкой целостности.

Формат: JSONL. Первая запись ссылается на GENESIS; каждая следующая — на
row_sha предыдущей. Поле row_sha считается от payload (REQUIRED-поля).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Dict, List, Tuple

from core import dedup

GENESIS = "GENESIS"
ALLOWED_EVENTS = {"injury", "roster_in", "roster_out", "preview_disabled"}
REQUIRED = ["source", "event_type", "player", "team", "league", "ts", "text", "text_hash"]
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class ValidationError(ValueError):
    pass


def row_sha_of(prev_sha: str, payload: Dict) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256((prev_sha + "|" + blob).encode("utf-8")).hexdigest()


def _validate_record(rec: Dict) -> None:
    missing = [k for k in REQUIRED if k not in rec]
    if missing:
        raise ValidationError(f"missing fields: {missing}")
    if rec["event_type"] not in ALLOWED_EVENTS:
        raise ValidationError(f"bad event_type: {rec['event_type']!r}")
    ts = rec.get("ts") or ""
    if not _TS_RE.match(ts):
        raise ValidationError(f"bad ts: {ts!r}")
    try:
        datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValidationError(f"bad ts: {ts!r}")
    if not (rec.get("text") or "").strip():
        raise ValidationError("empty text")
    if rec["event_type"] != "preview_disabled" and not (rec.get("player") or "").strip():
        raise ValidationError("player required")
    expected = dedup.text_hash(rec["text"])
    if rec["text_hash"] != expected:
        raise ValidationError("text_hash mismatch")


def load(path: str) -> List[Dict]:
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def append(path: str, rec: Dict) -> str:
    """Добавляет запись. Возвращает 'new' или 'dup'. Дубликат — не пишется."""
    rows = load(path)
    th = rec.get("text_hash") or dedup.text_hash(rec["text"])
    rec["text_hash"] = th
    for row in rows:
        if row["source"] == rec["source"] and row["text_hash"] == th:
            return "dup"
    _validate_record(rec)
    prev = rows[-1]["row_sha"] if rows else GENESIS
    payload = {k: rec[k] for k in REQUIRED}
    rec["prev_sha"] = prev
    rec["row_sha"] = row_sha_of(prev, payload)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    return "new"


def validate(path: str) -> List[str]:
    """Возвращает список дефектов хранилища; пустой список — хранилище цело."""
    rows = load(path)
    errors: List[str] = []
    prev = GENESIS
    seen = set()
    for i, row in enumerate(rows):
        missing = [k for k in REQUIRED if k not in row]
        if missing:
            errors.append(f"row {i}: missing {missing}")
            continue
        if not _TS_RE.match(row["ts"]):
            errors.append(f"row {i}: bad ts")
        if row["event_type"] not in ALLOWED_EVENTS:
            errors.append(f"row {i}: bad event_type")
        if not (row["text"] or "").strip():
            errors.append(f"row {i}: empty text")
        if row["event_type"] != "preview_disabled" and not (row.get("player") or "").strip():
            errors.append(f"row {i}: player required")
        key = (row["source"], row["text_hash"])
        if key in seen:
            errors.append(f"row {i}: duplicate")
        seen.add(key)
        payload = {k: row[k] for k in REQUIRED}
        if row.get("row_sha") != row_sha_of(prev, payload):
            errors.append(f"row {i}: row_sha mismatch")
        if row.get("prev_sha") != prev:
            errors.append(f"row {i}: prev_sha mismatch")
        prev = row.get("row_sha", prev)
    return errors
