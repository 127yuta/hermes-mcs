"""Synthetic home visits, staff schedules, weekly counts, visit sheets and daily outputs."""
import json
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_facilities as facilities
import homecare_links as links
import homecare_schedule as schedule
import homecare_modules
import homecare_outputs
import homecare_records as records
import homecare_route as route
import homecare_store
import homecare_team as team
import homecare_visits as visits
import pharmacy_prescriptions as prescriptions
import mcs_local_chat as chat

import homecare_testkit
from homecare_testkit import REGISTRY, first_staff, patient, staff
from homecare_visit_testkit import rx_catalog as rx_catalog, visit_values
from rx_testkit import line as rx_line


def test_visits_are_validated_versioned_and_audited(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    for bad, fields in (({"kind": "nursing.visit"}, ["kind"]), ({"visit_date": "2026-13-01"}, ["visit_date"]),
                        ({"visit_date": "2026-02-30"}, ["visit_date"]),
                        ({"start_time": "25:00"}, ["start_time"]), ({"start_time": "10:00\n"}, ["start_time"]),
                        ({"start_time": "１０:００"}, ["start_time"]), ({"start_time": False}, ["start_time"]),
                        ({"status": "done"}, ["staff_id"]),
                        ({"patient_id": 999}, ["patient_id"]), ({"extra": 1}, ["values"]),
                        ({"kind": None}, ["kind"]), ({"kind": ["pharmacy.home_visit"]}, ["kind"]),
                        ({"kind": {"pharmacy.home_visit": 1}}, ["kind"])):
        with pytest.raises(records.InvalidFields) as error:
            visits.create(db, REGISTRY, visit_values(row["patient_id"]) | bad, actor=me["staff_id"])
        assert error.value.fields == fields
    later = visits.create(db, REGISTRY, visit_values(row["patient_id"], start_time="14:00"), actor=me["staff_id"])
    early = visits.create(db, REGISTRY, visit_values(row["patient_id"], start_time="09:30", staff_id=me["staff_id"]),
                          actor=me["staff_id"])
    assert [item["visit_id"] for item in visits.for_day(db, "2026-11-24")] == [early["visit_id"], later["visit_id"]]
    done = visits.update(db, REGISTRY, early["visit_id"], {"status": "done", "note": "合成の記録"},
                         expected_version=1, actor=me["staff_id"])
    assert done["status"] == "done" and done["version"] == 2 and done["staff_name"] == "合成 薬剤師"
    with pytest.raises(homecare_store.Conflict):
        visits.update(db, REGISTRY, early["visit_id"], {"note": "x"}, expected_version=1, actor=me["staff_id"])
    # A kind whose module was since disabled stays valid while it is left unchanged.
    kept = visits.update(db, homecare_modules.Registry([]), later["visit_id"], {"note": "合成"},
                         expected_version=1, actor=me["staff_id"])
    assert kept["kind"] == "pharmacy.home_visit"
    with pytest.raises(records.InvalidFields):
        visits.update(db, REGISTRY, early["visit_id"], {"patient_id": 2}, expected_version=2, actor=me["staff_id"])
    with pytest.raises(ValueError, match="actor_required"):
        visits.create(db, REGISTRY, visit_values(row["patient_id"]), actor=None)
    kinds = [r["kind"] for r in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'visit.%'")]
    assert kinds == ["visit.create", "visit.create", "visit.update", "visit.update"]


def test_days_count_a_week_of_visits_by_status_in_one_read(db, monkeypatch):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    for day, status in (("2026-11-30", "planned"), ("2026-11-30", "planned"), ("2026-11-30", "cancelled"),
                        ("2026-12-01", "done"), ("2026-12-06", "planned"), ("2026-12-07", "planned"),
                        ("2026-11-29", "planned")):  # the last two fall outside the week
        visits.create(db, REGISTRY, visit_values(row["patient_id"], visit_date=day, status=status,
                                                 staff_id=me["staff_id"]), actor=me["staff_id"])
    queries = []
    db.set_trace_callback(queries.append)
    week = homecare_api.read(db, "days", {"from": "2026-11-30"}, registry=REGISTRY, mcs_patients=lambda: [])
    db.set_trace_callback(None)
    assert len([q for q in queries if q.lstrip().upper().startswith("SELECT")]) == 1  # one grouped query
    zero = {"planned": 0, "done": 0, "cancelled": 0}
    assert week == {"days": [
        {"date": "2026-11-30", **zero, "planned": 2, "cancelled": 1}, {"date": "2026-12-01", **zero, "done": 1},
        *({"date": f"2026-12-0{n}", **zero} for n in range(2, 6)), {"date": "2026-12-06", **zero, "planned": 1}]}
    visits.create(db, REGISTRY, visit_values(row["patient_id"], visit_date="2026-11-30"), actor=me["staff_id"])
    params = chat.hc._read_params("days", "from=2026-11-30&view=staff")
    queries.clear()
    db.set_trace_callback(queries.append)
    try:
        split = homecare_api.read(db, "days", params, registry=REGISTRY, mcs_patients=lambda: [])["days"]
    finally:
        db.set_trace_callback(None)
    assert len([q for q in queries if q.lstrip().upper().startswith("SELECT")]) == 1
    member = str(me["staff_id"])
    assert split[0] == {"date": "2026-11-30", "planned": 3, "done": 0, "cancelled": 1,
                        "by_staff": {member: {"planned": 2, "cancelled": 1}, "none": {"planned": 1}}}
    assert split[1]["by_staff"] == {member: {"done": 1}}
    assert split[2]["by_staff"] == {}
    badge = homecare_api.read(db, "days", {**params, "view": "badge"}, registry=REGISTRY, mcs_patients=list)
    assert badge["days"] == [{"date": "2026-11-30", "planned": 3, "done": 0, "cancelled": 1}]
    assert visits.week(db, "9999-12-31", days=1) == [{"date": "9999-12-31", **zero}]
    for bad in ({}, {"from": "2026-02-30"}, {"from": "2026/11/30"}, {"from": ["2026-11-30"]},
                {"from": "9999-12-30"}):  # a week running past the last representable day
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(db, "days", bad, registry=REGISTRY, mcs_patients=lambda: [])


def test_week_counts_follow_the_patient_scope_including_an_empty_scope(db):
    actor = first_staff(db)["staff_id"]
    day = visits.site_today()
    ids = [patient(db, actor, name=name)["patient_id"] for name in ("合成 一", "合成 二", "合成 三")]
    for i, status in ((0, "planned"), (1, "planned"), (1, "done"), (2, "cancelled")):
        visits.create(db, REGISTRY, visit_values(ids[i], visit_date=day, status=status, staff_id=actor), actor=actor)
    with db:
        for target in ids[:2]:
            db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) VALUES(?,?,?,0,?)",
                       (target, actor, "pharmacy.primary_pharmacist", actor))

    def first_day(scope, **kwargs):
        params = {"from": day, "scope": scope, **kwargs}
        return homecare_api.read(db, "days", params, registry=REGISTRY, mcs_patients=lambda: [])["days"][0]

    assert first_day("home") == {"date": day, "planned": 2, "done": 1, "cancelled": 1}
    assert first_day("mine", actor=str(actor)) == {"date": day, "planned": 2, "done": 1, "cancelled": 0}
    assert first_day("mine", actor=str(actor), view="staff")["by_staff"] == {str(actor): {"planned": 2, "done": 1}}
    assert first_day("facility:1", view="staff")["by_staff"] == {}
    assert first_day("facility:1") == {"date": day, "planned": 0, "done": 0, "cancelled": 0}
    with pytest.raises(ValueError, match="actor_required"):
        first_day("mine")


