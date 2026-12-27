"""Facility rounds, their route stop and the facility ledger edits, all with synthetic residents only."""
import pytest

import homecare_api
import homecare_availability as availability
import homecare_catalog
import homecare_facilities
import homecare_records as records
import homecare_rounds
import homecare_store
import homecare_visits
import pharmacy_episodes as episodes
from homecare_testkit import confirm_place, day_route, reach

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = "2026-11-24"
KIND = "pharmacy.home_visit"


def _write(db, op, body, actor):
    return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=None, mcs_patients=list)


def _read(db, path, params):
    return homecare_api.read(db, path, params, registry=REGISTRY, mcs_patients=list)


def _staff(db, name="合成 薬剤師", qualifications=("pharmacy.pharmacist",), actor=None):
    return records.create(db, "staff", {"name": name, "qualifications": list(qualifications)}, actor=actor,
                          registry=REGISTRY)["staff_id"]


def _patient(db, actor, name, **extra):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000", **extra}, actor=actor,
                          registry=REGISTRY)["patient_id"]


def _facility(db, actor, units=("北棟",), **values):
    facility = _write(db, "facility.create", {"values": {"name": "見本ホーム", **values}}, actor)["record"]["facility_id"]
    made = [_write(db, "facility-unit.create", {"values": {"facility_id": facility, "name": name}}, actor)["record"]["unit_id"]
            for name in units]
    return facility, made


def _residents(db, actor, facility, unit, count, prefix="合成 入居", **extra):
    ids = []
    for n in range(1, count + 1):
        patient = _patient(db, actor, f"{prefix}{n}", **extra)
        _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility, "unit_id": unit,
                                                  "started_on": "2026-01-01", "round_order": n}}, actor)
        ids.append(patient)
    return ids


def _round(db, actor, facility, unit, **values):
    base = {"facility_id": facility, "unit_id": unit, "round_date": DAY, "kind": KIND}
    return _write(db, "round.create", {"values": {**base, **values}}, actor)


def test_morning_reads_before_visit_purposes_migration(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 1)
    made = _round(db, actor, facility, unit, start_time="10:00")["record"]
    db.execute("ALTER TABLE visits DROP COLUMN purposes")
    db.execute("PRAGMA query_only=ON")
    daily, = homecare_visits.for_day(db, DAY)
    member, = homecare_rounds._members(db, [made["round_id"]])
    assert daily["visit_id"] == member["visit_id"]
    assert daily["purposes"] == member["purposes"] == []


def test_reviewed_residents_are_compared_when_creating_and_when_adding(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    one, two = _residents(db, actor, facility, unit, 2)
    params = {"facility": str(facility), "unit": str(unit), "date": DAY}
    values = {"facility_id": facility, "unit_id": unit, "round_date": DAY, "kind": KIND, "patient_ids": [one]}
    reviewed = _read(db, "round-candidates", params)
    _write(db, "absence.start", {"values": {"patient_id": one, "kind": "hospital", "started_on": DAY}}, actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "round.create", {"values": values, "expected_candidates": reviewed["digest"]}, actor)
    assert db.execute("SELECT count(*) FROM visit_rounds").fetchone()[0] == 0
    now = _read(db, "round-candidates", params)
    saved = _write(db, "round.create", {"values": values, "expected_candidates": now["digest"]}, actor)["record"]
    assert saved["absent"][0]["patient_id"] == one
    assert [visit["purposes"] for visit in saved["visits"]] == [[]]
    add = {"id": saved["round_id"], "values": {"patient_id": two}, "expected_version": saved["version"]}
    _write(db, "unit.update", {"id": unit, "values": {"name": "別の棟名"}}, actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "round.add", {**add, "expected_candidates": now["digest"]}, actor)
    latest = _read(db, "round-candidates", params)
    _write(db, "round.add", {**add, "expected_candidates": latest["digest"]}, actor)
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 2


def test_a_round_without_staff_is_refused_on_completion_until_an_edit_names_the_staff(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, start_time="10:00")["record"]
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "round.complete", {"id": made["round_id"], "expected_version": 1}, actor)
    assert raised.value.fields == ["staff_id"]
    assert homecare_api.error_body(raised.value) == {"error": "invalid_fields", "fields": ["staff_id"]}
    with pytest.raises(records.InvalidFields):
        _write(db, "round.complete", {"id": made["round_id"]}, actor)  # the version shown is required
    updated = _write(db, "round.update", {"id": made["round_id"], "expected_version": 1,
                                          "values": {"staff_id": actor, "start_time": "11:30", "note": "合成メモ"}},
                     actor)
    assert updated["record"]["staff_id"] == actor and updated["record"]["version"] == 2 and updated["warnings"] == []
    children = db.execute("SELECT staff_id,start_time FROM visits WHERE round_id=?", (made["round_id"],)).fetchall()
    assert [tuple(row) for row in children] == [(actor, "11:30"), (actor, "11:30")]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "round.complete", {"id": made["round_id"], "expected_version": 1}, actor)
    done = _write(db, "round.complete", {"id": made["round_id"], "expected_version": 2}, actor)["record"]
    assert done["status"] == "done"
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'visit_round.%' ORDER BY event_id")]
    assert kinds == ["visit_round.create", "visit_round.update", "visit_round.done"]
    with pytest.raises(ValueError, match="round_not_planned"):
        _write(db, "round.update", {"id": made["round_id"], "expected_version": 3, "values": {"note": "x"}}, actor)


