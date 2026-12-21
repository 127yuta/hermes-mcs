"""Synthetic-only tests for local tenant notifications, chat-inspired collaboration features, and review fixes."""
from __future__ import annotations

from datetime import datetime
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_duties
import homecare_identities
import homecare_links
import homecare_messages
import homecare_notifications
import homecare_records
import homecare_store
import homecare_tasks
import homecare_team
import homecare_visits
from homecare_visits import SITE_TIME
import local_chat_homecare as hc

import homecare_testkit

REGISTRY = homecare_testkit.REGISTRY
first_staff = homecare_testkit.first_staff
staff = homecare_testkit.staff
patient = homecare_testkit.patient


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _saved(operation, db, *args, **kwargs):
    """Run one write in its own transaction, as the API does."""
    with homecare_store.transaction(db):
        return operation(db, *args, **kwargs)


def _setup_tenant(db):
    s1 = first_staff(db, name="合成管理者A")["staff_id"]
    s2 = staff(db, s1, name="合成職員B")["staff_id"]
    s3 = staff(db, s1, name="合成職員C")["staff_id"]
    p1 = patient(db, s1, name="合成患者1")["patient_id"]
    return s1, s2, s3, p1


@pytest.mark.parametrize("actor", [True, 1.0, "1", [], {}, 2**63])
def test_archive_rejects_invalid_actors_before_mutating_a_borrowed_transaction(db, actor):
    _, author, *_ = _setup_tenant(db)
    event = homecare_messages.create(db, {"body": "合成投稿"}, actor=author)
    mid = event["message_id"]
    with homecare_store.transaction(db):
        with pytest.raises(ValueError, match="actor_required"):
            homecare_messages.archive_tx(db, mid, actor=actor, version=1)
        row = db.execute("SELECT version,archived_at FROM tenant_messages WHERE message_id=?", (mid,)).fetchone()
        assert tuple(row) == (1, None)
        assert not db.execute("SELECT 1 FROM audit_events WHERE kind='tenant_message.archive'").fetchone()


def test_write_checks_visibility_and_author_before_reporting_stale_versions(db):
    admin, author, recipient, _ = _setup_tenant(db)
    message = homecare_messages.create(
        db, {"channel": "direct", "body": "合成連絡", "mentions": [recipient]}, actor=author)
    mid = message["message_id"]
    stale = message["version"] + 1
    with pytest.raises(ValueError, match="not_found"):
        homecare_messages.archive(db, mid, actor=admin, version=stale)
    with pytest.raises(ValueError, match="admin_required"):
        homecare_messages.update(db, mid, {"version": stale, "body": "合成編集"}, actor=recipient)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        homecare_messages.pin(db, mid, True, actor=recipient, version=stale)
    task = homecare_tasks.create(db, {"title": "合成作業", "project_id": 101, "checklist": ["確認"]}, actor=author)
    with pytest.raises(ValueError, match="not_found"):
        _saved(homecare_tasks.toggle_check_tx, db, task["task_id"], 1, True, actor=author,
                                    version=task["version"] + 1, allowed_projects=set())
    assert homecare_messages.detail(db, mid, actor=author)["version"] == message["version"]
    assert homecare_tasks.detail(db, task["task_id"], actor=author)["version"] == task["version"]


def test_reassigned_room_no_longer_exposes_previous_patient_collaboration(db):
    author, reader, _, pid = _setup_tenant(db)
    replacement = patient(db, author, name="合成患者別")["patient_id"]
    homecare_links.link(db, pid, 101, actor=author)
    message = homecare_messages.create(
        db, {"channel": "patient", "body": "合成連絡", "patient_id": pid, "mentions": [reader]}, actor=author)
    task = homecare_tasks.create(db, {"title": "合成確認", "source_message_id": message["message_id"],
                                      "assignee_staff_id": reader}, actor=author)
    scope = {"actor": reader, "allowed_projects": {101}}
    notices = homecare_notifications.listing(db, **scope)["items"]
    assert len(notices) == 2
    homecare_links.unlink(db, pid, 101, actor=author)
    homecare_links.link(db, replacement, 101, actor=author)
    for module, key in ((homecare_messages, message["message_id"]), (homecare_tasks, task["task_id"])):
        assert module.listing(db, **scope)["items"] == []
        assert module.detail(db, key, actor=reader)["patient_id"] == pid
        with pytest.raises(ValueError, match="not_found"):
            module.detail(db, key, **scope)
    with pytest.raises(ValueError, match="not_found"):
        homecare_tasks.comment(db, task["task_id"], "合成コメント", **scope)
    assert not homecare_notifications.listing(db, **scope)["items"]
    ids = [row["notification_id"] for row in notices]
    assert homecare_notifications.mark_read(db, ids, **scope)["updated"] == 0
    assert homecare_notifications.listing(db, actor=reader)["unread_total"] == 2
    with pytest.raises(homecare_records.InvalidFields) as exc:
        homecare_tasks.create(db, {"patient_id": replacement, "project_id": 101, "title": "別の患者",
                                   "source_message_id": message["message_id"]}, actor=author)
    assert "source_message_id" in exc.value.fields


def test_large_threads_and_notification_batches_do_not_expand_sql_parameters(db):
    author, reader, _, _ = _setup_tenant(db)
    scope = set(range(100, 180))
    db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 64)
    with homecare_store.transaction(db):
        root = homecare_messages.create_tx(
            db, {"body": "合成親", "project_id": 101}, actor=author, allowed_projects=scope)
        for index in range(80):
            homecare_messages.create_tx(
                db, {"parent_id": root["message_id"], "body": f"合成返信{index}", "mentions": [reader]},
                actor=author, allowed_projects=scope)
        outside = homecare_messages.create_tx(
            db, {"body": "合成別件", "project_id": 200, "mentions": [reader]}, actor=author)
    page = homecare_messages.listing(db, actor=reader, allowed_projects=scope, only_mentions=True)
    assert len(page["items"]) == 1
    thread = page["items"][0]
    assert thread["message_id"] == root["message_id"] and thread["reply_count"] == 80
    assert [item["body"] for item in thread["replies"]] == [f"合成返信{i}" for i in range(80)]
    items = homecare_notifications.listing(db, actor=reader, limit=100)["items"]
    assert len(items) > 64
    ids = [item["notification_id"] for item in items]
    assert homecare_notifications.delivered_recipients(db, ids) == {reader}
    result = homecare_notifications.mark_read(db, ids, actor=reader, allowed_projects=scope)
    assert result["updated"] == len(items) - 1
    remaining = homecare_notifications.listing(db, actor=reader, unread_only=True)["items"]
    assert [item["entity_id"] for item in remaining] == [outside["message_id"]]


def test_reply_parent_in_hidden_thread_is_not_found(db):
    s1, s2, s3, _p1 = _setup_tenant(db)
    dm = homecare_messages.create(db, {"channel": "direct", "body": "@合成職員B 合成の個別相談"}, actor=s1)
    reply = homecare_messages.create(db, {"parent_id": dm["message_id"], "body": "合成の返信"}, actor=s2)
    # A participant still learns that a reply cannot be a parent.
    with pytest.raises(homecare_records.InvalidFields) as rejected:
        homecare_messages.create(db, {"parent_id": reply["message_id"], "body": "合成"}, actor=s1)
    assert rejected.value.fields == ["parent_id"]
    # An outsider gets the same answer as for a missing message.
    with pytest.raises(ValueError, match="not_found"):
        homecare_messages.create(db, {"parent_id": reply["message_id"], "body": "合成"}, actor=s3)


def test_reference_ids_are_checked_before_sql_binding(db):
    actor, *_ = _setup_tenant(db)
    oversized = 2**63
    for field, write in (
        ("parent_id", lambda: homecare_messages.create(db, {"body": "合成", "parent_id": oversized}, actor=actor)),
        ("mentions", lambda: homecare_messages.create(db, {"body": "合成", "mentions": [oversized]}, actor=actor)),
        ("message_id", lambda: homecare_messages.pin(db, oversized, True, actor=actor, version=1)),
        ("source_message_id", lambda: homecare_tasks.create(
            db, {"title": "合成", "source_message_id": oversized}, actor=actor)),
        ("task_id", lambda: homecare_tasks.comment(db, oversized, "合成", actor=actor)),
        ("notification_ids", lambda: homecare_notifications.mark_read(db, [1, oversized], actor=actor)),
    ):
        with pytest.raises(homecare_records.InvalidFields) as caught:
            write()
        assert caught.value.fields == [field]
        assert not db.in_transaction
    assert not db.execute("SELECT 1 FROM tenant_messages").fetchone()
    assert not db.execute("SELECT 1 FROM tenant_tasks").fetchone()


def test_positive_record_ids_stay_in_sqlite_range_and_keep_query_conversion():
    maximum = 2**63 - 1
    assert homecare_records.record_id(str(maximum)) == maximum
    assert homecare_records.record_id("００１") == 1
    for value in (True, 0, 2**63, str(2**63), "²", "9" * 6000):
        with pytest.raises(ValueError, match="bad_request"):
            homecare_records.record_id(value)
    bad = []
    assert homecare_records.optional_positive_id({"id": maximum}, bad, "id") == maximum
    assert homecare_records.optional_positive_id({"id": ""}, bad, "id") is None
    assert bad == []
    assert homecare_records.optional_positive_id({"id": "1"}, bad, "id") is None
    assert bad == ["id"]


def test_notification_emit_dedupes_snoozes_bookmarks_and_preserves_non_phi_os_title(db):
    _s1, s2, _s3, p1 = _setup_tenant(db)
    base_now = 1_800_000_000.0
    with homecare_store.transaction(db):
        ids1 = homecare_notifications.emit_tx(
            db,
            recipients=[s2, s2],
            category="mcs_urgent",
            severity="urgent",
            title="【緊急MCS】合成患者1（合成投稿者）",
            summary="合成の緊急本文プレビュー",
            entity_type="mcs_message",
            entity_id=501,
            patient_id=p1,
            project_id=101,
            mcs_message_id=501,
            dedupe_key="mcs:101:501",
            created_at=base_now,
        )
        ids2 = homecare_notifications.emit_tx(
            db,
            recipients=[s2],
            category="mcs_urgent",
            severity="urgent",
            title="重複通知",
            entity_type="mcs_message",
            entity_id=501,
            dedupe_key="mcs:101:501",
            created_at=base_now,
        )
    assert len(ids1) == 1
    assert ids2 == []
    nid = ids1[0]

    listed = homecare_notifications.listing(db, actor=s2, unread_only=True, now=base_now + 10)
    assert listed["unread_total"] == 1
    item = listed["items"][0]
    assert item["os_title"] == homecare_notifications.OS_TITLES["mcs_urgent"]
    assert "合成患者1" not in item["os_title"]
    assert "合成の緊急本文" not in item["os_title"]

    # Snooze hides from unread count until due, then re-alerts once
    homecare_notifications.snooze(db, nid, actor=s2, minutes=30, now=base_now + 10)
    during = homecare_notifications.listing(db, actor=s2, unread_only=True, now=base_now + 60)
    assert during["unread_total"] == 0
    assert during["snoozed_total"] == 1
    snoozed_list = homecare_notifications.listing(db, actor=s2, snoozed_only=True, now=base_now + 60)
    assert [i["notification_id"] for i in snoozed_list["items"]] == [nid]

    # Once snooze expires, release_due_snoozes returns it once and unread count recovers
    after_due = base_now + 30 * 60 + 20
    due = homecare_notifications.release_due_snoozes(db, actor=s2, now=after_due)
    assert [i["notification_id"] for i in due] == [nid]
    assert homecare_notifications.release_due_snoozes(db, actor=s2, now=after_due + 5) == []
    poll = homecare_notifications.poll(db, actor=s2, after_id=nid, due_snoozes=due, now=after_due)
    assert poll["unread_total"] == 1
    assert [i["notification_id"] for i in poll["new_items"]] == [nid]

    # Bookmark toggle and filter
    bm = _saved(homecare_notifications.toggle_bookmark_tx, db, "notification", nid, actor=s2)
    assert bm["bookmarked"] is True
    bm_list = homecare_notifications.listing(db, actor=s2, bookmarked_only=True, now=after_due)
    assert [i["notification_id"] for i in bm_list["items"]] == [nid]
    assert _saved(homecare_notifications.toggle_bookmark_tx, db, "notification", nid, actor=s2)["bookmarked"] is False

    homecare_notifications.mark_read(db, [nid], actor=s2)
    assert homecare_notifications.listing(db, actor=s2, unread_only=True, now=after_due)["unread_total"] == 0

    homecare_notifications.dismiss(db, nid, actor=s2)
    assert homecare_notifications.listing(db, actor=s2, now=after_due)["items"] == []


def test_inbox_ack_requires_the_original_visible_unmodified_message(db):
    author, me, other, pid = _setup_tenant(db)
    homecare_links.link(db, pid, 101, actor=author)
    ctx = SimpleNamespace(allowed={101})

    def send(title, body="合成の本文"):
        msg = homecare_messages.create(
            db, {"channel": "patient", "patient_id": pid, "title": title, "body": body}, actor=author)
        notice = homecare_notifications.listing(db, actor=me)["items"][0]
        assert notice["entity_id"] == msg["message_id"]
        return msg["message_id"], notice

    def ack(mid, notice, actor=me):
        return homecare_api._write_message_ack(
            db, {"actor": actor, "message_id": mid, "notification_id": notice["notification_id"]},
            "message.ack", ctx)["record"]

    mid, original = send("合成の連絡")
    changed, changed_notice = send("訂正する連絡")
    clipped, clipped_notice = send("長い本文", "あ" * 401)
    current, current_notice = send("新しい連絡")
    assert original["can_ack"] and changed_notice["can_ack"] and current_notice["can_ack"]
    assert not clipped_notice["can_ack"]
    assert not homecare_notifications.listing(db, actor=me, allowed_projects=set())["items"]
    homecare_messages.update(db, changed, {"version": 1, "body": "修正後の本文"}, actor=author)
    homecare_messages.create(db, {"parent_id": mid, "body": "返信", "mentions": [me]}, actor=author)
    reply = homecare_notifications.listing(db, actor=me)["items"][0]
    assert reply["entity_id"] == mid and not reply["can_ack"]

    for target, notice in ((current, original), (mid, original), (mid, reply),
                           (changed, changed_notice), (clipped, clipped_notice)):
        with pytest.raises(homecare_store.Conflict):
            ack(target, notice)
    with pytest.raises(homecare_store.Conflict):
        ack(current, current_notice, actor=other)
    assert not db.execute("SELECT 1 FROM tenant_message_acks").fetchone()
    saved = ack(current, current_notice)
    assert saved["message_id"] == current and saved["staff_id"] == me
    with pytest.raises(homecare_store.Conflict):
        ack(current, current_notice)
    items = homecare_notifications.listing(db, actor=me)["items"]
    assert not any(item["can_ack"] for item in items)
    assert [item["notification_id"] for item in items if item["read"]] == [current_notice["notification_id"]]
    # Explicitly confirming after reading the thread keeps the detail-view behavior.
    homecare_messages.ack(db, mid, actor=me)
    assert all(item["read"] for item in homecare_notifications.listing(db, actor=me)["items"]
               if item["entity_id"] == mid)