def test_week_fetches_only_the_selected_patients_groups_and_keeps_staff_order(db):
    actor = first_staff(db)["staff_id"]
    other, selected = (patient(db, actor, name=name)["patient_id"] for name in ("合成 一", "合成 二"))
    start = "2028-02-29"
    for pid, day, status, member in (
            (other, start, "planned", actor), (selected, "2028-02-28", "planned", actor),
            (selected, start, "planned", None), (selected, start, "planned", actor),
            (selected, start, "planned", actor), (selected, "2028-03-06", "done", actor),
            (selected, "2028-03-06", "cancelled", actor), (selected, "2028-03-07", "planned", actor)):
        values = visit_values(pid, visit_date=day, status=status, staff_id=member)
        visits.create(db, REGISTRY, values, actor=actor)

    # Count groups crossing from SQLite into Python, independently of the query plan or elapsed time.
    reads = []

    def execute(sql, params):
        rows = db.execute(sql, params).fetchall()
        reads.append(len(rows))
        return rows

    observed = SimpleNamespace(execute=execute)
    for scope in ({selected}, frozenset({selected})):
        days = visits.week(observed, start, patients_on=lambda _day, scope=scope: scope, by_staff=True)
        assert days[0] == {"date": start, "planned": 3, "done": 0, "cancelled": 0,
                           "by_staff": {"none": {"planned": 1}, str(actor): {"planned": 2}}}
        assert list(days[0]["by_staff"]) == ["none", str(actor)]
        assert days[-1] == {"date": "2028-03-06", "planned": 0, "done": 1, "cancelled": 1,
                            "by_staff": {str(actor): {"cancelled": 1, "done": 1}}}
    for scope in (set(), frozenset()):
        assert visits.week(observed, start, patients_on=lambda _day, scope=scope: scope, days=1) == [
            {"date": start, "planned": 0, "done": 0, "cancelled": 0}]
    assert reads == [4, 4, 0, 0]
    with pytest.raises(ValueError, match="bad_request"):
        visits.week(db, "9999-12-31", patients_on=lambda _day: set())

    # With several selected patients the first patient's staff appear first, unlike an unrestricted read.
    both = visits.week(db, start, patients_on=lambda _day: {other, selected}, by_staff=True)
    assert list(both[0]["by_staff"]) == [str(actor), "none"]
    assert list(visits.week(db, start, by_staff=True)[0]["by_staff"]) == ["none", str(actor)]


