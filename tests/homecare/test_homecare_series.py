"""繰り返しの訪問の系列: 展開・生成・例外日・停止・過去の保護 — 完全合成。"""
import datetime
import json

import pytest

import homecare_absences
import homecare_api
import homecare_catalog
import homecare_links
import homecare_records
import homecare_series as series
import homecare_store
import homecare_testkit
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return homecare_testkit.staff_and_patient(db, name="合成 職員")


def _weekly(start):
    day = datetime.date.fromisoformat(start)
    return {"rule": "weekly", "weekday": day.weekday(), "start_date": start, "end_date": "", "start_time": "10:00"}


def test_weekly_biweekly_monthly_expansion():
    monday = "2026-06-01"  # a Monday
    days = series.expand("weekly", 0, monday, "", horizon_days=21)
    assert days[0] == monday and len(days) >= 3 and all(
        datetime.date.fromisoformat(d).weekday() == 0 for d in days)
    bi = series.expand("biweekly", 0, monday, "", horizon_days=30)
    gaps = [(datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days for a, b in zip(bi, bi[1:])]
    assert set(gaps) == {14}
    # month-end never slides into the next month
    jan31 = series.expand("monthly", 5, "2026-01-31", "2026-05-31", horizon_days=200)
    assert jan31 == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31"]


def test_create_generates_future_visits_and_skips_exceptions(db, world):
    actor, pid = world
    next_monday = (datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)).isoformat()
    first = datetime.date.fromisoformat(next_monday)
    exception = (first + datetime.timedelta(days=7)).isoformat()
    out = series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                       **_weekly(next_monday), "exceptions": [exception]}, actor=actor)
    assert out["created"] >= 1
    visits = db.execute("SELECT visit_date,series_id,start_time FROM visits WHERE patient_id=? ORDER BY visit_date",
                        (pid,)).fetchall()
    assert len(visits) == out["created"] and all(v["series_id"] == out["series_id"] for v in visits)
    assert exception not in [v["visit_date"] for v in visits]
    assert all(v["purposes"] == [] for v in homecare_visits.for_patient(db, pid))
    assert all(v["start_time"] == "10:00" for v in visits)
    # generating again writes nothing new
    again = series.generate(db, REGISTRY, out["series_id"], actor=actor)
    assert again["created"] == 0


def test_a_visit_cannot_join_another_patients_series_on_create_or_update(db, world):
    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 別患者", "phone": "0"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
    start = (datetime.date.fromisoformat(homecare_visits.site_today()) + datetime.timedelta(days=7)).isoformat()
    common = {"kind": "pharmacy.home_visit", "staff_id": actor}
    made = series.create(db, REGISTRY, {**common, "patient_id": pid, **_weekly(start)}, actor=actor)
    link = {"series_id": made["series_id"]}
    values = {**common, "patient_id": other, "visit_date": start}
    with pytest.raises(homecare_records.InvalidFields):
        homecare_visits.create(db, REGISTRY, {**values, **link}, actor=actor)
    visit = homecare_visits.create(db, REGISTRY, values, actor=actor)
    with pytest.raises(homecare_records.InvalidFields):
        homecare_visits.update(db, REGISTRY, visit["visit_id"], link, expected_version=visit["version"], actor=actor)
    series.stop(db, REGISTRY, made["series_id"], expected_version=1, actor=actor)
    assert homecare_visits.visit(db, visit["visit_id"]) == visit
    assert len(homecare_visits.for_patient(db, other)) == 1


