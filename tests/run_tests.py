#!/usr/bin/env python3
"""SMOKE-набор и контракты SC-1..SC-10 для omega-collector v2.

Запуск: python tests/run_tests.py   (из корня репозитория)
Без сети, без внешних зависимостей — только стандартная библиотека.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import parsers.parsers as parsers_mod  # noqa: E402
from core import dedup, schema, tier_rules  # noqa: E402
from core import health as health_mod  # noqa: E402
from nlp import triggers  # noqa: E402
from parsers.parsers import PARSERS, ParseError  # noqa: E402
from run_collect import FIXTURE_DIR, run_demo  # noqa: E402

FIXTURES = os.path.join(BASE, "fixtures")

_TESTS = []


def test(fn):
    _TESTS.append(fn)
    return fn


def _rec(**kw):
    base = {
        "source": "sportsru", "event_type": "injury", "player": "Иван Тестов",
        "team": "", "league": "", "ts": "2026-12-14T10:00:00Z",
        "text": "Иван Тестов травмирован",
    }
    base.update(kw)
    return base


def _store(tmp):
    return os.path.join(tmp, "records.jsonl")


def _put(tmp, *recs):
    path = _store(tmp)
    for r in recs:
        r.setdefault("text_hash", dedup.text_hash(r["text"]))
        schema.append(path, r)
    return path


# --- dedup -----------------------------------------------------------------

@test
def test_normalize_lowercases():
    assert dedup.normalize("ПРЕВЬЮ ОТКЛЮЧЕНО") == "превью отключено"


@test
def test_normalize_strips_punct():
    assert dedup.normalize("Марк, Захаров;") == "марк захаров"


@test
def test_normalize_yo_to_e():
    assert dedup.normalize("Ерёмин") == "еремин"


@test
def test_normalize_collapses_ws():
    assert dedup.normalize("  a   b \n c ") == "a b c"


@test
def test_hash_stable():
    assert dedup.text_hash("x") == dedup.text_hash("x")


@test
def test_hash_same_normalized():
    assert dedup.text_hash("Артём Белов!") == dedup.text_hash("артем белов")


@test
def test_hash_diff_text():
    assert dedup.text_hash("a") != dedup.text_hash("b")


# --- schema ----------------------------------------------------------------

@test
def test_append_new():
    with tempfile.TemporaryDirectory() as tmp:
        r = _rec(); r["text_hash"] = dedup.text_hash(r["text"])
        assert schema.append(_store(tmp), r) == "new"


@test
def test_append_dup():
    with tempfile.TemporaryDirectory() as tmp:
        r = _rec(); r["text_hash"] = dedup.text_hash(r["text"])
        path = _store(tmp)
        schema.append(path, r)
        assert schema.append(path, dict(r)) == "dup"


@test
def test_chain_prev_genesis():
    with tempfile.TemporaryDirectory() as tmp:
        _put(tmp, _rec())
        assert schema.load(_store(tmp))[0]["prev_sha"] == "GENESIS"


@test
def test_chain_links():
    with tempfile.TemporaryDirectory() as tmp:
        _put(tmp, _rec(), _rec(text="Игорь Петров травмирован", player="Игорь Петров"))
        rows = schema.load(_store(tmp))
        assert rows[1]["prev_sha"] == rows[0]["row_sha"]


@test
def test_row_sha_changes_with_prev():
    rec = _rec()
    payload = {k: rec[k] for k in schema.REQUIRED if k in rec}
    payload["text_hash"] = dedup.text_hash(rec["text"])
    a = schema.row_sha_of("GENESIS", payload)
    b = schema.row_sha_of("deadbeef", payload)
    assert a != b


@test
def test_validate_ok():
    with tempfile.TemporaryDirectory() as tmp:
        _put(tmp, _rec(), _rec(text="Игорь Петров травмирован", player="Игорь Петров"))
        assert schema.validate(_store(tmp)) == []


@test
def test_validate_tamper_detect():
    with tempfile.TemporaryDirectory() as tmp:
        path = _put(tmp, _rec(), _rec(text="Игорь Петров травмирован", player="Игорь Петров"))
        rows = schema.load(path)
        rows[1]["team"] = "tampered"
        with open(path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json_dumps(r) + "\n")
        errs = schema.validate(path)
        assert any("row_sha mismatch" in e for e in errs)


def json_dumps(d):
    import json as _json
    return _json.dumps(d, ensure_ascii=False, sort_keys=True)


@test
def test_append_rejects_bad_ts():
    with tempfile.TemporaryDirectory() as tmp:
        r = _rec(ts="2026-13-45T99:99:00Z"); r["text_hash"] = dedup.text_hash(r["text"])
        try:
            schema.append(_store(tmp), r)
        except schema.ValidationError:
            return
        raise AssertionError("bad ts accepted")


@test
def test_append_rejects_bad_event():
    with tempfile.TemporaryDirectory() as tmp:
        r = _rec(event_type="martian"); r["text_hash"] = dedup.text_hash(r["text"])
        try:
            schema.append(_store(tmp), r)
        except schema.ValidationError:
            return
        raise AssertionError("bad event accepted")


@test
def test_player_required():
    with tempfile.TemporaryDirectory() as tmp:
        r = _rec(player=""); r["text_hash"] = dedup.text_hash(r["text"])
        try:
            schema.append(_store(tmp), r)
        except schema.ValidationError:
            return
        raise AssertionError("empty player accepted")


@test
def test_player_not_required_for_preview():
    with tempfile.TemporaryDirectory() as tmp:
        r = _rec(player="", event_type="preview_disabled", text="Превью отключено: матч отменён")
        r["text_hash"] = dedup.text_hash(r["text"])
        assert schema.append(_store(tmp), r) == "new"


@test
def test_load_empty():
    with tempfile.TemporaryDirectory() as tmp:
        assert schema.load(_store(tmp)) == []


# --- tier_rules ------------------------------------------------------------

@test
def test_tier_known():
    assert tier_rules.tier_of("sportsru") == 1
    assert tier_rules.tier_of("telegram") == 3


@test
def test_tier_unknown():
    assert tier_rules.tier_of("mars-news") == 3


@test
def test_resolve_single():
    r = _rec()
    assert tier_rules.resolve_conflicts([r]) == [r]


@test
def test_resolve_prefers_tier1():
    r1 = _rec()
    r3 = _rec(source="telegram")
    res = tier_rules.resolve_conflicts([r3, r1])
    assert res[0]["source"] == "sportsru"


@test
def test_resolve_order_kept():
    a = _rec(player="A", text="A травмирован")
    b = _rec(player="B", text="B травмирован", source="telegram")
    res = tier_rules.resolve_conflicts([a, b])
    assert [r["player"] for r in res] == ["A", "B"]


# --- health ----------------------------------------------------------------

@test
def test_health_auto_ts():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "health.jsonl")
        e = health_mod.append(p, {"event": "parse_error", "parser": "x"})
        assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", e["ts"])


@test
def test_health_keeps_provided_ts():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "health.jsonl")
        e = health_mod.append(p, {"event": "parse_error", "parser": "x", "ts": ""}, ts="2026-01-01T00:00:00Z")
        assert e["ts"] == "2026-01-01T00:00:00Z"


@test
def test_health_read_events():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "health.jsonl")
        health_mod.append(p, {"event": "parse_error", "parser": "x", "ts": ""})
        health_mod.append(p, {"event": "source_unavailable", "parser": "y"})
        assert len(health_mod.events(p, "parse_error")) == 1
        assert len(health_mod.read(p)) == 2


@test
def test_health_requires_event():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            health_mod.append(os.path.join(tmp, "health.jsonl"), {"parser": "x"})
        except ValueError:
            return
        raise AssertionError("missing event accepted")


# --- triggers --------------------------------------------------------------

@test
def test_classify_injury_ru():
    assert triggers.classify_event("Иван Петров травмирован") == "injury"
    assert triggers.classify_event("Марк Захаров вне строя") == "injury"


@test
def test_classify_injury_en():
    assert triggers.classify_event("Shved out with ankle injury") == "injury"


@test
def test_classify_roster_out_ru():
    assert triggers.classify_event("Пётр Ковалёв остался в запасе") == "roster_out"


@test
def test_classify_roster_out_en():
    assert triggers.classify_event("Smith ruled out for the season") == "roster_out"


@test
def test_classify_roster_in_ru():
    assert triggers.classify_event("Сергей Гаврилов добавлен в заявку") == "roster_in"
    assert triggers.classify_event("Никита Ерёмин вернулся в состав") == "roster_in"


@test
def test_classify_roster_in_en():
    assert triggers.classify_event("Johnson listed in roster") == "roster_in"


@test
def test_order_not_in_roster_first():
    assert triggers.classify_event("Артём Белов не в заявке на матч") == "roster_out"
    assert triggers.classify_event("Алексей Смирнов не вошёл в заявку") == "roster_out"


@test
def test_classify_unknown():
    assert triggers.classify_event("Обычная новость без сигналов") == "unknown"


@test
def test_classify_preview():
    assert triggers.classify_event("Превью отключено: матч отменён") == "preview_disabled"


@test
def test_translit_lower():
    assert triggers.translit("еремин") == "eremin"


@test
def test_translit_upper():
    assert triggers.translit("ЕРЁМИН") == "EREMIN"


@test
def test_known_match_shved():
    assert triggers.known_match("Швед") == "Shved"
    assert triggers.known_match("ШВЕД") == "Shved"


@test
def test_needs_translit():
    assert triggers.needs_translit("Ерёмин") is True
    assert triggers.needs_translit("Shved") is False
    assert triggers.needs_translit("Швед") is False
    assert triggers.needs_translit("") is False


@test
def test_is_cyrillic():
    assert triggers.is_cyrillic("Ковалёв") is True
    assert triggers.is_cyrillic("Johnson") is False


# --- parsers ---------------------------------------------------------------

def _fix(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


@test
def test_parse_sportsru():
    recs = PARSERS["sportsru"](_fix("sportsru.html"))
    assert len(recs) == 2
    assert recs[0]["event_type"] == "injury"
    assert recs[1]["event_type"] == "roster_in"
    assert recs[0]["ts"] == "2026-12-14T17:30:00Z"
    assert recs[0]["player"] == "Артём Климченко"


@test
def test_parse_bbref():
    recs = PARSERS["bbref"](_fix("bbref.html"))
    assert len(recs) == 2
    assert recs[0]["event_type"] == "injury"
    assert recs[0]["player"] == "Shved"
    assert recs[1]["event_type"] == "roster_in"
    assert recs[0]["ts"] == "2026-12-14T00:00:00Z"


@test
def test_parse_championat():
    recs = PARSERS["championat"](_fix("championat.html"))
    assert len(recs) == 2
    assert recs[0]["event_type"] == "roster_out"
    assert recs[1]["event_type"] == "injury"
    assert recs[0]["ts"] == "2026-12-14T00:00:00Z"


@test
def test_parse_sportsexpress():
    recs = PARSERS["sportsexpress"](_fix("sportsexpress.html"))
    assert len(recs) == 2
    assert recs[0]["event_type"] == "roster_out"
    assert recs[1]["event_type"] == "roster_in"


@test
def test_parse_telegram():
    recs = PARSERS["telegram"](_fix("telegram_injury.html"))
    assert len(recs) == 2
    assert recs[0]["event_type"] == "injury"
    assert recs[1]["event_type"] == "injury"
    assert recs[1]["player"] == "Лев Орлов"


@test
def test_parse_vtb():
    recs = PARSERS["vtb"](_fix("vtb.html"))
    assert len(recs) == 3
    assert recs[0]["event_type"] == "roster_out"
    assert recs[1]["event_type"] == "roster_in"
    assert recs[2]["event_type"] == "injury"
    assert all(r["league"] == "VTB" for r in recs)


@test
def test_vtb_order():
    assert triggers.classify_vtb("Виктор Лобанов не в заявке ВТБ на матч") == "roster_out"
    assert triggers.classify_vtb("Роман Тихонов вернулся в состав ВТБ") == "roster_in"


@test
def test_bad_timestamp_raises():
    try:
        PARSERS["sportsru"](_fix("bad_sportsru.html"))
    except ParseError:
        return
    raise AssertionError("bad timestamp not raised")


@test
def test_extract_player_samples():
    assert parsers_mod.extract_player("Никита Ерёмин вернулся в состав") == "Никита Ерёмин"
    assert parsers_mod.extract_player("Shved out with ankle injury") == "Shved"
    assert parsers_mod.extract_player("Превью отключено: матч отменён") == ""


# --- pipeline (demo) -------------------------------------------------------

@test
def test_demo_run_shape():
    with tempfile.TemporaryDirectory() as tmp:
        res = run_demo(tmp)
        assert res["ok"] == 8, res
        assert res["new"] == 15, res
        assert res["err"] == 1, res
        assert res["dup"] == 1, res


@test
def test_demo_health_parse_error():
    with tempfile.TemporaryDirectory() as tmp:
        run_demo(tmp)
        hp = os.path.join(tmp, "data", "health.jsonl")
        errs = health_mod.events(hp, "parse_error")
        assert len(errs) == 1
        assert errs[0]["parser"] == "sportsru"
        assert errs[0]["src"] == "bad_sportsru.html"


@test
def test_demo_parse_error_not_in_store():
    with tempfile.TemporaryDirectory() as tmp:
        run_demo(tmp)
        rows = schema.load(os.path.join(tmp, "data", "records.jsonl"))
        bad = dedup.text_hash("Данил Швед травмирован на разминке")
        assert all(r["text_hash"] != bad for r in rows)


@test
def test_demo_translit_pending():
    with tempfile.TemporaryDirectory() as tmp:
        run_demo(tmp)
        with open(os.path.join(tmp, "data", "translit_pending.txt"), encoding="utf-8") as fh:
            pend = fh.read().splitlines()
        assert "Никита Ерёмин" in pend
        assert "Артём Климченко" in pend
        assert "Shved" not in pend
        assert "Johnson" not in pend


@test
def test_demo_idempotent():
    with tempfile.TemporaryDirectory() as tmp:
        r1 = run_demo(tmp)
        r2 = run_demo(tmp)
        assert r2["new"] == 0, r2
        assert r2["dup"] == r1["new"] + r1["dup"], r2
        rec1 = open(os.path.join(tmp, "data", "records.jsonl"), "rb").read()
        rec2 = open(os.path.join(tmp, "data", "records.jsonl"), "rb").read()
        assert rec1 == rec2


@test
def test_demo_deterministic():
    t1 = tempfile.mkdtemp(); t2 = tempfile.mkdtemp()
    try:
        run_demo(t1); run_demo(t2)
        for name in ("records.jsonl", "health.jsonl", "translit_pending.txt"):
            a = open(os.path.join(t1, "data", name), "rb").read()
            b = open(os.path.join(t2, "data", name), "rb").read()
            assert a == b, name
    finally:
        shutil.rmtree(t1, ignore_errors=True)
        shutil.rmtree(t2, ignore_errors=True)


@test
def test_validate_store_script():
    with tempfile.TemporaryDirectory() as tmp:
        run_demo(tmp)
        pr = subprocess.run([sys.executable, os.path.join(BASE, "validate_store.py"),
                             os.path.join(tmp, "data", "records.jsonl")],
                            capture_output=True, text=True)
        assert pr.returncode == 0, pr.stdout + pr.stderr
        assert "VALIDATION OK" in pr.stdout


# --- SC-контракты ----------------------------------------------------------

def run_sc():
    checks = []
    tmp = tempfile.mkdtemp()
    try:
        demo = run_demo(tmp)
        rows = schema.load(os.path.join(tmp, "data", "records.jsonl"))
        h = health_mod.read(os.path.join(tmp, "data", "health.jsonl"))
        with open(os.path.join(tmp, "data", "translit_pending.txt"), encoding="utf-8") as fh:
            pend = fh.read().splitlines()
        bad = dedup.text_hash("Данил Швед травмирован на разминке")

        checks.append(("SC-1 genesis-chain", bool(rows) and rows[0]["prev_sha"] == "GENESIS"))
        checks.append(("SC-2 no-dup", len({(r["source"], r["text_hash"]) for r in rows}) == len(rows)))
        checks.append(("SC-3 parse-error-not-store",
                       all(r["text_hash"] != bad for r in rows)
                       and any(e["event"] == "parse_error" for e in h)))
        checks.append(("SC-4 translit-cyr-only", bool(pend) and all(triggers.is_cyrillic(x) for x in pend)))
        checks.append(("SC-5 vtb-order", triggers.classify_vtb("не в заявке ВТБ на матч") == triggers.EVENT_ROSTER_OUT))
        res = tier_rules.resolve_conflicts([_rec(source="telegram"), _rec()])
        checks.append(("SC-6 tier-precedence", res[0]["source"] == "sportsru"))
        demo2 = run_demo(tmp)
        checks.append(("SC-7 idempotent", demo2["new"] == 0 and demo2["dup"] == demo["new"] + demo["dup"]))
        checks.append(("SC-8 no-network-in-parsers", not any("urllib" in n for n in dir(parsers_mod))))
        pr = subprocess.run([sys.executable, os.path.join(BASE, "validate_store.py"),
                             os.path.join(tmp, "data", "records.jsonl")],
                            capture_output=True, text=True)
        checks.append(("SC-9 validator-exit-0", pr.returncode == 0 and "VALIDATION OK" in pr.stdout))
        checks.append(("SC-10 summary-format",
                       bool(re.match(r"SUMMARY collect \S+ ok=\d+ new=\d+ err=\d+ dup=\d+", demo["summary"]))))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return checks


def main():
    failed = 0
    for fn in _TESTS:
        try:
            fn()
        except Exception as exc:
            failed += 1
            print("FAIL {0}: {1!r}".format(fn.__name__, exc))
    total = len(_TESTS)
    print("COLLECTOR SMOKE: {0}/{1} (failed={2})".format(total - failed, total, failed))

    checks = run_sc()
    sc_failed = sum(0 if ok else 1 for _, ok in checks)
    for name, ok in checks:
        if not ok:
            print("FAIL {0}".format(name))
    print("SC: {0}/{1}".format(len(checks) - sc_failed, len(checks)))
    return 1 if failed or sc_failed else 0


# ============================ BRIDGE (K3.1-M: records -> контракт K5.3 ядра R8.4) ============================
def bridge_checks():
    """Чеки конвертера core/bridge.py. Возвращает (total, failed_list)."""
    from core.bridge import (convert_record, convert_records,
                             TIER_BY_SOURCE, _OUT_KEYS)
    import json as _json

    # Константы ядра K5.3 (дословно из эталона R8.4) — для локальных проверок.
    TIER_WEIGHT = {1: 1.0, 2: 0.7}
    AVAIL_WEIGHT = {"out": 1.0, "doubtful": 0.7}

    def _availability_features(records, home_club, away_club):
        """Мини-ядро K5.3, дословно по семантике эталона R8.4.

        Грязная запись (не dict, club не совпал, tier вне {1,2} или bool,
        availability вне {out,doubtful}) — пропуск, не ValueError
        (K54-AVAIL-2/3). Совпадение клуба с home ИЛИ away; клуб-с-обоими
        засчитывается обоим (семантика эталона: ==, без elif).
        """
        hs, as_, hn, an = 0.0, 0.0, 0, 0
        for rec in records or []:
            if not isinstance(rec, dict):
                continue
            club = rec.get("club")
            if club is None:
                continue
            if club != home_club and club != away_club:
                continue
            tier = rec.get("tier")
            if isinstance(tier, bool) or not isinstance(tier, int) or tier not in TIER_WEIGHT:
                continue
            av = rec.get("availability")
            if not isinstance(av, str) or av not in AVAIL_WEIGHT:
                continue
            w = TIER_WEIGHT[tier] * AVAIL_WEIGHT[av]
            if club == home_club:
                hs += w
                hn += 1
            if club == away_club:
                as_ += w
                an += 1
        return {"home_score": hs, "away_score": as_,
                "home_n": hn, "away_n": an, "diff": hs - as_}

    total, failed = 0, []

    def ch(name, cond):
        nonlocal total
        total += 1
        if not cond:
            failed.append(name)

    TC = "2026-12-18T00:00:00Z"

    # --- BRIDGE-E2E: референс ядра K54-AVAIL-1 сквозь конвертер ---
    r1 = convert_record({"source": "telegram", "event_type": "injury",
                         "player": "A", "team": "CSKA", "ts": "t",
                         "text": "A травмирован", "text_hash": "h1"}, TC)
    r2 = convert_record({"source": "sportsru", "event_type": "injury",
                         "player": "B", "team": "CSKA", "ts": "t",
                         "text": "B под вопросом", "text_hash": "h2"}, TC)
    r3 = convert_record({"source": "vtb", "event_type": "injury",
                         "player": "C", "team": "ZENIT", "ts": "t",
                         "text": "C выбыл", "text_hash": "h3"}, TC)
    af = _availability_features([r1, r2, r3], "CSKA", "ZENIT")
    ch("BRIDGE-E2E: K54-AVAIL-1 1.49/1.0/diff 0.49 (1e-12)",
       abs(af["home_score"] - 1.49) < 1e-12
       and abs(af["away_score"] - 1.0) < 1e-12
       and af["home_n"] == 2 and af["away_n"] == 1
       and abs(af["diff"] - 0.49) < 1e-12)

    # --- BRIDGE-1: репрезентативный состав records-схемы (8 записей) ---
    # 3 injury + 2 roster_out + 2 roster_in + 1 preview_disabled = 5 конверт.
    # Здесь сверяются инварианты конвертации, не счётчики демо.
    _demo_records = [
        {"source": "sportsru", "event_type": "injury", "player": "Иванов",
         "team": "", "ts": "2026-12-01T10:00:00Z",
         "text": "Иванов пропустит матч из-за травмы", "text_hash": "h-d1"},
        {"source": "sportsru", "event_type": "roster_out", "player": "Петров",
         "team": "", "ts": "2026-12-01T11:00:00Z",
         "text": "Петров не в заявке на матч", "text_hash": "h-d2"},
        {"source": "championat", "event_type": "roster_in", "player": "Сидоров",
         "team": "", "ts": "2026-12-01T12:00:00Z",
         "text": "Сидоров вернулся в состав", "text_hash": "h-d3"},
        {"source": "sportsexpress", "event_type": "injury",
         "player": "Кузнецов", "team": "", "ts": "2026-12-01T13:00:00Z",
         "text": "Кузнецов травмирован, вне строя", "text_hash": "h-d4"},
        {"source": "bbref", "event_type": "injury", "player": "Smith",
         "team": "", "ts": "2026-12-01T14:00:00Z",
         "text": "Smith will miss the game (out with injury)",
         "text_hash": "h-d5"},
        {"source": "telegram", "event_type": "preview_disabled",
         "player": "Защитник", "team": "", "ts": "2026-12-01T15:00:00Z",
         "text": "превью отключен", "text_hash": "h-d6"},
        {"source": "vtb", "event_type": "roster_in", "player": "Швед",
         "team": "", "ts": "2026-12-01T16:00:00Z",
         "text": "Швед в заявке ВТБ", "text_hash": "h-d7"},
        {"source": "vtb", "event_type": "roster_out", "player": "Мозговой",
         "team": "", "ts": "2026-12-01T17:00:00Z",
         "text": "Мозговой не в заявке ВТБ", "text_hash": "h-d8"},
    ]
    conv_demo = convert_records(_demo_records, TC)
    conv_players = [c["player"] for c in conv_demo]
    ch("BRIDGE-1: injury/roster_out конвертируются (5/8); roster_in и "
       "preview_disabled отсутствуют; tier по TIER_BY_SOURCE",
       len(conv_demo) == 5
       and conv_players == ["Иванов", "Петров", "Кузнецов", "Smith", "Мозговой"]
       and all(c["tier"] == TIER_BY_SOURCE[c["source"]] for c in conv_demo))

    # --- BRIDGE-2: doubtful-маркеры ---
    ch("BRIDGE-2: injury+«под вопросом»/questionable -> doubtful; чистая injury -> out",
       r2["availability"] == "doubtful"
       and r1["availability"] == "out"
       and convert_record({"source": "bbref", "event_type": "injury",
                           "player": "J", "ts": "t", "text": "QUESTIONABLE",
                           "text_hash": "h4"}, TC)["availability"] == "doubtful")

    # --- BRIDGE-3: неизвестный источник -> None ---
    ch("BRIDGE-3: неизвестный источник -> None",
       convert_record({"source": "unknown_feed", "event_type": "injury",
                       "player": "X", "ts": "t", "text": "x",
                       "text_hash": "hx"}, TC) is None)

    # --- BRIDGE-4: детерминизм байт-в-байт ---
    recs = [r1, r2, r3]
    ch("BRIDGE-4: два вызова convert_records — байт-одинаковый вывод",
       _json.dumps(convert_records(recs, TC), ensure_ascii=False, sort_keys=True)
       == _json.dumps(convert_records(recs, TC), ensure_ascii=False, sort_keys=True))

    # --- BRIDGE-5: пустой player -> ValueError; в convert_records — пропуск ---
    guard = False
    try:
        convert_record({"source": "vtb", "event_type": "injury", "player": "",
                        "ts": "t", "text": "x", "text_hash": "h"}, TC)
    except ValueError:
        guard = True
    ch("BRIDGE-5: пустой player -> ValueError; в convert_records запись пропускается",
       guard and convert_records([{"source": "vtb", "event_type": "injury",
                                   "player": "", "ts": "t", "text": "x",
                                   "text_hash": "h"}], TC) == [])

    # --- BRIDGE-6: пустой вход -> [] ---
    ch("BRIDGE-6: пустой вход -> []",
       convert_records([], TC) == [])

    # --- BRIDGE-KEYS: порядок ключей фиксированный ---
    conv = convert_records(recs, TC)
    ch("BRIDGE-KEYS: порядок ключей фиксированный (_OUT_KEYS)",
       all(list(c.keys()) == list(_OUT_KEYS) for c in conv))

    # --- BRIDGE-7: выход чист по типам ядра — ядро не пропустит по типу ---
    ch("BRIDGE-7: tier int (не bool) в {1,2}; availability в {out,doubtful}",
       all(isinstance(c["tier"], int) and not isinstance(c["tier"], bool)
           and c["tier"] in TIER_WEIGHT
           and c["availability"] in AVAIL_WEIGHT
           for c in conv_demo + conv))

    print("BRIDGE: {0}/{1} (failed={2})".format(
        total - len(failed), total, len(failed)))
    for f in failed:
        print("FAIL " + f)
    return total, failed


# ============================ ATTR (K3.1-M+1: чистка атрибуции живого слоя) ============================
def attr_checks():
    """Регрессии на живых заголовках прогона 2026-12-18T04:50Z. (total, failed)"""
    from parsers import parsers as pm
    from parsers.parsers import _liveize, _make_record
    from nlp import triggers as tg

    total, failed = 0, []

    def ch(name, cond):
        nonlocal total
        total += 1
        if not cond:
            failed.append(name)

    # --- ATTR-1: обрезка хвостов «| N» до text_hash ---
    ch("ATTR-1a: хвост «| N» отрезан",
       pm.strip_tail("Кайри Ирвинг пропустит матч из-за проблем с коленом | 0")
       == "Кайри Ирвинг пропустит матч из-за проблем с коленом")
    ch("ATTR-1b: приклеенная чужая новость ушла вместе с хвостом",
       pm.strip_tail("Кавай Ленард пропустит как минимум два месяца после процедуры на колене | 22 22:31 «Наполи» покупает хавбека «Коринтианса» Андре за 10 млн евро. 6 млн получит бразильский клуб, 4 млн – игрок и его агенты | 0")
       == "Кавай Ленард пропустит как минимум два месяца после процедуры на колене")
    ch("ATTR-1c: текст без хвоста не меняется",
       pm.strip_tail("Артём Белов не в заявке на матч") == "Артём Белов не в заявке на матч")

    # --- ATTR-2: клубы не попадают в player ---
    ch("ATTR-2a: Кучеров извлечён у глагола, а не «Калгари» из кавычек",
       tg.extract_player_any("Кучеров провел 1-й матч после травмы: ассист, 10 бросков против «Калгари». У него 34 очка в 27 играх в сезоне") == "Кучеров")
    ch("ATTR-2b: цитата клуба без глагола-триггера -> пусто",
       tg.extract_player_any("Кучеров отдыхает перед матчем против «Калгари»") == "")

    # --- ATTR-3: возврат после травмы — не injury ---
    ch("ATTR-3a: «провел 1-й матч после травмы» -> roster_in",
       tg.refine_event(tg.EVENT_INJURY,
                       "Кучеров провел 1-й матч после травмы: ассист, 10 бросков в сторону ворот, 2 потери и 2 перехвата за 22:56 против «Калгари»")
       == tg.EVENT_ROSTER_IN)
    ch("ATTR-3b: возврат + out-сигнал в одном тексте (склейка) -> unknown",
       tg.refine_event(tg.EVENT_INJURY,
                       "Кучеров может сыграть против «Калгари» – нападающий «Тампы» пропустил 7 матчей. Василевский не выйдет из-за травмы")
       == tg.EVENT_UNKNOWN)
    ch("ATTR-3c: чистое injury refine не трогает",
       tg.refine_event(tg.EVENT_INJURY,
                       "Артём Климченко пропустит ближайший матч из-за травмы") == tg.EVENT_INJURY)
    ch("ATTR-3d: roster_in refine не трогает",
       tg.refine_event(tg.EVENT_ROSTER_IN,
                       "Роман Тихонов вернулся в состав ВТБ после травмы") == tg.EVENT_ROSTER_IN)

    # --- ATTR-4: сквозная регрессия на живых заголовках прогона ---
    rec = _liveize(_make_record(
        "sportsru", "2026-12-17T18:34:00Z",
        "Кайри Ирвинг пропустит матч с «Филадельфией» из-за проблем с коленом | 0"))
    ch("ATTR-4a: Ирвинг — чистая injury, игрок извлечён, хвост отрезан",
       rec["player"] == "Кайри Ирвинг" and rec["event_type"] == tg.EVENT_INJURY
       and "|" not in rec["text"])
    rec2 = _liveize(_make_record(
        "sportsru", "2026-12-18T03:22:00Z",
        "Кучеров провел 1-й матч после травмы: ассист, 10 бросков в сторону ворот (5 – в створ, 1 – в штангу) за 22:56 против «Калгари». У него 34 очка в 27 играх в сезоне | 1"))
    ch("ATTR-4b: Кучеров — возврат (roster_in), не «Калгари»-injury",
       rec2["player"] == "Кучеров" and rec2["event_type"] == tg.EVENT_ROSTER_IN)
    rec3 = _liveize(_make_record(
        "sportsru", "2026-12-17T20:58:00Z",
        "Кучеров может сыграть против «Калгари» – нападающий «Тампы» пропустил 7 матчей. Василевский не выйдет из-за травмы | 3"))
    ch("ATTR-4c: склеенный заголовок (возврат+out) -> unknown, клуб не в player",
       rec3["event_type"] == tg.EVENT_UNKNOWN
       and rec3["player"] not in ("Калгари", "Тампы"))
    rec4 = _liveize(_make_record(
        "sportsru", "2026-12-17T19:32:00Z",
        "Кавай Ленард пропустит как минимум два месяца после процедуры на колене | 22 22:31 «Наполи» покупает хавбека «Коринтианса» Андре за 10 млн евро | 0"))
    ch("ATTR-4d: Ленард — injury, чужой хвост отрезан",
       rec4["player"] == "Кавай Ленард" and rec4["event_type"] == tg.EVENT_INJURY
       and "Наполи" not in rec4["text"])

    print("ATTR: {0}/{1} (failed={2})".format(
        total - len(failed), total, len(failed)))
    for f in failed:
        print("FAIL " + f)
    return total, failed


# ============================ CLUB (K3.2: извлечение клуба) ============================
def club_checks():
    """Чеки extract_club: точность важнее полноты. Возвращает (total, failed_list)."""
    from nlp import triggers as tg
    from parsers.parsers import _liveize, _make_record
    from core import schema
    from run_collect import run_demo

    total, failed = 0, []

    def ch(name, cond):
        nonlocal total
        total += 1
        if not cond:
            failed.append(name)

    # --- CLUB-1..4: единичные паттерны ---
    ch("CLUB-1: роль-слово + «Тампы» -> Тампа-Бэй (соперник игнорируется)",
       tg.extract_club("Кучеров может сыграть против «Калгари» – нападающий «Тампы» пропустил 7 матчей")
       == "Тампа-Бэй")
    ch("CLUB-2: соперник без роли-слова -> ''",
       tg.extract_club("Кайри Ирвинг пропустит матч с «Филадельфией»") == "")
    ch("CLUB-3: «вернулся в состав «Зенита»» -> Зенит",
       tg.extract_club("Вернулся в состав «Зенита» после травмы") == "Зенит")
    ch("CLUB-4: неизвестный клуб в кавычках -> '' (честная пустота)",
       tg.extract_club("Форвард «Хихона» пропустит матч") == "")

    # --- CLUB-5: сквозная регрессия на живых заголовках прогона ---
    rec2 = _liveize(_make_record(
        "sportsru", "2026-12-18T03:22:00Z",
        "Кучеров провел 1-й матч после травмы: ассист, 10 бросков в сторону ворот (5 – в створ, 1 – в штангу) за 22:56 против «Калгари». У него 34 очка в 27 играх в сезоне | 1"))
    ch("CLUB-5a: Кучеров — без role-паттерна клуб НЕ приписан",
       rec2["team"] == "" and rec2["player"] == "Кучеров"
       and rec2["event_type"] == tg.EVENT_ROSTER_IN)
    rec3 = _liveize(_make_record(
        "sportsru", "2026-12-17T20:58:00Z",
        "Кучеров может сыграть против «Калгари» – нападающий «Тампы» пропустил 7 матчей. Василевский не выйдет из-за травмы | 3"))
    ch("CLUB-5b: тамповская привязка извлечена (Тампа-Бэй)",
       rec3["team"] == "Тампа-Бэй" and rec3["event_type"] == tg.EVENT_UNKNOWN)

    # --- CLUB-6: фикстуры не сдвинуты — team пуст у всех демо-записей ---
    with tempfile.TemporaryDirectory() as tmp:
        run_demo(tmp)
        rows = schema.load(os.path.join(tmp, "data", "records.jsonl"))
        ch("CLUB-6: фикстуры не сдвинуты (team пуст у всех)",
           all(r["team"] == "" for r in rows))

    print("CLUB: {0}/{1} (failed={2})".format(
        total - len(failed), total, len(failed)))
    for f in failed:
        print("FAIL " + f)
    return total, failed


# ============================ ML (K3.3: match_links) ============================
def ml_checks():
    """Чеки core/match_links.py на синтетическом расписании. (total, failed)"""
    from core import match_links as ml
    import json as _j

    total, failed = 0, []

    def ch(name, cond):
        nonlocal total
        total += 1
        if not cond:
            failed.append(name)

    def _mk_sched(rows):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "s.jsonl")
            with open(p, "w", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(_j.dumps(r, ensure_ascii=False) + "\n")
            return ml.load_schedule(p)

    def _rec(club, ts, dk="k1", player="P"):
        return {"dedup_key": dk, "club": club, "player": player,
                "availability": "out", "tier": 1, "ts_published": ts,
                "source": "x"}

    sched2 = _mk_sched([
        {"match_id": "nhl-1218-tb-cgy", "home": "Тампа-Бэй",
         "away": "Калгари", "kickoff": "2026-12-18T19:00:00Z"},
        {"match_id": "nhl-1220-tb-cgy", "home": "Калгари",
         "away": "Тампа-Бэй", "kickoff": "2026-12-20T19:00:00Z"},
    ])

    ch("ML-1: отсутствующий файл -> [] (не ValueError)",
       ml.load_schedule("/nonexistent/schedule.jsonl") == [])

    links = ml.link_records([_rec("Тампа-Бэй", "2026-12-18T10:00:00Z")], sched2)
    ch("ML-2: клуб-хозяин в окне -> match_id + side=home",
       len(links) == 1 and links[0]["match_id"] == "nhl-1218-tb-cgy"
       and links[0]["side"] == "home")

    links3 = ml.link_records(
        [_rec("Тампа-Бэй", "2026-12-18T10:00:00Z", dk="k2")],
        _mk_sched([
            {"match_id": "a", "home": "Тампа-Бэй", "away": "X",
             "kickoff": "2026-12-18T19:00:00Z"},
            {"match_id": "b", "home": "Y", "away": "Тампа-Бэй",
             "kickoff": "2026-12-18T21:00:00Z"},
        ]))
    ch("ML-3: два матча клуба в окне -> ближайший kickoff",
       len(links3) == 1 and links3[0]["match_id"] == "a")

    ch("ML-4: запись гостевой стороны -> side=away",
       all(l["side"] == "away" for l in ml.link_records(
           [_rec("Калгари", "2026-12-18T10:00:00Z", dk="k3")], sched2)))

    ch("ML-5: запись за 100ч до матча -> нет связи",
       ml.link_records([_rec("Тампа-Бэй", "2026-12-14T10:00:00Z")], sched2) == [])

    # «После kickoff» — за окном ОБЕИХ матчей: последний kickoff 20.12 19:00,
    # его окно [17.12 19:00, 20.12 19:00) закрылось. ts=20.12 20:00 — ни одно
    # окно запись не накрывает. (В первой версии чека ts=18.12 20:00 попадало
    # в окно второго матча — связка создавалась, и это было ПРАВИЛЬНОЕ
    # поведение модуля: у клуба два живых матча, запись легла на ближайший.
    # Ошибка была в ожидании теста, не в link_records.)
    ch("ML-6: запись за пределами всех окон (после kickoff) -> нет связи",
       ml.link_records([_rec("Тампа-Бэй", "2026-12-20T20:00:00Z")], sched2) == [])

    ch("ML-7: пустой club и битый ts -> пропуск",
       ml.link_records([_rec("", "2026-12-18T10:00:00Z", dk="k4"),
                        _rec("Тампа-Бэй", "не-дата", dk="k5")], sched2) == [])

    recs8 = [_rec("Тампа-Бэй", "2026-12-18T10:00:00Z", dk="k1"),
             _rec("Калгари", "2026-12-18T11:00:00Z", dk="k2")]
    links8 = ml.link_records(recs8, sched2)
    ch("ML-8: обе стороны матча -> both_sided=1",
       ml.armed_stats(links8) == {"matches": 1, "links": 2, "both_sided": 1})

    ch("ML-9: два вызова link_records — байт-одинаковый вывод",
       _j.dumps(ml.link_records(recs8, sched2), sort_keys=True)
       == _j.dumps(ml.link_records(recs8, sched2), sort_keys=True))

    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "match_links.jsonl")
        ml.write_links(p, links8)
        back = [_j.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
        ch("ML-10: write_links атомарен, readback совпадает, пустые -> пустой файл",
           [(b["match_id"], b["dedup_key"], b["side"]) for b in back]
           == [(l["match_id"], l["dedup_key"], l["side"]) for l in links8]
           and (ml.write_links(p, []) or open(p, encoding="utf-8").read() == ""))

    print("ML: {0}/{1} (failed={2})".format(
        total - len(failed), total, len(failed)))
    for f in failed:
        print("FAIL " + f)
    return total, failed


# ============================ SCH (K3.4: парсеры расписаний) ============================
def sch_checks():
    """Чеки парсеров расписаний: HTML-фикстура + ESPN-JSON. (total, failed)"""
    from parsers.schedule import parse_sportsru_schedule, parse_nba_scoreboard
    from core import match_links as ml
    import json as _j

    total, failed = 0, []

    def ch(name, cond):
        nonlocal total
        total += 1
        if not cond:
            failed.append(name)

    fix_text = _fix("sportsru_basket_schedule.txt")
    sched = parse_sportsru_schedule(fix_text, year=2026)

    # В фикстуре ровно 10 пар «– : –» (в первой версии чека я ошибочно
    # посчитал 12: парсер вернул верные 10, упало ожидание теста).
    ch("SCH-1: фикстура -> 10 матчей", len(sched) == 10)

    tb = [m for m in sched if m["home"] == "Шарлотт" and m["away"] == "Оклахома"]
    ch("SCH-2: матч Шарлотт/Оклахома 19.12 12:00 UTC, NBA",
       len(tb) == 1 and tb[0]["kickoff"] == "2026-12-19T12:00:00Z"
       and tb[0]["league"] == "NBA")

    ch("SCH-3: все клубы канонизированы (нет пустых)",
       all(m["home"] and m["away"] for m in sched))

    ch("SCH-4: прошедшие пары (со счётом) не попали; календарная пара Мемфис-Хьюстон есть",
       not any(m["home"] == "Мемфис" and m["away"] == "Майами" for m in sched)
       and any(m["home"] == "Мемфис" and m["away"] == "Хьюстон" for m in sched))

    ch("SCH-5: match_id формата nba-YYYYMMDD-...",
       all(re.match(r"^nba-\d{8}-[a-z\-]+-[a-z\-]+$", m["match_id"]) for m in sched))

    ch("SCH-6: пустой текст -> []", parse_sportsru_schedule("", year=2026) == [])

    ch("SCH-7: детерминизм — два вызова байт-одинаковы",
       _j.dumps(sched, ensure_ascii=False, sort_keys=True)
       == _j.dumps(parse_sportsru_schedule(fix_text, year=2026),
                   ensure_ascii=False, sort_keys=True))

    # --- SCH-8: сквозная регрессия — расписание кормит match_links ---
    links = ml.link_records(
        [{"dedup_key": "k-e2e", "club": "Оклахома", "player": "Тестов",
          "availability": "out", "tier": 1, "ts_published": "2026-12-18T10:00:00Z",
          "source": "x"}],
        [{"match_id": m["match_id"], "home": m["home"], "away": m["away"],
          "league": m["league"], "kickoff": ml._parse_ts(m["kickoff"])}
         for m in sched])
    ch("SCH-8: запись Оклахома от 18.12 связалась с матчем Шарлотт-Оклахома (side=away)",
       len(links) == 1 and links[0]["side"] == "away"
       and links[0]["match_id"].startswith("nba-20261219"))

    # --- SCH-9/10: ESPN-JSON парсер ---
    espn = parse_nba_scoreboard(_fix("espn_scoreboard.json"))
    ch("SCH-9: ESPN-фикстура -> 2 матча, Шарлотт/Оклахома 19.12 00:00 UTC, Мемфис/Хьюстон",
       len(espn) == 2
       and any(m["home"] == "Шарлотт" and m["away"] == "Оклахома"
               and m["kickoff"] == "2026-12-19T00:00:00Z"
               and m["league"] == "NBA" for m in espn)
       and any(m["home"] == "Мемфис" and m["away"] == "Хьюстон" for m in espn))
    ch("SCH-10: ESPN с неизвестным кодом (XXX) — матч отброшен",
       all("Марсиане" not in (m["home"], m["away"]) for m in espn))

    print("SCH: {0}/{1} (failed={2})".format(
        total - len(failed), total, len(failed)))
    for f in failed:
        print("FAIL " + f)
    return total, failed


if __name__ == "__main__":
    _p, _f = bridge_checks()
    _ap, _af = attr_checks()
    _cp, _cf = club_checks()
    _mp, _mf = ml_checks()
    _sp, _sf = sch_checks()
    sys.exit(1 if (_f or _af or _cf or _mf or _sf) else main())
