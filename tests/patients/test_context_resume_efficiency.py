"""A hidden rescan retains its comparison binding, never another backend's cursor."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cloud_client
from ledger import Ledger
from mcs_contract import Message
import patient_context_plan as plan
import patient_context_quality_controller as controller
import patient_context_refresh_save as save
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_work as work
from patient_context_refresh_unit import _Unit


class RescanResume(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ledger = Ledger(str(Path(folder.name) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.enterContext(patch.object(state.local_llm, "resolve", return_value=("unused", "synthetic")))
        text = "合成の生活記録です。" * 450
        self.ledger.save_messages([Message(message_id=1, project_id=1, parent_id=None, sender_id=1,
            sender_name="synthetic", sender_type="user", profession="", organization="",
            posted_at="2026-01-01T00:00:00+09:00", body_html=text, body_state="full", is_unread=False, reply_count=0)])
        self.source = dict(self.ledger.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone())
        self.source.update(source="message", body_length=len(text), items=[])
        self.occurrence = {"source_binding": "a" * 64}
        self.active = dict(source_occurrence=self.occurrence, _chunks_sig="b" * 64, dropped={"invalid": 1})
        self.contract = {"backend": "anthropic", "model": "synthetic-cloud"}
        self.route = {"contract": state._contract(), "provider": self.contract, "local_model": "synthetic"}

    def unit(self, checkpoint=None):
        u = object.__new__(_Unit)
        u.pid, u.ledger, u.lane, u.source, u.cfg = 1, self.ledger, "B", self.source, {}
        u.selected_occurrence, u.workday_id, u.deadline = self.occurrence, "synthetic", float("inf")
        u.snapshot, u.mode, u.cloud_requested, u.progress = {"route": self.route}, "on", True, {}
        u.meta = {"source_sig": plan.source_signature(self.source), "contract": self.route["contract"]}
        u.rescan, u.rescan_restart, u.rescan_signal_key = True, checkpoint is None, state._rescan_signal({})
        u.saved = work._new_rescan_checkpoint(self.active, {}) if checkpoint is None else checkpoint
        u.admit = u.local_admit = lambda: True
        u.cloud_progress = u.cloud_history = lambda *_: False
        u.generation_contacted = u.generation_uncertain = False
        u.cloud_for = lambda *_: SimpleNamespace(contract=self.contract, model=self.contract["model"],
            selection={"profile": "synthetic"}, commit_guard=lambda: None, possibly_sent=False,
            refusal=("history", "repeat_failed"))
        return u

    def test_cloud_rescan_asks_each_span_once_and_keeps_active_binding(self):
        spans = []
        def answer(_cfg, payload, *args, **kwargs):
            spans.append(payload["source_identity"]["span"])
            return {"new": []}
        checkpoint = None
        db = self.ledger.db
        with patch.object(controller, "_ask", answer):
            for _ in plan.scan_chunks(self.source["body_text"]):
                u = self.unit(checkpoint)
                self.assertIsNone(work._work_scan(u))
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    save._save_rescan_source(u, {}, None)
                checkpoint = sources._current_rescan(db, 1, self.source, self.active, self.route)
                self.assertIsNotNone(checkpoint)
                self.assertEqual(checkpoint["base_dropped"], 1)
                self.assertEqual(checkpoint["_provider_contract"], self.contract)
                if not checkpoint["complete"]:
                    self.assertIsNone(sources._current_rescan(db, 1, self.source, self.active,
                        {**self.route, "provider": {**self.contract, "model": "another"}}))
        self.assertGreater(len(spans), 1)
        self.assertTrue(checkpoint["complete"])
        self.assertTrue(plan.ranges_complete(spans, self.source["body_length"]))
        self.assertEqual(len(spans), len({tuple(span) for span in spans}))
        for change in ({"_chunks_sig": "d" * 64}, {"source_occurrence": {"source_binding": "e" * 64}}):
            self.assertIsNone(sources._current_rescan(db, 1, self.source, {**self.active, **change}, self.route))
        self.assertIsNone(sources._current_rescan(db, 1, self.source, self.active, {**self.route, "contract": {}}))

    def test_local_failure_after_cloud_fallback_cannot_save_a_cloud_cursor(self):
        u = self.unit()
        u.saved.update(cursor=2, split=1, facts=[{"synthetic": True}], _provider_contract=self.contract)
        u.cloud_stop = lambda *_: ("local", "repeat_failed", True)
        guards = []
        u.guard_local_input = lambda *_, allow: guards.append(allow)
        def fail(provider, reset, local_guard=None):
            if provider is not None:
                self.assertFalse(reset)
                raise cloud_client.CloudNotSent("budget_exceeded", "repeat_failed")
            self.assertTrue(reset)
            local_guard("synthetic")
            raise ValueError("patient_context_invalid_response")
        with self.assertRaisesRegex(ValueError, "patient_context_invalid_response"):
            u.infer(fail, unit_key="scan:1", mid=1, saved=u.saved)
        self.assertEqual(guards, [False])
        self.assertTrue(u.meta["local_fallback"])
        self.assertEqual(u.saved, {"base_chunks_sig": self.active["_chunks_sig"], "base_dropped": 1})

    def test_paid_cloud_failure_preserves_its_checkpoint_without_local_admission(self):
        u = self.unit()
        producer = {"provider": self.contract, "contract": self.route["contract"], "model": self.contract["model"]}
        u.saved.update(cursor=1, split=1, _source_meta=producer, _provider_contract=self.contract)
        u.local_admit = lambda: False
        u.cloud_stop = lambda *_: ("local", "repeat_failed", True)
        def failure(provider, reset):
            self.assertIsNotNone(provider)
            self.assertFalse(reset)
            provider.possibly_sent = True
            raise ValueError("patient_context_invalid_response")
        with self.assertRaisesRegex(ValueError, "patient_context_invalid_response"):
            u.infer(failure, unit_key="scan:1", mid=1, saved=u.saved)
        self.assertEqual(u.meta["provider"], self.contract)
        self.assertEqual(u.saved["cursor"], 1)
        self.assertEqual(u.saved["split"], 1)

    def test_unsent_cloud_attempt_can_return_to_the_original_local_cursor(self):
        u = self.unit()
        u.saved.update(cursor=1, split=1)
        u.cloud_stop = lambda *_: ("local", "repeat_failed", True)
        u.guard_local_input = lambda *args, **kwargs: None
        def answer(provider, reset, local_guard=None):
            if provider is not None:
                self.assertTrue(reset)
                self.assertNotIn("cursor", u.saved)
                raise cloud_client.CloudNotSent("budget_exceeded", "repeat_failed")
            self.assertFalse(reset)
            local_guard("synthetic")
            return u.saved["cursor"], u.saved["split"]
        self.assertEqual(u.infer(answer, unit_key="scan:1", mid=1, saved=u.saved), (1, 1))
