"""Facilities, units and dated residencies: the write path, the shared resident-on-day rule and the scope API."""
import datetime
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_facilities as facilities
import homecare_links as links
import homecare_recipient_schedules as schedules
import homecare_records as records
import homecare_scope
import homecare_store
import homecare_visit_batches as visit_batches
import homecare_visit_map as visit_map

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = "2026-06-15"


def _actor(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000"}, actor=actor,
                          registry=REGISTRY)["patient_id"]


def _write(db, op, body):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=None, mcs_patients=list)


def _cancel(db, actor, absence_id):
    digest = homecare_api.read(db, "absence-visits", {"absence": str(absence_id)}, registry=REGISTRY,
                               mcs_patients=list)["digest"]
    return _write(db, "absence.cancel-visits", {"actor": actor, "id": absence_id, "expected_digest": digest})


def _place(db, actor):
    facility = _write(db, "facility.create", {"values": {"name": "合成施設"}, "actor": actor})["record"]
    unit = _write(db, "facility-unit.create", {"values": {"facility_id": facility["facility_id"], "name": "北棟"},
                                               "actor": actor})["record"]
    return facility["facility_id"], unit["unit_id"]


def _start(db, actor, patient, facility, started_on, unit=None):
    values = {"patient_id": patient, "facility_id": facility, "started_on": started_on}
    if unit is not None:
        values["unit_id"] = unit
    return _write(db, "residency.start", {"values": values, "actor": actor})["record"]


def test_a_duplicate_unit_name_is_an_input_error_not_a_storage_failure(db):
    actor = _actor(db)
    facility, _unit = _place(db, actor)
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "facility-unit.create", {"values": {"facility_id": facility, "name": "北棟"}, "actor": actor})
    assert raised.value.fields == ["name"]
    assert homecare_api.error_body(raised.value) == {"error": "invalid_fields", "fields": ["name"]}
    other = _write(db, "facility.create", {"values": {"name": "合成施設2"}, "actor": actor})["record"]
    assert _write(db, "facility-unit.create", {"values": {"facility_id": other["facility_id"], "name": "北棟"},
                                               "actor": actor})["record"]["name"] == "北棟"


def test_a_unit_edit_cannot_overwrite_a_change_since_review(db):
    actor = _actor(db)
    _, unit = _place(db, actor)
    before = facilities.list_facilities(db)[0]["units"][0]
    request = {"id": unit, "values": {"name": "変更後の棟"}, "expected": before, "actor": actor}
    _write(db, "unit.update", request)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "unit.update", {**request, "values": {"active": 0}})
    assert facilities.list_facilities(db)[0]["units"][0]["active"] == 1


def test_residency_write_path_validates_audits_and_keeps_one_residency_at_a_time(db):
    actor = _actor(db)
    facility, unit = _place(db, actor)
    elsewhere = _write(db, "facility.create", {"values": {"name": "合成施設2"}, "actor": actor})["record"]["facility_id"]
    patient = _patient(db, actor, "合成 入居")
    with pytest.raises(ValueError, match="actor_required"):
        _start(db, None, patient, facility, TODAY)
    for bad, fields in (({"started_on": "2026-02-31"}, ["started_on"]), ({"unit_id": "x"}, ["unit_id"]),
                        ({"note": "x" * 201}, ["note"]), ({"room": "1"}, ["values"])):
        values = {"patient_id": patient, "facility_id": facility, "started_on": TODAY, **bad}
        with pytest.raises(records.InvalidFields) as raised:
            _write(db, "residency.start", {"values": values, "actor": actor})
        assert raised.value.fields == fields
    with pytest.raises(records.InvalidFields, match="invalid_fields"):
        _start(db, actor, patient, elsewhere, TODAY, unit=unit)  # the unit belongs to another facility
    with pytest.raises(ValueError, match="not_found"):
        _start(db, actor, patient, 999, TODAY)
    stay = _start(db, actor, patient, facility, "2026-06-01", unit=unit)
    moved_room = _write(db, "residency.update", {"id": stay["residency_id"], "expected_version": 1,
                                                 "values": {"room_label": "101", "round_order": 3, "note": "家族同意済み"},
                                                 "actor": actor})["record"]
    assert moved_room["room_label"] == "101" and moved_room["round_order"] == 3 and moved_room["version"] == 2
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "residency.update", {"id": stay["residency_id"], "expected_version": 1,
                                        "values": {"room_label": "102"}, "actor": actor})
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "residency.update", {"id": stay["residency_id"], "expected_version": 2,
                                        "values": {"unit_id": 999}, "actor": actor})
    assert raised.value.fields == ["unit_id"]
    with pytest.raises(homecare_store.Conflict, match="already_resident"):
        _start(db, actor, patient, elsewhere, TODAY)
    with pytest.raises(records.InvalidFields):
        _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2026-05-31", "expected_version": 2, "actor": actor})
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2026-06-10", "expected_version": 1,
                                     "actor": actor})
    ended = _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2026-06-10", "expected_version": 2,
                                          "actor": actor})["record"]
    assert ended["ended_on"] == "2026-06-10"
    with pytest.raises(ValueError, match="not_found"):
        _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2026-06-11", "expected_version": 3,
                                     "actor": actor})
    with pytest.raises(homecare_store.Conflict, match="already_resident"):
        _start(db, actor, patient, elsewhere, "2026-06-10")  # still there on its last day
    moved = _start(db, actor, patient, elsewhere, "2026-06-11")
    assert moved["facility_id"] == elsewhere and moved["unit_id"] is None
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'residency.%' ORDER BY event_id")]
    assert kinds == ["residency.start", "residency.update", "residency.end", "residency.start"]
    assert homecare_api.error_body(homecare_store.Conflict("already_resident")) == {"error": "already_resident"}


def test_a_closed_stays_start_day_is_checked_against_its_own_days_only(db):
    """Moving a closed stay's first day is refused only when its own [start, end] really overlaps another stay."""
    actor = _actor(db)
    facility, _unit = _place(db, actor)
    elsewhere = _write(db, "facility.create", {"values": {"name": "合成施設2"}, "actor": actor})["record"]["facility_id"]
    patient = _patient(db, actor, "合成 入居")
    first = _start(db, actor, patient, facility, "2026-03-01")
    _write(db, "residency.end", {"id": first["residency_id"], "ended_on": "2026-04-30", "expected_version": 1,
                                 "actor": actor})
    later = _start(db, actor, patient, elsewhere, "2026-05-01")  # still open
    moved = _write(db, "residency.update", {"id": first["residency_id"], "expected_version": 2,
                                            "values": {"started_on": "2026-02-01"}, "actor": actor})["record"]
    assert (moved["started_on"], moved["ended_on"], moved["version"]) == ("2026-02-01", "2026-04-30", 3)
    # The open stay's own start still may not reach back into the closed stay's days.
    with pytest.raises(homecare_store.Conflict, match="already_resident"):
        _write(db, "residency.update", {"id": later["residency_id"], "expected_version": 1,
                                        "values": {"started_on": "2026-04-30"}, "actor": actor})
    assert _write(db, "residency.update", {"id": later["residency_id"], "expected_version": 1,
                                           "values": {"started_on": "2026-05-02"}, "actor": actor})["record"]["version"] == 2
    # A closed stay moved past its own last day is an input error, not a conflict.
    with pytest.raises(records.InvalidFields):
        _write(db, "residency.update", {"id": first["residency_id"], "expected_version": 3,
                                        "values": {"started_on": "2026-05-01"}, "actor": actor})


