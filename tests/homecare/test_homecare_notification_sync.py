"""Synthetic-only tests for turning MCS posts, urgent alerts and system alerts into care-board notifications."""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_identities
import homecare_links
import homecare_notifications
import homecare_store
import homecare_tasks
import local_chat_homecare as hc
from homecare_notification_testkit import REGISTRY, _saved, _setup_tenant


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


def test_mcs_delivery_checks_only_new_recipients_across_posts_and_late_urgents(db):
    sender, normal, urgent, _ = _setup_tenant(db)
    homecare_identities.create(db, sender, "mcs_sender", "77", actor=sender)
    _saved(homecare_notifications.update_prefs_tx, db, {"mcs_urgent": False}, actor=normal)
    _saved(homecare_notifications.update_prefs_tx, db, {"mcs_posts": False}, actor=urgent)
    homecare_notifications.sync_mcs_posts(db, [], generation_id="baseline", max_message_id=10, now=100)
    events = [
        {"project_id": 101, "message_id": 11, "sender_id": "77"},
        {"project_id": 101, "message_id": 12, "sender_id": "77"},
        {"project_id": 101, "message_id": 13},
        {"project_id": 101, "message_id": 14, "urgent": True},
    ]
    late = {"project_id": 101, "message_id": 8, "first_seen_at": 150, "item_id": "late"}
    reads = []

    def trace(sql):
        if db.in_transaction and sql.startswith("SELECT"):
            reads.append(sql)

    db.set_trace_callback(trace)
    try:
        count = homecare_notifications.sync_mcs_posts(
            db, events, generation_id="page", max_message_id=14, urgent_followups=[late], now=200)
    finally:
        db.set_trace_callback(None)

    # The sender first becomes eligible on post 13. Only that ID needs another lookup.
    for table in ("staff_notification_prefs", "staff"):
        checks = [sql for sql in reads if f"FROM {table} " in sql]
        assert len(checks) == 2
        assert f"IN ({sender})" in checks[1]
    assert count == 8
    rows = db.execute("SELECT mcs_message_id, recipient_staff_id FROM staff_notifications ORDER BY notification_id")
    assert [tuple(row) for row in rows] == [
        (11, normal), (12, normal), (13, sender), (13, normal),
        (14, sender), (14, urgent), (8, sender), (8, urgent),
    ]
    # Urgent markers track candidates, even when that category is muted.
    markers = dict(db.execute("SELECT key, value FROM notification_sync_state WHERE key LIKE 'mcs_urgent_sent:%'"))
    assert markers == {f"mcs_urgent_sent:101:{mid}:{sid}": "1" for mid in (14, 8) for sid in (sender, normal, urgent)}


def test_mcs_delivery_rechecks_after_selection_without_changing_later_candidates(db, tmp_path):
    enabled, muted, retired, _ = _setup_tenant(db)
    _saved(homecare_notifications.update_prefs_tx, db, {"mcs_posts": False}, actor=enabled)
    homecare_notifications.sync_mcs_posts(db, [], generation_id="baseline", max_message_id=0, now=100)

    def edit_before_lock(sql):
        if sql == "BEGIN IMMEDIATE":
            with homecare_store.transaction(writer):
                homecare_notifications.update_prefs_tx(writer, {"mcs_posts": True, "mcs_mine_only": True}, actor=enabled)
                homecare_notifications.update_prefs_tx(writer, {"mcs_posts": False}, actor=muted)
                writer.execute("UPDATE staff SET active=0 WHERE staff_id=?", (retired,))

    with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as writer:
        db.set_trace_callback(edit_before_lock)
        try:
            count = homecare_notifications.sync_mcs_posts(
                db, [{"project_id": 101, "message_id": mid} for mid in (1, 2)],
                generation_id="page", max_message_id=2, now=200)
        finally:
            db.set_trace_callback(None)
    assert count == 2
    rows = db.execute("SELECT mcs_message_id, recipient_staff_id FROM staff_notifications ORDER BY notification_id")
    assert [tuple(row) for row in rows] == [(1, enabled), (2, enabled)]
    # The changed mine-only filter applies at the next selection, not halfway through this page.
    assert homecare_notifications.sync_mcs_posts(
        db, [{"project_id": 101, "message_id": 3}], generation_id="next", max_message_id=3, now=300) == 0