def test_inbox_ack_distinguishes_literal_ellipsis_from_identical_clipped_text(db):
    author, me, other, _pid = _setup_tenant(db)
    ctx = SimpleNamespace(allowed=None)
    pid = patient(db, author, name="合" * 39)["patient_id"]

    def send(title, body, **extra):
        msg = homecare_api._write_message_create(
            db, {"actor": author, "values": {"title": title, "body": body, **extra}},
            "message.create", ctx)["record"]
        notice = homecare_api._read_notifications(db, {"actor": str(me)}, ctx)["items"][0]
        assert notice["entity_id"] == msg["message_id"]
        return notice

    def ack(notice):
        return homecare_api._write_message_ack(
            db, {"actor": me, "message_id": notice["entity_id"], "notification_id": notice["notification_id"]},
            "message.ack", ctx)["record"]

    # Include the patient prefix and sender's name. Whitespace is folded before clipping.
    title = "件" * 118 + "…"
    body = "合成\n　" + "あ" * (400 - len("合成管理者A: 合成 …")) + "…"
    full = send(title, body, channel="patient", patient_id=pid)
    assert (len(full["title"]), len(full["summary"])) == (160, 400)
    for subject, text in ((title + "続", body), (title, body + "続")):
        clipped = send(subject, text, channel="patient", patient_id=pid)
        assert (clipped["title"], clipped["summary"]) == (full["title"], full["summary"])
        assert not clipped["can_ack"]
        with pytest.raises(homecare_store.Conflict):
            ack(clipped)

    # SQLite length() stops at NUL even when the rest of the preview was clipped.
    hidden = send("合成連絡", "前\0" + "あ" * 401)
    assert not hidden["can_ack"]
    with pytest.raises(homecare_store.Conflict):
        ack(hidden)

    short = send("合成連絡…", "本文")
    direct = send("個別連絡", "確認中…", channel="direct", mentions=[me])
    for notice in (full, short, direct):
        assert notice["can_ack"]
        assert ack(notice)["staff_id"] == me
    items = homecare_notifications.listing(db, actor=me)["items"]
    assert not any(item["can_ack"] for item in items)
    assert {item["notification_id"] for item in items if item["read"]} == {
        full["notification_id"], short["notification_id"], direct["notification_id"]}
    assert not any(item["read"] for item in homecare_notifications.listing(db, actor=other)["items"])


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


def _sqlite_work(db, read):
    """Count SQLite progress callbacks instead of measuring wall time on a shared runner."""
    calls = 0

    def tick():
        nonlocal calls
        calls += 1
        return 0

    db.set_progress_handler(tick, 100)
    try:
        read()
    finally:
        db.set_progress_handler(None, 0)
    return calls


def test_inbox_first_page_and_unread_work_do_not_grow_with_read_history(db):
    _author, me, _other, _pid = _setup_tenant(db)

    def steps(start, stop):
        with homecare_store.transaction(db):
            db.executemany(
                "INSERT INTO staff_notifications(recipient_staff_id,category,title,os_title,"
                "entity_type,entity_id,dedupe_key,created_at,read_at) "
                "VALUES (?,'message','合成の連絡','通知','tenant_message',?,?,?,?)",
                ((me, i, str(i), i, i + 1) for i in range(start, stop)))

        def read():
            page = homecare_notifications.listing(db, actor=me, limit=20)
            assert [item["notification_id"] for item in page["items"]] == list(range(stop - 1, stop - 21, -1))
            assert page["latest_id"] == stop - 1
            assert page["unread_total"] == page["snoozed_total"] == page["bookmarked_total"] == 0
            assert not homecare_notifications.listing(db, actor=me, unread_only=True)["items"]

        return _sqlite_work(db, read)

    initial = steps(1, 201)
    assert 0 < steps(201, 2001) < 3 * initial


def test_notification_prefs_quiet_hours_and_duty_override(db):
    s1, s2, s3, p1 = _setup_tenant(db)
    p2 = patient(db, s1, name="合成患者2_未割当")["patient_id"]
    homecare_links.link(db, p1, 101, actor=s1)
    homecare_links.link(db, p2, 102, actor=s1)
    # Assign s1 to p1 so p1 has an explicit care team (not s2/s3), while p2 has no care_team (office default)
    homecare_team.assign(db, REGISTRY, p1, s1, "pharmacy.primary_pharmacist", expected_assignments=[], actor=s1)

    # Register s3 on duty 20:00..08:00 JST
    homecare_duties.create(db, s3, 20 * 60, 8 * 60, actor=s1)

    for sid in (s2, s3):
        _saved(homecare_notifications.update_prefs_tx,
            db, {"mcs_mine_only": True, "duty_override": True, "quiet_start": "22:00", "quiet_end": "08:00"},
            actor=sid,
        )

    t_night = datetime(2026, 12, 16, 23, 30, tzinfo=SITE_TIME).timestamp()
    pref_s3 = homecare_notifications.prefs(db, s3, now=t_night)
    assert pref_s3["on_duty"] is True
    assert homecare_notifications.in_quiet_hours(pref_s3, now=t_night) is True

    # Baseline first
    homecare_notifications.sync_mcs_posts(db, [], generation_id="g0", max_message_id=10, now=t_night)

    # Event on p1 (explicit team=s1 only) and p2 (office default=everyone) at 23:30 JST (s3 is on duty, s2 is not)
    events = [
        {"message_id": 11, "project_id": 101, "sender_id": "8888", "sender_name": "外部医師",
         "patient_name": "合成患者1", "body_preview": "p1投稿", "body_missing": False, "urgent": False},
        {"message_id": 12, "project_id": 102, "sender_id": "8888", "sender_name": "外部医師",
         "patient_name": "合成患者2", "body_preview": "p2投稿", "body_missing": False, "urgent": False},
    ]
    homecare_notifications.sync_mcs_posts(db, events, generation_id="g1", max_message_id=12, now=t_night)

    # s2 (not on p1 team, not on duty) gets only office-default p2 (12)
    assert [i["mcs_message_id"] for i in homecare_notifications.listing(db, actor=s2)["items"]] == [12]
    # s3 (not on p1 team, BUT on duty with duty_override=True) gets both 11 and 12!
    assert sorted(i["mcs_message_id"] for i in homecare_notifications.listing(db, actor=s3)["items"]) == [11, 12]


def test_overdue_poll_without_new_recipients_does_not_wait_for_writer(db, tmp_path):
    creator, assignee, replacement, _ = _setup_tenant(db)
    today = "2026-12-17"
    task = homecare_tasks.create(db, {
        "title": "合成の期限超過", "assignee_staff_id": assignee, "due_date": "2026-12-16",
    }, actor=creator)
    _saved(homecare_notifications.update_prefs_tx, db, {"task_overdue": False}, actor=assignee)
    assert homecare_notifications.sync_overdue_tasks(db, today=today) == 1
    nid = db.execute("SELECT notification_id FROM staff_notifications WHERE category='task_overdue'").fetchone()[0]
    homecare_notifications.dismiss(db, nid, actor=creator)

    writer = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    try:
        db.execute("PRAGMA busy_timeout=0")
        with homecare_store.transaction(writer):
            assert homecare_notifications.sync_overdue_tasks(db, today=today) == 0
    finally:
        writer.close()

    _saved(homecare_notifications.update_prefs_tx, db, {"task_overdue": True}, actor=assignee)
    assert homecare_notifications.sync_overdue_tasks(db, today=today) == 1
    homecare_tasks.update(db, task["task_id"], {
        "assignee_staff_id": replacement, "version": task["version"],
    }, actor=creator)
    assert homecare_notifications.sync_overdue_tasks(db, today=today) == 1
    assert homecare_notifications.sync_overdue_tasks(db, today=today) == 0
    rows = db.execute("SELECT recipient_staff_id, dedupe_key FROM staff_notifications "
                      "WHERE category='task_overdue' ORDER BY notification_id")
    assert [tuple(r) for r in rows] == [
        (sid, f"task_overdue:{task['task_id']}:{today}") for sid in (creator, assignee, replacement)]
    assert homecare_notifications.sync_overdue_tasks(db, today="2026-12-18") == 2


def test_mcs_sync_pagination_and_late_urgent_promotion(db):
    s1, s2, _s3, p1 = _setup_tenant(db)
    homecare_links.link(db, p1, 101, actor=s1)
    homecare_identities.create(db, s1, "mcs_sender", "9001", actor=s1)
    base_ts = 1_800_100_000.0

    # Baseline at message 100
    assert homecare_notifications.sync_mcs_posts(
        db, [], generation_id="gen-1", max_message_id=100, now=base_ts) == 0

    # Page 1 of gen-2 with more_pending=True: generation must NOT be sealed yet
    page1 = [{"message_id": 101, "project_id": 101, "sender_id": "9001", "sender_name": "合成管理者A",
              "patient_name": "合成患者1", "body_preview": "初回通常投稿", "body_missing": False, "urgent": False}]
    homecare_notifications.sync_mcs_posts(
        db, page1, generation_id="gen-2", max_message_id=101, more_pending=True, now=base_ts + 5)

    # Page 2 of same gen-2 still runs because more_pending withheld mcs_last_generation
    page2 = [{"message_id": 102, "project_id": 101, "sender_id": "9999", "sender_name": "外部看護師",
              "patient_name": "合成患者1", "body_preview": "2ページ目投稿", "body_missing": False, "urgent": False}]
    homecare_notifications.sync_mcs_posts(
        db, page2, generation_id="gen-2", max_message_id=102, more_pending=False, now=base_ts + 10)
    s2_ids = sorted(i["mcs_message_id"] for i in homecare_notifications.listing(db, actor=s2)["items"])
    assert s2_ids == [101, 102]

    # Later generation gen-3 promotes message 102 to urgent via followup_items
    late_urgents = [{
        "item_id": "a" * 32,
        "project_id": 101,
        "message_id": 102,
        "first_seen_at": base_ts + 30,
        "sender_id": "9999",
        "sender_name": "外部看護師",
        "patient_name": "合成患者1",
        "body_preview": "後から緊急判定された本文",
    }]
    promoted = homecare_notifications.sync_mcs_posts(
        db, [], generation_id="gen-3", max_message_id=102, urgent_followups=late_urgents, now=base_ts + 35)
    assert promoted == 3  # s1, s2, and s3 all receive late urgent promotion
    s2_urgents = homecare_notifications.listing(db, actor=s2, category="mcs_urgent")["items"]
    assert len(s2_urgents) == 1
    assert "あとから緊急と判明" in s2_urgents[0]["title"]


@pytest.mark.parametrize("count", [100, 101, 201])
def test_urgent_followup_can_arrive_before_its_post_page_only_once(db, tmp_path, count):
    import ledger

    sender, recipient, muted, _ = _setup_tenant(db)
    homecare_identities.create(db, sender, "mcs_sender", "77", actor=sender)
    _saved(homecare_notifications.update_prefs_tx, db, {"mcs_urgent": False}, actor=muted)
    base = 1_800_000_000.0
    homecare_notifications.sync_mcs_posts(db, [], generation_id="baseline", max_message_id=0, now=base)
    path = tmp_path / "synthetic.db"
    store = ledger.Ledger(str(path))
    try:
        store.ensure_patient(101)
        with store.db:
            store.db.executemany(
                "INSERT INTO messages(message_id,project_id,sender_id,sender_name,profession,organization,"
                "posted_at_ts,first_seen,body_text,body_state,content_hash,reply_count) "
                "VALUES(?,101,77,'合成投稿者','','',?,?,'合成投稿','full',?,0)",
                [(mid, base + mid, base + mid, f"{mid:064x}") for mid in range(1, count + 1)])
            store.db.execute(
                "INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                "first_seen_at,last_seen_at) VALUES(?,'synthetic','urgent',101,?,1,?,?)",
                ("a" * 32, count, base + count + 1, base + count + 1))
        snapshot = ledger.publish_snapshot(str(path), str(tmp_path / "snaps"))
    finally:
        store.close()
    server = SimpleNamespace(homecare=tmp_path / "homecare.db", homecare_registry=REGISTRY,
                             allowed={101}, snapshot=snapshot)

    def alerts(actor):
        return hc.answer(server, "GET", "notifications", "category=mcs_urgent", actor=actor)

    # Deliver immediately even when the urgent post is on a later page.
    first = alerts(recipient)
    assert first["unread_urgent"] == 1
    assert [item["mcs_message_id"] for item in first["items"]] == [count]
    # The muted member has no alert yet. If enabled before that page, only they should get one.
    _saved(homecare_notifications.update_prefs_tx, db, {"mcs_urgent": True}, actor=muted)
    for _ in range((count + 99) // 100):
        current = alerts(recipient)
        assert current["unread_urgent"] == 1
        assert current["items"] == first["items"]
    assert current["unread_total"] == count
    assert alerts(sender)["unread_total"] == 0
    assert alerts(muted)["unread_urgent"] == int(count > 100)
    assert homecare_notifications.project_sync_cursors(db)[101] == (base + count, count)


@pytest.mark.parametrize("failed_sql", ["DISTINCT message_id", "FROM followup_items f", "PRAGMA table_info(messages)"])
def test_failed_urgent_lookup_aborts_the_sync_instead_of_downgrading_to_normal(db, tmp_path, monkeypatch, failed_sql):
    import ledger

    sender, recipient, _s3, _p1 = _setup_tenant(db)
    homecare_identities.create(db, sender, "mcs_sender", "77", actor=sender)
    base = 1_800_000_000.0
    # The follow-up may become urgent after the original post was already synced.
    late = failed_sql == "FROM followup_items f"
    homecare_notifications.sync_mcs_posts(db, [], generation_id="baseline", max_message_id=int(late), now=base,
                                         project_baselines={101: (base + 1, 1)} if late else None)
    path = tmp_path / "synthetic.db"
    store = ledger.Ledger(str(path))
    try:
        store.ensure_patient(101)
        with store.db:
            store.db.execute(
                "INSERT INTO messages(message_id,project_id,sender_id,sender_name,profession,organization,"
                "posted_at_ts,first_seen,body_text,body_state,content_hash,reply_count) "
                "VALUES(1,101,77,'合成投稿者','','',?,?,'合成の緊急本文','full',?,0)",
                (base + 1, base + 1, f"{1:064x}"))
            store.db.execute(
                "INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                "first_seen_at,last_seen_at) VALUES(?,'synthetic','urgent',101,1,1,?,?)",
                ("b" * 32, base + 2, base + 2))
        snapshot = ledger.publish_snapshot(str(path), str(tmp_path / "snaps"))
    finally:
        store.close()
    server = SimpleNamespace(homecare=tmp_path / "homecare.db", homecare_registry=REGISTRY,
                             allowed={101}, snapshot=snapshot)

    class FailingDb:
        """Fail one read without changing the snapshot or its generation."""

        def __init__(self, real):
            self._real = real

        def execute(self, sql, *args):
            if failed_sql in sql:
                raise sqlite3.OperationalError("synthetic read failure")
            return self._real.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._real, name)

    real_view = hc.View

    def patched_view(snapshot_path, *args, **kwargs):
        view = real_view(snapshot_path, *args, **kwargs)
        view.db = FailingDb(view.db)
        return view

    monkeypatch.setattr(hc, "View", patched_view)
    hc.answer(server, "GET", "notifications", "category=mcs_urgent", actor=recipient)

    # The aborted sync wrote nothing: no normal downgrade of the urgent post, and the cursor stayed.
    assert db.execute(
        "SELECT count(*) FROM staff_notifications WHERE category IN ('mcs_post','mcs_urgent')").fetchone()[0] == 0
    assert homecare_notifications.project_sync_cursors(db).get(101) == ((base + 1, 1) if late else None)

    # After the transient failure clears, the same post arrives as an urgent notification.
    monkeypatch.setattr(hc, "View", real_view)
    result = hc.answer(server, "GET", "notifications", "category=mcs_urgent", actor=recipient)
    assert result["unread_urgent"] == 1
    assert db.execute(
        "SELECT count(*) FROM staff_notifications WHERE category='mcs_post'").fetchone()[0] == 0


