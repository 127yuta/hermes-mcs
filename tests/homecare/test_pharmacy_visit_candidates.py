"""届いた処方からの訪問候補: 服用の始まりまでの担当の空き — 完全合成。"""
import datetime

import pytest

import homecare_absences
import homecare_api
import homecare_availability
import homecare_catalog
import homecare_records
import homecare_store
import homecare_testkit
import homecare_visits
import pharmacy_prescriptions as prescriptions
import pharmacy_supply as supply
import pharmacy_visit_candidates as candidates
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)


def test_candidates_before_first_dosing_day(world):
    db, actor, pid = world
    today = homecare_visits.site_now().date()
    future = (today + datetime.timedelta(days=5)).isoformat()
    issued = today.isoformat()
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": issued, "institution": "合成医院", "department": "",
                                   "prescriber": "合成医", "note": "",
                                   "lines": [line("合成薬", days=14, started_on=future)]}, actor=actor)
    rx_id = rx.get("prescription_id") or rx.get("record", {}).get("prescription_id")
    result = candidates.candidates(db, REGISTRY, rx_id)
    assert result["first_dosing_day"] == future
    for candidate in result["candidates"]:
        assert issued < candidate["date"] <= future


def test_only_pharmacists_and_the_current_team_are_offered(tmp_path):
    import homecare_team
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    clerk = homecare_records.create(db, "staff", {"name": "合成 事務"}, actor=None, registry=REGISTRY)["staff_id"]
    first = homecare_records.create(db, "staff", {"name": "合成 薬剤師1", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=clerk, registry=REGISTRY)["staff_id"]
    second = homecare_records.create(db, "staff", {"name": "合成 薬剤師2", "qualifications": ["pharmacy.pharmacist"]},
                                     actor=clerk, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=clerk, registry=REGISTRY)["patient_id"]
    today = homecare_visits.site_now().date()
    issued = today.isoformat()
    start = (today + datetime.timedelta(days=7)).isoformat()  # a week always holds working days
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": issued,
                                   "lines": [line("合成薬", days=14, started_on=start)]}, actor=clerk)
    # without a team, the office's pharmacists are offered, never the clerk
    offered = {row["staff_id"] for row in candidates.candidates(db, REGISTRY, rx["prescription_id"])["candidates"]}
    assert offered and clerk not in offered
    # an ended assignment no longer narrows the offer to that member
    assignment = homecare_team.assign(db, REGISTRY, pid, second, "pharmacy.primary_pharmacist", expected_assignments=[],
                                      actor=clerk)
    assert {row["staff_id"] for row in candidates.candidates(db, REGISTRY, rx["prescription_id"])["candidates"]} == {second}
    homecare_team.end(db, REGISTRY, assignment, actor=clerk)
    assert [row["staff_id"] for row in candidates.candidates(db, REGISTRY, rx["prescription_id"])["candidates"]] == [first]
    db.close()