def test_mcs_delivery_checks_expire_between_syncs_in_one_outer_transaction(db):
    first, second, third, _ = _setup_tenant(db)
    homecare_notifications.sync_mcs_posts(db, [], generation_id="baseline", max_message_id=0, now=100)

    def page(mid):
        emitted = homecare_notifications.sync_mcs_posts(
            db, [{"project_id": 101, "message_id": mid}], generation_id=str(mid), max_message_id=mid, now=100 + mid)
        rows = db.execute("SELECT recipient_staff_id FROM staff_notifications WHERE mcs_message_id=? "
                          "ORDER BY notification_id", (mid,))
        recipients = [row[0] for row in rows]
        assert len(recipients) == emitted
        return recipients

    with homecare_store.transaction(db):
        assert page(1) == [first, second, third]
        db.execute("SAVEPOINT settings")
        homecare_notifications.update_prefs_tx(db, {"mcs_posts": False}, actor=second)
        db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (third,))
        assert page(2) == [first]
        db.execute("ROLLBACK TO settings")
        db.execute("RELEASE settings")
        assert page(2) == [first, second, third]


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


def test_quiet_history_only_reads_sync_state_and_writes_each_room_once(db):
    _setup_tenant(db)
    homecare_notifications.sync_mcs_posts(
        db, [], generation_id="baseline", max_message_id=100, project_baselines={101: (10, 90)}, now=100)
    history = [
        {"project_id": 101, "message_id": 98, "first_seen": 11, "quiet": True},
        {"project_id": 202, "message_id": 101, "first_seen": 20, "quiet": True},
        {"project_id": 202, "message_id": 102, "first_seen": 20, "quiet": True},
    ]
    reads = set()

    def record_reads(action, table, *_):
        if action == sqlite3.SQLITE_READ:
            reads.add(table)
        return sqlite3.SQLITE_OK

    before = db.total_changes
    db.set_authorizer(record_reads)
    try:
        emitted = homecare_notifications.sync_mcs_posts(
            db, history, generation_id="import", max_message_id=102, more_pending=True,
            project_baselines={202: (0, 100), 303: (0, 100)}, now=200)
    finally:
        db.set_authorizer(None)
    assert emitted == 0
    assert reads == {"notification_sync_state"}
    assert db.total_changes - before == 3  # One tracked room, one new room, one not yet reached.
    assert homecare_notifications.project_sync_cursors(db) == {101: (11, 98), 202: (20, 102), 303: (0, 100)}
    state = dict(db.execute("SELECT key, value FROM notification_sync_state"))
    assert state["mcs_last_message_id"] == "100" and state["mcs_last_generation"] == "baseline"


def test_quiet_history_and_late_urgent_retry_together_after_failed_commit(db):
    sender, reader, muted, _ = _setup_tenant(db)
    homecare_identities.create(db, sender, "mcs_sender", "77", actor=sender)
    _saved(homecare_notifications.update_prefs_tx, db, {"mcs_urgent": False}, actor=muted)
    homecare_notifications.sync_mcs_posts(db, [], generation_id="baseline", max_message_id=100, now=100)
    initial = list(db.execute("SELECT * FROM notification_sync_state ORDER BY key"))

    def sync():
        return homecare_notifications.sync_mcs_posts(
            db, [{"project_id": 202, "message_id": 103, "first_seen": 122, "quiet": True}],
            generation_id="import", max_message_id=103, project_baselines={202: (0, 100)},
            urgent_followups=[{"project_id": 101, "message_id": 55, "sender_id": "77",
                               "first_seen_at": 190, "item_id": "urgent"}], now=200)

    def deny_commit(action, arg, *_):
        if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError) as exc:
            sync()
        assert exc.value.sqlite_errorcode == sqlite3.SQLITE_AUTH
    finally:
        db.set_authorizer(None)
    assert not db.in_transaction
    assert list(db.execute("SELECT * FROM notification_sync_state ORDER BY key")) == initial
    assert db.execute("SELECT count(*) FROM staff_notifications").fetchone()[0] == 0
    assert sync() == 1
    assert sync() == 0
    assert homecare_notifications.project_sync_cursors(db) == {202: (122, 103)}
    assert homecare_notifications.urgent_sync_cursor(db) == (190, "urgent")
    rows = db.execute("SELECT recipient_staff_id, category, mcs_message_id FROM staff_notifications")
    assert [tuple(row) for row in rows] == [(reader, "mcs_urgent", 55)]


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