def test_week_keeps_python_membership_for_nonstandard_patient_scopes(db):
    actor, pid = homecare_testkit.staff_and_patient(db)
    visits.create(db, REGISTRY, visit_values(pid), actor=actor)

    class Excluded(set):
        def __contains__(self, item):
            return False

    for scope in ({str(pid)}, {2**63}, {0}, {-1}, {True}, {float(pid)}, [pid], {pid, "2"}, Excluded({pid})):
        first = visits.week(db, "2026-11-24", patients_on=lambda _day, scope=scope: scope)[0]
        assert first["planned"] == int(pid in scope)


def test_week_applies_each_days_own_patient_scope(db):
    """A scope that differs by day, or is absent on one of them, never counts a visit outside that day's scope."""
    actor = first_staff(db)["staff_id"]
    first, second = (patient(db, actor, name=name)["patient_id"] for name in ("合成 一", "合成 二"))
    days = ["2028-02-28", "2028-02-29", "2028-03-01"]
    for day in days:
        for pid in (first, second):
            visits.create(db, REGISTRY, visit_values(pid, visit_date=day, status="planned", staff_id=actor), actor=actor)
    scopes = {days[0]: {first}, days[1]: None, days[2]: {first, second}}
    counted = visits.week(db, days[0], days=3, patients_on=scopes.get)
    assert [row["planned"] for row in counted] == [1, 2, 2]
    scopes = {days[0]: {first}, days[1]: {second}, days[2]: set()}
    assert [row["planned"] for row in visits.week(db, days[0], days=3, patients_on=scopes.get)] == [1, 1, 0]