def test_the_table_refuses_impossible_dates_and_two_open_residencies(db):
    actor = _actor(db)
    facility, _unit = _place(db, actor)
    patient = _patient(db, actor, "合成 入居")
    insert = "INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)"
    for started, ended in (("2026-13-99", None), ("2026-02-31", None), ("2026-01-01", "2026-04-31")):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(insert, (patient, facility, started, ended))
    db.execute(insert, (patient, facility, "2026-01-01", None))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, (patient, facility, "2026-03-01", None))


def test_scopes_and_counts_read_residency_on_the_day(db):
    actor = _actor(db)
    facility, unit = _place(db, actor)
    current = _patient(db, actor, "合成 現在")
    leaving = _patient(db, actor, "合成 月末退去")
    arriving = _patient(db, actor, "合成 来月入居")
    left = _patient(db, actor, "合成 退去済み")
    home = _patient(db, actor, "合成 個人宅")
    _start(db, actor, current, facility, "2026-01-01", unit=unit)
    stay = _start(db, actor, leaving, facility, "2026-01-01")
    _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2026-06-30", "expected_version": 1,
                                 "actor": actor})
    _start(db, actor, arriving, facility, "2026-07-01")
    old = _start(db, actor, left, facility, "2026-01-01")
    _write(db, "residency.end", {"id": old["residency_id"], "ended_on": "2026-05-31", "expected_version": 1,
                                 "actor": actor})
    resolve = lambda scope: homecare_scope.scope_patients(db, scope, today=TODAY)  # noqa: E731
    assert resolve(f"facility:{facility}") == {current, leaving}
    assert resolve(f"unit:{unit}") == {current}
    assert resolve("home") == {arriving, left, home}
    assert homecare_scope.scope_patients(db, f"facility:{facility}", today="2026-07-01") == {current, arriving}
    listed = facilities.list_facilities(db, today=TODAY)[0]
    assert listed["residents"] == 2
    # The list shows who lives there or is about to, not who has already left.
    assert {row["patient_id"] for row in listed["residencies"]} == {current, leaving, arriving}


def test_scope_api_resolves_mine_for_the_named_actor_and_names_a_bad_scope(db):
    actor = _actor(db)
    mine = _patient(db, actor, "合成 受持")
    other = _patient(db, actor, "合成 他")
    links.link(db, mine, 11, actor=actor, reason="合成")
    links.link(db, other, 12, actor=actor, reason="合成")
    db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) VALUES(?,?,?,0,?)",
               (mine, actor, "pharmacy.primary_pharmacist", actor))

    def read(params):
        return homecare_api.read(db, "scope", params, registry=REGISTRY,
                                 mcs_patients=lambda: [{"project_id": 11}, {"project_id": 12}])

    answer = read({"scope": "mine", "actor": str(actor)})
    assert answer["projects"] == [11] and answer["patients"] == [mine]
    with pytest.raises(ValueError, match="actor_required") as raised:
        read({"scope": "mine"})
    assert homecare_api.error_body(raised.value) == {"error": "actor_required"}
    with pytest.raises(ValueError, match="bad_scope") as raised:
        read({"scope": "ward:1"})
    assert homecare_api.error_body(raised.value) == {"error": "bad_scope"}


def test_facility_register_contacts_and_room_order_are_recorded(db):
    actor = _actor(db)
    created = _write(db, "facility.create", {"values": {
        "name": "合成施設", "kind_code": "paid_home", "specified": "yes", "postal_code": "1234567", "address": "合成町1-1",
        "visit_cycle": "毎週火曜", "note": "午前に訪問診療"}, "actor": actor})["record"]
    assert created["kind_code"] == "paid_home" and created["specified"] == "yes" and created["version"] == 1
    changed = _write(db, "facility.update", {"id": created["facility_id"], "expected_version": 1,
                                             "values": {"visit_cycle": "月曜・木曜"}, "actor": actor})["record"]
    assert changed["visit_cycle"] == "月曜・木曜" and changed["version"] == 2
    unit = _write(db, "facility-unit.create", {"values": {"facility_id": created["facility_id"], "name": "2階",
                                                          "sort_order": 2}, "actor": actor})["record"]
    assert unit["sort_order"] == 2
    contact = _write(db, "facility-contact.create", {"values": {
        "facility_id": created["facility_id"], "role": "看護師", "phone": "000-0000-0000",
        "time_band": "平日昼"}, "actor": actor})["record"]
    assert contact["name"] == "" and contact["active"] == 1
    patient = _patient(db, actor, "合成 入居")
    stay = _start(db, actor, patient, created["facility_id"], TODAY, unit=unit["unit_id"])
    assert stay["room_label"] == "" and stay["round_order"] is None
    listed = homecare_api.read(db, "facilities", {}, registry=REGISTRY, mcs_patients=list)["items"][0]
    assert listed["address"] == "合成町1-1" and listed["contacts"][0]["role"] == "看護師"
    assert listed["units"][0]["sort_order"] == 2
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "facility.create", {"values": {"name": "合成施設2", "postal_code": "123"}, "actor": actor})
    assert raised.value.fields == ["postal_code"]


