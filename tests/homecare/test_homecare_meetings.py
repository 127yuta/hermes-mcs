"""患者に結ぶ会議（退院前カンファレンス） — 完全合成。"""
from contextlib import closing
import sqlite3

import pytest

import homecare_absences as absences
import homecare_api
import homecare_catalog
import homecare_meetings as meetings
import homecare_records
import homecare_schedule as schedule
import homecare_store
import homecare_testkit

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)


def test_create_and_kinds_validated(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = meetings.create_tx(db, REGISTRY, pid, {"kind": "core.discharge_conference", "meeting_date": "2026-01-10",
                                                     "start_time": "14:00", "end_time": "15:00", "place": "合成病院",
                                                     "discharge_planned_on": "2026-01-15",
                                                     "first_visit_pref_date": "2026-01-16",
                                                     "staff_ids": [actor]}, actor=actor)
    assert row["staff_ids"] == [actor]
    with pytest.raises(homecare_records.InvalidFields) as exc, homecare_store.transaction(db):
        meetings.create_tx(db, REGISTRY, pid, {"kind": "bogus.kind", "meeting_date": "2026-01-10"}, actor=actor)
    assert exc.value.fields == ["kind"]
    rows = meetings.of_patient(db, pid)
    assert len(rows) == 1 and rows[0]["kind"] == "core.discharge_conference"


def test_meeting_lists_keep_order_and_former_staff_beyond_sqlite_bind_limit(world):
    db, actor, pid = world
    colleague = homecare_testkit.staff(db, actor)["staff_id"]
    day = "2026-01-10"

    def create(**values):
        return meetings.create_tx(db, REGISTRY, pid, {"kind": "core.discharge_conference", "meeting_date": day,
                                                      **values}, actor=actor)

    # Exercise the requested order even when SQLite chooses an unordered scan.
    db.execute("PRAGMA reverse_unordered_selects=ON")
    with homecare_store.transaction(db):
        untimed = create()
        first = create(start_time="10:00", staff_ids=[colleague, actor])
        second = create(start_time="10:00", staff_ids=[actor])
        early = create(start_time="09:00")
        older = create(meeting_date="2026-01-09", staff_ids=[colleague])
        assert first["staff_ids"] == [actor, colleague]
        first = meetings.update_tx(db, REGISTRY, first["meeting_id"], {"staff_ids": [colleague, actor]},
                                   expected_version=first["version"], actor=actor)
    assert first["staff_ids"] == [actor, colleague]
    homecare_records.update(db, "staff", colleague, {"active": False}, expected_version=1, actor=actor, registry=REGISTRY)
    db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 3)

    def listed(read, key):
        queries = []
        db.set_trace_callback(queries.append)
        try:
            rows = read(db, key)
        finally:
            db.set_trace_callback(None)
        assert sum("patient_meeting_staff" in sql.lower() for sql in queries) == (1 if rows else 0)
        return rows

    daily = listed(meetings.on_day, day)
    history = listed(meetings.of_patient, pid)
    assert daily == [{**row, "patient_name": "合成 患者"} for row in (early, first, second, untimed)]
    assert daily[0]["staff_ids"] is not daily[-1]["staff_ids"]
    assert history == [{**row, "organization_name": None} for row in (second, first, early, untimed, older)]
    assert listed(meetings.of_patient, pid + 1) == []


@pytest.mark.parametrize("route", ["meetings-on", "meetings"])
def test_meeting_and_attendees_share_the_api_snapshot(world, tmp_path, route):
    db, actor, pid = world
    day = "2026-01-10"
    with homecare_store.transaction(db):
        meeting = meetings.create_tx(db, REGISTRY, pid, {"kind": "core.discharge_conference", "meeting_date": day,
                                                         "staff_ids": [actor]}, actor=actor)

    def read():
        params = {"day": day} if route == "meetings-on" else {"patient": pid}
        row, = homecare_api.read(db, route, params, registry=REGISTRY)["items"]
        return row["version"], row["staff_ids"]

    def change_attendees(sql):
        if "patient_meeting_staff" in sql.lower():
            with homecare_store.transaction(writer):
                meetings.update_tx(writer, REGISTRY, meeting["meeting_id"], {"staff_ids": []},
                                   expected_version=meeting["version"], actor=actor)

    with closing(homecare_testkit.connect(tmp_path / "homecare.db")) as writer:
        db.set_trace_callback(change_attendees)
        try:
            assert read() == (1, [actor])
        finally:
            db.set_trace_callback(None)
    assert read() == (2, [])


