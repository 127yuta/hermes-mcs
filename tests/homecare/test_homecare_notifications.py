"""Synthetic-only tests for local tenant notifications, chat-inspired collaboration features, and review fixes."""
from __future__ import annotations

from datetime import datetime
import json
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_duties
import homecare_identities
import homecare_links
import homecare_messages
import homecare_notifications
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
    bm = homecare_notifications.toggle_bookmark(db, "notification", nid, actor=s2)
    assert bm["bookmarked"] is True
    bm_list = homecare_notifications.listing(db, actor=s2, bookmarked_only=True, now=after_due)
    assert [i["notification_id"] for i in bm_list["items"]] == [nid]
    assert homecare_notifications.toggle_bookmark(db, "notification", nid, actor=s2)["bookmarked"] is False

    homecare_notifications.mark_read(db, [nid], actor=s2)
    assert homecare_notifications.listing(db, actor=s2, unread_only=True, now=after_due)["unread_total"] == 0

    homecare_notifications.dismiss(db, nid, actor=s2)
    assert homecare_notifications.listing(db, actor=s2, now=after_due)["items"] == []


def test_notification_prefs_quiet_hours_and_duty_override(db):
    s1, s2, s3, p1 = _setup_tenant(db)
    p2 = patient(db, "合成患者2_未割当", actor=s1)
    homecare_links.link(db, p1, 101, actor=s1)
    homecare_links.link(db, p2, 102, actor=s1)
    # Assign s1 to p1 so p1 has an explicit care team (not s2/s3), while p2 has no care_team (office default)
    homecare_team.assign(db, p1, s1, "pharmacy.primary_pharmacist", actor=s1, registry=REGISTRY)

    # Register s3 on duty 20:00..08:00 JST
    homecare_duties.create(db, s3, 20 * 60, 8 * 60, actor=s1)

    for sid in (s2, s3):
        homecare_notifications.update_prefs(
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
    assert promoted == 2  # both s1 and s2 receive late urgent promotion
    s2_urgents = homecare_notifications.listing(db, actor=s2, category="mcs_urgent")["items"]
    assert len(s2_urgents) == 1
    assert "後追い検出" in s2_urgents[0]["title"]


def test_messages_text_mentions_reactions_editing_resolution_and_scope(db):
    s1, s2, s3, p1 = _setup_tenant(db)
    homecare_links.link(db, p1, 101, actor=s1)
    # Put s3 on duty all day (00:00..23:59) to verify @当番 text mention
    homecare_duties.create(db, s3, 0, 1439, actor=s1)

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
    toggled = homecare_tasks.toggle_check(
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


def test_homecare_api_routes_and_audit_subject(db):
    s1, s2, _s3, p1 = _setup_tenant(db)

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