def test_a_unit_round_writes_checked_visits_for_multiple_residents_in_one_transaction(db):
    actor = _actor(db)
    facility, unit = _place(db, actor)
    first = _patient(db, actor, "合成 一")
    second = _patient(db, actor, "合成 二")
    outside = _patient(db, actor, "合成 個人宅")
    for patient, room, order in ((first, "201", 1), (second, "202", 2)):
        _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility, "unit_id": unit,
                                                  "started_on": "2026-06-01", "room_label": room,
                                                  "round_order": order}, "actor": actor})
    absent = _patient(db, actor, "合成 入院")
    _write(db, "residency.start", {"values": {"patient_id": absent, "facility_id": facility, "unit_id": unit,
                                              "started_on": "2026-06-01"}, "actor": actor})
    _write(db, "absence.start", {"values": {"patient_id": absent, "kind": "hospital", "started_on": TODAY},
                                 "actor": actor})
    created = _write(db, "round.create", {"values": {"facility_id": facility, "unit_id": unit, "staff_id": actor,
                                                     "round_date": TODAY, "start_time": "10:00",
                                                     "kind": "pharmacy.home_visit", "note": "訪問診療日"},
                                          "actor": actor})["record"]
    assert created["facility_id"] == facility and len(created["visits"]) == 2
    assert {row["patient_id"] for row in created["visits"]} == {first, second}
    assert all(row["round_id"] == created["round_id"] and row["kind"] == "pharmacy.home_visit"
               for row in created["visits"])
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='visit.create'").fetchone()[0] == 2
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "visit.create", {"values": {"patient_id": first, "kind": "pharmacy.home_visit", "visit_date": TODAY,
                                               "round_id": created["round_id"]}, "actor": actor})
    assert raised.value.fields == ["values"]
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "round.create", {"values": {"facility_id": facility, "unit_id": unit, "round_date": TODAY,
                                               "kind": "pharmacy.home_visit", "patient_ids": [outside]},
                                    "actor": actor})
    assert raised.value.fields == [f"patient:{outside}", "patient_ids"]
    rounds = homecare_api.read(db, "rounds", {"date": TODAY, "facility": str(facility)},
                               registry=REGISTRY, mcs_patients=list)["items"]
    assert len(rounds) == 1 and [row["room_label"] for row in rounds[0]["visits"]] == ["201", "202"]


def test_absence_periods_are_recorded_once_and_shown_on_that_days_visits(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 入院")
    started = _write(db, "absence.start", {"values": {"patient_id": patient, "kind": "hospital",
                                                      "started_on": TODAY, "note": "合成病院"}, "actor": actor})["record"]
    assert started["ended_on"] is None
    with pytest.raises(homecare_store.Conflict, match="already_absent"):
        _write(db, "absence.start", {"values": {"patient_id": patient, "kind": "overnight", "started_on": TODAY},
                                     "actor": actor})
    assert homecare_api.error_body(homecare_store.Conflict("already_absent")) == {"error": "already_absent"}
    visit = _write(db, "visit.create", {"values": {"patient_id": patient, "staff_id": actor,
                                                   "kind": "pharmacy.home_visit", "visit_date": TODAY},
                                        "actor": actor})["record"]
    day = homecare_api.read(db, "visits", {"date": TODAY}, registry=REGISTRY, mcs_patients=list)["items"]
    assert next(row for row in day if row["visit_id"] == visit["visit_id"])["absence_kind"] == "hospital"
    ended = _write(db, "absence.end", {"id": started["absence_id"], "ended_on": "2026-06-20", "expected_version": 1,
                                       "actor": actor})["record"]
    assert ended["ended_on"] == "2026-06-20" and ended["version"] == 2
    detail = homecare_api.read(db, "patient", {"patient": str(patient)}, registry=REGISTRY, mcs_patients=list)
    assert detail["absences"][0]["kind"] == "hospital"
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'absence.%' ORDER BY event_id")]
    assert kinds == ["absence.start", "absence.end"]


def test_a_round_is_completed_or_cancelled_with_its_child_visits_in_one_transaction(db):
    actor = _actor(db)
    facility, unit = _place(db, actor)
    patient = _patient(db, actor, "合成 巡回")
    _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility, "unit_id": unit,
                                              "started_on": "2026-06-01"}, "actor": actor})
    values = {"facility_id": facility, "unit_id": unit, "staff_id": actor, "round_date": TODAY,
              "kind": "pharmacy.home_visit"}
    round_id = _write(db, "round.create", {"values": values, "actor": actor})["record"]["round_id"]
    done = _write(db, "round.complete", {"id": round_id, "expected_version": 1, "actor": actor})["record"]
    assert done["status"] == "done" and done["version"] == 2
    assert db.execute("SELECT count(*) FROM visits WHERE round_id=? AND status='done'", (round_id,)).fetchone()[0] == 1
    with pytest.raises(ValueError, match="round_not_planned"):
        _write(db, "round.cancel", {"id": round_id, "expected_version": 2, "actor": actor})
    other = _write(db, "round.create", {"values": {**values, "start_time": "14:00"}, "actor": actor})["record"]
    cancelled = _write(db, "round.cancel", {"id": other["round_id"], "expected_version": 1, "actor": actor})["record"]
    assert cancelled["status"] == "cancelled"
    assert db.execute("SELECT count(*) FROM visits WHERE round_id=? AND status='cancelled'",
                      (other["round_id"],)).fetchone()[0] == 1
    assert homecare_api.error_body(ValueError("round_not_planned")) == {"error": "round_not_planned"}


def test_transaction_inner_writes_fail_before_writing_outside_a_transaction(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 内側")
    calls = [
        lambda: records.create_tx(db, "patient", {"name": "合成 外"}, actor=actor, registry=REGISTRY),
        lambda: homecare_visits.create_tx(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit",
                                                         "visit_date": TODAY}, actor=actor),
        lambda: homecare_links.link_tx(db, patient, 11, actor=actor),
    ]
    import homecare_visits
    import homecare_links
    for call in calls:
        with pytest.raises(RuntimeError, match="outside transaction"):
            call()
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 0


@pytest.mark.parametrize("name,separator,rooms", [
    ("合成施設", " ", ("２３１", "２３２")),
    ("合成施設", "", ("２３１", "２３２")),
    ("合成ホーム２", " ", ("101", "102")),
    ("合成ホーム２", "　", ("101", "202")),
    ("合成ホーム2", "-", ("２３１", "２３２")),
    ("合成ホーム２", " ", ("1-01", "1-02")),
    ("合成施設", "-", ("1-01", "1-02")),
    ("合成施設２", "-", ("1-01", "1-02")),
    ("合成施設", "・", ("１-０１号室", "１-０２号室")),
    ("合成施設-2", " ", ("101", "102")),
    ("合成施設２", " ", ("1-01A", "1-02B")),
])
def test_candidate_rooms_keep_digits_on_the_correct_side_of_the_separator(db, name, separator, rooms):
    actor = _actor(db)
    for room in rooms:
        records.create(db, "patient", {"name": "合成 " + room, "address": "合成市1-2",
                                       "phone": "000-0000-0000", "residence": name + separator + room},
                       actor=actor, registry=REGISTRY)
    [group] = facilities.candidates(db)
    assert group["residence_prefix"] == name
    assert {row["room_label"] for row in group["patients"]} == set(rooms)