def test_legacy_series_link_to_another_patient_is_ignored_throughout(db, world):
    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 別患者", "phone": "0"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
    start = (datetime.date.fromisoformat(homecare_visits.site_today()) + datetime.timedelta(days=7)).isoformat()
    made = series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                       **_weekly(start)}, actor=actor)
    sid = made["series_id"]
    # Simulate an existing row whose patient differs from the owner of the series.
    db.execute("UPDATE visits SET patient_id=? WHERE series_id=? AND visit_date=?", (other, sid, start))
    db.commit()
    foreign = homecare_visits.for_patient(db, other)
    assert len(foreign) == 1
    preview = series.preview(db, REGISTRY, pid, {"id": sid, "action": "generate"})
    assert [item["date"] for item in preview["days"]] == [start]
    generated = series.generate(db, REGISTRY, sid, actor=actor, expected_days=preview["days"])
    assert generated["created"] == 1
    moved = series.update(db, REGISTRY, sid, {"start_time": "14:00"}, expected_version=1, actor=actor)
    assert moved["moved"] == made["created"]
    preview = series.preview(db, REGISTRY, pid, {"id": sid, "action": "stop"})
    assert len(preview["future"]) == made["created"]
    assert all(item["visit_id"] != foreign[0]["visit_id"] for item in preview["future"])
    stopped = series.stop(db, REGISTRY, sid, actor=actor, expected_version=2, expected_digest=preview["digest"])
    assert stopped["cancelled"] == made["created"]
    assert homecare_visits.for_patient(db, other) == foreign
    visit = foreign[0]
    edited = homecare_visits.update(db, REGISTRY, visit["visit_id"], {"note": "合成メモ"},
                                    expected_version=visit["version"], actor=actor)
    cancelled = homecare_visits.update(db, REGISTRY, visit["visit_id"], {"status": "cancelled"},
                                       expected_version=edited["version"], actor=actor)
    assert cancelled["status"] == "cancelled" and cancelled["note"] == "合成メモ"
    assert cancelled["patient_id"] == other and cancelled["series_id"] == sid


def test_update_moves_only_untouched_future_and_stop_protects_the_past(db, world):
    actor, pid = world
    next_monday = (datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)).isoformat()
    out = series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                       **_weekly(next_monday)}, actor=actor)
    visits = db.execute("SELECT visit_id,visit_date,version FROM visits WHERE series_id=? ORDER BY visit_date",
                        (out["series_id"],)).fetchall()
    assert len(visits) >= 2
    first, second = visits[0], visits[1]
    # hand-edit the first one (version 2): it must not move with the series
    homecare_visits.update(db, REGISTRY, first["visit_id"], {"start_time": "09:00"}, expected_version=1, actor=actor)
    # mark the second done: never rewritten either
    homecare_visits.update(db, REGISTRY, second["visit_id"], {"status": "done"}, expected_version=1, actor=actor)
    moved = series.update(db, REGISTRY, out["series_id"], {"start_time": "14:00"}, expected_version=1, actor=actor)
    assert moved["moved"] >= 1
    rows = {r["visit_id"]: r for r in db.execute("SELECT visit_id,start_time,status FROM visits").fetchall()}
    assert rows[first["visit_id"]]["start_time"] == "09:00"  # hand edit kept
    assert rows[second["visit_id"]]["status"] == "done"      # done never rewritten
    # stop: future planned are cancelled in one batch, the done visit stays done
    stopped = series.stop(db, REGISTRY, out["series_id"], expected_version=2, actor=actor)
    assert stopped["cancelled"] >= 1
    rows = {r["visit_id"]: r for r in db.execute("SELECT visit_id,start_time,status FROM visits").fetchall()}
    assert rows[second["visit_id"]]["status"] == "done"
    assert rows[first["visit_id"]]["status"] == "cancelled" or rows[first["visit_id"]]["start_time"] == "09:00"
    with pytest.raises(homecare_store.Conflict):
        series.stop(db, REGISTRY, out["series_id"], expected_version=3, actor=actor)


