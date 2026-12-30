"""自局調剤資料の版と対応。実際の読取経路に完全合成の手帳だけを渡す。"""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
import json
import sqlite3

import pytest

import homecare_auth
import homecare_records as records
import homecare_schema_contract
import homecare_store as store
import homecare_testkit as kit
import pharmacy_copy
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_sources as documents
import pharmacy_instruction_store as instruction_store
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_read_sources as origins
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import encode, example, oral_rp
from test_pharmacy_read_session import Clock, scan, setting

_TABLES = ("pharmacy_dispensing_sources", "pharmacy_dispensing_source_lines",
           "pharmacy_dispensing_source_versions", "pharmacy_dispensing_source_pairs")
_BUSINESS = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_dispensing_orders",
             "pharmacy_dispensing_events", "pharmacy_reports", "pharmacy_residual_items", "pharmacy_read_usage_mappings",
             "pharmacy_rx_entry_stats", "visits")
PAIRS = ({"source_position": 1, "prescription_position": 1},
         {"source_position": 2, "prescription_position": 1},
         {"source_position": 3, "prescription_position": 2},
         {"source_position": 4, "unmatched_reason": "unlisted"},
         {"prescription_position": 3, "unmatched_reason": "missing"})


def _counts(db, tables):
    return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables)


def _book(date="R081218"):
    rows = example(date=date)[:7]
    rows[1] = rows[1].replace("合成県合成市一丁目", "Q13ADDR")
    first, morning = oral_rp(1, name="合成後発錠５ｍｇ", code="690000012", amount="0.50000", days=10, usage="合成朝")
    extra, _ = oral_rp(1, name="合成後発錠１０ｍｇ", code="690000014", amount="1", days=10, usage="合成朝")
    return [*rows, first[:-3] + ",合成成分A,1,", extra, morning,
            *oral_rp(2, name="合成後発錠５ｍｇ", code="690000012", days=10, usage="合成夕"),
            *oral_rp(3, name="合成未収載", code_type="1", code=""), "501,Q13MEMO,1"]


def _prescription(w, patient_id=None, *, before_upgrade=False):
    lines = [line("合成先発錠５ｍｇ", no, drug_code="690000011", days=14, usage=text)
             for no, text in enumerate(("合成朝", "合成夕"), 1)]
    lines.append(line("合成薬A錠５ｍｇ", 3, days=7))
    values = {"patient_id": patient_id or w["patient"], "issued_on": origin.ISSUED, "lines": lines}
    db = w["db"]
    if not before_upgrade:
        return prescriptions.create(db, values, actor=w["actor"])
    # Seed 0076 without running the current duplicate check, which joins the 0077 tables.
    with store.transaction(db):
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_dispensing_sources'").fetchone()
        row, normalized, prep = prescriptions._clean(db, values)
        key = db.execute(
            "INSERT INTO pharmacy_prescriptions(patient_id,issued_on,entry_method,issued_on_basis,created_at,updated_at) "
            "VALUES(?,?,'manual','manual',1,1)", (row["patient_id"], row["issued_on"])).lastrowid
        prescriptions._write_lines(db, key, normalized, prep)
        saved = prescriptions.prescription(db, key)
        store.audit(db, w["actor"], "pharmacy.prescription.create", key, None, saved)
        return saved


@contextmanager
def synthetic_ledger(db, monkeypatch):
    actor = kit.first_staff(db, admin=True)["staff_id"]
    patient = kit.patient(db, actor, birth_date="1955-01-01")["patient_id"]
    other = kit.patient(db, actor, name="合成 別患者")["patient_id"]
    clerk = kit.staff(db, actor)["staff_id"]
    setting(db, actor, session.SETTING_ENABLED, True)
    setting(db, actor, session.SETTING_CODE, "1349000001")
    monkeypatch.setattr(products, "_lookup", origin.lookup)
    monkeypatch.setattr(session, "_candidate_lookup", lambda codes, names: {})
    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: None)
    clock = Clock()
    cache = session.Store(clock=clock)
    try:
        yield {"actor": actor, "clerk": clerk, "patient": patient, "other": other, "db": db, "store": cache,
               "clock": clock, "access": {"actor": actor, "allowed": None}}
    finally:
        cache.discard_staff(actor)
        cache.discard_staff(clerk)


@pytest.fixture
def world(db, monkeypatch):
    with synthetic_ledger(db, monkeypatch) as w:
        yield w


def _scan(w, rows=None):
    draft, = scan(w, [encode(_book() if rows is None else rows)], staff=w["actor"])["drafts"]
    return draft["read_id"]