def test_an_unqualified_completion_is_refused_for_the_whole_round_and_names_the_resident(db):
    actor = _staff(db)
    clerk = _staff(db, "合成 事務", ("core.clerk",), actor=actor)
    facility, (unit,) = _facility(db, actor)
    first, second = _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor)["record"]
    _write(db, "round.update", {"id": made["round_id"], "expected_version": 1, "values": {"staff_id": clerk}}, actor)
    with pytest.raises(ValueError, match="visit_not_qualified") as raised:
        _write(db, "round.complete", {"id": made["round_id"], "expected_version": 2}, actor)
    assert homecare_api.error_body(raised.value) == {"error": "visit_not_qualified",
                                                     "fields": [f"patient:{first}", f"patient:{second}"]}
    assert db.execute("SELECT count(*) FROM visits WHERE status='done'").fetchone()[0] == 0  # nothing half done
    assert db.execute("SELECT status FROM visit_rounds").fetchone()[0] == "planned"
    assert first != second


def test_residents_are_chosen_per_unit_and_day_and_absences_are_reported(db):
    actor = _staff(db)
    facility, (north, south) = _facility(db, actor, units=("北棟", "南棟"))
    north_ids = _residents(db, actor, facility, north, 2, prefix="合成 北")
    south_ids = _residents(db, actor, facility, south, 1, prefix="合成 南")
    _write(db, "absence.start", {"values": {"patient_id": north_ids[1], "kind": "hospital", "started_on": DAY}}, actor)
    listed = _read(db, "round-candidates", {"facility": str(facility), "unit": str(north), "date": DAY})["items"]
    assert [(row["patient_id"], row["absence_kind"]) for row in listed] == [(north_ids[0], None), (north_ids[1], "hospital")]
    assert [row["absence_kind"] for row in _read(db, "round-candidates", {"facility": str(facility), "unit": str(north),
                                                                           "date": "2026-11-23"})["items"]] == [None, None]
    everyone = _read(db, "round-candidates", {"facility": str(facility), "unit": "", "date": DAY})["items"]
    assert {row["patient_id"] for row in everyone} == {*north_ids, *south_ids}
    with pytest.raises(records.InvalidFields) as raised:
        _round(db, actor, facility, north, patient_ids=[north_ids[0], south_ids[0]])
    assert raised.value.fields == [f"patient:{south_ids[0]}", "patient_ids"]
    default = _round(db, actor, facility, north, start_time="10:00")["record"]
    assert [row["patient_id"] for row in default["visits"]] == [north_ids[0]]
    assert default["skipped"] == [{"patient_id": north_ids[1], "name": "合成 北2", "absence_kind": "hospital",
                                   "patient_status": "active"}]
    assert default["absent"] == []
    chosen = _round(db, actor, facility, north, start_time="14:00", patient_ids=north_ids)["record"]
    assert len(chosen["visits"]) == 2 and chosen["skipped"] == []
    assert chosen["absent"] == [{"patient_id": north_ids[1], "name": "合成 北2", "absence_kind": "hospital",
                                 "patient_status": "active"}]
    day = _read(db, "rounds", {"date": DAY})["items"]
    assert [visit["absence_kind"] for visit in day[1]["visits"]] == [None, "hospital"]


def test_a_default_round_leaves_out_residents_whose_service_is_not_active(db):
    """A resident whose patient status is ended or suspended is left out by default and named like an absent one."""
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    active, ended, paused = _residents(db, actor, facility, unit, 3)
    db.execute("UPDATE patients SET status='ended' WHERE patient_id=?", (ended,))
    db.execute("UPDATE patients SET status='suspended' WHERE patient_id=?", (paused,))
    db.commit()
    listed = _read(db, "round-candidates", {"facility": str(facility), "unit": str(unit), "date": DAY})["items"]
    assert [row["patient_status"] for row in listed] == ["active", "ended", "suspended"]
    made = _round(db, actor, facility, unit, start_time="10:00")["record"]
    assert [row["patient_id"] for row in made["visits"]] == [active]
    assert made["skipped"] == [
        {"patient_id": ended, "name": "合成 入居2", "absence_kind": None, "patient_status": "ended"},
        {"patient_id": paused, "name": "合成 入居3", "absence_kind": None, "patient_status": "suspended"}]
    chosen = _round(db, actor, facility, unit, start_time="14:00", patient_ids=[active, ended])["record"]
    assert [row["patient_id"] for row in chosen["visits"]] == [active, ended] and chosen["skipped"] == []


def test_a_repeated_round_is_refused_and_overlapping_days_are_warned(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    first, _second = _residents(db, actor, facility, unit, 2)
    _write(db, "staff-event.create", {"values": {"staff_id": actor, "kind": "core.meeting", "event_date": DAY,
                                                 "start_time": "09:30", "end_time": "11:00", "title": "合成会議"}}, actor)
    _write(db, "visit.create", {"values": {"patient_id": first, "kind": KIND, "visit_date": DAY}}, actor)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="10:00")
    codes = sorted((row["code"], row.get("patient_id")) for row in made["warnings"])
    assert codes == [("patient_has_visit", first), ("staff_unavailable", None)]
    with pytest.raises(homecare_store.Conflict, match="round_already_planned"):
        _round(db, actor, facility, unit, staff_id=actor, start_time="10:00")
    assert db.execute("SELECT count(*) FROM visit_rounds").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM visits WHERE round_id IS NOT NULL").fetchone()[0] == 2
    assert homecare_api.error_body(homecare_store.Conflict("round_already_planned")) == {"error": "round_already_planned"}
    # An edit cannot move a round onto the start time of another planned round of the same place and day.
    later = _round(db, actor, facility, unit, staff_id=actor, start_time="14:00")["record"]
    with pytest.raises(homecare_store.Conflict, match="round_already_planned"):
        _write(db, "round.update", {"id": later["round_id"], "expected_version": later["version"],
                                    "values": {"start_time": "10:00"}}, actor)
    assert db.execute("SELECT start_time FROM visit_rounds WHERE round_id=?", (later["round_id"],)).fetchone()[0] == "14:00"


