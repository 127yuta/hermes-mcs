"""Synthetic patient selection, facilities, MCS room links and the scope of follow-up marks."""
from datetime import date, timedelta
import sqlite3
import time

import pytest

import homecare_api
import homecare_links as links
import homecare_store
import homecare_visits as visits

from homecare_testkit import REGISTRY, first_staff, patient, staff


def test_scope_api_intersects_homecare_resolution_with_the_launch_scope(db):
    actor = first_staff(db)["staff_id"]
    row = patient(db, actor)
    links.link(db, row["patient_id"], 11, actor=actor, reason="合成")
    def available():
        return [{"project_id": 11}, {"project_id": 12}]
    answer = homecare_api.read(db, "scope", {"scope": "all"}, registry=REGISTRY, mcs_patients=available)
    assert answer["projects"] == [11, 12] and answer["patients"] == [row["patient_id"]]
    assert answer["unlinked"] == 0 and answer["unlinked_mcs"] == 1
    one = homecare_api.read(db, "scope", {"scope": f"person:{row['patient_id']}"}, registry=REGISTRY,
                            mcs_patients=available)
    assert one["projects"] == [11] and one["patients"] == [row["patient_id"]]


def test_facilities_and_units_are_recorded(db):
    actor = first_staff(db)["staff_id"]
    facility = homecare_api.write(db, "facility.create", {"values": {"name": "合成施設"}, "actor": actor},
                                  registry=REGISTRY, allowed=None, mcs_patients=list)["record"]
    unit = homecare_api.write(db, "facility-unit.create", {"values": {"facility_id": facility["facility_id"], "name": "北棟"}, "actor": actor},
                              registry=REGISTRY, allowed=None, mcs_patients=list)["record"]
    rows = homecare_api.read(db, "facilities", {}, registry=REGISTRY, mcs_patients=list)["items"]
    assert rows[0]["name"] == "合成施設" and rows[0]["units"][0]["unit_id"] == unit["unit_id"]
    with pytest.raises(ValueError, match="invalid_fields"):
        homecare_api.write(db, "facility.create", {"values": {"name": ""}, "actor": actor},
                           registry=REGISTRY, allowed=None, mcs_patients=list)


def test_followup_item_marks_are_separate_human_state(db):
    import homecare_followups
    actor = first_staff(db)["staff_id"]
    item_id, hidden = "0123456789abcdef0123456789abcdef", "f" * 32
    asked = []

    def in_scope(ids):
        asked.append(list(ids))
        return {item: 11 for item in ids if item == item_id}

    marked = homecare_api.write(db, "followup.mark", {"item": item_id, "action": "confirmed", "actor": actor}, registry=REGISTRY,
                                allowed=None, mcs_patients=list, followup_items=in_scope)["mark"]
    assert marked["item_id"] == item_id and marked["actor_staff_id"] == actor
    rows = homecare_api.read(db, "followup-marks", {"items": f"{hidden},{item_id}"}, registry=REGISTRY,
                             mcs_patients=list, followup_items=in_scope)["items"]
    assert [(row["item_id"], row["action"], row["actor_staff_id"], row["actor_name"]) for row in rows] == [
        (item_id, "confirmed", actor, "合成 薬剤師")]
    assert asked == [[item_id], [hidden, item_id]]
    assert db.execute("SELECT kind,entity_id,after_json FROM audit_events WHERE kind='followup_item.mark'").fetchone()[0] == \
        "followup_item.mark"
    with pytest.raises(ValueError, match="bad_request"):
        homecare_followups.mark(db, item_id, "closed", actor=actor, known_items=in_scope)


def test_followup_marks_stay_inside_the_callers_mcs_scope(db):
    actor = first_staff(db)["staff_id"]
    item_id = "0123456789abcdef0123456789abcdef"

    def mark(**scope):
        return homecare_api.write(db, "followup.mark", {"item": item_id, "action": "confirmed", "actor": actor},
                                  registry=REGISTRY, allowed=None, mcs_patients=list, **scope)

    # An item that does not exist, or whose patient is outside the scope, is refused the same way and leaves no row.
    for scope in ({}, {"followup_items": lambda ids: {}}):
        with pytest.raises(ValueError, match="not_found") as raised:
            mark(**scope)
        assert homecare_api.error_body(raised.value) == {"error": "not_found"}
    assert db.execute("SELECT count(*) FROM followup_item_marks").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='followup_item.mark'").fetchone()[0] == 0
    mark(followup_items=lambda ids: {item: 11 for item in ids})
    # A mark written while the patient was in scope is not returned once the scope no longer holds the item.
    for scope in ({}, {"followup_items": lambda ids: {}}):
        assert homecare_api.read(db, "followup-marks", {"items": item_id}, registry=REGISTRY, mcs_patients=list,
                                 **scope) == {"items": []}
    assert len(homecare_api.read(db, "followup-marks", {"items": item_id}, registry=REGISTRY, mcs_patients=list,
                                 followup_items=lambda ids: {item: 11 for item in ids})["items"]) == 1