def test_candidates_follow_only_the_reviewed_effective_prescription(world):
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-01",
                                   "lines": [line(days=5, started_on="2026-12-06")]}, actor=actor)
    rx_id = rx["prescription_id"]

    def read(**params):
        return homecare_api.read(db, "pharmacy/visit-candidates", {"prescription_id": str(rx_id), **params},
                                 registry=REGISTRY)["candidates"]

    assert read(expected_version=str(rx["version"])) == read()
    for invalid in (None, "", True, 1.0, "0", "-1", "1.0"):
        with pytest.raises(ValueError, match="^bad_request$"):
            read(expected_version=invalid)
    for invalid in (None, True, "1", 1.0):
        with pytest.raises(homecare_store.Conflict, match="^version_conflict$"):
            candidates.candidates(db, REGISTRY, rx_id, expected_version=invalid)
    edited = prescriptions.update(db, rx_id, {"lines": [line(days=5, started_on="2026-12-04")],
                                              "prep_groups": [], "mixes": []}, expected_version=rx["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict, match="^version_conflict$"):
        read(expected_version=rx["version"])
    result = read(expected_version=edited["version"])
    assert (result["patient_id"], result["prescription_id"], result["version"], result["first_dosing_day"]) == (
        pid, rx_id, edited["version"], "2026-12-04")
    voided = prescriptions.void(db, rx_id, "entry_error", "", expected_version=edited["version"], actor=actor)
    for params in ({}, {"expected_version": edited["version"]}, {"expected_version": voided["version"]}):
        with pytest.raises(ValueError, match="^prescription_voided$"):
            read(**params)
    restored = prescriptions.restore(db, rx_id, "合成の訂正", expected_version=voided["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict, match="^version_conflict$"):
        read(expected_version=edited["version"])
    assert read(expected_version=restored["version"])["version"] == restored["version"]


def _prescription(db, actor, pid, issued, start=None):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued,
                                     "lines": [line(days=1, started_on=start)]}, actor=actor)["prescription_id"]


def test_first_available_day_then_time_then_staff_id(world, monkeypatch):
    db, actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime.datetime(2026, 12, 6, 12))
    second = homecare_records.create(db, "staff", {"name": "合成 薬剤師2", "qualifications": ["pharmacy.pharmacist"]},
                                     actor=actor, registry=REGISTRY)["staff_id"]
    rx = _prescription(db, actor, pid, "2026-12-06", "2026-12-10")

    def hours(weekdays, start, version):
        with homecare_store.transaction(db):
            homecare_availability.set_tx(db, actor, {**homecare_availability.DEFAULTS, "weekdays": weekdays,
                                                     "start_time": start}, expected_version=version, actor=actor)

    def earliest():
        return candidates.candidates(db, REGISTRY, rx)["candidates"]

    hours("1", "08:00", 0)  # Tuesday, even though this pharmacist starts earlier in the day.
    assert earliest() == [{"date": "2026-12-07", "start": "09:00", "staff_id": second}]
    hours("0", "10:00", 1)
    assert earliest() == [{"date": "2026-12-07", "start": "09:00", "staff_id": second}]
    hours("0", "09:00", 2)
    assert earliest() == [{"date": "2026-12-07", "start": "09:00", "staff_id": actor}]


def test_avoid_inclusive_absences_but_keep_the_period_warning(world, monkeypatch):
    db, actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime.datetime(2026, 12, 6, 12))
    rx = _prescription(db, actor, pid, "2026-12-06", "2026-12-11")
    homecare_absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": "2026-12-06",
                                  "ended_on": "2026-12-08"}, actor=actor)
    homecare_absences.create(db, {"patient_id": pid, "kind": "overnight", "started_on": "2026-12-10"}, actor=actor)
    partial = candidates.candidates(db, REGISTRY, rx)
    assert partial["patient_absent"] is True
    assert partial["candidates"] == [{"date": "2026-12-09", "start": "09:00", "staff_id": actor}]
    homecare_absences.create(db, {"patient_id": pid, "kind": "pause", "started_on": "2026-12-09",
                                  "ended_on": "2026-12-09"}, actor=actor)
    full = candidates.candidates(db, REGISTRY, rx)
    assert full["patient_absent"] is True and not full["candidates"]


def test_today_and_unrecorded_or_past_dosing_starts(world, monkeypatch):
    db, actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime.datetime(2026, 12, 9, 14, 15))
    expired = _prescription(db, actor, pid, "2026-12-06", "2026-12-08")
    assert not candidates.candidates(db, REGISTRY, expired)["candidates"]
    actual = _prescription(db, actor, pid, "2026-12-06", "2026-12-09")
    fallback = _prescription(db, actor, pid, "2026-12-08")
    for rx, derived in ((actual, False), (fallback, True)):
        result = candidates.candidates(db, REGISTRY, rx)
        assert result["first_dosing_day"] == "2026-12-09"
        assert result["derived_from_issue"] is derived
        assert result["candidates"] == [{"date": "2026-12-09", "start": "14:15", "staff_id": actor}]
    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime.datetime(2026, 12, 9, 14, 15, 1))
    assert candidates.candidates(db, REGISTRY, actual)["candidates"][0]["start"] == "14:16"
    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime.datetime(2026, 12, 9, 17, 1))
    assert not candidates.candidates(db, REGISTRY, fallback)["candidates"]