def test_a_moved_child_leaves_the_round_and_an_all_cancelled_round_cannot_be_completed(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor)["record"]
    moved, other = made["visits"]
    after = _write(db, "visit.update", {"id": moved["visit_id"], "expected_version": 1,
                                        "values": {"visit_date": "2026-11-30"}}, actor)["record"]
    assert after["round_id"] is None
    # The round lost a visit, so a card still showing the old version is refused.
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "round.complete", {"id": made["round_id"], "expected_version": 1}, actor)
    _write(db, "visit.update", {"id": other["visit_id"], "expected_version": 1, "values": {"status": "cancelled"}}, actor)
    with pytest.raises(ValueError, match="round_has_no_visits"):
        _write(db, "round.complete", {"id": made["round_id"], "expected_version": 2}, actor)
    assert db.execute("SELECT status FROM visits WHERE visit_id=?", (moved["visit_id"],)).fetchone()[0] == "planned"
    # A planned round with no live visit does not block a new round for the same place, day and time.
    again = _round(db, actor, facility, unit, staff_id=actor)["record"]
    assert again["round_id"] != made["round_id"]
    cancelled = _write(db, "round.cancel", {"id": made["round_id"], "expected_version": 2}, actor)["record"]
    assert cancelled["status"] == "cancelled"
    assert db.execute("SELECT status FROM visits WHERE visit_id=?", (other["visit_id"],)).fetchone()[0] == "cancelled"


def test_round_review_refuses_changes_to_individual_visits_and_absences(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    first, second = _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor)["record"]

    def review():
        row = _read(db, "rounds", {"date": DAY})["items"][0]
        return {"id": row["round_id"], "expected_version": row["version"], "expected_digest": row["visits_digest"]}

    old = review()
    changed = next(v for v in made["visits"] if v["patient_id"] == second)
    _write(db, "visit.update", {"id": changed["visit_id"], "expected_version": changed["version"],
                                "values": {"status": "cancelled"}}, actor)
    for op, values in (("round.complete", {}), ("round.cancel", {}), ("round.update", {"start_time": "11:30"})):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            _write(db, op, {**old, "values": values}, actor)
    current = review()
    assert current["expected_version"] == old["expected_version"]
    assert current["expected_digest"] != old["expected_digest"]
    _write(db, "absence.start", {"values": {"patient_id": first, "kind": "hospital", "started_on": DAY}}, actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "round.complete", current, actor)
    _write(db, "round.complete", review(), actor)
    assert {row["patient_id"]: row["status"] for row in _read(db, "rounds", {"date": DAY})["items"][0]["visits"]} == {
        first: "done", second: "cancelled"}


def test_daily_warning_counts_each_active_round_once_even_when_detaching_its_last_member(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 2)
    with homecare_store.transaction(db):
        availability.set_tx(db, actor, {**availability.DEFAULTS, "daily_target": 1},
                            expected_version=0, actor=actor)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="09:00")["record"]
    first, last = made["visits"]

    def warning_counts(answer):
        return [w["count"] for w in answer["warnings"] if w["code"] == "over_daily_target"]

    assert warning_counts(_read(db, "visit-move-preview", {"id": first["visit_id"]})) == []
    for visit, time in ((first, "10:00"), (last, "11:00")):
        # The first leaves a populated round. The last leaves just two standalone visits.
        preview = _read(db, "visit-move-preview", {"id": visit["visit_id"], "start_time": time})
        saved = _write(db, "visit.update", {"id": visit["visit_id"], "values": {"start_time": time},
                                            "expected_warning_token": preview["warning_token"],
                                            "expected_version": visit["version"]}, actor)
        assert warning_counts(preview) == warning_counts(saved) == [2]


def test_a_child_whose_staff_or_time_no_longer_matches_leaves_the_round(db):
    actor = _staff(db)
    clerk = _staff(db, "合成 事務", ("core.clerk",), actor=actor)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 1)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="10:00")["record"]
    child = made["visits"][0]
    changed = _write(db, "visit.update", {"id": child["visit_id"], "expected_version": 1,
                                          "values": {"staff_id": clerk}}, actor)["record"]
    assert changed["round_id"] is None
    assert db.execute("SELECT version FROM visit_rounds WHERE round_id=?", (made["round_id"],)).fetchone()[0] == 2

    again = _round(db, actor, facility, unit, staff_id=actor, start_time="11:00")["record"]
    child = again["visits"][0]
    changed = _write(db, "visit.update", {"id": child["visit_id"], "expected_version": 1,
                                          "values": {"start_time": "11:30"}}, actor)["record"]
    assert changed["round_id"] is None
    assert db.execute("SELECT version FROM visit_rounds WHERE round_id=?", (again["round_id"],)).fetchone()[0] == 2


