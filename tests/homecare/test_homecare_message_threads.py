"""Synthetic-only tests for tenant messages: mentions, reactions, replies, visibility, search and paging."""
from __future__ import annotations

import sqlite3

import pytest

import homecare_api
import homecare_duties
import homecare_links
import homecare_messages
import homecare_notifications
import homecare_records
import homecare_store
import homecare_tasks
import local_chat_homecare as hc
from homecare_notification_testkit import REGISTRY, _saved, _setup_tenant, _sqlite_work, patient, staff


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


@pytest.mark.parametrize("replies", [3, 30])
@pytest.mark.parametrize("analyzed", [False, True])
def test_reply_search_work_grows_with_the_messages_not_their_square(db, replies, analyzed):
    """Each root reads only its own replies, with or without planner statistics."""
    author, me, _other, _pid = _setup_tenant(db)

    def grow(threads):
        with homecare_store.transaction(db):
            for _ in range(threads):
                root = db.execute(
                    "INSERT INTO tenant_messages(channel, body, priority, author_staff_id, created_at, updated_at) "
                    "VALUES ('general', '合成連絡', 'important', ?, 1, 1)", (author,)).lastrowid
                db.executemany(
                    "INSERT INTO tenant_messages(channel, parent_id, body, author_staff_id, created_at, updated_at) "
                    "VALUES ('general', ?, '合成返信', ?, 1, 1)", ((root, author) for _ in range(replies)))
                # A few archived rows make the statistics favour the channel or whole-table read.
                db.executemany(
                    "INSERT INTO tenant_messages(channel, parent_id, body, author_staff_id, archived_at, archived_by, "
                    "created_at, updated_at) VALUES ('general', ?, '合成返信', ?, ?, ?, 1, 1)",
                    ((root, author, root + i, author) for i in range(1 + replies // 30)))
        if analyzed:
            db.execute("ANALYZE")

    def search():
        assert not homecare_messages.listing(db, actor=me, query="一致しない語")["items"]

    step = 1200 // (replies + 1)
    grow(step)
    before = _sqlite_work(db, search)
    grow(step * 3)
    # Four times the messages: linear work is about 4x and one channel scan per root about 16x.
    assert 0 < _sqlite_work(db, search) < 8 * before


@pytest.mark.parametrize("summary", ["handover", "patient"])
def test_reply_counts_do_not_read_other_threads_in_the_channel(db, summary):
    author, me, _other, pid = _setup_tenant(db)
    unrelated = patient(db, author, name="合成患者2")["patient_id"]

    def post(parent=None, count=1, archived=None, patient_id=pid):
        return db.executemany(
            "INSERT INTO tenant_messages(channel, patient_id, parent_id, body, priority, author_staff_id, "
            "archived_at, archived_by, created_at, updated_at) VALUES ('patient', ?, ?, '合成連絡', 'important', ?, ?, ?, 1, 1)",
            ((patient_id, parent, author, archived, archived and author) for _ in range(count)))

    def newest():
        return db.execute("SELECT MAX(message_id) FROM tenant_messages").fetchone()[0]

    def read():
        if summary == "handover":
            messages = homecare_notifications.handover_summary(db, actor=me, today="2027-01-20")["messages"]
        else:
            messages = homecare_notifications.patient_brief(db, pid, actor=me, today="2027-01-20")["messages"]
        assert [message["reply_count"] for message in messages] == [3] * 5

    with homecare_store.transaction(db):
        for _ in range(5):
            post()
            post(newest(), 3)
        post(archived=1, patient_id=unrelated)
        hidden = newest()
        post(hidden, 300, patient_id=unrelated)
    before = _sqlite_work(db, read)
    with homecare_store.transaction(db):
        post(hidden, 2700, patient_id=unrelated)
    # The page is unchanged; only replies of a thread it does not show were added.
    assert 0 < _sqlite_work(db, read) < 2 * before + 10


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
    assert not homecare_notifications.listing(db, actor=author, query="合成返信")["items"]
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


@pytest.mark.parametrize("reply", [False, True])
def test_edit_from_draft_rechecks_namesake_inside_write_transaction(db, reply):
    from mcs_util import payload_hash

    admin, author, original, _ = _setup_tenant(db)
    top = homecare_messages.create(db, {"body": "合成の連絡"}, actor=author)
    msg = homecare_messages.create(db, {"parent_id": top["message_id"], "body": "合成返信"}, actor=author) if reply else top

    def directory():
        return payload_hash([tuple(row) for row in db.execute(
            "SELECT staff_id,name FROM staff WHERE active=1 ORDER BY staff_id")])

    name = db.execute("SELECT name FROM staff WHERE staff_id=?", (original,)).fetchone()[0]
    request = {"message_id": msg["message_id"], "actor": author, "draft_directory": directory(),
               "values": {"body": f"@{name} 合成編集", "version": msg["version"]}}
    with homecare_store.transaction(db):
        db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (original,))
    replacement = staff(db, admin, name=name)["staff_id"]
    with pytest.raises(homecare_records.InvalidFields) as rejected:
        homecare_api.write(db, "message.update", request, registry=REGISTRY, allowed=None)
    assert rejected.value.fields == ["mention_target"]
    assert db.execute("SELECT version FROM tenant_messages WHERE message_id=?", (msg["message_id"],)).fetchone()[0] == msg["version"]
    assert not db.execute("SELECT 1 FROM tenant_message_mentions WHERE staff_id=?", (replacement,)).fetchone()
    request["draft_directory"] = directory()
    result = homecare_api.write(db, "message.update", request, registry=REGISTRY, allowed=None)
    assert result["record"]["version"] == msg["version"] + 1
    assert db.execute("SELECT 1 FROM tenant_message_mentions WHERE staff_id=?", (replacement,)).fetchone()


@pytest.mark.parametrize("citation", [False, True])
def test_edit_old_direct_message_cannot_transfer_a_bare_name_to_a_namesake(db, citation):
    actor, old, colleague, _ = _setup_tenant(db)
    body = "@合成職員B 連絡"
    if citation:
        body += f"。合成職員C（職員ID {colleague}）"
    msg = homecare_messages.create(db, {"channel": "direct", "body": body}, actor=actor)
    with homecare_store.transaction(db):
        db.execute("UPDATE staff SET active=0 WHERE staff_id IN (?,?)", (old, colleague if citation else old))
    new = staff(db, actor, name="合成職員B")["staff_id"]
    mid = msg["message_id"]
    with pytest.raises(homecare_records.InvalidFields) as rejected:
        homecare_messages.update(db, mid, {"body": "@合成職員B 連絡の訂正", "version": msg["version"]}, actor=actor)
    assert rejected.value.fields == ["mention_target"]
    with pytest.raises(ValueError, match="not_found"):
        homecare_messages.detail(db, mid, actor=new)
    assert [m["staff_id"] for m in homecare_messages.detail(db, mid, actor=actor)["mentions"]] == [old]
    result = homecare_messages.update(db, mid, {
        "body": f"@合成職員B（職員ID {new}） 宛先の変更", "version": msg["version"]}, actor=actor)
    assert [m["staff_id"] for m in result["mentions"]] == [new]


@pytest.mark.parametrize("op", ["message.create", "task.create"])
def test_unrelated_directory_change_allows_plain_or_qualified_text(db, op):
    actor, recipient, _, _ = _setup_tenant(db)
    for text in ("合成のメモ", "> @合成職員B 引用のみ", f"@合成職員B（職員ID {recipient}） 選び直し"):
        values = {"body": text} if op == "message.create" else {"title": "合成作業", "detail": text}
        result = homecare_api.write(db, op, {"actor": actor, "values": values, "draft_directory": "0" * 64},
                                    registry=REGISTRY, allowed=None)
        assert result["record"]["version"] == 1