def test_meeting_blocks_free_slots(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        meetings.create_tx(db, REGISTRY, pid, {"kind": "core.discharge_conference", "meeting_date": "2026-01-12",
                                               "start_time": "10:00", "end_time": "11:00", "staff_ids": [actor]}, actor=actor)
    slots = schedule.free_slots(db, REGISTRY, "2026-01-12", 90)["staff"]
    mine = slots.get(actor, [])
    assert mine and mine[0]["start"] == "11:00"
    for window in mine:
        overlapping = window["start"] < "11:00" and window["end"] > "10:00"
        assert not overlapping, "会議の時間は空きに出ない"
    # 会議は訪問に数えない
    assert db.execute("SELECT COUNT(*) AS c FROM visits").fetchone()["c"] == 0


def test_transfer_discharge_closes_absence(world):
    db, actor, pid = world
    absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": "2026-01-05"}, actor=actor)
    with homecare_store.transaction(db):
        meeting = meetings.create_tx(db, REGISTRY, pid, {"kind": "core.discharge_conference", "meeting_date": "2026-01-10",
                                                         "discharge_planned_on": "2026-01-15"}, actor=actor)
        result = meetings.transfer_discharge_tx(db, meeting["meeting_id"], expected_version=1, actor=actor)
    assert result["absence"]["ended_on"] == "2026-01-15"
    # 入院が開いていないときは拒む
    with pytest.raises(homecare_store.Conflict, match="^no_open_absence$"), homecare_store.transaction(db):
        meetings.transfer_discharge_tx(db, meeting["meeting_id"], expected_version=1, actor=actor)


def test_transfer_first_visit_uses_visit_path(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        meeting = meetings.create_tx(db, REGISTRY, pid, {"kind": "core.discharge_conference", "meeting_date": "2026-01-10",
                                                         "first_visit_pref_date": "2026-01-16"}, actor=actor)
        result = meetings.transfer_first_visit_tx(db, REGISTRY, meeting["meeting_id"],
                                                  {"kind": "pharmacy.transition_initial", "staff_id": actor},
                                                  expected_version=1, actor=actor)
    visit = result["visit"]
    assert visit["visit_date"] == "2026-01-16" and visit["kind"] == "pharmacy.transition_initial"
    assert "退院前カンファレンス" in (visit["note"] or "")


def test_care_team_meeting_fields(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        import homecare_organizations as organizations
        created = organizations.create_tx(db, {"name": "合成ケアマネ事業所", "kind": "caremanager"}, actor=actor)
        org_id = created["organization_id"]
        row = meetings.create_tx(db, REGISTRY, pid,
                                 {"kind": "core.care_team_meeting", "meeting_date": "2026-01-20", "meeting_reason": "renewal",
                                  "caremanager_organization_id": org_id, "attendance": "absent_with_reply",
                                  "conveyed_note": "合成の服用状況", "decided_note": "合成の決定", "careplan_received_on": "2026-01-21"},
                                 actor=actor)
    assert row["meeting_reason"] == "renewal" and row["attendance"] == "absent_with_reply"
    assert meetings.of_patient(db, pid) == [{**row, "organization_name": "合成ケアマネ事業所"}]
    with pytest.raises(homecare_records.InvalidFields) as exc, homecare_store.transaction(db):
        meetings.create_tx(db, REGISTRY, pid, {"kind": "core.care_team_meeting", "meeting_date": "2026-01-20",
                                               "attendance": "maybe"}, actor=actor)
    assert exc.value.fields == ["attendance"]
    with pytest.raises(homecare_records.InvalidFields) as exc, homecare_store.transaction(db):
        meetings.create_tx(db, REGISTRY, pid, {"kind": "core.care_team_meeting", "meeting_date": "2026-01-20",
                                               "meeting_reason": "bogus"}, actor=actor)
    assert exc.value.fields == ["meeting_reason"]


def test_meeting_answer_document_renders_and_records_the_output(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        meeting = meetings.create_tx(db, REGISTRY, pid,
                                     {"kind": "core.care_team_meeting", "meeting_date": "2026-01-08",
                                      "meeting_reason": "new", "attendance": "absent_with_reply",
                                      "participants_note": "本人、長男、主治医、ケアマネ",
                                      "conveyed_note": "合成の服薬の状況を伝えた"}, actor=actor)
    assert meeting["participants_note"] == "本人、長男、主治医、ケアマネ"
    document = meetings.issue_answer_document(db, meeting["meeting_id"], actor=actor)
    assert "合成の服薬の状況を伝えた" in document["html"] and "照会回答書" in document["html"]
    assert "本人、長男、主治医、ケアマネ" in document["html"]
    rows = db.execute("SELECT * FROM output_events WHERE report='meeting-answer-document'").fetchall()
    assert len(rows) == 1
    # 読取りは何も書かない
    before = db.execute("SELECT count(*) AS n FROM output_events").fetchone()["n"]
    meetings.render_answer_html(db, meeting["meeting_id"])
    assert db.execute("SELECT count(*) AS n FROM output_events").fetchone()["n"] == before


@pytest.mark.parametrize("bad", [
    {"meeting_date": "2026-02-29"}, {"first_visit_pref_date": "2026-04-31"}, {"careplan_received_on": "12/11"},
    {"start_time": False}, {"start_time": "24:05"}, {"end_time": "00:60"}, {"start_time": "12:00", "end_time": "12:00"},
    {"staff_ids": [True]}, {"staff_ids": [[1]]}, {"staff_ids": [9999]}, {"staff_ids": [1, 1]},
    {"attendance": ["absent"]}, {"meeting_reason": "unknown"}, {"caremanager_organization_id": True},
    {"discharge_rx_note": "長" * 201}, {"participants_note": "長" * 2001}, {"place": 4},
])
def test_meeting_checks_before_storing(world, bad):
    db, actor, pid = world
    values = {"kind": "core.care_team_meeting", "meeting_date": "2026-01-10", **bad}
    with pytest.raises(homecare_records.InvalidFields), homecare_store.transaction(db):
        meetings.create_tx(db, REGISTRY, pid, values, actor=actor)
    assert not meetings.of_patient(db, pid)


def test_meeting_transfers_check_the_reviewed_stay_and_visits(world):
    db, actor, pid = world

    def post(op, **body):
        return homecare_api.write(db, "meeting." + op, {"actor": actor, **body}, registry=REGISTRY,
                                  allowed=None, mcs_patients=list)

    def read():
        return homecare_api.read(db, "meetings", {"patient": pid}, registry=REGISTRY, mcs_patients=list)

    stay = absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": "2026-01-04"}, actor=actor)
    row = post("create", values={"patient": pid, "kind": "core.discharge_conference", "meeting_date": "2026-01-10",
                                 "discharge_planned_on": "2026-01-17", "first_visit_pref_date": "2026-01-19"})["record"]
    key = {"id": row["meeting_id"], "expected_version": row["version"]}
    old = read()
    assert old["day_visits"] == {"2026-01-19": []}
    absences.update(db, stay["absence_id"], {"note": "合成の変更"}, actor=actor, expected_version=stay["version"])
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        post("transfer-discharge", expected_hospital=old["hospital"], **key)
    assert post("transfer-discharge", expected_hospital=read()["hospital"], **key)["absence"]["ended_on"] == "2026-01-17"
    assert read()["hospital"] is None
    params = {"values": {"kind": "pharmacy.home_visit", "start_time": "09:30", "staff_id": actor},
              "expected_visits": old["day_visits"]["2026-01-19"], **key}
    visit = post("transfer-first-visit", **params)
    assert "warnings" in visit
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        post("transfer-first-visit", **params)
    assert read()["day_visits"]["2026-01-19"] == [{k: visit["visit"][k] for k in (
        "visit_id", "version", "kind", "status", "staff_id", "start_time")}]


def test_outdated_or_unauthorized_answer_leaves_no_output(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = meetings.create_tx(db, REGISTRY, pid,
                                 {"kind": "core.discharge_conference", "meeting_date": "2026-01-10",
                                  "conveyed_note": "合成の伝言 <確認>\n2行目"}, actor=actor)
    mid = row["meeting_id"]
    with pytest.raises(ValueError, match="actor_required"):
        meetings.issue_answer_document(db, mid, actor=99999, expected_version=row["version"])
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        meetings.issue_answer_document(db, mid, actor=actor, expected_version=row["version"] + 1)
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == 0
    document = meetings.issue_answer_document(db, mid, actor=actor, expected_version=row["version"])
    assert "退院前カンファレンス" in document["title"]
    assert ("伝えたことの要点", "合成の伝言 <確認>\n2行目") in document["fields"]
    assert "&lt;確認&gt;" in document["html"]
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == 1
