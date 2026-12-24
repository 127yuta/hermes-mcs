"""職員の稼働と週の回数の確認表示: 稼働外の警告・1日の目安・週40回の集計 — 完全合成。"""
import datetime

import pytest

import homecare_availability as availability
import homecare_catalog
import homecare_links
import homecare_records
import homecare_store
import homecare_visits
import pharmacy_counting

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    conn = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield conn
    conn.close()


@pytest.fixture
def world(db):
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    return actor, pid


def test_defaults_and_write_with_version(db, world):
    actor, _ = world
    assert availability.of_staff(db, actor)["daily_target"] == 8
    with homecare_store.transaction(db):
        availability.set_tx(db, actor, {"weekdays": "1,2,3", "start_time": "10:00", "end_time": "16:00",
                                        "daily_target": 5}, expected_version=0, actor=actor)
    row = availability.of_staff(db, actor)
    assert row["weekdays"] == "1,2,3" and row["daily_target"] == 5 and row["version"] == 1
    with pytest.raises(homecare_store.Conflict):
        with homecare_store.transaction(db):
            availability.set_tx(db, actor, {"weekdays": "1", "start_time": "10:00", "end_time": "16:00",
                                            "daily_target": 5}, expected_version=0, actor=actor)


def test_outside_availability_warnings(db, world):
    actor, pid = world
    with homecare_store.transaction(db):
        availability.set_tx(db, actor, {"weekdays": "0", "start_time": "09:00", "end_time": "17:00",
                                        "daily_target": 2}, expected_version=0, actor=actor)
    # find a Monday (weekday 0) and a Tuesday
    monday = datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)
    tuesday = monday + datetime.timedelta(days=1)
    inside = {"staff_id": actor, "visit_date": monday.isoformat(), "start_time": "10:00", "status": "planned"}
    assert availability.warnings_for_visit(db, inside) == []
    outside_day = {"staff_id": actor, "visit_date": tuesday.isoformat(), "start_time": "10:00", "status": "planned"}
    codes = [w["code"] for w in availability.warnings_for_visit(db, outside_day)]
    assert "outside_working_day" in codes
    outside_hours = {"staff_id": actor, "visit_date": monday.isoformat(), "start_time": "18:00", "status": "planned"}
    assert "outside_working_hours" in [w["code"] for w in availability.warnings_for_visit(db, outside_hours)]


def test_over_daily_target_and_week40_counts(db, world):
    actor, pid = world
    monday = datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)
    with homecare_store.transaction(db):
        availability.set_tx(db, actor, {"weekdays": "0,1,2,3,4,5,6", "start_time": "00:00", "end_time": "23:59",
                                        "daily_target": 1}, expected_version=0, actor=actor)
    for index, hour in enumerate(("09:00", "10:00")):
        homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                              "visit_date": monday.isoformat(), "start_time": hour, "status": "planned"},
                               actor=actor)
    warning = availability.warnings_for_visit(db, {"staff_id": actor, "visit_date": monday.isoformat(),
                                                   "start_time": "11:00", "status": "planned"})
    assert any(w["code"] == "over_daily_target" for w in warning)
    # week-40 counting counts done visits in the counting kinds per staff
    visit = db.execute("SELECT visit_id,version FROM visits WHERE start_time='09:00'").fetchone()
    homecare_visits.update(db, REGISTRY, visit["visit_id"], {"status": "done"}, expected_version=visit["version"], actor=actor)
    counts = pharmacy_counting.staff_week_counts(db, REGISTRY.module("pharmacy"), monday.isoformat())
    assert counts["per_staff"].get(actor) == 1 and counts["limit"] == 40


@pytest.mark.parametrize("values, field", [
    ({"weekdays": "03"}, "weekdays"), ({"weekdays": "0,12"}, "weekdays"), ({"weekdays": "0,"}, "weekdays"),
    ({"start_time": "29:00"}, "start_time"), ({"end_time": "24:00"}, "start_time")])
def test_weekdays_and_clock_times_are_checked_as_a_whole(db, world, values, field):
    actor, _ = world
    with pytest.raises(homecare_records.InvalidFields) as error:
        with homecare_store.transaction(db):
            availability.set_tx(db, actor, {"weekdays": "0,1", "start_time": "09:00", "end_time": "17:00",
                                            "daily_target": 5, **values}, expected_version=0, actor=actor)
    assert error.value.fields == [field]