def test_same_address_candidates_can_be_reviewed_and_imported_as_one_facility(db):
    actor = _actor(db)
    values = {"address": "東京都合成区1-2-3", "phone": "000-0000-0000"}
    first = records.create(db, "patient", {**values, "name": "合成 一号", "residence": "光の苑 101"},
                           actor=actor, registry=REGISTRY)["patient_id"]
    second = records.create(db, "patient", {**values, "name": "合成 二号", "residence": "光の苑 102"},
                            actor=actor, registry=REGISTRY)["patient_id"]
    items = homecare_api.read(db, "facility-candidates", {}, registry=REGISTRY, mcs_patients=list)["items"]
    assert len(items) == 1 and items[0]["residence_prefix"] == "光の苑"
    assert {row["room_label"] for row in items[0]["patients"]} == {"101", "102"}
    answer = _write(db, "facility.import", {"actor": actor, "values": {
        "facility": {"name": "光の苑", "address": "東京都合成区1-2-3"},
        "unit_name": "2階", "started_on": TODAY,
        "residents": [{"patient_id": first, "room_label": "101", "round_order": 1},
                      {"patient_id": second, "room_label": "102", "round_order": 2}]}})["record"]
    assert answer["facility"]["name"] == "光の苑" and answer["unit"]["name"] == "2階"
    assert len(answer["residencies"]) == 2
    assert facilities.candidates(db) == []
    actions = [row[0] for row in db.execute("SELECT kind FROM audit_events ORDER BY event_id")]
    assert actions.count("residency.start") == 2


def test_candidate_import_refuses_a_single_changed_patient_since_review(db):
    actor = _actor(db)
    for name in ("合成 一号", "合成 二号"):
        records.create(db, "patient", {"name": name, "address": "合成区1", "phone": "000-0000-0000"},
                       actor=actor, registry=REGISTRY)
    group = facilities.candidates(db)[0]
    first = group["patients"][0]
    db.execute("UPDATE patients SET address='合成区2',version=version+1 WHERE patient_id=?", (first["patient_id"],))
    values = {"facility": {"name": "合成の施設", "address": group["address"]}, "started_on": TODAY,
              "residents": [{"patient_id": first["patient_id"], "expected_version": first["version"]}]}
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "facility.import", {"values": values, "actor": actor})
    assert facilities.list_facilities(db) == []


def test_candidate_import_refuses_residents_at_different_addresses_without_partial_writes(db):
    actor = _actor(db)
    first = records.create(db, "patient", {"name": "合成 一号", "address": "東京都合成区1-2-3", "phone": "000-0000-0000"},
                           actor=actor, registry=REGISTRY)["patient_id"]
    second = records.create(db, "patient", {"name": "合成 二号", "address": "東京都合成区4-5-6", "phone": "000-0000-0000"},
                            actor=actor, registry=REGISTRY)["patient_id"]
    with pytest.raises(records.InvalidFields):
        _write(db, "facility.import", {"actor": actor, "values": {
            "facility": {"name": "合成施設"}, "started_on": TODAY,
            "residents": [{"patient_id": first}, {"patient_id": second}]}})
    assert db.execute("SELECT count(*) FROM facilities").fetchone()[0] == 0


