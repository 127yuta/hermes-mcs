"""合成処方の工程、権限、差し戻しと出力の記録。"""
import json
import sqlite3

import pytest

import homecare_settings
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_episodes
import pharmacy_prescriptions
from rx_testkit import line


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "synthetic.db")
    actor = kit.first_staff(db, admin=True)["staff_id"]
    other = kit.staff(db, actor, "合成 監査", ("pharmacy.pharmacist",))["staff_id"]
    clerk = kit.staff(db, actor)["staff_id"]
    patient = kit.patient(db, actor)["patient_id"]
    rx = pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20",
                                            "lines": [line(days=7)]}, actor=actor)
    yield db, actor, other, clerk, rx
    db.close()


def write(db, actor, op, **body):
    return pharmacy_api.write(db, "dispensing." + op, body, actor=actor, registry=kit.REGISTRY)["record"]


def create(db, actor, rx, **values):
    return write(db, actor, "create", prescription=rx["prescription_id"], expected_version=rx["version"], **values)


def step(db, actor, order, action="done", **body):
    return write(db, actor, "step", id=order["order_id"], expected_version=order["version"], action=action,
                 **{"step": order["step"], **body})


def checks(staff):
    return {key: {"staff_id": staff, "result": "done", "reason": ""}
            for key in ("prescription", "drug", "packaging", "label", "patient")}


@pytest.mark.parametrize("kind", ["regular", "temporary", "partial"])
def test_order_sequence_and_reaudit(world, kind):
    db, actor, other, clerk, rx = world
    first = create(db, actor, rx, kind=kind)
    assert first["kind"] == kind
    with pytest.raises(ValueError, match="audit_incomplete"):
        step(db, actor, first, step="set")
    started = step(db, actor, first, "start")
    packaging = step(db, actor, started)
    with pytest.raises(homecare_store.Conflict):
        step(db, actor, started)
    with pytest.raises(ValueError, match="invalid_fields"):
        step(db, actor, packaging, "not_applicable", reason=" ")
    audit = step(db, actor, packaging, "not_applicable", reason="一包化なし")
    with pytest.raises(ValueError, match="pharmacist_required"):
        step(db, clerk, audit, checks=checks(clerk))
    with pytest.raises(ValueError, match="invalid_fields"):
        step(db, other, audit, checks={})
    items = checks(clerk)
    items["packaging"]["result"] = "not_applicable"
    with pytest.raises(ValueError, match="invalid_fields"):
        step(db, other, audit, checks=items)
    items["packaging"]["reason"] = "対象外"
    stapling = step(db, other, audit, checks=items)
    assert stapling["events"][-1]["actor_staff_id"] == other
    assert stapling["events"][-1]["checks"] == items
    assembly = step(db, clerk, stapling)
    returned = step(db, other, assembly, "remand", step="packaging", reason="合成の再確認")
    assert returned["step"] == "packaging"
    again = step(db, clerk, returned)
    with pytest.raises(ValueError, match="audit_incomplete"):
        step(db, clerk, again, step="set")
    ready = step(db, clerk, step(db, clerk, step(db, other, again, checks=checks(clerk))))
    assert ready["status"] == "ready"
    with pytest.raises(homecare_store.Conflict, match="order_exists"):
        create(db, actor, rx, kind=kind)
    for target in ("input", "audit", "stapling", "set"):
        with pytest.raises(ValueError, match="pharmacist_required"):
            step(db, clerk, ready, "remand", step=target, reason="合成の理由")
    removal = {"drug": "合成薬A", "quantity": 1, "unit": "錠", "disposition": "store"}
    with pytest.raises(ValueError, match="pharmacist_required"):
        step(db, clerk, ready, "removal", reason="合成の変更", removal=removal)
    reopened = step(db, other, ready, "removal", reason="合成の変更", removal=removal)
    assert (reopened["status"], reopened["step"]) == ("open", "audit")
    assert reopened["events"][-1]["removal"]["quantity"] == 1
    logged = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.dispensing.removal'").fetchone()
    assert "合成薬A" not in logged[0]
    assert any(e["reason"] == "合成の再確認" for e in reopened["events"])
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_dispensing_events")
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("UPDATE pharmacy_dispensing_events SET reason=''")
    event = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.dispensing.remand'").fetchone()
    assert json.loads(event[0])["event"]["reason"] == "合成の再確認"


