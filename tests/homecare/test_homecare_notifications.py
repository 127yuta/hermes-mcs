"""Synthetic-only tests for local tenant notifications, chat-inspired collaboration features, and review fixes."""
from __future__ import annotations

from datetime import datetime
import json
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_duties
import homecare_links
import homecare_messages
import homecare_notifications
import homecare_records
import homecare_store
import homecare_tasks
import homecare_team
from homecare_visits import SITE_TIME
import local_chat_homecare as hc
from homecare_notification_testkit import REGISTRY, _saved, _setup_tenant, _sqlite_work, patient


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


def test_positive_record_ids_stay_in_sqlite_range_and_keep_query_conversion():
    maximum = 2**63 - 1
    assert homecare_records.record_id(str(maximum)) == maximum
    assert homecare_records.record_id("001") == 1
    for value in (True, 0, 2**63, str(2**63), "００１", "0１", "²", "9" * 6000):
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
    for header in ("*", f'W/{etag}', f'"old", W/{etag}'):
        assert call_poll(f"actor={s2}&after_id=0", if_none_match=header)["code"] == 304
    assert call_poll(f"actor={s2}&after_id=0", if_none_match='"old"')["code"] == 200

    # New message changes unread_total and latest_id -> 200 OK with updated ETag or new_items
    conn = homecare_store.connect(db_path, REGISTRY.modules)
    try:
        older = homecare_messages.create(conn, {"channel": "general", "body": "新着テスト"}, actor=s1)
    finally:
        conn.close()

    third = call_poll(f"actor={s2}&after_id=0", if_none_match=etag)
    assert third["code"] == 200
    assert json.loads(json.dumps(third["body"]))["unread_total"] == 1

    # An older, read notice disappears without advancing the cursor or changing unread counts.
    conn = homecare_store.connect(db_path, REGISTRY.modules)
    try:
        homecare_notifications.mark_read(conn, [third["body"]["latest_id"]], actor=s2)
        homecare_messages.create(conn, {"body": "合成の別通知"}, actor=s1)
        cursor = homecare_notifications.listing(conn, actor=s2)["latest_id"]
        query = f"actor={s2}&after_id={cursor}"
        before = call_poll(query)
        homecare_messages.archive(conn, older["message_id"], actor=s1, version=older["version"])
        after = call_poll(query, if_none_match=before["headers"]["ETag"])
        assert after["code"] == 200 and after["body"]["new_items"] == []
        assert before["body"]["unread_total"] == after["body"]["unread_total"] == 1
        assert after["body"]["latest_id"] == cursor
        assert after["body"]["dismissal_revision"] != before["body"]["dismissal_revision"]
        assert call_poll(query, if_none_match=after["headers"]["ETag"])["code"] == 304
    finally:
        conn.close()


def _notification_aggregates(db, read):
    statements = []
    db.set_trace_callback(statements.append)
    try:
        result = read()
    finally:
        db.set_trace_callback(None)
    aggregates = ["max" if "MAX(notification_id)" in sql else "count"
                  for sql in statements if "FROM staff_notifications " in sql
                  and ("MAX(notification_id)" in sql or "COUNT(*)" in sql)]
    return result, aggregates


def test_empty_notification_snapshot_skips_only_counts_not_dismissed_items(db):
    actor, *_ = _setup_tenant(db)

    def read(route="notifications", **params):
        return _notification_aggregates(db, lambda: homecare_api.read(
            db, route, {"actor": str(actor), **params}, registry=REGISTRY))

    nid, = _saved(homecare_notifications.emit_tx, db, recipients=[actor], category="mcs_urgent",
                  title="合成通知", entity_type="mcs_message", entity_id=1, dedupe_key="synthetic:1")
    filtered, queries = read(q="該当なし")
    assert not filtered["items"] and filtered["unread_total"] == 1
    assert queries == ["max", "count", "count", "count"]

    homecare_notifications.dismiss(db, nid, actor=actor)
    hidden, queries = read(dismissed="1")
    assert [row["notification_id"] for row in hidden["items"]] == [nid]
    assert hidden["latest_id"] == hidden["unread_total"] == 0 and queries == ["max"]
    poll, queries = read("notifications.poll")
    assert poll["dismissal_revision"] and not poll["new_items"] and queries == ["max"]

    # A zero INTEGER PRIMARY KEY still names a visible row. Only NULL proves absence.
    homecare_notifications.undismiss(db, nid, actor=actor)
    db.execute("UPDATE staff_notifications SET notification_id=0 WHERE notification_id=?", (nid,))
    visible, queries = read()
    assert visible["latest_id"] == 0 and visible["unread_total"] == 1
    assert queries == ["max", "count", "count", "count"]


def test_direct_notification_reads_keep_latest_id_last_even_in_a_borrowed_transaction(db):
    actor, *_ = _setup_tenant(db)

    def check():
        for read in (homecare_notifications.unread_counts, homecare_notifications.poll, homecare_notifications.listing):
            _, queries = _notification_aggregates(db, lambda read=read: read(db, actor=actor))
            assert queries == ["count", "count", "count", "max"]

    check()
    with homecare_store.read_snapshot(db):
        check()