def test_absence_cancels_only_planned_visits_inside_its_period(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 休止")
    inside = _write(db, "visit.create", {"actor": actor, "values": {"patient_id": patient, "kind": "pharmacy.home_visit",
                                                                    "visit_date": "2026-06-16"}})["record"]
    outside = _write(db, "visit.create", {"actor": actor, "values": {"patient_id": patient, "kind": "pharmacy.home_visit",
                                                                     "visit_date": "2026-06-20"}})["record"]
    absence = _write(db, "absence.start", {"actor": actor, "values": {"patient_id": patient, "kind": "hospital",
                                                                      "started_on": "2026-06-15"}})["record"]
    _write(db, "absence.end", {"actor": actor, "id": absence["absence_id"], "ended_on": "2026-06-18", "expected_version": 1})
    result = _cancel(db, actor, absence["absence_id"])["record"]
    assert [row["visit_id"] for row in result["visits"]] == [inside["visit_id"]]
    statuses = {row["visit_id"]: row["status"] for row in db.execute("SELECT visit_id,status FROM visits")}
    assert statuses == {inside["visit_id"]: "cancelled", outside["visit_id"]: "planned"}
    assert db.execute("SELECT count(*) FROM visit_batches WHERE kind='core.absence'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM visit_batch_items").fetchone()[0] == 1
    again = _cancel(db, actor, absence["absence_id"])["record"]
    assert again["visits"] == []
    assert db.execute("SELECT version FROM visits WHERE visit_id=?", (inside["visit_id"],)).fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM visit_batches").fetchone()[0] == 1


def test_a_visit_batch_is_atomic_idempotent_and_reversible(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 束")
    operations = [{"op": "create", "values": {"patient_id": patient, "kind": "pharmacy.home_visit",
                                              "visit_date": "2026-06-16", "start_time": "10:00"}}]
    first = visit_batches.apply(db, REGISTRY, "core.series", operations, actor=actor, request_key="series-test-key")
    second = visit_batches.apply(db, REGISTRY, "core.series", operations, actor=actor, request_key="series-test-key")
    assert second["reused"] is True and second["batch"]["batch_id"] == first["batch"]["batch_id"]
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 1

    reverted = visit_batches.revert(db, REGISTRY, first["batch"]["batch_id"], actor=actor)
    assert reverted["batch"]["status"] == "reverted" and not reverted["skipped"]
    assert db.execute("SELECT status FROM visits").fetchone()[0] == "cancelled"
    assert db.execute("SELECT count(*) FROM visit_batches WHERE kind='core.revert'").fetchone()[0] == 1
    with pytest.raises(homecare_store.Conflict, match="batch_already_reverted"):
        visit_batches.revert(db, REGISTRY, first["batch"]["batch_id"], actor=actor)


def test_a_visit_batch_revert_restores_updated_values_and_skips_later_changes(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 戻し")
    created = _write(db, "visit.create", {"actor": actor, "values": {"patient_id": patient, "kind": "pharmacy.home_visit",
                                                                     "visit_date": "2026-06-16", "start_time": "10:00"}})["record"]
    applied = visit_batches.apply(db, REGISTRY, "core.reassign",
                                  [{"op": "update", "visit_id": created["visit_id"], "values": {"start_time": "11:00"},
                                    "expected_version": created["version"]}], actor=actor)
    assert db.execute("SELECT start_time FROM visits").fetchone()[0] == "11:00"
    reverted = visit_batches.revert(db, REGISTRY, applied["batch"]["batch_id"], actor=actor)
    assert not reverted["skipped"] and db.execute("SELECT start_time FROM visits").fetchone()[0] == "10:00"

    second = visit_batches.apply(db, REGISTRY, "core.reassign",
                                 [{"op": "update", "visit_id": created["visit_id"], "values": {"start_time": "12:00"},
                                   "expected_version": reverted["reverted"][0]["version"]}], actor=actor)
    _write(db, "visit.update", {"actor": actor, "id": created["visit_id"], "values": {"note": "人が修正"},
                                "expected_version": second["visits"][0]["version"]})
    plan = visit_batches.revert_plan(db, REGISTRY, second["batch"]["batch_id"])
    assert [row["skip_reason"] for row in plan["items"]] == ["changed_after_batch"]
    with pytest.raises(homecare_store.Conflict, match="batch_nothing_to_revert"):
        visit_batches.revert(db, REGISTRY, second["batch"]["batch_id"], actor=actor)
    assert db.execute("SELECT start_time FROM visits").fetchone()[0] == "12:00"


def test_a_failed_visit_batch_leaves_no_partial_visit_or_batch(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 失敗")
    operations = [
        {"op": "create", "values": {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": "2026-06-16"}},
        {"op": "create", "values": {"patient_id": patient, "kind": "unknown.kind", "visit_date": "2026-06-16"}}]
    with pytest.raises(records.InvalidFields) as raised:
        visit_batches.apply(db, REGISTRY, "core.series", operations, actor=actor)
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM visit_batches").fetchone()[0] == 0
    assert homecare_api.error_body(raised.value)["batch_index"] == 2


@pytest.mark.parametrize("kind", ["patient_room", "facility_group"])
def test_sheet_matching_facility_name_needs_current_stay_and_visible_residents(db, kind):
    from contextlib import contextmanager
    from unittest.mock import patch
    import homecare_visits as visits

    actor = _actor(db)
    patient = _patient(db, actor, "合成 入居")
    links.link(db, patient, 11, actor=actor, reason="合成", kind=kind)
    name = "合成ホーム"
    facility = facilities.create_facility(db, {"name": "合成施設", "mcs_organization": name}, actor=actor)["facility_id"]
    previous = _start(db, actor, patient, facility, "2026-06-01")
    facilities.end_residency(db, previous["residency_id"], "2026-06-13", expected_version=1, actor=actor)
    current = _start(db, actor, patient, facility, TODAY)
    facilities.end_residency(db, current["residency_id"], TODAY, expected_version=1, actor=actor)
    start = datetime.datetime.fromisoformat(TODAY).replace(tzinfo=visits.SITE_TIME)
    ts = int(start.timestamp())
    now = start + datetime.timedelta(hours=12)
    base = {"project_id": 11, "organization": name, "profession": "介護職", "posted_at_ts": ts, "body_state": "full"}
    rows = [base, {**base, "posted_at_ts": ts + 43200},
            *({**base, "posted_at_ts": t} for t in (ts - 1, ts - 2 * 86400, ts + 43201, None, "不明", 2**63 - 1)),
            *({**base, "organization": org} for org in ("", None, name + "別館", name + " ")),
            *({**base, "body_state": state} for state in ("deleted", "partial", None))]
    page = {"snapshot": {}, "warnings": [], "items": rows}

    @contextmanager
    def reader(ids):
        assert ids == [11]
        rooms = [{"project_id": 11, "patient_name": "合成", "project_type": "group" if kind == "facility_group" else "medical"}]
        yield rooms, lambda *args, **kwargs: page

    def timeline(allowed=None, at=now, **params):
        with patch.object(visits, "site_now", return_value=at):
            result = homecare_api.read(db, "sheet-timeline", {"patient": str(patient), **params}, registry=REGISTRY,
                                       sheet_reader=reader, allowed=allowed)
        return result["timeline"]["items"]

    matched = [{**row, "facility_affiliation_match": True} for row in rows[:2]] + rows[2:]
    assert timeline({11}) == matched
    assert timeline(project="11", shortcut="latest") == matched
    assert timeline(project="11", cursor="second") == matched
    assert all("facility_affiliation_match" not in row for row in rows)  # shared room remains unmodified
    assert timeline(at=start + datetime.timedelta(days=1)) == rows
    other = _patient(db, actor, "合成 範囲外")
    links.link(db, other, 12, actor=actor, reason="合成")
    _start(db, actor, other, facility, TODAY)
    assert timeline({11}) == rows
    assert timeline({11, 12}) == matched
    duplicate = facilities.create_facility(db, {"name": "合成別館", "mcs_organization": name}, actor=actor)
    assert timeline() == rows
    facilities.update_facility(db, duplicate["facility_id"], {"active": 0}, expected_version=1, actor=actor)
    assert timeline() == rows
    facilities.update_facility(db, facility, {"mcs_organization": ""}, expected_version=1, actor=actor)
    assert timeline() == rows


def test_sheet_shares_only_anonymous_current_facility_windows_on_the_registered_main_line(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 入居")
    facility, _ = _place(db, actor)
    stay = _start(db, actor, patient, facility, TODAY)
    facilities.end_residency(db, stay["residency_id"], "2026-06-16", expected_version=1, actor=actor)
    main = "000-1111-2222"

    def sheet(day=TODAY, **kw):
        return homecare_api.sheet(db, patient, registry=REGISTRY, today=day, **kw)["patient"]

    def add(op, **values):
        return _write(db, op, {"values": values, "actor": actor})["record"]

    add("facility-contact.create", facility_id=facility, role="日勤", time_band="朝", phone=main, note="非表示")
    add("facility-contact.create", facility_id=facility, role="停止", time_band="朝", phone=main, active=False)
    add("facility-contact.create", facility_id=facility, role="直通", time_band="昼", phone="000-3333-4444")
    add("organization.create", name="合成施設", kind="other", phone=main)
    assert "shared_window" not in sheet()["current_residency"]  # same name alone is not a link
    org = add("organization.create", name="合成窓口", kind="other", phone=main, facility_id=facility)
    oid = org["organization_id"]
    for person in ({"role": "夜勤", "hours": "夜", "phone": main}, {"role": "日勤", "hours": "朝", "phone": main},
                   {"role": "不明", "phone": main}, {"role": "番号なし", "hours": "夜"},
                   {"role": "個人", "hours": "夜", "name": "合成 個人", "phone": "000-5555-6666"}):
        add("organization-contact.create", organization_id=oid, **person)
    before = db.total_changes
    expected = {"phone": main, "shifts": [{"role": "日勤", "hours": "朝"}, {"role": "夜勤", "hours": "夜"}]}
    assert sheet(part="overview")["current_residency"]["shared_window"] == expected
    assert sheet("2026-06-16")["current_residency"]["shared_window"] == expected
    assert sheet("2026-06-14")["current_residency"] is None
    assert sheet("2026-06-17")["current_residency"] is None
    assert "current_residency" not in sheet(part="chat")
    assert "current_residency" not in sheet(allowed=set())
    assert db.total_changes == before
    transfer, _ = _place(db, actor)
    _start(db, actor, patient, transfer, "2026-06-17")
    assert "shared_window" not in sheet("2026-06-17")["current_residency"]
    links.link(db, patient, 11, actor=actor, reason="合成")
    assert sheet(allowed={11})["current_residency"]["shared_window"] == expected
    other = _patient(db, actor, "合成 範囲外")
    _start(db, actor, other, facility, TODAY)
    assert "shared_window" not in sheet(allowed={11})["current_residency"]
    with db:
        db.execute("UPDATE organization_contacts SET hours='' WHERE organization_id=? AND role='夜勤'", (oid,))
    assert sheet()["current_residency"]["shared_window"]["shifts"] == [{"role": "日勤", "hours": "朝"}]
    with db:
        db.execute("UPDATE organizations SET phone='000-7777-8888' WHERE organization_id=?", (oid,))
    assert "shared_window" not in sheet()["current_residency"]
    with db:
        db.execute("UPDATE organizations SET active=0,phone=? WHERE organization_id=?", (main, oid))
    assert "shared_window" not in sheet()["current_residency"]
    with db:
        db.execute("UPDATE organizations SET active=1 WHERE organization_id=?", (oid,))
        db.execute("UPDATE facilities SET active=0 WHERE facility_id=?", (facility,))
    assert "shared_window" not in sheet()["current_residency"]
    with db:
        db.execute("UPDATE facilities SET active=1 WHERE facility_id=?", (facility,))
    add("facility-contact.create", facility_id=facility, name="合成 個人", role="個人", time_band="夜",
        phone="０００１１１１２２２２")
    assert "shared_window" not in sheet()["current_residency"]


def test_current_residency_is_exposed_for_the_visit_day_and_patient_sheet(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 入居")
    facility, unit = _place(db, actor)
    stay = _start(db, actor, patient, facility, "2020-01-01", unit=unit)
    _write(db, "residency.update", {"id": stay["residency_id"], "expected_version": 1,
                                    "values": {"room_label": "101"}, "actor": actor})
    _write(db, "visit.create", {"actor": actor, "values": {"patient_id": patient, "kind": "pharmacy.home_visit",
                                                           "visit_date": TODAY}})

    expected = {"facility_name": "合成施設", "unit_name": "北棟", "room_label": "101", "label": "合成施設 / 北棟 / 101"}
    day = homecare_api.read(db, "visits", {"date": TODAY}, registry=REGISTRY, mcs_patients=list)["items"][0]
    assert expected.items() <= day["current_residency"].items()
    person = homecare_api.read(db, "patient", {"patient": str(patient)}, registry=REGISTRY, mcs_patients=list)["patient"]
    assert expected.items() <= person["current_residency"].items()
    assert person["current_residency"]["version"] == 2
    assert "version" not in day["current_residency"]
    sheet = homecare_api.read(db, "sheet", {"patient": str(patient)}, registry=REGISTRY, mcs_patients=list)["patient"]
    assert expected.items() <= sheet["current_residency"].items()

    assert facilities.residencies_on(db, [patient], "2020-01-01")[patient]["room_label"] == "101"
    _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2020-01-02", "expected_version": 2,
                                 "actor": actor})
    assert facilities.residencies_on(db, [patient], "2020-01-02")[patient]["room_label"] == "101"
    assert facilities.residencies_on(db, [patient], "2020-01-03") == {}


def test_each_visit_in_a_patient_list_shows_the_residency_of_its_own_day(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 退去")
    facility, unit = _place(db, actor)
    stay = _start(db, actor, patient, facility, "2020-01-01", unit=unit)
    _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2020-01-31", "expected_version": 1,
                                 "actor": actor})
    for day in ("2020-01-15", "2020-02-15"):
        _write(db, "visit.create", {"actor": actor, "values": {"patient_id": patient, "kind": "pharmacy.home_visit",
                                                               "visit_date": day}})
    items = homecare_api.read(db, "visits", {"patient": str(patient)}, registry=REGISTRY, mcs_patients=list)["items"]
    by_day = {row["visit_date"]: row["current_residency"] for row in items}
    assert by_day["2020-01-15"]["facility_name"] == "合成施設" and by_day["2020-02-15"] is None


@pytest.mark.parametrize("route_name", ["visits", "pharmacy/visits-missing-marks"])
def test_visit_history_reads_stays_once_per_page_and_keeps_transfer_days(db, route_name):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 転居")
    other = _patient(db, actor, "合成 範囲外")
    links.link(db, patient, 11, actor=actor, reason="合成")
    links.link(db, other, 12, actor=actor, reason="合成")
    first, unit = _place(db, actor)
    second = facilities.create_facility(db, {"name": "合成第二施設"}, actor=actor)["facility_id"]
    # Imported stays can tie on the start date. The older stay arrived last.
    transfer = "2020-01-10"
    days = [(datetime.date(2020, 1, 1) + datetime.timedelta(days=i)).isoformat() for i in range(49)]
    days.extend([transfer, "2020-02-30"])  # A same-day visit and a malformed legacy day make 51 rows.
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on,ended_on,room_label) "
                       "VALUES(?,?,?,?,?,?)", [
                           (patient, second, None, transfer, "2020-01-12", ""),
                           (patient, first, unit, transfer, transfer, "102"),
                           (patient, first, unit, "2020-01-01", transfer, "101"),
                           (patient, second, None, "2020-01-14", None, "201"),
                           (other, first, unit, "2020-01-01", None, "別室")])
        db.executemany("INSERT INTO visits(patient_id,staff_id,visit_date,kind,status,created_at,updated_at) "
                       "VALUES(?,?,?,'pharmacy.home_visit','done',1,1)", [(patient, actor, day) for day in days])

    def read(**params):
        statements = []
        db.set_trace_callback(statements.append)
        try:
            page = homecare_api.read(db, route_name, {"patient": patient, **params}, registry=REGISTRY, allowed={11})
        finally:
            db.set_trace_callback(None)
        assert sum("patient_residencies" in sql.lower() for sql in statements) == int(bool(page["items"]))
        return page

    page = read()
    assert page["more"] and len(page["items"]) == 50
    tail = read(offset=50)
    assert not tail["more"] and len(tail["items"]) == 1
    items = page["items"] + tail["items"]
    assert [row["visit_date"] for row in items] == sorted(days, reverse=True)
    stays = {row["visit_date"]: row["current_residency"] for row in items}
    assert stays["2020-01-01"]["label"] == "合成施設 / 北棟 / 101"
    assert stays[transfer]["label"] == "合成施設 / 北棟 / 102"
    assert stays["2020-01-12"]["label"] == "合成第二施設"
    assert stays["2020-01-13"] is None and stays["2020-02-30"] is None
    assert stays["2020-01-14"]["label"] == "合成第二施設 / 201"
    same_day = read(on=transfer)["items"]
    assert [row for row in items if row["visit_date"] == transfer] == same_day
    assert [row["current_residency"] for row in same_day] == [stays[transfer]] * 2
    assert not read(offset=51)["items"]
    with pytest.raises(ValueError, match="project_not_allowed"):
        read(patient=other)


def test_history_residencies_skip_invalid_ids_and_dates_without_reading(db):
    statements = []
    db.set_trace_callback(statements.append)
    try:
        days = [TODAY, "2026-06-16"]
        for invalid in (None, True, 1.0, "1", 0, -1, 2**63):
            assert facilities.residencies_by_date(db, invalid, days) == dict.fromkeys(days)
        assert facilities.residencies_by_date(db, 1, [None, "2026-02-29"]) == {None: None, "2026-02-29": None}
    finally:
        db.set_trace_callback(None)
    assert not statements


def test_a_stay_starting_the_day_another_ends_is_the_one_shown(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 転居")
    first, _ = _place(db, actor)
    second = _write(db, "facility.create", {"values": {"name": "合成第二施設"}, "actor": actor})["record"]["facility_id"]
    # 同じ日に終わる入居と始まる入居（取り込みなどで書かれた行）: 新しく始まる方を出す
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (patient, second, "2020-01-10", None))
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (patient, first, "2020-01-01", "2020-01-10"))
    db.commit()
    assert facilities.residencies_on(db, [patient], "2020-01-10")[patient]["facility_id"] == second
    assert facilities.residencies_on(db, [patient], "2020-01-09")[patient]["facility_id"] == first

    day = "2020-01-10"
    assert not homecare_scope.scope_patients(db, f"facility:{first}", today=day)
    assert homecare_scope.scope_patients(db, f"facility:{second}", today=day) == {patient}
    assert [row["facility_id"] for row in facilities.resident_rows(db, today=day)] == [second]
    places = visit_map.targets(db, REGISTRY, actor, day, allowed=None, population="patients")
    assert list(places) == [f"f-{second}"]
    listed = {f["facility_id"]: f for f in facilities.list_facilities(db, today=day)}
    assert listed[first]["residents"] == 0 and not listed[first]["residencies"]
    assert listed[second]["residents"] == 1 and len(listed[second]["residencies"]) == 1
    for date in ("2020-01-09", day):
        _write(db, "visit.create", {"actor": actor, "values": {"patient_id": patient, "kind": "pharmacy.home_visit",
                                                                "visit_date": date}})
    assert [row["date"] for row in schedules.rows(db, REGISTRY, "facility", first, "2020-01")] == ["2020-01-09"]
    assert [row["date"] for row in schedules.rows(db, REGISTRY, "facility", second, "2020-01")] == [day]


@pytest.mark.parametrize("transfer,return_later", [(True, False), (False, False), (True, True)])
def test_facility_and_unit_closure_follow_the_list_on_a_transfer_day(db, monkeypatch, transfer, return_later):
    monkeypatch.setattr(facilities.visits, "site_today", lambda: TODAY)
    actor = _actor(db)
    patient = _patient(db, actor, "合成 転居")
    old, old_unit = _place(db, actor)
    new, new_unit = _place(db, actor)
    # Imported rows can meet on a single day and arrive in reverse order.
    insert = "INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on,ended_on) VALUES(?,?,?,?,?)"
    with db:
        if transfer:
            db.execute(insert, (patient, new, new_unit, TODAY, "2026-06-16" if return_later else None))
        db.execute(insert, (patient, old, old_unit, "2026-06-01", TODAY))
        if return_later:
            db.execute(insert, (patient, old, old_unit, "2026-06-17", None))
    listed = {row["facility_id"]: row for row in facilities.list_facilities(db)}
    assert listed[old]["residents"] == int(not transfer)
    assert listed[new]["residents"] == int(transfer)
    for facility, unit, in_use in ((old, old_unit, not transfer or return_later), (new, new_unit, transfer)):
        assert bool(listed[facility]["residencies"]) == in_use
        values = {"actor": actor, "values": {"active": 0}}
        close_unit = {**values, "id": unit, "expected": listed[facility]["units"][0]}
        close_facility = {**values, "id": facility, "expected_version": listed[facility]["version"]}
        if in_use:
            with pytest.raises(homecare_store.Conflict, match="unit_in_use"):
                _write(db, "unit.update", close_unit)
            with pytest.raises(homecare_store.Conflict, match="facility_in_use"):
                _write(db, "facility.update", close_facility)
        else:
            assert _write(db, "unit.update", close_unit)["record"]["active"] == 0
            assert _write(db, "facility.update", close_facility)["record"]["active"] == 0


def test_facility_kind_choices_are_enforced(db):
    actor = _actor(db)
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "facility.create", {"values": {"name": "合成施設", "kind_code": "hotel"}, "actor": actor})
    assert raised.value.fields == ["kind_code"]
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "facility.create", {"values": {"name": "合成施設", "kind": "有料老人ホーム"}, "actor": actor})
    assert raised.value.fields == ["kind"]
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "facility.create", {"values": {"name": "合成施設", "kind_code": "group_home", "kind": "合成の注"},
                                       "actor": actor})
    assert raised.value.fields == ["kind"]
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "facility.create", {"values": {"name": "合成施設", "kind_code": "group_home", "specified": "yes"},
                                       "actor": actor})
    assert raised.value.fields == ["specified"]
    with pytest.raises(records.InvalidFields) as raised:
        _write(db, "facility.create", {"values": {"name": "合成施設", "kind_code": "paid_home", "specified": "sometimes"},
                                       "actor": actor})
    assert raised.value.fields == ["specified"]
    other = _write(db, "facility.create", {"values": {"name": "合成施設", "kind_code": "other", "kind": "合成の共同住居"},
                                           "actor": actor})["record"]
    assert other["kind"] == "合成の共同住居" and other["specified"] == ""
    blank = _write(db, "facility.create", {"values": {"name": "合成施設2"}, "actor": actor})["record"]
    assert blank["kind_code"] == "" and blank["kind"] == ""