def _create(w, read_id, **overrides):
    with store.transaction(w["db"]):
        return documents.create_tx(w["db"], kit.REGISTRY, read_id=read_id,
                                   **{**w["access"], "patient_id": w["patient"], "store": w["store"],
                                      "expected_patient_version": 1, **overrides})["read_source_id"]


def _append(w, key, version, state, **overrides):
    with store.transaction(w["db"]):
        return documents.append_version_tx(w["db"], kit.REGISTRY, w["patient"], key, expected_version=version,
                                           state=state, **{**w["access"], "expected_patient_version": 1, **overrides})


def _link(w, key, rx, pairs=PAIRS, *, version=1, **overrides):
    return _append(w, key, version, "linked", prescription_id=rx["prescription_id"],
                   prescription_version=rx["version"], pairs=pairs, **overrides)


def _history(w, key):
    return documents.history(w["db"], w["patient"], key, **w["access"])


def saved_example(w):
    rx = _prescription(w)
    key = _create(w, _scan(w))
    _link(w, key, rx)
    return _history(w, key)


def test_linking_preserves_a_minute_instruction_and_never_imports_a_supplement(world, monkeypatch):
    db, pid, actor = world["db"], world["patient"], world["actor"]
    drug, usage = oral_rp(1, form="3", days=5, usage="合成頓用")
    rows = [*example(date="R081218")[:7], drug, "281,1,合成補足90分,1", usage.replace("日分", "回分")]
    key = _create(world, _scan(world, rows))
    source, = documents.active_for_patient(db, pid, **world["access"])
    assert not source.get("instructions")
    minute = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
              "targets": [{"scope": "line", "number": 1}],
              "value": {"pattern": "prn_conditional", "condition": "合成条件", "min_interval_minutes": 30}}
    with store.transaction(db):
        instruction_store.append_tx(db, "dispensing", key, 1, pid, actor, [minute])
    monkeypatch.setattr(instructions, "PRN_INTERVAL_MINUTES_ENABLED", True)
    pairs = [{"prescription_position": 1, "source_position": 1}]
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": origin.ISSUED,
                                   "lines": [line("合成薬A錠５ｍｇ", form="2", times=5)]}, actor=actor)
    with pytest.raises(ValueError, match="^stale_client$"):
        _link(world, key, rx, pairs, instructions=[])
    _link(world, key, rx, pairs)
    linked, = documents.active_for_patient(db, pid, **world["access"])
    assert linked["version"] == 2 and linked["instructions"] == [minute]


def test_scan_shows_only_current_dispensing_references_on_the_same_day(world):
    w = world
    key = _create(w, _scan(w))
    _create(w, _scan(w, _book("R081219")))
    changed = _book()
    changed[-1] = "501,Q10SECOND,1"

    def scanned():
        draft, = scan(w, [encode(changed)], staff=w["actor"])["drafts"]
        assert draft["read_id"] and not draft["record"]["issued_on"]
        return draft["matches"]

    count = w["db"].total_changes
    visible, = scanned()
    assert visible["id"] == key and visible["version"] == 1
    assert visible["kind"] == "dispensing" and visible["date_basis"] == "dispensed"
    assert visible["dispensed_on"] == "2026-12-18" and visible["issued_on"] is None
    assert not visible["conflict"] and "lines" not in visible and "source_institution_code" not in visible
    assert w["db"].total_changes == count
    _append(w, key, 1, "voided")
    assert scanned() == []


