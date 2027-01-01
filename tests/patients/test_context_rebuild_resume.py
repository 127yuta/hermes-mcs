"""A failed audit of a completed hidden scan must never restart the scan at chunk zero."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import extract_llm
from ledger import Ledger
from mcs_contract import Message
import patient_context_plan as plan
import patient_context_quality_controller as controller
from patient_context_refresh import _Claim
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
from patient_context_refresh_unit import _open_unit
import patient_context_refresh_work as work


class RebuildResume(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch.object(state.local_llm, "resolve", return_value=("unused", "synthetic")))
        self.enterContext(patch.object(state, "acquire_run_lock", lambda: os.open(os.devnull, os.O_RDONLY)))
        self.enterContext(patch.object(extract_llm, "cloud_route_mode", return_value=("off", "disabled")))
        self.ask = self.enterContext(patch.object(controller, "_ask", return_value={"new": []}))
        folder = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(str(Path(folder) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.ledger.ensure_patient(1)
        text = "合成の生活記録です。" * 450
        self.ledger.save_messages([Message(message_id=1, project_id=1, parent_id=None, sender_id=1,
            sender_name="synthetic", sender_type="user", profession="", organization="",
            posted_at="2026-01-01T00:00:00+09:00", body_html=text, body_state="full", is_unread=False, reply_count=0)])
        self.now = 1800000000
        self.chunks = plan.scan_chunks(text)
        self.assertGreater(len(self.chunks), 1)
        for _ in self.chunks:
            self.step("B")
        self.step("C")
        with self.db:
            self.db.execute("UPDATE artifacts SET content=json_set(content,'$.dropped.invalid',1,"
                            "'$.retry_generation',?) WHERE kind=?", (state.RETRY_GENERATION - 1, state.SCAN))
        self.active = state._scan_sig(self.db, 1)
        self.ask.reset_mock()

    def snapshot(self):
        snapshot = sources._snapshot(self.db, 1, {}, hydrate=False)
        scans = sources._current_scans(self.db, 1, snapshot["sources"], snapshot["route"], cfg={})
        snapshot["_source_recheck"], snapshot["_source_reasks"] = False, set()
        _, snapshot["_rescan_targets"] = readiness._rescan_pending(self.db, 1, {}, snapshot, scans, now=self.now)
        return snapshot

    def unit(self, lane=None):
        snapshot = self.snapshot()
        lane = lane or snapshot["_rescan_targets"][1]["lane"]
        claim = _Claim(1, lane, snapshot, {}, None, None, None, None, {}, {}, 0)
        unit, refusal = _open_unit(self.ledger, {}, claim, now=self.now, workday_id="synthetic", deadline=float("inf"),
            admit=lambda: True, complete=True, local_admit=lambda: True, role="local")
        self.assertIsNone(refusal)
        return unit

    def step(self, lane=None):
        unit = self.unit(lane)
        self.assertIsNone(work._work_unit(unit))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.assertIsNone(save._save_records(unit))
        return unit

    def failed_audit(self):
        for _ in self.chunks:
            self.assertEqual(self.step().lane, "B")
        with patch.object(sources, "_rescan_chunks", side_effect=TimeoutError):
            failed = self.step()
        self.assertEqual((failed.lane, failed.failure), ("C", "TimeoutError"))
        self.assertFalse(self.snapshot()["_rescan_targets"])
        self.now += 600
        return failed.saved["_chunks_sig"]

    def test_retry_audits_same_chunks_without_another_scan(self):
        chunks_sig = self.failed_audit()
        frozen = sources._rescan_sig(self.db, 1, 1)
        retry = self.unit()
        self.assertEqual(retry.lane, "C")
        with patch.object(sources, "_rescan_chunks", wraps=sources._rescan_chunks) as read:
            self.assertIsNone(work._work_unit(retry))
        read.assert_called_once_with(self.db, 1, retry.source, retry.saved)
        self.assertTrue(retry.rescan)
        self.assertEqual(retry.saved["_chunks_sig"], chunks_sig)
        self.assertEqual(retry.saved["cursor"], len(self.chunks))
        self.assertEqual(self.ask.call_count, len(self.chunks))
        self.assertEqual(sources._rescan_sig(self.db, 1, 1), frozen)
        self.assertEqual(state._scan_sig(self.db, 1), self.active)

    def test_changed_occurrence_after_selection_stops_before_audit(self):
        self.failed_audit()
        retry = self.unit()
        with patch.object(sources, "_source_occurrence", return_value={"source_binding": "f" * 64}), \
                patch.object(work, "_work_audit") as audit:
            self.assertEqual(work._work_unit(retry), {"status": "source_changed", "done": 0})
        audit.assert_not_called()
        self.assertEqual(state._scan_sig(self.db, 1), self.active)

    def test_missing_chunk_after_selection_cannot_be_audited(self):
        self.failed_audit()
        retry = self.unit()
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',1) WHERE artifact_id="
                            "(SELECT MIN(artifact_id) FROM artifacts WHERE kind=?)", (state.CHUNK_RESCAN,))
        self.assertEqual(work._work_unit(retry), {"status": "source_changed", "done": 0})
        self.assertFalse(self.snapshot()["_rescan_targets"])
        self.assertEqual(state._scan_sig(self.db, 1), self.active)

    def test_retry_limit_and_quality_hold_still_block_a_completed_checkpoint(self):
        self.failed_audit()
        for key, value in (("attempts", 5), ("rescan_state", "held"), ("quality_state", "failed")):
            with self.subTest(key=key):
                self.db.execute("UPDATE artifacts SET content=json_set(content,?,?) WHERE kind=?",
                                ("$." + key, value, state.SCAN_RESCAN))
                try:
                    self.assertFalse(self.snapshot()["_rescan_targets"])
                finally:
                    self.db.rollback()

    def test_partial_failure_still_resumes_the_next_scan_chunk(self):
        first = self.step()
        with patch.object(controller, "_ask", side_effect=TimeoutError):
            self.assertEqual(self.step().failure, "TimeoutError")
        self.now += 600
        retry = self.step()
        self.assertEqual(retry.lane, "B")
        self.assertEqual(retry.result["chunk_span"][0], first.result["chunk_span"][1])
