#!/usr/bin/env python3
"""
oddpapi_feed.py — второй букмекерский фид omega-collector (OddsPapi v4, free-план).

Контракт:
  collect_oddpapi(api_key, tournament_ids, *, bookmaker="pinnacle",
                  min_limit=20.0, only_active=True) -> pandas.DataFrame
  account_info(api_key) -> dict

Гварды:
  G1: fixtureId/tournamentIds только из реального ответа API. Плейсхолдеры
      режутся ДО отправки — невалидные запросы списывают квоту (замер 24.12:
      2 из 6 сгорели на плейсхолдерах).
  G2: пустой bookmakerOdds / пустые markets — не падение, а предупреждение.
  G3: error-конверт API — RuntimeError, запрос не считается успешным.
  G4: нет pandas — ImportError с понятным текстом.

Нормализация:
  kind исхода определяется по его стороне, а не по строке bookmakerMarketId:
    over/under            -> total
    home/away c линией    -> spread
    home/away без линии   -> moneyline (marketId 111) или other (периодные ML)
  Мета (side/line) резолвится кросс-книжно по (marketId, outcomeKey):
    книги, отдающие читаемый bookmakerOutcomeId ("155.5/over", "1.0/home"),
    метят канонические ключи; книги с непрозрачными id (18bet, 1x-семейство)
    мета дозаполняется от них. Исходы без мета в выгрузку не попадают —
    fair-барьер требует знать линию.

Квота (замер 25.12): /odds-by-tournaments требует ровно ОДНУ книгу —
параметр bookmaker обязателен (400 INVALID_PARAMETER без него).
1 запрос = (список лиг) x (одна книга). N книг = N запросов.
Бюджет free: 250 запросов/сутки, сброс ~07:34 UTC (аккаунт создан
2026-12-24T07:34 UTC). Только prematch (has_live_odds=false у всех книг),
WebSocket недоступен. Счётчик израсходованных запросов API /account НЕ
отдаёт — лимит отслеживается собственным трекером вызывающей стороны.

Дедуп: 1xbet/1xbit/22bet -> одна рука "1xbet-family" (замер 23.12: цены
1xbet и 1xbit совпали по всем рынкам, fixturePath 1xbit ведёт на 22bet.com).

CLI:
  python3 -m feeds.oddpapi_feed selftest
  python3 -m feeds.oddpapi_feed quota   (статус аккаунта; не тарифицируется)
  python3 -m feeds.oddpapi_feed collect --tournaments 48539,44375,35416,30396,35494 \
      --bookmaker pinnacle
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

API_BASE = "https://api.oddspapi.io/v4"
HTTP_TIMEOUT = 30

DEDUP_MAP: Dict[str, str] = {
    "1xbet": "1xbet-family",
    "1xbit": "1xbet-family",
    "22bet": "1xbet-family",
}

MONEYLINE_MID = "111"
_ML_KEY_SIDES = {"111": "home", "112": "away"}

_SIDES_TOTAL = {"over", "under"}
_SIDES_ML = {"home", "away"}

_FIXTURE_ID_RE = re.compile(r"^id\d{10,}$")


def _http_get_json(url: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "omega-collector/oddpapi-feed/1.0",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"OddsPapi HTTP {exc.code}: {body}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"OddsPapi сеть: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"OddsPapi ответ не JSON: {exc}") from exc


def _unwrap(payload: Any) -> Any:
    if isinstance(payload, dict) and payload.get("error"):
        err = payload["error"]
        raise RuntimeError(
            f"OddsPapi error {err.get('code')}: {err.get('message')}"
        )
    return payload


def _require_real_fixture_id(fixture_id: str) -> str:
    if not isinstance(fixture_id, str) or not _FIXTURE_ID_RE.match(fixture_id):
        raise ValueError(
            f"G1: fixtureId не прошёл гвард (плейсхолдер?): {fixture_id!r}"
        )
    return fixture_id


def _require_tournament_ids(ids: List[str]) -> List[str]:
    clean: List[str] = []
    for x in ids:
        s = str(x).strip()
        if not s.isdigit():
            raise ValueError(f"G1: tournamentId не цифровой: {s!r}")
        clean.append(s)
    if not clean:
        raise ValueError("G1: пустой список tournamentIds")
    return clean


def _parse_label(raw: Any) -> Optional[Tuple[Optional[float], str]]:
    if not isinstance(raw, str) or not raw:
        return None
    if raw in _SIDES_ML:
        return None, raw
    if "/" not in raw:
        return None
    line_s, side = raw.split("/", 1)
    try:
        line = float(line_s)
    except ValueError:
        return None
    if side in _SIDES_TOTAL or side in _SIDES_ML:
        return line, side
    return None


def normalize_book(name: str) -> str:
    return DEDUP_MAP.get(name, name)


def _classify(mid: str, side: Optional[str], line: Optional[float]) -> str:
    if side in _SIDES_TOTAL:
        return "total"
    if side in _SIDES_ML:
        if line is not None:
            return "spread"
        return "moneyline" if mid == MONEYLINE_MID else "other"
    return "other"


def _extract_fixture(
    fx: Dict[str, Any],
    min_limit: float,
    only_active: bool,
    warnings: List[str],
) -> List[Dict[str, Any]]:
    fid = str(fx.get("fixtureId", "?"))
    books = fx.get("bookmakerOdds") or {}
    if not books:
        warnings.append(f"{fid}: bookmakerOdds пуст — пропущена")
        return []

    meta: Dict[Tuple[str, str], Tuple[Optional[float], str]] = {}
    for _bname, bk in books.items():
        for mid, m in (bk.get("markets") or {}).items():
            for okey, o in (m.get("outcomes") or {}).items():
                for _pid, p in (o.get("players") or {}).items():
                    parsed = _parse_label(p.get("bookmakerOutcomeId"))
                    if parsed is None:
                        continue
                    key = (mid, okey)
                    prev = meta.get(key)
                    if prev is not None and prev != parsed:
                        warnings.append(
                            f"{fid}: конфликт мета {mid}/{okey}: "
                            f"{prev} vs {parsed}"
                        )
                        continue
                    meta[key] = parsed

    for okey, side in _ML_KEY_SIDES.items():
        meta.setdefault((MONEYLINE_MID, okey), (None, side))

    keep_raw = set()
    seen_family = set()
    for bname in sorted(books):
        fam = DEDUP_MAP.get(bname)
        if fam is None:
            keep_raw.add(bname)
        elif fam not in seen_family:
            seen_family.add(fam)
            keep_raw.add(bname)
            dropped = [b for b in books if DEDUP_MAP.get(b) == fam and b != bname]
            if dropped:
                warnings.append(
                    f"{fid}: дедуп {fam}: оставлена {bname}, "
                    f"отброшены {', '.join(sorted(dropped))}"
                )

    rows: List[Dict[str, Any]] = []
    for bname in sorted(keep_raw):
        bk = books[bname]
        suspended = bool(bk.get("suspended"))
        book_norm = normalize_book(bname)
        for mid, m in (bk.get("markets") or {}).items():
            for okey, o in (m.get("outcomes") or {}).items():
                for _pid, p in (o.get("players") or {}).items():
                    if only_active and not p.get("active"):
                        continue
                    price = p.get("price")
                    if price is None:
                        continue
                    meta_k = meta.get((mid, okey))
                    if meta_k is None:
                        continue
                    line, side = meta_k
                    kind = _classify(mid, side, line)
                    if kind == "other":
                        continue
                    limit = p.get("limit")
                    if limit is not None and float(limit) < min_limit:
                        continue
                    rows.append({
                        "fixture_id": fid,
                        "p1_id": fx.get("participant1Id"),
                        "p2_id": fx.get("participant2Id"),
                        "tournament_id": fx.get("tournamentId"),
                        "start_time": fx.get("startTime"),
                        "book": book_norm,
                        "kind": kind,
                        "market_id": mid,
                        "outcome_key": okey,
                        "side": side,
                        "line": line,
                        "price": float(price),
                        "limit": limit,
                        "main_line": bool(p.get("mainLine")),
                        "suspended": suspended,
                        "changed_at": p.get("changedAt"),
                    })

    if not rows:
        warnings.append(f"{fid}: активных валидных исходов нет")
    return rows


def collect_oddpapi(
    api_key: str,
    tournament_ids: List[str],
    *,
    bookmaker: str = "pinnacle",
    min_limit: float = 20.0,
    only_active: bool = True,
    batch_size: int = 5,
):
    """Батч-забор prematch-кэфов по списку лиг для ОДНОЙ книги.

    Квота: 1 запрос = (список лиг) x (одна книга). API требует ровно одну
    книгу в параметре bookmaker (замер 25.12: без него — 400
    INVALID_PARAMETER). N книг = N отдельных запросов.

    Лимит эндпоинта (замер 25.12): максимум 5 tournamentIds в одном
    запросе (6-й id — 400 Bad Request). Список лиг режется на чанки по
    batch_size=5, каждый чанк — отдельный запрос. HTTP 400/404 по чанку
    трактуется как пустое окно (нет fixture с кэфами): предупреждение и
    продолжение — чанк не убивает весь прогон (G2-гард уровня чанка).
    """
    if not api_key:
        raise ValueError("G1: нет ODDS_PAPI_API_KEY — ключ только через env")
    if not bookmaker or not str(bookmaker).strip():
        raise ValueError("G1: bookmaker обязателен — API требует ровно одну книгу")
    if batch_size < 1:
        raise ValueError("G1: batch_size >= 1")
    ids = _require_tournament_ids(tournament_ids)

    chunks = [ids[i:i + batch_size] for i in range(0, len(ids), batch_size)]
    if len(chunks) > 1:
        print(f"[oddpapi] {len(ids)} лиг -> {len(chunks)} чанков по {batch_size}",
              file=sys.stderr)

    warnings: List[str] = []
    fixtures: List[Dict[str, Any]] = []
    for chunk in chunks:
        params: Dict[str, str] = {
            "apiKey": api_key,
            "tournamentIds": ",".join(chunk),
            "bookmaker": str(bookmaker).strip(),
        }
        url = f"{API_BASE}/odds-by-tournaments?{urllib.parse.urlencode(params)}"
        payload = None
        for attempt in (1, 2):
            try:
                payload = _unwrap(_http_get_json(url))
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (400, 404):
                    warnings.append(
                        f"чанк {','.join(chunk)}: HTTP {exc.code} — "
                        f"пустое окно, пропущен")
                    break
                if exc.code == 429 and attempt == 1:
                    time.sleep(20)
                    continue
                raise
            except RuntimeError as exc:
                msg = str(exc)
                if ("OddsPapi HTTP 404" in msg
                        or "OddsPapi HTTP 400" in msg):
                    warnings.append(
                        f"чанк {','.join(chunk)}: пустое окно — "
                        f"{msg[:90]}")
                    break
                if "OddsPapi HTTP 429" in msg and attempt == 1:
                    time.sleep(20)
                    continue
                raise
            except Exception:
                if attempt == 1:
                    time.sleep(5)
                    continue
                raise
        if payload is None:
            continue
        if isinstance(payload, dict):
            fixtures.append(payload)
        elif isinstance(payload, list):
            fixtures.extend(
                f for f in payload
                if isinstance(f, dict) and "fixtureId" in f)
        else:
            raise RuntimeError(
                f"G3: неожиданный тип ответа: {type(payload).__name__}")

    rows: List[Dict[str, Any]] = []
    for fx in fixtures:
        _require_real_fixture_id(str(fx.get("fixtureId", "")))  # G1
        rows.extend(_extract_fixture(fx, min_limit, only_active, warnings))

    try:
        import pandas as pd
    except ImportError as exc:
        raise ImportError(
            "G4: pandas не установлен — для DataFrame-контракта нужен pandas"
        ) from exc

    for w in warnings:
        print(f"[oddpapi] {w}", file=sys.stderr)

    if rows:
        return pd.DataFrame(rows)
    return pd.DataFrame(columns=[
        "fixture_id", "tournament_id", "start_time", "book", "kind",
        "p1_id", "p2_id",
        "market_id", "outcome_key", "side", "line", "price", "limit",
        "main_line", "suspended", "changed_at",
    ])


def account_info(api_key: str) -> Dict[str, Any]:
    """Статус аккаунта. Бесплатный (/v4/account не тарифицируется).

    Реальная структура ответа (замер 24.12): {api_key, created_at, email,
    email_verified, customer_segment, subscriptions: [{is_active, price,
    bookmakers: {имя: {has_live_odds, has_player_props}}}]}.
    Поля api_key и email наружу НЕ возвращаются — маскирование на границе.
    Счётчика израсходованных запросов в ответе нет — лимит 250/сутки
    отслеживается собственным трекером вызывающей стороны.
    """
    if not api_key:
        raise ValueError("G1: нет ODDS_PAPI_API_KEY")
    payload = _unwrap(_http_get_json(f"{API_BASE}/account?apiKey={api_key}"))
    if not isinstance(payload, dict):
        raise RuntimeError("G3: неожиданный тип ответа /account")
    subs = payload.get("subscriptions") or []
    sub0: Dict[str, Any] = {}
    if isinstance(subs, list) and subs and isinstance(subs[0], dict):
        sub0 = subs[0]
    books = sub0.get("bookmakers") or {}
    books_live = sum(
        1 for b in books.values()
        if isinstance(b, dict) and b.get("has_live_odds")
    )
    return {
        "created_at": payload.get("created_at"),
        "customer_segment": payload.get("customer_segment"),
        "active": bool(sub0.get("is_active")),
        "is_free": sub0.get("price") is None,
        "books_total": len(books),
        "books_live": books_live,
    }


_SELFTEST_FIXTURE: Dict[str, Any] = {
    "fixtureId": "id1104437573810064",
    "tournamentId": 44375,
    "startTime": "2026-12-27T15:00:00.000Z",
    "bookmakerOdds": {
        "pinnacle": {
            "bookmakerIsActive": True,
            "suspended": False,
            "markets": {
                "111": {"outcomes": {
                    "111": {"players": {"0": {"active": True, "price": 1.925,
                            "limit": 101.0, "mainLine": True,
                            "bookmakerOutcomeId": "home",
                            "changedAt": "2026-12-23T09:57:47.638Z"}}},
                    "112": {"players": {"0": {"active": True, "price": 1.813,
                            "limit": 115.0, "mainLine": True,
                            "bookmakerOutcomeId": "away",
                            "changedAt": "2026-12-23T09:57:47.638Z"}}},
                }},
                "112990": {"outcomes": {
                    "112990": {"players": {"0": {"active": True, "price": 1.909,
                            "limit": 103.0, "mainLine": True,
                            "bookmakerOutcomeId": "156.0/over"}}},
                    "112991": {"players": {"0": {"active": True, "price": 1.826,
                            "limit": 113.0, "mainLine": True,
                            "bookmakerOutcomeId": "156.0/under"}}},
                }},
            },
        },
        "18bet": {
            "bookmakerIsActive": True,
            "suspended": False,
            "markets": {
                "111": {"outcomes": {
                    "111": {"players": {"0": {"active": True, "price": 1.88,
                            "limit": None, "mainLine": True,
                            "bookmakerOutcomeId": "e_5180645513"}}},
                    "112": {"players": {"0": {"active": True, "price": 1.76,
                            "limit": None, "mainLine": True,
                            "bookmakerOutcomeId": "e_5180645512"}}},
                }},
                "112990": {"outcomes": {
                    "112990": {"players": {"0": {"active": True, "price": 1.86,
                            "limit": None, "mainLine": False,
                            "bookmakerOutcomeId": "e_5180645516"}}},
                    "112991": {"players": {"0": {"active": True, "price": 1.78,
                            "limit": None, "mainLine": False,
                            "bookmakerOutcomeId": "e_5180645517"}}},
                }},
            },
        },
        "1xbit": {
            "bookmakerIsActive": True,
            "suspended": False,
            "markets": {
                "111": {"outcomes": {
                    "111": {"players": {"0": {"active": True, "price": 1.837,
                            "limit": None, "mainLine": True,
                            "bookmakerOutcomeId": "401"}}},
                    "112": {"players": {"0": {"active": True, "price": 1.735,
                            "limit": None, "mainLine": True,
                            "bookmakerOutcomeId": "402"}}},
                }},
            },
        },
        "1xbet": {
            "bookmakerIsActive": True,
            "suspended": False,
            "markets": {
                "111": {"outcomes": {
                    "111": {"players": {"0": {"active": True, "price": 1.837,
                            "limit": None, "mainLine": True,
                            "bookmakerOutcomeId": "401"}}},
                    "112": {"players": {"0": {"active": True, "price": 1.735,
                            "limit": None, "mainLine": True,
                            "bookmakerOutcomeId": "402"}}},
                }},
            },
        },
    },
}


def selftest() -> int:
    warnings: List[str] = []
    rows = _extract_fixture(_SELFTEST_FIXTURE, min_limit=20.0,
                            only_active=True, warnings=warnings)

    def _has(book, kind, side, line, price):
        return any(
            r["book"] == book and r["kind"] == kind and r["side"] == side
            and r["line"] == line and r["price"] == price
            for r in rows
        )

    checks = [
        ("pinnacle ML home 1.925",
         _has("pinnacle", "moneyline", "home", None, 1.925)),
        ("pinnacle total 156.0 over 1.909",
         _has("pinnacle", "total", "over", 156.0, 1.909)),
        ("18bet ML home 1.88 (резолв)",
         _has("18bet", "moneyline", "home", None, 1.88)),
        ("18bet total 156.0 over 1.86 (резолв)",
         _has("18bet", "total", "over", 156.0, 1.86)),
        ("18bet total 156.0 under 1.78 (резолв)",
         _has("18bet", "total", "under", 156.0, 1.78)),
        ("1x-family присутствует",
         _has("1xbet-family", "moneyline", "away", None, 1.735)),
        ("дедуп: нет дублирующих строк 1xbit",
         not any(r["book"] == "1xbit" for r in rows)),
    ]
    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    for w in warnings:
        print(f"  [warn] {w}")
    if failed:
        print(f"[FAIL] selftest: {len(failed)} проверок не прошло")
        return 1
    print(f"[OK] selftest: {len(checks)} проверок, строк: {len(rows)}")
    return 0


def _cli() -> int:
    ap = argparse.ArgumentParser(prog="oddpapi_feed")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("selftest")

    q = sub.add_parser("quota")
    q.add_argument("--api-key", default=None)

    c = sub.add_parser("collect")
    c.add_argument("--tournaments", required=True,
                   help="список tournamentIds через запятую")
    c.add_argument("--bookmaker", default="pinnacle",
                   help="ровно одна книга (API требует одну на запрос)")
    c.add_argument("--api-key", default=None)
    c.add_argument("--min-limit", type=float, default=20.0)
    c.add_argument("--out", default="data/odds/oddpapi")

    args = ap.parse_args()

    if args.cmd == "selftest":
        return selftest()

    api_key = args.api_key or os.environ.get("ODDS_PAPI_API_KEY", "")
    if not api_key:
        print("[FAIL] Задай --api-key или переменную ODDS_PAPI_API_KEY",
              file=sys.stderr)
        return 2

    if args.cmd == "quota":
        info = account_info(api_key)
        print(f"segment={info['customer_segment']} active={info['active']} "
              f"is_free={info['is_free']} books={info['books_total']} "
              f"live={info['books_live']} created={info['created_at']}")
        return 0

    ids = [x for x in args.tournaments.split(",") if x.strip()]
    df = collect_oddpapi(api_key, ids, bookmaker=args.bookmaker,
                         min_limit=args.min_limit)
    if df.empty:
        print("[WARN] collect: 0 строк — линии на лиги не вернулись")
        return 0

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = out_dir / f"oddpapi_{stamp}.csv"
    df.to_csv(path, index=False)
    books = df["book"].value_counts().to_dict()
    print(f"[OK] строк: {len(df)}, книги: {books}")
    print(f"[OK] файл: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