@pytest.mark.parametrize("upgrade", [False, True])
def test_original_sections_and_versioned_edges_survive_replacement_and_void(tmp_path, monkeypatch, upgrade):
    path = tmp_path / "synthetic.db"
    core, pharmacy = kit.REGISTRY.modules
    if upgrade:
        pharmacy = kit.through(pharmacy, "read_sources", tmp_path / "previous")
    with ExitStack() as stack:
        db = stack.enter_context(closing(store.connect(path, (core, pharmacy))))
        w = stack.enter_context(synthetic_ledger(db, monkeypatch))
        rx = _prescription(w, before_upgrade=upgrade)
        before = _counts(db, _BUSINESS)
        if upgrade:
            db.close()
            db = w["db"] = stack.enter_context(closing(kit.connect(path)))
        assert not homecare_schema_contract.lint_tables(db, kit.REGISTRY.modules)
        assert _counts(db, _TABLES) == (0, 0, 0, 0)
        ids = [_scan(w), _scan(w, _book("R081219"))]
        keys = [_create(w, ident) for ident in ids]
        for key in keys:
            _link(w, key, rx)
        current = _history(w, keys[0])
        assert current["dispensed_on"] == origin.DISPENSED and "issued_on" not in current
        assert current["read_source_kind"] == "techo" and current["read_source_version"] == "08"
        assert [(item["position"], item["rp_no"], item["usage"]) for item in current["lines"][:3]] == [
            (1, 1, "合成朝"), (2, 1, "合成朝"), (3, 2, "合成夕")]
        assert current["lines"][0]["generic_name"] == "合成成分A"
        assert current["lines"][0]["amount"] == "0.50000" and current["lines"][0]["quantity"] == 10
        assert _counts(db, _BUSINESS) == before
        assert _counts(db, _TABLES) == (2, 8, 4, 10)
        dump = "\n".join(db.iterdump())
        assert all(token not in dump for token in (*ids, "Q13MEMO", "Q13ADDR", "JAHISTC08"))
        assert all(field not in json.dumps(current) for field in ("read_key", "scan_id", "read_id", "prescriber"))
        audited = db.execute("SELECT after_json FROM audit_events WHERE kind LIKE 'pharmacy.dispensing-source.%'").fetchall()
        assert len(audited) == 4 and all("drug_name" not in row[0] and "read_key" not in row[0] for row in audited)
        # A release of an explicit link neither relinquishes the source nor alters the previous edition.
        _append(w, keys[1], 2, "pending")
        _link(w, keys[1], rx, version=3)
        replacement = prescriptions.update(db, rx["prescription_id"], {"prep_groups": [], "mixes": [],
                                           "lines": [line("合成薬A錠５ｍｇ", days=3)]}, actor=w["actor"], expected_version=1)
        assert replacement["version"] == 2
        for key, version in zip(keys, (3, 5), strict=True):
            expired = _history(w, key)
            assert (expired["version"], expired["state"]) == (version, "stale")
            assert expired["versions"][-1]["reason"] == "prescription_changed"
        with pytest.raises(store.Conflict):
            _append(w, keys[0], 2, "stale")
        _append(w, keys[0], 3, "voided")
        setting(db, w["actor"], session.SETTING_ENABLED, False)
        saved = _history(w, keys[0])
        assert [item["state"] for item in saved["versions"]] == ["pending", "linked", "stale", "voided"]
        assert saved["versions"][:2] == current["versions"] and saved["lines"] == current["lines"]
        linked = saved["versions"][1]
        assert linked["prescription_version"] == 1 and linked["content_digest"] == dispensing.content_digest(rx)
        assert linked["content_digest"] != dispensing.content_digest(replacement)
        assert [(edge["source_position"], edge["prescription_position"], edge["unmatched_reason"])
                for edge in linked["pairs"]] == [(None, 3, "missing"), (1, 1, None), (2, 1, None),
                                                  (3, 2, None), (4, None, "unlisted")]
        original = json.loads(db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                                         "AND entity_id=?", (linked["prescription_id"],)).fetchone()[0])
        assert original["version"] == linked["prescription_version"]
        assert linked["pairs"][1]["prescription_line_digest"] == documents.line_digest(original["lines"][0])
        assert [entry["read_source_id"] for entry in documents.active_for_patient(db, w["patient"], **w["access"])] == keys[1:]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_read_scope_ownership_generation_and_confirmed_identity_are_checked_before_storage(world):
    w, db = world, world["db"]
    rid = _scan(w)
    with pytest.raises(RuntimeError):
        documents.create_tx(db, kit.REGISTRY, w["patient"], rid, **w["access"], expected_patient_version=1, store=w["store"])
    with homecare_auth.bounded("read_only"), pytest.raises(ValueError, match="auth_required"):
        _create(w, rid)
    for changed in ({"actor": w["clerk"]}, {"patient_id": w["other"]}, {"allowed": set()},
                    {"expected_patient_version": 2}):
        with pytest.raises(ValueError):
            _create(w, rid, **changed)
    with pytest.raises(records.InvalidFields):
        _create(w, _scan(w, [_book()[0], *_book()[2:]]))
    foreign = example(pharmacy="11,合成別薬局,13,4,9000002,,,,1")
    blocked = scan(w, [encode(foreign)], staff=w["actor"])
    assert not any(row.get("read_id") for row in blocked["drafts"])
    records.update(db, "patient", w["patient"], {"phone": "00"}, expected_version=1, actor=w["actor"], registry=kit.REGISTRY)
    with pytest.raises(store.Conflict, match="version_conflict"):
        _create(w, rid, expected_patient_version=2)
    w["clock"].now += session.READ_SECONDS + 1
    with pytest.raises(ValueError):
        _create(w, rid, expected_patient_version=2)
    assert _counts(db, (*_TABLES, "pharmacy_read_sources")) == (0, 0, 0, 0, 0)


