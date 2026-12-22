"""What a launch without a staff sign-in may write (#452). Synthetic temporary ledger only."""
from __future__ import annotations

import pytest

import homecare_api
import homecare_settings
import homecare_store
import homecare_testkit
from homecare_testkit import REGISTRY

NORMAL = {"staff_id": None, "resident": False, "auth_method": "none"}
LEVEL_KEY = "core.security.normal_mode_write_level"


@pytest.fixture
def world(tmp_path):
    db = homecare_testkit.connect(tmp_path / "homecare.db")
    pharmacist = homecare_testkit.first_staff(db)["staff_id"]
    pid = homecare_testkit.patient(db, pharmacist)["patient_id"]
    yield db, pharmacist, pid
    db.close()


def write(db, actor, op, body, context):
    return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=None,
                              actor_context=context)


def session(actor):
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


def level(db, actor, value):
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, actor, [{"key": LEVEL_KEY, "value": value, "expected_version": 0}],
                                    reason="合成の理由", admin=True, resident=True)


def visit(actor, pid, status):
    return {"values": {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                       "visit_date": "2026-11-20", "status": status}}


def test_a_done_clinical_visit_needs_a_session_to_create_change_or_cancel(world):
    db, actor, pid = world
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "visit.create", visit(actor, pid, "done"), NORMAL)
    assert db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 0
    write(db, actor, "visit.create", visit(actor, pid, "planned"), NORMAL)
    planned = dict(db.execute("SELECT visit_id, version FROM visits").fetchone())
    change = {"id": planned["visit_id"], "expected_version": planned["version"], "values": {"status": "done"}}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "visit.update", change, NORMAL)
    done = write(db, actor, "visit.update", change, session(actor))["record"]
    assert done["status"] == "done"
    for values in ({"note": "合成の追記"}, {"status": "cancelled"}):
        with pytest.raises(ValueError, match="^auth_required$"):
            write(db, actor, "visit.update",
                  {"id": done["visit_id"], "expected_version": done["version"], "values": values}, NORMAL)
    assert tuple(db.execute("SELECT status, version FROM visits").fetchone()) == ("done", done["version"])


def test_clinical_drafts_follow_the_setting_and_confirmation_never_does(world):
    db, actor, pid = world
    visit_id = write(db, actor, "visit.create", visit(actor, pid, "done"), session(actor))["record"]["visit_id"]
    record = {"values": {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成の確認"}}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "pharmacy/visit-record.create", record, NORMAL)
    level(db, actor, "clinical_draft")
    draft = write(db, actor, "pharmacy/visit-record.create", record, NORMAL)["record"]
    confirm = {"id": draft["record_id"], "expected_version": draft["version"]}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "pharmacy/visit-record.confirm", confirm, NORMAL)
    confirmed = write(db, actor, "pharmacy/visit-record.confirm", confirm, session(actor))["record"]
    assert confirmed["status"] == "confirmed"
    with pytest.raises(ValueError, match="^auth_required$"):  # correcting a confirmed record is a confirmation too
        write(db, actor, "pharmacy/visit-record.correct",
              {"id": confirmed["record_id"], "expected_version": confirmed["version"], "reason": "合成の理由",
               "values": {"patient_specific": "合成の書き換え"}}, NORMAL)


def test_read_only_stops_every_write_of_a_launch_without_a_session(world):
    db, actor, _pid = world
    level(db, actor, "read_only")
    body = {"values": {"name": "合成 太郎", "phone": "000-0000-0000"}}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "patient.create", body, NORMAL)
    write(db, actor, "patient.create", body, session(actor))
    assert db.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 2


def test_the_launch_level_never_reaches_confirmation_without_a_session(world):
    db, actor, _pid = world
    assert homecare_api.launch_level(db, REGISTRY, NORMAL) == "nonclinical_write"
    assert homecare_api.launch_level(db, REGISTRY, session(actor)) == "clinical_confirm"
    level(db, actor, "read_only")
    assert homecare_api.launch_level(db, REGISTRY, NORMAL) == "read_only"