def test_returning_an_overnight_visit_to_planned_checks_the_current_round(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="23:30")["record"]
    first, second = made["visits"]

    def change(child, **values):
        return _write(db, "visit.update", {"id": child["visit_id"], "expected_version": child["version"],
                                            "values": values}, actor)["record"]

    def preview(child):
        return _read(db, "visit-move-preview", {"id": child["visit_id"], "as_planned": "1"})

    done = change(first, status="done", actual_start_time="23:40", actual_end_time="00:25", actual_end_next_day=True)
    previous = preview(done)
    assert not previous["leaves_round"]
    _write(db, "round.update", {"id": made["round_id"], "expected_version": 1, "values": {"start_time": "14:00"}}, actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "visit.update", {"id": done["visit_id"], "expected_version": done["version"],
                                    "expected_leaves_round": previous["leaves_round"], "values": {"status": "planned"}}, actor)
    next_plan = preview(done)
    assert next_plan["leaves_round"]
    restored = _write(db, "visit.update", {"id": done["visit_id"], "expected_version": done["version"],
                                          "expected_warning_token": next_plan["warning_token"],
                                          "expected_leaves_round": True, "values": {"status": "planned"}}, actor)["record"]
    assert restored["round_id"] is None and restored["start_time"] == "23:30"
    assert restored["actual_end_time"] is None and restored["actual_end_next_day"] is None
    current, = _read(db, "rounds", {"date": DAY})["items"]
    assert current["version"] == 3 and [row["visit_id"] for row in current["visits"]] == [second["visit_id"]]
    _write(db, "round.complete", {"id": current["round_id"], "expected_version": current["version"],
                                  "expected_digest": current["visits_digest"]}, actor)
    completed, = _read(db, "rounds", {"date": DAY})["items"][0]["visits"]
    assert completed["status"] == "done" and preview(completed)["leaves_round"]
    assert change(completed, status="planned")["round_id"] is None


@pytest.mark.parametrize("start_time", ["10:00", None])
def test_absence_cannot_reactivate_a_round_over_its_replacement(db, start_time):
    actor = _staff(db)
    other = _staff(db, "合成 別担当", actor=actor)
    facility, (unit,) = _facility(db, actor)
    patient, second = _residents(db, actor, facility, unit, 2)
    old = _round(db, actor, facility, unit, staff_id=actor, start_time=start_time, patient_ids=[patient])["record"]
    period = {"patient_id": patient, "kind": "hospital", "started_on": DAY, "ended_on": DAY}
    absence = _write(db, "absence.start", {"values": period}, actor)["record"]["absence_id"]
    digest = _read(db, "absence-visits", {"absence": absence})["digest"]
    batch, = _write(db, "absence.cancel-visits", {"id": absence, "expected_digest": digest}, actor)["record"]["batch_ids"]
    before = _read(db, "visit-batch", {"id": batch, "plan": "1"})
    assert not before["items"][0].get("leaves_round")
    new = _round(db, actor, facility, unit, staff_id=other, start_time=start_time, patient_ids=[second])["record"]
    with pytest.raises(homecare_store.Conflict, match="round_already_planned"):
        _write(db, "round.add", {"id": old["round_id"], "expected_version": old["version"],
                                 "values": {"patient_id": second}}, actor)
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        _write(db, "visit-batch.revert", {"id": batch, "expected_digest": before["digest"]}, actor)
    reviewed = _read(db, "visit-batch", {"id": batch, "plan": "1"})
    assert reviewed["items"][0]["leaves_round"]
    restored, = _write(db, "visit-batch.revert", {"id": batch, "expected_digest": reviewed["digest"]},
                       actor)["record"]["reverted"]
    assert restored["round_id"] is None and restored["staff_id"] == actor and restored["patient_id"] == patient
    live = db.execute("SELECT round_id,patient_id,staff_id FROM visits WHERE round_id IS NOT NULL AND status='planned'")
    assert [tuple(row) for row in live] == [(new["round_id"], second, other)]


def test_restoring_an_absence_reviews_the_new_round_assignment_before_detaching(db):
    actor = _staff(db)
    other = _staff(db, "合成 別担当", actor=actor)
    facility, (unit,) = _facility(db, actor)
    patient, = _residents(db, actor, facility, unit, 1)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="10:00")["record"]
    absence = _write(db, "absence.start", {"values": {"patient_id": patient, "kind": "hospital", "started_on": DAY}},
                     actor)["record"]["absence_id"]
    digest = _read(db, "absence-visits", {"absence": absence})["digest"]
    batch, = _write(db, "absence.cancel-visits", {"id": absence, "expected_digest": digest}, actor)["record"]["batch_ids"]
    previous = _read(db, "visit-batch", {"id": batch, "plan": "1"})
    assert not previous["items"][0].get("leaves_round")
    _write(db, "round.update", {"id": made["round_id"], "expected_version": 1, "values": {"staff_id": other}}, actor)
    reviewed = _read(db, "visit-batch", {"id": batch, "plan": "1"})
    assert reviewed["items"][0]["leaves_round"]
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        _write(db, "visit-batch.revert", {"id": batch, "expected_digest": previous["digest"]}, actor)
    result = _write(db, "visit-batch.revert", {"id": batch, "expected_digest": reviewed["digest"]}, actor)
    restored, = result["record"]["reverted"]
    assert restored["round_id"] is None and restored["staff_id"] == actor and restored["status"] == "planned"