def test_messages_text_mentions_reactions_editing_resolution_and_scope(db):
    s1, s2, s3, p1 = _setup_tenant(db)
    homecare_links.link(db, p1, 101, actor=s1)
    # Put s3 on duty across the full 24h day (two half-open windows) so @当番 resolves deterministically at any minute.
    homecare_duties.create(db, s3, 0, 720, actor=s1)
    homecare_duties.create(db, s3, 720, 0, actor=s1)

    # Create message from MCS project_id=101 only -> auto-fills patient_id=p1 and parses @合成職員B & @当番 (s3)
    msg = homecare_messages.create(
        db,
        {"channel": "patient", "project_id": 101, "mcs_message_id": 777,
         "title": "処方相談", "body": "@合成職員B @当番 対応方針を相談したいです",
         "needs_resolution": True},
        actor=s1,
    )
    assert msg["patient_id"] == p1
    assert msg["project_id"] == 101
    assert sorted(m["staff_id"] for m in msg["mentions"]) == sorted([s2, s3])
    assert msg["needs_resolution"] is True
    assert msg["resolved"] is False

    # Both s2 and s3 received 'mention' notifications
    assert homecare_notifications.listing(db, actor=s2)["items"][0]["category"] == "mention"
    assert homecare_notifications.listing(db, actor=s3)["items"][0]["category"] == "mention"

    # Scoped read (--project 999) hides project 101 messages and notifications
    assert homecare_messages.listing(db, actor=s2, allowed_projects=frozenset({999}))["items"] == []
    assert homecare_notifications.listing(db, actor=s2, allowed_projects=frozenset({999}))["items"] == []

    # Quick stamp reaction toggle (press once -> add, press again -> remove)
    r1 = homecare_messages.react(db, msg["message_id"], "understood", actor=s2)
    assert r1["added"] is True
    assert r1["reactions"][0]["count"] == 1 and r1["reactions"][0]["mine"] is True
    r2 = homecare_messages.react(db, msg["message_id"], "understood", actor=s3)
    assert r2["reactions"][0]["count"] == 2
    r3 = homecare_messages.react(db, msg["message_id"], "understood", actor=s2)
    assert r3["added"] is False and r3["reactions"][0]["count"] == 1

    # Author edits message body -> sets edited_at and bumps version
    edited = homecare_messages.update(
        db, msg["message_id"],
        {"title": "処方相談（追記）", "body": "@合成職員B @当番 詳細を追記しました", "version": msg["version"]},
        actor=s1,
    )
    assert edited["edited_at"] is not None
    assert edited["title"] == "処方相談（追記）"
    # Non-author cannot edit
    with pytest.raises(ValueError, match="admin_required"):
        homecare_messages.update(
            db, msg["message_id"], {"body": "他人編集", "version": edited["version"]}, actor=s2)

    # Unresolved filter finds it; resolving clears it from unresolved_only
    assert len(homecare_messages.listing(db, actor=s2, unresolved_only=True)["items"]) == 1
    res = homecare_messages.resolve(db, msg["message_id"], True, actor=s2, version=edited["version"])
    assert res["resolved"] is True
    assert homecare_messages.listing(db, actor=s2, unresolved_only=True)["items"] == []


def test_direct_mentions_never_pick_the_first_of_multiple_staff(db):
    actor, other, _, _ = _setup_tenant(db)
    first, second = [staff(db, actor, name="合成 同名")["staff_id"] for _ in range(2)]
    different = staff(db, actor, name="合成同名一")["staff_id"]

    for prefix, token in [("@当番", ("duty", None)), ("@全員", ("all", None)),
                          ("@合成同名一", ("staff", different))]:
        assert homecare_notifications.parse_text_mention_tokens(
            db, f"{prefix} に連絡。合成 同名（職員ID {second}）を参照。") == [token]

    def direct(body):
        return homecare_messages.create(db, {"channel": "direct", "body": body, "mentions": [second]}, actor=actor)

    for ambiguous in ["@合成 同名", "＠合成同名さん。", f"@合成 同名（職員ID {other}）", "@合成 同名（職員ID 1"]:
        with pytest.raises(homecare_records.InvalidFields) as rejected:
            direct(ambiguous)
        assert homecare_api.error_body(rejected.value) == {"error": "invalid_fields", "fields": ["mention_target"]}
    assert db.execute("SELECT COUNT(*) FROM tenant_messages").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM staff_notifications").fetchone()[0] == 0
    assert homecare_notifications.resolve_text_mentions(
        db, "＞ @合成同名\n  > @全員\n合成@合成同名 @合成同名一様。") == [different]

    sent = direct(f"@合成 同名（職員ID {second}）さん、確認をお願いします。")
    mid = sent["message_id"]
    assert [m["staff_id"] for m in sent["mentions"]] == [second]
    assert homecare_messages.detail(db, mid, actor=second)["message_id"] == mid
    with pytest.raises(ValueError, match="not_found"):
        homecare_messages.detail(db, mid, actor=first)
    assert [r[0] for r in db.execute("SELECT recipient_staff_id FROM staff_notifications")] == [second]
    outside = homecare_messages.create(
        db, {"parent_id": mid, "body": f"@合成同名（職員ID {first}） 返信"}, actor=second)
    assert outside["mentions"] == []
    with pytest.raises(homecare_records.InvalidFields):
        homecare_messages.update(db, mid, {"body": "@合成同名 修正", "version": sent["version"]}, actor=actor)
    assert homecare_messages.detail(db, mid, actor=second)["body"] == sent["body"]


@pytest.mark.parametrize(("label", "rename"), [
    ("合成 旧名", False), ("合成 旧名", True), ("全員 旧名", True), ("当番 旧名", False),
    ("合成 旧名！", False), ("合成 元。担当", True), ("全員 旧名？", True),
])
def test_stale_qualified_mention_cannot_expand_direct_audience_on_edit(db, label, rename):
    actor, outsider, _, _ = _setup_tenant(db)
    short = staff(db, actor, name="合成")["staff_id"]
    original = staff(db, actor, name=label)["staff_id"]
    text = f"@{label}（職員ID {original}） 確認"
    sent = homecare_messages.create(db, {"channel": "direct", "body": text}, actor=actor)
    mid = sent["message_id"]
    with homecare_store.transaction(db):
        if rename:
            db.execute("UPDATE staff SET name='合成変更済' WHERE staff_id=?", (original,))
        else:
            db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (original,))
    with pytest.raises(homecare_records.InvalidFields) as rejected:
        homecare_messages.update(db, mid, {"body": text + "をお願いします", "version": sent["version"]}, actor=actor)
    assert rejected.value.fields == ["mention_target"]
    assert homecare_messages.detail(db, mid, actor=actor)["body"] == text
    for other in (short, outsider):
        with pytest.raises(ValueError, match="not_found"):
            homecare_messages.detail(db, mid, actor=other)
    assert [r[0] for r in db.execute("SELECT recipient_staff_id FROM staff_notifications")] == [original]
    corrected = homecare_messages.update(
        db, mid, {"body": f"@合成（職員ID {short}） 再選択", "version": sent["version"]}, actor=actor)
    assert [m["staff_id"] for m in corrected["mentions"]] == [short]


def test_ambiguous_task_mentions_roll_back_and_existing_mentions_can_be_corrected(db):
    actor, _, _, _ = _setup_tenant(db)
    chosen = staff(db, actor, name="合成 同名")["staff_id"]
    values = {"title": "合成の手順", "detail": "@合成同名 依頼", "assignee_staff_id": actor}
    task = homecare_tasks.create(db, values, actor=actor)
    staff(db, actor, name="合成同名")
    with pytest.raises(homecare_records.InvalidFields):
        homecare_tasks.create(db, values, actor=actor)
    with pytest.raises(homecare_records.InvalidFields):
        homecare_tasks.comment(db, task["task_id"], values["detail"], actor=actor)
    assert db.execute("SELECT COUNT(*) FROM tenant_tasks").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM tenant_task_comments").fetchone()[0] == 0
    updated = homecare_tasks.update(db, task["task_id"], {
        "detail": f"@合成 同名（職員ID {chosen}） 再確認", "version": task["version"],
    }, actor=actor)
    with homecare_store.transaction(db):
        db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (chosen,))
    with pytest.raises(homecare_records.InvalidFields):
        homecare_tasks.comment(db, task["task_id"], updated["detail"], actor=actor)
    corrected = homecare_tasks.update(
        db, task["task_id"], {"detail": "確認済み", "version": updated["version"]}, actor=actor)
    assert corrected["detail"] == "確認済み"


def test_reactions_keep_the_requested_state_with_exact_receipts_and_no_duplicate_audit(db):
    author, reader, other, patient_id = _setup_tenant(db)
    homecare_links.link(db, patient_id, 101, actor=author)
    top = homecare_messages.create(db, {
        "channel": "patient", "patient_id": patient_id, "title": "合成の連絡", "body": "合成の本文"}, actor=author)
    mid = top["message_id"]
    reply = homecare_messages.create(db, {"parent_id": mid, "body": "合成の返信"}, actor=reader)
    request = {"message_id": mid, "reaction": "thanks", "actor": reader, "active": True, "version": top["version"]}

    def react(allowed=frozenset({101}), **changes):
        return homecare_api.write(db, "message.react", {**request, **changes},
                                  registry=REGISTRY, allowed=allowed, mcs_patients={})

    def audit_count():
        return db.execute("SELECT COUNT(*) FROM audit_events WHERE kind IN "
                          "('tenant_message.react','tenant_message.unreact')").fetchone()[0]

    receipt = react()
    assert receipt == react()
    assert receipt["added"] is True and receipt["staff_id"] == reader and receipt["version"] == top["version"]
    assert receipt["reactions"] == homecare_messages.detail(db, mid, actor=reader)["reactions"]
    assert audit_count() == 1
    assert react(actor=other)["reactions"][0]["count"] == 2
    removed = react(active=False)
    assert removed == react(active=False) and removed["added"] is False
    assert removed["reactions"][0]["mine"] is False and removed["reactions"][0]["count"] == 1
    assert audit_count() == 3
    assert react(message_id=reply["message_id"]) == react(message_id=reply["message_id"])
    assert audit_count() == 4
    for changes in ({"active": None}, {"active": 1}, {"version": True}, {"version": None}, {"version": 0}):
        with pytest.raises(homecare_records.InvalidFields):
            react(**changes)
    with pytest.raises(ValueError, match="not_found"):
        react(allowed=frozenset(), message_id=reply["message_id"])
    homecare_messages.update(db, mid, {"version": top["version"], "body": "修正後の本文"}, actor=author)
    with pytest.raises(homecare_store.Conflict):
        react()
    assert audit_count() == 4
    assert react(version=top["version"] + 1)["added"] is True


@pytest.mark.parametrize("assignments, category", [(True, "task_assigned"), (False, "mention")])
def test_reassignment_only_suppresses_a_mention_when_delivered(db, assignments, category):
    creator, assignee, replacement, pid = _setup_tenant(db)
    _saved(homecare_notifications.update_prefs_tx, db, {"tasks": assignments, "mentions": True}, actor=replacement)
    task = homecare_tasks.create(db, {"title": "合成", "assignee_staff_id": assignee, "patient_id": pid}, actor=creator)
    updated = homecare_tasks.update(
        db, task["task_id"], {"version": task["version"], "assignee_staff_id": replacement,
                              "detail": "@合成職員C 確認", "priority": "urgent"}, actor=creator)
    notices = homecare_notifications.listing(db, actor=replacement)["items"]
    assert [(n["category"], n["entity_id"], n["patient_id"], n["severity"]) for n in notices] == [
        (category, task["task_id"], pid, "urgent")]
    homecare_tasks.update(db, task["task_id"], {"version": updated["version"], "detail": "@合成職員C 再確認"},
                          actor=creator)
    assert len(homecare_notifications.listing(db, actor=replacement)["items"]) == 1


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


def test_bulk_completion_does_not_refuse_unfinished_steps_so_the_screen_must_confirm_them(db):
    # The board's bulk completion asks for an explicit check because this server path completes a task
    # whatever its checklist says (only the notification quick action refuses one with steps).
    s1, s2, _s3, p1 = _setup_tenant(db)
    task = homecare_tasks.create(db, {"title": "手順の残る合成タスク", "patient_id": p1,
                                      "checklist": ["合成の手順1", "合成の手順2"]}, actor=s1)
    plain = homecare_tasks.create(db, {"title": "手順のない合成タスク", "patient_id": p1}, actor=s1)
    result = homecare_tasks.bulk_update(
        db, [{"task_id": task["task_id"], "version": task["version"]},
             {"task_id": plain["task_id"], "version": plain["version"]}], {"status": "done"}, actor=s2)
    done = {row["task_id"]: row for row in result["records"]}
    assert result["updated"] == 2
    assert done[task["task_id"]]["status"] == "done" and done[task["task_id"]]["checklist_done"] == 0
    assert done[task["task_id"]]["checklist_total"] == 2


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
    assert len(page["items"]) == 1 and page["items"][0]["comment_count"] == len(page["items"][0]["comments"]) == 1
    assert homecare_tasks.listing(db, actor=me)["counts"]["mine_open"] == 2


def test_board_overview_counts_visible_threads_without_sending_patient_or_post_details(db):
    author, viewer, other, patient_id = _setup_tenant(db)
    homecare_links.link(db, patient_id, 101, actor=author)
    old = homecare_messages.create(db, {"channel": "general", "body": "前のシフト"}, actor=author)
    db.execute("UPDATE tenant_messages SET created_at=1 WHERE message_id=?", (old["message_id"],))
    homecare_messages.create(db, {"parent_id": old["message_id"], "body": "補足"}, actor=other)
    homecare_messages.create(db, {"channel": "direct", "body": "個別連絡", "mentions": [other]}, actor=author)
    homecare_messages.create(db, {"channel": "general", "body": "自分の連絡"}, actor=viewer)
    homecare_messages.create(db, {"channel": "patient", "patient_id": patient_id,
                                  "body": "患者連絡", "needs_resolution": True}, actor=author)
    homecare_tasks.create(db, {"title": "患者タスク", "patient_id": patient_id}, actor=author)
    query = f"actor={viewer}&overview=1"
    params = hc._read_params("handover", query)
    for scope, visible in [(frozenset(), 0), (frozenset({101}), 1)]:
        result = homecare_api.read(db, "handover", params, registry=REGISTRY, allowed=scope, mcs_patients=lambda: [])
        assert result == {"counts": {"unacked_messages": 1 + visible, "unresolved_messages": visible,
                                     "overdue_tasks": 0, "due_today_tasks": 0, "open_tasks": visible}}
        assert hc.mcs_subject("GET", "handover", query, None, result) is None
        feed = homecare_messages.listing(db, actor=viewer, unacked_only=True, allowed_projects=scope)
        assert len(feed["items"]) == result["counts"]["unacked_messages"]
        shift = homecare_notifications.handover_summary(db, actor=viewer, allowed_projects=scope)
        assert shift["counts"]["unacked_messages"] == visible
        assert hc.mcs_subject("GET", "handover", "", None, shift) == ((None, [101]) if visible else None)
    homecare_messages.ack(db, old["message_id"], actor=viewer)
    updated = homecare_notifications.handover_summary(db, actor=viewer, allowed_projects=set(), overview=True)
    assert updated["counts"]["unacked_messages"] == 0


def test_homecare_api_routes_and_audit_subject(db):
    s1, s2, _s3, p1 = _setup_tenant(db)
    # The restricted launch below holds room 101, so the task's patient is linked to it (#1206).
    homecare_links.link(db, p1, 101, actor=s1)

    created = homecare_api.write(
        db, "task.create",
        {"actor": s1, "values": {"title": "API経由タスク", "assignee_staff_id": s2, "patient_id": p1, "project_id": 101,
                                 "checklist": ["手順1"]}},
        registry=REGISTRY, allowed=frozenset({101}), mcs_patients=lambda: [],
    )
    rec = created["record"]
    tid = rec["task_id"]

    checked = homecare_api.write(
        db, "task.toggle-check",
        {"actor": s2, "task_id": tid, "item_id": rec["checklist"][0]["id"], "done": True, "version": rec["version"]},
        registry=REGISTRY, allowed=frozenset({101}), mcs_patients=lambda: [],
    )
    assert checked["record"]["checklist_done"] == 1

    # Scoped API read hides out-of-scope project 101 when allowed={202}
    hidden = homecare_api.read(
        db, "tasks", {"actor": str(s2), "view": "mine", "status": "active"},
        registry=REGISTRY, mcs_patients=lambda: [], allowed=frozenset({202}),
    )
    assert hidden["items"] == []

    # Poll without new items does not create spurious MCS audit subject
    poll = homecare_api.read(
        db, "notifications.poll", {"actor": str(s2), "after_id": "999999"},
        registry=REGISTRY, mcs_patients=lambda: [], allowed=frozenset({101}),
    )
    assert hc.mcs_subject("GET", "notifications.poll", "", None, poll) is None

    # Listing with project_id reports MCS audit subject
    notifs = homecare_api.read(
        db, "notifications", {"actor": str(s2)},
        registry=REGISTRY, mcs_patients=lambda: [], allowed=frozenset({101}),
    )
    assert hc.mcs_subject("GET", "notifications", "", None, notifs) == (None, [101])

    pcollab = homecare_api.read(
        db, "patient-collab", {"actor": str(s2), "patient": str(p1)},
        registry=REGISTRY, mcs_patients=lambda: [], allowed=frozenset({101}),
    )
    assert hc.mcs_subject("GET", "patient-collab", "", None, pcollab) == (None, [101])
    assert time.time() > 0


