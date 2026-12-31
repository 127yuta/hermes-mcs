"""Synthetic-only visit episodes and work items: schema guards, write rules and api routes (#447)."""
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_visits as visits
import local_chat_homecare
import pharmacy_api
import pharmacy_episodes as episodes

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def actor(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)


@pytest.fixture
def patient(db, actor):
    return records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000"},
                          actor=actor["staff_id"], registry=REGISTRY)


def make_visit(db, actor, patient, *, kind="pharmacy.home_visit", status=None):
    visit = visits.create(db, REGISTRY, {"patient_id": patient["patient_id"], "kind": kind,
                                         "visit_date": "2026-11-24", "staff_id": actor["staff_id"]},
                          actor=actor["staff_id"])
    if status is not None:
        db.execute("UPDATE visits SET status=? WHERE visit_id=?", (status, visit["visit_id"]))
        db.commit()
        visit = dict(db.execute("SELECT * FROM visits WHERE visit_id=?", (visit["visit_id"],)).fetchone())
    return visit


def make_episode(db, actor, patient):
    visit = make_visit(db, actor, patient)
    return episodes.create_episode(db, {"visit_id": visit["visit_id"], "accompanying": "unknown"},
                                   actor=actor["staff_id"])


def make_work_item(db, actor, patient, **values):
    episode = make_episode(db, actor, patient)
    return episodes.create_work_item(db, {"episode_id": episode["episode_id"], "kind": "entry",
                                          "title": "合成の記入", **values}, actor=actor["staff_id"])


# ---- schema guards ----

def test_episode_patient_mismatch_is_refused_by_trigger(db, actor, patient):
    episode = make_episode(db, actor, patient)
    other = records.create(db, "patient", {"name": "合成 次郎", "kana": "ゴウセイ ジロウ", "phone": "000-0000-0000"},
                           actor=actor["staff_id"], registry=REGISTRY)
    with pytest.raises(sqlite3.IntegrityError, match="patient_mismatch"):
        db.execute("INSERT INTO pharmacy_visit_episodes(visit_id,patient_id,created_at,updated_at)"
                   " VALUES(?,?,0,0)", (episode["visit_id"], other["patient_id"]))
    db.rollback()


def test_episode_events_are_append_only(db, actor, patient):
    episode = make_episode(db, actor, patient)
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("UPDATE pharmacy_episode_events SET reason='x' WHERE episode_id=?", (episode["episode_id"],))
    db.rollback()
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_episode_events WHERE episode_id=?", (episode["episode_id"],))
    db.rollback()
    assert episodes.episode_events(db, episode["episode_id"])


def test_work_item_patient_mismatch_is_refused_by_trigger(db, actor, patient):
    item = make_work_item(db, actor, patient)
    with pytest.raises(sqlite3.IntegrityError, match="patient_mismatch"):
        db.execute("UPDATE pharmacy_work_items SET patient_id=patient_id+1 WHERE work_item_id=?",
                   (item["work_item_id"],))
    db.rollback()


# ---- episode.create ----

def test_episode_create_derives_the_patient_from_the_visit_and_writes_creation_event(db, actor, patient):
    visit = make_visit(db, actor, patient)
    episode = episodes.create_episode(db, {"visit_id": visit["visit_id"], "accompanying": "yes"},
                                      actor=actor["staff_id"])
    assert episode["patient_id"] == patient["patient_id"]
    assert episode["phase"] == "planned"
    assert episode["accompanying"] == "yes"
    events = episodes.episode_events(db, episode["episode_id"])
    assert [(event["from_phase"], event["to_phase"], event["actor_staff_id"]) for event in events] == [
        (None, "planned", actor["staff_id"])]
    kinds = [row["kind"] for row in db.execute(
        "SELECT kind FROM audit_events WHERE entity_id=? AND kind LIKE 'pharmacy.episode.%'", (episode["episode_id"],))]
    assert kinds == ["pharmacy.episode.create"]


def test_episode_create_refuses_a_second_episode_for_one_visit(db, actor, patient):
    visit = make_visit(db, actor, patient)
    episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor["staff_id"])
    with pytest.raises(ValueError, match="episode_exists"):
        episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor["staff_id"])


