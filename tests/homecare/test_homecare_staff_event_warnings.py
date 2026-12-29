"""職員予定の保存と訪問の重複警告を一緒に確定する。合成データのみ。"""
from contextlib import closing
import sqlite3
from unittest.mock import patch

import pytest

import homecare_api
import homecare_schedule as schedule
import homecare_store
import homecare_visits
from homecare_testkit import REGISTRY, first_staff, staff_and_patient


@pytest.mark.parametrize("op, keyed", [
    ("staff-event.create", False),
    ("staff-event.create", True),
    ("staff-event.update", False),
])
def test_warning_failure_rolls_back_staff_event_and_audit_before_retry(db, op, keyed):
    actor, patient = staff_and_patient(db)
    day = "2030-01-02"
    visit = homecare_visits.create(db, REGISTRY, {
        "staff_id": actor, "patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": day, "start_time": "10:00",
    }, actor=actor)
    values = {"staff_id": actor, "kind": "core.leave", "event_date": day, "all_day": True, "title": "合成予定"}
    body = {"actor": actor, "values": values}
    if keyed:
        body["request_key"] = "synthetic-staff-event-retry"
    if op == "staff-event.update":
        old = schedule.create(db, REGISTRY, dict(values, kind="core.other"), actor=actor)
        body.update(id=old["event_id"], expected_version=old["version"], values={"kind": "core.leave"})

    def save():
        return homecare_api.write(db, op, body, registry=REGISTRY, allowed=None)

    def audit():
        return [tuple(row) for row in db.execute(
            "SELECT kind,entity_id,actor_staff_id FROM audit_events WHERE kind GLOB 'staff_event.*' ORDER BY event_id")]

    events, history = schedule.events_for_day(db, day), audit()
    with patch.object(schedule, "event_conflicts", side_effect=sqlite3.OperationalError("synthetic warning failure")):
        with pytest.raises(sqlite3.OperationalError, match="synthetic warning failure"):
            save()
    assert not db.in_transaction
    assert schedule.events_for_day(db, day) == events
    assert audit() == history
    assert db.execute("SELECT count(*) FROM write_requests").fetchone()[0] == 0

    answer = save()
    record = answer["record"]
    assert record["version"] == (2 if op == "staff-event.update" else 1)
    assert [(w["code"], w["visit_id"]) for w in answer["warnings"]] == [("visit_overlap", visit["visit_id"])]
    if keyed:
        assert save() == answer
    assert schedule.events_for_day(db, day) == [record]
    assert audit() == history + [(op.replace("-", "_"), record["event_id"], actor)]
    assert db.execute("SELECT count(*) FROM write_requests").fetchone()[0] == int(keyed)


def test_invalid_staff_event_id_is_rejected_before_waiting_for_a_writer(db, tmp_path):
    body = {"actor": first_staff(db)["staff_id"], "id": 0, "expected_version": 1, "values": {"title": "合成変更"}}
    db.execute("PRAGMA busy_timeout=0")
    with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as writer:
        with homecare_store.transaction(writer), pytest.raises(ValueError, match="bad_request"):
            homecare_api.write(db, "staff-event.update", body, registry=REGISTRY, allowed=None)