def test_feed_mentions_keep_thread_boundaries_scope_and_cursor_with_tied_times(db):
    author, me, other, pid = _setup_tenant(db)
    homecare_links.link(db, pid, 101, actor=author)

    def post(**values):
        return homecare_messages.create(db, {"body": "合成連絡", **values}, actor=author)

    repeated = post(channel="general", mentions=[me], pinned=True)
    post(parent_id=repeated["message_id"], mentions=[me])
    reply_only = post(channel="general", needs_resolution=True)
    post(parent_id=reply_only["message_id"], mentions=[me])
    post(parent_id=reply_only["message_id"], mentions=[me])
    hidden = post(channel="general")
    old_reply = post(parent_id=hidden["message_id"], mentions=[me])
    homecare_messages.archive(db, old_reply["message_id"], version=old_reply["version"], actor=author)
    post(channel="direct", mentions=[other])
    scoped = post(channel="patient", patient_id=pid, mentions=[me])
    latest = post(channel="general", mentions=[me])
    db.execute("UPDATE tenant_messages SET updated_at=1800000000")

    def page_ids(allowed):
        before = None
        ids = []
        for _ in range(6):
            page = homecare_messages.listing(
                db, actor=me, only_mentions=True, limit=1, before=before, allowed_projects=allowed)
            ids.extend(row["message_id"] for row in page["items"])
            before = page["next_before"]
            if not before:
                return ids
        pytest.fail("mention cursor did not stop")

    visible = [row["message_id"] for row in (repeated, reply_only, latest)]
    assert page_ids(set()) == visible
    assert page_ids({101}) == visible + [scoped["message_id"]]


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


def test_first_page_work_is_bounded_when_unpinned_history_grows(db):
    author, me, _other, _pid = _setup_tenant(db)

    def steps(start, stop):
        with homecare_store.transaction(db):
            db.executemany(
                "INSERT INTO tenant_messages(channel, body, author_staff_id, created_at, updated_at) "
                "VALUES ('general', '合成連絡', ?, ?, ?)", ((author, i, i) for i in range(start, stop)))

        def read():
            page = homecare_messages.listing(db, actor=me, limit=20)
            assert len(page["items"]) == 20 and page["items"][0]["updated_at"] == stop - 1

        return _sqlite_work(db, read)

    initial = steps(0, 200)
    assert 0 < steps(200, 2000) < 3 * initial


@pytest.mark.parametrize("entity", ["message", "task"])
def test_page_cursor_keeps_legacy_anchors_and_rejects_unbindable_ids(db, entity):
    actor, *_ = _setup_tenant(db)
    if entity == "message":
        listing = homecare_messages.listing
        for i in range(3):
            homecare_messages.create(db, {"body": f"合成投稿{i}"}, actor=actor)
    else:
        listing = homecare_tasks.listing
        for i in range(3):
            homecare_tasks.create(db, {"title": f"合成作業{i}", "assignee_staff_id": actor}, actor=actor)
    page = listing(db, actor=actor, limit=1)
    cursor = page["next_before"]
    first = page["items"][0][f"{entity}_id"]
    assert listing(db, actor=actor, before=cursor) == listing(db, actor=actor, before=str(first))
    # The task cursor carries the site time after the ID; the message cursor ends with the ID.
    parts = cursor.split(":")
    at = 3 if entity == "task" else len(parts) - 1

    def with_id(value):
        return ":".join([*parts[:at], str(value), *parts[at + 1:]])

    for invalid in (True, str(2**63), with_id(2**63), with_id(0)):
        with pytest.raises(ValueError, match="bad_request"):
            listing(db, actor=actor, before=invalid)


def test_message_keyset_pagination_and_reply_edit(db):
    s1, s2, _s3, _p1 = _setup_tenant(db)

    m1 = homecare_messages.create(db, {"channel": "general", "body": "合成メッセージ1"}, actor=s1)
    m2 = homecare_messages.create(db, {"channel": "general", "body": "合成メッセージ2", "pinned": True}, actor=s1)
    m3 = homecare_messages.create(
        db, {"channel": "general", "body": "合成メッセージ3", "needs_resolution": True}, actor=s1)
    m4 = homecare_messages.create(db, {"channel": "general", "body": "合成メッセージ4"}, actor=s1)

    # Replying to m1 bumps its updated_at above m4 while keeping m2 (pinned) and m3 (unresolved) ahead.
    rep = homecare_messages.create(db, {"parent_id": m1["message_id"], "body": "合成返信"}, actor=s2)
    edited_rep = homecare_messages.update(
        db, rep["message_id"], {"body": "合成返信（編集）", "version": rep["version"]}, actor=s2)
    assert edited_rep["body"] == "合成返信（編集）"
    assert edited_rep["edited_at"] is not None

    # Page 2 items at a time across mixed pinned / unresolved / bumped-updated_at order: zero loss, zero duplicates.
    seen_ids = []
    cursor = None
    for _ in range(5):
        page = homecare_messages.listing(db, actor=s1, limit=2, before=cursor)
        page_ids = [item["message_id"] for item in page["items"]]
        assert not (set(page_ids) & set(seen_ids))
        seen_ids.extend(page_ids)
        cursor = page["next_before"]
        if cursor is None:
            break
    assert seen_ids == [m2["message_id"], m3["message_id"], m1["message_id"], m4["message_id"]]


def test_notifications_poll_etag_304_and_invalidation(tmp_path):
    db_path = tmp_path / "poll_etag.db"
    conn = homecare_store.connect(db_path, REGISTRY.modules)
    try:
        s1, s2, _s3, _p1 = _setup_tenant(conn)
    finally:
        conn.close()

    server = SimpleNamespace(
        homecare=db_path,
        homecare_registry=REGISTRY,
        snapshot=None,
        allowed=None,
        tailnet_host=None,
        route_settings=None,
    )

    def call_poll(query, if_none_match=""):
        sent = {}

        class DummyHandler:
            def __init__(self):
                self.server = server
                self.user = None
                self.headers = {"If-None-Match": if_none_match} if if_none_match else {}

            def _send(self, code, payload, mime, extra_headers=()):
                sent["code"] = code
                sent["payload"] = payload
                sent["headers"] = dict(extra_headers)

            def _json(self, code, body, headers=()):
                sent["code"] = code
                sent["body"] = body
                sent["headers"] = dict(headers)

            def _error(self, code, err):
                sent["code"] = code
                sent["error"] = err

            def _audit(self, *args, **kwargs):
                return True

        hc.handle(DummyHandler(), "GET", "notifications.poll", query=query)
        return sent

    first = call_poll(f"actor={s2}&after_id=0")
    assert first["code"] == 200
    etag = first["headers"].get("ETag")
    assert etag and etag.startswith('"hcnp-')

    # Identical state returns 304 Not Modified with empty body
    second = call_poll(f"actor={s2}&after_id=0", if_none_match=etag)
    assert second["code"] == 304
    assert second["payload"] == b""

    # New message changes unread_total and latest_id -> 200 OK with updated ETag or new_items
    conn = homecare_store.connect(db_path, REGISTRY.modules)
    try:
        homecare_messages.create(conn, {"channel": "general", "body": "新着テスト"}, actor=s1)
    finally:
        conn.close()

    third = call_poll(f"actor={s2}&after_id=0", if_none_match=etag)
    assert third["code"] == 200
    assert json.loads(json.dumps(third["body"]))["unread_total"] == 1


def test_poll_first_notification_from_zero_and_scoped_mark_all_read(db):
    s1, s2, _s3, _p1 = _setup_tenant(db)
    # Empty initial poll returns no historical new_items
    init = homecare_notifications.poll(db, actor=s2, after_id=0, initial=True)
    assert init["latest_id"] == 0 and init["new_items"] == []

    # First-ever notification arrives while client cursor is still 0 (initialized=True -> initial=False)
    with homecare_store.transaction(db):
        ids_202 = homecare_notifications.emit_tx(
            db, recipients=[s2], category="mcs_post", severity="normal",
            title="部屋202", entity_type="mcs_message", entity_id=2001, project_id=202,
            dedupe_key="scope-test:202:2001",
        )
        ids_101 = homecare_notifications.emit_tx(
            db, recipients=[s2], category="mcs_post", severity="normal",
            title="部屋101", entity_type="mcs_message", entity_id=1001, project_id=101,
            dedupe_key="scope-test:101:1001",
        )
    after_first = homecare_notifications.poll(db, actor=s2, after_id=0, initial=False)
    assert [n["notification_id"] for n in after_first["new_items"]] == [ids_202[0], ids_101[0]]

    # Bulk read-all inside allowed={101} must NOT clear unread state for hidden project 202
    _saved(homecare_notifications.mark_all_read_tx,
        db, actor=s2, up_to_id=ids_101[0], allowed_projects=frozenset({101}))
    assert homecare_notifications.listing(db, actor=s2, unread_only=True, allowed_projects=frozenset({101}))["unread_total"] == 0
    assert homecare_notifications.listing(db, actor=s2, unread_only=True, allowed_projects=frozenset({202}))["unread_total"] == 1


def test_direct_message_security_mentions_replies_editing_and_task_source_isolation(db):
    s1, s2, s3, _p1 = _setup_tenant(db)
    # Prefix-collision staff name: "合成職員" is a prefix of "合成職員B" and "合成職員C"
    s_short = staff(db, s1, name="合成職員")["staff_id"]
    homecare_duties.create(db, s3, 0, 720, actor=s1)
    homecare_duties.create(db, s3, 720, 0, actor=s1)

    # @合成職員B must match ONLY s2, never s_short
    dm = homecare_messages.create(
        db, {"channel": "direct", "body": "@合成職員B @合成職員C 秘密の個別相談"}, actor=s1)
    assert sorted(m["staff_id"] for m in dm["mentions"]) == sorted([s2, s3])
    assert homecare_messages.listing(db, actor=s_short)["items"] == []

    # Reply from B without mentioning A is still authorized for original sender A (reactions succeed)
    # and quoted "@当番" lines must NOT pull new participants into a direct thread.
    rep = homecare_messages.create(
        db, {"parent_id": dm["message_id"], "body": "> @当番 元の引用\n承知しました"}, actor=s2)
    react_by_sender = homecare_messages.react(db, rep["message_id"], "understood", actor=s1)
    assert react_by_sender["added"] is True

    # Editing a direct message to remove @合成職員C revokes C's visibility
    edited = homecare_messages.update(
        db, dm["message_id"], {"body": "@合成職員B のみに変更した内容", "version": dm["version"]}, actor=s1)
    assert [m["staff_id"] for m in edited["mentions"]] == [s2]
    assert homecare_messages.listing(db, actor=s3)["items"] == []

    # Task linked to a direct message hides source_message_label and source_message_id from non-participants
    task = homecare_tasks.create(
        db, {"title": "公開タスク名", "source_message_id": dm["message_id"]}, actor=s1)
    for_participant = homecare_tasks.detail(db, task["task_id"], actor=s2)
    for_outsider = homecare_tasks.detail(db, task["task_id"], actor=s_short)
    assert for_participant["source_message_id"] == dm["message_id"]
    assert for_participant["source_message_label"] is not None
    assert for_outsider["source_message_id"] is None
    assert for_outsider["source_message_label"] is None


@pytest.mark.parametrize("mismatch", ["project", "patient", "channel", "cycle"])
def test_inconsistent_reply_is_hidden_in_every_thread_reference(db, mismatch):
    author, reader, other, pid = _setup_tenant(db)
    root = homecare_messages.create(
        db, {"channel": "direct", "project_id": 101, "mentions": [reader], "body": "合成親"}, actor=author)
    parent = root["message_id"]
    child = homecare_messages.create(
        db, {"parent_id": parent, "body": "合成返信", "mentions": [author]}, actor=reader)["message_id"]
    task = homecare_tasks.create(db, {"title": "合成作業", "source_message_id": child}, actor=reader)
    if mismatch == "project":
        db.execute("UPDATE tenant_messages SET project_id=202 WHERE message_id=?", (child,))
    elif mismatch == "patient":
        db.execute("UPDATE tenant_messages SET patient_id=? WHERE message_id=?", (pid, child))
    elif mismatch == "channel":
        db.execute("UPDATE tenant_messages SET channel='general' WHERE message_id=?", (child,))
    else:
        db.execute("UPDATE tenant_messages SET parent_id=? WHERE message_id=?", (child, parent))

    for actor in (author, reader, other):
        with pytest.raises(ValueError, match="not_found"):
            homecare_messages.detail(db, child, actor=actor)
        with pytest.raises(ValueError, match="not_found"):
            homecare_messages.ack(db, child, actor=actor)
        with pytest.raises(ValueError, match="not_found"):
            _saved(homecare_notifications.toggle_bookmark_tx, db, "message", child, actor=actor)
        hidden = homecare_tasks.detail(db, task["task_id"], actor=actor)
        assert hidden["source_message_id"] is None and hidden["source_message_label"] is None
    assert not homecare_messages.listing(db, actor=author, only_mentions=True)["items"]
    if mismatch != "cycle":
        thread = homecare_messages.detail(db, parent, actor=author)
        assert thread["replies"] == [] and thread["reply_count"] == 0 and not thread["mentioned_me"]


def test_reply_bookmarks_and_task_sources_follow_the_root_recipients_and_scope(db):
    author, reader, other, _ = _setup_tenant(db)
    root = homecare_messages.create(
        db, {"channel": "direct", "mentions": [reader], "project_id": 101, "body": "合成連絡"}, actor=author)
    reply = homecare_messages.create(db, {"parent_id": root["message_id"], "body": "合成返信"}, actor=reader)
    mid = reply["message_id"]
    values = {"title": "合成タスク", "source_message_id": mid}
    task = homecare_tasks.create(db, values, actor=author, allowed_projects={101})
    assert task["project_id"] == 101 and task["source_message_label"] == "合成返信"
    assert _saved(homecare_notifications.toggle_bookmark_tx, db, "message", mid, actor=reader, allowed_projects={101})["bookmarked"]

    def denied(actor, scope):
        with pytest.raises(ValueError, match="not_found"):
            _saved(homecare_notifications.toggle_bookmark_tx, db, "message", mid, actor=actor, allowed_projects=scope)
        with pytest.raises(homecare_records.InvalidFields) as exc:
            homecare_tasks.create(db, values, actor=actor, allowed_projects=scope)
        assert exc.value.fields == ["source_message_id"]

    denied(other, {101})
    denied(reader, {202})
    hidden = homecare_tasks.detail(db, task["task_id"], actor=other, allowed_projects={101})
    assert hidden["source_message_id"] is None and hidden["source_message_label"] is None
    homecare_messages.archive(db, root["message_id"], actor=author, version=root["version"])
    denied(reader, {101})
    archived = homecare_tasks.detail(db, task["task_id"], actor=author, allowed_projects={101})
    assert archived["source_message_id"] is None and archived["source_message_label"] is None


def test_facility_group_room_does_not_attribute_notification_to_single_resident(db):
    s1, s2, _s3, p1 = _setup_tenant(db)
    # Link ONLY one resident to a shared facility_group room
    homecare_links.link(db, p1, 505, actor=s1, kind="facility_group")
    base_ts = 1_800_200_000.0
    homecare_notifications.sync_mcs_posts(
        db, [], generation_id="fg-0", max_message_id=10,
        project_baselines={505: (base_ts, 10)}, now=base_ts,
    )
    homecare_notifications.sync_mcs_posts(
        db,
        [{"message_id": 11, "project_id": 505, "sender_id": "7777", "sender_name": "施設職員",
          "patient_name": "合成グループ部屋", "first_seen": base_ts + 5,
          "body_preview": "別入居者の連絡", "body_missing": False, "urgent": True}],
        generation_id="fg-1", max_message_id=11, now=base_ts + 10,
    )
    items = homecare_notifications.listing(db, actor=s2)["items"]
    assert len(items) == 1
    assert items[0]["project_id"] == 505
    assert items[0]["patient_id"] is None