def test_episode_create_refuses_wrong_kind_non_planned_unknown_visit_and_input_patient(db, actor, patient):
    delivery = make_visit(db, actor, patient, kind="pharmacy.delivery")
    with pytest.raises(ValueError, match="invalid_visit_kind"):
        episodes.create_episode(db, {"visit_id": delivery["visit_id"]}, actor=actor["staff_id"])
    done = make_visit(db, actor, patient, status="done")
    with pytest.raises(ValueError, match="visit_not_planned"):
        episodes.create_episode(db, {"visit_id": done["visit_id"]}, actor=actor["staff_id"])
    cancelled = make_visit(db, actor, patient, status="cancelled")
    with pytest.raises(ValueError, match="visit_not_planned"):
        episodes.create_episode(db, {"visit_id": cancelled["visit_id"]}, actor=actor["staff_id"])
    with pytest.raises(ValueError, match="not_found"):
        episodes.create_episode(db, {"visit_id": 9999}, actor=actor["staff_id"])
    with pytest.raises(records.InvalidFields):
        episodes.create_episode(db, {"visit_id": make_visit(db, actor, patient)["visit_id"],
                                     "patient_id": patient["patient_id"]}, actor=actor["staff_id"])
    with pytest.raises(records.InvalidFields):
        episodes.create_episode(db, {"visit_id": make_visit(db, actor, patient)["visit_id"],
                                     "accompanying": "sometimes"}, actor=actor["staff_id"])


# ---- episode.update ----

def test_episode_update_edits_only_accompanying_with_a_version_check(db, actor, patient):
    episode = make_episode(db, actor, patient)
    updated = episodes.update_episode(db, episode["episode_id"], {"accompanying": "no"},
                                      expected_version=episode["version"], actor=actor["staff_id"])
    assert updated["accompanying"] == "no"
    assert updated["version"] == episode["version"] + 1
    assert updated["phase"] == "planned"
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        episodes.update_episode(db, episode["episode_id"], {"accompanying": "yes"},
                                expected_version=episode["version"], actor=actor["staff_id"])
    for bad in ({"phase": "departed"}, {"departed_at": 1.0}, {"patient_id": patient["patient_id"]},
                {"visit_id": episode["visit_id"]}, {"accompanying": "invalid"}):
        with pytest.raises(records.InvalidFields):
            episodes.update_episode(db, episode["episode_id"], bad,
                                    expected_version=updated["version"], actor=actor["staff_id"])


# ---- work item writes ----

def test_work_item_create_derives_patient_and_open_status_and_audits(db, actor, patient):
    item = make_work_item(db, actor, patient, priority="high", due_date="2026-12-01")
    assert item["status"] == "open"
    assert item["priority"] == "high"
    assert item["due_date"] == "2026-12-01"
    assert item["patient_id"] == patient["patient_id"]
    assert item["assignee_staff_id"] is None
    kinds = [row["kind"] for row in db.execute(
        "SELECT kind FROM audit_events WHERE entity_id=? AND kind LIKE 'pharmacy.work_item.%'", (item["work_item_id"],))]
    assert kinds == ["pharmacy.work_item.create"]


def test_work_item_create_rejects_business_state_and_derived_fields(db, actor, patient):
    episode = make_episode(db, actor, patient)
    base = {"episode_id": episode["episode_id"], "kind": "entry", "title": "合成の記入"}
    for extra in ({"status": "done"}, {"blocked_reason": "x"}, {"completed_by": actor["staff_id"]},
                  {"completed_at": 1.0}, {"patient_id": patient["patient_id"]}):
        with pytest.raises(records.InvalidFields):
            episodes.create_work_item(db, base | extra, actor=actor["staff_id"])


def test_work_item_create_validates_fields(db, actor, patient):
    episode = make_episode(db, actor, patient)
    base = {"episode_id": episode["episode_id"], "kind": "entry", "title": "合成の記入"}
    for bad in ({"kind": "unknown_kind"}, {"title": ""}, {"title": "x" * 101}, {"priority": "low"},
                {"due_date": "2026-02-30"}, {"due_date": "2026-1-5"}, {"assignee_staff_id": 9999}):
        with pytest.raises(records.InvalidFields):
            episodes.create_work_item(db, base | bad, actor=actor["staff_id"])
    with pytest.raises(ValueError, match="not_found"):
        episodes.create_work_item(db, base | {"episode_id": 9999}, actor=actor["staff_id"])


def test_work_item_kind_vocabulary_is_the_specified_set():
    assert episodes.WORK_ITEM_KINDS == ("entry", "packaging", "audit", "stapling", "set", "delivery", "drug_history",
                                        "report", "plan_review", "dispensing_exception", "remaining_medication")


