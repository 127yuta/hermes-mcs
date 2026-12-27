"""合成の手帳を読み取った処方の再送。登録と工程を一度だけ確定し、成功時の応答を取り直す。"""
import sqlite3
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_links
import homecare_records as records
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, patient, staff
import homecare_write_requests as requests
import pharmacy_prescriptions as prescriptions
import pharmacy_read_mappings as mappings
import pharmacy_read_session as session
import pharmacy_sources as sources
from techo_testkit import encode, example
from test_pharmacy_read_register import READ_USAGE, TWICE, count, desk as desk, key, reviewed, scoped, write
from test_pharmacy_read_session import Clock

CREATE = "prescription.create"
SAMPLE = {"origin": "blank", "mode": "", "seconds": 37, "keys": 6}
TABLES = ("pharmacy_read_sources", "pharmacy_read_prescriptions", "pharmacy_rx_sources", "pharmacy_prescriptions",
          "pharmacy_prescription_lines", "pharmacy_read_usage_mappings", "pharmacy_dispensing_orders",
          "pharmacy_dispensing_events", "pharmacy_rx_entry_stats", "audit_events", "write_requests")


@pytest.fixture
def counter(desk):
    # 撮影から期間の確定まで同じ薬剤師。開始日は手帳の調剤日とは別に入力する。
    return {**desk, "clerk": desk["pharmacist"]}


def _request(counter, send=write):
    draft, = send(counter, "prescription.scan", {"patient_id": counter["patient"],
                                                "symbols": [(encode(example()), None)]})["drafts"]
    values, read = reviewed(counter, draft)
    values["lines"][0]["started_on"] = "2024-12-02"
    body = {"values": values, "read": read, "use_dispensed_on": True}
    checked = send(counter, "prescription.preview", body)
    version = records.get(counter["db"], "patient", counter["patient"])["version"]
    return {**body, "request_key": key(), "expected_digest": checked["digest"], "expected_patient_version": version,
            "confirm_periods": True, "entry_stats": SAMPLE.copy()}


def _effects(counter):
    return {table: count(counter, table) for table in TABLES}


def _check_once(counter, body, saved):
    db, actor = counter["db"], counter["pharmacist"]
    record = saved["record"]
    assert record["entry_method"] == "read" and record["version"] == 2
    assert record["period_confirmed_by"] == actor and record["period_confirmed_at"] is not None
    assert record["lines"][0]["started_on"] == "2024-12-02"
    assert count(counter) == count(counter, "pharmacy_read_prescriptions") == count(counter, "pharmacy_read_sources") == 1
    assert mappings.applicable(db, [READ_USAGE])[READ_USAGE]["code"] == TWICE
    for kind in (mappings.KIND_SAVE, "pharmacy.prescription.create", "pharmacy.prescription.confirm-periods"):
        assert db.execute("SELECT count(*) FROM audit_events WHERE kind=?", (kind,)).fetchone()[0] == 1
    order, = db.execute("SELECT prescription_id,step,status FROM pharmacy_dispensing_orders")
    event, = db.execute("SELECT actor_staff_id,step,action FROM pharmacy_dispensing_events")
    assert tuple(order) == (record["prescription_id"], "packaging", "open")
    assert tuple(event) == (actor, "input", "done")
    assert sorted(tuple(r) for r in db.execute("SELECT metric,amount,frequency FROM pharmacy_rx_entry_stats")) == [
        ("keys", SAMPLE["keys"], 1), ("seconds", SAMPLE["seconds"], 1)]
    receipt, = db.execute("SELECT request_key,op,answer_json FROM write_requests")
    assert tuple(receipt[:2]) == (body["request_key"], "pharmacy/" + CREATE)
    assert body["read"]["id"] not in receipt["answer_json"] and "entry_stats" not in receipt["answer_json"]
    assert body["read"]["id"] not in session.STORE._reads