def test_exception_requires_explicit_recheck(world):
    db, actor, _, clerk, rx = world
    order = step(db, actor, step(db, clerk, create(db, clerk, rx)))
    body = dict(checks=checks(clerk), same_person=True, reason="合成の理由", recheck_at="2026-11-20T13:30")
    with pytest.raises(ValueError, match="same_person_audit"):
        step(db, actor, order, **body)
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, kit.REGISTRY, actor, [
            {"key": "pharmacy.audit.allow_same_person_exception", "value": True, "expected_version": 0}],
            reason="合成の運用", admin=True, resident=True)
    retired = "pharmacy.audit.exception_reason_required"
    with homecare_store.transaction(db):
        db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                   "VALUES(?,'pharmacy','false',?,1,1)", (retired, actor))
    assert retired not in homecare_settings.read(db, kit.REGISTRY)["settings"]
    for missing in ("reason", "recheck_at", "same_person"):
        with pytest.raises(ValueError, match="invalid_fields"):
            step(db, actor, order, **{k: v for k, v in body.items() if k != missing})
    event = step(db, actor, order, **body)["events"][-1]
    assert event["same_person"] and event["recheck_at"] == body["recheck_at"]


def test_scope_visit_board_and_issue(world):
    db, actor, _, _, rx = world
    def episode(patient):
        visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
                                       "kind": "pharmacy.home_visit", "visit_date": "2026-11-20"}, actor=actor)
        return pharmacy_episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)
    foreign = episode(kit.patient(db, actor, name="合成 別人")["patient_id"])
    with pytest.raises(ValueError, match="invalid_fields"):
        create(db, actor, rx, episode_id=foreign["episode_id"])
    own = episode(rx["patient_id"])
    order = create(db, actor, rx, episode_id=own["episode_id"])
    assert pharmacy_api.read(db, "dispensing.board", {}, allowed=set())["items"] == []
    params = {"visit_ids": str(own["visit_id"])}
    assert pharmacy_api.read(db, "dispensing.by-visits", params)["visits"][params["visit_ids"]][0]["step"] == "input"
    assert pharmacy_api.read(db, "dispensing.by-visits", params, allowed=set())["visits"][params["visit_ids"]] == []
    write(db, actor, "issue", id=order["order_id"], expected_version=1, sheet="work")
    assert db.execute("SELECT report FROM output_events").fetchone()[0] == "dispensing-work"
    cancelled = write(db, actor, "cancel", id=order["order_id"], expected_version=1, reason="合成の取消")
    with pytest.raises(ValueError, match="bad_transition"):
        step(db, actor, cancelled)


@pytest.mark.parametrize("method", ["import", "read"])
def test_import_requires_explicit_completion_and_later_void_stops_work(world, method):
    db, actor, _, _, rx = world
    with pytest.raises(ValueError, match="invalid_fields"):
        create(db, actor, rx, input_done=True)
    assert not pharmacy_api.read(db, "dispensing.board", {})["items"]
    with homecare_store.transaction(db):
        db.execute("UPDATE pharmacy_prescriptions SET entry_method=? WHERE prescription_id=?",
                   (method, rx["prescription_id"]))
    order = create(db, actor, rx, input_done=True)
    assert order["step"] == "packaging" and order["events"][0]["actor_staff_id"] == actor
    started = step(db, actor, order, "start")
    assert pharmacy_api.read(db, "dispensing.board", {"step": "packaging"})["items"][0]["assignee"] == actor
    pharmacy_prescriptions.void(db, rx["prescription_id"], "other", "合成の取消", expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict):
        step(db, actor, started)
    with pytest.raises(homecare_store.Conflict):
        write(db, actor, "issue", id=started["order_id"], expected_version=started["version"], sheet="set")
    assert not db.execute("SELECT 1 FROM output_events").fetchone()