def test_patient_list_shows_each_patients_next_planned_visit_from_today(db, monkeypatch):
    me = first_staff(db)
    busy, idle, lapsed = (patient(db, me["staff_id"], name=name, kana=kana)
                          for name, kana in (("合成 一郎", "ア"), ("合成 二郎", "イ"), ("合成 三郎", "ウ")))
    plan = lambda row, day, **extra: visits.create(  # noqa: E731
        db, REGISTRY, visit_values(row["patient_id"], visit_date=day, **extra), actor=me["staff_id"])
    plan(busy, "2026-11-25", start_time="09:00")
    plan(busy, "2026-11-24")                        # untimed comes after a timed visit on the same day
    plan(busy, "2026-11-24", start_time="15:00")
    plan(busy, "2026-11-24", start_time="11:00", status="cancelled")
    plan(busy, "2026-11-20", start_time="08:00")    # overdue: not a next visit
    plan(lapsed, "2026-11-23", status="done", staff_id=me["staff_id"])
    plan(lapsed, "2026-11-22")
    monkeypatch.setattr(visits, "site_today", lambda: "2026-11-24")
    queries = []
    db.set_trace_callback(queries.append)
    rows = homecare_api.read(db, "patients", {}, registry=REGISTRY, mcs_patients=lambda: [])["items"]
    db.set_trace_callback(None)
    assert {row["patient_id"]: row["next_visit"] for row in rows} == {
        busy["patient_id"]: {"visit_date": "2026-11-24", "start_time": "15:00"},
        idle["patient_id"]: None, lapsed["patient_id"]: None}
    assert len([q for q in queries if "FROM visits" in q]) == 1  # one query for every patient


