"""Synthetic-only tests for local tenant notifications, internal messages, task assignments, and handover summary."""
from __future__ import annotations

from datetime import datetime
import time

import pytest

import homecare_api
import homecare_identities
import homecare_links
import homecare_messages
import homecare_notifications
import homecare_records
import homecare_store
import homecare_tasks
import homecare_team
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


def _setup_tenant(db):
    s1 = first_staff(db, "合成管理者A")
    s2 = staff(db, "合成職員B", actor=s1)
    s3 = staff(db, "合成職員C", actor=s1)
    p1 = patient(db, "合成患者1", actor=s1)
    return s1, s2, s3, p1


def test_notification_emit_dedupes_and_preserves_non_phi_os_title(db):
    s1, s2, _s3, p1 = _setup_tenant(db)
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
        )
    assert len(ids1) == 1
    assert ids2 == []

    listed = homecare_notifications.listing(db, actor=s2, unread_only=True)
    assert listed["unread_total"] == 1
    assert listed["unread_urgent"] == 1
    item = listed["items"][0]
    assert item["os_title"] == homecare_notifications.OS_TITLES["mcs_urgent"]
    assert "合成患者1" not in item["os_title"]
    assert "合成の緊急本文" not in item["os_title"]

    poll = homecare_notifications.poll(db, actor=s2, after_id=0)
    assert poll["unread_total"] == 1
    assert poll["new_items"] == []

    homecare_notifications.mark_read(db, [item["notification_id"]], actor=s2)
    after = homecare_notifications.listing(db, actor=s2, unread_only=True)
    assert after["unread_total"] == 0

    homecare_notifications.dismiss(db, item["notification_id"], actor=s2)
    assert homecare_notifications.listing(db, actor=s2)["items"] == []


def test_notification_prefs_and_quiet_hours(db):
    s1, s2, _s3, _p1 = _setup_tenant(db)
    pref = homecare_notifications.prefs(db, s2)
    assert pref["mcs_posts"] is True
    assert pref["browser_notify"] is False

    updated = homecare_notifications.update_prefs(
        db,
        {"messages": False, "browser_notify": True, "quiet_start": "22:00", "quiet_end": "08:00"},
        actor=s2,
    )
    assert updated["messages"] is False
    assert updated["browser_notify"] is True

    # Overnight quiet window (22:00..08:00 JST)
    t_night = datetime(2026, 12, 16, 23, 30, tzinfo=SITE_TIME).timestamp()
    t_morning = datetime(2026, 12, 17, 7, 15, tzinfo=SITE_TIME).timestamp()
    t_day = datetime(2026, 12, 17, 10, 0, tzinfo=SITE_TIME).timestamp()
    assert homecare_notifications.in_quiet_hours(updated, now=t_night) is True
    assert homecare_notifications.in_quiet_hours(updated, now=t_morning) is True
    assert homecare_notifications.in_quiet_hours(updated, now=t_day) is False

    # Disabled category is not emitted for s2, while s1 still receives it
    with homecare_store.transaction(db):
        homecare_notifications.emit_tx(
            db,
            recipients=[s1, s2],
            category="message",
            title="全体連絡テスト",
            entity_type="tenant_message",
            entity_id=1,
            dedupe_key="test:pref:1",
        )
    assert homecare_notifications.unread_counts(db, actor=s1)["total"] == 1
    assert homecare_notifications.unread_counts(db, actor=s2)["total"] == 0

    # Partial quiet window rejected
    with pytest.raises(homecare_records.InvalidFields):
        homecare_notifications.update_prefs(db, {"quiet_start": "22:00", "quiet_end": ""}, actor=s2)


