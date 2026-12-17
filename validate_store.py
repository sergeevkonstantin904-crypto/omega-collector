#!/usr/bin/env python3
"""validate_store.py — контроль целостности хранилища records.jsonl.

Использование: python validate_store.py [path/to/records.jsonl]
"""
from __future__ import annotations

import argparse
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from core import schema  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="validate_store")
    ap.add_argument("path", nargs="?", default=None)
    args = ap.parse_args(argv)
    path = args.path or os.path.join(BASE, "data", "records.jsonl")
    if not os.path.exists(path):
        print("VALIDATION FAIL: store not found: {0}".format(path))
        return 1
    errors = schema.validate(path)
    if errors:
        for e in errors:
            print("VALIDATION FAIL: {0}".format(e))
        return 1
    print("VALIDATION OK n={0}".format(len(schema.load(path))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
