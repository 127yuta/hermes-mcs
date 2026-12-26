"""巡回・訪問・監査記録と、保存時に返す重複警告の整合性。すべて合成データ。"""
from contextlib import closing
import sqlite3
from unittest.mock import patch

import pytest

import homecare_api
import homecare_facilities as facilities
import homecare_rounds as rounds
import homecare_schedule as schedule
import homecare_store
import homecare_visits as visits
from homecare_testkit import REGISTRY, first_staff, patient


DAY = "2030-01-02"
KIND = "pharmacy.home_visit"


def _plan(db):
    actor = first_staff(db)["staff_id"]
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=actor)["facility_id"]
    ids = []
    for name in ("合成一", "合成二"):
        pid = patient(db, actor, name=name)["patient_id"]
        facilities.start_residency(db, {"patient_id": pid, "facility_id": facility, "started_on": DAY}, actor=actor)
        ids.append(pid)
    return {"facility_id": facility, "round_date": DAY, "staff_id": actor, "kind": KIND,
            "start_time": "10:00", "patient_ids": ids}


@pytest.mark.parametrize("op, keyed", [
    ("round.create", False), ("round.create", True), ("round.update", False), ("round.add", False),
])
@pytest.mark.parametrize("warning", ["homecare_schedule.event_warnings", "homecare_rounds.other_visits"])
def test_failed_round_warning_rolls_back_visits_audit_and_request_before_retry(db, op, keyed, warning):
    values = _plan(db)
    actor = values["staff_id"]
    first, second = values["patient_ids"]
    visits.create(db, REGISTRY, {"patient_id": second, "visit_date": DAY, "kind": KIND}, actor=actor)
    schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.leave", "event_date": DAY,
                                   "all_day": True, "title": "合成休暇"}, actor=actor)
    body = {"actor": actor, "values": values}
    if keyed:
        body["request_key"] = "synthetic-round-warning-retry"
    if op != "round.create":
        initial = dict(values, start_time="09:00") if op == "round.update" else dict(values, patient_ids=[first])
        old = rounds.create(db, REGISTRY, initial, actor=actor)
        body.update(id=old["round_id"], expected_version=old["version"],
                    values={"start_time": "10:00"} if op == "round.update" else {"patient_id": second})

    def save():
        return homecare_api.write(db, op, body, registry=REGISTRY, allowed=None)

    def state():
        return {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in ("visit_rounds", "visits", "audit_events", "write_requests")}

    before = state()
    with patch(warning, side_effect=sqlite3.OperationalError("synthetic warning failure")):
        with pytest.raises(sqlite3.OperationalError, match="synthetic warning failure"):
            save()
    assert not db.in_transaction
    assert state() == before

    answer = save()
    assert [(w["code"], w.get("patient_id")) for w in answer["warnings"]] == [
        ("staff_unavailable", None), ("patient_has_visit", second)]
    if keyed:
        assert save() == answer
    after = state()
    parent, = after["visit_rounds"]
    assert parent["version"] == answer["record"]["version"] == (1 if op == "round.create" else 2)
    assert [(v["patient_id"], v["start_time"]) for v in after["visits"] if v["round_id"] == parent["round_id"]] == [
        (first, "10:00"), (second, "10:00")]
    assert len(after["audit_events"]) - len(before["audit_events"]) == (2 if op == "round.add" else 3)
    assert len(after["write_requests"]) == int(keyed)


def test_round_warnings_exclude_a_resident_added_by_a_later_writer(db, tmp_path):
    values = _plan(db)
    actor = values["staff_id"]
    first, late = values["patient_ids"]
    visits.create(db, REGISTRY, {"patient_id": late, "visit_date": DAY, "kind": KIND}, actor=actor)
    created = rounds.create(db, REGISTRY, dict(values, patient_ids=[first]), actor=actor)
    other_visits = rounds.other_visits
    with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as writer:
        writer.execute("PRAGMA busy_timeout=0")

        def add(record):
            return rounds.add(writer, REGISTRY, record["round_id"], {"patient_id": late},
                              expected_version=record["version"], actor=actor)

        def competing_add(conn, record):
            with pytest.raises(sqlite3.OperationalError) as busy:
                add(record)
            assert busy.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
            return other_visits(conn, record)

        body = {"actor": actor, "id": created["round_id"], "expected_version": created["version"],
                "values": {"start_time": "11:00"}}
        with patch.object(rounds, "other_visits", side_effect=competing_add) as check:
            answer = homecare_api.write(db, "round.update", body, registry=REGISTRY, allowed=None)
        check.assert_called_once()
        assert answer["warnings"] == []
        added = add(answer["record"])
    assert added["version"] == answer["record"]["version"] + 1
    assert [w["patient_id"] for w in other_visits(db, added)] == [late]


def test_direct_round_writes_return_only_the_record_without_reading_warnings(db):
    values = _plan(db)
    actor = values["staff_id"]
    first, late = values["patient_ids"]
    with patch.object(schedule, "event_warnings") as staff, patch.object(rounds, "other_visits") as others:
        created = rounds.create(db, REGISTRY, dict(values, patient_ids=[first]), actor=actor)
        updated = rounds.update(db, REGISTRY, created["round_id"], {"note": "合成変更"},
                                expected_version=created["version"], actor=actor)
        added = rounds.add(db, REGISTRY, updated["round_id"], {"patient_id": late},
                           expected_version=updated["version"], actor=actor)
    staff.assert_not_called()
    others.assert_not_called()
    assert created["visits"][0]["patient_id"] == first
    assert updated["note"] == "合成変更"
    assert added["added"]["patient_id"] == late
    assert all("record" not in row and "warnings" not in row for row in (created, updated, added))


def test_invalid_round_input_is_rejected_before_waiting_for_a_writer(db, tmp_path):
    actor = first_staff(db)["staff_id"]
    db.execute("PRAGMA busy_timeout=0")

    def rejected(op, **fields):
        body = {"actor": actor, "id": 1, "expected_version": 1, **fields}
        with pytest.raises(ValueError) as error:
            homecare_api.write(db, op, body, registry=REGISTRY, allowed=None)
        return homecare_api.error_body(error.value)

    with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as writer:
        with homecare_store.transaction(writer):
            for op in ("round.create", "round.update", "round.add"):
                assert rejected(op, values=None) == {"error": "invalid_fields", "fields": ["values"]}
            for op in ("round.update", "round.add"):
                assert rejected(op, id=0, values={}) == {"error": "bad_request"}
            assert rejected("round.add", values={"patient_id": 0}) == {"error": "invalid_fields", "fields": ["patient_id"]}
