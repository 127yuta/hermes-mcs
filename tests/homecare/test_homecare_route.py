"""Route settings, and which visits one staff member's route turns into a stop. Synthetic files and ledger only."""
import json
import os

import pytest

import homecare_api
import homecare_locations as locations
import homecare_records as records
import homecare_route as route
from homecare_testkit import REGISTRY, confirm_place, day_route

SETTINGS = {"openrouteservice_key": "synthetic-key-0000", "origin_address": "合成市1-1", "depart_time": "09:00"}


def _private(tmp_path, name="route.json"):
    path = tmp_path / name
    path.write_text(json.dumps(SETTINGS))
    path.chmod(0o600)
    return path


def test_legacy_route_settings_are_accepted_without_keeping_the_key_or_the_address(tmp_path):
    settings = route.RouteSettings(_private(tmp_path))
    assert (settings.state, settings.local) == ("legacy", False)
    assert vars(settings).keys() == {"region", "office", "local", "state"}


def test_route_settings_refuse_a_symlink_to_a_private_file(tmp_path):
    link = tmp_path / "link.json"
    link.symlink_to(_private(tmp_path))
    with pytest.raises(OSError):
        route.RouteSettings(link)


def test_route_settings_missing_file_stays_an_oserror(tmp_path):
    with pytest.raises(FileNotFoundError):
        route.RouteSettings(tmp_path / "absent.json")


def test_route_settings_refuse_a_readable_or_non_regular_file(tmp_path):
    path = _private(tmp_path)
    path.chmod(0o640)
    with pytest.raises(SystemExit, match="chmod 600"):
        route.RouteSettings(path)
    fifo = tmp_path / "route.fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(SystemExit, match="chmod 600"):
        route.RouteSettings(fifo)


def test_route_settings_refuse_an_oversized_file(tmp_path):
    path = _private(tmp_path)
    path.write_text(json.dumps({**SETTINGS, "padding": "x" * route._SETTINGS_LIMIT}))
    with pytest.raises(SystemExit, match="too large"):
        route.RouteSettings(path)


DAY = "2026-06-15"


def _actor(db, name="合成 薬剤師", by=None):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]},
                          actor=by, registry=REGISTRY)["staff_id"]


def _write(db, op, body):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=None, mcs_patients=list)


def _patient(db, actor, name, address="合成市2-2"):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000", "address": address},
                          actor=actor, registry=REGISTRY)["patient_id"]


def _facility(db, actor, *residents, address="合成市3-3"):
    """A facility with its residents. One with an address has a confirmed entrance."""
    facility = _write(db, "facility.create", {"values": {"name": "合成施設", "address": address},
                                              "actor": actor})["record"]["facility_id"]
    for patient in residents:
        _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility,
                                                  "started_on": "2026-06-01"}, "actor": actor})
    if address:
        confirm_place(db, actor, f"f-{facility}", DAY)
    return facility