def test_move_checks_the_destination_load_before_writing_once(db, world):
    import homecare_api
    actor, pid = world
    with homecare_store.transaction(db):
        availability.set_tx(db, actor, {**availability.DEFAULTS, "daily_target": 1},
                            expected_version=0, actor=actor)
    day = datetime.date.today() + datetime.timedelta(days=7)
    original, target = day.isoformat(), (day + datetime.timedelta(days=1)).isoformat()
    for when in (target, original):
        visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor,
                                                      "kind": "pharmacy.home_visit", "visit_date": when,
                                                      "start_time": "11:00"}, actor=actor)

    def load(date):
        answer = homecare_api.read(db, "visit-move-preview", {"id": str(visit["visit_id"]), "visit_date": date},
                                   registry=REGISTRY, mcs_patients=[])
        return [w["count"] for w in answer["warnings"] if w["code"] == "over_daily_target"]

    assert load(original) == []
    assert load(target) == [2]
    assert homecare_visits.visit(db, visit["visit_id"])["version"] == visit["version"]


def test_writing_availability_needs_an_active_actor(db, world):
    actor, _ = world
    with pytest.raises(ValueError, match="actor_required"):
        with homecare_store.transaction(db):
            availability.set_tx(db, actor, dict(availability.DEFAULTS), expected_version=0, actor=None)


@pytest.mark.parametrize("start, overlap", [("09:15", False), ("10:00", True), ("10:45", False)])
def test_visit_preview_and_save_warn_about_meeting_without_patient_details(db, world, start, overlap):
    import homecare_api
    import homecare_meetings

    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 乙", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    day = "2027-01-13"
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, REGISTRY, other, {"kind": "core.discharge_conference", "meeting_date": day,
                                     "start_time": "10:15", "end_time": "10:45", "staff_ids": [actor]}, actor=actor)
    params = {"patient": str(pid), "staff_id": str(actor), "visit_date": day, "start_time": start}
    preview = homecare_api.read(db, "visit-move-preview", params, registry=REGISTRY, mcs_patients=[])
    values = {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day, "start_time": start}
    saved = homecare_api.write(db, "visit.create", {"actor": actor, "values": values},
                               registry=REGISTRY, allowed=None, mcs_patients=list)
    expected = [{"code": "staff_meeting_overlap", "label": "担当職員の会議と重なります"}] if overlap else []
    assert preview["warnings"] == saved["warnings"] == expected