def test_series_update_keeps_kind_and_staff_consistent_through_generation_and_audit(db, world):
    actor, pid = world
    homecare_links.link(db, pid, 11, actor=actor)
    start = datetime.date.fromisoformat(homecare_visits.site_today()) + datetime.timedelta(days=7)
    first, second, third = [(start + datetime.timedelta(days=n)).isoformat() for n in (0, 7, 14)]

    def write(op, **fields):
        return homecare_api.write(db, "series." + op, {"actor": actor, **fields}, registry=REGISTRY,
                                  allowed={11}, mcs_patients=list)["record"]

    made = write("create", values={"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                   **_weekly(first), "end_date": first})
    sid = made["series_id"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write("update", id=sid, expected_version=True, values={"kind": "pharmacy.delivery"})
    updated = write("update", id=sid, expected_version=1,
                    values={"kind": "pharmacy.delivery", "staff_id": None, "end_date": third, "exceptions": [second]})
    assert updated["moved"] == updated["created"] == 1
    rule, = series.of_patient(db, pid)
    assert rule["kind"] == "pharmacy.delivery" and rule["staff_id"] is None and rule["exceptions"] == [second]
    assert [(row["visit_date"], row["kind"], row["staff_id"]) for row in homecare_visits.for_patient(db, pid)] == [
        (third, "pharmacy.delivery", None), (first, "pharmacy.delivery", None)]
    event = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='series.update'").fetchone()
    before, after = json.loads(event["before_json"]), json.loads(event["after_json"])
    assert (before["kind"], before["staff_id"], before["exceptions"]) == ("pharmacy.home_visit", actor, [])
    assert after == {key: rule[key] for key in before}


@pytest.mark.parametrize("start_time", ["", "10:00"])
def test_series_updates_only_touch_changed_occurrences(db, world, start_time):
    actor, pid = world
    today = datetime.date.fromisoformat(homecare_visits.site_today())
    skip = (today + datetime.timedelta(days=7)).isoformat()
    rule = {**_weekly(today.isoformat()), "patient_id": pid, "kind": "pharmacy.home_visit",
            "start_time": start_time, "exceptions": [skip]}
    sid = series.create(db, REGISTRY, rule, actor=actor)["series_id"]
    visits = homecare_visits.for_patient(db, pid)
    for invalid in ({"patient_id": pid}, {"unknown": 1}, {"exceptions": False}, {"start_time": []}, {"end_date": 0}):
        with pytest.raises(homecare_records.InvalidFields):
            series.update(db, REGISTRY, sid, invalid, expected_version=1, actor=actor)
    changed = series.update(db, REGISTRY, sid, {"note": "合成メモ"}, expected_version=1, actor=actor)
    assert changed["moved"] == 0
    assert visits == homecare_visits.for_patient(db, pid)
    assert series.of_patient(db, pid)[0]["exceptions"] == [skip]
    changed = series.update(db, REGISTRY, sid, {"exceptions": []}, expected_version=2, actor=actor)
    assert changed["moved"] == 0 and changed["created"] == 1


def test_repeated_rule_edits_follow_only_the_last_automatic_version(db, world, monkeypatch):
    actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-06-01")
    other = homecare_records.create(db, "staff", {"name": "合成 次担当"}, actor=actor, registry=REGISTRY)["staff_id"]
    made = series.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        **_weekly("2026-06-01"), "end_date": "2026-06-29"}, actor=actor)
    sid = made["series_id"]
    ids = [r[0] for r in db.execute("SELECT visit_id FROM visits ORDER BY visit_date")]
    assert len(ids) == 5
    assert series.update(db, REGISTRY, sid, {"start_time": "12:00"}, expected_version=1, actor=actor)["moved"] == 5
    protected = [
        homecare_visits.update(db, REGISTRY, vid, values, actor=actor, expected_version=2)
        for vid, values in zip(ids[:3], [{"status": "done", "actual_start_time": "12:05", "actual_end_time": "13:00"},
                                          {"status": "cancelled"}, {"visit_date": "2026-06-17"}])]
    assert series.preview(db, REGISTRY, pid, {"id": sid, "action": "generate"})["days"] == []
    assigned = series.update(db, REGISTRY, sid, {"staff_id": other}, expected_version=2, actor=actor)
    assert assigned["moved"] == 2 and assigned["created"] == 0
    for vid in ids[3:]:
        row = homecare_visits.visit(db, vid)
        assert (row["staff_id"], row["start_time"], row["version"]) == (other, "12:00", 3)
    assert series.update(db, REGISTRY, sid, {"kind": "pharmacy.delivery"}, expected_version=3, actor=actor)["moved"] == 2
    assert [homecare_visits.visit(db, vid) for vid in ids[:3]] == protected
    assert all(homecare_visits.visit(db, vid)["kind"] == "pharmacy.delivery" for vid in ids[3:])


def test_generation_uses_the_batch_and_audit_links(db, world):
    actor, pid = world
    next_monday = (datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)).isoformat()
    out = series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                       **_weekly(next_monday)}, actor=actor)
    batch = db.execute("SELECT kind FROM visit_batches WHERE batch_id=?", (out["batch_id"],)).fetchone()
    assert batch["kind"] == "core.series"
    count = db.execute("SELECT count(*) AS n FROM visit_batch_items WHERE batch_id=?", (out["batch_id"],)).fetchone()
    assert count["n"] == out["created"]