def test_first_arrival_during_notification_snapshot_is_delivered_on_the_next_poll(db, tmp_path):
    actor, *_ = _setup_tenant(db)

    def poll():
        return homecare_api.read(db, "notifications.poll", {"actor": str(actor)}, registry=REGISTRY)

    inserted = []
    writer = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)

    def arrive(sql):
        if not inserted and "MAX(notification_id)" in sql:
            inserted.extend(_saved(homecare_notifications.emit_tx, writer, recipients=[actor], category="mcs_urgent",
                                   title="合成通知", entity_type="mcs_message", entity_id=1, dedupe_key="synthetic:1"))

    db.set_trace_callback(arrive)
    try:
        before = poll()
    finally:
        db.set_trace_callback(None)
        writer.close()
    assert len(inserted) == 1
    assert before["latest_id"] == before["unread_total"] == 0 and not before["new_items"]
    after = poll()
    assert after["latest_id"] == inserted[0] and after["unread_total"] == 1
    assert [row["notification_id"] for row in after["new_items"]] == inserted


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
    read_at = homecare_notifications.mark_read(db, [s3_id], actor=s3)["read_at"]

    homecare_messages.archive(db, msg["message_id"], actor=s1, version=msg["version"])
    # Both previews leave the inbox. Keep the read receipt and never mark s2 as read.
    assert homecare_notifications.listing(db, actor=s2)["items"] == []
    assert homecare_notifications.listing(db, actor=s3)["items"] == []
    assert dict(db.execute("SELECT recipient_staff_id, read_at FROM staff_notifications "
                           "WHERE dismissed_at IS NOT NULL")) == {s2: None, s3: read_at}
    assert db.execute("SELECT read_at FROM staff_notifications WHERE notification_id=?", (s3_id,)).fetchone()[0] == read_at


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


def test_read_reply_previews_leave_no_gaps_in_inbox_or_stale_bookmark_counts(db):
    me, author, other, _ = _setup_tenant(db)
    root = homecare_messages.create(db, {"body": "合成の親"}, actor=me)["message_id"]
    homecare_messages.create(db, {"parent_id": root, "body": "合成の残す返信"}, actor=author)
    kept = homecare_notifications.listing(db, actor=me)["latest_id"]
    reply = homecare_messages.create(db, {"parent_id": root, "body": "合成の取下対象"}, actor=author)
    edited = homecare_messages.update(db, reply["message_id"], {
        "version": reply["version"], "body": "@全員 合成の取下対象の追記"}, actor=author)
    inbox = homecare_notifications.listing(db, actor=me, query="取下対象")
    edit, original = [item["notification_id"] for item in inbox["items"]]
    homecare_notifications.mark_read(db, [edit, original], actor=me)
    _saved(homecare_notifications.toggle_bookmark_tx, db, "notification", edit, actor=me)
    assert homecare_notifications.listing(db, actor=me)["bookmarked_total"] == 1
    homecare_messages.archive(db, reply["message_id"], actor=author, version=edited["version"])
    assert db.execute("SELECT count(*) FROM staff_notifications WHERE notification_id IN (?,?) "
                      "AND dismissed_at IS NOT NULL", (edit, original)).fetchone()[0] == 2
    # Existing ledgers can still have undismissed read previews from older releases.
    db.execute("UPDATE staff_notifications SET dismissed_at=NULL WHERE notification_id IN (?,?)", (edit, original))

    page = homecare_notifications.listing(db, actor=me, limit=1)
    assert [item["notification_id"] for item in page["items"]] == [kept]
    assert page["latest_id"] == kept and page["next_before"] is None
    assert page["bookmarked_total"] == 0 and page["unread_total"] == 1
    assert not homecare_notifications.listing(db, actor=me, query="取下対象")["items"]
    assert not homecare_notifications.listing(db, actor=me, bookmarked_only=True)["items"]
    assert not homecare_notifications.poll(db, actor=me, after_id=kept)["new_items"]
    assert not homecare_notifications.listing(db, actor=other, dismissed_only=True)["items"]
    assert _saved(homecare_notifications.mark_unread_tx, db, [edit], actor=me)["updated"] == 0
    with pytest.raises(ValueError, match="not_found"):
        homecare_notifications.snooze(db, original, actor=me, minutes=5)
    assert db.execute("SELECT count(*) FROM staff_notifications WHERE notification_id IN (?,?) "
                      "AND read_at IS NOT NULL", (edit, original)).fetchone()[0] == 2
    homecare_messages.archive(db, root, actor=me, version=1)
    assert not homecare_notifications.listing(db, actor=me, dismissed_only=True)["items"]


def test_poll_rechecks_released_snoozes_in_its_own_snapshot(db):
    author, me, _, _ = _setup_tenant(db)
    root = homecare_messages.create(db, {"body": "合成の再通知"}, actor=author)
    nid = homecare_notifications.listing(db, actor=me)["latest_id"]
    homecare_notifications.snooze(db, nid, actor=me, minutes=1, now=100)
    due = homecare_notifications.release_due_snoozes(db, actor=me, now=161)

    def delivered():
        return homecare_notifications.poll(db, actor=me, now=161, after_id=nid, due_snoozes=due)["new_items"]

    assert [item["notification_id"] for item in delivered()] == [nid]
    homecare_messages.archive(db, root["message_id"], actor=author, version=root["version"])
    assert not delivered()


def test_former_direct_recipient_cannot_read_or_restore_hidden_previews(db):
    sender, retained, revoked, _ = _setup_tenant(db)
    root = homecare_messages.create(
        db, {"channel": "direct", "body": "@合成職員B @合成職員C 合成の個別連絡"}, actor=sender)
    nid = homecare_notifications.listing(db, actor=revoked)["latest_id"]
    homecare_messages.update(db, root["message_id"], {
        "body": "@合成職員B 共有先を更新", "version": root["version"]}, actor=sender)
    assert not homecare_notifications.listing(db, actor=revoked, dismissed_only=True)["items"]
    with pytest.raises(ValueError, match="not_found"):
        homecare_notifications.undismiss(db, nid, actor=revoked)
    assert homecare_notifications.listing(db, actor=retained)["items"]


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
