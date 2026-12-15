"""Transactional ownership of notification outbox inserts (fully synthetic)."""
import json
import re
import threading
from pathlib import Path

import pytest

import attachment_followups
import ledger
import notify_outbox_contract
from common_testkit import ledger_fixture
from notify_outbox_contract import (backfill_intent_keys_tx, insert_intent_once_tx, insert_intent_tx, new_messages_key,
                                    update_notice_key)

led = ledger_fixture()


def test_intent_insert_requires_an_active_write_transaction(led):
    assert not led.db.in_transaction
    with pytest.raises(ValueError, match="outbox_transaction_required"):
        led.outbox_add_tx("synthetic", None, {})
    with pytest.raises(ValueError, match="outbox_transaction_required"):
        insert_intent_tx(led.db, "synthetic", None, {})
    with pytest.raises(ValueError, match="outbox_transaction_required"):
        attachment_followups.enqueue_attachment_followup_tx(led.db, 1, 1, 1, 100)
    assert led.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 0


def test_outbox_add_owns_a_single_transaction_and_never_commits_outer_work(led):
    event = led.outbox_add("synthetic", None, {"synthetic": True})
    row = led.db.execute("SELECT state,route,payload FROM notify_outbox WHERE event_id=?",
                         (event,)).fetchone()
    assert (row["state"], row["route"], json.loads(row["payload"])) == (
        "pending", "text", {"synthetic": True})
    interactive = led.outbox_add("synthetic", None, {}, route="interactive")
    assert led.db.execute("SELECT route FROM notify_outbox WHERE event_id=?",
                          (interactive,)).fetchone()[0] == "interactive"

    led.ensure_patient(1)
    before = led.db.execute("SELECT patient_name FROM patients WHERE project_id=1").fetchone()[0]
    led.db.execute("BEGIN IMMEDIATE")
    try:
        led.db.execute("UPDATE patients SET patient_name='outer-uncommitted' WHERE project_id=1")
        with pytest.raises(ValueError, match="outbox_transaction_active"):
            led.outbox_add("synthetic", None, {})
    finally:
        led.db.rollback()
    assert led.db.execute("SELECT patient_name FROM patients WHERE project_id=1").fetchone()[0] == before


def test_attachment_followup_uses_the_shared_insert_contract(led):
    led.db.execute("BEGIN IMMEDIATE")
    try:
        assert attachment_followups.enqueue_attachment_followup_tx(led.db, 10, 20, 30, 123.0) is True
        row = led.db.execute(
            "SELECT kind,project_id,state,next_try,route,created_at,payload FROM notify_outbox").fetchone()
        assert (row["kind"], row["project_id"], row["state"], row["next_try"],
                row["route"], row["created_at"]) == (
                    "attachment_followup", 20, "pending", 123.0, "text", 123.0)
        assert json.loads(row["payload"]) == {"attachment_id": 10, "message_id": 30}
    finally:
        led.db.rollback()
    assert led.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 0


def test_intent_insert_once_replays_the_same_logical_intent(led):
    key = new_messages_key(1, [3, 1, 2])
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        first = insert_intent_once_tx(
            led.db, "new_messages", 1, {"message_ids": [1, 2, 3], "run_id": 10}, key)
    assert first > 0
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        second = insert_intent_once_tx(
            led.db, "new_messages", 1, {"message_ids": [1, 2, 3], "run_id": 11}, key)
    assert second == first
    assert led.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 1
    assert led.db.execute("SELECT COUNT(*) FROM notification_outbox_idempotency").fetchone()[0] == 1


def test_intent_insert_once_rolls_back_with_the_intent(led):
    key = update_notice_key("notice-rollback")
    with pytest.raises(RuntimeError):
        with led.db:
            led.db.execute("BEGIN IMMEDIATE")
            insert_intent_once_tx(led.db, "update_notice", None,
                                  {"notice_id": "notice-rollback"}, key)
            raise RuntimeError("synthetic rollback")
    assert led.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 0
    assert led.db.execute("SELECT COUNT(*) FROM notification_outbox_idempotency").fetchone()[0] == 0

    event = led.outbox_add_once("update_notice", None,
                                {"notice_id": "notice-rollback"}, key)
    assert led.outbox_add_once("update_notice", None,
                               {"notice_id": "notice-rollback"}, key) == event
    assert led.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 1


def test_pre_upgrade_rows_gain_idempotency_keys_on_reopen(tmp_path):
    path = str(tmp_path / "ledger.db")
    db = ledger.Ledger(path)
    message_event = db.outbox_add("new_messages", 1, {"message_ids": [2, 1], "run_id": 1})
    update_event = db.outbox_add("update_notice", None,
                                 {"text": "synthetic", "notice_id": "nid-1"})
    db.close()

    db = ledger.Ledger(path)
    try:
        rows = db.db.execute(
            "SELECT dedupe_key,event_id FROM notification_outbox_idempotency").fetchall()
        assert {row["event_id"] for row in rows} == {message_event, update_event}
        assert db.outbox_add_once("update_notice", None,
                                  {"text": "synthetic", "notice_id": "nid-1"},
                                  update_notice_key("nid-1")) == update_event
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            assert insert_intent_once_tx(
                db.db, "new_messages", 1, {"message_ids": [1, 2], "run_id": 2},
                new_messages_key(1, [1, 2])) == message_event
        assert db.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 2
    finally:
        db.close()