def test_a_days_visits_carry_the_patients_caution_note(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"], caution_note="合成の注意")
    visits.create(db, REGISTRY, visit_values(row["patient_id"]), actor=me["staff_id"])
    items = homecare_api.read(db, "visits", {"date": "2026-11-24"}, registry=REGISTRY, mcs_patients=lambda: [])
    assert [item["caution_note"] for item in items["items"]] == ["合成の注意"]


def test_a_done_visit_by_staff_who_since_left_can_still_be_corrected(db):
    me = first_staff(db)
    left = staff(db, me["staff_id"], name="合成 退職者", codes=("pharmacy.pharmacist",))
    row = patient(db, me["staff_id"])
    made = visits.create(db, REGISTRY, visit_values(row["patient_id"], staff_id=left["staff_id"], status="done"),
                         actor=me["staff_id"])
    records.update(db, "staff", left["staff_id"], {"active": False}, expected_version=1, actor=me["staff_id"],
                   registry=REGISTRY)
    fixed = visits.update(db, REGISTRY, made["visit_id"], {"note": "合成の訂正"}, expected_version=1,
                          actor=me["staff_id"])
    assert fixed["staff_id"] == left["staff_id"] and fixed["note"] == "合成の訂正"
    other = visits.create(db, REGISTRY, visit_values(row["patient_id"]), actor=me["staff_id"])
    with pytest.raises(records.InvalidFields) as error:  # a new choice of staff must still be active
        visits.update(db, REGISTRY, other["visit_id"], {"staff_id": left["staff_id"]}, expected_version=1,
                      actor=me["staff_id"])
    assert error.value.fields == ["staff_id"]


def test_visit_create_tx_rejects_non_integer_round_ids_before_the_round_lookup(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    for bad_round in ([1], {"x": 1}, "1", True):
        with pytest.raises(records.InvalidFields) as error:
            with homecare_store.transaction(db):
                visits.create_tx(db, REGISTRY, visit_values(row["patient_id"], round_id=bad_round), actor=me["staff_id"])
        assert error.value.fields == ["round_id"]


def test_only_pharmacists_record_a_home_visit_as_done_while_clerks_plan_deliver_and_enter_prescriptions(db, rx_catalog):
    me = first_staff(db)
    clerk = staff(db, me["staff_id"])
    row = patient(db, me["staff_id"])
    planned = visits.create(db, REGISTRY, visit_values(row["patient_id"], staff_id=me["staff_id"]), actor=clerk["staff_id"])
    for actor, staff_id in ((clerk, me), (me, clerk)):  # the writer and the visitor both need the qualification
        with pytest.raises(ValueError, match="visit_not_qualified"):
            visits.update(db, REGISTRY, planned["visit_id"], {"status": "done", "staff_id": staff_id["staff_id"]},
                          expected_version=1, actor=actor["staff_id"])
    done = visits.update(db, REGISTRY, planned["visit_id"], {"status": "done"}, expected_version=1, actor=me["staff_id"])
    with pytest.raises(ValueError, match="visit_not_qualified"):  # a clerk does not rewrite the clinical record
        visits.update(db, REGISTRY, done["visit_id"], {"note": "合成"}, expected_version=2, actor=clerk["staff_id"])
    with pytest.raises(ValueError, match="visit_not_qualified"):  # nor cancels a visit that took place
        visits.update(db, REGISTRY, done["visit_id"], {"status": "cancelled"}, expected_version=2,
                      actor=clerk["staff_id"])
    delivered = visits.create(db, REGISTRY, visit_values(row["patient_id"], kind="pharmacy.delivery", status="done",
                                                         staff_id=clerk["staff_id"]), actor=clerk["staff_id"])
    assert delivered["status"] == "done"
    rx = prescriptions.create(db, {"patient_id": row["patient_id"], "issued_on": "2026-11-20",
                                   "lines": [rx_line("合成錠A", days=14)]}, actor=clerk["staff_id"])
    assert rx["lines"][0]["drug_name"] == "合成錠A"
    assert REGISTRY.describe()["done_requires"]["pharmacy.home_visit"] == ["pharmacy.pharmacist"]
    assert "pharmacy.delivery" not in REGISTRY.describe()["done_requires"]
    assert REGISTRY.describe()["visit_kinds"]["pharmacy.emergency_visit"] == "緊急の訪問"


def test_staff_without_qualifications_can_be_registered_but_never_complete_or_hold_a_clinical_role(db):
    me = first_staff(db, qualifications=[])  # the first administrator, as the enrollment link creates it
    assert me["qualifications"] == [] and me["admin"] == 1
    helper = staff(db, me["staff_id"], name="合成 補助", codes=())
    assert helper["qualifications"] == []
    pharmacist = staff(db, me["staff_id"], name="合成 薬剤師二", codes=("pharmacy.pharmacist",))
    row = patient(db, me["staff_id"])
    planned = visits.create(db, REGISTRY, visit_values(row["patient_id"], staff_id=pharmacist["staff_id"]),
                            actor=me["staff_id"])
    for actor, visitor in ((me, pharmacist), (pharmacist, helper)):  # neither the writer nor the visitor is exempt
        with pytest.raises(ValueError, match="visit_not_qualified"):
            visits.update(db, REGISTRY, planned["visit_id"], {"status": "done", "staff_id": visitor["staff_id"]},
                          expected_version=1, actor=actor["staff_id"])
    for member in (me, helper):
        with pytest.raises(ValueError, match="not_qualified"):
            team.assign(db, REGISTRY, row["patient_id"], member["staff_id"], "pharmacy.primary_pharmacist",
                        expected_assignments=[], actor=me["staff_id"])
    assert db.execute("SELECT count(*) FROM care_team").fetchone()[0] == 0
    done = visits.update(db, REGISTRY, planned["visit_id"], {"status": "done"}, expected_version=1,
                         actor=pharmacist["staff_id"])
    assert done["status"] == "done"


def test_visit_sheet_and_module_routes_go_through_the_core_api(db, monkeypatch, rx_catalog):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    links.link(db, row["patient_id"], 11, actor=me["staff_id"])
    scope = lambda: [{"project_id": 11, "patient_name": "合成 花子"}]  # noqa: E731
    write = lambda op, body: homecare_api.write(db, op, {"actor": me["staff_id"], **body}, registry=REGISTRY,  # noqa: E731
                                                allowed=None, mcs_patients=scope)
    write("visit.create", {"values": visit_values(row["patient_id"], visit_date="2026-11-30")})
    write("visit.create", {"values": visit_values(row["patient_id"], visit_date="2026-11-10")})  # overdue plan
    for day in range(1, 61):  # many later plans must not push the latest done visit out of the sheet
        write("visit.create", {"values": visit_values(row["patient_id"], visit_date=f"2027-{1 + day // 28:02d}-"
                                                                            f"{1 + day % 28:02d}")})
    done = write("visit.create", {"values": visit_values(row["patient_id"], visit_date="2026-11-01",
                                                         staff_id=me["staff_id"], status="done")})
    write("pharmacy/prescription.create", {"values": {"patient_id": row["patient_id"], "issued_on": "2026-11-20",
                                                      "lines": [rx_line("合成錠A", days=14)]}})
    assert homecare_api.read(db, "sheet", {"patient": str(row["patient_id"])}, registry=REGISTRY,
                             mcs_patients=scope)["patient"]["patient_id"] == row["patient_id"]
    sheet = homecare_api.sheet(db, row["patient_id"], registry=REGISTRY, mcs_patients=scope, today="2026-11-20")
    assert [item["visit_date"] for item in sheet["next_visits"]] == ["2026-11-30", "2027-01-02", "2027-01-03"]
    assert sheet["recent_visits"][0]["visit_id"] == done["record"]["visit_id"]
    assert sheet["modules"]["pharmacy"]["prescriptions"][0]["lines"][0]["drug_name"] == "合成錠A"
    # 2026-11-01 with no start time: from the start of that day in Japan.
    assert sheet["mcs"] == {"project_id": 11, "patient_name": "合成 花子", "since": 1793458800, "kind": "patient_room",
                            "since_visit": {"visit_id": done["record"]["visit_id"], "visit_date": "2026-11-01",
                                            "kind": "pharmacy.home_visit", "start_time": None, "actual_start_time": None}}
    outside = homecare_api.read(db, "sheet", {"patient": str(row["patient_id"])}, registry=REGISTRY,
                                mcs_patients=lambda: [])
    assert outside["mcs"] == {"project_id": None, "patient_name": None, "since": None, "kind": None}
    listed = homecare_api.read(db, "pharmacy/prescriptions", {"patient": str(row["patient_id"])},
                               registry=REGISTRY, mcs_patients=scope)
    assert len(listed["items"]) == 1 and listed["more"] is False
    monkeypatch.setattr(homecare_api.visits, "site_today", lambda: "2026-11-20")
    first = homecare_api.read(db, "visits", {"patient": str(row["patient_id"])}, registry=REGISTRY, mcs_patients=scope)
    assert len(first["items"]) == 50 and first["more"] is True
    # The first page names the next plan from today on (the overdue 11-10 plan is not next), even on another day.
    assert first["next_visit"] == {"visit_date": "2026-11-30", "start_time": None}
    assert homecare_api.read(db, "visits", {"patient": str(row["patient_id"]), "on": "2026-11-01"}, registry=REGISTRY,
                             mcs_patients=scope)["next_visit"]["visit_date"] == "2026-11-30"
    monkeypatch.setattr(homecare_api.visits, "site_today", lambda: "2028-01-01")
    assert homecare_api.read(db, "visits", {"patient": str(row["patient_id"])}, registry=REGISTRY,
                             mcs_patients=scope)["next_visit"] is None
    rest = homecare_api.read(db, "visits", {"patient": str(row["patient_id"]), "offset": "50"}, registry=REGISTRY,
                             mcs_patients=scope)
    # The next page carries on where the first stopped: no gap, no repeat, however long the history.
    assert len(rest["items"]) == 13 and rest["more"] is False
    assert {v["visit_id"] for v in first["items"]}.isdisjoint(v["visit_id"] for v in rest["items"])
    assert first["history_revision"] == rest["history_revision"] == "63"
    assert homecare_api.read(db, "visits", {"patient": str(row["patient_id"]), "offset": "5000"}, registry=REGISTRY,
                             mcs_patients=scope) == {"items": [], "more": False, "history_revision": "63"}
    for offset in ("-1", "x", "1.5"):
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(db, "visits", {"patient": str(row["patient_id"]), "offset": offset}, registry=REGISTRY,
                              mcs_patients=scope)
    for path in ("nursing/visits", "core/visits", "pharmacy/unknown"):
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(db, path, {"patient": "1"}, registry=REGISTRY, mcs_patients=scope)


def test_route_settings_must_be_a_json_object(tmp_path):
    path = tmp_path / "route.json"
    for text in ("[]", "not json"):
        path.write_text(text)
        path.chmod(0o600)
        with pytest.raises(SystemExit, match="JSON object"):
            route.RouteSettings(path)


def test_visit_proposal_keeps_all_filters_without_expanding_other_queries(db):
    query = "day=2027-01-18&depart_time=10%3A30&staff=2&kind=pharmacy.home_visit&patients=1,3&scope=facility%3A1&actor=1"
    with pytest.raises(ValueError, match="^stale_client$"):
        chat.hc._read_params("visit-proposal", query)
    for endpoint, extra in (("patients", ""), ("visit-proposal", "&staff=5"), ("visit-proposal", "&mystery=a")):
        with pytest.raises(ValueError):
            chat.hc._read_params(endpoint, query + extra)

    actor = first_staff(db)["staff_id"]
    assignee = staff(db, actor, name="合成 担当", codes=("pharmacy.pharmacist",))["staff_id"]
    a, outside, b = [patient(db, actor, name=f"合成 {i}")["patient_id"] for i in range(3)]
    fid = facilities.create_facility(db, {"name": "合成施設", "address": "合成住所"}, actor=actor)["facility_id"]
    day = "2027-01-18"
    for pid in (a, b):
        facilities.start_residency(db, {"patient_id": pid, "facility_id": fid, "started_on": day}, actor=actor)

    def post(op, **values):
        return homecare_api.write(db, op, {"actor": actor, **values}, registry=REGISTRY, allowed=None)

    target = {"date": day, "population": "patients", "target": f"f-{fid}"}
    point = post("route.location", **target)
    post("route.location.save", **target, expected_version=point["version"], purpose="entrance",
         position=[135.01, 34.01], confirmed=True)
    filters = {"day": day, "depart_time": "10:30", "staff": assignee, "kind": "pharmacy.home_visit", "scope": f"facility:{fid}"}
    proposal = post("visit-proposal.preview", **filters, patient_ids=[a, b])["proposal"]
    assert (proposal["staff_id"], proposal["day"], proposal["kind"]) == (assignee, day, filters["kind"])
    assert [item["patient_id"] for item in proposal["items"]] == [a, b]
    assert proposal["items"][0]["start_time"] == "10:30"
    with pytest.raises(ValueError, match="^bad_scope$"):
        post("visit-proposal.preview", **filters, patient_ids=[a, outside])


def test_staff_events_share_the_day_and_block_visit_times_as_warnings(db):
    me = first_staff(db)
    actor = me["staff_id"]
    leave = schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.leave", "event_date": "2026-06-15",
                                           "all_day": True, "title": "合成の休み"}, actor=actor)
    meeting = schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.meeting", "event_date": "2026-06-16",
                                             "start_time": "10:00", "end_time": "11:00", "title": "合成会議"}, actor=actor)
    day = schedule.for_day(db, "2026-06-16")
    assert [row["title"] for row in day["events"]] == [meeting["title"]]
    target = patient(db, actor)
    answer = homecare_api.write(db, "visit.create", {"actor": actor, "values": {
        "patient_id": target["patient_id"], "staff_id": actor, "kind": "pharmacy.home_visit",
        "visit_date": "2026-06-16", "start_time": "10:30"}}, registry=REGISTRY, allowed=None, mcs_patients=list)
    assert answer["warnings"] == [{"code": "staff_unavailable", "event_id": meeting["event_id"],
                                   "kind": "core.meeting", "label": "会議", "title": "合成会議"}]
    answer = homecare_api.write(db, "visit.create", {"actor": actor, "values": {
        "patient_id": target["patient_id"], "staff_id": actor, "kind": "pharmacy.home_visit",
        "visit_date": "2026-06-15", "start_time": "10:30"}}, registry=REGISTRY, allowed=None, mcs_patients=list)
    assert answer["warnings"][0]["event_id"] == leave["event_id"]
    changed = schedule.update(db, REGISTRY, meeting["event_id"], {"title": "合成の定期会議"},
                              expected_version=meeting["version"], actor=actor)
    assert changed["title"] == "合成の定期会議" and changed["version"] == meeting["version"] + 1
    with pytest.raises(homecare_store.Conflict):
        schedule.update(db, REGISTRY, meeting["event_id"], {"title": "古い画面"}, expected_version=meeting["version"], actor=actor)