def test_own_source_cannot_be_reacquired_or_disclosed_across_patients(world):
    w, db = world, world["db"]
    rid = _scan(w)
    held = w["store"].read(rid, staff_id=w["actor"], patient_id=w["patient"], allowed=None)
    key = _create(w, rid)
    for choice in (None, key):
        with pytest.raises(store.Conflict, match="read_registered"):
            _create(w, rid, read_source_id=choice)
    assert origins.registered(db, [held.read_key], patient_id=w["other"]) == (
        {held.read_key: {"patient_id": None, "shown": None}}, set())
    with pytest.raises(ValueError, match="project_not_allowed"):
        documents.active_for_patient(db, w["patient"], actor=w["actor"], allowed=frozenset())
    with pytest.raises(ValueError, match="not_found"):
        documents.history(db, w["other"], key, **w["access"])
    with pytest.raises(ValueError, match="actor_required"):
        documents.history(db, w["patient"], key, actor=None, allowed=None)
    assert not documents.active_for_patient(db, w["other"], **w["access"])
    assert not documents.active_for_patient(db, w["patient"], **w["access"], dispensed_on=origin.ISSUED)
    _create(w, _scan(w, _book("R081219")))
    queries = []
    db.set_trace_callback(queries.append)
    try:
        entries = documents.active_for_patient(db, w["patient"], **w["access"])
    finally:
        db.set_trace_callback(None)
    assert [len(entry["lines"]) for entry in entries] == [4, 4]
    assert len([query for query in queries if "FROM pharmacy_dispensing_source" in query]) == 2
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE pharmacy_read_sources SET released_at=1 WHERE read_source_id=?", (key,))


def test_sealed_rows_are_immutable_and_an_unfinished_edition_cannot_commit(world):
    w, db = world, world["db"]
    saved = saved_example(w)
    key = saved["read_source_id"]
    for statement in ("UPDATE pharmacy_dispensing_sources SET patient_id=?",
                      "UPDATE pharmacy_dispensing_source_lines SET position=?",
                      "DELETE FROM pharmacy_dispensing_source_pairs WHERE read_source_id=?",
                      "UPDATE pharmacy_dispensing_source_versions SET version=?",
                      "INSERT INTO pharmacy_dispensing_source_pairs(read_source_id,version,source_position,unmatched_reason) "
                      "VALUES(?,2,1,'ambiguous')"):
        with pytest.raises(sqlite3.IntegrityError), store.transaction(db):
            db.execute(statement, (w["other"] if "SET" in statement else key,))
    with pytest.raises(sqlite3.IntegrityError), store.transaction(db):
        db.execute("UPDATE pharmacy_dispensing_sources SET version=version+1,state='stale' WHERE read_source_id=?", (key,))
    assert _history(w, key) == saved


def test_read_setting_is_checked_again_for_new_documents_and_links(world):
    w = world
    key = _create(w, _scan(w))
    second = _scan(w, _book("R081219"))
    rx = _prescription(w)
    setting(w["db"], w["actor"], session.SETTING_ENABLED, False)
    with pytest.raises(ValueError):
        _create(w, second)
    with pytest.raises(ValueError):
        _link(w, key, rx)
    assert _history(w, key)["state"] == "pending"
    setting(w["db"], w["actor"], session.SETTING_ENABLED, True)
    with pytest.raises(store.Conflict, match="version_conflict"):
        _create(w, second)


def test_only_a_missing_identity_can_be_resolved_by_confirming_the_original(world):
    w = world
    known = _scan(w)
    missing = _scan(w, [_book()[0], *_book()[2:]])
    held = w["store"].read(known, staff_id=w["actor"], patient_id=w["patient"], allowed=None)
    for flag in (False, True):
        with pytest.raises(records.InvalidFields):
            documents._section(replace(held, patient_match="mismatch"), patient_confirmed=flag)
    for rid, flag in ((known, True), (known, 0), (missing, 1), (missing, False), (missing, "true")):
        with pytest.raises(records.InvalidFields):
            _create(w, rid, patient_confirmed=flag)
    _, lines = documents.verified_section(w["db"], kit.REGISTRY, w["patient"], missing, **w["access"],
                                          expected_patient_version=1, store=w["store"], patient_confirmed=True)
    saved = _history(w, _create(w, missing, patient_confirmed=True))
    assert saved["lines"] == lines
    assert saved["versions"][0]["reason"] == "patient_confirmed"