def test_preview_and_save_show_only_the_conflict_even_for_a_hidden_visit(db, world):
    import homecare_api

    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 範囲外", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": "2026-12-21"}
    moving = homecare_visits.create(db, REGISTRY, dict(base, patient_id=pid, start_time="09:30"), actor=actor)
    hidden = dict(base, patient_id=other, note="合成の非公開メモ")
    homecare_visits.create(db, REGISTRY, dict(hidden, start_time="11:00", planned_minutes=30), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(hidden, start_time="13:00", status="done",
                           actual_start_time="14:00", actual_end_time="14:30"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(hidden, visit_date="2026-12-20", status="done",
                           actual_start_time="23:00", actual_end_time="09:15", actual_end_next_day=True), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(hidden, start_time="15:30", status="cancelled"), actor=actor)

    def preview(start, **extra):
        return homecare_api.read(db, "visit-move-preview", dict(id=str(moving["visit_id"]), start_time=start, **extra),
                                 registry=REGISTRY, allowed={11})

    overlap = [{"code": "staff_visit_overlap", "label": "担当職員の別の訪問と重なります"}]
    changes = db.total_changes
    for start in ("09:15", "09:30", "10:00", "11:30", "13:00", "14:30", "15:30", "none"):
        assert preview(start)["warnings"] == []
    for start in ("09:14", "10:01", "11:29", "13:01", "14:29"):
        assert preview(start)["warnings"] == overlap
    assert preview("10:01", staff_id="none")["warnings"] == []
    assert preview("10:30", planned_minutes="30")["warnings"] == []
    plan = preview("10:30")
    assert "非公開" not in str(plan) and "範囲外" not in str(plan)
    assert db.total_changes == changes
    saved = homecare_api.write(db, "visit.update", {"actor": actor, "id": moving["visit_id"],
                              "expected_version": moving["version"], "expected_day_token": plan["day_token"],
                              "values": {"start_time": "10:30"}}, registry=REGISTRY, allowed={11})
    assert saved["warnings"] == plan["warnings"] == overlap
    assert saved["record"]["start_time"] == "10:30"


@pytest.mark.parametrize("op", ["visit.create", "visit.update"])
@pytest.mark.parametrize("change", ["visit", "meeting", "working_hours", "adjacent"])
def test_visit_warning_changes_need_a_fresh_review_without_losing_the_request(db, world, op, change):
    import homecare_api
    import homecare_meetings

    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 範囲外", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    day = "2030-01-02"
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day}
    values = dict(base, patient_id=pid, start_time="10:30")
    if op == "visit.create":
        params = {"patient": str(pid), "visit_date": day, "start_time": "10:30", "staff_id": str(actor)}
        body = {"actor": actor, "values": values, "request_key": "synthetic-visit-request"}
    else:
        old = homecare_visits.create(db, REGISTRY, dict(values, start_time="09:00"), actor=actor)
        params = {"id": str(old["visit_id"]), "start_time": "10:30"}
        body = {"actor": actor, "id": old["visit_id"], "expected_version": old["version"],
                "values": {"start_time": "10:30"}}

    def preview():
        return homecare_api.read(db, "visit-move-preview", params, registry=REGISTRY, allowed={11})

    def save():
        return homecare_api.write(db, op, body, registry=REGISTRY, allowed={11})

    plan = preview()
    assert not plan["warnings"]
    body.update(expected_day_token=plan["day_token"], expected_warning_token=plan["warning_token"])
    with homecare_store.transaction(db):
        if change == "meeting":
            homecare_meetings.create_tx(db, REGISTRY, other, {"kind": "core.discharge_conference", "meeting_date": day,
                                        "start_time": "11:15", "end_time": "11:45", "staff_ids": [actor]}, actor=actor)
        elif change == "working_hours":
            availability.set_tx(db, actor, dict(availability.DEFAULTS, start_time="11:00"), expected_version=0, actor=actor)
        else:
            start = "11:30" if change == "adjacent" else "11:15"
            homecare_visits.create(db, REGISTRY, dict(base, patient_id=other, start_time=start, note="非公開"), actor=actor)

    fresh = preview()
    assert fresh["day_token"] == plan["day_token"]
    assert "範囲外" not in str(fresh) and "非公開" not in str(fresh) and "11:15" not in str(fresh)
    if change == "adjacent":
        assert fresh == plan
    else:
        assert fresh["warnings"] and fresh["warning_token"] != plan["warning_token"]
        before = list(db.iterdump())
        with pytest.raises(homecare_store.Conflict, match="visit_warnings_changed") as caught:
            save()
        assert list(db.iterdump()) == before
        assert homecare_api.error_body(caught.value) == {
            "error": "visit_warnings_changed", **({"request_key_unused": True} if op == "visit.create" else {})}
        body["expected_warning_token"] = fresh["warning_token"]
    saved = save()
    assert saved["record"]["start_time"] == "10:30" and saved["warnings"] == fresh["warnings"]
    if op == "visit.create":
        assert save() == saved
    assert db.execute("SELECT count(*) FROM visits WHERE patient_id=?", (pid,)).fetchone()[0] == 1


def test_previous_night_preview_rechecks_tomorrows_visit_and_meeting_travel_without_identifying_anyone(db, world):
    import homecare_api
    import homecare_meetings

    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 範囲外", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    day, tomorrow = "2026-12-31", "2027-01-01"
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": tomorrow}
    moving = homecare_visits.create(db, REGISTRY, dict(base, patient_id=pid, start_time="00:25"), actor=actor)

    def preview(time):
        params = {"id": str(moving["visit_id"]), "visit_date": day, "start_time": time}
        return homecare_api.read(db, "visit-move-preview", params, registry=REGISTRY, allowed={11})

    old = preview("23:45")
    assert not any(w["code"].endswith("_overlap") for w in old["warnings"])  # Don't count the visit being moved.
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=other, start_time="00:40"), actor=actor)
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, REGISTRY, other, {"kind": "core.care_team_meeting", "meeting_date": tomorrow,
                                    "start_time": "00:50", "end_time": "01:00", "travel_before": 10, "staff_ids": [actor]},
                                    actor=actor)
    assert not any(w["code"].endswith("_overlap") for w in preview("23:40")["warnings"])
    fresh = preview("23:45")
    assert {w["code"] for w in fresh["warnings"] if w["code"].endswith("_overlap")} == {
        "staff_visit_overlap", "staff_meeting_overlap"}
    assert all(text not in str(fresh) for text in ("範囲外", "00:40", "00:50"))
    body = {"actor": actor, "id": moving["visit_id"], "expected_version": moving["version"],
            "values": {"visit_date": day, "start_time": "23:45"}, "expected_warning_token": old["warning_token"]}
    with pytest.raises(homecare_store.Conflict, match="visit_warnings_changed"):
        homecare_api.write(db, "visit.update", body, registry=REGISTRY, allowed={11})
    assert homecare_visits.visit(db, moving["visit_id"])["visit_date"] == tomorrow
    body["expected_warning_token"] = fresh["warning_token"]
    saved = homecare_api.write(db, "visit.update", body, registry=REGISTRY, allowed={11})
    assert saved["warnings"] == fresh["warnings"] and saved["record"]["visit_date"] == day