def _visit(db, actor, patient, start_time, staff=None):
    values = {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": DAY}
    if start_time is not None:
        values["start_time"] = start_time
    if staff is not None:
        values["staff_id"] = staff
    return _write(db, "visit.create", {"values": values, "actor": actor})["record"]["visit_id"]


def test_individual_visits_share_a_stop_only_at_the_same_time(db):
    actor = _actor(db)
    patients = [_patient(db, actor, f"合成 {n}") for n in ("一", "二", "三")]
    facility = _facility(db, actor, *patients)
    first, second, later = [_visit(db, actor, patient, time, staff=actor)
                            for patient, time in zip(patients, ("10:00", "10:00", "11:00"))]
    shared, single = day_route(db, actor, DAY)["choices"]
    assert shared["visit_ids"] == [first, second] and shared["visits"] == 2
    assert shared["facility_id"] == facility and shared["round_id"] is None
    assert shared["patient_id"] is None and shared["patient_name"] == "合成施設"
    assert single["visit_ids"] == [later] and single["facility_id"] == facility
    assert single["patient_id"] == patients[2] and single["patient_name"] == "合成 三"


def test_repeated_visits_to_one_resident_keep_the_patient_identity(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 同名")
    facility = _facility(db, actor, patient)
    booked = [_visit(db, actor, patient, None, staff=actor) for _ in range(2)]
    stop, = day_route(db, actor, DAY)["choices"]
    assert stop["facility_id"] == facility and stop["round_id"] is None
    assert stop["visits"] == 2 and stop["visit_ids"] == booked
    assert stop["patient_id"] == patient and stop["patient_name"] == "合成 同名"


def test_timeless_visits_share_a_stop_but_a_timed_and_a_timeless_do_not(db):
    actor = _actor(db)
    patients = [_patient(db, actor, f"合成 {n}") for n in ("一", "二", "三")]
    _facility(db, actor, *patients)
    timeless = [_visit(db, actor, patient, None, staff=actor) for patient in patients[:2]]
    assert [stop["visit_ids"] for stop in day_route(db, actor, DAY)["choices"]] == [timeless]
    timed = _visit(db, actor, patients[2], "10:00", staff=actor)
    assert sorted(stop["visit_ids"] for stop in day_route(db, actor, DAY)["choices"]) == [timeless, [timed]]


def test_a_stop_holds_only_the_visits_of_the_chosen_staff_member(db):
    actor = _actor(db)
    colleague = _actor(db, name="合成 薬剤師2", by=actor)
    patients = [_patient(db, actor, f"合成 {n}") for n in ("一", "二", "三")]
    _facility(db, actor, *patients)
    mine, theirs, _unassigned = [_visit(db, actor, patient, "10:00", staff=staff)
                                 for patient, staff in zip(patients, (actor, colleague, None))]
    for staff, visit in ((actor, mine), (colleague, theirs)):
        result = day_route(db, actor, DAY, staff=staff)
        assert [stop["visit_ids"] for stop in result["choices"]] == [[visit]] and result["targets"] == 1


def test_a_home_patient_is_never_merged_into_a_facility_stop(db):
    actor = _actor(db)
    residents = [_patient(db, actor, f"合成 {n}") for n in ("一", "二")]
    _facility(db, actor, *residents)
    home = _patient(db, actor, "合成 個人宅")
    confirm_place(db, actor, f"p-{home}", DAY)
    for patient in (*residents, home):
        _visit(db, actor, patient, "10:00", staff=actor)
    shared, alone = day_route(db, actor, DAY)["choices"]
    assert shared["visits"] == 2 and shared["patient_id"] is None
    assert alone["facility_id"] is None and alone["patient_id"] == home and alone["patient_name"] == "合成 個人宅"


@pytest.mark.parametrize("resident", [False, True])
def test_a_position_never_passes_to_another_patient_at_the_same_address(db, resident):
    """Neither a neighbour's confirmed entrance nor an address match from the old search places a visit."""
    actor = _actor(db)
    located, matched, unknown = patients = [_patient(db, actor, f"合成 {n}") for n in ("一", "二", "三")]
    confirm_place(db, actor, f"p-{located}", "2026-05-31")
    db.execute("INSERT INTO patient_locations VALUES(?,?,?,?,?)",
               (matched, locations.address_digest("合成市2-2"), 139.3, 35.0, 100.0))
    if resident:
        _facility(db, actor, *patients, address="")
    booked = [_visit(db, actor, patient, "10:00", staff=actor) for patient in patients]

    def saved():
        return [[tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
                for table in ("patient_locations", "facility_locations", "visit_points")]

    before = saved()
    result = day_route(db, actor, DAY)
    assert [stop["visit_ids"] for stop in result["choices"]] == ([] if resident else [booked[:1]])
    assert result["unlocated"] == (booked if resident else booked[1:])
    assert saved() == before


def test_the_display_scope_limits_the_visits_of_a_route(db):
    actor = _actor(db)
    mine, other = [_patient(db, actor, f"合成 {n}") for n in ("一", "二")]
    for patient in (mine, other):
        confirm_place(db, actor, f"p-{patient}", DAY)
    visit, _ = [_visit(db, actor, patient, None, staff=actor) for patient in (mine, other)]
    with pytest.raises(ValueError, match="bad_scope"):
        day_route(db, actor, DAY, patient_scope="unknown")
    assert day_route(db, actor, DAY, patient_scope="mine")["targets"] == 0
    db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) "
               "VALUES(?,?,'pharmacy.primary_pharmacist',0,?)", (mine, actor, actor))
    result = day_route(db, actor, DAY, patient_scope="mine")
    assert [stop["visit_ids"] for stop in result["choices"]] == [[visit]] and result["targets"] == 1


def test_an_old_address_match_counts_as_a_location_only_for_the_current_address(db):
    actor = _actor(db)
    patient = _patient(db, actor, "合成 一", address="合成市1-2")
    db.execute("INSERT INTO patient_locations VALUES(?,?,?,?,?)",
               (patient, locations.address_digest("合成市1-2"), 139.2, 35.0, 100.0))

    def missing():
        return homecare_api.read(db, "stats", {"day": DAY}, registry=REGISTRY, mcs_patients=list)["patients"]["no_location"]

    assert missing() == 0
    for version, (address, count) in enumerate((("合成市2-2", 1), (" 合成市1-2 ", 0)), 1):
        records.update(db, "patient", patient, {"address": address}, actor=actor, registry=REGISTRY,
                       expected_version=version)
        assert missing() == count