def test_read_requires_dated_key_and_review_before_writing(counter):
    body = _request(counter)
    before = _effects(counter)
    for field, value in (("request_key", None), ("request_key", "a" * 36), ("expected_digest", None)):
        invalid = dict(body)
        if value is None:
            del invalid[field]
        else:
            invalid[field] = value
        with pytest.raises(InvalidFields) as error:
            write(counter, CREATE, invalid)
        assert error.value.fields == [field]
        assert _effects(counter) == before and body["read"]["id"] in session.STORE._reads
    _check_once(counter, body, write(counter, CREATE, body))


@pytest.mark.parametrize("stage", [
    "INSERT ON pharmacy_read_usage_mappings",
    "UPDATE OF period_confirmed_at ON pharmacy_prescriptions",
    "INSERT ON pharmacy_dispensing_events",
    "INSERT ON pharmacy_rx_entry_stats",
    "INSERT ON write_requests",
])
def test_failure_in_any_registration_step_leaves_the_same_draft_reviewable(counter, stage):
    db, body = counter["db"], _request(counter)
    before = _effects(counter)
    db.execute(f"CREATE TEMP TRIGGER interrupt AFTER {stage} BEGIN SELECT RAISE(ABORT,'synthetic_stop'); END")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic_stop"):
        write(counter, CREATE, body)
    db.execute("DROP TRIGGER interrupt")
    assert not db.in_transaction and _effects(counter) == before
    checked = write(counter, "prescription.preview", {k: body[k] for k in ("read", "values", "use_dispensed_on")})
    assert checked["digest"] == body["expected_digest"]
    saved = write(counter, CREATE, body)
    assert write(counter, CREATE, body) == saved
    _check_once(counter, body, saved)


def test_commit_survives_lost_reply_and_expiry_but_pruned_key_cannot_run_again(counter, monkeypatch):
    db = counter["db"]
    clock = Clock()
    clock.now = start = int(time.time())
    monkeypatch.setattr(requests, "time", SimpleNamespace(time=clock))
    monkeypatch.setattr(session.STORE, "_clock", clock)
    body = _request(counter)
    # 最大の時計の進みで受け付けたキーも、応答削除の直後には新規とみなせない。
    body["request_key"] = f"{(start + 300) * 1000}-syntheticretry001"
    with pytest.raises(InvalidFields) as error:
        write(counter, CREATE, {**body, "request_key": f"{(start + 301) * 1000}-syntheticretry002"})
    assert error.value.fields == ["request_key"]

    def disconnect(read_id):
        assert not db.in_transaction and read_id == body["read"]["id"]
        assert count(counter, "write_requests") == 1
        raise ConnectionError("synthetic_disconnect")

    with monkeypatch.context() as lost:
        lost.setattr(session, "consume", disconnect)
        with pytest.raises(ConnectionError, match="synthetic_disconnect"):
            write(counter, CREATE, body)
    assert body["read"]["id"] in session.STORE._reads
    changes = db.total_changes
    clock.now += 30 * 60
    with pytest.raises(ValueError) as expired:
        write(counter, "prescription.preview", {k: body[k] for k in ("read", "values", "use_dispensed_on")})
    assert homecare_api.error_body(expired.value) == {"error": "scan_expired"}
    assert body["read"]["id"] not in session.STORE._reads
    saved = write(counter, CREATE, body)
    assert write(counter, CREATE, {**body, "entry_stats": {**SAMPLE, "seconds": 99}}) == saved
    clock.now = start + 24 * 3600
    assert requests.prune(db) == 0 and write(counter, CREATE, body) == saved
    assert db.total_changes == changes
    _check_once(counter, body, saved)
    clock.now += 1
    assert requests.prune(db) == 1
    with pytest.raises(InvalidFields) as error:
        write(counter, CREATE, body)
    assert error.value.fields == ["request_key"]
    assert db.total_changes == changes + 1 and count(counter, "write_requests") == 0