def test_patient_rooms_are_one_to_one_and_facility_groups_hold_many_residents(db):
    me = first_staff(db)
    one, two = patient(db, me["staff_id"]), patient(db, me["staff_id"], name="合成 太郎")
    three = patient(db, me["staff_id"], name="合成 次郎")
    mcs = [{"project_id": 11, "patient_name": "合成　花子"}, {"project_id": 12, "patient_name": "合成 花"}]
    assert [row["project_id"] for row in links.candidates(db, one["patient_id"], mcs)] == [11]
    links.link(db, one["patient_id"], 11, actor=me["staff_id"])
    assert links.projects_of(db, one["patient_id"]) == [11] and links.patient_of(db, 11) == one["patient_id"]
    with pytest.raises(homecare_store.Conflict, match="already_linked"):
        links.link(db, two["patient_id"], 11, actor=me["staff_id"])
    with pytest.raises(homecare_store.Conflict, match="already_linked"):
        links.link(db, two["patient_id"], 11, actor=me["staff_id"], kind="facility_group")
    with pytest.raises(homecare_store.Conflict, match="already_linked"):
        links.link(db, one["patient_id"], 12, actor=me["staff_id"])
    links.link(db, two["patient_id"], 13, actor=me["staff_id"], kind="facility_group")
    links.link(db, three["patient_id"], 13, actor=me["staff_id"], kind="facility_group")
    assert links.residents_of(db, 13) == [two["patient_id"], three["patient_id"]]
    assert links.patient_of(db, 13) is None
    with pytest.raises(homecare_store.Conflict, match="already_linked"):
        links.link(db, patient(db, me["staff_id"], name="合成 花子2")["patient_id"], 13,
                   actor=me["staff_id"], kind="patient_room")
    with pytest.raises(homecare_store.Conflict, match="not_linked"):
        links.unlink(db, two["patient_id"], 11, actor=me["staff_id"])
    links.unlink(db, one["patient_id"], 11, actor=me["staff_id"], reason="合成の取り違え")
    assert links.projects_of(db, one["patient_id"]) == []
    links.link(db, one["patient_id"], 11, actor=me["staff_id"])
    assert [row["action"] for row in links.history(db, one["patient_id"])] == ["link", "unlink", "link"]  # newest first
    for statement in ("UPDATE patient_mcs_links SET project_id=99", "DELETE FROM patient_mcs_links",
                      "UPDATE audit_events SET kind='x'", "DELETE FROM audit_events"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(statement)


def test_bulk_link_candidates_exclude_group_suggestions_but_explicit_group_links_succeed(db):
    me = first_staff(db)
    one = patient(db, me["staff_id"])
    two = patient(db, me["staff_id"], name="合成 太郎", kana="ゴウセイ タロウ")
    rows = [
        {"project_id": 11, "patient_name": "合成 花子", "project_type": "patient"},
        {"project_id": 12, "patient_name": "合成 花子", "project_type": "patient"},
        {"project_id": 13, "patient_name": "施設 合成", "project_type": "group"},
        {"project_id": 14, "patient_name": "ごうせい はなこ", "project_type": "patient"}]
    scope = lambda: rows  # noqa: E731
    read = homecare_api.read(db, "link-candidates", {}, registry=REGISTRY, mcs_patients=scope)
    assert [row["project_id"] for row in read["rooms"]] == [11, 12, 14]
    first = next(row for row in read["patients"] if row["patient_id"] == one["patient_id"])
    assert [row["project_id"] for row in first["candidates"]] == [11, 12, 14]
    result = homecare_api.write(db, "link.bulk", {
        "actor": me["staff_id"], "reason": "導入時の確認", "rows": [
            {"patient": one["patient_id"], "project": 11},
            {"patient": two["patient_id"], "project": 11},
            {"patient": two["patient_id"], "project": 13}]},
        registry=REGISTRY, allowed=None, mcs_patients=scope)
    assert result["linked"] == 2
    assert [(row["ok"], row["error"] if not row["ok"] else None) for row in result["results"]] == [
        (True, None), (False, "already_linked"), (True, None)]
    assert links.projects_of(db, one["patient_id"]) == [11]
    assert links.residents_of(db, 13) == [two["patient_id"]]
    assert links.history(db, one["patient_id"])[0]["reason"] == "導入時の確認"
    three = patient(db, me["staff_id"], name="合成 次郎")
    homecare_api.write(db, "link", {"patient": three["patient_id"], "project": 13, "actor": me["staff_id"]},
                       registry=REGISTRY, allowed=None, mcs_patients=scope)
    assert links.residents_of(db, 13) == [two["patient_id"], three["patient_id"]]
    linked = homecare_api.read(db, "linked", {"project": 13}, registry=REGISTRY, mcs_patients=scope)
    assert linked["patient"] is None and [row["patient_id"] for row in linked["patients"]] == [
        two["patient_id"], three["patient_id"]]
    read = homecare_api.read(db, "link-candidates", {}, registry=REGISTRY, mcs_patients=scope)
    assert [row["project_id"] for row in read["rooms"]] == [12, 14]
    assert all(row["patient_id"] != one["patient_id"] for row in read["patients"])


def test_patient_choices_are_paged_scoped_and_include_no_clinical_or_contact_details(db):
    actor = first_staff(db)["staff_id"]
    ids = [patient(db, actor, name="同じ 氏名", kana="オナジ シメイ", caution_note="合成注意",
                   status="ended" if i == 0 else "active")["patient_id"] for i in range(32)]
    ordered = ids[1:] + ids[:1]

    def choices(**params):
        return homecare_api.read(db, "patients", {"choices": "1", **params},
                                 registry=REGISTRY, mcs_patients=list)

    queries = []
    db.set_trace_callback(queries.append)
    try:
        page = choices(q="おなじ  ｼﾒｲ")
    finally:
        db.set_trace_callback(None)
    assert page["more"] and [row["patient_id"] for row in page["items"]] == ordered[:30]
    assert all(set(row) == {"patient_id", "name", "kana", "status"} for row in page["items"])
    assert not any("FROM visits" in sql or "patient_mcs_links" in sql or "caution_note" in sql
                   or "SELECT *" in sql for sql in queries)
    tail = choices(q="同じ", offset="30")
    assert not tail["more"] and [row["patient_id"] for row in tail["items"]] == ordered[30:]
    assert choices(q=str(ids[0]))["items"] == tail["items"][-1:]
    assert choices(id=str(ids[0]))["items"] == tail["items"][-1:]
    assert choices(scope=f"person:{ids[-1]}", id=str(ids[0])) == {"items": [], "more": False}
    assert choices(scope=f"person:{ids[0]}")["items"] == tail["items"][-1:]
    assert choices(scope="mine", actor=actor)["items"] == []
    for invalid in ({"q": "合" * 101}, {"offset": "-1"}, {"id": 2**63}, {"scope": "mine"}):
        with pytest.raises(ValueError):
            choices(**invalid)


def test_api_lists_patients_not_participating_in_mcs(db):
    me = first_staff(db)
    linked_row = patient(db, me["staff_id"], name="合成 連携済み")
    unlinked_row = patient(db, me["staff_id"], name="合成 未連携")
    scope = lambda: [{"project_id": 11, "patient_name": "合成 連携済み"}]  # noqa: E731
    homecare_api.write(db, "link", {"patient": linked_row["patient_id"], "project": 11, "actor": me["staff_id"]},
                       registry=REGISTRY, allowed={11}, mcs_patients=scope)
    rows = homecare_api.read(db, "patients", {"link": "unlinked"}, registry=REGISTRY, mcs_patients=scope)["items"]
    ids = {row["patient_id"] for row in rows}
    assert unlinked_row["patient_id"] in ids and linked_row["patient_id"] not in ids
    assert all(row["project_id"] is None for row in rows)
    choices = homecare_api.read(db, "patients", {"link": "unlinked", "choices": "1"},
                                registry=REGISTRY, mcs_patients=scope)["items"]
    assert [item["patient_id"] for item in choices] == [unlinked_row["patient_id"]]


def test_scope_resolver_maps_people_facilities_units_and_home(db):
    import homecare_scope
    me = first_staff(db)
    clerk = staff(db, me["staff_id"])
    mine = patient(db, clerk["staff_id"], name="合成 受持")
    home = patient(db, clerk["staff_id"], name="合成 個人宅")
    resident = patient(db, clerk["staff_id"], name="合成 入居")
    ending = patient(db, clerk["staff_id"], name="合成 入居終了予定")
    future = patient(db, clerk["staff_id"], name="合成 入居予定")
    today = date.fromisoformat(visits.site_today())
    yesterday = (today - timedelta(days=1)).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    now = time.time()
    with db:
        db.execute("INSERT INTO facilities(facility_id,name,created_at,updated_at) VALUES(1,'合成施設',?,?)", (now, now))
        db.execute("INSERT INTO facility_units(unit_id,facility_id,name,created_at,updated_at) VALUES(2,1,'合成ユニット',?,?)", (now, now))
        db.execute("INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on) VALUES(?,1,2,'2026-01-01')",
                   (resident["patient_id"],))
        db.execute("INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on,ended_on) VALUES(?,1,2,?,?)",
                   (ending["patient_id"], yesterday, tomorrow))
        db.execute("INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on) VALUES(?,1,2,?)",
                   (future["patient_id"], tomorrow))
        db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) VALUES(?,?,?,?,?)",
                   (mine["patient_id"], clerk["staff_id"], "core.clerk", now, clerk["staff_id"]))
        db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,?,?,?)",
                   (mine["patient_id"], 101, "link", clerk["staff_id"], now))
        db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,?,?,?)",
                   (resident["patient_id"], 103, "link", clerk["staff_id"], now))
    mine_scope = homecare_scope.scope_projects(db, "mine", actor=clerk["staff_id"], mcs_projects={101, 102, 103})
    assert mine_scope["projects"] == frozenset({101}) and mine_scope["patients"] == frozenset({mine["patient_id"]})
    unit = homecare_scope.scope_projects(db, "unit:2", mcs_projects={101, 103})
    assert unit["projects"] == frozenset({103}) and unit["unlinked"] == 1
    facility = homecare_scope.scope_projects(db, "facility:1", mcs_projects={103})
    assert facility["patients"] == frozenset({resident["patient_id"], ending["patient_id"]})
    selected = homecare_api.read(db, "patients", {"scope": "unit:2", "q": "入居"},
                                 registry=REGISTRY, mcs_patients=lambda: [])
    assert {row["patient_id"] for row in selected["items"]} == facility["patients"]
    empty = homecare_api.read(db, "patients", {"scope": "home", "q": "入居終了予定"},
                              registry=REGISTRY, mcs_patients=lambda: [])
    assert empty["items"] == []
    import homecare_facilities
    assert homecare_facilities.list_facilities(db)[0]["residents"] == 2
    home_scope = homecare_scope.scope_projects(db, "home", mcs_projects={101, 102, 103})
    assert home_scope["patients"] == frozenset({mine["patient_id"], home["patient_id"], future["patient_id"]})
    assert home_scope["projects"] == frozenset({101})
    assert home_scope["unlinked"] == 2 and home_scope["unlinked_mcs"] == 1
    with pytest.raises(ValueError, match="actor_required"):
        homecare_scope.scope_projects(db, "mine")
    with pytest.raises(ValueError, match="bad_scope"):
        homecare_scope.scope_projects(db, "ward:1")


def test_scope_resolver_handles_six_hundred_patients_without_in_expansion(db):
    import homecare_scope
    me = first_staff(db)
    clerk = staff(db, me["staff_id"])
    now = time.time()
    with homecare_store.transaction(db):
        for number in range(600):
            pid = patient(db, clerk["staff_id"], name=f"合成 {number}")["patient_id"]
            db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,?,?,?)",
                       (pid, 1000 + number, "link", clerk["staff_id"], now))
    resolved = homecare_scope.scope_projects(db, "all", mcs_projects=range(1000, 1600))
    assert len(resolved["projects"]) == 600 and len(resolved["patients"]) == 600
