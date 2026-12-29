"""相手ごとの予定表: 患者向け・施設向けの固定の組、要約ハッシュ、食い違いの一覧 — 完全合成。"""
import pytest

import homecare_catalog
import homecare_records
import homecare_recipient_schedules as recipient_schedules
import homecare_store
import homecare_testkit
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db, name="合成 職員")


def _month():
    return homecare_visits.site_today()[:7]


def test_preview_binds_shown_schedule_recipient_and_handover_version(world):
    import homecare_api
    from local_chat_homecare import _read_params

    db, actor, pid = world
    day = homecare_visits.site_today()
    target = {"recipient_type": "patient", "recipient_id": pid, "month": day[:7], "scope": "home"}
    query = f"preview=1&scope=home&actor={actor}&month={day[:7]}&recipient_type=patient&recipient_id={pid}"

    def preview():
        return homecare_api.read(db, "recipient-schedule", _read_params("recipient-schedule", query),
                                 registry=REGISTRY, mcs_patients=list)

    def write(op, view, **args):
        return homecare_api.write(db, op, {"actor": actor, "scope": "home", "expected_preview": view["revision"], **args},
                                  registry=REGISTRY, allowed=None, mcs_patients=list)

    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": day, "start_time": "09:00", "status": "planned"}, actor=actor)
    first = preview()
    assert first["issued_at"] is None and first["handovers"] == []
    assert not db.execute("SELECT 1 FROM output_events").fetchone()
    homecare_visits.update(db, REGISTRY, visit["visit_id"], {"start_time": "10:00"},
                           expected_version=visit["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict):
        write("recipient-schedule.issue", first, **target)  # Same time band, different exact time.
    second = preview()
    homecare_records.update(db, "patient", pid, {"name": "合成 改名後"}, expected_version=1, actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict):
        write("recipient-schedule.issue", second, **target)
    assert not db.execute("SELECT 1 FROM output_events").fetchone()
    third = preview()
    write("recipient-schedule.issue", third, **target)
    with pytest.raises(homecare_store.Conflict):
        write("recipient-schedule.issue", third, **target)
    values = {"recipient_type": "patient", "recipient_id": pid, "month": day[:7],
              "method": "board", "handed_on": day, "note": "合成メモ"}
    before = preview()
    entry = write("handover.record", before, values=values)["record"]
    with pytest.raises(homecare_store.Conflict):
        write("handover.record", before, values=values)
    now = preview()
    assert now["handovers"][0]["method"] == "board" and "note" not in now["handovers"][0]
    write("handover.reverse", now, id=entry["handover_id"])
    assert preview()["handovers"][0]["reversed"]
    assert db.execute("SELECT count(*) FROM schedule_handovers").fetchone()[0] == 2
    with pytest.raises(ValueError):
        _read_params("recipient-schedule", query.replace("scope=home", "unknown=home"))


def test_organization_preview_excludes_future_links_and_counts_each_visit_once(world):
    import datetime
    import homecare_organizations as organizations

    db, actor, pid = world
    date = homecare_visits.site_today()
    tomorrow = (datetime.date.fromisoformat(date) + datetime.timedelta(days=1)).isoformat()
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)

    def link(role, start):
        with homecare_store.transaction(db):
            organizations.link_tx(db, {"patient_id": pid, "organization_id": org["organization_id"],
                                        "relation": role, "started_on": start}, actor=actor)

    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": date, "start_time": "10:00", "status": "planned"}, actor=actor)
    link("physician", tomorrow)
    args = (db, REGISTRY, "organization", org["organization_id"], date[:7])
    assert recipient_schedules.rows(*args) == []
    link("caremanager", date)
    link("other", date)
    assert len(recipient_schedules.rows(*args)) == 1
    with pytest.raises(homecare_store.Conflict):
        recipient_schedules.preview(*args, scope="home", actor=actor)


def test_patient_schedule(world):
    db, actor, pid = world
    month = _month()
    day = f"{month}-15"
    if day < homecare_visits.site_today():
        day = homecare_visits.site_today()
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    rows = recipient_schedules.rows(db, REGISTRY, "patient", pid, month)
    assert rows and rows[0]["time_band"] == "午前" and rows[0]["staff"] == "合成 職員"
    digest = recipient_schedules._hash(rows)
    assert "合成" not in digest


def test_issue_and_stale(world):
    db, actor, pid = world
    month = _month()
    day = homecare_visits.site_today()
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    issued = recipient_schedules.issue(db, REGISTRY, "patient", pid, month, actor=actor)
    assert issued["rows"] and recipient_schedules.stale(db, REGISTRY, month) == []
    summary = db.execute("SELECT output_id FROM schedule_output_summaries WHERE recipient_id=?", (pid,)).fetchone()
    output = db.execute("SELECT report FROM output_events WHERE output_id=?", (summary["output_id"],)).fetchone()
    assert output["report"] == "schedule-patient"
    # 予定を変えると食い違いの一覧に出る
    homecare_visits.update(db, REGISTRY, visit["visit_id"], {"start_time": "14:00"},
                           expected_version=visit["version"], actor=actor)
    stale = recipient_schedules.stale(db, REGISTRY, month)
    assert any(row["recipient_type"] == "patient" and row["recipient_id"] == pid for row in stale)


def test_facility_schedule_excludes_other_residents(world):
    db, actor, pid = world
    month = _month()
    day = homecare_visits.site_today()
    other = homecare_records.create(db, "patient", {"name": "別の 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    import homecare_facilities as facilities
    fid = facilities.create_facility(db, {"name": "合成 施設"}, actor=actor)["facility_id"]
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,?)", (pid, fid, "2020-01-01"))
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    homecare_visits.create(db, REGISTRY, {"patient_id": other, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "11:00", "status": "planned"}, actor=actor)
    rows = recipient_schedules.rows(db, REGISTRY, "facility", fid, month)
    assert len(rows) == 1 and rows[0]["resident"] == "合成 患者"


def test_organization_schedule_excludes_ended(world):
    db, actor, pid = world
    month = _month()
    day = homecare_visits.site_today()
    import homecare_organizations as organizations
    import homecare_store
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": pid, "organization_id": org["organization_id"],
                                   "relation": "physician", "started_on": "2020-01-01"}, actor=actor)
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    rows = recipient_schedules.rows(db, REGISTRY, "organization", org["organization_id"], month)
    assert len(rows) == 1
    # 関係が終わると載らない
    link = db.execute("SELECT link_id,version FROM patient_organizations WHERE patient_id=?", (pid,)).fetchone()
    with homecare_store.transaction(db):
        organizations.end_link_tx(db, link["link_id"], "2020-06-01", expected_version=link["version"], actor=actor)
    assert recipient_schedules.rows(db, REGISTRY, "organization", org["organization_id"], month) == []


