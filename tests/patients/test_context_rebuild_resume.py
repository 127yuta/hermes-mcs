"""Hidden rescans resume with all their own quotations, never the active scan's rows."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import extract_llm
from inference_version import VERSION_KEY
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
        self.ask = self.enterContext(patch.object(controller, "_ask", return_value={
            "new": [{"u": [0], "category": "living", "subject": "unspecified", "details": []}]}))
        folder = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(str(Path(folder) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.ledger.ensure_patient(1)
        text = "".join(f"合成の生活記録{i:03}。" for i in range(400))
        self.ledger.save_messages([Message(message_id=1, project_id=1, parent_id=None, sender_id=1,
            sender_name="synthetic", sender_type="user", profession="", organization="",
            posted_at="2026-01-01T00:00:00+09:00", body_html=text, body_state="full", is_unread=False, reply_count=0)])
        self.now = 1800000000
        self.chunks = plan.scan_chunks(text)
        self.assertGreater(len(self.chunks), 1)
        for _ in self.chunks:
            self.step("B")
        self.normal = self.step("C")
        with self.db:
            self.db.execute("UPDATE artifacts SET content=json_set(content,'$.dropped.invalid',1,"
                            "'$.retry_generation',?) WHERE kind=?", (state.RETRY_GENERATION - 1, state.SCAN))
        self.active = state._scan_sig(self.db, 1)
        self.ask.reset_mock()
        # The rescan quotes a different sentence in each chunk.
        self.ask.return_value["new"][0]["u"] = [1]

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

    def chunk_ids(self, kind):
        return [row[0] for row in self.db.execute(
            "SELECT artifact_id FROM artifacts WHERE kind=? AND COALESCE(json_extract(meta,'$.invalidated'),0)=0 "
            "ORDER BY artifact_id", (kind,))]

    def quality_quotes(self, signal=None):
        with self.db:
            self.db.execute("BEGIN")
            captured = sources._source_quality_capture(
                self.db, 1, {}, 1, state._quality_assessment_for_config({}), rescan_signal_key=signal)
        return [fact["evidence"] for fact in captured["facts"]]

    def complete_rescan(self):
        for _ in self.chunks:
            self.assertEqual(self.step().lane, "B")
        ids = self.chunk_ids(state.CHUNK_RESCAN)
        self.assertEqual(len(ids), len(self.chunks))
        return ids

    def failed_audit(self):
        self.complete_rescan()
        with patch.object(sources, "_rescan_chunks", side_effect=TimeoutError):
            failed = self.step()
        self.assertEqual((failed.lane, failed.failure), ("C", "TimeoutError"))
        self.assertFalse(self.snapshot()["_rescan_targets"])
        self.now += 600
        return failed.saved["_chunks_sig"]

    def test_audit_and_quality_read_their_own_chunks_through_promotion(self):
        original = [plan.scan_units(chunk)[0] for chunk in self.chunks]
        rescanned = [plan.scan_units(chunk)[1] for chunk in self.chunks]
        self.assertEqual(self.normal.result["_audited_chunk_ids"], self.chunk_ids(state.CHUNK))
        ids = self.complete_rescan()
        self.assertEqual(self.quality_quotes(), original)
        self.assertEqual(self.quality_quotes(state._rescan_signal({})), rescanned)
        audit = self.step()
        self.assertEqual(audit.result["_audited_chunk_ids"], ids)
        self.assertEqual(audit.promoted_chunk_ids, self.chunk_ids(state.CHUNK))
        self.assertEqual(self.quality_quotes(), rescanned)

    def test_retry_audits_same_chunks_without_another_scan(self):
        chunks_sig = self.failed_audit()
        frozen = sources._rescan_sig(self.db, 1, 1)
        retry = self.unit()
        self.assertEqual(retry.lane, "C")
        with patch.object(sources, "_rescan_chunks", wraps=sources._rescan_chunks) as read:
            self.assertIsNone(work._work_unit(retry))
        read.assert_called_once_with(self.db, 1, retry.source, retry.saved)
        self.assertTrue(retry.rescan)
        self.assertEqual(retry.result["_audited_chunk_ids"], self.chunk_ids(state.CHUNK_RESCAN))
        self.assertEqual(retry.saved["_chunks_sig"], chunks_sig)
        self.assertEqual(retry.saved["cursor"], len(self.chunks))
        self.assertEqual(self.ask.call_count, len(self.chunks))
        self.assertEqual(sources._rescan_sig(self.db, 1, 1), frozen)
        self.assertEqual(state._scan_sig(self.db, 1), self.active)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.assertIsNone(save._save_records(retry))
        self.assertEqual(retry.promoted_chunk_ids, self.chunk_ids(state.CHUNK))
        self.assertEqual(self.quality_quotes(), [plan.scan_units(chunk)[1] for chunk in self.chunks])

    def test_extended_span_cannot_hide_a_missing_chunk(self):
        ids = self.complete_rescan()
        with self.db:
            self.db.execute("UPDATE artifacts SET content=json_set(content,'$.chunk_span[1]',?) WHERE artifact_id=?",
                            (sum(map(len, self.chunks)), ids[0]))
            self.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',1) WHERE artifact_id=?", (ids[1],))
        self.assertFalse(self.snapshot()["_rescan_targets"])
        with self.assertRaisesRegex(ValueError, "patient_source_quality_incomplete"):
            self.quality_quotes(state._rescan_signal({}))
        self.assertEqual(state._scan_sig(self.db, 1), self.active)

    def test_corrupt_or_other_generation_rows_cannot_enter_the_audit(self):
        first = self.complete_rescan()[0]
        selected = self.snapshot()["_rescan_targets"][1]["hidden"]
        source = self.normal.source
        for key, value in ((VERSION_KEY, "99.9"), ("contract.scan_code", "a" * 64),
                           ("rescan_signal_key", "b" * 64), ("chunk_key", "c" * 64), ("unit_key", "d" * 64)):
            with self.subTest(key=key):
                self.db.execute("UPDATE artifacts SET meta=json_set(meta,?,?) WHERE artifact_id=?",
                                ("$." + key, value, first))
                try:
                    self.assertFalse(self.snapshot()["_rescan_targets"])
                    with self.assertRaisesRegex(ValueError, "patient_context_artifact_changed"):
                        list(sources._rescan_chunks(self.db, 1, source, selected))
                finally:
                    self.db.rollback()
        with self.db:
            self.db.execute("UPDATE artifacts SET content=json_set(content,'$.facts[0].evidence','不一致') "
                            "WHERE artifact_id=?", (first,))
        with self.assertRaisesRegex(ValueError, "patient_source_quality_fact"):
            self.quality_quotes(state._rescan_signal({}))
        self.assertEqual(self.step().failure, "patient_context_audit_mismatch")
        self.assertEqual(state._scan_sig(self.db, 1), self.active)

    def test_audit_rejects_empty_partial_or_substituted_reads(self):
        ids = self.complete_rescan()
        hidden = self.snapshot()["_rescan_targets"][1]["hidden"]
        parts = list(sources._rescan_chunks(self.db, 1, self.normal.source, hidden))
        self.assertEqual([part["_artifact_id"] for part in parts], ids)
        for rows in ([], parts[1:], [{**parts[0], "_artifact_id": -1}, *parts[1:]],
                     [{**parts[0], "chunk_span": [1, parts[0]["chunk_span"][1]]}, *parts[1:]]):
            with self.subTest(count=len(rows)), patch.object(sources, "_rescan_chunks", return_value=rows):
                unit = self.unit()
                self.assertIsNone(work._work_unit(unit))
                self.assertEqual(unit.failure, "patient_context_chunk_proof_invalid")
                self.assertNotIn("_audited_chunk_ids", unit.result)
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