def test_facility_shift_details_follow_the_existing_version_and_audit(db):
    import json
    actor = _actor(db)
    initial = {"night_nursing": "on_call", "mcs_organization": "合成ホーム"}
    created = _write(db, "facility.create", {"actor": actor, "values": {"name": "合成施設", **initial}})["record"]
    facility = created["facility_id"]
    assert initial.items() <= created.items()

    def edit(version, **values):
        return _write(db, "facility.update", {"actor": actor, "id": facility,
                                               "expected_version": version, "values": values})["record"]

    assert initial.items() <= edit(1, visit_cycle="毎週火曜").items()  # older clients omit both values
    for field, value in (("night_nursing", "invalid"), ("mcs_organization", "名" * 101),
                         ("mcs_organization", "合成\n所属"), ("mcs_organization", ["合成"])):
        with pytest.raises(records.InvalidFields) as error:
            edit(2, **{field: value})
        assert field in error.value.fields
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        edit(1, night_nursing="absent")
    changed = edit(2, night_nursing="unknown", mcs_organization="")
    assert changed["version"] == 3
    assert changed["night_nursing"] == "unknown" and changed["mcs_organization"] == ""
    audit = db.execute("SELECT * FROM audit_events WHERE kind='facility.update' AND entity_id=? ORDER BY event_id",
                       (facility,)).fetchall()
    assert len(audit) == 2 and audit[-1]["actor_staff_id"] == actor
    assert initial.items() <= json.loads(audit[-1]["before_json"]).items()
    assert json.loads(audit[-1]["after_json"]) == changed
    assert not db.execute("SELECT 1 FROM organizations").fetchone()
    assert not db.execute("SELECT 1 FROM facility_contacts").fetchone()