def test_content_follows_until_first_event_and_restart_never_carries_audit(world):
    db, actor, other, clerk, rx = world
    rid = rx["prescription_id"]
    order = create(db, actor, rx)

    def read():
        return pharmacy_api.read(db, "dispensing.order", {"id": order["order_id"]})["record"]

    def correct(version, days):
        pharmacy_prescriptions.update(db, rid, {"lines": [line(days=days, started_on="2026-11-21")],
                                                "prep_groups": [], "mixes": []}, expected_version=version, actor=actor)

    correct(1, 8)
    assert not read()["stale"] and read()["content_digest"] is None
    with pytest.raises(homecare_store.Conflict):
        step(db, actor, order, expected_digest=order["current_digest"])
    order = step(db, actor, read())
    pharmacy_prescriptions.confirm_periods(db, rid, expected_version=2, actor=actor, registry=kit.REGISTRY)
    assert not read()["stale"]
    pharmacy_prescriptions.void(db, rid, "other", "合成の取消", expected_version=3, actor=actor)
    assert read()["voided"]
    pharmacy_prescriptions.restore(db, rid, "合成の復元", expected_version=4, actor=actor)
    assert not read()["changed"] and not read()["stale"]
    order = step(db, other, step(db, actor, read()), checks=checks(clerk))
    order = step(db, clerk, step(db, clerk, order))
    correct(5, 9)
    changed = read()
    assert changed["changed"] and not changed["ready"]
    with pytest.raises(homecare_store.Conflict):
        step(db, clerk, changed)
    with pytest.raises(homecare_store.Conflict):
        step(db, other, changed, "restart", expected_digest=order["current_digest"])
    removal = {"drug": "合成薬A", "quantity": 1, "unit": "錠", "disposition": "return"}
    removed = step(db, other, changed, "removal", reason="合成の訂正", removal=removal)
    returned = step(db, other, removed, "remand", step="packaging", reason="合成の差し戻し")
    assert returned["changed"]
    restarted = step(db, other, returned, "restart", expected_digest=changed["current_digest"])
    assert restarted["step"] == "input" and not restarted["stale"]
    assert restarted["events"][:-1] == returned["events"]
    with pytest.raises(homecare_store.Conflict, match="audit_incomplete"):
        step(db, actor, restarted, step="set")