def test_completion_refuses_a_legacy_planned_member_with_a_different_appointment(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="14:00")["record"]
    old = made["visits"][1]
    db.execute("UPDATE visits SET start_time='23:30' WHERE visit_id=?", (old["visit_id"],))
    db.commit()
    card, = _read(db, "rounds", {"date": DAY})["items"]
    with pytest.raises(records.InvalidFields) as error:
        _write(db, "round.complete", {"id": card["round_id"], "expected_version": card["version"],
                                      "expected_digest": card["visits_digest"]}, actor)
    assert error.value.fields == [f"patient:{old['patient_id']}", "round_id"]
    assert _read(db, "rounds", {"date": DAY})["items"] == [card]
    # Explicitly aligning the planned members permits completion.
    fixed = _write(db, "round.update", {"id": card["round_id"], "expected_version": card["version"],
                                        "values": {"start_time": "14:00"}}, actor)["record"]
    _write(db, "round.complete", {"id": fixed["round_id"], "expected_version": fixed["version"]}, actor)
    assert all(row["status"] == "done" and row["start_time"] == "14:00" for row in _read(db, "visits", {"date": DAY})["items"])


def test_a_late_resident_joins_a_planned_round(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    first, = _residents(db, actor, facility, unit, 1)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="10:00")["record"]
    late, = _residents(db, actor, facility, unit, 1, prefix="合成 追加")
    outside = _patient(db, actor, "合成 個人宅")
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "round.add", {"id": made["round_id"], "expected_version": 1, "values": {"patient_id": outside}}, actor)
    assert raised.value.fields == [f"patient:{outside}", "patient_id"]
    with pytest.raises(records.InvalidFields):
        _write(db, "round.add", {"id": made["round_id"], "expected_version": 1, "values": {"patient_id": first}}, actor)
    added = _write(db, "round.add", {"id": made["round_id"], "expected_version": 1, "values": {"patient_id": late}}, actor)
    assert added["record"]["version"] == 2 and added["record"]["absent"] == []
    visit = added["record"]["added"]
    assert (visit["patient_id"], visit["round_id"], visit["staff_id"], visit["start_time"], visit["kind"]) == (
        late, made["round_id"], actor, "10:00", KIND)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "round.add", {"id": made["round_id"], "expected_version": 1, "values": {"patient_id": late}}, actor)


def test_added_member_follows_the_remaining_kind_and_mixed_rounds_require_a_choice(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    first, second, late, extra, last = _residents(db, actor, facility, unit, 5)
    made = _round(db, actor, facility, unit, patient_ids=[first, second])["record"]
    _write(db, "visit.update", {"id": made["visits"][0]["visit_id"], "expected_version": 1,
                                "values": {"kind": "pharmacy.delivery", "status": "cancelled"}}, actor)

    def current():
        row, = _read(db, "rounds", {"date": DAY})["items"]
        return row

    def add(patient, **values):
        row = current()
        return _write(db, "round.add", {"id": row["round_id"], "expected_version": row["version"],
                                         "expected_digest": row["visits_digest"],
                                         "values": {"patient_id": patient, **values}}, actor)["record"]["added"]

    assert current()["suggested_kind"] == KIND
    assert add(late)["kind"] == KIND
    assert add(extra, kind="pharmacy.delivery")["kind"] == "pharmacy.delivery"
    before = current()
    assert before["suggested_kind"] is None
    with pytest.raises(records.InvalidFields) as error:
        add(last)
    assert error.value.fields == ["kind"]
    assert current() == before
    assert add(last, kind=KIND)["kind"] == KIND


def test_empty_round_accepts_an_explicit_kind_after_its_only_visit_moves(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    first, late = _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, start_time="10:00", patient_ids=[first])["record"]
    _write(db, "visit.update", {"id": made["visits"][0]["visit_id"], "expected_version": 1,
                                "values": {"start_time": "11:00"}}, actor)
    row, = _read(db, "rounds", {"date": DAY})["items"]
    assert row["visits"] == [] and row["suggested_kind"] is None
    added = _write(db, "round.add", {"id": row["round_id"], "expected_version": row["version"],
                                     "expected_digest": row["visits_digest"],
                                     "values": {"patient_id": late, "kind": KIND}}, actor)["record"]["added"]
    assert added["kind"] == KIND and added["start_time"] == "10:00" and added["round_id"] == row["round_id"]


def test_unit_and_facility_end_wait_for_residents_and_residency_end_checks_its_version(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    resident, = _residents(db, actor, facility, unit, 1)
    renamed = _write(db, "unit.update", {"id": unit, "values": {"name": "東棟", "sort_order": 2}}, actor)["record"]
    assert (renamed["name"], renamed["sort_order"], renamed["active"]) == ("東棟", 2, 1)
    with pytest.raises(homecare_store.Conflict, match="unit_in_use"):
        _write(db, "unit.update", {"id": unit, "values": {"active": 0}}, actor)
    version = _read(db, "facilities", {})["items"][0]["version"]
    with pytest.raises(homecare_store.Conflict, match="facility_in_use"):
        _write(db, "facility.update", {"id": facility, "expected_version": version, "values": {"active": 0}}, actor)
    stay = _read(db, "facilities", {})["items"][0]["residencies"][0]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2026-01-31",
                                     "expected_version": stay["version"] + 1}, actor)
    _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2026-01-31",
                                 "expected_version": stay["version"]}, actor)
    assert _write(db, "unit.update", {"id": unit, "values": {"active": 0}}, actor)["record"]["active"] == 0
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "residency.start", {"values": {"patient_id": resident, "facility_id": facility, "unit_id": unit,
                                                  "started_on": "2026-02-01"}}, actor)
    assert raised.value.fields == ["unit_id"]
    ended = _write(db, "facility.update", {"id": facility, "expected_version": version, "values": {"active": 0}}, actor)
    assert ended["record"]["active"] == 0
    with pytest.raises(records.InvalidFields) as raised:
        _round(db, actor, facility, None)
    assert raised.value.fields == ["facility_id"]
    kinds = {row[0] for row in db.execute("SELECT kind FROM audit_events")}
    assert {"facility_unit.update", "facility.update", "residency.end"} <= kinds