def test_meta_lists_the_facility_kind_choices(db):
    meta = homecare_api.read(db, "meta", {}, registry=REGISTRY, mcs_patients=list)
    assert meta["facility_kinds"]["group_home"] == "認知症対応型グループホーム"
    assert meta["facility_kinds"]["other"] == "その他"
    assert meta["specified_labels"] == {"yes": "あり", "no": "なし", "unknown": "不明"}
    assert meta["specified_kinds"] == ["paid_home", "serviced_housing"]
    assert meta["night_nursing_labels"] == {"onsite": "施設内に配置", "on_call": "オンコール",
                                             "absent": "配置なし", "unknown": "不明"}


def test_the_facility_kind_columns_arrive_on_a_ledger_at_0014_and_keep_its_rows(tmp_path):
    import shutil

    import homecare_modules
    partial = tmp_path / "core-0014"
    partial.mkdir()
    for source in sorted(homecare_modules.CORE.migrations.glob("*.sql"))[:14]:
        shutil.copy(source, partial / source.name)
    path = tmp_path / "homecare.db"
    old = homecare_store.connect(path, [homecare_modules.Module("core", "共通", partial)])
    for name, kind in (("完全一致施設", "有料老人ホーム"), ("不一致施設", "老人ホーム（合成）")):
        old.execute("INSERT INTO facilities(name,kind,active,created_at,updated_at) VALUES(?,?,1,0,0)", (name, kind))
    old.execute("INSERT INTO facilities(name,kind,active,created_at,updated_at) VALUES('無登録施設','',1,0,0)")
    old.close()
    db = homecare_store.connect(path, REGISTRY.modules)
    try:
        names = [row["name"] for row in db.execute("SELECT * FROM facilities ORDER BY facility_id")]
        assert names == ["完全一致施設", "不一致施設", "無登録施設"]
        found = {row["name"]: row for row in db.execute("SELECT * FROM facilities")}
        assert found["完全一致施設"]["kind_code"] == "paid_home" and found["完全一致施設"]["kind"] == ""
        assert found["不一致施設"]["kind_code"] == "other" and found["不一致施設"]["kind"] == "老人ホーム（合成）"
        assert found["無登録施設"]["kind_code"] == "" and found["無登録施設"]["specified"] == ""
        assert all(row["night_nursing"] == row["mcs_organization"] == "" for row in found.values())
    finally:
        db.close()