def test_mcs_sync_catchup_older_id_and_scope_widening(db):
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    base_ts = 1_800_300_000.0

    # Initial all-project baseline: room 101 at (base_ts, 50), room 202 at (base_ts, 60)
    homecare_notifications.sync_mcs_posts(
        db, [], generation_id="g0", max_message_id=60,
        project_baselines={101: (base_ts, 50), 202: (base_ts, 60)},
        scope_tag="all", now=base_ts,
    )

    # Scoped run (only room 101) processes message 102 in room 101
    homecare_notifications.sync_mcs_posts(
        db,
        [{"message_id": 102, "project_id": 101, "sender_id": "8001", "sender_name": "外部",
          "patient_name": "部屋101", "first_seen": base_ts + 10, "body_preview": "101新着",
          "body_missing": False, "urgent": False}],
        generation_id="g1", max_message_id=102, scope_tag="s_only101", now=base_ts + 12,
    )

    # Returning to full scope catches room 202 message 101 (ID < 102) AND catch-up message 40 (ID < 50, newer first_seen)
    homecare_notifications.sync_mcs_posts(
        db,
        [
            {"message_id": 101, "project_id": 202, "sender_id": "8002", "sender_name": "外部",
             "patient_name": "部屋202", "first_seen": base_ts + 11, "body_preview": "202新着",
             "body_missing": False, "urgent": False},
            {"message_id": 40, "project_id": 101, "sender_id": "8003", "sender_name": "外部",
             "patient_name": "部屋101", "first_seen": base_ts + 20, "body_preview": "遅延取得投稿",
             "body_missing": False, "urgent": False},
        ],
        generation_id="g1", max_message_id=102, scope_tag="all", now=base_ts + 25,
    )
    seen_mcs_ids = sorted(i["mcs_message_id"] for i in homecare_notifications.listing(db, actor=s2)["items"])
    assert seen_mcs_ids == [40, 101, 102]


def test_retained_duty_mention_keeps_an_empty_shift_even_after_a_staff_member_starts(db):
    author, reader, later, _ = _setup_tenant(db)
    direct = homecare_messages.create(
        db, {"channel": "direct", "mentions": [reader, later], "body": "合成連絡"}, actor=author)
    reply = homecare_messages.create(db, {"parent_id": direct["message_id"], "body": "@当番 合成返信"}, actor=author)
    assert reply["mentions"] == []
    homecare_duties.create(db, later, 0, 720, actor=author)
    homecare_duties.create(db, later, 720, 0, actor=author)

    def edit(row, body):
        return homecare_messages.update(db, row["message_id"], {"version": row["version"], "body": body}, actor=author)

    retained = edit(reply, "@当番 合成追記")
    assert retained["mentions"] == []
    removed = edit(retained, "合成追記")
    added = edit(removed, "@当番 新しい連絡")
    assert [item["staff_id"] for item in added["mentions"]] == [later]


def test_revoked_direct_participant_excluded_from_reply_alerts_and_duty_rotation_edits(db):
    import homecare_records as records

    s1, s2, s3, _p1 = _setup_tenant(db)
    s4 = staff(db, s1, name="合成職員D")["staff_id"]

    # 1. Direct thread A -> (B, C); C replies, then A edits root to remove C -> B's next reply must NOT notify C.
    dm = homecare_messages.create(
        db, {"channel": "direct", "body": "@合成職員B @合成職員C 初期相談"}, actor=s1)
    rep_c = homecare_messages.create(
        db, {"parent_id": dm["message_id"], "body": "Cからの返信"}, actor=s3)
    edited = homecare_messages.update(
        db, dm["message_id"], {"body": "@合成職員B 宛先変更後の相談", "version": dm["version"]}, actor=s1)
    assert [m["staff_id"] for m in edited["mentions"]] == [s2]

    # C cannot view, react, or ack on either the root or C's earlier reply once revoked
    assert homecare_messages.listing(db, actor=s3)["items"] == []
    with pytest.raises(ValueError, match="not_found"):
        homecare_messages.react(db, rep_c["message_id"], "understood", actor=s3)

    # Clear existing notifications for C, then B posts a new private reply
    c_before = [n["notification_id"] for n in homecare_notifications.listing(db, actor=s3)["items"]]
    assert c_before == []  # dismissed when C was removed from dm
    homecare_messages.create(
        db, {"parent_id": dm["message_id"], "body": "C除外後の秘密の返信"}, actor=s2)
    assert homecare_notifications.listing(db, actor=s3)["items"] == []

    # 2. Explicit picker recipient (`mentions=[s2]`) who was ALSO typed in body (`@合成職員B`) stays authorized
    #    when `@合成職員B` is removed from body text during an edit.
    dm_exp = homecare_messages.create(
        db, {"channel": "direct", "mentions": [s2], "body": "@合成職員B 本文メンション付き"}, actor=s1)
    dm_exp_edited = homecare_messages.update(
        db, dm_exp["message_id"], {"body": "本文からメンションを消した編集", "version": dm_exp["version"]}, actor=s1)
    assert [m["staff_id"] for m in dm_exp_edited["mentions"]] == [s2]

    # 3. @当番 direct message -> duty rotates from s3 to s4 + reply updates updated_at -> author deletes @当番
    #    -> original duty staff s3 loses visibility.
    d_s3 = homecare_duties.create(db, s3, 0, 720, actor=s1)
    d_s3_pm = homecare_duties.create(db, s3, 720, 0, actor=s1)
    dm_duty = homecare_messages.create(
        db, {"channel": "direct", "body": "@当番 当番宛ての個別連絡"}, actor=s1)
    assert [m["staff_id"] for m in dm_duty["mentions"]] == [s3]
    homecare_duties.end(db, d_s3["duty_id"], actor=s1)
    homecare_duties.end(db, d_s3_pm["duty_id"], actor=s1)
    homecare_duties.create(db, s4, 0, 720, actor=s1)
    homecare_duties.create(db, s4, 720, 0, actor=s1)
    homecare_messages.create(db, {"parent_id": dm_duty["message_id"], "body": "交代後の返信"}, actor=s1)
    dm_duty_edited = homecare_messages.update(
        db, dm_duty["message_id"], {"body": "@合成職員B 個別指名へ変更", "version": dm_duty["version"]}, actor=s1)
    assert [m["staff_id"] for m in dm_duty_edited["mentions"]] == [s2]
    assert homecare_messages.listing(db, actor=s3)["items"] == []

    # 4. Archiving a parent closes reply mutations consistently with detail()
    gen = homecare_messages.create(db, {"channel": "general", "body": "親連絡"}, actor=s1)
    gen_rep = homecare_messages.create(db, {"parent_id": gen["message_id"], "body": "子返信"}, actor=s2)
    gen_fresh = homecare_messages.detail(db, gen["message_id"], actor=s1)
    homecare_messages.archive(db, gen["message_id"], actor=s1, version=gen_fresh["version"])
    with pytest.raises(ValueError, match="not_found"):
        homecare_messages.react(db, gen_rep["message_id"], "checked", actor=s2)

    # 5. Validation edge cases: invalid quiet_start raises InvalidFields (not KeyError); empty string snooze minutes rejected
    with pytest.raises(records.InvalidFields) as exc_prefs:
        _saved(homecare_notifications.update_prefs_tx, db, {"quiet_start": "25:00"}, actor=s2)
    assert "quiet_start" in exc_prefs.value.fields

    s2_notif = homecare_notifications.listing(db, actor=s2)["items"][0]["notification_id"]
    with pytest.raises(records.InvalidFields) as exc_snooze:
        homecare_notifications.snooze(db, s2_notif, actor=s2, minutes="")
    assert "minutes" in exc_snooze.value.fields


def test_poll_cursor_pages_batches_over_twenty_and_multipage_mcs_sync_keeps_untracked_room(db):
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    base_now = 1_800_400_000.0
    created_ids = []
    with homecare_store.transaction(db):
        for idx in range(25):
            nids = homecare_notifications.emit_tx(
                db, recipients=[s2], category="message", severity="urgent" if idx == 24 else "normal",
                title=f"一括通知 {idx + 1}", entity_type="tenant_message", entity_id=1000 + idx,
                dedupe_key=f"batch25:{idx}", created_at=base_now + idx,
            )
            created_ids.extend(nids)
    assert len(created_ids) == 25

    first_poll = homecare_notifications.poll(db, actor=s2, after_id=0, initial=False, now=base_now + 30)
    assert len(first_poll["new_items"]) == 20
    assert first_poll["has_more_new"] is True
    assert first_poll["latest_id"] == created_ids[19]

    second_poll = homecare_notifications.poll(
        db, actor=s2, after_id=first_poll["latest_id"], initial=False, now=base_now + 31)
    assert [n["notification_id"] for n in second_poll["new_items"]] == created_ids[20:]
    assert second_poll["has_more_new"] is False
    assert second_poll["latest_id"] == created_ids[24]

    # Multi-page MCS sync with more_pending=True must not advance global mcs_last_message_id past untracked rooms
    with homecare_store.transaction(db):
        db.execute("DELETE FROM notification_sync_state")
        db.execute("INSERT INTO notification_sync_state(key, value, updated_at) VALUES('mcs_last_message_id', '100', ?)",
                   (base_now,))
    homecare_notifications.sync_mcs_posts(
        db,
        [{"message_id": 250, "project_id": 101, "sender_id": "8101", "sender_name": "外部A",
          "patient_name": "部屋101", "first_seen": base_now + 5, "body_preview": "1ページ目",
          "body_missing": False, "urgent": False}],
        generation_id="mp-1", max_message_id=250, more_pending=True,
        project_baselines={101: (0.0, 100), 202: (0.0, 100)}, scope_tag="all", now=base_now + 10,
    )
    homecare_notifications.sync_mcs_posts(
        db,
        [{"message_id": 150, "project_id": 202, "sender_id": "8102", "sender_name": "外部B",
          "patient_name": "部屋202", "first_seen": base_now + 8, "body_preview": "2ページ目低ID",
          "body_missing": False, "urgent": False}],
        generation_id="mp-1", max_message_id=250, more_pending=False,
        scope_tag="all", now=base_now + 12,
    )
    mcs_ids = sorted(
        i["mcs_message_id"]
        for i in homecare_notifications.listing(db, actor=s2)["items"]
        if i["mcs_message_id"] is not None
    )
    assert mcs_ids == [150, 250]