def test_an_open_series_reaches_the_horizon_from_today_not_from_its_start():
    days = series.expand("weekly", 0, "2026-04-06", "", horizon_days=14, today="2026-06-03")
    assert days[-2:] == ["2026-06-08", "2026-06-15"] and days[0] == "2026-04-06"
    # a series starting later counts the horizon from its own start
    assert series.expand("weekly", 0, "2026-07-06", "", horizon_days=7, today="2026-06-03") == [
        "2026-07-06", "2026-07-13"]
    # the end date still stops it
    assert series.expand("weekly", 0, "2026-04-06", "2026-04-20", horizon_days=60, today="2026-06-03")[-1] == "2026-04-20"


def test_a_series_started_two_months_ago_still_generates_upcoming_visits(db, world):
    actor, pid = world
    today = datetime.date.fromisoformat(homecare_visits.site_today())
    start = (today - datetime.timedelta(days=60)).isoformat()
    out = series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                       **_weekly(start)}, actor=actor)
    assert out["created"] >= 3
    assert db.execute("SELECT min(visit_date) FROM visits WHERE patient_id=?", (pid,)).fetchone()[0] >= today.isoformat()


@pytest.mark.parametrize("values, fields", [
    ({"start_date": "2026-02-30"}, ["start_date"]), ({"end_date": "20261231"}, ["end_date"]),
    ({"start_time": "29:00"}, ["start_time"]), ({"exceptions": ["2026-13-01"]}, ["exceptions"]),
    ({"note": 5}, ["note"])])
def test_series_fields_are_checked(db, world, values, fields):
    actor, pid = world
    with pytest.raises(homecare_records.InvalidFields) as error:
        series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                     **_weekly("2026-06-01"), **values}, actor=actor)
    assert error.value.fields == fields


