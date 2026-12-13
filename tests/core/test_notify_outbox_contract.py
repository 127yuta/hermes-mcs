"""Transactional ownership of notification outbox inserts (fully synthetic)."""
import json
import re
from pathlib import Path

import pytest

import attachment_followups
from common_testkit import ledger_fixture
from notify_outbox_contract import insert_intent_tx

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


def test_notify_outbox_insert_sql_has_one_owner():
    root = Path(__file__).resolve().parents[2]
    offenders = []
    for subtree in ("mcs", "adapters", "hermes_plugin", "lineworks_adapter", "mcs_standalone"):
        for path in sorted((root / subtree).rglob("*.py")):
            if path.name == "notify_outbox_contract.py":
                continue
            if re.search(r"INSERT\s+INTO\s+notify_outbox\b",
                         path.read_text(encoding="utf-8"), re.IGNORECASE):
                offenders.append(path.relative_to(root).as_posix())
    assert offenders == []