def shared_original(w):
    db = w["db"]
    rid = _scan(w)
    held = w["store"].read(rid, staff_id=w["actor"], patient_id=w["patient"], allowed=None)
    read = {**held.origin(), "read_key": held.read_key, "terms": {}}
    values = {"patient_id": w["patient"], "issued_on": origin.ISSUED, "lines": [line("合成薬A錠５ｍｇ", days=7)]}
    digest = prescriptions.draft(db, values, read=read)["digest"]
    with store.transaction(db):
        rx = prescriptions.create_tx(db, values, actor=w["actor"], read=read, expected_digest=digest)
        key = db.execute("SELECT read_source_id FROM pharmacy_read_prescriptions WHERE prescription_id=?",
                         (rx["prescription_id"],)).fetchone()[0]
        assert _create(w, rid, read_source_id=key) == key
    return rx, key


def test_original_prescription_and_its_document_share_one_origin(world):
    shared_original(world)
    assert _counts(world["db"], ("pharmacy_read_sources", "pharmacy_read_prescriptions", _TABLES[0])) == (1, 1, 1)


def test_clinical_decision_requires_its_actor_and_both_live_revisions(world):
    w = world
    key, rx = _create(w, _scan(w)), _prescription(w)
    with pytest.raises(ValueError, match="pharmacist_required"):
        _link(w, key, rx, actor=w["clerk"])
    for changed in ({"version": 2}, {"expected_patient_version": 2}, {"allowed": set()}):
        with pytest.raises(ValueError):
            _link(w, key, rx, **changed)
    for target in ({**rx, "version": 2}, _prescription(w, w["other"])):
        with pytest.raises(store.Conflict, match="version_conflict"):
            _link(w, key, target)
    for pairs in ((*PAIRS, PAIRS[0]), PAIRS[:-1], (*PAIRS, {"source_position": 1, "unmatched_reason": "unmatched"}),
                  (*PAIRS, {"source_position": 5, "prescription_position": 1}),
                  (*PAIRS, {"source_position": 1, "prescription_position": 4}),
                  (*PAIRS, {"source_position": True, "prescription_position": 2}),
                  ({**PAIRS[0], "read_source_id": key + 1}, *PAIRS[1:]),
                  (*PAIRS[:-1], {"prescription_position": 3, "unmatched_reason": "Q13MEMO"})):
        with pytest.raises(records.InvalidFields):
            _link(w, key, rx, pairs)
    assert _counts(w["db"], _TABLES) == (1, 4, 1, 0)
    _link(w, key, rx, (*PAIRS, {"source_position": 1, "prescription_position": 2}))
    assert len(_history(w, key)["versions"][-1]["pairs"]) == 6


def test_remembered_source_rejects_wrong_structure_but_keeps_unknown_quantities(world):
    w = world
    rows = _book()[:7] + oral_rp(form="6")
    rid = _scan(w, rows)
    held = w["store"].read(rid, staff_id=w["actor"], patient_id=w["patient"], allowed=None)
    row, = held.source_lines
    for changed in ({"amount": 1.5}, {"amount": "1e4"}, {"drug_name": None}, {"quantity": True},
                    {"position": 0}, {"rp_no": 0}, {"drug_code": "raw\ntext"}, {"unknown_reasons": ("Q13MEMO",)}):
        with pytest.raises(records.InvalidFields):
            documents._section(replace(held, source_lines=(replace(row, **changed),)))
    with pytest.raises(records.InvalidFields):
        documents._section(replace(held, source_kind="rx", source_version="11"))
    saved, = _history(w, _create(w, rid))["lines"]
    assert saved["amount_basis"] == "unknown" and "amount_basis" in saved["unknown_reasons"]
    assert saved["strength"] is None and saved["potency"] is None


@pytest.mark.parametrize("table", [*_TABLES, "audit_events"])
def test_storage_failure_rolls_back_origin_lines_links_and_audit(world, table):
    w, db = world, world["db"]
    rx, rid = _prescription(w), _scan(w)
    tables = (*_TABLES, "pharmacy_read_sources", "audit_events", *_BUSINESS)
    before = _counts(db, tables)
    db.execute(f"CREATE TEMP TRIGGER interrupt BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT,'stop'); END")
    with pytest.raises(sqlite3.IntegrityError, match="stop"), store.transaction(db):
        key = _create(w, rid)
        _link(w, key, rx)
    assert not db.in_transaction and _counts(db, tables) == before
    assert w["store"].read(rid, staff_id=w["actor"], patient_id=w["patient"], allowed=None)