def test_review_matches_same_day_absence_exception_and_stop(db, world):
    actor, pid = world
    homecare_links.link(db, pid, 11, actor=actor)
    today = datetime.date.fromisoformat(homecare_visits.site_today())

    def day(offset):
        return (today + datetime.timedelta(days=offset)).isoformat()

    def preview(**fields):
        return homecare_api.read(db, "series", {"patient": str(pid), **fields}, registry=REGISTRY, mcs_patients=list)

    def dates():
        return preview(start_date=day(0), weekday=str(today.weekday()), end_date=day(15), rule="weekly")["days"]

    def post(action, **fields):
        return homecare_api.write(db, "series." + action, {"actor": actor, **fields},
                                  registry=REGISTRY, allowed={11}, mcs_patients=list)["record"]

    values = {"patient_id": pid, "kind": "pharmacy.home_visit", **_weekly(day(0)), "end_date": day(15)}
    first = dates()
    assert [row["date"] for row in first] == [day(0), day(7), day(14)]
    existing = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "kind": values["kind"], "visit_date": day(0)},
                                      actor=actor)
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        post("create", values=values, expected_days=first)
    second = dates()
    assert second[0]["existing"] == 1
    homecare_absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": day(7)}, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        post("create", values=values, expected_days=second)
    assert preview()["items"] == []
    days = dates()
    assert [item["absence_kind"] for item in days] == [None, "hospital", "hospital"]
    made = post("create", values={**values, "exceptions": [day(14)]}, expected_days=days[:2])
    assert made["created"] == 2
    key = {"id": made["series_id"]}
    assert preview(**key, action="generate")["days"] == []
    stop = preview(**key, action="stop")
    assert [row["visit_date"] for row in stop["future"]] == [day(0), day(7)]
    homecare_visits.update(db, REGISTRY, stop["future"][0]["visit_id"], {"start_time": "12:30"}, expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        post("stop", **key, expected_version=stop["version"], expected_digest=stop["digest"])
    assert preview()["items"][0]["stopped_at"] is None
    fresh = preview(**key, action="stop")
    assert post("stop", **key, expected_version=fresh["version"], expected_digest=fresh["digest"])["cancelled"] == 2
    assert homecare_visits.visit(db, existing["visit_id"])["status"] == "planned"


def test_series_writes_need_an_actor_and_existing_references(db, world):
    actor, pid = world
    values = {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor, **_weekly("2026-06-01")}
    with pytest.raises(ValueError, match="actor_required"):
        series.create(db, REGISTRY, values, actor=None)
    for missing in ({"patient_id": pid + 100}, {"staff_id": actor + 100}):
        with pytest.raises(ValueError, match="not_found"):
            series.create(db, REGISTRY, {**values, **missing}, actor=actor)
    created = series.create(db, REGISTRY, values, actor=actor)
    with pytest.raises(ValueError, match="actor_required"):
        series.stop(db, REGISTRY, created["series_id"], expected_version=1, actor=None)


def test_weekday_change_cancels_obsolete_occurrences(db, world, monkeypatch):
    actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2027-01-01")
    made = series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                        **_weekly("2027-01-04"), "end_date": "2027-01-17"}, actor=actor)
    sid = made["series_id"]
    series.update(db, REGISTRY, sid, {"weekday": 1}, expected_version=1, actor=actor)
    assert sorted((v["visit_date"], v["status"]) for v in homecare_visits.for_patient(db, pid)) == [
        ("2027-01-04", "cancelled"), ("2027-01-05", "planned"),
        ("2027-01-11", "cancelled"), ("2027-01-12", "planned")]
    assert series.generate(db, REGISTRY, sid, actor=actor)["created"] == 0
    # Putting the old rule back must not silently leave holes or duplicate cancelled occurrences.
    series.update(db, REGISTRY, sid, {"weekday": 0}, expected_version=2, actor=actor)
    visits = homecare_visits.for_patient(db, pid)
    assert len(visits) == 4
    assert sorted(v["visit_date"] for v in visits if v["status"] == "planned") == ["2027-01-04", "2027-01-11"]
    manual = next(v for v in visits if v["visit_date"] == "2027-01-04")
    homecare_visits.update(db, REGISTRY, manual["visit_id"], {"status": "cancelled"},
                           expected_version=manual["version"], actor=actor)
    series.update(db, REGISTRY, sid, {"exceptions": ["2027-01-11"]}, expected_version=3, actor=actor)
    assert not any(v["status"] == "planned" for v in homecare_visits.for_patient(db, pid))
    series.update(db, REGISTRY, sid, {"staff_id": None}, expected_version=4, actor=actor)
    series.update(db, REGISTRY, sid, {"exceptions": []}, expected_version=5, actor=actor)
    assert [(v["visit_date"], v["staff_id"]) for v in homecare_visits.for_patient(db, pid)
            if v["status"] == "planned"] == [("2027-01-11", None)]


