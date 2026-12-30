"""読取元の移行、旧版との競合、取引境界と公開項目。台帳・原本・薬はすべて合成。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier
import time

import pytest

import homecare_schema_contract as contract
import homecare_store as store
from homecare_records import InvalidFields
from homecare_testkit import REGISTRY, connect, old_row, patient, staff_and_patient, through
import homecare_write_requests as requests
import pharmacy_copy
import pharmacy_dispensing as dispensing
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_read_sources as sources
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line

PAPER, BOOK = origin.legacy_key("legacy"), origin.legacy_key("book")
PRIVATE = ("read_key", "read_key_version", "legacy_read_key", "read_source_id", "released_at")
READ_ONLY_ADDITIONS = {"read_source_kind", "read_source_version", "issued_on_basis", "read_key_version",
                       "legacy_read_key", "instruction_version"}
ADDED_SINCE_0047 = READ_ONLY_ADDITIONS | {"medication_changes", "onetime"}


@pytest.fixture(autouse=True)
def synthetic_master(monkeypatch):
    monkeypatch.setattr(products, "_lookup", origin.lookup)
    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: None)


def _rows(db, table):
    return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def _ledger(db):
    # 0047 にない列は NULL のときだけ旧行と同一とみなす。移行の再試行でも値の混入を見逃さない。
    records = [{key: value for key, value in row.items() if value is not None or key not in ADDED_SINCE_0047}
               for row in _rows(db, "pharmacy_prescriptions")]
    digests = [dispensing.content_digest(prescriptions.prescription(db, row["prescription_id"])) for row in records]
    return records, digests, *(_rows(db, table) for table in (
        "pharmacy_prescription_lines", "pharmacy_dispensing_orders", "pharmacy_dispensing_events", "audit_events"))


def _old_modules(tmp_path):
    core, pharmacy = REGISTRY.modules
    return core, through(pharmacy, "read_prescriptions", tmp_path / "old")


def test_upgrade_preserves_content_and_maps_each_read_once_including_replacements(tmp_path):
    path, old = tmp_path / "homecare.db", _old_modules(tmp_path)
    with closing(store.connect(path, old)) as db:
        ids = origin.seed_0047(db)
        pid = ids["patient"]
        other = patient(db, ids["actor"], name="合成 別患者")["patient_id"]
        with store.transaction(db):
            previous = old_row(db, "pharmacy_prescriptions", patient_id=pid, issued_on=origin.ISSUED,
                               entry_method="read", read_key=PAPER, voided_at=1, void_kind="duplicate",
                               voided_by=ids["actor"], version=3)
            old_row(db, "pharmacy_prescriptions", patient_id=pid, issued_on=origin.ISSUED,
                    entry_method="copy", copied_from=ids["active"])
            foreign = old_row(db, "pharmacy_prescriptions", patient_id=other, issued_on=origin.ISSUED,
                              entry_method="read", read_key="e" * 64)
        before = _ledger(db)
    for _ in range(2):
        with closing(connect(path)) as db:
            assert _ledger(db) == before
            assert all(all(row[field] is None for field in ADDED_SINCE_0047)
                       for row in _rows(db, "pharmacy_prescriptions"))
            assert len(_rows(db, "pharmacy_read_sources")) == len(_rows(db, "pharmacy_read_prescriptions")) == 4
            assert [tuple(row) for row in db.execute("""
                SELECT p.prescription_id,s.patient_id,s.read_key,s.released_at
                FROM pharmacy_prescriptions p JOIN pharmacy_read_prescriptions b USING(prescription_id)
                JOIN pharmacy_read_sources s USING(read_source_id)
                WHERE s.read_source_kind IS NULL AND s.read_source_version IS NULL
                  AND s.read_key_version IS NULL AND s.legacy_read_key IS NULL ORDER BY p.prescription_id""")] == [
                    (ids["active"], pid, PAPER, None), (ids["voided"], pid, BOOK, 1),
                    (previous, pid, PAPER, 1), (foreign, other, "e" * 64, None)]
            assert sources.registered(db, [PAPER, BOOK, "e" * 64], patient_id=pid) == ({
                PAPER: {"patient_id": pid, "registered_version": 1,
                        "shown": {"prescription_id": ids["active"], "issued_on": origin.ISSUED}},
                "e" * 64: {"patient_id": None, "shown": None}}, {BOOK})
            assert sources.registered(db, [PAPER, BOOK], patient_id=other) == (
                {PAPER: {"patient_id": None, "shown": None}}, set())
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            indexes = {row["name"]: (row["unique"], row["partial"]) for table in (
                "pharmacy_prescriptions", "pharmacy_read_sources") for row in db.execute(f"PRAGMA index_list({table})")}
            assert indexes["pharmacy_prescriptions_read_key"] == indexes["pharmacy_read_sources_active"] == (1, 1)
            assert indexes["pharmacy_read_sources_legacy"][0] == 0
    with pytest.raises(RuntimeError, match="newer than this code"):
        store.connect(path, old)
    with closing(connect(path)) as db:
        with pytest.raises(store.Conflict, match="read_registered"):
            prescriptions.restore(db, previous, "合成の理由", expected_version=3, actor=ids["actor"])
        assert _ledger(db) == before
        restored = prescriptions.restore(db, ids["voided"], "合成の理由", expected_version=2, actor=ids["actor"])
        assert restored["version"] == 3 and not (ADDED_SINCE_0047 & restored.keys())
        assert sources.registered(db, [BOOK], patient_id=pid)[0][BOOK]["shown"]["prescription_id"] == ids["voided"]


def test_partial_copy_fails_the_entire_migration_and_can_be_retried(tmp_path):
    path = tmp_path / "homecare.db"
    with closing(store.connect(path, _old_modules(tmp_path))) as db:
        origin.seed_0047(db)
        ledger_before = _ledger(db)
        before = contract.schema_dump(db), _rows(db, "schema_migrations"), ledger_before
    core, pharmacy = REGISTRY.modules
    broken = through(pharmacy, "read_sources", tmp_path / "broken")
    sql = max(broken.migrations.iterdir())
    # Simulate one silently missing binding. The migration's own reconciliation must detect it.
    statement = "INSERT INTO pharmacy_read_prescriptions("
    sql.write_text(sql.read_text(encoding="utf-8").replace(statement, """