def test_cancel_rechecks_the_prescription_shown_when_the_order_was_opened(world):
    db, actor, _, clerk, rx = world
    order = create(db, actor, rx)
    key = order["order_id"]
    old = order["current_digest"]
    body = {"id": key, "expected_version": order["version"], "reason": "合成の取消"}
    corrected = pharmacy_prescriptions.update(db, rx["prescription_id"], {"issued_on": "2026-11-22"},
                                              expected_version=rx["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write(db, clerk, "cancel", expected_digest=old, **body)
    current = pharmacy_api.read(db, "dispensing.order", {"id": key})["record"]
    assert current["status"] == "open" and current["version"] == order["version"]
    assert current["events"] == order["events"] and current["current_digest"] != old

    pharmacy_prescriptions.void(db, rx["prescription_id"], "other", "合成の訂正", expected_version=corrected["version"],
                                actor=actor)
    with pytest.raises(homecare_store.Conflict, match="prescription_voided"):
        step(db, clerk, order, "start", expected_digest=old)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write(db, clerk, "cancel", expected_digest=old, **body)
    cancelled = write(db, clerk, "cancel", expected_digest=current["current_digest"], **body)
    assert cancelled["status"] == "cancelled" and cancelled["events"][-1]["reason"] == body["reason"]


def test_void_keeps_visit_marker_and_allows_only_removal_and_cancel(world):
    db, actor, other, clerk, rx = world
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": rx["patient_id"], "staff_id": actor,
                                   "kind": "pharmacy.home_visit", "visit_date": "2026-11-20"}, actor=actor)
    episode = pharmacy_episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)
    order = create(db, actor, rx, episode_id=episode["episode_id"])
    order = step(db, other, step(db, actor, step(db, actor, order)), checks=checks(clerk))
    ready = step(db, clerk, step(db, clerk, order))
    pharmacy_prescriptions.void(db, rx["prescription_id"], "other", "合成の取消", expected_version=1, actor=actor)
    key = str(visit["visit_id"])
    marker, = pharmacy_api.read(db, "dispensing.by-visits", {"visit_ids": key})["visits"][key]
    assert not marker["ready"] and marker["status"] == "voided"
    for action in ("start", "done", "remand", "restart"):
        with pytest.raises(homecare_store.Conflict, match="prescription_voided"):
            step(db, other, ready, action, reason="合成の理由")
    removed = step(db, other, ready, "removal", reason="合成の取消",
                   removal={"drug": "合成薬A", "quantity": 1, "unit": "錠", "disposition": "store"})
    cancelled = write(db, clerk, "cancel", id=order["order_id"], expected_version=removed["version"], reason="合成の取消")
    assert cancelled["status"] == "cancelled"


def test_registration_records_input_and_edit_keeps_one_order(world):
    db, actor, _, clerk, existing = world
    assert not pharmacy_api.read(db, "dispensing.board", {})["items"]
    values = {"patient_id": existing["patient_id"], "issued_on": "2026-11-21",
              "prescription_kind": "temporary", "lines": [line(days=3)]}
    rx = pharmacy_api.write(db, "prescription.create", {"values": values}, actor=actor, registry=kit.REGISTRY)["record"]
    item, = pharmacy_api.read(db, "dispensing.board", {"prescription": rx["prescription_id"], "active": "1"})["items"]
    order = pharmacy_api.read(db, "dispensing.order", {"id": item["order_id"]})["record"]
    assert (order["kind"], order["step"], order["workers"]) == ("temporary", "packaging", [actor])
    audit = step(db, clerk, order)
    with pytest.raises(homecare_store.Conflict, match="same_person_audit"):
        step(db, actor, audit, checks=checks(clerk))
    pharmacy_api.write(db, "prescription.update", {"id": rx["prescription_id"], "expected_version": rx["version"],
                       "values": {"issued_on": "2026-11-22"}}, actor=actor, registry=kit.REGISTRY)
    changed, = pharmacy_api.read(db, "dispensing.board", {})["items"]
    assert changed["order_id"] == order["order_id"] and changed["changed"]