def test_patient_visit_preview_counts_new_and_reopened_plans_without_writing(db, world):
    import homecare_api
    actor, pid = world
    with homecare_store.transaction(db):
        availability.set_tx(db, actor, {**availability.DEFAULTS, "daily_target": 1}, expected_version=0, actor=actor)
    values = {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
              "visit_date": "2026-12-17", "start_time": "11:00"}
    homecare_visits.create(db, REGISTRY, values, actor=actor)
    cancelled = homecare_visits.create(db, REGISTRY, {**values, "status": "cancelled"}, actor=actor)

    def preview(**params):
        return homecare_api.read(db, "visit-move-preview", params, registry=REGISTRY, mcs_patients=[])

    def targets(result):
        return [w["count"] for w in result["warnings"] if w["code"] == "over_daily_target"]

    start = db.total_changes
    result = preview(patient=str(pid), staff_id=str(actor), visit_date="2026-12-17", start_time="11:00")
    assert result["preview"] == {"patient_id": pid, "visit_id": None, "version": None, "visit_date": "2026-12-17",
                                 "start_time": "11:00", "staff_id": actor}
    assert targets(result) == [2]
    assert len(result["same_day"]) == 1 and result["same_day"][0]["status"] == "planned"
    assert result["absence_kind"] is None
    assert targets(preview(id=cancelled["visit_id"])) == []
    assert targets(preview(id=cancelled["visit_id"], as_planned="1")) == [2]
    for params in ({}, {"patient": pid}, {"id": cancelled["visit_id"], "patient": pid}):
        with pytest.raises(ValueError, match="bad_request"):
            preview(**params)
    assert db.total_changes == start