def test_the_facility_list_counts_absent_residents_and_carries_birth_dates(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    twins = [_patient(db, actor, "合成 花子", birth_date=born) for born in ("1940-01-02", "1942-03-04")]
    for patient in twins:
        _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility, "unit_id": unit,
                                                  "started_on": "2026-01-01"}}, actor)
    _write(db, "absence.start", {"values": {"patient_id": twins[0], "kind": "overnight", "started_on": "2026-01-02"}},
           actor)
    listed = homecare_facilities.list_facilities(db, today="2026-06-01")[0]
    assert (listed["residents"], listed["absent"]) == (2, 1)
    assert sorted(row["birth_date"] for row in listed["residencies"]) == ["1940-01-02", "1942-03-04"]
    assert {row["absence_kind"] for row in listed["residencies"]} == {"overnight", None}


@pytest.mark.parametrize("change", ["moved", "boundary", "departed", "other_unit"])
def test_round_checks_actual_stay_before_showing_rooms_completing_and_routing(db, change):
    actor = _staff(db)
    facility, (unit, other_unit) = _facility(db, actor, units=("北棟", "南棟"), address="合成市9-9")
    patient, = _residents(db, actor, facility, unit, 1, address="合成市2-2")
    made = _round(db, actor, facility, unit, staff_id=actor)["record"]
    before, = _read(db, "rounds", {"date": DAY})["items"]
    target = {"id": made["round_id"], "expected_version": made["version"]}
    stay = before["visits"][0]["residency_id"]
    if change == "other_unit":
        _write(db, "residency.update", {"id": stay, "expected_version": 1,
                                        "values": {"unit_id": other_unit, "room_label": "502"}}, actor)
    else:
        _write(db, "residency.end", {"id": stay, "expected_version": 1, "ended_on": "2026-11-23"}, actor)
        if change != "departed":
            destination, _ = _facility(db, actor, address="合成市8-8")
            _write(db, "residency.start", {"values": {"facility_id": destination, "patient_id": patient,
                                                      "started_on": DAY, "room_label": "502"}}, actor)
            if change == "boundary":  # Imported stays may share the last day of the previous stay.
                db.execute("UPDATE patient_residencies SET ended_on=? WHERE residency_id=?", (DAY, stay))
                db.commit()
    current, = _read(db, "rounds", {"date": DAY})["items"]
    member, = current["visits"]
    assert member["residency_mismatch"] and member["room_label"] is None and member["round_order"] is None
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "round.complete", {**target, "expected_digest": before["visits_digest"]}, actor)
    for check in ({}, {"expected_digest": current["visits_digest"]}):
        with pytest.raises(records.InvalidFields) as error:
            _write(db, "round.complete", target | check, actor)
        assert "residency_mismatch" in error.value.fields and f"patient:{patient}" in error.value.fields
    plan = day_route(db, actor, DAY)
    assert plan["invalid_round_visits"] == [member["visit_id"]] and plan["choices"] == [] == plan["stops"]
    assert _read(db, "rounds", {"date": DAY})["items"] == [current]
    _write(db, "round.cancel", {**target, "expected_digest": current["visits_digest"]}, actor)


def test_facility_wide_round_requires_review_after_room_or_unit_change(db):
    actor = _staff(db)
    facility, (one, two) = _facility(db, actor, units=("北棟", "南棟"))
    _residents(db, actor, facility, one, 1)
    made = _round(db, actor, facility, None, staff_id=actor)["record"]
    target = {"id": made["round_id"], "expected_version": made["version"]}
    current, = _read(db, "rounds", {"date": DAY})["items"]
    for version, edit in enumerate(({"room_label": "303"}, {"unit_id": two}), 1):
        _write(db, "residency.update", {"id": current["visits"][0]["residency_id"],
                                        "expected_version": version, "values": edit}, actor)
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            _write(db, "round.complete", {**target, "expected_digest": current["visits_digest"]}, actor)
        current, = _read(db, "rounds", {"date": DAY})["items"]
        assert not current["visits"][0]["residency_mismatch"] and current["visits"][0]["room_label"] == "303"
    _write(db, "round.complete", {**target, "expected_digest": current["visits_digest"]}, actor)


@pytest.mark.parametrize("status", ["planned", "done"])
def test_restored_visit_cannot_rejoin_a_round_with_a_replacement(db, status):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    patient, = _residents(db, actor, facility, unit, 1)
    made = _round(db, actor, facility, unit, staff_id=actor)["record"]
    old = made["visits"][0]["visit_id"]
    _write(db, "visit.update", {"id": old, "expected_version": 1, "values": {"status": "cancelled"}}, actor)
    preview = {"id": old, "as_planned": "1"}
    assert not _read(db, "visit-move-preview", preview)["leaves_round"]
    added = _write(db, "round.add", {"id": made["round_id"], "expected_version": 1,
                                     "values": {"patient_id": patient}}, actor)["record"]["added"]
    restore = {"id": old, "expected_version": 2, "values": {"status": status}}
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "visit.update", {**restore, "expected_leaves_round": False}, actor)
    assert _read(db, "visit-move-preview", preview)["leaves_round"]
    restored = _write(db, "visit.update", {**restore, "expected_leaves_round": True}, actor)["record"]
    assert restored["round_id"] is None and restored["status"] == status
    current, = _read(db, "rounds", {"date": DAY})["items"]
    assert [v["visit_id"] for v in current["visits"]] == [added["visit_id"]]
    _write(db, "round.complete", {"id": made["round_id"], "expected_version": current["version"]}, actor)
    assert db.execute("SELECT status FROM visits WHERE visit_id=?", (old,)).fetchone()[0] == status