def test_core_event_kinds_work_without_an_occupation_module(tmp_path):
    registry = homecare_modules.Registry([])
    connection = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    me = records.create(connection, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]},
                        actor=None, registry=registry)
    made = schedule.create(connection, registry, {"staff_id": me["staff_id"], "kind": "core.training",
                                                  "event_date": "2026-06-15", "start_time": "13:00", "end_time": "14:00",
                                                  "title": "合成研修"}, actor=me["staff_id"])
    assert made["kind"] == "core.training" and "pharmacy.counter_shift" not in registry.event_kinds
    connection.close()


def test_daily_visit_output_is_audited_csv_safe_and_print_returns_rows_for_the_page(db):
    me = first_staff(db)
    actor = me["staff_id"]
    row = patient(db, actor, name="=合成 花子", address="東京都合成区1-2-3")
    visits.create(db, REGISTRY, {"patient_id": row["patient_id"], "staff_id": actor, "kind": "pharmacy.home_visit",
                                 "visit_date": "2026-06-15", "start_time": "10:00"}, actor=actor)
    answer = homecare_api.write(db, "output", {"actor": actor, "report": "daily-visits", "format": "csv",
                                               "fieldset": "address", "scope": {"date": "2026-06-15"}},
                                registry=REGISTRY, allowed=None, mcs_patients=list)
    assert answer.mime == "text/csv; charset=utf-8" and answer.headers[0][0] == "Content-Disposition"
    text = answer.data.decode("utf-8-sig")
    assert "'=合成 花子" in text and "東京都合成区1-2-3" in text
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=actor)
    unit = facilities.create_unit(db, {"facility_id": facility["facility_id"], "name": "北棟"}, actor=actor)
    facilities.start_residency(db, {"patient_id": row["patient_id"], "facility_id": facility["facility_id"],
                                    "unit_id": unit["unit_id"], "started_on": "2026-06-01", "room_label": "101"}, actor=actor)
    answer = homecare_api.write(db, "output", {"actor": actor, "report": "daily-visits", "format": "csv",
                                               "scope": {"date": "2026-06-15"}}, registry=REGISTRY, allowed=None,
                                mcs_patients=list)
    assert "合成施設 / 北棟 / 101" in answer.data.decode("utf-8-sig")
    logged = db.execute("SELECT report,format,fieldset,row_count,scope_json FROM output_events").fetchone()
    assert tuple(logged[:4]) == ("daily-visits", "csv", "address", 1)
    assert json.loads(logged[4]) == {"date": "2026-06-15", "staff_id": None}

    printed = homecare_api.write(db, "output", {"actor": actor, "report": "daily-visits", "format": "print",
                                                "fieldset": "standard", "scope": {"date": "2026-06-15"}},
                                 registry=REGISTRY, allowed=None, mcs_patients=list)
    assert printed == {"title": "その日の訪問の一覧", "date": "2026-06-15", "columns": list(homecare_outputs.FIELDSETS["standard"]),
                       "rows": [["10:00", "=合成 花子", "定期の訪問", "予定", "合成 薬剤師", "合成施設 / 北棟 / 101"]], "count": 1}
    assert db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 3


def test_output_rendering_failure_leaves_no_output_record(db):
    me = first_staff(db)
    actor = me["staff_id"]
    row = patient(db, actor, name="合成😀花子")
    visits.create(db, REGISTRY, {"patient_id": row["patient_id"], "kind": "pharmacy.home_visit",
                                 "visit_date": "2026-06-15"}, actor=actor)
    with pytest.raises(ValueError, match="output_unencodable"):
        homecare_api.write(db, "output", {"actor": actor, "report": "daily-visits", "format": "csv",
                                          "encoding": "cp932", "scope": {"date": "2026-06-15"}},
                           registry=REGISTRY, allowed=None, mcs_patients=list)
    assert db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 0