def test_registration_follows_corrections_until_work_starts(world):
    db, actor, _, clerk, existing = world
    values = {"patient_id": existing["patient_id"], "issued_on": "2026-11-21",
              "prescription_kind": "temporary", "lines": [line(days=3)]}
    rx = pharmacy_api.write(db, "prescription.create", {"values": values}, actor=actor, registry=kit.REGISTRY)["record"]
    rid = rx["prescription_id"]

    def read():
        order, = pharmacy_api.read(db, "dispensing.board", {"status": "open"})["items"]
        return order

    original = read()
    pharmacy_prescriptions.update(db, rid, {"issued_on": "2026-11-22"}, expected_version=1, actor=actor)
    assert not read()["changed"]
    pharmacy_prescriptions.update(db, rid, {"prescription_kind": "regular"}, expected_version=2, actor=actor)
    current = read()
    assert current["kind"] == "regular" and not current["changed"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        step(db, clerk, original, "start", expected_digest=original["current_digest"])
    started = step(db, clerk, current, "start")
    assert started["content_version"] == 3
    pharmacy_prescriptions.update(db, rid, {"prescription_kind": "temporary"}, expected_version=3, actor=actor)
    assert read()["changed"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        step(db, clerk, started)


def test_dispensing_board_query_keeps_filters_and_prescription_link():
    import local_chat_homecare

    route = "pharmacy/dispensing.board"
    query = "status=open&offset=50&step=input&due_on=2026-11-20&focus_patient=1&focus_prescription=2"
    assert local_chat_homecare._read_params(route, query) == {
        "status": "open", "offset": "50", "step": "input", "due_on": "2026-11-20",
        "focus_patient": "1", "focus_prescription": "2",
    }
    assert local_chat_homecare._read_params(route, "patient=1&prescription=2&active=1")["active"] == "1"
    with pytest.raises(ValueError):
        local_chat_homecare._read_params(route, query + "&other=3")
    with pytest.raises(ValueError):
        local_chat_homecare._read_params(route, query + "&focus_patient=3")


def test_board_prescription_link_respects_scope_cancellation_and_active_order_priority(world):
    db, actor, other, clerk, rx = world
    patient, rid = rx["patient_id"], rx["prescription_id"]
    target = {"status": "open", "offset": "0", "focus_patient": str(patient), "focus_prescription": str(rid)}

    def read(**overrides):
        return pharmacy_api.read(db, "dispensing.board", {**target, **overrides})

    assert read()["focus_order_id"] is None
    order = create(db, actor, rx)
    assert read()["focus_order_id"] == order["order_id"]
    assert read(focus_patient=kit.patient(db, actor, name="合成 別人")["patient_id"])["focus_order_id"] is None
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "dispensing.board", target, allowed=set())
    with pytest.raises(ValueError, match="bad_request"):
        read(focus_prescription="0")
    write(db, actor, "cancel", id=order["order_id"], expected_version=1, reason="合成の取消")
    assert read()["focus_order_id"] is None

    # A higher-priority completed order is hidden from the ongoing list, but is still the link target.
    visible = create(db, actor, rx, kind="partial")
    urgent = create(db, actor, rx, kind="temporary", priority="urgent")
    audited = step(db, other, step(db, actor, step(db, actor, urgent)), checks=checks(clerk))
    ready = step(db, clerk, step(db, clerk, audited))
    result = read()
    active = pharmacy_api.read(db, "dispensing.board", {"patient": patient, "prescription": rid, "active": "1"})
    assert result["focus_order_id"] == active["items"][0]["order_id"] == ready["order_id"]
    assert [row["order_id"] for row in result["items"]] == [visible["order_id"]]
    assert {**pharmacy_api.read(db, "dispensing.board", {"status": "open"}),
            "focus_order_id": ready["order_id"]} == result


def test_open_pages_count_changed_ready_only(world, monkeypatch):
    db, actor, other, clerk, rx = world

    def complete(record):
        order = create(db, actor, record)
        audited = step(db, other, step(db, actor, step(db, actor, order)), checks=checks(clerk))
        return step(db, clerk, step(db, clerk, audited))

    def new():
        return pharmacy_prescriptions.create(db, {"patient_id": rx["patient_id"], "issued_on": "2026-11-21",
                                                  "lines": [line(days=3)]}, actor=actor)

    complete(rx)
    same = new()
    complete(same)
    pharmacy_prescriptions.update(db, same["prescription_id"], {"note": "合成メモ"}, expected_version=1, actor=actor)
    changed = new()
    ready = complete(changed)
    pharmacy_prescriptions.update(db, changed["prescription_id"], {"issued_on": "2026-11-22"}, expected_version=1, actor=actor)
    ids = [create(db, clerk, new())["order_id"] for _ in range(50)]
    fetch = pharmacy_prescriptions.for_ids

    def checked(db, keys):
        assert rx["prescription_id"] not in keys
        return fetch(db, keys)

    monkeypatch.setattr(pharmacy_prescriptions, "for_ids", checked)
    first = pharmacy_api.read(db, "dispensing.board", {"status": "open"})
    assert first["more"] and first["items"][0]["changed"]
    assert [row["order_id"] for row in first["items"]] == [ready["order_id"], *ids[:-1]]
    last = pharmacy_api.read(db, "dispensing.board", {"status": "open", "offset": "50"})
    assert not last["more"] and [row["order_id"] for row in last["items"]] == ids[-1:]
    target = pharmacy_api.read(db, "dispensing.board", {"status": "open", "focus_patient": rx["patient_id"],
                                                        "focus_prescription": last["items"][0]["prescription_id"]})
    assert target == {**first, "focus_order_id": ids[-1]}


def test_ongoing_board_keeps_voided_ready_order_but_not_period_confirmation(world):
    db, actor, other, clerk, rx = world
    rid = rx["prescription_id"]
    updated = pharmacy_prescriptions.update(db, rid, {"lines": [line(days=7, started_on="2026-11-21")],
                                                       "prep_groups": [], "mixes": []}, expected_version=1, actor=actor)
    order = step(db, actor, step(db, actor, create(db, actor, updated)))
    audited = step(db, other, order, checks=checks(clerk))
    ready = step(db, clerk, step(db, clerk, audited))
    assert ready["ready"]
    pharmacy_prescriptions.confirm_periods(db, rid, expected_version=2, actor=actor, registry=kit.REGISTRY)
    assert pharmacy_api.read(db, "dispensing.board", {"status": "open"})["items"] == []
    pharmacy_prescriptions.void(db, rid, "other", "合成の取消", expected_version=3, actor=actor)
    item, = pharmacy_api.read(db, "dispensing.board", {"status": "open"})["items"]
    assert item["order_id"] == ready["order_id"] and item["voided"] and not item["changed"]


def test_registration_schedule_tracks_visit_without_changing_work(world):
    db, actor, _, clerk, existing = world
    patient = existing["patient_id"]
    values = {"patient_id": patient, "issued_on": "2026-11-21", "lines": [line(days=3)]}
    rx = pharmacy_api.write(db, "prescription.create", {"values": values}, actor=actor, registry=kit.REGISTRY)["record"]
    order, = pharmacy_api.read(db, "dispensing.board", {"status": "open"})["items"]

    def episode(pid):
        visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": pid, "staff_id": actor,
                                       "kind": "pharmacy.home_visit", "visit_date": "2026-11-22"}, actor=actor)
        return pharmacy_episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)

    def schedule(current, link, day="2026-11-22"):
        return write(db, clerk, "schedule", id=current["order_id"], expected_version=current["version"],
                     episode_id=link and link["episode_id"], due_on=day)

    own = episode(patient)
    foreign = episode(kit.patient(db, actor, name="合成 別人")["patient_id"])
    with pytest.raises(ValueError, match="invalid_fields"):
        schedule(order, foreign)
    with pytest.raises(ValueError, match="invalid_fields"):
        schedule(order, own, "2026-11-31")
    linked = schedule(order, own)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        schedule(order, None)
    key = str(own["visit_id"])
    marker, = pharmacy_api.read(db, "dispensing.by-visits", {"visit_ids": key})["visits"][key]
    assert marker["step"] == "packaging" and marker["due_on"] == "2026-11-22"
    started = step(db, clerk, linked, "start")
    cleared = schedule(started, None, None)
    assert cleared["events"] == started["events"] and cleared["assignee"] == clerk
    assert cleared["started"] and cleared["due_on"] is None
    assert not pharmacy_api.read(db, "dispensing.by-visits", {"visit_ids": key})["visits"][key]
    assert db.execute("SELECT COUNT(*) FROM audit_events WHERE kind='pharmacy.dispensing.schedule'").fetchone()[0] == 2
    pharmacy_prescriptions.void(db, rx["prescription_id"], "other", "合成の取消", expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="prescription_voided"):
        schedule(cleared, own)
    cancelled = write(db, clerk, "cancel", id=cleared["order_id"], expected_version=cleared["version"], reason="合成")
    with pytest.raises(ValueError, match="bad_transition"):
        schedule(cancelled, own)


