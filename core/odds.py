"""core/odds.py — контур odds_log (K3.5 4B): match_key, строки odds_log,
heartbeat, raw-строки, SHA-цепочка, валидатор.

Чистые функции: без сети, без времени (ts приходит аргументом), без
случайности. Импортирует core.schema (row_sha_of/GENESIS) — паттерн
SHA-цепочки тот же, что у records.jsonl, но цепочка отдельная
(data/odds_log.jsonl).

§3.3 match_key: sha1(league_id_norm + "|" + date_iso + "|" +
home_norm + "|" + away_norm), lower/транслит, удаление токенов FC/WK/ЖК.
Единственная таблица транслита — здесь; она обязана воспроизводить
home_norm/away_norm из match_id расписания (сверка на 21 матче —
приёмка, не реализация). Вторая таблица запрещена: разъедутся на
первом же имени.

K3.5 4B-fix3a: порядок операций в norm_team исправлен — сначала
посимвольный транслит кириллицы по _TRANSLIT (латиница не трогается),
ПОТОМ чистка пунктуации/пробелов и удаление токенов FC/WK/ЖК. Раньше
_NON_ALNUM_RE ([^0-9a-z]+) вырезал кириллицу до транслита, таблица
никогда не применялась ("Вашингтон" -> ""), и "" == "" находило
первую строку расписания (все MATCHKEY указывали на один матч).

BACKFILL (2026-12-22): price_class допускает "observed" И "backfill".
"backfill" — только для z2_backfill_espn.py (исторические open/close
ESPN, ts синтетический: open=kickoff, close=kickoff+60с). Основной
контур (odds_collect) продолжает писать только "observed".

ОГРАНИЧЕНИЯ СРЕДЫ (фиксируются в коде и в логе, не скрываются):
  - GitHub Actions не даёт интервал короче 5 минут: resolution_seconds=300
    в каждой строке odds_log и в heartbeat; каденс 60–120 с недостижим —
    это пометка, а не провал (наблюдения с окном 300 с грубее целевого).
  - betDelay/suspendReason в бесплатных фидах отсутствуют: пишутся null,
    field_source="api_absent"; поля из схемы НЕ опускаются (молчаливая
    подмена запрещена); заполнятся при Betfair Stream (план 0.7).
  - ESPN moneyline приходит в американском формате: конвертация в
    десятичный при записи odds_log; в raw сохраняется сырой ответ.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional

from core import schema

GENESIS = schema.GENESIS
SCHEMA_VERSION = 1
RESOLUTION_SECONDS = 300

# BACKFILL: допустимые price_class. "backfill" — только исторический
# ESPN-бэкфилл (z2_backfill_espn.py); append_odds основного контура
# продолжает требовать "observed" через явный аргумент вызывающего.
_PRICE_CLASSES = ("observed", "backfill")

# Токены-суффиксы названия команды, удаляемые как отдельные слова
# (без регистра). Нужны будущим таргетам (футбол/снукер); в NBA не
# встречаются. Пример: "Манчестер Юнайтед FC" -> "манчестер юнайтед".
_DROP_TOKENS = {"fc", "wk", "жк"}

# Транслит кириллицы -> латиница (одна таблица на весь контур).
# Обязана воспроизводить home_norm/away_norm из match_id расписания:
#   Орландо->orlando, Сакраменто->sakramento, Оклахома->oklakhoma,
#   Филадельфия->filadelfiya, Миннесота->minnesota, ...
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e",
    "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya",
}

_WS_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^0-9a-z]+")

# Порядок ключей odds_log.jsonl — фиксированный (детерминизм сериализации).
ODDS_KEYS = ("match_key", "ts", "source", "source_feed_id", "market",
             "odds", "side", "market_status", "betDelay", "suspendReason",
             "price_class", "field_source", "schema_version",
             "resolution_seconds", "prev_sha", "row_sha")

# Payload для row_sha — все поля строки, кроме самих prev_sha/row_sha.
_ODDS_PAYLOAD_KEYS = ODDS_KEYS[:-2]

# 'line' — опциональное поле: пишется в строку (oddpapi), но не обязательное.
# Если присутствует — участвует в payload для row_sha; писатель и валидатор
# считают одинаково (fix: расхождение канона, см. census 2026-12-25).
_ODDS_OPTIONAL_KEYS = ("line",)


def _odds_payload(rec) -> dict:
    payload = {}
    for k in _ODDS_PAYLOAD_KEYS:
        payload[k] = rec[k]
    payload.update({k: rec[k] for k in _ODDS_OPTIONAL_KEYS if k in rec})
    return payload


HEARTBEAT_KEYS = ("tick", "ts", "matches_observed", "sources_ok",
                  "sources_total", "clock_sanity_violations",
                  "cycle_duration_ms", "resolution_seconds")


def norm_team(name: str) -> str:
    """Название команды -> нормализованный латинский токен (§3.3).

    Порядок (fix3a): lower, ё->е, ПОСИМВОЛЬНЫЙ транслит кириллицы по
    _TRANSLIT (латиница не трогается), затем пунктуация -> пробел,
    одинарные пробелы, удаление токенов FC/WK/ЖК (как отдельных слов),
    склейка без разделителя. Воспроизводит home_norm/away_norm из
    match_id расписания: "Орландо"->orlando, "Оклахома"->oklakhoma,
    "Филадельфия"->filadelfiya, "LA Clippers"->laclippers,
    "Манчестер Юнайтед FC"->manchesteryunaited.
    """
    t = (name or "").lower().replace("\u0451", "\u0435")
    # Сначала транслит: кириллица -> латиница (латиница остаётся как есть).
    t = "".join(_TRANSLIT.get(ch, ch) for ch in t)
    # Потом чистка пунктуации и пробелов (теперь в строке только латиница).
    t = _NON_ALNUM_RE.sub(" ", t)
    t = _WS_RE.sub(" ", t).strip()
    if not t:
        return ""
    parts = []
    for tok in t.split(" "):
        if tok in _DROP_TOKENS:
            continue
        parts.append(tok)
    return "".join(parts)


def _norm_league(league: str) -> str:
    return norm_team(league)


def _date_iso(kickoff: str) -> str:
    """ISO-метка -> YYYY-MM-DD (UTC). Битая -> ''."""
    try:
        dt = datetime.fromisoformat((kickoff or "").replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")


def match_key(league: str, kickoff: str, home: str, away: str) -> str:
    """§3.3: sha1(league_norm|date_iso|home_norm|away_norm)."""
    raw = "|".join([_norm_league(league), _date_iso(kickoff),
                    norm_team(home), norm_team(away)])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def match_key_from_schedule_row(row: Dict) -> str:
    return match_key(row.get("league") or "", row.get("kickoff") or "",
                     row.get("home") or "", row.get("away") or "")


def american_to_decimal(o) -> Optional[float]:
    """Американский moneyline -> десятичный кэф.

    o > 0: 1 + o/100; o < 0: 1 + 100/abs(o); 0/None/не число -> None.
    """
    try:
        v = float(o)
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    if v > 0:
        return round(1.0 + v / 100.0, 4)
    return round(1.0 + 100.0 / abs(v), 4)


def _row_sha_of(prev_sha: str, payload: Dict) -> str:
    return schema.row_sha_of(prev_sha, payload)


def _check_odds_row(row: Dict) -> None:
    missing = [k for k in _ODDS_PAYLOAD_KEYS if k not in row]
    if missing:
        raise schema.ValidationError("missing fields: {0}".format(missing))
    if row.get("price_class") not in _PRICE_CLASSES:  # BACKFILL
        raise schema.ValidationError(
            "price_class must be one of {0}, got {1!r}".format(
                _PRICE_CLASSES, row.get("price_class")))
    ts = row.get("ts") or ""
    if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", ts):
        raise schema.ValidationError("bad ts: {0!r}".format(ts))
    try:
        datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise schema.ValidationError("bad ts: {0!r}".format(ts))
    if row.get("schema_version") != SCHEMA_VERSION:
        raise schema.ValidationError(
            "bad schema_version: {0!r}".format(row.get("schema_version")))
    if row.get("resolution_seconds") != RESOLUTION_SECONDS:
        raise schema.ValidationError(
            "bad resolution_seconds: {0!r}".format(
                row.get("resolution_seconds")))


def load_odds(path: str) -> List[Dict]:
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def append_odds(path: str, row: Dict) -> Dict:
    """Добавляет строку odds_log с SHA-цепочкой (GENESIS -> prev_sha/row_sha)."""
    rows = load_odds(path)
    rec = dict(row)
    rec.setdefault("price_class", "observed")
    rec.setdefault("schema_version", SCHEMA_VERSION)
    rec.setdefault("resolution_seconds", RESOLUTION_SECONDS)
    _check_odds_row(rec)
    prev = rows[-1]["row_sha"] if rows else GENESIS
    payload = _odds_payload(rec)
    rec["prev_sha"] = prev
    rec["row_sha"] = _row_sha_of(prev, payload)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    return rec


def validate_odds(path: str) -> List[str]:
    """Дефекты odds_log.jsonl; пустой список — цепочка цела."""
    rows = load_odds(path)
    errors: List[str] = []
    prev = GENESIS
    for i, row in enumerate(rows):
        missing = [k for k in _ODDS_PAYLOAD_KEYS if k not in row]
        if missing:
            errors.append("row {0}: missing {1}".format(i, missing))
            continue
        if row.get("price_class") not in _PRICE_CLASSES:  # BACKFILL
            errors.append("row {0}: price_class={1!r}".format(
                i, row.get("price_class")))
        ts = row.get("ts") or ""
        if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", ts):
            errors.append("row {0}: bad ts".format(i))
        if row.get("schema_version") != SCHEMA_VERSION:
            errors.append("row {0}: bad schema_version".format(i))
        if row.get("resolution_seconds") != RESOLUTION_SECONDS:
            errors.append("row {0}: bad resolution_seconds".format(i))
        payload = _odds_payload(row)
        if row.get("row_sha") != _row_sha_of(prev, payload):
            errors.append("row {0}: row_sha mismatch".format(i))
        if row.get("prev_sha") != prev:
            errors.append("row {0}: prev_sha mismatch".format(i))
        prev = row.get("row_sha", prev)
    return errors


# ---- heartbeat -------------------------------------------------------

def heartbeat_row(tick: str, ts: str, matches_observed: int,
                  sources_ok: int, sources_total: int,
                  clock_sanity_violations: int,
                  cycle_duration_ms: int) -> Dict:
    return {
        "tick": tick,
        "ts": ts,
        "matches_observed": matches_observed,
        "sources_ok": sources_ok,
        "sources_total": sources_total,
        "clock_sanity_violations": clock_sanity_violations,
        "cycle_duration_ms": cycle_duration_ms,
        "resolution_seconds": RESOLUTION_SECONDS,
    }


def load_heartbeat(path: str) -> List[Dict]:
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    return out


def heartbeat_stale(path: str, max_hours: int = 25) -> Optional[str]:
    """None — свежо/нет файла; иначе строка-причина (HR-STALE)."""
    rows = load_heartbeat(path)
    if not rows:
        return None
    last = rows[-1]
    try:
        dt = datetime.fromisoformat(
            (last.get("ts") or "").replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return "HR-STALE: bad last tick ts {0!r}".format(last.get("ts"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - dt
    if age.total_seconds() > max_hours * 3600:
        return "HR-STALE: last tick age {0:.1f}h > {1}h".format(
            age.total_seconds() / 3600.0, max_hours)
    return None


# ---- raw-строка ------------------------------------------------------

def raw_line(ts: str, source: str, url: str, status, body) -> str:
    """Одна JSON-строка raw-архива: сырой ответ источника как есть."""
    return json.dumps({
        "ts": ts, "source": source, "url": url,
        "status": status, "body": body,
    }, ensure_ascii=False, sort_keys=True)


def append_raw(path: str, line: str) -> None:
    """Multi-member gzip append: один член = одна строка. Читается
    gzip.open(path, 'rt') целиком (все члены)."""
    import gzip
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with gzip.open(path, "ab") as fh:
        fh.write((line.rstrip("\n") + "\n").encode("utf-8"))


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