def test_work_item_update_edits_only_metadata_and_assign_requires_active_staff(db, actor, patient):
    item = make_work_item(db, actor, patient)
    updated = episodes.update_work_item(db, item["work_item_id"], {"title": "合成の記入2", "due_date": "2026-12-05"},
                                        expected_version=item["version"], actor=actor["staff_id"])
    assert updated["title"] == "合成の記入2"
    assert updated["due_date"] == "2026-12-05"
    assert updated["priority"] == item["priority"]
    for bad in ({"status": "done"}, {"blocked_reason": "x"}, {"completed_by": actor["staff_id"]},
                {"episode_id": item["episode_id"]}, {"assignee_staff_id": actor["staff_id"]}):
        with pytest.raises(records.InvalidFields):
            episodes.update_work_item(db, item["work_item_id"], bad,
                                      expected_version=updated["version"], actor=actor["staff_id"])
    assigned = episodes.assign_work_item(db, item["work_item_id"], actor["staff_id"],
                                         expected_version=updated["version"], actor=actor["staff_id"])
    assert assigned["assignee_staff_id"] == actor["staff_id"]
    assert assigned["assignee_name"] == "合成 薬剤師"
    inactive = records.create(db, "staff", {"name": "合成 退職者"}, actor=actor["staff_id"], registry=REGISTRY)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (inactive["staff_id"],))
    db.commit()
    with pytest.raises(records.InvalidFields):
        episodes.assign_work_item(db, item["work_item_id"], inactive["staff_id"],
                                  expected_version=assigned["version"], actor=actor["staff_id"])
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        episodes.assign_work_item(db, item["work_item_id"], actor["staff_id"],
                                  expected_version=item["version"], actor=actor["staff_id"])


@pytest.mark.parametrize("change, error", [
    ({"status": "cancelled"}, "visit_cancelled"),
    ({"kind": "pharmacy.delivery"}, "invalid_visit_kind"),
])
def test_episode_writes_follow_the_parent_visit_without_rewriting_history(db, actor, patient, change, error):
    staff_id = actor["staff_id"]
    parent = make_episode(db, actor, patient)
    eid, vid = parent["episode_id"], parent["visit_id"]
    events = episodes.episode_events(db, eid)

    def write(op, body):
        return pharmacy_api.write(db, op, body, actor=staff_id, registry=REGISTRY)["record"]

    # Post-visit documentation remains possible. The visit has its own version and lifecycle.
    done = visits.update(db, REGISTRY, vid, {"status": "done", "actual_start_time": "10:00", "actual_end_time": "10:30"},
                         expected_version=visits.visit(db, vid)["version"], actor=staff_id)
    create = {"values": {"episode_id": eid, "title": "合成の報告", "kind": "report"}}
    item = write("work_item.create", create)
    target = {"id": item["work_item_id"], "expected_version": item["version"]}
    blocked = visits.update(db, REGISTRY, vid, change, expected_version=done["version"], actor=staff_id)
    edit = {"id": eid, "expected_version": parent["version"], "values": {"accompanying": "yes"}}
    update = {**target, "values": {"priority": "urgent"}}
    assign = {**target, "staff_id": staff_id}
    count = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
    for op, body in (("episode.update", edit), ("work_item.create", create),
                     ("work_item.update", update), ("work_item.assign", assign)):
        with pytest.raises(ValueError, match=error):
            write(op, body)
    assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == count
    # The stored records do not change; only the current visit context follows the parent.
    context = {"visit_status": blocked["status"], "visit_kind": blocked["kind"]}
    assert episodes.episode(db, eid) == parent | context
    assert episodes.work_items(db, episode_id=eid, status="open") == [item | context]
    assert episodes.episode_events(db, eid) == events

    visits.update(db, REGISTRY, vid, {"status": "planned", "kind": "pharmacy.home_visit"},
                  expected_version=blocked["version"], actor=staff_id)
    assert write("episode.update", edit)["accompanying"] == "yes"
    assert write("work_item.create", create)["work_item_id"] != item["work_item_id"]
    updated = write("work_item.update", update)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write("work_item.assign", assign)
    assigned = write("work_item.assign", {**assign, "expected_version": updated["version"]})
    assert assigned["assignee_staff_id"] == staff_id and assigned["priority"] == "urgent"
    assert episodes.episode_events(db, eid) == events