def test_removal_links_only_live_records_of_order_patient(world):
    db, actor, other, clerk, rx = world
    pid = rx["patient_id"]
    foreign = kit.patient(db, actor, name="合成 別人")["patient_id"]
    audit = step(db, actor, step(db, actor, create(db, actor, rx)))
    order = step(db, clerk, step(db, other, audit, checks=checks(clerk)))

    def paper(op, **body):
        return pharmacy_api.write(db, op, body, actor=actor, registry=kit.REGISTRY)["record"]

    def links(patient):
        item = paper("residual.save", values={"patient_id": patient, "drug_name": "合成薬A", "quantity": 1, "unit": "錠"})
        proposal = paper("inquiry.save", values={"patient_id": patient, "kind": "proposal", "category": "residual",
                                                  "content": "合成提案"})
        return {"item_key": item["item_key"], "inquiry_id": proposal["inquiry_id"]}

    def remove(**refs):
        return step(db, other, order, "removal", reason="合成理由",
                    removal={"drug": "合成薬A", "quantity": 1, "unit": "錠", "disposition": "store",
                             "related": "従来のメモ", **refs})

    cancelled = links(pid)
    paper("residual.remove", item_key=cancelled["item_key"], expected_version=1, reason="合成取消")
    paper("inquiry.withdraw", id=cancelled["inquiry_id"], expected_version=1, reason="合成取消")
    for invalid in (links(foreign), cancelled):
        for field, value in invalid.items():
            with pytest.raises(ValueError, match="invalid_fields"):
                remove(**{field: value})
    refs = links(pid)
    saved = remove(**refs)
    assert saved["events"][-1]["removal"]["related"] == "従来のメモ"
    for route, key in (("inquiries", "inquiry_id"), ("residuals", "item_key")):
        target = refs[key]
        row, = pharmacy_api.read(db, route, {"patient": pid, "id": target})["items"]
        link, = row["removals"]
        assert (row[key], link["order_id"], link["order_version"]) == (target, saved["order_id"], saved["version"])
        assert not pharmacy_api.read(db, route, {"patient": foreign, "id": target})["items"]