def test_reply_mentions_filter_task_keyset_pagination_and_untracked_room_page2_sync(db, tmp_path):
    import ledger
    from ops.local_chat import local_chat_homecare

    s1, s2, s3, _p1 = _setup_tenant(db)

    # 1. Reply-only @mention surfaces the parent thread in only_mentions=True and sets mentioned_me=True
    root_msg = homecare_messages.create(
        db, {"channel": "general", "title": "親スレッド", "body": "全体への情報共有です"}, actor=s1)
    assert homecare_messages.listing(db, actor=s3, only_mentions=True)["items"] == []
    rep_msg = homecare_messages.create(
        db, {"parent_id": root_msg["message_id"], "body": "@合成職員C 確認をお願いします"}, actor=s2)
    mentioned_threads = homecare_messages.listing(db, actor=s3, only_mentions=True)["items"]
    assert [m["message_id"] for m in mentioned_threads] == [root_msg["message_id"]]
    assert mentioned_threads[0]["mentioned_me"] is True
    assert homecare_messages.detail(db, root_msg["message_id"], actor=s3)["mentioned_me"] is True

    # Editing the reply to remove @合成職員C clears it from only_mentions and detail().mentioned_me
    homecare_messages.update(
        db, rep_msg["message_id"], {"body": "確認済みです", "version": rep_msg["version"]}, actor=s2)
    assert homecare_messages.listing(db, actor=s3, only_mentions=True)["items"] == []
    assert homecare_messages.detail(db, root_msg["message_id"], actor=s3)["mentioned_me"] is False

    # 2. Keyset pagination on homecare_tasks.listing traverses mixed sort ranks without duplicates or drops
    today_str = "2026-12-16"
    created_task_ids = []
    for spec in (
        {"title": "期限切れタスク", "priority": "normal", "due_date": "2026-12-10", "assignee_staff_id": s2},
        {"title": "本日タスク", "priority": "normal", "due_date": today_str, "assignee_staff_id": s2},
        {"title": "至急タスク", "priority": "urgent", "assignee_staff_id": s2},
        {"title": "高優先タスク", "priority": "high", "assignee_staff_id": s2},
        {"title": "通常タスクA", "priority": "normal", "assignee_staff_id": s2},
        {"title": "通常タスクB", "priority": "low", "assignee_staff_id": s1},
    ):
        created_task_ids.append(homecare_tasks.create(db, spec, actor=s1)["task_id"])
    done_t = homecare_tasks.detail(db, created_task_ids[-1], actor=s1)
    homecare_tasks.update(
        db, done_t["task_id"], {"status": "done", "version": done_t["version"]}, actor=s1)

    paged_ids = []
    cursor = None
    pages = 0
    while True:
        page = homecare_tasks.listing(
            db, actor=s2, view="all", status="all", limit=2, before=cursor, today=today_str)
        pages += 1
        paged_ids.extend(item["task_id"] for item in page["items"])
        cursor = page["next_before"]
        if cursor is None:
            break
    assert pages == 3
    assert len(paged_ids) == 6
    assert set(paged_ids) == set(created_task_ids)
    with pytest.raises(ValueError, match="bad_request"):
        homecare_tasks.listing(db, actor=s2, before="0:2026-12-16:nan:1", today=today_str)

    # The cursor carries the first page's reference time: continuations keep that ranking even
    # when no explicit clock is passed, so a minute boundary between pages cannot drop rows.
    import re as _re
    carried_ids = []
    cursor = None
    first = True
    seen_cursors = []
    while True:
        page = homecare_tasks.listing(
            db, actor=s2, view="all", status="all", limit=2, before=cursor,
            today=today_str if first else None)
        first = False
        carried_ids.extend(item["task_id"] for item in page["items"])
        cursor = page["next_before"]
        if cursor is None:
            break
        seen_cursors.append(cursor)
    assert seen_cursors, "the fixture spans several pages"
    assert all(_re.search(r":\d{4}-\d{2}-\d{2}t\d{4}$", c) for c in seen_cursors), seen_cursors
    assert all(f"{today_str}t" in c for c in seen_cursors), "the embedded reference is the first page's site day"

    assert len(carried_ids) == 6
    assert set(carried_ids) == set(created_task_ids)
    assert len(set(carried_ids)) == 6, "no duplicates across the reference-carrying continuation"

    # Numeric `before` pointing to an out-of-scope task must NOT leak out-of-scope sort_rank into scoped paging
    in_scope_urgent = homecare_tasks.create(
        db, {"title": "範囲内101の緊急タスク", "priority": "urgent", "project_id": 101, "assignee_staff_id": s2},
        actor=s1,
    )
    out_of_scope_done = homecare_tasks.create(
        db, {"title": "範囲外202の完了タスク", "priority": "low", "project_id": 202, "assignee_staff_id": s2},
        actor=s1,
    )
    homecare_tasks.update(
        db, out_of_scope_done["task_id"], {"status": "done", "version": out_of_scope_done["version"]}, actor=s1)
    scoped_page = homecare_tasks.listing(
        db, actor=s2, view="all", status="all", before=out_of_scope_done["task_id"],
        today=today_str, allowed_projects=frozenset({101}),
    )
    assert in_scope_urgent["task_id"] in [t["task_id"] for t in scoped_page["items"]]

    # Mentions in task `detail` on create and update notify the mentioned colleague without duplicating assignee alerts
    s3_before_ids = {n["notification_id"] for n in homecare_notifications.listing(db, actor=s3)["items"]}
    detail_task = homecare_tasks.create(
        db,
        {
            "title": "詳細メンション付きタスク",
            "detail": "@合成職員C @合成職員B 書類の確認をお願いします",
            "assignee_staff_id": s2,
        },
        actor=s1,
    )
    s3_new = [
        n for n in homecare_notifications.listing(db, actor=s3)["items"]
        if n["notification_id"] not in s3_before_ids
    ]
    assert len(s3_new) == 1
    assert s3_new[0]["category"] == "mention"
    assert s3_new[0]["entity_id"] == detail_task["task_id"]

    # When task alerts are disabled (`tasks=False`) but `mentions=True`, mentioning the assignee or a colleague
    # in a high-priority unassigned task still delivers 1 mention alert; when both are enabled, assignee gets 1 alert (no duplicate).
    _saved(homecare_notifications.update_prefs_tx, db, {"tasks": False, "mentions": True}, actor=s2)
    s2_before_off = {n["notification_id"] for n in homecare_notifications.listing(db, actor=s2)["items"]}
    t_assigned_mention = homecare_tasks.create(
        db,
        {"title": "割当オフ時のメンション", "detail": "@合成職員B 確認お願いします", "assignee_staff_id": s2},
        actor=s1,
    )
    t_unassigned_high = homecare_tasks.create(
        db,
        {"title": "高優先未割当のメンション", "priority": "high", "detail": "@合成職員B 引き受け検討お願いします"},
        actor=s1,
    )
    s2_after_off = [
        n for n in homecare_notifications.listing(db, actor=s2)["items"]
        if n["notification_id"] not in s2_before_off
    ]
    assert sorted(n["entity_id"] for n in s2_after_off) == sorted(
        [t_assigned_mention["task_id"], t_unassigned_high["task_id"]])
    assert all(n["category"] == "mention" for n in s2_after_off)
    _saved(homecare_notifications.update_prefs_tx, db, {"tasks": True, "mentions": True}, actor=s2)
    s2_before_on = {n["notification_id"] for n in homecare_notifications.listing(db, actor=s2)["items"]}
    homecare_tasks.create(
        db,
        {"title": "両方オン時の重複防止", "detail": "@合成職員B 重複なし確認", "assignee_staff_id": s2},
        actor=s1,
    )
    s2_after_on = [
        n for n in homecare_notifications.listing(db, actor=s2)["items"]
        if n["notification_id"] not in s2_before_on
    ]
    assert len(s2_after_on) == 1
    assert s2_after_on[0]["category"] == "task_assigned"

    # Title-only edit and body typo edit preserving `@当番` after duty rotation keep the original on-duty recipient
    d1 = homecare_duties.create(db, s2, 0, 720, actor=s1)
    d2 = homecare_duties.create(db, s2, 720, 0, actor=s1)
    duty_msg = homecare_messages.create(
        db, {"channel": "general", "title": "旧件名", "body": "@当番 書類を確認してください"}, actor=s1)
    assert [m["staff_id"] for m in duty_msg["mentions"]] == [s2]
    homecare_duties.end(db, d1["duty_id"], actor=s1)
    homecare_duties.end(db, d2["duty_id"], actor=s1)
    homecare_duties.create(db, s3, 0, 720, actor=s1)
    homecare_duties.create(db, s3, 720, 0, actor=s1)
    duty_title_edit = homecare_messages.update(
        db, duty_msg["message_id"], {"title": "新件名", "version": duty_msg["version"]}, actor=s1)
    assert [m["staff_id"] for m in duty_title_edit["mentions"]] == [s2]
    assert duty_msg["message_id"] in [
        m["message_id"] for m in homecare_messages.listing(db, actor=s2, only_mentions=True)["items"]
    ]
    duty_typo_edit = homecare_messages.update(
        db, duty_msg["message_id"],
        {"body": "@当番 書類2枚を確認してください", "version": duty_title_edit["version"]},
        actor=s1,
    )
    assert [m["staff_id"] for m in duty_typo_edit["mentions"]] == [s2]

    # Posting `@当番 @合成職員C` while C is on duty, then removing `@合成職員C` keeps C via `@当番`;
    # posting direct `@全員 @当番` while C is on duty, then removing `@全員` revokes non-duty B's access.
    both_msg = homecare_messages.create(
        db, {"channel": "general", "body": "@当番 @合成職員C 引き継ぎ確認"}, actor=s1)
    assert [m["staff_id"] for m in both_msg["mentions"]] == [s3]
    both_edited = homecare_messages.update(
        db, both_msg["message_id"], {"body": "@当番 引き継ぎ確認", "version": both_msg["version"]}, actor=s1)
    assert [m["staff_id"] for m in both_edited["mentions"]] == [s3]

    dm_all_duty = homecare_messages.create(
        db, {"channel": "direct", "body": "@全員 @当番 夜間連絡"}, actor=s1)
    assert sorted(m["staff_id"] for m in dm_all_duty["mentions"]) == sorted([s1, s2, s3])
    dm_narrowed = homecare_messages.update(
        db, dm_all_duty["message_id"], {"body": "@当番 夜間連絡", "version": dm_all_duty["version"]}, actor=s1)
    assert [m["staff_id"] for m in dm_narrowed["mentions"]] == [s3]
    assert dm_all_duty["message_id"] not in [
        m["message_id"] for m in homecare_messages.listing(db, actor=s2)["items"]
    ]

    # Handover summary counts reflect all matching messages beyond the 30-row display limit
    batch_msgs = [
        homecare_messages.create(db, {"channel": "general", "body": f"申し送りテスト {idx}"}, actor=s1)
        for idx in range(32)
    ]
    for m_ack in batch_msgs[-30:]:
        homecare_messages.ack(db, m_ack["message_id"], actor=s2)
    ho = homecare_notifications.handover_summary(db, actor=s2)
    assert len(ho["messages"]) == 30
    assert ho["counts"]["unacked_messages"] >= 2

    # 3. Multi-page local_chat_homecare.sync_notifications does not stall on historical posts in an untracked room
    ledger_path = tmp_path / "mcs_sync_ledger.db"
    store = ledger.Ledger(str(ledger_path))
    try:
        with store.db:
            store.db.execute(
                "INSERT INTO patients(project_id, patient_name, fetch_state, station_name) "
                "VALUES(101, '合成 部屋101', 'complete', '合成ST'), (202, '合成 部屋202', 'complete', '合成ST')"
            )
            # 105 historical posts in untracked room 202 (message_id <= 200, first_seen > 0)
            for mid in range(1, 106):
                store.db.execute(
                    "INSERT INTO messages(message_id, project_id, sender_id, sender_name, profession, "
                    "organization, posted_at_ts, first_seen, body_text, body_state, content_hash, reply_count) "
                    "VALUES(?, 202, 71, '過去投稿者', '看護師', '合成ST', ?, ?, ?, 'full', ?, 0)",
                    (mid, 1_800_000_000 + mid, 1_800_000_000.0 + mid, f"過去投稿 {mid}", f"{mid:064x}"),
                )
            # 100 new posts in room 101 that fill Page 1 completely
            for mid in range(201, 301):
                store.db.execute(
                    "INSERT INTO messages(message_id, project_id, sender_id, sender_name, profession, "
                    "organization, posted_at_ts, first_seen, body_text, body_state, content_hash, reply_count) "
                    "VALUES(?, 101, 72, '新着101', '看護師', '合成ST', ?, ?, ?, 'full', ?, 0)",
                    (mid, 1_800_100_000 + mid, 1_800_100_000.0 + mid, f"新着101 {mid}", f"{mid:064x}"),
                )
            # 1 new post in untracked room 202 with later first_seen so it spills onto Page 2
            store.db.execute(
                "INSERT INTO messages(message_id, project_id, sender_id, sender_name, profession, "
                "organization, posted_at_ts, first_seen, body_text, body_state, content_hash, reply_count) "
                "VALUES(350, 202, 73, '新着202', '医師', '合成医院', 1800200350, 1800200350.0, '部屋202の新着連絡', 'full', ?, 0)",
                (f"{350:064x}",),
            )
        snap_path = ledger.publish_snapshot(str(ledger_path), str(tmp_path / "snaps"))
    finally:
        store.close()

    with homecare_store.transaction(db):
        db.execute("DELETE FROM notification_sync_state")
        db.execute(
            "INSERT INTO notification_sync_state(key, value, updated_at) VALUES('mcs_last_message_id', '200', ?)",
            (1_800_050_000.0,),
        )

    # Page 1 processes the 100 room-101 posts and initializes room 202 baseline at (0.0, 200) with more_pending=True
    local_chat_homecare.sync_notifications(db, snap_path, None)
    # Page 2 must skip historical 1..105 in room 202 and deliver message 350
    local_chat_homecare.sync_notifications(db, snap_path, None)

    synced_mcs_ids = {
        item["mcs_message_id"]
        for item in homecare_notifications.listing(db, actor=s2, category="mcs_post", limit=200)["items"]
    }
    assert 350 in synced_mcs_ids
    assert synced_mcs_ids.isdisjoint(range(1, 106))


def _initial_import_snapshot(tmp_path, name, rooms, urgent=()):
    """Publish a synthetic snapshot; ``rooms`` maps project_id to (boundary_ts or None, [(mid, posted, seen)])."""
    import initial_import_state
    import ledger

    path = tmp_path / f"{name}.db"
    store = ledger.Ledger(str(path))
    try:
        for pid, (boundary, posts) in rooms.items():
            store.ensure_patient(pid)
            with store.db:
                if boundary is not None:
                    initial_import_state.start_tx(store, pid, boundary, boundary, boundary_source="server")
                store.db.executemany(
                    "INSERT INTO messages(message_id,project_id,sender_id,sender_name,profession,organization,"
                    "posted_at_ts,first_seen,body_text,body_state,content_hash,reply_count) "
                    "VALUES(?,?,71,'合成投稿者','','',?,?,'合成投稿','full',?,0)",
                    [(mid, pid, posted, seen, f"{mid:064x}") for mid, posted, seen in posts])
                initial_import_state.classify_tx(store, pid, [mid for mid, _, _ in posts], boundary or 0)
        with store.db:
            store.db.executemany(
                "INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                "first_seen_at,last_seen_at) VALUES(?,'synthetic','urgent',?,?,1,?,?)",
                [(f"{mid:032x}", pid, mid, seen, seen) for pid, mid, seen in urgent])
        return ledger.publish_snapshot(str(path), str(tmp_path / f"{name}-snaps"))
    finally:
        store.close()


def _drain_mcs_sync(db, snapshot, rounds=6):
    for _ in range(rounds):
        hc._SYNC_MEMO.clear()
        hc.sync_notifications(db, snapshot, None, homecare_path=None)


def test_initial_import_history_never_floods_the_care_board_inbox(db, tmp_path):
    _, reader, _, _ = _setup_tenant(db)
    boundary = 1_800_000_000

    def mcs_ids(category="mcs_post"):
        return {item["mcs_message_id"] for item in
                homecare_notifications.listing(db, actor=reader, category=category, limit=500)["items"]}

    # First install: room 101 is registered with no posts yet, so its baseline is (0.0, 0).
    empty = _initial_import_snapshot(tmp_path, "day0", {101: (boundary, [])})
    _drain_mcs_sync(db, empty)
    assert homecare_notifications.project_sync_cursors(db)[101] == (0.0, 0)
    # The first import then stores 250 pre-install posts and one live post behind them.
    history = [(mid, boundary - 10_000 + mid, boundary + 100.0 + mid) for mid in range(1, 251)]
    live = [(400, boundary + 50, boundary + 500.0)]
    imported = _initial_import_snapshot(tmp_path, "day1", {101: (boundary, history + live)})
    _drain_mcs_sync(db, imported)
    assert mcs_ids() == {400}
    assert homecare_notifications.project_sync_cursors(db)[101] == (boundary + 500.0, 400)

    # A room that appears later in steady operation behaves the same way.
    before = {101: (boundary, history + live), 202: (boundary + 1000, [])}
    _drain_mcs_sync(db, _initial_import_snapshot(tmp_path, "new-room", before))
    assert homecare_notifications.project_sync_cursors(db)[202] == (0.0, 0)
    old = [(mid, boundary + mid, boundary + 2000.0 + mid) for mid in range(501, 651)]
    after = {101: (boundary, history + live), 202: (boundary + 1000, old + [(700, boundary + 1500, boundary + 3000.0)])}
    # An open urgent follow-up on a pre-install post still alerts; only ordinary history stays quiet.
    _drain_mcs_sync(db, _initial_import_snapshot(tmp_path, "new-room-history", after,
                                                 urgent=[(202, 600, boundary + 2600.0)]))
    assert mcs_ids() == {400, 700}
    assert mcs_ids("mcs_urgent") == {600}
    assert homecare_notifications.project_sync_cursors(db)[202] == (boundary + 3000.0, 700)


def test_urgent_repeat_late_sent_marker_catchup_and_dismiss_not_confirmed(db):
    _s1, s2, s3, _p1 = _setup_tenant(db)
    now = 1_800_500_000.0
    # Initialize sync state
    homecare_notifications.sync_mcs_posts(
        db, [], generation_id="g0", max_message_id=10, project_baselines={101: (now - 3600, 10)}, now=now - 3600,
    )
    # 1. Late urgent follow-up must record mcs_urgent_sent:{pid}:{mid}:{sid}
    homecare_notifications.sync_mcs_posts(
        db,
        [],
        generation_id="g1",
        max_message_id=10,
        urgent_followups=[{
            "item_id": "u1",
            "project_id": 101,
            "message_id": 55,
            "first_seen_at": now - 100,
            "sender_id": "999",
            "sender_name": "合成投稿者",
            "patient_name": "合成患者1",
            "body_preview": "緊急確認",
        }],
        now=now,
    )
    sent_row = db.execute(
        "SELECT updated_at FROM notification_sync_state WHERE key=?",
        (f"mcs_urgent_sent:101:55:{s2}",),
    ).fetchone()
    assert sent_row is not None
    assert float(sent_row["updated_at"]) == now

    # 2. Catch-up urgent post whose posted_at_ts is >48h old still enters urgent_repeat_state via mcs_urgent_sent
    old_posted = now - 5 * 86400
    homecare_notifications.sync_mcs_posts(
        db,
        [{
            "message_id": 56,
            "project_id": 101,
            "sender_id": "999",
            "sender_name": "合成投稿者",
            "patient_name": "合成患者1",
            "posted_at_ts": old_posted,
            "first_seen": now,
            "body_preview": "48時間以上前のキャッチアップ緊急投稿",
            "body_missing": False,
            "urgent": True,
        }],
        generation_id="g2",
        max_message_id=56,
        now=now,
    )
    state = homecare_notifications.urgent_repeat_state(db, now=now + 60)
    assert (101, 56) in state["posts"]
    assert state["posts"][(101, 56)]["first_at"] == now
    assert {s2, s3}.issubset(state["posts"][(101, 56)]["recipients"])

    # 3. Dismissing an urgent notification must NOT set read_at (hiding != confirmation)
    s2_notif = db.execute(
        "SELECT notification_id FROM staff_notifications WHERE recipient_staff_id=? AND mcs_message_id=56",
        (s2,),
    ).fetchone()["notification_id"]
    homecare_notifications.dismiss(db, s2_notif, actor=s2)
    row = db.execute(
        "SELECT read_at, dismissed_at FROM staff_notifications WHERE notification_id=?", (s2_notif,)
    ).fetchone()
    assert row["dismissed_at"] is not None
    assert row["read_at"] is None