def test_facility_and_organization_schedules_leave_out_errands(world):
    import homecare_facilities as facilities
    import homecare_organizations as organizations

    db, actor, pid = world
    day = homecare_visits.site_today()
    fid = facilities.create_facility(db, {"name": "合成 施設"}, actor=actor)["facility_id"]
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,?)", (pid, fid, "2020-01-01"))
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)["organization_id"]
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": pid, "organization_id": org, "relation": "physician",
                                   "started_on": "2020-01-01"}, actor=actor)

    def book(kind, start_time):
        return homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": kind, "visit_date": day,
                                                     "start_time": start_time, "status": "planned"}, actor=actor)["visit_id"]

    listed = [book("pharmacy.home_visit", "09:00"), book("pharmacy.delivery", "10:00")]
    targets = (("facility", fid), ("organization", org))
    for target in targets:
        recipient_schedules.issue(db, REGISTRY, *target, day[:7], actor=actor)
    errands = [kind for kind in REGISTRY.visit_kinds if homecare_visits.is_errand(kind)]
    assert "pharmacy.task.collection" in errands and "pharmacy.task.correction" in errands
    for kind in errands:
        book(kind, "15:00")
    for target in targets:
        assert [row["visit_id"] for row in recipient_schedules.rows(db, REGISTRY, *target, day[:7])] == listed
    assert recipient_schedules.stale(db, REGISTRY, day[:7]) == []


