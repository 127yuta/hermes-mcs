"""代行表示は同じ患者・訪問・職員の有効な共有記録に限る。"""
from contextlib import contextmanager
import json
import sqlite3
from unittest.mock import patch

import homecare_api
import homecare_carryovers
import homecare_conditions
import homecare_records
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
import pharmacy_prescriptions
import pharmacy_visit_handoff
from rx_testkit import line
from wish_testkit import GoalWorld

DAY = "2026-12-21"


def _visit(db, actor, patient, at="10:00"):
    visit = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=patient, staff_id=actor, visit_date=DAY,
                                   kind="pharmacy.home_visit", start_time=at, planned_minutes=15), actor=actor)
    return dict(patient=patient, visit=visit["visit_id"], actor=actor, version=visit["version"], scope="all", handoff="1")


def _read(db, params, *, allowed=None, actor=None):
    ctx = dict(staff_id=actor or params["actor"], auth_method="session", resident=True)
    return homecare_api.read(db, "pharmacy/onsite-checks", params, registry=kit.REGISTRY, allowed=allowed, actor_context=ctx)


@contextmanager
def _denied():
    try:
        yield
    except (ValueError, Conflict):
        return
    raise AssertionError("担当や対象が異なるため閲覧できません")


def test_same_name_facility_identity_version_and_revocation(db):
    staff, patient = kit.staff_and_patient(db)
    other = kit.patient(db, staff, name="合成 患者", caution_note="別人の合成注意")["patient_id"]
    facility = kit.old_row(db, "facilities", name="合成ホーム")
    for pid, project in ((patient, 11), (other, 12)):
        kit.links.link(db, pid, project, actor=staff)
        db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES (?,?,'2026-01-01')",
                   (pid, facility))
    visit = _visit(db, staff, patient)
    later = _visit(db, staff, patient, "14:00")
    second = _visit(db, staff, other, "12:00")
    homecare_carryovers.add(db, visit["visit"], {"body": "午前からの持越し"}, actor=staff)
    assert _read(db, visit, allowed={11})["items"] == []
    assert _read(db, later, allowed={11})["items"][0]["order"] == "unknown"
    assert "別人の合成注意" not in str(_read(db, visit, allowed={11, 12}))
    with _denied():
        _read(db, {**visit, "visit": second["visit"]}, allowed={11, 12})
    deputy = kit.staff(db, staff, codes=("pharmacy.pharmacist",))["staff_id"]
    with _denied():
        _read(db, visit, actor=deputy)
    db.execute("UPDATE visits SET staff_id=?,version=version+1 WHERE visit_id=?", (deputy, visit["visit"]))
    with _denied():
        _read(db, visit)
    new = {**visit, "actor": deputy, "version": visit["version"] + 1}
    with _denied():
        _read(db, new, allowed={12})
    assert _read(db, new, allowed={11})["handoff"]["patient_id"] == patient
    db.execute("UPDATE visits SET staff_id=?,version=version+1 WHERE visit_id=?", (staff, visit["visit"]))
    with _denied():
        _read(db, new, allowed={11})
    with _denied():
        _read(db, visit)


def test_current_wishes_goals_and_problem_without_edit_history(db):
    world = GoalWorld(db)
    ident = world.goal()
    visit = _visit(db, world.actor, world.patient)
    assert "handoff" not in _read(db, {k: v for k, v in visit.items() if k != "handoff"})
    summary = _read(db, visit)["handoff"]
    assert [g["goal_id"] for g in summary["goals"]] == [ident]
    assert [wish["quote"] for wish in summary["wishes"]] == ["自分で服薬したい"]
    assert [p["problem_id"] for p in summary["problems"]["items"]] == [world.problem["problem_id"]]
    for hidden in ("合成の課題", "snapshot_json", "actor", "memo", "draft", "read_at", "private"):
        assert hidden not in json.dumps(summary, ensure_ascii=False)
    world.wish(None, world.wish_id, response="withdrawn")
    updated = _read(db, visit)["handoff"]
    assert updated["wishes"] == updated["goals"] == [] and updated["revision"] != summary["revision"]


def test_caution_time_does_not_advance_with_an_unrelated_edit_and_missing_support_is_not_empty(db):
    staff, patient = kit.staff_and_patient(db)
    visit = _visit(db, staff, patient)
    first = homecare_records.update(db, "patient", patient, {"caution_note": "合成の注意"}, expected_version=1,
                                    actor=staff, registry=kit.REGISTRY)
    homecare_conditions.create_allergy(db, patient, dict(kind="allergy", cause="合成食材", source="patient_family",
                                        confirmed_on="2020-01-01", note="合成の詳細メモ"), actor=staff)
    safety = _read(db, visit)["handoff"]
    assert safety["caution_at"] and safety["allergies"]["items"][0]["confirmed_on"] == "2020-01-01"
    assert "合成の詳細メモ" not in str(safety)
    homecare_records.update(db, "patient", patient, {"address": "合成の住所"}, expected_version=first["version"],
                            actor=staff, registry=kit.REGISTRY)
    with patch.object(pharmacy_visit_handoff.pharmacy_life_timeline, "compare", side_effect=sqlite3.OperationalError()):
        current = _read(db, visit)["handoff"]
    assert current["caution_at"] == safety["caution_at"]
    assert "support" in current["unavailable"] and "support" not in current


def test_handoff_uses_visit_day_for_both_wishes_and_goals_without_reviving_withdrawals(db):
    with patch.object(pharmacy_visit_handoff.pharmacy_wishes, "site_today", return_value=DAY):
        world = GoalWorld(db)
        visit = _visit(db, world.actor, world.patient)
        fact = world.hear("訪問当日の希望", starts_on=DAY, ends_on=DAY)
        world.wish_id = world.wish(fact, sharing="internal", purposes=["plan"])
        goal = world.goal()
    with patch.object(pharmacy_visit_handoff.pharmacy_wishes, "site_today", return_value="2026-12-20"):
        previous = world.wish(world.hear("前日までの希望", ends_on="2026-12-20"), sharing="internal",
                              purposes=["plan"])
        handoff = _read(db, visit)["handoff"]
        ids = {wish["wish_id"] for wish in handoff["wishes"]}
        assert world.wish_id in ids and previous not in ids
        assert [item["goal_id"] for item in handoff["goals"]] == [goal]
    with patch.object(pharmacy_visit_handoff.pharmacy_wishes, "site_today", return_value="2026-12-22"):
        assert _read(db, visit)["handoff"]["wishes"] == handoff["wishes"]
        world.wish(None, world.wish_id, response="withdrawn")
        after = _read(db, visit)["handoff"]
        assert world.wish_id not in {wish["wish_id"] for wish in after["wishes"]}
        assert not after["goals"] and after["revision"] != handoff["revision"]


def test_medication_timing_is_not_proof_of_carrying_or_use(db):
    staff, patient = kit.staff_and_patient(db)
    visit = _visit(db, staff, patient)
    pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": DAY, "lines": [
        line("合成錠", days=7, started_on=DAY, timings=["morning"])]}, actor=staff)
    item, = _read(db, visit)["handoff"]["support"]["items"]
    assert item["timing"] == "morning" and item["carried"] == item["used"] == 0 and item["needs_check"]