def test_duplicate_in_legacy_round_prevents_completion_and_only_valid_members_are_routed(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor, address="合成市9-9")
    patient, other = _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor)["record"]
    first, second = made["visits"]
    _write(db, "visit.update", {"id": first["visit_id"], "expected_version": 1,
                               "values": {"status": "cancelled"}}, actor)
    extra = _write(db, "round.add", {"id": made["round_id"], "expected_version": 1,
                                     "values": {"patient_id": patient}}, actor)["record"]["added"]
    db.execute("UPDATE visits SET status='planned' WHERE visit_id=?", (first["visit_id"],))
    db.commit()
    card, = _read(db, "rounds", {"date": DAY})["items"]
    dup = {first["visit_id"], extra["visit_id"]}
    assert {v["visit_id"] for v in card["visits"] if v["duplicate_patient"]} == dup
    with pytest.raises(records.InvalidFields) as error:
        _write(db, "round.complete", {"id": made["round_id"], "expected_version": card["version"]}, actor)
    assert error.value.fields == ["duplicate_patient", f"patient:{patient}"]
    assert _read(db, "rounds", {"date": DAY})["items"] == [card]
    confirm_place(db, actor, f"f-{facility}", DAY)
    plan = day_route(db, actor, DAY)
    assert set(plan["invalid_round_visits"]) == dup
    stop, = plan["choices"]
    assert stop["visit_ids"] == [second["visit_id"]] and second["patient_id"] == other


def _homes(db, actor, count):
    homes = [_patient(db, actor, f"合成 自宅{n}", address=f"合成町{n}") for n in range(count)]
    for patient in homes:
        _write(db, "visit.create", {"values": {"patient_id": patient, "kind": KIND, "visit_date": DAY,
                                               "staff_id": actor}}, actor)
        confirm_place(db, actor, f"p-{patient}", DAY)
    return homes


def test_a_round_of_41_residents_is_one_stop_under_the_cap(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor, address="合成市9-9")
    _residents(db, actor, facility, unit, 41)
    _round(db, actor, facility, unit, staff_id=actor)
    confirm_place(db, actor, f"f-{facility}", DAY)
    stop, = day_route(db, actor, DAY)["choices"]
    assert stop["visits"] == 41 and stop["patient_id"] is None and stop["patient_name"] == "見本ホーム"
    _homes(db, actor, 39)
    assert len(day_route(db, actor, DAY)["choices"]) == 40
    _homes(db, actor, 1)
    with pytest.raises(ValueError, match="too_many_stops"):
        day_route(db, actor, DAY)