def test_writes_require_an_actor_and_a_transaction(db, actor, patient):
    visit = make_visit(db, actor, patient)
    with pytest.raises(ValueError, match="actor_required"):
        episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=None)
    with pytest.raises(RuntimeError, match="outside transaction"):
        episodes.create_episode_tx(db, {"visit_id": visit["visit_id"]}, actor=actor["staff_id"])


# ---- reads and api routes ----

def test_episode_and_work_item_reads_page_and_filter(db, actor, patient):
    first = make_episode(db, actor, patient)
    second_visit = make_visit(db, actor, patient)
    second = episodes.create_episode(db, {"visit_id": second_visit["visit_id"]}, actor=actor["staff_id"])
    listed = episodes.episodes_of_patient(db, patient["patient_id"])
    assert listed[0]["visit_created_at"] == second_visit["created_at"]
    assert [row["episode_id"] for row in listed] == [second["episode_id"], first["episode_id"]]
    assert episodes.episode_of_visit(db, first["visit_id"])["episode_id"] == first["episode_id"]
    assert episodes.episode_of_visit(db, 9999) is None
    item = episodes.create_work_item(db, {"episode_id": first["episode_id"], "kind": "packaging",
                                          "title": "合成の分包"}, actor=actor["staff_id"])
    other = episodes.create_work_item(db, {"episode_id": second["episode_id"], "kind": "entry",
                                           "title": "合成の記入"}, actor=actor["staff_id"])
    assert [row["work_item_id"] for row in episodes.work_items(db)] == [other["work_item_id"], item["work_item_id"]]
    by_episode = episodes.work_items(db, episode_id=first["episode_id"])
    assert [row["work_item_id"] for row in by_episode] == [item["work_item_id"]]
    by_status = episodes.work_items(db, status="open")
    assert len(by_status) == 2
    with pytest.raises(ValueError, match="bad_request"):
        episodes.work_items(db, status="half_open")
    by_assignee = episodes.work_items(db, assignee=actor["staff_id"])
    assert by_assignee == []


@pytest.mark.parametrize("change", ["reassign", "add"])
def test_work_item_cursor_keeps_older_assignments_when_first_page_changes(db, actor, patient, change):
    staff_id = actor["staff_id"]
    other = records.create(db, "staff", {"name": "合成 職員"}, actor=staff_id, registry=REGISTRY)["staff_id"]
    eid = make_episode(db, actor, patient)["episode_id"]
    filters = {"patient": str(patient["patient_id"]), "episode": str(eid), "status": "open", "assignee": str(staff_id)}

    def create(assignee):
        return episodes.create_work_item(db, {"episode_id": eid, "kind": "report", "title": "合成の報告",
                                              "assignee_staff_id": assignee}, actor=other)

    def read(**params):
        return pharmacy_api.read(db, "work-items", filters | params, registry=REGISTRY)

    oldest = create(staff_id)
    create(other)
    older = create(staff_id)
    newest = [create(staff_id) for _ in range(episodes.PAGE_SIZE)]
    first = read()
    assert first["items"] == newest[::-1] and first["more"] is True
    assert first["next_before"] == newest[0]["work_item_id"]
    assert read(offset="0") == {"items": first["items"], "more": True}
    assert read(offset=str(episodes.PAGE_SIZE)) == {"items": [older, oldest], "more": False}

    if change == "reassign":
        episodes.assign_work_item(db, first["next_before"], other, expected_version=newest[0]["version"], actor=other)
    else:
        create(staff_id)
    assert read(before=str(first["next_before"])) == {"items": [older, oldest], "more": False, "next_before": None}
    assert read(before=oldest["work_item_id"]) == {"items": [], "more": False, "next_before": None}


def test_work_item_cursor_rejects_invalid_ids_and_mixed_paging(db):
    for before in (None, "", "0", -1, True, 1.5, "1e3", str(2**63)):
        with pytest.raises(ValueError, match="bad_request"):
            pharmacy_api.read(db, "work-items", {"before": before}, registry=REGISTRY)
    for offset in ("0", "1", ""):
        with pytest.raises(ValueError, match="bad_request"):
            pharmacy_api.read(db, "work-items", {"before": "1", "offset": offset}, registry=REGISTRY)