def test_mark_unread_undismiss_and_listing_filters(db):
    s1, s2, _s3, p1 = _setup_tenant(db)
    # The restricted launch below holds room 101, so the notifications' patient is linked to it (#1206).
    homecare_links.link(db, p1, 101, actor=s1)
    now = 1_800_000_000.0
    with homecare_store.transaction(db):
        id_a = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", severity="normal",
            title="通常の連絡アルファ", summary="本文A", entity_type="tenant_message",
            entity_id=1, patient_id=p1, dedupe_key="k:a", created_at=now,
        )[0]
        id_b = homecare_notifications.emit_tx(
            db, recipients=[s2], category="mcs_urgent", severity="urgent",
            title="緊急の連絡ベータ", summary="本文B", entity_type="mcs_message",
            entity_id=2, patient_id=p1, project_id=101, mcs_message_id=2,
            dedupe_key="k:b", created_at=now + 10,
        )[0]

    # Mark read -> mark unread via API
    homecare_api.write(db, "notification.read", {"actor": s2, "notification_ids": [id_a]}, registry=REGISTRY, allowed=frozenset({101}))
    assert homecare_notifications.unread_counts(db, actor=s2)["total"] == 1
    res_unread = homecare_api.write(
        db, "notification.mark-unread", {"actor": s2, "notification_ids": [id_a]}, registry=REGISTRY, allowed=frozenset({101}))
    assert res_unread["updated"] == 1
    assert homecare_notifications.unread_counts(db, actor=s2)["total"] == 2

    # Dismiss -> dismissed=1 list -> undismiss via API
    homecare_api.write(db, "notification.dismiss", {"actor": s2, "notification_id": id_a}, registry=REGISTRY, allowed=frozenset({101}))
    dismissed_list = homecare_api.read(
        db, "notifications", {"actor": str(s2), "dismissed": "1"}, registry=REGISTRY)
    assert [i["notification_id"] for i in dismissed_list["items"]] == [id_a]
    res_undismiss = homecare_api.write(
        db, "notification.undismiss", {"actor": s2, "notification_id": id_a}, registry=REGISTRY, allowed=frozenset({101}))
    assert res_undismiss["dismissed_at"] is None

    # Search q, severity filter, and sort order
    searched = homecare_api.read(db, "notifications", {"actor": str(s2), "q": "ベータ"}, registry=REGISTRY)
    assert [i["notification_id"] for i in searched["items"]] == [id_b]
    urgent_only = homecare_api.read(
        db, "notifications", {"actor": str(s2), "severity": "urgent"}, registry=REGISTRY)
    assert [i["notification_id"] for i in urgent_only["items"]] == [id_b]
    oldest = homecare_api.read(db, "notifications", {"actor": str(s2), "sort": "oldest"}, registry=REGISTRY)
    assert [i["notification_id"] for i in oldest["items"]] == [id_a, id_b]
    by_sev = homecare_api.read(db, "notifications", {"actor": str(s2), "sort": "severity"}, registry=REGISTRY)
    assert [i["notification_id"] for i in by_sev["items"]] == [id_b, id_a]


def test_severity_sort_pages_without_gaps_or_repeats(db):
    _s1, s2, _s3, p1 = _setup_tenant(db)
    rows = []
    with homecare_store.transaction(db):
        for index, (severity, title) in enumerate([
            ("normal", "通常1"), ("urgent", "緊急1"), ("normal", "通常2"), ("important", "重要1"),
            ("urgent", "緊急2"), ("info", "情報1"), ("important", "重要2"),
        ]):
            nid = homecare_notifications.emit_tx(
                db, recipients=[s2], category="message", severity=severity,
                title=title, entity_type="tenant_message", entity_id=100 + index,
                patient_id=p1, dedupe_key=f"sev-page:{index}", created_at=1_800_000_000 + index,
            )[0]
            rows.append((title, nid))
    ids = dict(rows)
    # Written out, not derived from SEVERITY_RANKS: a wrong rank table must fail here.
    expected = [ids[title] for title in ("緊急2", "緊急1", "重要2", "重要1", "通常2", "通常1", "情報1")]

    seen = []
    before = None
    for _page in range(4):
        page = homecare_notifications.listing(
            db, actor=s2, sort="severity", limit=2, before=before, now=1_800_000_100)
        batch = [item["notification_id"] for item in page["items"]]
        assert len(batch) <= 2
        assert not set(batch) & set(seen)
        seen.extend(batch)
        before = page["next_before"]
        if before is None:
            break
    assert seen == expected
    assert before is None

    first = homecare_notifications.listing(
        db, actor=s2, sort="severity", limit=2, now=1_800_000_100)
    assert isinstance(first["next_before"], str)
    assert first["next_before"].startswith("s")
    with pytest.raises(ValueError, match="bad_request"):
        homecare_notifications.listing(
            db, actor=s2, sort="severity", limit=2, before="s0x9999999999999999999", now=1_800_000_100)


def test_archive_message_dismisses_unread_notifications(db):
    s1, s2, s3, _p1 = _setup_tenant(db)
    msg = homecare_messages.create(
        db, {"channel": "general", "title": "アーカイブ検証", "body": "テスト本文"}, actor=s1)
    assert homecare_notifications.unread_counts(db, actor=s2)["total"] == 1
    assert homecare_notifications.unread_counts(db, actor=s3)["total"] == 1
    # s3 reads it before archive
    s3_id = homecare_notifications.listing(db, actor=s3)["items"][0]["notification_id"]
    homecare_notifications.mark_read(db, [s3_id], actor=s3)

    homecare_messages.archive(db, msg["message_id"], actor=s1, version=msg["version"])
    # Unread notification for s2 is dismissed; already-read notification for s3 stays listed
    assert homecare_notifications.listing(db, actor=s2)["items"] == []
    assert [i["notification_id"] for i in homecare_notifications.listing(db, actor=s3)["items"]] == [s3_id]


def test_snooze_reemit_window_and_ack(db):
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    base = 1_800_000_000.0
    with homecare_store.transaction(db):
        nid = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", severity="normal",
            title="スヌーズ検証", entity_type="tenant_message", entity_id=10,
            dedupe_key="snooze:10", created_at=base,
        )[0]
    homecare_notifications.snooze(db, nid, actor=s2, minutes=10, now=base)
    due_at = base + 605.0
    first = homecare_notifications.release_due_snoozes(db, actor=s2, now=due_at)
    assert [i["notification_id"] for i in first] == [nid]
    assert homecare_notifications.release_due_snoozes(db, actor=s2, now=due_at + 10.0) == []
    # Without client ack, re-emits after cooldown window
    reemit = homecare_notifications.release_due_snoozes(
        db, actor=s2, now=due_at + homecare_notifications.SNOOZE_REEMIT_WINDOW_S + 5.0)
    assert [i["notification_id"] for i in reemit] == [nid]
    # After client ack, never re-emits
    ack = _saved(homecare_notifications.ack_snoozes_tx,
        db, [nid], actor=s2, now=due_at + homecare_notifications.SNOOZE_REEMIT_WINDOW_S + 6.0)
    assert ack["acknowledged"] == 1
    assert homecare_notifications.release_due_snoozes(
        db, actor=s2, now=due_at + 2 * homecare_notifications.SNOOZE_REEMIT_WINDOW_S + 20.0) == []


def test_prune_notifications_keeps_bookmarked_and_cleans_urgent_sent(db):
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    now = 1_800_000_000.0
    old_ts = now - 100 * 86400
    with homecare_store.transaction(db):
        old_read = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="古い既読",
            entity_type="tenant_message", entity_id=1, dedupe_key="p:1", created_at=old_ts)[0]
        old_bookmarked = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="古いしおり",
            entity_type="tenant_message", entity_id=2, dedupe_key="p:2", created_at=old_ts)[0]
        recent_read = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="新しい既読",
            entity_type="tenant_message", entity_id=3, dedupe_key="p:3", created_at=now - 10 * 86400)[0]
        db.execute("UPDATE staff_notifications SET read_at=? WHERE notification_id IN (?, ?)",
                   (old_ts, old_read, old_bookmarked))
        db.execute("UPDATE staff_notifications SET read_at=? WHERE notification_id=?",
                   (now - 10 * 86400, recent_read))
        db.execute(
            "INSERT INTO notification_sync_state(key, value, updated_at) VALUES(?,?,?), (?,?,?)",
            (f"mcs_urgent_sent:101:1:{s2}", "1", now - 10 * 86400,
             f"mcs_urgent_sent:101:2:{s2}", "1", now - 2 * 86400),
        )
    _saved(homecare_notifications.toggle_bookmark_tx, db, "notification", old_bookmarked, actor=s2)
    res = homecare_notifications.prune_notifications(db, now=now)
    assert res["deleted_notifications"] == 1
    assert res["deleted_urgent_sent"] == 1
    remaining_ids = {r[0] for r in db.execute("SELECT notification_id FROM staff_notifications")}
    assert remaining_ids == {old_bookmarked, recent_read}
    remaining_sent = {
        r[0] for r in db.execute(
            "SELECT key FROM notification_sync_state WHERE key LIKE 'mcs\\_urgent\\_sent:%' ESCAPE '\\'")
    }
    assert remaining_sent == {f"mcs_urgent_sent:101:2:{s2}"}


def test_system_alerts_deliver_only_to_admins_and_dedupe(db, tmp_path):
    import local_chat_notifications

    s1, s2, _s3, _p1 = _setup_tenant(db)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "health.json").write_text(json.dumps({
        "run_status": "session_expired",
        "state_reasons": ["session_expired", "run_failed", "http_402"],
        "stall_marks": {"llm_down_since": 1_800_000_000.0},
    }), encoding="utf-8")
    (data_dir / "local_chat_status.json").write_text(json.dumps({
        "tls": {"state": "error", "consecutive_failures": 2, "last_error": "renew_failed"},
    }), encoding="utf-8")
    server = SimpleNamespace(
        live_ledger=None,
        homecare=data_dir / "homecare.db",
        status_path=data_dir / "local_chat_status.json",
    )
    now = 1_800_000_100.0
    emitted1 = local_chat_notifications.sync_system_alerts(db, server, now=now)
    emitted2 = local_chat_notifications.sync_system_alerts(db, server, now=now + 60)
    assert emitted1 == 5
    assert emitted2 == 0
    admin_items = homecare_notifications.listing(db, actor=s1, category="system_alert")["items"]
    non_admin_items = homecare_notifications.listing(db, actor=s2, category="system_alert")["items"]
    assert len(admin_items) == 5
    assert non_admin_items == []


def test_system_alerts_detect_the_current_llm_down_reason_code(db, tmp_path):
    """health.json now carries the lane's episode as the local_llm_down reason code; the
    stall_marks key is only a None-shaped leftover for older readers."""
    import local_chat_notifications

    _setup_tenant(db)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    server = SimpleNamespace(live_ledger=None, homecare=data_dir / "homecare.db",
                             status_path=data_dir / "local_chat_status.json")
    for shape, expected in [
        ({"state_reasons": ["local_llm_down"], "stall_marks": {"llm_down_since": None}}, True),
        ({"state_reasons": [], "stall_marks": {"llm_down_since": 1_800_000_000.0}}, True),
        ({"state_reasons": [], "stall_marks": {"llm_down_since": None}}, False),
        ({"state_reasons": ["semantic_backlog_stalled"]}, False),
    ]:
        (data_dir / "health.json").write_text(json.dumps(shape), encoding="utf-8")
        codes = [alert["code"] for alert in local_chat_notifications.collect_system_alerts(server)]
        assert ("llm_down" in codes) is expected, shape


def test_signout_clear_session_headers_and_background_sync(tmp_path):
    headers = hc.clear_session_headers()
    cookie_values = [val for name, val in headers if name == "Set-Cookie"]
    assert len(cookie_values) == 3
    for cookie_name in (hc.SESSION_COOKIE, hc.LEGACY_SESSION_COOKIE, hc.UNLOCK_COOKIE):
        assert any(v.startswith(f"{cookie_name}=;") and "Max-Age=0" in v for v in cookie_values)

    db_path = tmp_path / "homecare.db"
    conn = homecare_store.connect(db_path, REGISTRY.modules)
    try:
        s1, s2, _s3, _p1 = _setup_tenant(conn)
        homecare_tasks.create(
            conn, {"title": "期限切れタスク", "assignee_staff_id": s2, "due_date": "2020-01-01"}, actor=s1)
    finally:
        conn.close()
    server = SimpleNamespace(
        homecare=db_path,
        homecare_registry=REGISTRY,
        snapshot=None,
        allowed=None,
        read_only=False,
        live_ledger=None,
        status_path=None,
    )
    hc._SYNC_MEMO.clear()
    assert hc.background_sync(server, force=True) is True
    conn = homecare_store.connect(db_path, REGISTRY.modules)
    try:
        items = homecare_notifications.listing(conn, actor=s2, category="task_overdue")["items"]
        assert len(items) == 1
    finally:
        conn.close()


def test_search_treats_like_wildcards_as_literal_characters(db):
    """Finding: `%` and `_` in the search box must not act as LIKE wildcards."""
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    with homecare_store.transaction(db):
        percent = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="達成率 100% の件",
            entity_type="tenant_message", entity_id=1, dedupe_key="esc:pct", created_at=1_800_000_000)[0]
        under = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="a_b の件",
            entity_type="tenant_message", entity_id=2, dedupe_key="esc:und", created_at=1_800_000_000)[0]
        homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="axb の件",
            entity_type="tenant_message", entity_id=3, dedupe_key="esc:plain", created_at=1_800_000_000)
    hits = homecare_notifications.listing(db, actor=s2, query="%")
    assert [i["notification_id"] for i in hits["items"]] == [percent]
    hits = homecare_notifications.listing(db, actor=s2, query="_")
    assert [i["notification_id"] for i in hits["items"]] == [under]
    # A plain substring search still matches anywhere in the title.
    hits = homecare_notifications.listing(db, actor=s2, query="xb")
    assert len(hits["items"]) == 1 and hits["items"][0]["title"] == "axb の件"


def test_release_due_snoozes_prioritizes_never_delivered_generations(db):
    """Finding: a snooze never delivered to any client must not starve behind re-emitting older ones."""
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    now = 1_800_000_000.0
    reemit_ids = []
    with homecare_store.transaction(db):
        for index in range(10):
            nid = homecare_notifications.emit_tx(
                db, recipients=[s2], category="message", title=f"再送対象{index}",
                entity_type="tenant_message", entity_id=index + 1, dedupe_key=f"starve:r{index}",
                created_at=now - 4000)[0]
            reemit_ids.append(nid)
        fresh = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="未配信のスヌーズ",
            entity_type="tenant_message", entity_id=99, dedupe_key="starve:fresh", created_at=now - 4000)[0]
        # Ten are due (slightly earlier) and were already delivered once, so they re-emit;
        # the eleventh is due (slightly later) but has never been delivered at all.
        for nid in reemit_ids:
            db.execute(
                "UPDATE staff_notifications SET snoozed_until=?, snooze_alerted_at=? WHERE notification_id=?",
                (now - 200, now - 130, nid))
        db.execute("UPDATE staff_notifications SET snoozed_until=? WHERE notification_id=?", (now - 100, fresh))
    due = homecare_notifications.release_due_snoozes(db, actor=s2, now=now)
    ids = [i["notification_id"] for i in due]
    assert len(ids) == 10
    assert fresh in ids


def test_stale_snooze_ack_does_not_clear_a_resnoozed_generation(db):
    """Finding: an ack of a delivered snooze must not silently consume a later re-snooze."""
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    base = 1_800_000_000.0
    with homecare_store.transaction(db):
        nid = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="スヌーズ世代の検証",
            entity_type="tenant_message", entity_id=10, dedupe_key="gen:10", created_at=base)[0]
    homecare_notifications.snooze(db, nid, actor=s2, minutes=10, now=base)
    first_due = base + 610.0
    delivered = homecare_notifications.release_due_snoozes(db, actor=s2, now=first_due)
    assert [i["notification_id"] for i in delivered] == [nid]
    # Another screen re-snoozes before the first delivery's acknowledgment arrives.
    homecare_notifications.snooze(db, nid, actor=s2, minutes=10, now=first_due + 1.0)
    # The new generation's deadline passes without any delivery of it; then the stale ack arrives.
    stale_at = first_due + 1.0 + 610.0
    ack = _saved(homecare_notifications.ack_snoozes_tx, db, [nid], actor=s2, now=stale_at)
    assert ack["acknowledged"] == 0
    row = db.execute("SELECT snoozed_until FROM staff_notifications WHERE notification_id=?", (nid,)).fetchone()
    assert row["snoozed_until"] is not None
    # The new generation is delivered and acknowledged: the snooze is consumed exactly once.
    delivered = homecare_notifications.release_due_snoozes(db, actor=s2, now=stale_at + 5.0)
    assert [i["notification_id"] for i in delivered] == [nid]
    ack = _saved(homecare_notifications.ack_snoozes_tx, db, [nid], actor=s2, now=stale_at + 6.0)
    assert ack["acknowledged"] == 1
    row = db.execute("SELECT snoozed_until FROM staff_notifications WHERE notification_id=?", (nid,)).fetchone()
    assert row["snoozed_until"] is None