def test_a_facility_without_address_is_never_placed_at_a_residents_home(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    resident, = _residents(db, actor, facility, unit, 1, address="合成市5-5")
    confirm_place(db, actor, f"p-{resident}", "2025-12-31")  # confirmed while the resident still lived at home
    made = _round(db, actor, facility, unit, staff_id=actor)["record"]
    result = day_route(db, actor, DAY)
    assert result["choices"] == [] and result["unlocated"] == [row["visit_id"] for row in made["visits"]]
    assert [row["reason"] for row in result["excluded"]] == ["missing_address"]


def test_two_rounds_at_one_facility_are_two_stops_at_one_confirmed_place(db):
    actor = _staff(db)
    facility, (north, south) = _facility(db, actor, units=("北棟", "南棟"), address="合成市9-9")
    _residents(db, actor, facility, north, 2, prefix="合成 北")
    _residents(db, actor, facility, south, 2, prefix="合成 南")
    _round(db, actor, facility, north, staff_id=actor, start_time="10:00")
    _round(db, actor, facility, south, staff_id=actor, start_time="14:00")
    confirm_place(db, actor, f"f-{facility}", DAY)
    stops = day_route(db, actor, DAY)["choices"]
    assert [(stop["start_time"], stop["visits"], stop["key"]) for stop in stops] == [
        ("10:00", 2, f"f-{facility}"), ("14:00", 2, f"f-{facility}")]


def test_twelve_residents_and_five_homes_are_six_stops_and_a_single_resident_visit_uses_the_facility(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor, address="合成市9-9")
    residents = _residents(db, actor, facility, unit, 12, address="合成市の居室")
    _round(db, actor, facility, unit, staff_id=actor, start_time="13:00")
    confirm_place(db, actor, f"f-{facility}", DAY)
    _homes(db, actor, 5)
    assert len(day_route(db, actor, DAY)["choices"]) == 6
    alone = _write(db, "visit.create", {"values": {"patient_id": residents[0], "kind": KIND, "visit_date": DAY,
                                                   "staff_id": actor}}, actor)["record"]
    result = day_route(db, actor, DAY)
    assert len(result["choices"]) == 7 and result["unlocated"] == []
    stop, = (stop for stop in result["choices"] if stop["visit_ids"] == [alone["visit_id"]])
    assert stop["key"] == f"f-{facility}"  # the resident's own visit goes to the facility's place


def test_the_day_list_reads_every_round_at_once(db):
    import homecare_absences
    import homecare_rounds
    actor = _staff(db)
    facility, units = _facility(db, actor, units=("北棟", "南棟", "東棟"))
    residents = {unit: _residents(db, actor, facility, unit, 2, prefix=f"合成 入居{unit}-") for unit in units}
    statements = []
    db.set_trace_callback(statements.append)
    counts = []
    for unit in units:
        _round(db, actor, facility, unit, start_time="10:00")
        statements.clear()
        homecare_rounds.for_day(db, DAY)
        counts.append(len(statements))
    db.set_trace_callback(None)
    # The rounds, their visits and the absences: three reads however many rounds the day has.
    assert counts == [3, 3, 3]
    homecare_absences.create(db, {"patient_id": residents[units[1]][0], "kind": "hospital", "started_on": DAY},
                             actor=actor)
    by_unit = {row["unit_id"]: row for row in homecare_rounds.for_day(db, DAY)}
    assert [[visit["patient_id"] for visit in by_unit[unit]["visits"]] for unit in units] == [
        residents[unit] for unit in units]
    assert [visit["absence_kind"] for visit in by_unit[units[1]]["visits"]] == ["hospital", None]
    for row in by_unit.values():
        members = set(residents[row["unit_id"]])
        children = homecare_rounds._children(db, homecare_rounds.round_row(db, row["round_id"]), None, patients=members)
        assert homecare_rounds._review_digest(db, DAY, children) == row["visits_digest"]


def test_the_day_list_reads_absences_without_one_variable_per_resident(db):
    """その日の回診の入居者がどれだけ多くても、不在の照会は SQLite の変数上限に当たらない。"""
    import sqlite3

    import homecare_absences
    import homecare_rounds
    actor = _staff(db)
    facility, units = _facility(db, actor, units=("北棟", "南棟", "東棟"))
    residents = {unit: _residents(db, actor, facility, unit, 2, prefix=f"合成 入居{unit}-") for unit in units}
    for unit in units:
        _round(db, actor, facility, unit, start_time="10:00")
    homecare_absences.create(db, {"patient_id": residents[units[1]][0], "kind": "hospital", "started_on": DAY},
                             actor=actor)
    # Six residents would need eight variables in one IN list; the day and the resident set need three.
    db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 4)
    limited = {row["unit_id"]: row for row in homecare_rounds.for_day(db, DAY)}
    db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 32766)
    assert [visit["absence_kind"] for visit in limited[units[1]]["visits"]] == ["hospital", None]
    assert all(visit["absence_kind"] is None for unit in (units[0], units[2]) for visit in limited[unit]["visits"])
    assert {unit: row["visits_digest"] for unit, row in limited.items()} == {
        row["unit_id"]: row["visits_digest"] for row in homecare_rounds.for_day(db, DAY)}


def test_a_round_with_a_visit_under_way_is_neither_moved_nor_cancelled(db):
    actor = _staff(db)
    other = _staff(db, "合成 別の薬剤師", actor=actor)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="10:00")["record"]
    first, second = (visit["visit_id"] for visit in made["visits"])
    target = {"id": made["round_id"], "expected_version": 1}
    run = reach(db, actor, first, "departed")
    before = [homecare_visits.visit(db, vid) for vid in (first, second)]
    for op, values in (("round.update", {"start_time": "11:00"}), ("round.update", {"staff_id": other}), ("round.cancel", None)):
        with pytest.raises(homecare_store.Conflict, match="round_under_way") as refused:
            _write(db, op, {**target, **({"values": values} if values else {})}, actor)
        assert homecare_api.error_body(refused.value) == {"error": "round_under_way"}
        assert [homecare_visits.visit(db, vid) for vid in (first, second)] == before
        assert homecare_rounds.round_row(db, made["round_id"])["version"] == 1
    noted = _write(db, "round.update", {**target, "values": {"note": "合成メモ"}}, actor)["record"]
    assert (noted["note"], noted["version"], noted["under_way"]) == ("合成メモ", 2, [])
    assert [homecare_visits.visit(db, vid) for vid in (first, second)] == before
    # Back at "planned" the whole round moves again.
    for phase in ("blocked", "planned"):
        run = episodes.transition_episode(db, REGISTRY, run["episode_id"], phase, reason="合成の理由",
                                          expected_version=run["version"], actor=actor)
    _write(db, "round.update", {**target, "expected_version": 2, "values": {"start_time": "11:00"}}, actor)
    assert [homecare_visits.visit(db, vid)["start_time"] for vid in (first, second)] == ["11:00", "11:00"]
    _write(db, "round.cancel", {**target, "expected_version": 3}, actor)
    assert [homecare_visits.visit(db, vid)["status"] for vid in (first, second)] == ["cancelled", "cancelled"]


def test_a_note_does_not_realign_a_visit_under_way(db):
    actor = _staff(db)
    facility, (unit,) = _facility(db, actor)
    _residents(db, actor, facility, unit, 2)
    made = _round(db, actor, facility, unit, staff_id=actor, start_time="10:00")["record"]
    first, second = (visit["visit_id"] for visit in made["visits"])
    db.execute("UPDATE visits SET start_time='09:00'")  # members an older version left at another time
    db.commit()
    reach(db, actor, first, "departed")
    saved = _write(db, "round.update", {"id": made["round_id"], "expected_version": 1, "values": {"note": "合成メモ"}}, actor)
    assert saved["record"]["under_way"] == [first]
    assert [homecare_visits.visit(db, vid)["start_time"] for vid in (first, second)] == ["09:00", "10:00"]