def test_schedule_precheck_binds_source_change_same_name_and_audit_receipt(world):
    import json
    import homecare_api
    from homecare_document_contract import ContractError

    db, actor, pid = world
    day = homecare_visits.site_today()
    month = day[:7]
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    first = recipient_schedules.preview(db, REGISTRY, "patient", pid, month, actor=actor)
    assert first["review"]["output_kind"] == "schedule-patient"
    assert first["review"]["issues"] == [] and len(first["review"]["digest"]) == 64

    # First issue succeeds with the bound review digest and records audit metadata without duplicating names/text.
    homecare_api.write(
        db, "recipient-schedule.issue",
        {"actor": actor, "recipient_type": "patient", "recipient_id": pid, "month": month,
         "expected_preview": first["revision"], "expected_check": first["review"]["digest"]},
        registry=REGISTRY, allowed=None, mcs_patients=list,
    )
    # Changing the visit after issuing raises source_changed and requires explicit confirmation.
    homecare_visits.update(db, REGISTRY, visit["visit_id"], {"start_time": "15:00"},
                           expected_version=visit["version"], actor=actor)
    second = recipient_schedules.preview(db, REGISTRY, "patient", pid, month, actor=actor)
    assert [issue["kind"] for issue in second["review"]["issues"]] == ["source_changed"]
    assert second["review"]["digest"] != first["review"]["digest"]

    # Missing check, wrong/extra kinds, or stale digest are all refused with no output record written.
    before_outputs = db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0]
    with pytest.raises(ContractError, match="check_required"):
        recipient_schedules.issue(db, REGISTRY, "patient", pid, month, actor=actor, expected=second["revision"])
    with pytest.raises(ContractError, match="check_required"):
        recipient_schedules.issue(db, REGISTRY, "patient", pid, month, actor=actor, expected=second["revision"],
                                  expected_check=second["review"]["digest"], checked={"kinds": ["party"], "rows": {}})
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        recipient_schedules.issue(db, REGISTRY, "patient", pid, month, actor=actor, expected=second["revision"],
                                  expected_check=first["review"]["digest"], checked={"kinds": ["source_changed"], "rows": {}})
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == before_outputs

    # Confirming source_changed issues the updated schedule and stores only counts/kinds/version in output_events.
    homecare_api.write(
        db, "recipient-schedule.issue",
        {"actor": actor, "recipient_type": "patient", "recipient_id": pid, "month": month,
         "expected_preview": second["revision"], "expected_check": second["review"]["digest"],
         "checked": {"kinds": ["source_changed"], "rows": {}}},
        registry=REGISTRY, allowed=None, mcs_patients=list,
    )
    logged_scope = json.loads(db.execute(
        "SELECT scope_json FROM output_events ORDER BY output_id DESC LIMIT 1"
    ).fetchone()[0])
    assert logged_scope["review"]["n"] == {"source_changed": 1}
    assert logged_scope["review"]["ok"] == ["source_changed"]
    assert "合成 患者" not in json.dumps(logged_scope, ensure_ascii=False)

    # A same-name patient scheduled in the same month raises a party issue within scope only.
    same_name = homecare_records.create(db, "patient", {"name": "合成　患者", "phone": "0"}, actor=actor,
                                        registry=REGISTRY)["patient_id"]
    homecare_visits.create(db, REGISTRY, {"patient_id": same_name, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "11:00", "status": "planned"}, actor=actor)
    third = recipient_schedules.preview(db, REGISTRY, "patient", pid, month, actor=actor)
    assert any(issue["kind"] == "party" for issue in third["review"]["issues"])
    # Restricted to only pid hides out-of-scope patient information.
    scoped = recipient_schedules.preview(db, REGISTRY, "patient", pid, month, actor=actor, patients={pid})
    assert not any(issue["kind"] == "party" for issue in scoped["review"]["issues"])