def test_snooze_ack_generation_token_binds_exactly(db):
    """The optional generation token must match the generation the client was shown."""
    _s1, s2, _s3, _p1 = _setup_tenant(db)
    base = 1_800_000_000.0
    with homecare_store.transaction(db):
        nid = homecare_notifications.emit_tx(
            db, recipients=[s2], category="message", title="世代トークン検証",
            entity_type="tenant_message", entity_id=11, dedupe_key="gen:11", created_at=base)[0]
    homecare_notifications.snooze(db, nid, actor=s2, minutes=10, now=base)
    due_at = base + 610.0
    delivered = homecare_notifications.release_due_snoozes(db, actor=s2, now=due_at)
    generation = delivered[0]["snoozed_until"]
    assert generation is not None
    # A mismatched generation (e.g. of a superseded snooze) never clears the current one.
    ack = _saved(homecare_notifications.ack_snoozes_tx,
        db, [nid], actor=s2, now=due_at + 1.0, generations={str(nid): generation + 5.0})
    assert ack["acknowledged"] == 0
    row = db.execute("SELECT snoozed_until FROM staff_notifications WHERE notification_id=?", (nid,)).fetchone()
    assert row["snoozed_until"] == generation
    # The matching generation clears it.
    ack = _saved(homecare_notifications.ack_snoozes_tx,
        db, [nid], actor=s2, now=due_at + 2.0, generations={str(nid): generation})
    assert ack["acknowledged"] == 1
    # Malformed generation maps are rejected as invalid fields.
    for bad in ({str(nid): "x"}, {"not-a-number": generation}, {str(nid): -3.0}, [generation], {str(nid + 99): generation}):
        with pytest.raises(homecare_records.InvalidFields):
            _saved(homecare_notifications.ack_snoozes_tx, db, [nid], actor=s2, now=due_at + 3.0, generations=bad)


def test_undismiss_rejects_notifications_of_archived_messages(db):
    """Finding: manual restore must not resurrect a notification whose message was archived."""
    s1, s2, _s3, _p1 = _setup_tenant(db)
    msg = homecare_messages.create(
        db, {"channel": "general", "title": "アーカイブ検証", "body": "テスト本文"}, actor=s1)
    nid = homecare_notifications.listing(db, actor=s2)["items"][0]["notification_id"]
    # A manually hidden notification of a live message restores as before.
    homecare_notifications.dismiss(db, nid, actor=s2)
    assert homecare_notifications.undismiss(db, nid, actor=s2)["dismissed_at"] is None
    homecare_notifications.dismiss(db, nid, actor=s2)
    # Once the message is archived the notification may not come back.
    homecare_messages.archive(db, msg["message_id"], actor=s1, version=msg["version"])
    with pytest.raises(ValueError, match="not_found"):
        homecare_notifications.undismiss(db, nid, actor=s2)


def test_undismiss_rejects_auto_dismissed_archive_rows_and_archived_replies(db):
    s1, s2, _s3, _p1 = _setup_tenant(db)
    msg = homecare_messages.create(
        db, {"channel": "general", "title": "自動非表示の検証", "body": "テスト本文"}, actor=s1)
    nid = homecare_notifications.listing(db, actor=s2)["items"][0]["notification_id"]
    # The archive itself hides the unread row; restoring that hidden row must stay impossible.
    homecare_messages.archive(db, msg["message_id"], actor=s1, version=msg["version"])
    with pytest.raises(ValueError, match="not_found"):
        homecare_notifications.undismiss(db, nid, actor=s2)

    root = homecare_messages.create(
        db, {"channel": "general", "title": "返信アーカイブ検証", "body": "親本文"}, actor=s1)
    reply = homecare_messages.create(
        db, {"parent_id": root["message_id"], "body": "返信本文"}, actor=s2)
    # s1 (the parent author) got a thread notification of the reply.
    items = homecare_notifications.listing(db, actor=s1)["items"]
    thread = [i for i in items if (i["dedupe_key"] or "").startswith(f"tmsg_reply:{reply['message_id']}:")]
    assert thread, items
    tid = thread[0]["notification_id"]
    # Restoring works while the reply is live...
    homecare_notifications.dismiss(db, tid, actor=s1)
    assert homecare_notifications.undismiss(db, tid, actor=s1)["dismissed_at"] is None
    homecare_notifications.dismiss(db, tid, actor=s1)
    # ...but not once the reply itself is archived.
    homecare_messages.archive(db, reply["message_id"], actor=s2, version=reply["version"])
    with pytest.raises(ValueError, match="not_found"):
        homecare_notifications.undismiss(db, tid, actor=s1)


def test_repeat_scan_queries_have_a_category_time_index(db):
    assert db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='staff_notifications_repeat_scan'").fetchone()
    plan = db.execute(
        "EXPLAIN QUERY PLAN SELECT recipient_staff_id, project_id, mcs_message_id, patient_id, title, summary, "
        "dedupe_key, created_at, read_at, dismissed_at, snoozed_until FROM staff_notifications "
        "WHERE category='mcs_post' AND entity_type='mcs_message' AND project_id IS NOT NULL "
        "AND mcs_message_id IS NOT NULL AND created_at>=? ORDER BY notification_id", (0,)).fetchall()
    assert any("staff_notifications_repeat_scan" in tuple(row)[-1] for row in plan)
    assert db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='staff_notifications_repeat_message'").fetchone()
    select = (
        "SELECT notification_id, recipient_staff_id, project_id, mcs_message_id, patient_id, title, summary, dedupe_key, "
        "created_at, read_at, dismissed_at, snoozed_until FROM staff_notifications "
        "WHERE category='mcs_urgent' AND entity_type='mcs_message' AND project_id IS NOT NULL "
        "AND mcs_message_id IS NOT NULL AND "
    )
    union = select + "created_at>=? UNION " + select + "mcs_message_id IN (?,?) ORDER BY notification_id"
    plan = db.execute("EXPLAIN QUERY PLAN " + union, (0, 1, 2)).fetchall()
    details = [tuple(row)[-1] for row in plan]
    assert any("staff_notifications_repeat_scan" in detail and "created_at" in detail for detail in details)
    assert any("staff_notifications_repeat_message" in detail and "mcs_message_id" in detail for detail in details)


def test_repeat_emit_rechecks_recipients_inside_the_transaction(db):
    """Finding: read/hidden/snoozed state is re-verified per recipient at delivery, not only at scan time."""
    _s1, s2, s3, _p1 = _setup_tenant(db)
    now = 1_800_000_000.0
    with homecare_store.transaction(db):
        for sid in (s2, s3):
            db.execute(
                "INSERT INTO staff_notifications(recipient_staff_id,category,severity,title,os_title,"
                "entity_type,entity_id,project_id,mcs_message_id,dedupe_key,created_at) "
                "VALUES(?,'mcs_urgent','urgent','【緊急MCS】合成','合成','mcs_message',55,101,55,?,?)",
                (sid, f"mcs:101:55:{sid}", now - 3600))
            db.execute(
                "INSERT INTO notification_sync_state(key,value,updated_at) VALUES(?,?,?)",
                (f"mcs_urgent_sent:101:55:{sid}", "1", now - 3600))
    state = homecare_notifications.urgent_repeat_state(db, now=now)
    post = state["posts"][(101, 55)]
    assert post["recipients"] == {s2, s3}
    # Control: with no change in between, the repeat reaches everyone the scan selected.
    with homecare_store.transaction(db):
        created = homecare_notifications.emit_urgent_repeat_tx(db, post, 1, now=now)
    assert len(created) == 2

    # Round two is scanned while both rows are listed again; before the delivery transaction
    # commits, s2 opens the alert (read) and s3 hides it. Neither may be re-alerted.
    state = homecare_notifications.urgent_repeat_state(db, now=now + 60)
    post = state["posts"][(101, 55)]
    assert post["recipients"] == {s2, s3}
    s2_row = db.execute(
        "SELECT notification_id FROM staff_notifications WHERE recipient_staff_id=? AND mcs_message_id=55 "
        "AND read_at IS NULL AND dismissed_at IS NULL ORDER BY notification_id DESC LIMIT 1", (s2,)).fetchone()
    homecare_notifications.mark_read(db, [s2_row["notification_id"]], actor=s2)
    s3_row = db.execute(
        "SELECT notification_id FROM staff_notifications WHERE recipient_staff_id=? AND mcs_message_id=55 "
        "AND read_at IS NULL AND dismissed_at IS NULL ORDER BY notification_id DESC LIMIT 1", (s3,)).fetchone()
    homecare_notifications.dismiss(db, s3_row["notification_id"], actor=s3)
    with homecare_store.transaction(db):
        created = homecare_notifications.emit_urgent_repeat_tx(db, post, 2, now=now + 60)
    assert created == []


def test_repeat_emit_rechecks_a_snoozed_recipient_and_still_reaches_the_rest(db):
    _s1, s2, s3, _p1 = _setup_tenant(db)
    now = 1_800_000_000.0
    with homecare_store.transaction(db):
        for sid in (s2, s3):
            db.execute(
                "INSERT INTO staff_notifications(recipient_staff_id,category,severity,title,os_title,"
                "entity_type,entity_id,project_id,mcs_message_id,dedupe_key,created_at) "
                "VALUES(?,'mcs_urgent','urgent','【緊急MCS】合成','合成','mcs_message',55,101,55,?,?)",
                (sid, f"mcs:101:55:{sid}", now - 3600))
            db.execute(
                "INSERT INTO notification_sync_state(key,value,updated_at) VALUES(?,?,?)",
                (f"mcs_urgent_sent:101:55:{sid}", "1", now - 3600))
    state = homecare_notifications.urgent_repeat_state(db, now=now)
    post = state["posts"][(101, 55)]
    # s2 snoozes the alert past now between the scan and the delivery transaction.
    s2_row = db.execute(
        "SELECT notification_id FROM staff_notifications WHERE recipient_staff_id=? AND mcs_message_id=55 "
        "AND read_at IS NULL AND dismissed_at IS NULL LIMIT 1", (s2,)).fetchone()
    homecare_notifications.snooze(db, s2_row["notification_id"], actor=s2, minutes=30, now=now)
    with homecare_store.transaction(db):
        created = homecare_notifications.emit_urgent_repeat_tx(db, post, 1, now=now + 10)
    assert len(created) == 1
    reached = db.execute(
        "SELECT recipient_staff_id FROM staff_notifications WHERE notification_id=?", (created[0],)).fetchone()
    assert reached["recipient_staff_id"] == s3


def test_request_repeat_emit_rechecks_recipients(db):
    _s1, s2, s3, _p1 = _setup_tenant(db)
    now = 1_800_000_000.0
    with homecare_store.transaction(db):
        for sid in (s2, s3):
            db.execute(
                "INSERT INTO staff_notifications(recipient_staff_id,category,severity,title,os_title,"
                "entity_type,entity_id,project_id,mcs_message_id,dedupe_key,created_at) "
                "VALUES(?,'mcs_post','normal','【MCS】合成の依頼','合成','mcs_message',77,101,77,?,?)",
                (sid, f"mcs_req:101:77:{sid}", now - 3600))
    state = homecare_notifications.request_repeat_state(db, now=now)
    post = state["posts"][(101, 77)]
    assert post["recipients"] == {s2, s3}
    s2_row = db.execute(
        "SELECT notification_id FROM staff_notifications WHERE recipient_staff_id=? AND mcs_message_id=77 "
        "AND read_at IS NULL LIMIT 1", (s2,)).fetchone()
    homecare_notifications.mark_read(db, [s2_row["notification_id"]], actor=s2)
    with homecare_store.transaction(db):
        created = homecare_notifications.emit_request_repeat_tx(db, post, 1, now=now)
    assert len(created) == 1
    reached = db.execute(
        "SELECT recipient_staff_id FROM staff_notifications WHERE notification_id=?", (created[0],)).fetchone()
    assert reached["recipient_staff_id"] == s3


def test_a_notice_without_a_patient_uses_the_name_shown_on_the_screen(db):
    author, me, _other, pid = _setup_tenant(db)
    for values in ({}, {"channel": "patient", "patient_id": pid}, {"channel": "direct", "mentions": [me]}):
        homecare_messages.create(db, {"title": "合成の件名", "body": "合成の本文", **values}, actor=author)
    titles = [n["title"] for n in homecare_notifications.listing(db, actor=me, sort="oldest")["items"]]
    assert titles == ["【事業所内の連絡】合成の件名", "【合成患者1】合成の件名", "【個別】合成の件名"]


def _emitted(monkeypatch, write):
    """The rows a task write hands to the notification store, as (recipient, category, severity, title, summary, key)."""
    calls = []
    emit = homecare_notifications.emit_tx

    def record(db, **values):
        ids = emit(db, **values)
        if ids:
            assert values["entity_type"] == "tenant_task" and values["created_at"] is not None
            calls.append((sorted(homecare_notifications.delivered_recipients(db, ids)), values["category"],
                          values["severity"], values["title"], values["summary"], values["dedupe_key"]))
        return ids

    with monkeypatch.context() as patch:
        patch.setattr(homecare_notifications, "emit_tx", record)
        result = write()
    return result, calls


def test_task_notices_keep_their_recipients_wording_and_keys(db, monkeypatch):
    monkeypatch.setattr(homecare_tasks, "_site_observation", lambda: ("2027-01-13", "12:00"))
    s1, s2, s3, pid = _setup_tenant(db)
    values = {"title": "合成の確認", "detail": "@合成職員C 確認", "patient_id": pid, "priority": "high",
              "assignee_staff_id": s2, "due_date": "2027-01-14", "due_time": "09:30"}
    task, sent = _emitted(monkeypatch, lambda: homecare_tasks.create(db, values, actor=s1))
    tid, heading = task["task_id"], "【合成患者1】合成の確認"
    assert sent == [
        ([s2], "task_assigned", "important", f"タスク割当: {heading}",
         "期限: 2027-01-14 09:30 / 依頼者: 合成管理者A（優先度: 高）", f"task_assign:{tid}:v1:{s2}"),
        ([s3], "mention", "important", f"タスクでメンション: {heading}",
         "合成管理者A: @合成職員C 確認", f"task_detail:{tid}:v1:mention")]

    def update(actor, **changes):
        nonlocal task
        task, rows = _emitted(monkeypatch, lambda: homecare_tasks.update(
            db, tid, {"version": task["version"], **changes}, actor=actor))
        return rows

    assert update(s1, assignee_staff_id=s3) == [
        ([s3], "task_assigned", "important", f"タスク担当割当: {heading}",
         "合成管理者Aが担当に設定しました（状態: 未着手）", f"task_assign:{tid}:v2:{s3}"),
        ([s2], "task_updated", "normal", f"タスク担当変更: {heading}",
         "合成管理者Aが担当を合成職員Cへ変更しました（状態: 未着手）", f"task_unassign:{tid}:v2:{s2}")]
    assert update(s1, priority="urgent") == [
        ([s3], "task_updated", "urgent", f"タスク更新: {heading}",
         "合成管理者Aが更新（状態: 未着手 / 優先度: 緊急）", f"task_update:{tid}:v3")]
    assert update(s1, detail="@合成職員B 追加") == [
        ([s2], "mention", "urgent", f"タスクでメンション: {heading}",
         "合成管理者A: @合成職員B 追加", f"task_detail:{tid}:v4:mention")]
    assert update(s3, status="done", completion_note="済み") == [
        ([s1], "task_completed", "info", f"タスク完了: {heading}",
         "合成職員Cが完了にしました / メモ: 済み", f"task_done:{tid}:v5")]


def test_unassigned_task_notices_come_from_one_form_on_write_and_on_the_timer(db, monkeypatch):
    monkeypatch.setattr(homecare_tasks, "_site_observation", lambda: ("2027-01-13", "12:00"))
    s1, s2, s3, _pid = _setup_tenant(db)
    task, sent = _emitted(monkeypatch, lambda: homecare_tasks.create(
        db, {"title": "合成の確認", "priority": "urgent", "due_date": "2027-01-12"}, actor=s1))
    tid = task["task_id"]
    # Nobody is on duty, and the only administrator wrote the task.
    assert sent == [([s2, s3], "task_assigned", "urgent", "未割当タスク（緊急）: 合成の確認",
                     "期限: 2027-01-12 / 依頼者: 合成管理者A。担当できる職員が引き受けてください。",
                     f"task_unassigned:{tid}:v1")]
    count, sent = _emitted(monkeypatch, lambda: homecare_tasks.sync_overdue_unassigned(db))
    assert count == 1 and sent == [
        ([s1], "task_overdue", "urgent", "期限超過（未割当）: 合成の確認",
         "期限 2027-01-12 を過ぎています。担当できる職員へ割り当ててください。", f"task_overdue:{tid}:2027-01-13")]
