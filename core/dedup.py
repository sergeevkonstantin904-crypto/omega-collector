"""core/dedup.py — нормализация и дедупликация текста.

Чистые функции: без сети, без времени, без случайности.
"""
from __future__ import annotations

import hashlib
import re

_NORM_RE = re.compile(r"[^0-9a-zа-я ]+")
_WS_RE = re.compile(r"\s+")


def normalize(text: str) -> str:
    """Нижний регистр, е вместо ё, без пунктуации, одинарные пробелы."""
    t = (text or "").lower().replace("\u0451", "\u0435")
    t = _NORM_RE.sub(" ", t)
    return _WS_RE.sub(" ", t).strip()


def text_hash(text: str) -> str:
    """sha256 от нормализованного текста — ключ дедупликации."""
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()