@pytest.mark.parametrize("reason", ["http_402", "semantic_jev_payment_required", "semantic_jev_budget_exceeded"])
def test_system_alerts_deliver_only_to_admins_and_dedupe(db, tmp_path, reason):
    import local_chat_notifications

    s1, s2, _s3, _p1 = _setup_tenant(db)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "health.json").write_text(json.dumps({
        "run_status": "session_expired",
        "state_reasons": ["session_expired", "run_failed", reason],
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
    jev, = [item for item in admin_items if item["dedupe_key"].startswith("sysalert:jev_budget_or_402:")]
    if reason == "semantic_jev_payment_required":
        assert "契約と残高" in jev["title"]
        assert "未処理分は後で解析" in jev["summary"]
        assert "処理済みの投稿で省略した外部確認は復旧後もそのまま" in jev["summary"]
    else:
        assert "予算上限または" in jev["summary"]


@pytest.mark.parametrize(("health", "expected"), [
    ({"state_reasons": ["cloud_llm_payment_required", "cloud_llm_provider_payment_required"]}, False),
    ({"state_reasons": ["semantic_jev_auth_error", "other_4021", "jev_budget_available", {}, None]}, False),
    ({"state_reasons": "semantic_jev_payment_required"}, False),
    ({"state_reasons": ["jev_budget_exceeded"]}, True),
    ({"jev": {"state": "budget_exhausted"}}, True),
    ({"cloud": {"http_402": True}}, True),
    ({"cloud_circuit": {"last_error": "http_402"}}, True),
    ({"jev": {"status": "HTTP 402"}}, True),
    ({"jev": {"budget_exhausted": True}}, True),
    ({"cloud": {"status": "budget_available", "code": "other_4021", "http_402": 1}}, False),
])
def test_jev_system_alert_uses_fixed_reasons_and_legacy_records(health, expected):
    import local_chat_notifications

    assert local_chat_notifications._has_jev_budget_or_402(health) is expected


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


@pytest.mark.parametrize("category,pref,emit,key,title,note,severity", [
    ("mcs_urgent", "mcs_urgent", homecare_notifications.emit_urgent_repeat_tx,
     "mcs_urgent_repeat:101:77:1", "【緊急MCS・再通知】合成", homecare_notifications.URGENT_REPEAT_NOTE, "urgent"),
    ("mcs_post", "mcs_posts", homecare_notifications.emit_request_repeat_tx,
     "mcs_request_repeat:101:77:1", "【MCS依頼・再通知】合成", homecare_notifications.REQUEST_REPEAT_NOTE, "important"),
])
def test_repeat_supersedes_only_delivered_rows_in_the_same_transaction(db, category, pref, emit, key, title, note, severity):
    reader, muted, _, patient = _setup_tenant(db)
    original = dict(recipients=[reader, muted], category=category, title="【MCS】合成",
                    summary=note + "本文", entity_type="mcs_message", entity_id=77, patient_id=patient,
                    project_id=101, mcs_message_id=77, dedupe_key="mcs:101:77", created_at=100)
    _saved(homecare_notifications.emit_tx, db, **original)
    _saved(homecare_notifications.update_prefs_tx, db, {pref: False}, actor=muted)
    post = dict(original, message_id=77)

    def inbox():
        return [tuple(row) for row in db.execute(
            "SELECT recipient_staff_id, dedupe_key, dismissed_at, read_at FROM staff_notifications "
            "ORDER BY notification_id")]

    before = inbox()
    with pytest.raises(RuntimeError, match="outside transaction"):
        emit(db, post, 1, now=200)
    with pytest.raises(RuntimeError, match="undo"):
        with homecare_store.transaction(db):
            assert len(emit(db, post, 1, now=200)) == 1
            raise RuntimeError("undo")
    assert inbox() == before
    created, = _saved(emit, db, post, 1, now=200)
    assert _saved(emit, db, post, 1, now=201) == []
    assert inbox() == [(reader, "mcs:101:77", 200, None), (muted, "mcs:101:77", None, None),
                       (reader, key, None, None)]
    row = db.execute("SELECT title, summary, severity FROM staff_notifications WHERE notification_id=?", (created,))
    assert tuple(row.fetchone()) == (title, note + "本文", severity)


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


@pytest.mark.parametrize("wait,second_hour,expected", [(4, 5, 1), (25, 48, 1), (25, 50, 0)])
def test_request_repeats_keep_the_original_clock_after_hiding_the_first_notice(
        db, monkeypatch, wait, second_hour, expected):
    import local_chat_notifications
    import mcs_view
    import notify_urgent

    _, sid, _, _ = _setup_tenant(db)
    start = 1_800_000_000
    _saved(homecare_notifications.emit_tx, db, recipients=[sid], category="mcs_post", severity="normal",
           title="合成の依頼", entity_type="mcs_message", entity_id=77, project_id=101, mcs_message_id=77,
           dedupe_key="mcs:101:77", created_at=start)
    policy = {"mode": "on", "room_cooldown_min": 1}
    if wait != 4:
        policy["request_after_min"] = wait * 60
    # Stub only snapshot evidence. The board, timing, quota and delivery writes are real.
    current = {"kind": "extract_llm", "urgency": "routine", "ours": True}
    monkeypatch.setattr(mcs_view, "View", lambda snapshot: SimpleNamespace(db=None, close=lambda: None))
    monkeypatch.setattr(notify_urgent, "_current", lambda db, mid: current)
    monkeypatch.setattr(notify_urgent, "_own_office_request", lambda db, cfg, row: row["ours"])
    monkeypatch.setattr(notify_urgent, "_engagement", lambda *args: None)

    def tick(now):
        return local_chat_notifications.renotify_urgent(db, None, {"urgency_escalation": policy}, now=now)

    first = start + wait * 3600
    assert tick(first - 1) == 0
    assert tick(first) == 1
    original = db.execute(
        "SELECT dismissed_at, read_at FROM staff_notifications WHERE dedupe_key='mcs:101:77'").fetchone()
    assert tuple(original) == (first, None)
    assert tick(first + 3599) == 0
    second = start + second_hour * 3600
    state = homecare_notifications.request_repeat_state(db, now=second)
    assert state["rounds"] == [{"post": (101, 77), "round": 1, "at": first}]
    if expected:
        assert state["posts"][101, 77]["first_at"] == start
        current["ours"] = False  # A revised post no longer asking us must not be repeated.
        assert tick(second) == 0
        current["ours"] = True
    else:
        assert not state["posts"]
    assert tick(second) == expected
    assert tick(second + 3600) == 0


def test_request_repeat_cannot_borrow_another_recipients_recent_original(db):
    old, recent, read, _ = _setup_tenant(db)
    now = 1_800_000_000
    since = now - 48 * 3600
    notice = dict(category="mcs_post", severity="normal", title="合成の依頼", entity_type="mcs_message",
                  entity_id=77, project_id=101, mcs_message_id=77)
    with homecare_store.transaction(db):
        homecare_notifications.emit_tx(db, **notice, recipients=[old], dedupe_key="mcs:101:77", created_at=since - 1)
        homecare_notifications.emit_tx(db, **notice, recipients=[recent, read], dedupe_key="mcs:101:77", created_at=since)
        db.execute("UPDATE staff_notifications SET dismissed_at=? WHERE dedupe_key='mcs:101:77'", (now - 90,))
        db.execute("UPDATE staff_notifications SET read_at=? WHERE recipient_staff_id=?", (now - 100, read))
        homecare_notifications.emit_tx(db, **notice, recipients=[old, recent, read],
                                       dedupe_key="mcs_request_repeat:101:77:1", created_at=now - 90)
    state = homecare_notifications.request_repeat_state(db, now=now)
    assert state["posts"][101, 77]["recipients"] == {recent}
    assert state["posts"][101, 77]["first_at"] == since
    assert homecare_notifications.request_repeat_state(db, now=now + 1)["posts"] == {}


@pytest.mark.parametrize("category,repeat_prefix,scan", [
    ("mcs_urgent", "mcs_urgent_repeat", homecare_notifications.urgent_repeat_state),
    ("mcs_post", "mcs_request_repeat", homecare_notifications.request_repeat_state),
])
def test_repeat_scan_matches_reads_by_room_message_and_recipient(db, category, repeat_prefix, scan):
    s1, s2, s3, patient = _setup_tenant(db)
    now = 1_800_000_000.0
    since = now - 48 * 3600

    def add(room, mid, sid, *, at=now - 60, repeat=None, read=None, hidden=None, snoozed=None):
        key = f"mcs:{room}:{mid}" if repeat is None else f"{repeat_prefix}:{room}:{mid}:{repeat}"
        title = "合成の原題" if repeat is None else "合成の再通知"
        db.execute(
            "INSERT INTO staff_notifications(recipient_staff_id,category,title,summary,os_title,entity_type,"
            "entity_id,patient_id,project_id,mcs_message_id,dedupe_key,created_at,read_at,dismissed_at,snoozed_until) "
            "VALUES(?,?,?,?,'合成','mcs_message',?,?,?,?,?,?,?,?,?)",
            (sid, category, title, title + "の要約", mid, patient, room, mid, key, at, read, hidden, snoozed))

    with homecare_store.transaction(db):
        add(102, 55, s1, at=since)
        add(102, 55, s2, at=since - 1)
        # s1 reads after the original, s2 before the listed repeat. Neither should be re-alerted.
        add(101, 55, s1, at=now - 120)
        add(101, 55, s2, read=0, hidden=now, snoozed=now + 1)
        add(101, 55, s3, repeat="invalid", read=now)
        add(101, 55, s3, snoozed=now)
        add(101, 55, s2, repeat=2, at=now - 20)
        add(101, 55, s1, repeat=2, at=now - 35, read=now)
        add(101, 56, s1)
        add(101, 56, s2, hidden=now)
        add(101, 56, s3, snoozed=now + 1)
        add(101, 57, s1)
        add(101, 57, s1, repeat=1, read=now)
        # Only an urgent alert delivered recently in this room can recover an older post.
        add(101, 58, s1, at=since - 1)
        add(102, 58, s1, at=since - 1)
        db.execute("INSERT INTO notification_sync_state(key,value,updated_at) VALUES(?,'1',?)",
                   (f"mcs_urgent_sent:101:58:{s1}", now - 90))

    queries = []
    db.set_trace_callback(queries.append)
    try:
        state = scan(db, now=now)
    finally:
        db.set_trace_callback(None)
    urgent = category == "mcs_urgent"
    assert len(queries) == (2 if urgent else 1)
    assert all(query.startswith("SELECT") for query in queries)
    posts = state["posts"]
    expected = [(102, 55), (101, 55), (101, 56)]
    if urgent:
        expected.append((101, 58))
        assert posts[101, 58]["first_at"] == now - 90
    assert list(posts) == expected
    assert posts[102, 55]["recipients"] == {s1}
    assert posts[101, 56]["recipients"] == {s1}
    assert posts[101, 55] == {
        "project_id": 101, "message_id": 55, "patient_id": patient, "recipients": {s3},
        "title": "合成の原題", "summary": "合成の原題の要約", "first_at": now - 120,
    }
    assert state["rounds"] == [
        {"post": (101, 55), "round": 2, "at": now - 35},
        {"post": (101, 57), "round": 1, "at": now - 60},
    ]
    assert scan(db, now=now + 48 * 3600) == {"posts": {}, "rounds": []}


def _archive_event_ledger(tmp_path, events):
    """A live ledger holding synthetic auto-archive event rows."""
    import ledger
    live = tmp_path / "data" / "ledger.db"
    live.parent.mkdir(exist_ok=True)
    store = ledger.Ledger(str(live))
    for event in events:
        store.artifact_add("frontier_auto_archive_v1", json.dumps(event, separators=(",", ":")),
                           project_id=event["project_id"])
    store.close()
    return live


def test_auto_archive_events_become_per_room_alerts_with_the_failure_guidance(db, tmp_path):
    """A room the collector auto-archived is announced once per archive event, with guidance
    that tells a removal (403) apart from the room's deletion (404) — and names nobody."""
    import local_chat_notifications

    s1, s2, _s3, _p1 = _setup_tenant(db)
    data_dir = tmp_path / "data"
    live = _archive_event_ledger(tmp_path, [
        {"project_id": 101, "at": 1_800_000_000.0, "reason": "forbidden"},
        {"project_id": 102, "at": 1_800_000_100.0, "reason": "http_error"},
        {"project_id": 103, "at": 1_800_000_200.0, "reason": None},
    ])
    server = SimpleNamespace(live_ledger=str(live), homecare=data_dir / "homecare.db",
                             status_path=data_dir / "local_chat_status.json")
    alerts = local_chat_notifications.collect_system_alerts(server)
    mine = [alert for alert in alerts if alert["code"] == "frontier_auto_archived"]
    assert len(mine) == 3
    by_key = {alert["dedupe_key"]: alert for alert in mine}
    assert by_key["sysalert:frontier_auto_archived:101:1800000000.0"]["summary"].find("再招待") >= 0
    assert by_key["sysalert:frontier_auto_archived:102:1800000100.0"]["summary"].find("再作成") >= 0
    assert by_key["sysalert:frontier_auto_archived:103:1800000200.0"]["summary"].find("参加状況") >= 0
    for alert in mine:
        assert "合成" not in json.dumps(alert, ensure_ascii=False)
    now = 1_800_001_000.0
    assert local_chat_notifications.sync_system_alerts(db, server, now=now) == 3
    # a poll re-reading the same rows announces nothing again; only admins are told
    assert local_chat_notifications.sync_system_alerts(db, server, now=now + 60) == 0
    assert len(homecare_notifications.listing(db, actor=s1, category="system_alert")["items"]) == 3
    assert homecare_notifications.listing(db, actor=s2, category="system_alert")["items"] == []


@pytest.mark.parametrize("action", ["read", "dismiss"])
def test_pruned_archive_alert_stays_delivered_only_to_its_recipient(db, tmp_path, action):
    """An old event is still new to a promoted admin, and a later archive is new to both."""
    import local_chat_notifications

    admin, promoted, _, _ = _setup_tenant(db)
    live = _archive_event_ledger(tmp_path, [{"project_id": 101, "at": 1_800_000_000.0}])
    server = SimpleNamespace(live_ledger=str(live), homecare=live.parent / "homecare.db")
    sync = local_chat_notifications.sync_system_alerts
    assert sync(db, server) == 1
    nid = db.execute("SELECT notification_id FROM staff_notifications WHERE category='system_alert'").fetchone()[0]
    if action == "read":
        at = homecare_notifications.mark_read(db, [nid], actor=admin)["read_at"]
    else:
        at = homecare_notifications.dismiss(db, nid, actor=admin)["dismissed_at"]
    cutoff = at + homecare_notifications.RETENTION_SECONDS
    assert homecare_notifications.prune_notifications(db, now=cutoff)["deleted_notifications"] == 0
    assert homecare_notifications.prune_notifications(db, now=cutoff + 1)["deleted_notifications"] == 1
    assert sync(db, server, now=cutoff + 2) == 0
    with homecare_store.transaction(db):
        db.execute("UPDATE staff SET admin=1 WHERE staff_id=?", (promoted,))
    assert sync(db, server, now=cutoff + 3) == 1
    assert [r[0] for r in db.execute(
        "SELECT recipient_staff_id FROM staff_notifications WHERE category='system_alert'")] == [promoted]
    _archive_event_ledger(tmp_path, [{"project_id": 101, "at": cutoff + 4}])
    assert sync(db, server, now=cutoff + 5) == 2
    assert sync(db, server, now=cutoff + 6) == 0


def test_a_restored_room_archived_again_is_announced_again(db, tmp_path):
    """The dedupe key carries the event's tick time, so a second archive cycle of the same
    room is a new alert, while malformed rows are skipped without breaking the rest."""
    import local_chat_notifications

    _setup_tenant(db)
    data_dir = tmp_path / "data"
    live = _archive_event_ledger(tmp_path, [
        {"project_id": 101, "at": 1_800_000_000.0, "reason": "forbidden"},
        {"project_id": 101, "at": 1_800_100_000.0, "reason": "forbidden"},
        {"project_id": "bad", "at": 1_800_100_100.0, "reason": "forbidden"},
    ])
    server = SimpleNamespace(live_ledger=str(live), homecare=data_dir / "homecare.db",
                             status_path=data_dir / "local_chat_status.json")
    now = 1_800_200_000.0
    assert local_chat_notifications.sync_system_alerts(db, server, now=now) == 2
    keys = sorted(row["dedupe_key"] for row in db.execute(
        "SELECT dedupe_key FROM staff_notifications WHERE category='system_alert'"))
    assert keys == ["sysalert:frontier_auto_archived:101:1800000000.0",
                    "sysalert:frontier_auto_archived:101:1800100000.0"]


def test_no_archive_alerts_before_or_without_the_live_ledger(db, tmp_path):
    import local_chat_notifications

    _setup_tenant(db)
    data_dir = tmp_path / "data"
    server = SimpleNamespace(live_ledger=None, homecare=data_dir / "homecare.db",
                             status_path=data_dir / "local_chat_status.json")
    assert local_chat_notifications.collect_system_alerts(server) == []