CREATE TEMP TRIGGER skip_one BEFORE INSERT ON pharmacy_read_prescriptions WHEN NEW.prescription_id=1
BEGIN SELECT RAISE(IGNORE); END;
""" + statement), encoding="utf-8")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        store.connect(path, [core, broken])
    with closing(store.connect_readonly(path)) as db:
        assert (contract.schema_dump(db), _rows(db, "schema_migrations"), _ledger(db)) == before
    with closing(connect(path)) as db:
        assert len(_rows(db, "pharmacy_read_prescriptions")) == 2
        assert _ledger(db) == ledger_before


def _values(pid):
    return {"patient_id": pid, "issued_on": origin.ISSUED, "lines": [line("合成薬A錠５ｍｇ", days=7)]}


def _paper(key, legacy=None):
    held = {"read_key": key, "dispensed_on": None, "terms": {}, "source_kind": "rx", "source_version": "11",
            "source_issued_on": origin.ISSUED}
    if legacy is not None:
        held.update(read_key_version=2, legacy_read_key=legacy)
    return held


def _create(db, actor, pid, held):
    values = _values(pid)
    digest = prescriptions.draft(db, values, read=held)["digest"]
    with store.transaction(db):
        rx = prescriptions.create_tx(db, values, actor=actor, read=held, expected_digest=digest)
        dispensing.from_registration_tx(db, rx, actor)
        return rx


@pytest.mark.parametrize("upgraded", [False, True])
def test_old_and_new_comparison_is_symmetric_including_restore(tmp_path, upgraded):
    path = tmp_path / "homecare.db"
    if upgraded:
        with closing(store.connect(path, _old_modules(tmp_path))) as db:
            ids = origin.seed_0047(db)
            actor, pid, old_id = ids["actor"], ids["patient"], ids["active"]
    with closing(connect(path)) as db:
        if not upgraded:
            actor, pid = staff_and_patient(db)
            old_id = _create(db, actor, pid, {"read_key": PAPER, "dispensed_on": None, "terms": {}})["prescription_id"]
        other = patient(db, actor)["patient_id"]
        held = _paper("a" * 64, PAPER)
        review = {"patient_id": pid, "shown": None, "legacy_only": True}
        assert sources.registered(db, [held["read_key"]], patient_id=pid,
                                  legacy_keys={held["read_key"]: PAPER}) == ({held["read_key"]: review}, set())
        effective, released = sources.registered(db, [held["read_key"]], patient_id=other,
                                                 legacy_keys={held["read_key"]: PAPER})
        assert effective == {held["read_key"]: {"patient_id": None, "shown": None}} and not released
        with pytest.raises(store.Conflict, match="^read_registered$"):
            _create(db, actor, other, held)
        prescriptions.void(db, old_id, "entry_error", "", expected_version=1, actor=actor)
        new = _create(db, actor, other, held)
        assert sources.registered(db, [PAPER], patient_id=other) == ({PAPER: dict(review, patient_id=other)}, set())
        assert sources.registered(db, [PAPER], patient_id=pid) == ({PAPER: {"patient_id": None, "shown": None}}, set())
        with pytest.raises(store.Conflict, match="^read_registered$"):
            prescriptions.restore(db, old_id, "合成の理由", expected_version=2, actor=actor)
        with pytest.raises(store.Conflict, match="^read_registered$"):
            _create(db, actor, pid, _paper(PAPER))
        # Different new keys can have an identical legacy projection. Only the primary key is unique.
        assert sources.registered(db, ["b" * 64], patient_id=other, legacy_keys={"b" * 64: PAPER}) == ({}, set())
        prescriptions.void(db, new["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
        prescriptions.restore(db, old_id, "合成の理由", expected_version=2, actor=actor)
        with pytest.raises(store.Conflict, match="^read_registered$"):
            prescriptions.restore(db, new["prescription_id"], "合成の理由", expected_version=2, actor=actor)
        assert db.execute("SELECT read_key FROM pharmacy_prescriptions WHERE prescription_id=?", (old_id,)).fetchone()[0] == PAPER
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("restore", [False, True])
def test_two_writers_cannot_acquire_one_read_even_across_patients(tmp_path, restore):
    path = tmp_path / "homecare.db"
    held = _paper("a" * 64, PAPER)
    with closing(connect(path)) as db:
        actor, first = staff_and_patient(db)
        second = patient(db, actor)["patient_id"]
        if restore:
            prior = _create(db, actor, first, _paper(PAPER))
            prescriptions.void(db, prior["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
        before = len(_rows(db, "pharmacy_dispensing_orders"))
    barrier = Barrier(2, timeout=10)

    def compete(pid):
        with closing(connect(path)) as db:
            barrier.wait()
            try:
                if pid == first and restore:
                    prescriptions.restore(db, prior["prescription_id"], "合成の理由", expected_version=2, actor=actor)
                else:
                    _create(db, actor, pid, held)
            except store.Conflict as exc:
                return str(exc)
            return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete, (first, second))) == ["read_registered", "saved"]
    with closing(connect(path)) as db:
        winner, = [row for row in _rows(db, "pharmacy_prescriptions") if row["voided_at"] is None]
        source, = [row for row in _rows(db, "pharmacy_read_sources") if row["released_at"] is None]
        assert (winner["patient_id"], winner["read_key"]) == (source["patient_id"], source["read_key"])
        assert len(_rows(db, "pharmacy_dispensing_orders")) == before + int(not restore or winner["patient_id"] == second)
        assert len(_rows(db, "pharmacy_read_prescriptions")) == len(_rows(db, "pharmacy_dispensing_orders"))
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_verified_origin_is_bound_to_review_and_only_public_fields_are_replayed(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, pid = staff_and_patient(db)
        held, values = _paper("a" * 64, PAPER), _values(pid)
        for name in (*READ_ONLY_ADDITIONS, "read_key", "read_source_id", "dispensed_on"):
            with pytest.raises(InvalidFields):
                prescriptions.draft(db, {**values, name: None}, read=held)
        # 同じ日へ訂正しても、紙の 51 が違えば同じ確認として扱わない。
        corrected = {**values, "issued_on": "2026-12-15"}
        first = prescriptions.draft(db, corrected, read=held)
        other = prescriptions.draft(db, corrected, read={**held, "source_issued_on": "2026-12-16"})
        assert first["issued_on_basis"] == other["issued_on_basis"] == "corrected"
        assert first["digest"] != other["digest"]
        digest = prescriptions.draft(db, values, read=held)["digest"]
        with pytest.raises(InvalidFields) as refused, store.transaction(db):
            prescriptions.create_tx(db, values, actor=actor, read=_paper("a" * 64, "b" * 64), expected_digest=digest)
        assert refused.value.fields == ["expected_digest"]
        body = {"values": values, "expected_digest": digest, "request_key": f"{int(time.time() * 1000)}-synthetic_request"}

        def save(data):
            record = prescriptions.create_tx(db, data["values"], actor=actor, read=held,
                                              expected_digest=data["expected_digest"])
            dispensing.from_registration_tx(db, record, actor)
            return {"record": record}

        def once():
            return requests.once(db, "pharmacy/prescription.create", body, save, staff_id=actor, registry=REGISTRY)

        first = once()
        record = first["record"]
        rid = record["prescription_id"]
        assert record["read_source_kind"] == "rx" and record["read_source_version"] == "11"
        assert record["dispensed_on"] is None and record["issued_on_basis"] == "rx_51"
        assert prescriptions.for_ids(db, [rid])[rid] == record
        edited = prescriptions.update(db, rid, {"note": "合成の訂正"}, actor=actor, expected_version=1)
        assert edited["read_source_kind"] == "rx" and edited["read_source_version"] == "11"
        assert edited["issued_on_basis"] == "rx_51"
        assert dispensing.content_digest(edited) == dispensing.content_digest(record)
        prescriptions.void(db, rid, "entry_error", "", expected_version=2, actor=actor)
        restored = prescriptions.restore(db, rid, "合成の理由", expected_version=3, actor=actor)
        assert restored["version"] == 4 and once() == first
        assert len(_rows(db, "pharmacy_dispensing_orders")) == 1
        source, = _rows(db, "pharmacy_read_sources")
        assert source["read_key_version"] == 2 and source["legacy_read_key"] == PAPER and source["version"] == 3
        encoded = json.dumps([first, edited, restored, _rows(db, "write_requests"), _rows(db, "audit_events")])
        assert all(secret not in encoded for secret in (*PRIVATE, PAPER, held["read_key"]))
        # The inquiry reader must filter an older audit snapshot even when the key is already in it.
        old = {**record, "version": 5, **dict.fromkeys(PRIVATE, PAPER), "reason": "合成", "extra_internal": True}
        store.audit(db, actor, "pharmacy.prescription.update", rid, None, old)
        item = {"prescription_id": rid, "patient_id": pid, "sent_at": 1, "target_wrong_patient": False,
                "sent_prescription_version": 5, "target_current_version": 5}
        assert inquiries._sent_prescription(db, item) == {**record, "version": 5}


def test_failure_after_acquisition_or_audit_leaves_nothing_and_is_not_a_duplicate(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, pid = staff_and_patient(db)
        before = _ledger(db)
        for table in ("pharmacy_read_prescriptions", "pharmacy_dispensing_orders"):
            db.execute(f"CREATE TEMP TRIGGER stop_write BEFORE INSERT ON {table} "
                       "BEGIN SELECT RAISE(ABORT,'synthetic_failure'); END")
            with pytest.raises(sqlite3.IntegrityError, match="synthetic_failure"):
                _create(db, actor, pid, _paper(PAPER))
            assert not _rows(db, "pharmacy_read_sources") and not _rows(db, "pharmacy_read_prescriptions")
            assert _ledger(db) == before
            db.execute("DROP TRIGGER stop_write")
        assert _create(db, actor, pid, _paper(PAPER))["version"] == 1


def test_an_unknown_legacy_date_basis_stays_unknown_until_the_date_is_corrected(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, pid = staff_and_patient(db)
        old = _create(db, actor, pid, {"read_key": PAPER, "dispensed_on": None, "terms": {}})
        rid = old["prescription_id"]
        edited = prescriptions.update(db, rid, {"note": "合成"}, actor=actor, expected_version=1)
        assert "issued_on_basis" not in old and "issued_on_basis" not in edited
        fixed = prescriptions.update(db, rid, {"issued_on": "2026-12-16"}, actor=actor, expected_version=2)
        assert fixed["issued_on_basis"] == "corrected" and "read_source_kind" not in fixed


def test_origin_constraints_cover_edition_date_key_and_patient_binding(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, pid = staff_and_patient(db)
        other = patient(db, actor)["patient_id"]
        held = {"terms": {}, "source_kind": "techo", "source_version": "08",
                "dispensed_on": origin.DISPENSED, "read_key": BOOK}
        assert sources.source_fields({"source_kind": "techo", "source_version": "08", "read_key": BOOK}) == {
            "read_source_kind": "techo", "read_source_version": "08", "read_key": BOOK,
            "read_key_version": None, "legacy_read_key": None}
        record = _create(db, actor, pid, held)
        assert record["dispensed_on"] == origin.DISPENSED and record["issued_on"] == origin.ISSUED
        assert record["issued_on_basis"] == "manual"
        assert record["read_source_kind"] == "techo" and record["read_source_version"] == "08"
        for extra in ({"read_source_kind": "other", "read_source_version": "08"},
                      {"read_source_kind": "rx", "read_source_version": "08"}, {"read_source_version": "11"},
                      {"read_source_kind": "techo", "read_source_version": "08"},
                      {"issued_on_basis": "rx_51"}, {"issued_on_basis": "same_as_dispensed"},
                      {"issued_on_basis": "unknown"}, {"legacy_read_key": PAPER}, {"read_key_version": 2},
                      {"read_source_kind": "rx", "read_source_version": "11", "read_key_version": 2,
                       "legacy_read_key": "Z" * 64}):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                old_row(db, "pharmacy_prescriptions", patient_id=pid, issued_on=origin.ISSUED,
                        entry_method="read", read_key=PAPER, **extra)
        for table in ("pharmacy_prescriptions", "pharmacy_read_sources"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable_read_source"):
                db.execute(f"UPDATE {table} SET patient_id=?", (other,))
        for sql in ("UPDATE pharmacy_read_prescriptions SET read_source_id=2", "DELETE FROM pharmacy_read_prescriptions"):
            with pytest.raises(sqlite3.IntegrityError, match="append_only"):
                db.execute(sql)
        with pytest.raises(sqlite3.IntegrityError, match="read_source_mismatch"), store.transaction(db):
            rid = old_row(db, "pharmacy_prescriptions", patient_id=pid, issued_on=origin.ISSUED,
                          entry_method="read", read_key=PAPER)
            sid = old_row(db, "pharmacy_read_sources", patient_id=other, read_key=PAPER)
            db.execute("INSERT INTO pharmacy_read_prescriptions VALUES(?,?)", (rid, sid))
        assert len(_rows(db, "pharmacy_read_sources")) == len(_rows(db, "pharmacy_read_prescriptions")) == 1
