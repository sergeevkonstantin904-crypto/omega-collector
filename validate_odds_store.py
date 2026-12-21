#!/usr/bin/env python3
"""validate_odds_store.py — валидатор data/odds_log.jsonl + heartbeat.

Проверяет: SHA-цепочку odds_log, гвард price_class=="observed", гвард ts
(формат YYYY-MM-DDTHH:MM:SSZ), schema_version==1, resolution_seconds==300,
свежесть heartbeat (последний tick <= 25 ч).

Коды:
  0 — цепочка цела; heartbeat свеж, либо файла нет (HR-ABSENT, первый
      запуск), либо HR-STALE (WARNING: печать в лог, без падения —
      чтобы простой > 25 ч не давал красный шум каждые 5 минут;
      жёсткая сверка живости — в приёмке auditor'а по присланным файлам);
  1 — дефекты цепочки odds_log.
"""
from __future__ import annotations

import argparse
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from core import odds as odds_mod  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="validate_odds_store")
    ap.add_argument("--odds", default=None)
    ap.add_argument("--heartbeat", default=None)
    args = ap.parse_args(argv)
    odds_path = args.odds or os.path.join(BASE, "data", "odds_log.jsonl")
    hb_path = args.heartbeat or os.path.join(BASE, "data", "heartbeat.jsonl")

    rc = 0
    if not os.path.exists(odds_path):
        print("VALIDATION OK n=0 (odds_log absent)")
    else:
        errors = odds_mod.validate_odds(odds_path)
        if errors:
            for e in errors:
                print("VALIDATION FAIL: {0}".format(e))
            rc = 1
        else:
            n = len(odds_mod.load_odds(odds_path))
            print("VALIDATION OK n={0}".format(n))

    if not os.path.exists(hb_path):
        print("HR-ABSENT: heartbeat.jsonl not found (first run)")
    else:
        stale = odds_mod.heartbeat_stale(hb_path)
        if stale:
            # WARNING, не FAIL: exit 0 (см. docstring).
            print("WARNING {0}".format(stale))
            print("HEARTBEAT WARNING (stale, exit 0)")
        else:
            print("HEARTBEAT OK")
    return rc


if __name__ == "__main__":
    sys.exit(main())