def test_api_routes_roundtrip_and_refusals_are_fixed_codes(db, actor, patient):
    visit = make_visit(db, actor, patient)
    created = pharmacy_api.write(db, "episode.create", {"values": {"visit_id": visit["visit_id"]}},
                                 actor=actor["staff_id"], registry=REGISTRY)["record"]
    assert created["phase"] == "planned"
    single = pharmacy_api.read(db, "episodes", {"visit": str(visit["visit_id"])}, registry=REGISTRY)
    assert single["episode"]["episode_id"] == created["episode_id"]
    listed = pharmacy_api.read(db, "episodes", {"patient": str(patient["patient_id"])}, registry=REGISTRY)
    assert [row["episode_id"] for row in listed["items"]] == [created["episode_id"]]
    assert listed["more"] is False
    with pytest.raises(ValueError, match="bad_request"):
        pharmacy_api.read(db, "episodes", {}, registry=REGISTRY)
    item = pharmacy_api.write(db, "work_item.create",
                              {"values": {"episode_id": created["episode_id"], "kind": "report", "title": "合成の報告"}},
                              actor=actor["staff_id"], registry=REGISTRY)["record"]
    rows = pharmacy_api.read(db, "work-items", {"episode": str(created["episode_id"])}, registry=REGISTRY)
    assert [row["work_item_id"] for row in rows["items"]] == [item["work_item_id"]]
    updated = pharmacy_api.write(db, "work_item.update",
                                 {"id": item["work_item_id"], "expected_version": item["version"],
                                  "values": {"priority": "urgent"}},
                                 actor=actor["staff_id"], registry=REGISTRY)["record"]
    assert updated["priority"] == "urgent"
    assigned = pharmacy_api.write(db, "work_item.assign",
                                  {"id": item["work_item_id"], "expected_version": updated["version"],
                                   "staff_id": actor["staff_id"]},
                                  actor=actor["staff_id"], registry=REGISTRY)["record"]
    assert assigned["assignee_staff_id"] == actor["staff_id"]


def test_the_write_ops_are_declared_in_the_route_registry():
    for op in ("episode.create", "episode.update", "work_item.create", "work_item.update", "work_item.assign"):
        assert op in pharmacy_api.WRITES
        assert pharmacy_api.WRITES[op]["transactional"] is True
    assert "episodes" in pharmacy_api.READS
    assert "work-items" in pharmacy_api.READS


def test_existing_rows_survive_the_migration(db, actor, patient):
    # The fixture database migrates through 0024 with rows written before it, like an existing ledger.
    visit = make_visit(db, actor, patient)
    row = dict(db.execute("SELECT * FROM visits WHERE visit_id=?", (visit["visit_id"],)).fetchone())
    assert row["status"] == "planned"
    assert dict(db.execute("SELECT name FROM patients WHERE patient_id=?",
                           (patient["patient_id"],)).fetchone())["name"] == "合成 花子"


def test_episode_lookup_checks_both_visit_and_patient(db, actor, patient):
    entry = make_episode(db, actor, patient)
    other = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor["staff_id"], registry=REGISTRY)
    query = {"visit": str(entry["visit_id"]), "patient": str(patient["patient_id"])}
    assert pharmacy_api.read(db, "episodes", query, registry=REGISTRY)["episode"] == entry
    with pytest.raises(ValueError, match="not_found"):
        pharmacy_api.read(db, "episodes", {**query, "patient": str(other["patient_id"])}, registry=REGISTRY)


@pytest.mark.parametrize("bad", [False, 0, [], {}])
def test_invalid_due_date_does_not_clear_the_existing_date(db, actor, patient, bad):
    item = make_work_item(db, actor, patient, due_date="2026-12-28")
    with pytest.raises(records.InvalidFields) as error:
        episodes.update_work_item(db, item["work_item_id"], {"due_date": bad},
                                  expected_version=item["version"], actor=actor["staff_id"])
    assert error.value.fields == ["due_date"]
    assert episodes.work_item(db, item["work_item_id"]) == item
    cleared = episodes.update_work_item(db, item["work_item_id"], {"due_date": ""},
                                        expected_version=item["version"], actor=actor["staff_id"])
    assert cleared["due_date"] is None