def test_receipt_is_bound_to_the_reviewed_read_patient_and_operator(counter):
    db, body = counter["db"], _request(counter)
    actor = counter["pharmacist"]
    other = staff(db, actor, codes=("pharmacy.pharmacist",))["staff_id"]
    pid = patient(db, actor, name="合成 次郎", kana="ゴウセイ ジロウ")["patient_id"]
    saved = write(counter, CREATE, body)
    changes = db.total_changes
    for altered in ({"values": {**body["values"], "patient_id": pid}},
                    {"values": {**body["values"], "note": "合成の変更"}},
                    {"read": {**body["read"], "id": "anotherSyntheticRead0001"}},
                    {"read": {**body["read"], "selected_usage_rows": []}},
                    {"use_dispensed_on": False}, {"confirm_periods": False}, {"expected_digest": "0" * 64}):
        with pytest.raises(InvalidFields) as error:
            write(counter, CREATE, {**body, **altered})
        assert homecare_api.error_body(error.value) == {"error": "invalid_fields", "fields": ["request_key"]}
    with pytest.raises(InvalidFields) as error:
        write(counter, CREATE, body, member=other)
    assert error.value.fields == ["request_key"]
    with pytest.raises(ValueError, match="actor_required"):
        write(counter, CREATE, {**body, "actor": actor}, member=other)
    assert write(counter, CREATE, body) == saved and db.total_changes == changes
    db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (actor,))
    with pytest.raises(ValueError, match="pharmacist_required"):
        write(counter, CREATE, body)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    with pytest.raises(ValueError, match="actor_required"):
        write(counter, CREATE, body)


@pytest.mark.parametrize("restricted_at_save", [False, True])
def test_scoped_replay_rechecks_both_original_scope_and_current_patient_link(counter, restricted_at_save):
    db, pid, actor = counter["db"], counter["patient"], counter["pharmacist"]
    homecare_links.link(db, pid, 11, actor=actor)
    send = scoped if restricted_at_save else write
    body = _request(counter, send)
    saved = send(counter, CREATE, body)
    assert body["read"]["id"] not in session.STORE._reads
    assert send(counter, CREATE, body) == saved
    if restricted_at_save:
        assert not mappings.applicable(db, [READ_USAGE])
        homecare_links.unlink(db, pid, 11, actor=actor)
    # 事業所全体の応答は、患者単体が見えていても、範囲を狭めた起動には返さない。
    changes = db.total_changes
    with pytest.raises(ValueError, match="project_not_allowed"):
        scoped(counter, CREATE, body)
    assert db.total_changes == changes


@pytest.mark.parametrize("void", [False, True])
def test_replay_follows_merged_source_but_never_returns_a_changed_or_voided_prescription(counter, void):
    db, actor, body = counter["db"], counter["pharmacist"], _request(counter)
    saved = write(counter, CREATE, body)
    record = saved["record"]
    records.update(db, "patient", counter["patient"], {"phone": "111-1111-1111"}, actor=actor,
                   expected_version=body["expected_patient_version"], registry=REGISTRY)
    assert write(counter, CREATE, body) == saved
    with transaction(db):
        target = sources.link_or_create_tx(db, "合成別名医院", record["department"])
    sources.merge(db, record["source_id"], target, "合成の統合", expected_version=1, actor=actor)
    assert write(counter, CREATE, body) == {**saved, "effective_source_id": target}
    rid, version = record["prescription_id"], record["version"]
    if void:
        prescriptions.void(db, rid, "entry_error", "", expected_version=version, actor=actor)
    else:
        prescriptions.update(db, rid, {"note": "合成の訂正"}, expected_version=version, actor=actor)
    changes = db.total_changes
    with pytest.raises(Conflict, match="version_conflict") as error:
        write(counter, CREATE, body)
    assert homecare_api.error_body(error.value) == {"error": "version_conflict"}
    assert db.total_changes == changes and count(counter, "write_requests") == 1