def test_started_matches_across_board_visits_and_detail(world):
    db, actor, _, _, rx = world
    rx = pharmacy_prescriptions.update(db, rx["prescription_id"], {"institution": "合成診療所", "department": "内科"},
                                       expected_version=rx["version"], actor=actor)
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": rx["patient_id"], "staff_id": actor,
                                   "kind": "pharmacy.home_visit", "visit_date": "2026-11-20"}, actor=actor)
    episode = pharmacy_episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)
    order = create(db, actor, rx, episode_id=episode["episode_id"])

    def seen():
        board_row, = pharmacy_api.read(db, "dispensing.board", {"status": "open"})["items"]
        visit_row, = pharmacy_api.read(db, "dispensing.by-visits",
                                       {"visit_ids": str(visit["visit_id"])})["visits"][str(visit["visit_id"])]
        detail_row = pharmacy_api.read(db, "dispensing.order", {"id": order["order_id"]})["record"]
        for row in (board_row, visit_row, detail_row):
            assert (row["institution"], row["department"]) == ("合成診療所", "内科")
            assert row["visit_created_at"] == visit["created_at"]
            assert row["visit_date"] == visit["visit_date"]
            assert row["visit_status"] == visit["status"]
            assert row["staff_id"] == visit["staff_id"]
        return [(row["started"], row["assignee"]) for row in (board_row, visit_row, detail_row)]

    assert seen() == [(False, None)] * 3
    started = step(db, actor, order, "start")
    assert seen() == [(True, actor)] * 3
    step(db, actor, started, "done")
    assert seen() == [(False, None)] * 3