def test_last_calendar_day_never_requires_a_following_date(world):
    db, actor, pid = world
    last = "9999-12-31"
    near = _prescription(db, actor, pid, "9999-12-30", last)
    assert candidates.candidates(db, REGISTRY, near)["candidates"] == [
        {"date": last, "start": "09:00", "staff_id": actor}]
    for start in (last, None):
        rx = _prescription(db, actor, pid, last, start)
        result = candidates.candidates(db, REGISTRY, rx)
        assert result["first_dosing_day"] == start and not result["derived_from_issue"]
        assert not result["candidates"]


def _supply(db, actor, pid, institution, issued, days, **values):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued, "institution": institution,
                                     "lines": [line(days=days, started_on=issued)], **values},
                                actor=actor)["prescription_id"]


def test_route_need_uses_the_earliest_supply_of_every_current_source(world):
    db, actor, pid = world

    def need():
        return candidates.route_needs(db, [pid]).get(pid)

    assert need() is None
    replaced = _supply(db, actor, pid, "合成A院", "2026-11-01", 7)
    assert need()["basis"] == replaced and need()["runout"] == "2026-11-08"
    earlier = _supply(db, actor, pid, "合成A院", "2026-12-01", 20)
    latest = _supply(db, actor, pid, "合成B院", "2026-12-10", 28)
    # A院 runs out while B院, issued later, still has supply. A院's own superseded course is not read.
    assert need() == {"runout": "2026-12-21", "source": "started_days", "partial": False, "basis": earlier}
    # A temporary issue neither leads nor ends the other sources.
    _supply(db, actor, pid, "合成C院", "2026-12-11", 3, prescription_kind="temporary")
    assert need()["basis"] == earlier
    # Supply that was already out by the newest issue day was followed by it, and is not overdue.
    follow = _supply(db, actor, pid, "合成B院", "2026-12-21", 28)
    assert need() == {"runout": "2027-01-18", "source": "started_days", "partial": False, "basis": follow}
    assert latest != follow


def test_route_need_keeps_the_supply_of_another_source_behind_a_prescription_without_a_date(world):
    db, actor, pid = world
    earlier = _supply(db, actor, pid, "合成A院", "2026-12-01", 20)
    historical(db, {"patient_id": pid, "issued_on": "2026-12-10", "institution": "合成B院", "lines": [
        {"drug_name": "合成軟膏", "line_kind": "topical"}]}, actor=actor)
    # The newest prescription was not counted: the date is shown and a person still has to look.
    assert candidates.route_needs(db, [pid])[pid] == {
        "runout": "2026-12-21", "source": "started_days", "partial": True, "basis": earlier}
    corrected = supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2026-12-23",
                                   "reason": "合成の残薬", "basis_prescription_id": earlier},
                              actor=actor, registry=REGISTRY)["adjustment_id"]
    assert candidates.route_needs(db, [pid])[pid] == {
        "runout": "2026-12-23", "source": "adjusted", "partial": True, "basis": corrected}


def test_route_need_corrects_one_source_alone_and_discloses_uncounted_lines_of_another_source(world):
    db, actor, pid = world
    earlier = historical(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成A院", "lines": [
        {"drug_name": "合成薬日数なし", "started_on": "2026-12-01"},
        {"drug_name": "合成薬", "days": 20, "started_on": "2026-12-01"}]}, actor=actor)["prescription_id"]
    latest = _supply(db, actor, pid, "合成B院", "2026-12-10", 28)
    assert candidates.route_needs(db, [pid])[pid] == {
        "runout": "2026-12-21", "source": "started_days", "partial": True, "basis": earlier}

    def corrected(day, basis):
        return supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": day, "reason": "合成",
                                  "basis_prescription_id": basis}, actor=actor, registry=REGISTRY)["adjustment_id"]

    later = corrected("2026-12-28", latest)
    # B院's correction says nothing about A院, whose supply still runs out first.
    assert candidates.route_needs(db, [pid])[pid] == {
        "runout": "2026-12-21", "source": "started_days", "partial": True, "basis": earlier}
    corrected("2026-12-30", earlier)
    assert candidates.route_needs(db, [pid])[pid] == {
        "runout": "2026-12-28", "source": "adjusted", "partial": False, "basis": later}