def test_non_integer_targets_cannot_alias_an_existing_episode_or_work_item(db, actor, patient):
    item = make_work_item(db, actor, patient)
    parent = episodes.episode(db, item["episode_id"])
    assert parent["episode_id"] == item["work_item_id"] == 1
    actor_id = actor["staff_id"]
    for bad in (True, 1.0, "1", 2**63):
        with pytest.raises(records.InvalidFields, match="invalid_fields"):
            episodes.update_episode(db, bad, {"accompanying": "yes"}, expected_version=1, actor=actor_id)
        with pytest.raises(records.InvalidFields, match="invalid_fields"):
            episodes.update_work_item(db, bad, {"priority": "urgent"}, expected_version=1, actor=actor_id)
        with pytest.raises(records.InvalidFields, match="invalid_fields"):
            episodes.assign_work_item(db, bad, actor_id, expected_version=1, actor=actor_id)
    assert episodes.episode(db, parent["episode_id"]) == parent
    assert episodes.work_item(db, item["work_item_id"]) == item
    assert len(episodes.episode_events(db, parent["episode_id"])) == 1


def test_work_item_invalid_text_and_empty_edits_leave_versions_and_audit_unchanged(db, actor, patient):
    item = make_work_item(db, actor, patient, due_date="2028-02-29", priority="high")
    actor_id = actor["staff_id"]
    base = {"episode_id": item["episode_id"], "kind": "report"}
    target = {"id": item["work_item_id"], "expected_version": item["version"]}
    with pytest.raises(records.InvalidFields) as empty:
        pharmacy_api.write(db, "work_item.update", {**target, "values": {}}, actor=actor_id, registry=REGISTRY)
    assert empty.value.fields == ["values"]
    for title in ("\x00合成", "合成\x00記入", "合成\ud800"):
        for op, body in (("work_item.create", {"values": {**base, "title": title}}),
                         ("work_item.update", {**target, "values": {"title": title}})):
            with pytest.raises(records.InvalidFields) as err:
                pharmacy_api.write(db, op, body, actor=actor_id, registry=REGISTRY)
            assert err.value.fields == ["title"]
    assert episodes.work_items(db) == [item]
    assert [row["kind"] for row in db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.work_item.%'")] == ["pharmacy.work_item.create"]
    result = pharmacy_api.write(db, "work_item.update", {**target, "values": {"title": " 合成の修正𠮷 "}},
                                actor=actor_id, registry=REGISTRY)["record"]
    assert (result["title"], result["due_date"], result["priority"]) == ("合成の修正𠮷", "2028-02-29", "high")
    assert result["version"] == item["version"] + 1


def test_episode_and_item_api_reject_workflow_instructions_before_saving_metadata(db, actor, patient):
    visit = make_visit(db, actor, patient)
    staff_id = actor["staff_id"]

    def save(op, values, forbidden, **target):
        body = {"actor": staff_id, "values": values, **target}
        count = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
        for key, value in forbidden.items():
            for extra in ({key: value}, {"values": {**values, key: value}}):
                with pytest.raises(records.InvalidFields) as err:
                    pharmacy_api.write(db, op, body | extra, actor=staff_id, registry=REGISTRY)
                assert err.value.fields == ["values"]
        assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == count
        return pharmacy_api.write(db, op, body, actor=staff_id, registry=REGISTRY)["record"]

    phase = {"phase": "cancelled", "departed_at": 1.0}
    parent = save("episode.create", {"visit_id": visit["visit_id"]}, phase)
    eid = parent["episode_id"]
    updated = save("episode.update", {"accompanying": "yes"}, phase, id=eid, expected_version=parent["version"])
    assert (updated["phase"], updated["accompanying"], updated["version"]) == ("planned", "yes", 2)
    assert len(episodes.episode_events(db, eid)) == 1

    state = {"status": "done", "completed_at": 1.0, "completed_by": staff_id, "blocked_reason": "合成の保留"}
    item = save("work_item.create", {"episode_id": eid, "kind": "report", "title": "合成の報告"}, state)
    edited = save("work_item.update", {"priority": "urgent"}, state,
                  id=item["work_item_id"], expected_version=item["version"])
    assert (edited["status"], edited["priority"], edited["version"]) == ("open", "urgent", 2)
    assert episodes.work_items(db, episode_id=eid) == [edited]


def test_assign_rejects_workflow_instructions_without_updating_the_work_item(db, actor, patient):
    item = make_work_item(db, actor, patient)
    base = {"id": item["work_item_id"], "actor": actor["staff_id"], "staff_id": actor["staff_id"],
            "expected_version": item["version"]}

    def assign(body):
        return pharmacy_api.write(db, "work_item.assign", body, actor=actor["staff_id"], registry=REGISTRY)["record"]

    for extra in ({"status": "done"}, {"blocked_reason": "合成の保留"}, {"completed_by": actor["staff_id"]},
                  {"completed_at": 1.0}, {"patient_id": patient["patient_id"]}, {"episode_id": item["episode_id"]}):
        for payload in (extra, {"values": extra}):
            with pytest.raises(records.InvalidFields) as err:
                assign(base | payload)
            assert err.value.fields == ["values"]
    assert episodes.work_item(db, item["work_item_id"]) == item
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.work_item.assign'").fetchone()[0] == 0
    assigned = assign(base)
    assert assigned["assignee_staff_id"] == actor["staff_id"] and assigned["status"] == "open"
    assert assigned["version"] == item["version"] + 1


# ---- work that is finished, and the confirmed record it does not prove ----

def finished_visit(db, actor, patient, **values):
    """A visit that took place, with one work item in the state asked for, ready for any mark on its record."""
    status = values.pop("status", "open")
    item = make_work_item(db, actor, patient, **values)
    if status != "open":
        item = episodes.transition_work_item(db, REGISTRY, item["work_item_id"], status,
                                             reason="合成の理由" if status in ("blocked", "cancelled") else None,
                                             expected_version=item["version"], actor=actor["staff_id"])
    db.execute("UPDATE visits SET status='done' WHERE visit_id=?", (item["visit_id"],))
    db.commit()
    return item


def mark_record(db, actor, patient, visit_id, kind, status):
    """Store the drug history, or the report on a confirmed drug history, with the status asked for; none is no row."""
    if kind == "drug_history" and status == "none":
        return
    record = db.execute("INSERT INTO pharmacy_visit_records(visit_id,patient_id,status,created_at,updated_at) VALUES(?,?,?,1,1)",
                        (visit_id, patient["patient_id"], status if kind == "drug_history" else "confirmed")).lastrowid
    if kind == "report" and status != "none":
        db.execute("INSERT INTO pharmacy_reports(record_id,patient_id,recipient_kind,snapshot_json,status,created_by,"
                   "created_at,updated_at) VALUES(?,?,'physician','{}',?,?,1,1)",
                   (record, patient["patient_id"], status, actor["staff_id"]))
    db.commit()


def work_board(db, *, allowed=None, **params):
    return homecare_api.read(db, "pharmacy/work-items", {"through": "2026-11-24", **params}, registry=REGISTRY, allowed=allowed)


def without_record(db, kind, **params):
    """What the derived list says about one kind of record: absent, or present with or without finished work."""
    rows = work_board(db, unrecorded="1", **params)["items"]
    assert all(set(row["finished"]) <= set(row["missing"]) for row in rows), "確定の記録がある種別は載せない"
    return ["finished" if kind in row["finished"] else "plain" for row in rows if kind in row["missing"]]


@pytest.mark.parametrize("kind", ["drug_history", "report"])
@pytest.mark.parametrize("record", ["none", "draft", "confirmed"])
@pytest.mark.parametrize("status", episodes.WORK_ITEM_STATUSES)
def test_finished_work_keeps_a_visit_without_a_confirmed_record_in_reach(db, actor, patient, status, record, kind):
    item = finished_visit(db, actor, patient, kind=kind, status=status)
    mark_record(db, actor, patient, item["visit_id"], kind, record)
    before = "\n".join(db.iterdump())
    unfinished = [row["work_item_id"] for row in work_board(db, order="due")["items"]]
    listed = without_record(db, kind)
    if status in episodes.UNFINISHED:
        assert (unfinished, listed) == ([item["work_item_id"]], []), "未完了の作業がある種別は作業の行だけに出す"
    else:
        expected = [] if record == "confirmed" else ["finished" if status == "done" else "plain"]
        assert (unfinished, listed) == ([], expected), "済みでも確定の記録は別に示し、取消は済みと読まない"
    assert "\n".join(db.iterdump()) == before, "読むだけで作業・報告を作らず、状態も変えない"


@pytest.mark.parametrize("kind", ["drug_history", "report"])
def test_a_visit_is_listed_once_for_each_kind_of_record(db, actor, patient, kind):
    other = "report" if kind == "drug_history" else "drug_history"
    item = finished_visit(db, actor, patient, kind=kind, status="done")
    visit = item["visit_id"]

    def rows():
        return [(row["visit_id"], row["missing"], row["finished"]) for row in work_board(db, unrecorded="1")["items"]]

    def add(name):
        return episodes.create_work_item(db, {"episode_id": item["episode_id"], "kind": name, "title": "合成の作業"},
                                         actor=actor["staff_id"])

    def turn(row, status):
        episodes.transition_work_item(db, REGISTRY, row["work_item_id"], status,
                                      reason="合成の理由" if status == "cancelled" else None,
                                      expected_version=row["version"], actor=actor["staff_id"])

    assert rows() == [(visit, ["drug_history", "report"], [kind])]
    second = add(other)
    assert rows() == [(visit, [kind], [kind])], "未完了の別の種別は作業の行が示す"
    again = add(kind)
    assert rows() == [], "同じ種別に未完了があれば二重に出さない"
    turn(again, "cancelled")
    assert rows() == [(visit, [kind], [kind])]
    turn(second, "done")
    assert rows() == [(visit, ["drug_history", "report"], ["drug_history", "report"])]


def test_the_two_lists_follow_the_work_owner_and_the_visit_owner(db, actor, patient):
    visitor = actor["staff_id"]
    owner = records.create(db, "staff", {"name": "合成 事務"}, actor=visitor, registry=REGISTRY)["staff_id"]
    waiting = finished_visit(db, actor, patient, kind="report", assignee_staff_id=owner)
    settled = finished_visit(db, actor, patient, kind="report", status="done", assignee_staff_id=owner)
    for who, work, visits_of in ((owner, [waiting["visit_id"]], []), (visitor, [], [settled["visit_id"]])):
        assert [row["visit_id"] for row in work_board(db, order="due", assignee=str(who))["items"]] == work
        assert [row["visit_id"] for row in work_board(db, unrecorded="1", assignee=str(who))["items"]
                if "report" in row["missing"]] == visits_of
    # The line read again after a refused save: this patient's one record, whatever its state, and only in the scope.
    def one(row, *, allowed=None, patient_id=patient["patient_id"]):
        query = local_chat_homecare._read_params("pharmacy/work-items", f"patient={patient_id}&id={row['work_item_id']}")
        return homecare_api.read(db, "pharmacy/work-items", query, registry=REGISTRY, allowed=allowed)["items"]

    for row, state in ((waiting, "open"), (settled, "done")):
        found, = one(row)
        assert (found["work_item_id"], found["status"], found["version"]) == (row["work_item_id"], state, row["version"])
        assert not one(row, patient_id=patient["patient_id"] + 1)
        with pytest.raises(ValueError, match="project_not_allowed"):
            one(row, allowed=set())
    assert not work_board(db, allowed=set(), order="due")["items"]
    assert not work_board(db, allowed=set(), unrecorded="1")["items"], "範囲外の患者は作業済みでも出さない"


def test_correcting_the_details_sends_only_what_changed_and_moves_the_line(db, actor, patient):
    first = make_work_item(db, actor, patient, title="合成の作業1", due_date="2026-11-23", assignee_staff_id=actor["staff_id"])
    second = make_work_item(db, actor, patient, title="合成の作業2", due_date="2026-11-24")

    def shown(**params):
        result = work_board(db, order="due", **params)
        return [row["work_item_id"] for row in result["items"]], result["totals"]["overdue"]

    def correct(item, values, version=None):
        return homecare_api.write(db, "pharmacy/work_item.update",
                                  {"actor": actor["staff_id"], "id": item["work_item_id"], "values": values,
                                   "expected_version": item["version"] if version is None else version},
                                  registry=REGISTRY, allowed=None)["record"]

    assert shown() == ([first["work_item_id"], second["work_item_id"]], 1)
    assert shown(overdue="1")[0] == [first["work_item_id"]], "当日が期限の作業は超過に含めない"
    raised = correct(second, {"priority": "urgent"})
    assert raised == second | {"priority": "urgent", "version": second["version"] + 1, "updated_at": raised["updated_at"]}
    assert shown() == ([second["work_item_id"], first["work_item_id"]], 1)
    cleared = correct(first, {"due_date": None})
    assert (cleared["due_date"], cleared["title"], cleared["assignee_staff_id"]) == (None, "合成の作業1", actor["staff_id"])
    assert shown() == ([second["work_item_id"], first["work_item_id"]], 0)
    before = "\n".join(db.iterdump())
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        correct(first, {"title": "合成の古い画面"})
    assert "\n".join(db.iterdump()) == before, "別の端末の変更を古い画面から上書きしない"
