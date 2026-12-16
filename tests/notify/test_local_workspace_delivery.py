"""Local capture stays readable and analyzable without creating retries or later chat deliveries."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import chat_destination
import ledger
import mcs_contract
import notify_flush
from notify_outbox_contract import new_messages_key
import notify_sender
import notify_spool


LOCAL = {"runtime_mode": "standalone", "notify_target": "off", "notify": {"interactive": "off"}}


class WorkspaceDeliveryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.ledger = ledger.Ledger(str(Path(scratch.name) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.ledger.ensure_patient(1)
        self.db = self.ledger.db
        self.ledger.suppress_arrival_notifications = chat_destination.patient_delivery_off(LOCAL)

    def save(self, mid):
        item = mcs_contract.Message(mid, 1, None, 2, "合成", "", "", "", "2026-01-01T00:00:00+09:00",
                                    "合成本文", "full", True, 0)
        return self.ledger.save_messages([item], project_id=1, notify={"source": "unread"},
                                         notify_all_new=True, semantic=True)

    def state(self, event):
        return self.db.execute("SELECT state FROM notify_outbox WHERE event_id=?", (event,)).fetchone()[0]

    def test_silent_arrival_seeds_analysis_and_cannot_be_replayed_when_chat_is_enabled(self):
        self.assertEqual(self.save(1), [1])
        row = self.db.execute("SELECT state,next_try,attempts FROM notify_outbox").fetchone()
        self.assertEqual(tuple(row), ("suppressed", None, 0))
        self.assertEqual(self.db.execute("SELECT is_unread FROM messages").fetchone()[0], 1)
        job = json.loads(self.db.execute("SELECT payload FROM fetch_jobs WHERE kind='semantic'").fetchone()[0])
        self.assertEqual(job["targets"], [1])
        self.assertTrue(job["notification_free"])
        self.assertFalse(job.get("eligible"))
        self.assertNotIn("event_id", job["origin"])
        self.assertFalse(self.ledger.outbox_due())
        self.ledger.suppress_arrival_notifications = False
        self.assertEqual(self.save(1), [])
        self.assertEqual(self.save(2), [2])
        self.assertEqual([json.loads(r["payload"])["message_ids"] for r in self.ledger.outbox_due()], [[2]])

    def test_duplicate_intent_never_overwrites_the_original_receipt(self):
        event = self.ledger.outbox_add_once("new_messages", 1, {"message_ids": [1]}, new_messages_key(1, [1]))
        self.ledger.outbox_mark(event, "sent", accepted_ref="synthetic")
        self.save(1)
        self.assertEqual(self.state(event), "sent")
        self.assertEqual(self.db.execute("SELECT count(*) FROM notify_outbox").fetchone()[0], 1)

    def test_flush_silences_only_patient_delivery_and_keeps_explicit_services(self):
        kinds = ("new_messages", "attachment_followup", "semantic_notice", "task_reminder",
                 "daily_digest", "urgent_notice", "signal")
        for kind in kinds:
            self.ledger.outbox_add(kind, 1, {"message_ids": [7]})
        cfg = {**LOCAL, "notify_system_target": "slack:C1234567890",
               "periodic_summary": {"enabled": True, "target": "slack:C1234567891"}}
        with (patch.object(notify_flush, "_config", return_value=cfg),
              patch.object(notify_sender, "send", side_effect=AssertionError("unexpected delivery")) as send,
              patch.object(notify_spool, "restore_pending", return_value=None)):
            result = notify_flush.flush(self.ledger)
            send.assert_not_called()
        self.assertEqual(result["suppressed"], len(kinds))
        self.assertEqual(result["sent"] + result["failed"], 0)
        self.assertFalse(self.ledger.outbox_due())
        self.assertEqual(notify_sender.target(cfg, "run_failed"), "slack:C1234567890")
        self.assertEqual(notify_sender.target(cfg, "periodic_summary"), "slack:C1234567891")

    def test_no_suppression_for_unconfirmed_or_sealed_delivery_and_restore(self):
        events = [self.ledger.outbox_add("new_messages", 1, {"message_ids": [i]}) for i in range(6)]
        before = {r["event_id"]: r for r in self.ledger.outbox_due()}
        with self.db:
            for event, progress in zip(events[:3], ('{"sending":0}', '{"next":1}', 'broken'), strict=True):
                self.db.execute("UPDATE notify_outbox SET progress=? WHERE event_id=?", (progress, event))
            self.db.execute("INSERT INTO notification_intent_batches"
                            "(event_id,frozen_payload,payload_hash,route_epoch,sealed_at) VALUES(?, '{}', ?, 1, 1)",
                            (events[3], "d" * 64))
            self.db.execute("UPDATE notify_outbox SET attempts=1 WHERE event_id=?", (events[4],))
        due = {r["event_id"]: r for r in self.ledger.outbox_due()}
        res = {"suppressed": 0}
        with patch.object(notify_spool, "restore_pending", return_value=None):
            for event in events[:4]:
                self.assertFalse(notify_flush._drop_turned_off_notice(self.ledger, due[event], LOCAL, res))
            self.assertFalse(notify_flush._drop_turned_off_notice(self.ledger, before[events[4]], LOCAL, res))
        with patch.object(notify_spool, "restore_pending", return_value="restore"):
            self.assertFalse(notify_flush._drop_turned_off_notice(self.ledger, due[events[5]], LOCAL, res))
        self.assertEqual(res, {"suppressed": 0})
        self.assertEqual([self.state(event) for event in events], ["pending"] * 6)

    def test_only_an_explicit_patient_opt_out_stops_delivery(self):
        for cfg in (None, {}, {"notify_target": "local"}, {"notify_target": "slack:C1234567890"},
                    {"notify_target": "off", "notify": []},
                    {"notify_target": "off", "notify": {"interactive": "slack"}}):
            self.assertFalse(chat_destination.patient_delivery_off(cfg))
        self.assertTrue(chat_destination.patient_delivery_off({"notify_target": "off"}))