def test_the_facility_list_names_the_next_planned_round_from_today_on(db):
    actor = _actor(db)
    facility, unit = _place(db, actor)
    other = _write(db, "facility.create", {"values": {"name": "合成施設二"}, "actor": actor})["record"]["facility_id"]
    with db:
        for day, start, status in (("2026-06-10", None, "planned"),      # an overdue plan is not next
                                   ("2026-06-20", "10:00", "planned"), ("2026-06-20", "09:00", "planned"),
                                   ("2026-06-16", None, "cancelled"), ("2026-06-17", None, "done")):
            db.execute("INSERT INTO visit_rounds(facility_id,unit_id,staff_id,round_date,start_time,status,created_at,updated_at) "
                       "VALUES(?,?,?,?,?,?,0,0)", (facility, unit, actor, day, start, status))
    listed = {row["facility_id"]: row for row in facilities.list_facilities(db, today=TODAY)}
    assert {key: listed[facility]["next_round"][key] for key in ("round_date", "start_time", "unit_name")} == {
        "round_date": "2026-06-20", "start_time": "09:00", "unit_name": "北棟"}
    assert listed[other]["next_round"] is None
    restricted = facilities.list_facilities(db, today=TODAY, patients={1})
    assert all(row["next_round"] is None for row in restricted)


def test_schedule_uses_visit_day_and_only_visible_patients(db):
    actor = _actor(db)
    mine = _patient(db, actor, "合成 転居")
    other = _patient(db, actor, "合成 範囲外")
    links.link(db, mine, 11, actor=actor, reason="合成")
    links.link(db, other, 12, actor=actor, reason="合成")
    first, _ = _place(db, actor)
    second = _write(db, "facility.create", {"values": {"name": "合成第二施設"}, "actor": actor})["record"]["facility_id"]
    stay = _start(db, actor, mine, first, "2020-01-02")
    _write(db, "residency.end", {"id": stay["residency_id"], "ended_on": "2020-01-03", "expected_version": 1,
                                 "actor": actor})
    _start(db, actor, mine, second, "2020-01-05")
    for number, label in enumerate((None, "合成施設", "合成施設", None, "合成第二施設"), 1):
        day = f"2020-01-{number:02}"
        for patient in (mine, other):
            _write(db, "visit.create", {"actor": actor, "values": {"patient_id": patient,
                                                                   "kind": "pharmacy.home_visit", "visit_date": day}})
        for route_name, key in (("schedule", "visits"), ("visits", "items")):
            card, = homecare_api.read(db, route_name, {"date": day}, registry=REGISTRY, allowed={11})[key]
            assert card["patient_id"] == mine
            if route_name == "schedule":
                assert card["current_residency"] == ({"label": label} if label else None)