def test_patient_visit_date_filters_before_paging_and_never_widens_to_the_day_list(db, world):
    import homecare_api
    actor, pid = world
    values = {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": "2026-12-17"}
    earlier = homecare_visits.create(db, REGISTRY, values, actor=actor)
    homecare_visits.create(db, REGISTRY, {**values, "visit_date": "2026-12-19"}, actor=actor)

    def history(**params):
        return homecare_api.read(db, "visits", {"patient": str(pid), **params}, registry=REGISTRY, mcs_patients=[])

    selected = history(on="2026-12-17")
    assert [row["visit_id"] for row in selected["items"]] == [earlier["visit_id"]] and not selected["more"]
    assert history(on="2026-12-18")["items"] == []
    assert history(on="2026-12-17", offset="1")["items"] == []
    for query in ({"on": "2026-11-31"}, {"on": "2026-12-17", "date": "2026-12-17"},
                  {"on": "2026-12-17", "visit": str(earlier["visit_id"])}):
        with pytest.raises(ValueError, match="bad_request"):
            history(**query)


def test_visit_move_preview_reads_warnings_without_writing(db, world):
    import homecare_api
    actor, pid = world
    with homecare_store.transaction(db):
        availability.set_tx(db, actor, {"weekdays": "0", "start_time": "09:00", "end_time": "17:00",
                                        "daily_target": 2}, expected_version=0, actor=actor)
    monday = datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)
    tuesday = monday + datetime.timedelta(days=1)
    created = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                    "visit_date": monday.isoformat(), "start_time": "10:00"},
                                     actor=actor)
    # moving to Tuesday warns about the working day; nothing is written
    answer = homecare_api.read(db, "visit-move-preview",
                               {"id": str(created["visit_id"]), "visit_date": tuesday.isoformat(),
                                "staff_id": str(actor), "start_time": "10:00"},
                               registry=REGISTRY, mcs_patients=[])
    assert "outside_working_day" in [w["code"] for w in answer["warnings"]]
    row = homecare_visits.visit(db, created["visit_id"])
    assert row["visit_date"] == monday.isoformat() and row["version"] == created["version"]
    # omitting the new values previews the visit as it stands: no warning on Monday
    answer = homecare_api.read(db, "visit-move-preview", {"id": str(created["visit_id"])},
                               registry=REGISTRY, mcs_patients=[])
    assert "outside_working_day" not in [w["code"] for w in answer["warnings"]]
    assert answer["preview"]["start_time"] == "10:00"
    assert answer["preview"]["staff_id"] == actor
    # The real HTTP route drops empty query values. A cleared time and staff are explicit.
    cleared = homecare_api.read(db, "visit-move-preview",
                                {"id": str(created["visit_id"]), "visit_date": tuesday.isoformat(),
                                 "staff_id": "none", "start_time": "none"},
                                registry=REGISTRY, mcs_patients=[])
    assert cleared["preview"] == {"visit_id": created["visit_id"], "patient_id": pid, "version": created["version"],
                                  "visit_date": tuesday.isoformat(), "staff_id": None, "start_time": None}
    assert "outside_working_day" not in [w["code"] for w in cleared["warnings"]]

    # 担当なし（空）で確かめると元の担当の稼働は警告に出ない — 担当を外す移動の確認は担当なしで判定する
    answer = homecare_api.read(db, "visit-move-preview",
                               {"id": str(created["visit_id"]), "visit_date": tuesday.isoformat(),
                                "staff_id": "", "start_time": "10:00"},
                               registry=REGISTRY, mcs_patients=[])
    assert "outside_working_day" not in [w["code"] for w in answer["warnings"]]


@pytest.mark.parametrize("op", ["visit.create", "visit.update"])
@pytest.mark.parametrize("addition", ["hospital", "visit", "unlink"])
def test_reviewed_visit_day_conflict(db, world, op, addition):
    import homecare_absences
    import homecare_api

    actor, pid = world
    homecare_links.link(db, pid, 11, actor=actor)
    day = "2030-01-02"
    values = {"patient_id": pid, "visit_date": day, "kind": "pharmacy.home_visit"}
    body = {"actor": actor, "values": values}
    params = {"patient": str(pid), "visit_date": day}
    if op == "visit.update":
        old = homecare_visits.create(db, REGISTRY, dict(values, visit_date="2030-01-01"), actor=actor)
        body.update(id=old["visit_id"], expected_version=old["version"], values={"visit_date": day})
        params = {"id": str(old["visit_id"]), "visit_date": day}

    def preview():
        return homecare_api.read(db, "visit-move-preview", params, registry=REGISTRY, allowed={11}, mcs_patients=[])

    body["expected_day_token"] = preview()["day_token"]
    if addition == "unlink":
        if op == "visit.create":
            body["request_key"] = "synthetic-visit-key"
        homecare_links.unlink(db, pid, 11, actor=actor)
        with pytest.raises(ValueError, match="project_not_allowed"):
            homecare_api.write(db, op, body, registry=REGISTRY, allowed={11})
        assert not db.execute("SELECT 1 FROM visits WHERE visit_date=?", (day,)).fetchone()
        assert not db.execute("SELECT 1 FROM write_requests").fetchone()
        homecare_links.link(db, pid, 11, actor=actor)
        saved = homecare_api.write(db, op, body, registry=REGISTRY, allowed={11})
        assert saved["record"]["visit_date"] == day
        if op == "visit.create":
            homecare_links.unlink(db, pid, 11, actor=actor)
            with pytest.raises(ValueError, match="project_not_allowed"):
                homecare_api.write(db, op, body, registry=REGISTRY, allowed={11})
        return
    if addition == "hospital":
        homecare_absences.create(db, {"patient_id": pid, "started_on": day, "kind": "hospital"}, actor=actor)
    else:
        homecare_visits.create(db, REGISTRY, values, actor=actor)
    before = preview()
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        homecare_api.write(db, op, body, registry=REGISTRY, allowed={11})
    assert preview() == before
    body["expected_day_token"] = before["day_token"]
    assert homecare_api.write(db, op, body, registry=REGISTRY, allowed={11})["record"]["visit_date"] == day