def test_intent_key_backfill_scans_only_rows_after_the_highwater(tmp_path, monkeypatch):
    path = str(tmp_path / "ledger.db")
    calls = []
    original = notify_outbox_contract._stored_intent_key

    def spy(row):
        calls.append(row[0])
        return original(row)

    monkeypatch.setattr(notify_outbox_contract, "_stored_intent_key", spy)
    db = ledger.Ledger(path)
    first = db.outbox_add("new_messages", 1, {"message_ids": [1]})
    db.close()
    ledger.Ledger(path).close()
    assert calls == [first]

    calls.clear()
    ledger.Ledger(path).close()
    assert calls == []

    db = ledger.Ledger(path)
    second = db.outbox_add("new_messages", 1, {"message_ids": [2]})
    db.close()
    calls.clear()
    ledger.Ledger(path).close()
    assert calls == [second]


def test_outbox_add_once_concurrent_replays_commit_one_intent(tmp_path):
    path = str(tmp_path / "ledger.db")
    ledger.Ledger(path).close()
    key = update_notice_key("synthetic-race")
    results, errors = [], []

    def worker():
        db = ledger.Ledger(path)
        try:
            try:
                results.append(db.outbox_add_once(
                    "update_notice", None, {"notice_id": "synthetic-race"}, key))
            except Exception as exc:
                errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(set(results)) == 1
    db = ledger.Ledger(path)
    try:
        assert db.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 1
        assert db.db.execute(
            "SELECT COUNT(*) FROM notification_outbox_idempotency").fetchone()[0] == 1
    finally:
        db.close()


def test_intent_insert_once_validates_key_shape(led):
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="outbox_idempotency_key_invalid"):
            insert_intent_once_tx(led.db, "synthetic", None, {}, "not-a-key")
    assert led.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 0


def test_notify_outbox_insert_sql_has_one_owner():
    root = Path(__file__).resolve().parents[2]
    offenders = []
    for subtree in ("mcs", "adapters", "hermes_plugin", "lineworks_adapter", "mcs_standalone"):
        for path in sorted((root / subtree).rglob("*.py")):
            if path.name == "notify_outbox_contract.py":
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"INSERT\s+INTO\s+notify_outbox\b",
                         text, re.IGNORECASE):
                offenders.append(path.relative_to(root).as_posix())
            if re.search(r"INSERT\s+INTO\s+notification_outbox_idempotency\b",
                         text, re.IGNORECASE):
                offenders.append(path.relative_to(root).as_posix())
    assert offenders == []


def test_unusable_legacy_identities_do_not_block_reopen_or_claim_valid_keys(tmp_path):
    path = str(tmp_path / "ledger.db")
    db = ledger.Ledger(path)
    malformed = [
        ("update_notice", r'{"notice_id":"\ud800"}'),
        ("update_notice", '{"notice_id":"other","notice_id":"valid"}'),
        ("new_messages", '{"message_ids":[1],"rescue_of":1e999}'),
        ("new_messages", '{"message_ids":[1],"rescue_of":false}'),
        ("new_messages", '{"message_ids":[1],"rescue_of":[]}'),
    ]
    try:
        for kind, raw in malformed:
            eid = db.outbox_add(kind, 1, {})
            with db.db:
                db.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?", (raw, eid))
        valid = db.outbox_add("update_notice", None, {"notice_id": "valid"})
        rescue = db.outbox_add("new_messages", 1, {"message_ids": [1], "rescue_of": 3})
    finally:
        db.close()

    db = ledger.Ledger(path)
    try:
        assert dict(db.db.execute("SELECT dedupe_key,event_id FROM notification_outbox_idempotency")) == {
            update_notice_key("valid"): valid, new_messages_key(1, [1], 3): rescue}
        stored = db.db.execute("SELECT kind,payload FROM notify_outbox WHERE event_id<? ORDER BY event_id", (valid,))
        assert list(map(tuple, stored)) == malformed
    finally:
        db.close()


def test_default_sqlite_rows_support_backfill_and_replay(led):
    original = led.outbox_add("update_notice", None, {"notice_id": "synthetic"})
    factory = led.db.row_factory
    try:
        led.db.row_factory = None
        with led.db:
            led.db.execute("BEGIN IMMEDIATE")
            backfill_intent_keys_tx(led.db)
            assert insert_intent_once_tx(led.db, "update_notice", None, {"notice_id": "synthetic"},
                                         update_notice_key("synthetic")) == original
    finally:
        led.db.row_factory = factory
