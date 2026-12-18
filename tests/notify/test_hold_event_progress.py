"""_hold_event が受領記録を保ったまま保留理由を記録し、救済と保留を1回の確定で行うことを確かめる。"""
import json
import sqlite3

import pytest

import notify_flush
from common_testkit import ledger_fixture
from notify_testkit import _row


store = ledger_fixture(name="store")


@pytest.mark.parametrize("progress,expected", [
    (json.dumps({"next": 1, "sent": ["m1"]}), {"next": 1, "sent": ["m1"]}),
    ("not-json", {"invalid_progress": "not-json"}),
    ("[1]", {"invalid_progress": "[1]"}),
])
def test_hold_keeps_the_receipt_and_records_the_reason(store, progress, expected):
    eid = store.outbox_add("new_messages", 1, {"message_ids": [1]})
    store.db.execute("UPDATE notify_outbox SET progress=? WHERE event_id=?", (progress, eid))
    store.db.commit()
    notify_flush.hold_event(store, _row(store, eid), {}, reason="synthetic_reason")
    row = _row(store, eid)
    assert row["state"] == "failed" and row["next_try"] is None
    assert json.loads(row["progress"]) == {**expected, "hold_reason": "synthetic_reason"}
    assert not store.db.in_transaction


def test_rescue_and_hold_land_together(store):
    eid = store.outbox_add("new_messages", 1, {"message_ids": [1, 2]})
    notify_flush.hold_event(store, _row(store, eid), {}, reason="synthetic_reason")
    row = _row(store, eid)
    assert row["state"] == "failed" and row["next_try"] is None
    assert json.loads(row["progress"]) == {"hold_reason": "synthetic_reason"}
    rescued = store.db.execute("SELECT payload FROM notify_outbox WHERE event_id!=?",
                               (eid,)).fetchone()
    assert json.loads(rescued["payload"])["rescue_of"] == eid
    assert not store.db.in_transaction


def test_snapshot_hold_can_rescue_an_unsent_event(store):
    eid = store.outbox_add("new_messages", 1, {"message_ids": [1]})
    original = _row(store, eid)
    assert notify_flush._hold_if_snapshot(store, original, {}, "synthetic_hold")
    assert not notify_flush._hold_if_snapshot(store, original, {}, "stale_hold")
    assert json.loads(_row(store, eid)["progress"]) == {"hold_reason": "synthetic_hold"}
    rescues = store.db.execute("SELECT payload FROM notify_outbox WHERE event_id!=?", (eid,)).fetchall()
    assert [json.loads(r["payload"])["rescue_of"] for r in rescues] == [eid]
    assert not store.db.in_transaction


def test_hold_preserves_an_accepted_event(store):
    eid = store.outbox_add("new_messages", 1, {"message_ids": [1]})
    old = _row(store, eid)
    store.outbox_mark(eid, "accepted", "synthetic")
    current = dict(_row(store, eid))
    notify_flush.hold_event(store, old, {})
    assert dict(_row(store, eid)) == current
    assert store.db.execute("SELECT count(*) FROM notify_outbox").fetchone()[0] == 1


@pytest.mark.parametrize("reject", [False, True])
def test_borrowed_transaction_keeps_the_callers_changes_on_hold(store, reject):
    eid = store.outbox_add("new_messages", 1, {"message_ids": [1]})
    if reject:
        store.db.execute("""CREATE TEMP TRIGGER reject_hold BEFORE UPDATE ON notify_outbox
                          WHEN NEW.next_try IS NULL BEGIN SELECT RAISE(ABORT, 'synthetic'); END""")
    store.db.execute("UPDATE notify_outbox SET attempts=3 WHERE event_id=?", (eid,))
    if reject:
        with pytest.raises(sqlite3.IntegrityError, match="synthetic"):
            notify_flush.hold_event(store, _row(store, eid), {})
    else:
        notify_flush.hold_event(store, _row(store, eid), {})
    assert store.db.in_transaction
    assert _row(store, eid)["attempts"] == 3
    assert _row(store, eid)["state"] == ("pending" if reject else "failed")
    assert store.db.execute("SELECT count(*) FROM notify_outbox").fetchone()[0] == (1 if reject else 2)
    store.db.rollback()
    assert _row(store, eid)["attempts"] == 0
    assert store.db.execute("SELECT count(*) FROM notify_outbox").fetchone()[0] == 1


def test_hold_records_only_a_bounded_machine_detail(store):
    eid = store.outbox_add("new_messages", 1, {"message_ids": [1]})
    notify_flush.hold_event(store, _row(store, eid), {}, reason="synthetic_reason",
                            detail_code="slack_api_channel_not_found")
    assert json.loads(_row(store, eid)["progress"])["hold_detail"] == "slack_api_channel_not_found"

    eid = store.outbox_add("new_messages", 1, {"message_ids": [2]})
    notify_flush.hold_event(store, _row(store, eid), {}, reason="synthetic_reason",
                            detail_code="private text with spaces")
    assert "hold_detail" not in json.loads(_row(store, eid)["progress"])