def test_mcs_sync_baselines_without_flooding_then_notifies_new_posts(db):
    s1, s2, s3, p1 = _setup_tenant(db)
    homecare_links.link(db, p1, 101, actor=s1)
    # Assign s2 to p1's care team and set mcs_mine_only=True for s2 and s3
    homecare_team.assign(db, p1, s2, "pharmacy.primary_pharmacist", actor=s1, registry=REGISTRY)
    homecare_notifications.update_prefs(db, {"mcs_mine_only": True}, actor=s2)
    homecare_notifications.update_prefs(db, {"mcs_mine_only": True}, actor=s3)
    # Map s1 as the MCS sender "9001" so s1's own MCS post does not notify s1
    homecare_identities.create(db, s1, "mcs_sender", "9001", actor=s1)

    # First run records baseline max_message_id=100 without emitting notifications
    assert homecare_notifications.sync_mcs_posts(
        db, [], generation_id="gen-1", max_message_id=100) == 0
    assert homecare_notifications.unread_counts(db, actor=s1)["total"] == 0

    # Second run delivers new normal post (101) from s1 (9001) and urgent post (102) on another room (202)
    events = [
        {"message_id": 101, "project_id": 101, "sender_id": "9001", "sender_name": "合成管理者A",
         "patient_name": "合成患者1", "body_preview": "合成の新着投稿", "body_missing": False, "urgent": False},
        {"message_id": 102, "project_id": 202, "sender_id": "9999", "sender_name": "合成医師",
         "patient_name": "合成患者2", "body_preview": "", "body_missing": True, "urgent": True},
    ]
    created = homecare_notifications.sync_mcs_posts(
        db, events, generation_id="gen-2", max_message_id=102)
    assert created > 0

    # s1: skipped own post 101, received urgent 102 (with missing body notice)
    s1_items = homecare_notifications.listing(db, actor=s1)["items"]
    assert [i["mcs_message_id"] for i in s1_items] == [102]
    assert "本文未取得" in s1_items[0]["summary"]

    # s2: cares for p1 (room 101) -> receives 101 and urgent 102
    s2_items = homecare_notifications.listing(db, actor=s2)["items"]
    assert sorted(i["mcs_message_id"] for i in s2_items) == [101, 102]

    # s3: mcs_mine_only=True and not on p1's team -> skips normal 101, still receives urgent 102
    s3_items = homecare_notifications.listing(db, actor=s3)["items"]
    assert [i["mcs_message_id"] for i in s3_items] == [102]

    # Idempotent re-run emits nothing
    assert homecare_notifications.sync_mcs_posts(
        db, events, generation_id="gen-2", max_message_id=102) == 0


def test_tenant_messages_channels_mentions_threads_acks_and_privacy(db):
    s1, s2, s3, p1 = _setup_tenant(db)

    # 1. General message mentioning s2
    msg = homecare_messages.create(
        db,
        {"channel": "general", "title": "申し送り", "body": "合成の全体連絡です",
         "priority": "important", "pinned": True, "mentions": [s2]},
        actor=s1,
    )
    assert msg["pinned"] is True
    assert [m["staff_id"] for m in msg["mentions"]] == [s2]

    # s2 got a 'mention' notification, s3 got a 'message' notification, s1 got none
    assert homecare_notifications.listing(db, actor=s2)["items"][0]["category"] == "mention"
    assert homecare_notifications.listing(db, actor=s3)["items"][0]["category"] == "message"
    assert homecare_notifications.unread_counts(db, actor=s1)["total"] == 0

    # 2. Thread reply by s2 notifies s1
    reply = homecare_messages.create(
        db, {"parent_id": msg["message_id"], "body": "了解しました"}, actor=s2)
    assert reply["parent_id"] == msg["message_id"]
    assert homecare_notifications.unread_counts(db, actor=s1)["total"] == 1

    # Nested reply (reply to reply) is rejected
    with pytest.raises(homecare_records.InvalidFields):
        homecare_messages.create(db, {"parent_id": reply["message_id"], "body": "2段目"}, actor=s1)

    # 3. Direct message from s1 to s2 is invisible to s3
    dm = homecare_messages.create(
        db, {"channel": "direct", "body": "個別相談です", "mentions": [s2]}, actor=s1)
    assert any(m["message_id"] == dm["message_id"] for m in homecare_messages.listing(db, actor=s2)["items"])
    assert all(m["message_id"] != dm["message_id"] for m in homecare_messages.listing(db, actor=s3)["items"])
    with pytest.raises(ValueError, match="not_found"):
        homecare_messages.detail(db, dm["message_id"], actor=s3)

    # 4. Explicit ack marks message notification read for actor
    homecare_messages.ack(db, msg["message_id"], actor=s2, note="確認済")
    detailed = homecare_messages.detail(db, msg["message_id"], actor=s2)
    assert detailed["acked_by_me"] is True
    assert detailed["ack_count"] == 1

    # 5. Pin optimistic locking & archive permission
    with pytest.raises(homecare_store.Conflict):
        homecare_messages.pin(db, msg["message_id"], False, actor=s1, version=99)
    pinned = homecare_messages.pin(db, msg["message_id"], False, actor=s1, version=msg["version"])
    assert pinned["pinned"] is False

    # Non-author non-admin cannot archive s1's message
    with pytest.raises(ValueError, match="admin_required"):
        homecare_messages.archive(db, msg["message_id"], actor=s2, version=pinned["version"])
    homecare_messages.archive(db, msg["message_id"], actor=s1, version=pinned["version"])
    assert all(m["message_id"] != msg["message_id"] for m in homecare_messages.listing(db, actor=s1)["items"])

    # Patient channel requires patient_id or project_id
    with pytest.raises(homecare_records.InvalidFields):
        homecare_messages.create(db, {"channel": "patient", "body": "紐付けなし"}, actor=s1)
    pmsg = homecare_messages.create(
        db, {"channel": "patient", "patient_id": p1, "body": "合成患者へのメモ"}, actor=s1)
    assert pmsg["patient_id"] == p1