@pytest.mark.parametrize("unassigned", [False, True])
def test_retired_series_staff_replaced_only_for_new_visits(db, world, monkeypatch, unassigned):
    actor, pid = world
    homecare_links.link(db, pid, 11, actor=actor)
    old = homecare_records.create(db, "staff", {"name": "合成 前担当"}, actor=actor, registry=REGISTRY)["staff_id"]
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2027-01-04")
    made = series.create(db, REGISTRY, {"patient_id": pid, "staff_id": old, "kind": "pharmacy.home_visit",
                                       **_weekly("2027-01-04")}, actor=actor)
    sid = made["series_id"]
    previous = homecare_visits.for_patient(db, pid)
    assert previous
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (old,))
    db.commit()
    assert series.of_patient(db, pid)[0]["staff_active"] is False
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2027-01-11")
    with pytest.raises(homecare_records.InvalidFields) as error:
        series.preview(db, REGISTRY, pid, {"id": sid, "action": "generate"})
    assert error.value.fields == ["staff_id"]
    with pytest.raises(homecare_records.InvalidFields):
        series.generate(db, REGISTRY, sid, actor=actor)
    assert series.preview(db, REGISTRY, pid, {"id": sid, "action": "stop"})["version"] == 1
    replacement = None if unassigned else actor
    with pytest.raises(homecare_records.InvalidFields):
        series.update(db, REGISTRY, sid, {"staff_id": old, "new_visits_only": True}, expected_version=1, actor=actor)
    with pytest.raises(homecare_records.InvalidFields):
        series.update(db, REGISTRY, sid, {"staff_id": replacement, "new_visits_only": True, "start_time": "08:00"},
                      expected_version=1, actor=actor)
    db.execute("UPDATE staff SET active=1 WHERE staff_id=?", (old,))
    db.commit()
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        series.update(db, REGISTRY, sid, {"staff_id": replacement, "new_visits_only": True}, expected_version=1, actor=actor)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (old,))
    db.commit()
    result = homecare_api.write(db, "series.update", {
        "actor": actor, "id": sid, "expected_version": 1,
        "values": {"staff_id": replacement, "new_visits_only": True},
    }, registry=REGISTRY, allowed={11}, mcs_patients=list)["record"]
    assert result["created"] == result["moved"] == 0
    assert homecare_visits.for_patient(db, pid) == previous
    plan = series.preview(db, REGISTRY, pid, {"id": sid, "action": "generate"})
    assert series.generate(db, REGISTRY, sid, actor=actor, expected_days=plan["days"])["created"] == 1
    added = [v for v in homecare_visits.for_patient(db, pid) if v not in previous]
    assert [v["staff_id"] for v in added] == [replacement]
    assert series.of_patient(db, pid)[0]["staff_active"] is True
    series.update(db, REGISTRY, sid, {"start_time": "14:00"}, expected_version=2, actor=actor)
    by_id = {v["visit_id"]: v for v in homecare_visits.for_patient(db, pid)}
    assert all(by_id[v["visit_id"]]["staff_id"] == old for v in previous)
    assert by_id[added[0]["visit_id"]]["staff_id"] == replacement
    assert by_id[added[0]["visit_id"]]["start_time"] == "14:00"


def test_series_writes_and_retries_follow_current_patient_scope(db, world):
    actor, pid = world
    homecare_links.link(db, pid, 11, actor=actor)
    values = {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit", **_weekly(homecare_visits.site_today())}
    body = {"values": values, "request_key": "synthetic-series-create-1"}

    def write(action, allowed, **inputs):
        return homecare_api.write(db, "series." + action, {"actor": actor, **inputs}, registry=REGISTRY, allowed=allowed)

    with pytest.raises(ValueError, match="^project_not_allowed$"):
        write("create", set(), **body)
    created = write("create", {11}, **body)
    assert write("create", {11}, **body) == created
    target = {"id": created["record"]["series_id"], "expected_version": 1}
    homecare_links.unlink(db, pid, 11, actor=actor)
    original = homecare_visits.for_patient(db, pid)
    for action, fields in (("create", body), ("update", {**target, "values": {"note": "合成"}}),
                           ("generate", target), ("stop", target)):
        with pytest.raises(ValueError, match="^project_not_allowed$"):
            write(action, {11}, **fields)
    assert homecare_visits.for_patient(db, pid) == original
    assert series.of_patient(db, pid)[0]["version"] == 1


def _daily_series(db, world, monkeypatch):
    """Five weekly visits, today's first, with the day held at the first of them."""
    actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-06-01")
    sid = series.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                       **_weekly("2026-06-01"), "end_date": "2026-06-29"}, actor=actor)["series_id"]
    return sid, [r[0] for r in db.execute("SELECT visit_id FROM visits ORDER BY visit_date")]


