"""処方登録の再送で、同じ処方や服用期間の確定を重ねない。"""
from contextlib import closing
import time

import pytest

import drug_catalog
import homecare_api
import homecare_links
from homecare_records import InvalidFields
from homecare_store import Conflict
from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import homecare_write_requests as requests
import pharmacy_api
import pharmacy_drug_search
import pharmacy_prescriptions as rx
import pharmacy_sources as sources
from rx_testkit import line


def _key(now):
    return f"{int(now * 1000)}-aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})
    with closing(connect(tmp_path / "rx.db")) as db:
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor)["patient_id"]
        # 制限つき起動の書込みは範囲内の患者にだけ届く（#1206）。再送の試験対象は project 2 に結ぶ。
        homecare_links.link(db, pid, 2, actor=actor)
        body = {"actor": actor, "request_key": _key(time.time()), "confirm_periods": True,
                "values": {"patient_id": pid, "issued_on": "2026-12-14",
                           "lines": [line(days=7, started_on="2026-12-15")]}}
        yield db, body


def _post(db, body, *, scope=None, member=None):
    return homecare_api.write(db, "pharmacy/prescription.create", body, registry=REGISTRY, allowed=scope,
                              actor_context={"staff_id": member, "auth_method": "session"})


def _counts(db):
    return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                 for table in ("pharmacy_prescriptions", "audit_events", "write_requests"))


def test_lost_answer_replays_registration_and_confirmation_only_once(desk):
    db, body = desk
    actor = body["actor"]
    _, audits, _ = _counts(db)
    saved = _post(db, body, member=actor, scope={2})
    assert saved["record"]["period_confirmed_by"] == actor
    assert saved["record"]["version"] == 2
    order, = pharmacy_api.read(db, "dispensing.board", {})["items"]
    assert order["prescription_id"] == saved["record"]["prescription_id"] and order["step"] == "packaging"
    assert db.execute("SELECT actor_staff_id FROM pharmacy_dispensing_events").fetchone()[0] == actor
    assert _post(db, body, member=actor, scope={2, 3}) == saved
    assert _counts(db) == (1, audits + 4, 1)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _post(db, body, member=actor, scope={3})
    with pytest.raises(InvalidFields):
        _post(db, {**body, "values": {**body["values"], "note": "変更"}}, member=actor, scope={2})
    with pytest.raises(InvalidFields):
        _post(db, {**body, "confirm_periods": False}, member=actor, scope={2})
    assert _counts(db) == (1, audits + 4, 1)


def test_dispensing_failure_rolls_back_registration_and_receipt(desk, monkeypatch):
    db, body = desk
    before = _counts(db)

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(pharmacy_api.dispensing, "_append", fail)
    with pytest.raises(RuntimeError, match="synthetic"):
        _post(db, body, member=body["actor"])
    assert _counts(db) == before
    assert not db.execute("SELECT 1 FROM pharmacy_dispensing_orders").fetchone()


def test_replay_after_merge_reports_current_previous_do_source(desk):
    db, body = desk
    actor = body["actor"]
    values = dict(body["values"], institution="合成A医院", issued_on="2026-12-11")
    original = rx.create(db, values, actor=actor)
    target = rx.create(db, dict(values, institution="合成B医院", issued_on="2026-12-13"), actor=actor)
    body.update(values=dict(values, issued_on="2026-12-12", copied_from=original["prescription_id"],
                            prep_groups=[], mixes=[]),
                expected_source_version=original["version"], expected_previous_key=f"source:{original['source_id']}",
                expected_patient_version=1)
    saved = _post(db, body)
    assert saved["effective_source_id"] == original["source_id"]
    order, = pharmacy_api.read(db, "dispensing.board", {})["items"]
    assert order["prescription_id"] == saved["record"]["prescription_id"]
    sources.merge(db, original["source_id"], target["source_id"], "表記を確認", expected_version=1, actor=actor)
    counts = _counts(db)
    assert _post(db, body) == {**saved, "effective_source_id": target["source_id"]}
    assert _counts(db) == counts
    sources.unmerge(db, original["source_id"], "統合を解除", expected_version=2, actor=actor)
    counts = _counts(db)
    assert _post(db, body) == saved
    assert _counts(db) == counts


def test_caller_and_qualification_are_checked_again_on_replay(desk):
    db, body = desk
    actor = body["actor"]
    other = staff(db, actor, codes=("pharmacy.pharmacist",))["staff_id"]
    with pytest.raises(ValueError, match="actor_required"):
        _post(db, body, member=other)
    assert _counts(db)[0] == 0
    _post(db, body, member=actor)
    counts = _counts(db)
    with pytest.raises(InvalidFields):
        _post(db, {**body, "actor": other}, member=other)
    with pytest.raises(InvalidFields):
        _post(db, body)
    db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (actor,))
    with pytest.raises(ValueError, match="pharmacist_required"):
        _post(db, body, member=actor)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    with pytest.raises(ValueError, match="actor_required"):
        _post(db, body, member=actor)
    assert _counts(db) == counts


def test_dated_key_cannot_create_again_after_pruning(desk, monkeypatch):
    db, body = desk
    now = time.time()
    monkeypatch.setattr(requests.time, "time", lambda: now)
    for key in (None, "x" * 36, _key(now + 600), _key(now - requests.RETENTION_S)):
        with pytest.raises(InvalidFields):
            _post(db, {**body, "request_key": key})
    fast = {**body, "request_key": _key(now + 120)}
    saved = _post(db, fast)
    monkeypatch.setattr(requests.time, "time", lambda: now + requests.RETENTION_S - 1)
    assert _post(db, fast) == saved
    monkeypatch.setattr(requests.time, "time", lambda: now + requests.RETENTION_S + 1)
    assert requests.prune(db) == 1
    with pytest.raises(InvalidFields):
        _post(db, fast)
    prescriptions, _, receipts = _counts(db)
    assert (prescriptions, receipts) == (1, 0)


@pytest.mark.parametrize("void", [False, True])
def test_changed_or_voided_record_is_not_replayed(desk, void):
    db, body = desk
    record = _post(db, body)["record"]
    rid, actor = record["prescription_id"], body["actor"]
    if void:
        rx.void(db, rid, "entry_error", "", expected_version=2, actor=actor)
    else:
        rx.update(db, rid, {"note": "訂正"}, expected_version=2, actor=actor)
    counts = _counts(db)
    with pytest.raises(Conflict, match="version_conflict"):
        _post(db, body)
    assert _counts(db) == counts


def test_refusal_rolls_back_and_unkeyed_calls_keep_the_original_contract(desk):
    db, body = desk
    before = _counts(db)
    with pytest.raises(InvalidFields) as failure:
        _post(db, {**body, "values": {**body["values"], "lines": [line(days=7)]}})
    assert homecare_api.error_body(failure.value)["request_key_unused"] is True
    assert _counts(db) == before
    saved = _post(db, body)
    assert pharmacy_api.write(db, "prescription.create", body, actor=body["actor"], registry=REGISTRY) == saved
    plain = {"values": body["values"], "actor": body["actor"]}
    assert _post(db, plain)["record"]["period_confirmed_at"] is None
    prescriptions, _, receipts = _counts(db)
    assert (prescriptions, receipts) == (2, 1)