def test_task_assignment_lifecycle_overdue_and_handover(db):
    s1, s2, s3, p1 = _setup_tenant(db)

    # Create task assigned to s2 with past due date
    task = homecare_tasks.create(
        db,
        {"title": "合成タスクA", "detail": "確認手順あり", "priority": "high",
         "assignee_staff_id": s2, "patient_id": p1, "due_date": "2026-12-01"},
        actor=s1,
    )
    assert task["status"] == "open"
    assert task["assignee_staff_id"] == s2
    assert homecare_notifications.listing(db, actor=s2)["items"][0]["category"] == "task_assigned"

    # Overdue sync emits once per day for assignee and creator
    assert homecare_notifications.sync_overdue_tasks(db, today="2026-12-16") == 2
    assert homecare_notifications.sync_overdue_tasks(db, today="2026-12-16") == 0

    # Comment notifies stakeholders
    comment = homecare_tasks.comment(db, task["task_id"], "合成の進捗メモ", actor=s2)
    assert comment["body"] == "合成の進捗メモ"
    assert any(n["category"] == "task_updated" for n in homecare_notifications.listing(db, actor=s1)["items"])

    # Reassign to s3 -> notifies s3
    reassigned = homecare_tasks.update(
        db, task["task_id"], {"assignee_staff_id": s3, "status": "in_progress", "version": task["version"]},
        actor=s2,
    )
    assert reassigned["assignee_staff_id"] == s3
    assert any(n["category"] == "task_assigned" for n in homecare_notifications.listing(db, actor=s3)["items"])

    # Stale version raises Conflict
    with pytest.raises(homecare_store.Conflict):
        homecare_tasks.update(db, task["task_id"], {"status": "done", "version": task["version"]}, actor=s3)

    # Complete task -> notifies creator s1
    done = homecare_tasks.update(
        db, task["task_id"], {"status": "done", "completion_note": "対応完了", "version": reassigned["version"]},
        actor=s3,
    )
    assert done["status"] == "done"
    assert done["completed_by"] == s3
    assert any(n["category"] == "task_completed" for n in homecare_notifications.listing(db, actor=s1)["items"])

    # Handover summary aggregates unacked messages, open tasks, and recent MCS
    homecare_messages.create(
        db, {"channel": "general", "title": "夜勤引き継ぎ", "body": "確認事項あり", "priority": "important"},
        actor=s1,
    )
    homecare_tasks.create(
        db, {"title": "本日締切タスク", "priority": "urgent", "due_date": "2026-12-16"}, actor=s1)
    summary = homecare_notifications.handover_summary(db, actor=s2, today="2026-12-16", hours=24)
    assert summary["counts"]["unacked_messages"] >= 1
    assert summary["counts"]["due_today_tasks"] == 1
    assert summary["counts"]["open_tasks"] == 1


def test_homecare_api_routes_and_audit_subject(db):
    s1, s2, _s3, p1 = _setup_tenant(db)

    created = homecare_api.write(
        db, "task.create",
        {"actor": s1, "values": {"title": "API経由タスク", "assignee_staff_id": s2, "patient_id": p1, "project_id": 101}},
        registry=REGISTRY, allowed=frozenset({101}), mcs_patients=lambda: [],
    )
    tid = created["record"]["task_id"]

    tasks = homecare_api.read(
        db, "tasks", {"actor": str(s2), "view": "mine", "status": "active"},
        registry=REGISTRY, mcs_patients=lambda: [],
    )
    assert [t["task_id"] for t in tasks["items"]] == [tid]

    # Poll without new items does not create spurious MCS audit subject
    poll = homecare_api.read(
        db, "notifications.poll", {"actor": str(s2), "after_id": "999999"},
        registry=REGISTRY, mcs_patients=lambda: [],
    )
    assert hc.mcs_subject("GET", "notifications.poll", "", None, poll) is None

    # Listing with project_id reports MCS audit subject
    notifs = homecare_api.read(
        db, "notifications", {"actor": str(s2)},
        registry=REGISTRY, mcs_patients=lambda: [],
    )
    assert hc.mcs_subject("GET", "notifications", "", None, notifs) == (None, [101])

    # Mark all read via API
    res = homecare_api.write(
        db, "notification.read-all", {"actor": s2},
        registry=REGISTRY, allowed=frozenset({101}), mcs_patients=lambda: [],
    )
    assert res["updated"] >= 1
    assert homecare_notifications.unread_counts(db, actor=s2)["total"] == 0
    assert time.time() > 0