@pytest.mark.parametrize("phases", [("departed",), ("departed", "onsite"), ("departed", "blocked")])
@pytest.mark.parametrize("change", [{"weekday": 2}, {"start_time": "15:00"}, {"staff_id": None}, {"kind": "pharmacy.delivery"},
                                    {"start_date": "2026-05-01", "end_date": "2026-05-31"}])
def test_a_rule_edit_leaves_a_visit_under_way(db, world, monkeypatch, phases, change):
    actor, _pid = world
    sid, ids = _daily_series(db, world, monkeypatch)
    homecare_testkit.reach(db, actor, ids[0], *phases)
    homecare_testkit.reach(db, actor, ids[1])
    before = homecare_visits.visit(db, ids[0])
    changed = series.update(db, REGISTRY, sid, change, expected_version=1, actor=actor)
    assert homecare_visits.visit(db, ids[0]) == before
    assert (changed["moved"], changed["under_way"]) == (4, [ids[0]])
    assert all(homecare_visits.visit(db, vid)["version"] == 2 for vid in ids[1:])


def test_a_visit_whose_progress_went_back_to_planned_follows_the_rule(db, world, monkeypatch):
    actor, _pid = world
    sid, ids = _daily_series(db, world, monkeypatch)
    homecare_testkit.reach(db, actor, ids[0], "departed", "blocked", "planned")
    changed = series.update(db, REGISTRY, sid, {"start_time": "15:00"}, expected_version=1, actor=actor)
    assert (changed["moved"], changed["under_way"]) == (5, [])
    assert homecare_visits.visit(db, ids[0])["start_time"] == "15:00"


def test_stopping_a_series_shows_and_keeps_the_visit_under_way(db, world, monkeypatch):
    actor, pid = world
    sid, ids = _daily_series(db, world, monkeypatch)
    stale = series.preview(db, REGISTRY, pid, {"id": sid, "action": "stop"})
    assert len(stale["future"]) == 5 and stale["under_way"] == []
    homecare_testkit.reach(db, actor, ids[0], "departed")
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        series.stop(db, REGISTRY, sid, expected_version=1, actor=actor, expected_digest=stale["digest"])
    shown = series.preview(db, REGISTRY, pid, {"id": sid, "action": "stop"})
    assert [v["visit_id"] for v in shown["future"]] == ids[1:] and [v["visit_id"] for v in shown["under_way"]] == ids[:1]
    stopped = series.stop(db, REGISTRY, sid, expected_version=1, actor=actor, expected_digest=shown["digest"])
    assert stopped == {"cancelled": 4, "under_way": ids[:1]}
    assert [homecare_visits.visit(db, vid)["status"] for vid in ids] == ["planned"] + ["cancelled"] * 4


def test_the_progress_is_read_once_however_many_visits_a_rule_edit_moves(db, world, monkeypatch):
    actor, _pid = world
    sid, _ids = _daily_series(db, world, monkeypatch)

    def reads(change, version):
        queries = []
        db.set_trace_callback(queries.append)
        try:
            moved = series.update(db, REGISTRY, sid, change, expected_version=version, actor=actor)["moved"]
        finally:
            db.set_trace_callback(None)
        return moved, sum("pharmacy_visit_episodes" in query for query in queries)

    assert reads({"exceptions": ["2026-06-29"]}, 1) == (1, 1)
    assert reads({"start_time": "12:00"}, 2) == (4, 1)
