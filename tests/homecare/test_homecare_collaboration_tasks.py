"""Synthetic-only tests for tenant tasks: checklists, source links, assignment notices and counters."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import homecare_api
import homecare_links
import homecare_messages
import homecare_notifications
import homecare_records
import homecare_store
import homecare_tasks
import homecare_visits
import local_chat_homecare as hc
from homecare_notification_testkit import REGISTRY, _saved, _setup_tenant, _sqlite_work, patient
from homecare_notification_testkit import db as db  # noqa: F401


def test_inbox_task_uses_the_displayed_version_and_only_consumes_its_notice(db):
    author, me, _other, pid = _setup_tenant(db)
    ctx = SimpleNamespace(allowed=None)

    def assign(title, steps):
        rec = homecare_tasks.create(
            db, {"title": title, "patient_id": pid, "assignee_staff_id": me, "checklist": steps}, actor=author)
        return rec["task_id"], homecare_notifications.listing(db, actor=me)["items"][0]

    def update(task_id, notice, status="done", version=1, **extra):
        return homecare_api._write_task_update(
            db, {"task_id": task_id, "actor": me, "notification_id": notice["notification_id"],
                 "values": {"status": status, "version": version, **extra}}, "task.update", ctx)["record"]

    ready, original = assign("合成の割当", [])
    task, steps = assign("手順がある割当", ["合成の手順"])
    long_task, clipped = assign("長" * 160, [])
    assert not clipped["quick_task"]
    with pytest.raises(homecare_store.Conflict):
        update(long_task, clipped)
    assert original["quick_task"] == {
        "task_id": ready, "assignee_staff_id": me, "status": "open", "version": 1, "checklist_total": 0}
    assert steps["quick_task"]["checklist_total"] == 1
    with pytest.raises(homecare_store.Conflict):
        update(ready, steps)
    with pytest.raises(homecare_store.Conflict):
        update(task, steps)
    with pytest.raises(homecare_store.Conflict):
        update(ready, original, version=2)
    for extra in ({"checklist": ["合成の手順"]}, {"detail": "変更"}, {"completion_note": "変更"}):
        with pytest.raises(homecare_records.InvalidFields):
            update(ready, original, **extra)
    with pytest.raises(homecare_store.Conflict):
        update(ready, original, assignee_staff_id=author)
    assert not db.execute("SELECT 1 FROM tenant_tasks WHERE version<>1").fetchone()
    assert not db.execute("SELECT 1 FROM staff_notifications WHERE read_at IS NOT NULL").fetchone()

    with homecare_store.transaction(db):
        reminder, = homecare_notifications.emit_tx(
            db, recipients=[me], category="task_overdue", severity="urgent", title="合成の期限",
            entity_type="tenant_task", entity_id=ready, patient_id=pid, dedupe_key="example:due")
    assert update(task, steps, "in_progress")["version"] == 2
    assert update(ready, original)["status"] == "done"
    notices = homecare_notifications.listing(db, actor=me)["items"]
    assert not any(item["quick_task"] for item in notices)
    assert [item["notification_id"] for item in notices if not item["read"]] == [reminder, clipped["notification_id"]]


@pytest.mark.parametrize("stored", [
    "{", "{}", "[null]", '["合成"]', '[{"id":1,"text":"合成","done":1}]',
    '[{"id":1,"text":"合成","done":false,"done":true}]',
])
def test_unreadable_steps_are_not_an_empty_task(db, stored):
    author, me, _other, pid = _setup_tenant(db)

    def assign(title, steps):
        return homecare_tasks.create(
            db, {"title": title, "patient_id": pid, "assignee_staff_id": me, "checklist": steps},
            actor=author)["task_id"]

    ready = assign("合成の通常タスク", [])
    task = assign("合成の手順あり", ["合成項目"])
    db.execute("PRAGMA ignore_check_constraints=ON")
    try:
        db.execute("UPDATE tenant_tasks SET checklist_json=? WHERE task_id=?", (stored, task))
    finally:
        db.execute("PRAGMA ignore_check_constraints=OFF")
    notices = homecare_notifications.listing(db, actor=me)["items"]
    for rows in (homecare_notifications.patient_brief(db, pid, actor=me)["tasks"],
                 homecare_tasks.listing(db, actor=me)["items"], [row["quick_task"] for row in notices]):
        assert {row["task_id"]: row["checklist_total"] for row in rows} == {ready: 0, task: None}
        assert all("task_steps" not in row and "checklist_json" not in row for row in rows)
    assert [row["task_id"] for row in homecare_tasks.listing(db, actor=me, query="通常タスク")["items"]] == [ready]
    with pytest.raises(homecare_store.Conflict):
        homecare_api._write_task_update(
            db, {"task_id": task, "actor": me, "notification_id": notices[0]["notification_id"],
                 "values": {"version": 1, "status": "done"}}, "task.update", SimpleNamespace(allowed=None))
    for values in ({"status": "done"}, {"checklist": []}):
        with pytest.raises(homecare_records.InvalidFields):
            homecare_tasks.update(db, task, {"version": 1, **values}, actor=me)
    with pytest.raises(homecare_records.InvalidFields):
        _saved(homecare_tasks.toggle_check_tx, db, task, 1, True, actor=me, version=1)
    with pytest.raises(homecare_records.InvalidFields):
        homecare_tasks.bulk_update(db, [{"task_id": tid, "version": 1} for tid in (ready, task)],
                                   {"status": "done"}, actor=me)
    assert len(homecare_tasks.listing(db, actor=me, status="active")["items"]) == 2
    edited = homecare_tasks.update(db, task, {"version": 1, "title": "合成の変更"}, actor=me)
    assert edited["version"] == 2 and edited["checklist_total"] is None
    assert db.execute("SELECT checklist_json FROM tenant_tasks WHERE task_id=?", (task,)).fetchone()[0] == stored


def test_only_current_visible_assignment_notice_can_update_the_task(db):
    author, old, new, pid = _setup_tenant(db)
    task = homecare_tasks.create(db, {"title": "合成の依頼", "assignee_staff_id": old}, actor=author)
    tid = task["task_id"]
    homecare_tasks.update(db, tid, {"version": 1, "assignee_staff_id": new}, actor=author)

    def quick(who, notice):
        return homecare_api.write(
            db, "task.update", {"actor": who, "task_id": tid, "notification_id": notice["notification_id"],
                                "values": {"version": 2, "status": "done", "assignee_staff_id": new}},
            registry=REGISTRY, allowed=None)["record"]

    changed, assigned = homecare_notifications.listing(db, actor=old)["items"]
    assert not changed["quick_task"] and not assigned["quick_task"]
    with pytest.raises(homecare_store.Conflict):
        quick(old, changed)
    assert homecare_tasks.detail(db, tid, actor=old)["assignee_staff_id"] == new
    current, = homecare_notifications.listing(db, actor=new)["items"]
    assert current["quick_task"]["version"] == 2
    mid = homecare_messages.create(db, {"channel": "patient", "patient_id": pid, "body": "合成の連絡"},
                                   actor=author)["message_id"]
    msg = homecare_notifications.listing(db, actor=new)["items"][0]
    assert msg["entity_id"] == mid and msg["can_ack"]
    for notice in (current, msg):
        homecare_notifications.dismiss(db, notice["notification_id"], actor=new)
    hidden = homecare_notifications.listing(db, actor=new, dismissed_only=True)["items"]
    assert len(hidden) == 2 and all(not row["quick_task"] and not row["can_ack"] for row in hidden)
    with pytest.raises(homecare_store.Conflict):
        quick(new, current)
    with pytest.raises(homecare_store.Conflict):
        homecare_api._write_message_ack(
            db, {"actor": new, "message_id": mid, "notification_id": msg["notification_id"]},
            "message.ack", SimpleNamespace(allowed=None))
    assert [row["task_id"] for row in homecare_tasks.listing(db, actor=new)["items"]] == [tid]
    for notice in (current, msg):
        homecare_notifications.undismiss(db, notice["notification_id"], actor=new)
    assert homecare_notifications.listing(db, actor=new)["items"][0]["can_ack"]
    assert quick(new, current)["status"] == "done"


def test_task_visit_keeps_patient_and_shows_current_visit_separately_from_task(db):
    author, me, other, pid = _setup_tenant(db)
    second = patient(db, author, name="合成患者1")["patient_id"]
    homecare_links.link(db, pid, 101, actor=author)
    homecare_links.link(db, second, 102, actor=author)
    visit = homecare_visits.create(db, REGISTRY, {
        "patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": author,
        "visit_date": "2026-12-04", "start_time": "10:00"}, actor=author)
    vid = visit["visit_id"]
    values = {"visit_id": vid, "assignee_staff_id": me, "title": "合成の確認", "due_date": "2026-12-08"}
    message = homecare_messages.create(db, {"channel": "patient", "patient_id": second, "body": "別の連絡"},
                                       actor=author)
    for extra in ({"patient_id": second}, {"project_id": 102},
                  {"patient_id": pid, "project_id": 101, "source_message_id": message["message_id"]}):
        with pytest.raises(homecare_records.InvalidFields):
            homecare_tasks.create(db, {**values, **extra}, actor=author)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_tasks.create(db, {**values, "project_id": 101}, actor=author, allowed_projects={102})
    task = homecare_tasks.create(db, values, actor=author, allowed_projects={101})
    tid = task["task_id"]
    assert (task["patient_id"], task["project_id"], task["visit"]["status"]) == (pid, 101, "planned")
    assert not homecare_notifications.patient_brief(db, second, actor=me)["tasks"]
    assert not homecare_tasks.listing(db, actor=me, allowed_projects={102})["items"]
    with pytest.raises(homecare_records.InvalidFields):
        homecare_visits.update(db, REGISTRY, vid, {"patient_id": second}, expected_version=1, actor=author)
    homecare_visits.update(db, REGISTRY, vid, {"visit_date": "2026-12-06", "status": "cancelled", "staff_id": other},
                           expected_version=1, actor=author)
    mine, = homecare_tasks.listing(db, actor=me)["items"]
    brief, = homecare_notifications.patient_brief(db, pid, actor=me)["tasks"]
    shift, = homecare_notifications.handover_summary(db, actor=me)["tasks"]
    notice, = homecare_notifications.listing(db, actor=me, allowed_projects={101})["items"]
    for item in (mine, brief, shift, notice, homecare_tasks.detail(db, tid, actor=me)):
        assert item["visit"] == dict(visit_id=vid, patient_id=pid, visit_date="2026-12-06",
                                     start_time="10:00", status="cancelled")
        assert "task_visit_id" not in item
    assert (mine["status"], mine["assignee_staff_id"], mine["due_date"]) == ("open", me, "2026-12-08")
    cancelled = homecare_tasks.update(db, tid, {"version": 1, "status": "cancelled"}, actor=author)
    assert cancelled["status"] == cancelled["visit"]["status"] == "cancelled"
    assert not homecare_notifications.patient_brief(db, pid, actor=me)["tasks"]
    assert not any(row["quick_task"] for row in homecare_notifications.listing(db, actor=me)["items"])
    # An inconsistent legacy link must not disclose another patient's current visit details.
    db.execute("UPDATE tenant_tasks SET patient_id=? WHERE task_id=?", (second, tid))
    assert "visit" not in homecare_tasks.detail(db, tid, actor=me)
    assert all("visit" not in row for row in homecare_notifications.listing(db, actor=me)["items"])


def test_task_mixed_checklist_preserves_ids_and_rejects_conflicts(db):
    actor, _, _, _ = _setup_tenant(db)
    checklist = [{"id": 2, "text": " 合成A ", "done": True}, " ", "合成B", {"text": "合成C"}]
    task = homecare_tasks.create(db, {"title": "合成", "checklist": checklist, "assignee_staff_id": ""}, actor=actor)
    assert task["assignee_staff_id"] is None
    assert task["checklist"] == [{"id": 2, "text": "合成A", "done": True},
                                 {"id": 1, "text": "合成B", "done": False},
                                 {"id": 3, "text": "合成C", "done": False}]
    for extra in ({"id": 1, "text": "重複"}, {"id": True, "text": "不正"}, {"text": " "}, {"text": "不正", "done": 1}):
        with pytest.raises(homecare_records.InvalidFields) as exc:
            homecare_tasks.create(db, {"title": "合成", "checklist": [*checklist, extra]}, actor=actor)
        assert exc.value.fields == ["checklist"]
    for value in (True, str(actor), 0, -1):
        with pytest.raises(homecare_records.InvalidFields) as exc:
            homecare_tasks.create(db, {"title": "合成", "assignee_staff_id": value}, actor=actor)
        assert exc.value.fields == ["assignee_staff_id"]


def test_task_checklists_bidirectional_message_link_comment_mentions_and_patient_brief(db):
    s1, s2, s3, p1 = _setup_tenant(db)
    homecare_links.link(db, p1, 101, actor=s1)

    src_msg = homecare_messages.create(
        db, {"channel": "patient", "patient_id": p1, "title": "元になった連絡", "body": "確認お願いします"},
        actor=s1,
    )
    # Auto-filled project_id from 1:1 patient link
    assert src_msg["project_id"] == 101

    task = homecare_tasks.create(
        db,
        {"title": "チェックリスト付きタスク", "assignee_staff_id": s2,
         "source_message_id": src_msg["message_id"],
         "checklist": ["主治医へ連絡", "家族へ説明"], "due_date": "2026-12-16"},
        actor=s1,
    )
    assert task["patient_id"] == p1
    assert task["project_id"] == 101
    assert task["checklist_total"] == 2
    assert task["checklist_done"] == 0
    assert task["source_message_label"] == "元になった連絡"

    # Source message now carries reverse linked_tasks reference
    msg_detail = homecare_messages.detail(db, src_msg["message_id"], actor=s1)
    assert [t["task_id"] for t in msg_detail["linked_tasks"]] == [task["task_id"]]

    # Toggle checklist item 1 done
    toggled = _saved(homecare_tasks.toggle_check_tx,
        db, task["task_id"], task["checklist"][0]["id"], True, actor=s2, version=task["version"])
    assert toggled["checklist_done"] == 1

    # Task comment mentioning @合成職員C notifies s3 with 'mention' category
    homecare_tasks.comment(db, task["task_id"], "@合成職員C 確認を手伝ってください", actor=s2)
    s3_notifs = homecare_notifications.listing(db, actor=s3)["items"]
    assert any(n["category"] == "mention" and n["entity_id"] == task["task_id"] for n in s3_notifs)

    # Patient sheet brief includes both the open task and the patient message
    brief = homecare_notifications.patient_brief(db, p1, actor=s2, today="2026-12-16")
    assert [t["task_id"] for t in brief["tasks"]] == [task["task_id"]]
    assert [m["message_id"] for m in brief["messages"]] == [src_msg["message_id"]]


def test_patient_summary_limits_and_task_counters_respect_the_patient_and_scope(db):
    author, me, other, pid = _setup_tenant(db)
    homecare_links.link(db, pid, 101, actor=author)
    homecare_tasks.create(db, {"title": "共通タスク", "assignee_staff_id": me}, actor=other)
    for i in range(10):
        if i < 8:
            homecare_messages.create(db, {"channel": "patient", "patient_id": pid, "body": f"合成 {i}"}, actor=author)
        homecare_tasks.create(db, {"title": f"合成 {i}", "patient_id": pid}, actor=author)
    short = homecare_notifications.patient_brief(db, pid, actor=me)
    assert not short["more_tasks"] and not short["more_messages"]
    homecare_messages.create(db, {"channel": "patient", "patient_id": pid, "body": "追加の連絡"}, actor=author)
    task = homecare_tasks.create(db, {"title": "追加のタスク", "priority": "urgent", "patient_id": pid,
                                     "assignee_staff_id": me, "checklist": ["手順1", "手順2"]}, actor=author)
    homecare_tasks.comment(db, task["task_id"], "合成の経過記録", actor=me)
    brief = homecare_notifications.patient_brief(db, pid, actor=me)
    assert len(brief["messages"]) == 8 and brief["more_messages"]
    assert len(brief["tasks"]) == 10 and brief["more_tasks"]
    assert brief["tasks"][0]["checklist_total"] == 2
    assert brief["tasks"][0]["created_by"] == author
    handover = homecare_notifications.handover_summary(db, actor=me)
    assert handover["counts"]["messages"] == 9 and handover["counts"]["open_tasks"] == 12
    assert handover["tasks"][0]["task_id"] == task["task_id"]
    mid = brief["messages"][0]["message_id"]
    homecare_messages.create(db, {"parent_id": mid, "body": "追加の合成返信"}, actor=author)
    homecare_messages.ack(db, mid, actor=me)
    refreshed = homecare_notifications.patient_brief(db, pid, actor=me)
    shift = homecare_notifications.handover_summary(db, actor=me)
    current = next(row for row in refreshed["messages"] if row["message_id"] == mid)
    recent = next(row for row in shift["messages"] if row["message_id"] == mid)
    assert current["patient_id"] == recent["patient_id"] == pid
    assert current["reply_count"] == recent["reply_count"] == recent["ack_count"] == 1
    assert current["updated_at"] == recent["updated_at"] >= recent["created_at"]
    assert current["acked_by_me"] and recent["acked_by_me"]
    query = f"actor={me}&patient={pid}&overview=1"
    for scope, visible in [(set(), 0), ({101}, 1)]:
        counts = homecare_api.read(db, "tasks", hc._read_params("tasks", query),
                                   registry=REGISTRY, allowed=scope, mcs_patients=lambda: [])
        assert counts == {"counts": {"mine_open": visible, "unassigned_open": 10 * visible,
                                     "overdue": 0, "due_today": 0, "total_open": 11 * visible}}
        assert hc.mcs_subject("GET", "tasks", query, None, counts) is None
        filtered = homecare_tasks.listing(db, actor=me, patient_id=pid, query="該当なし", allowed_projects=scope)
        assert filtered["items"] == [] and filtered["counts"] == counts["counts"]
    page = homecare_tasks.listing(db, actor=me, patient_id=pid, allowed_projects={101})
    assert page["bulk_limit"] == homecare_tasks.MAX_BULK_ITEMS
    assert len(page["items"]) == 1 and page["items"][0]["comment_count"] == len(page["items"][0]["comments"]) == 1
    assert homecare_tasks.listing(db, actor=me)["counts"]["mine_open"] == 2


def test_task_source_lookup_work_does_not_grow_with_unrelated_posts(db):
    author, reader, _, _ = _setup_tenant(db)
    labels = {f"合成投稿{i}" for i in range(5)}
    for label in sorted(labels):
        mid = homecare_messages.create(db, {"body": label}, actor=author)["message_id"]
        homecare_tasks.create(db, {"title": "合成作業", "source_message_id": mid}, actor=author)

    def read():
        page = homecare_tasks.listing(db, actor=reader, view="all")
        assert {row["source_message_label"] for row in page["items"]} == labels

    def steps(count):
        with homecare_store.transaction(db):
            db.executemany(
                "INSERT INTO tenant_messages(channel, body, author_staff_id, created_at, updated_at) "
                "VALUES ('general', '合成別件', ?, ?, ?)", ((author, i, i) for i in range(count)))
        return _sqlite_work(db, read)

    initial = steps(200)
    assert 0 < steps(1800) < 3 * initial
