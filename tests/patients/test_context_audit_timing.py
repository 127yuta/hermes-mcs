"""Lane C retry clocks for an ordinary scan and a hidden rescan in a synthetic ledger."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import extract_llm
from ledger import Ledger
from mcs_contract import Message
import patient_context_quality_controller as controller
import patient_context_quality_receipts as receipts
from patient_context_refresh import _Claim
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
from patient_context_refresh_unit import _open_unit
import patient_context_refresh_work as work
import semantic_runtime
import semantic_usage_receipts as usage


class AuditTiming(unittest.TestCase):
    def setUp(self):
        self.wall = self.enterContext(patch.object(state.time, "time", return_value=1800000000))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch.object(state.local_llm, "resolve", return_value=("unused", "synthetic")))
        self.enterContext(patch.object(state, "acquire_run_lock", lambda: os.open(os.devnull, os.O_RDONLY)))
        self.enterContext(patch.object(extract_llm, "cloud_route_mode", return_value=("off", "disabled")))
        self.enterContext(patch.object(controller, "_ask", return_value={
            "new": [{"u": [0], "category": "living", "subject": "unspecified", "details": []}]}))
        folder = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(str(Path(folder) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        for pid in (1, 2):
            self.ledger.ensure_patient(pid)
            self.ledger.save_messages([Message(message_id=pid, project_id=pid, parent_id=None, sender_id=1,
                sender_name="synthetic", sender_type="user", profession="", organization="",
                posted_at="2026-01-01T00:00:00+09:00", body_html="完全合成の生活記録。",
                body_state="full", is_unread=False, reply_count=0)])
            self.step(pid, "B")
        # Patient 1 awaits an ordinary audit. Patient 2 has a completed hidden rescan.
        self.step(2, "C")
        with self.db:
            self.db.execute("UPDATE artifacts SET content=json_set(content,'$.dropped.invalid',1,"
                            "'$.retry_generation',?) WHERE kind=? AND project_id=2",
                            (state.RETRY_GENERATION - 1, state.SCAN))
        self.assertTrue(self.step(2, "B").rescan)

    def plan(self, pid):
        return readiness._pending(self.db, pid, {}, now=self.wall.return_value)

    def due(self, pid, at):
        self.wall.return_value = at
        snapshot, _, pending = self.plan(pid)
        self.assertFalse(pending["B"] or snapshot["_rescan_pending"]["B"])
        return pending["C"], snapshot["_rescan_pending"]["C"]

    def step(self, pid, lane, *, verdict=None, elapsed=0):
        snapshot, progress, pending = self.plan(pid)
        self.assertTrue(pending[lane] or snapshot["_rescan_pending"][lane])
        claim = _Claim(pid, lane, snapshot, progress, None, None, None, None, {}, {}, 0)
        unit, refusal = _open_unit(self.ledger, {}, claim, now=self.wall.return_value, workday_id="synthetic",
            deadline=float("inf"), admit=lambda: True, complete=True, local_admit=lambda: True, role="local")
        self.assertIsNone(refusal)
        answer = ({"_unclaimed": True, "purpose": "source", "fact_ids": ["a" * 64],
                   "input_key": "b" * 64, "candidate_key": "c" * 64} if verdict == "unknown" else None)
        with (patch.object(receipts, "_has_prior_quality_failure", return_value=verdict is not None),
              patch.object(unit, "quality_step", return_value=(verdict, answer))):
            self.assertIsNone(work._work_unit(unit))
        self.assertIsNone(unit.failure)
        self.assertEqual(unit.deferred_reason, "source_quality_" + verdict if verdict else None)
        self.wall.return_value += elapsed
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.assertIsNone(save._save_records(unit))
        return unit

    def hold(self, pid, *, verdict="deferred", elapsed=90):
        unit = self.step(pid, "C", verdict=verdict, elapsed=elapsed)
        self.assertEqual(unit.rescan, pid == 2)
        self.assertEqual(unit.progress["last_attempt"], unit.now)
        return state._latest(self.db, state.SCAN_RESCAN if unit.rescan else state.SCAN, pid, pid)[0]

    def test_slow_audit_waits_from_save(self):
        for pid in (1, 2):
            with self.subTest(pid=pid):
                row = self.hold(pid)
                saved = self.wall.return_value
                self.assertEqual(row["next_try"], saved + 60)
                self.assertEqual(self.due(pid, saved), (False, False))
                self.assertEqual(self.due(pid, saved + 59), (False, False))
                self.assertEqual(self.due(pid, saved + 60), (pid == 1, pid == 2))

    def test_save_rechecks_cannot_consume_the_audit_wait(self):
        original = sources._source_quality_state_key

        def slow_key(*args, **kwargs):
            key = original(*args, **kwargs)
            self.wall.return_value += 90
            return key

        for pid in (1, 2):
            with self.subTest(pid=pid):
                start = self.wall.return_value
                with patch.object(sources, "_source_quality_state_key", slow_key):
                    row = self.hold(pid, elapsed=0)
                saved = self.wall.return_value
                self.assertEqual(saved, start + 90)
                self.assertEqual((row["next_try"] - saved, self.due(pid, saved)), (60, (False, False)))
                self.assertEqual(self.due(pid, saved + 59), (False, False))
                self.assertEqual(self.due(pid, saved + 60), (pid == 1, pid == 2))

    def test_held_audit_keeps_its_chunks_and_requires_changed_conditions(self):
        def chunks():
            return self.db.execute("SELECT artifact_id,content,meta FROM artifacts WHERE kind IN (?,?) "
                                   "ORDER BY artifact_id", (state.CHUNK, state.CHUNK_RESCAN)).fetchall()

        before = chunks()
        self.assertTrue(before)
        for pid in (1, 2):
            with self.subTest(pid=pid):
                row = self.hold(pid, verdict="held")
                self.assertEqual(row["quality_state"], "held")
                self.assertEqual(self.due(pid, row["next_try"]), (False, False))
                self.assertEqual(chunks(), before)
        # A change of settings releases the ordinary hold, but not the minimum wait.
        changed = {"semantic": {"mode": "assist", "project_ids": [1]}}
        retry = state._latest(self.db, state.SCAN, 1, 1)[0]["next_try"]
        self.assertFalse(readiness._pending(self.db, 1, changed, now=retry - 1)[2]["C"])
        self.assertTrue(readiness._pending(self.db, 1, changed, now=retry)[2]["C"])

    def test_repeated_deferrals_double_from_each_save_and_pending_continues(self):
        for pid in (1, 2):
            with self.subTest(pid=pid):
                for repeats, wait in enumerate((60, 120, 240, 480, 960, 1920, 3840, 7680, 10800, 10800)):
                    row = self.hold(pid)
                    due = self.wall.return_value + wait
                    self.assertEqual((row["quality_repeats"], row["next_try"]), (repeats, due))
                    self.assertEqual(self.due(pid, due - 1), (False, False))
                    self.assertEqual(self.due(pid, due), (pid == 1, pid == 2))
                row = self.hold(pid, verdict="pending")
                self.assertEqual(row["quality_repeats"], 0)
                self.assertEqual(self.due(pid, self.wall.return_value), (pid == 1, pid == 2))

    def test_backward_clock_cannot_shorten_the_wait(self):
        for pid in (1, 2):
            with self.subTest(pid=pid):
                start = self.wall.return_value
                row = self.hold(pid, elapsed=-90)
                self.assertEqual(row["next_try"], start + 60)
                self.assertEqual(self.due(pid, start + 59), (False, False))
                self.assertEqual(self.due(pid, start + 60), (pid == 1, pid == 2))

    def test_unanswered_question_keeps_its_absolute_reask_time(self):
        for pid in (1, 2):
            with self.subTest(pid=pid):
                reask = self.wall.return_value + usage.UNANSWERED_REASK_S
                with patch.object(semantic_runtime, "patient_source_reask_at", return_value=reask):
                    row = self.hold(pid, verdict="unknown")
                self.assertEqual(row["quality_reask_at"], reask)
                self.wall.return_value = reask - 1
                self.assertFalse(sources._reask_due(row))
                self.wall.return_value = reask
                self.assertTrue(sources._reask_due(row))

    def test_other_patient_advances_during_the_wait(self):
        for pid, other in ((1, 2), (2, 1)):
            with self.subTest(pid=pid):
                self.hold(pid)
                self.assertEqual(self.due(pid, self.wall.return_value), (False, False))
                self.assertEqual(self.hold(other, verdict="pending", elapsed=0)["quality_state"], "pending")

if __name__ == "__main__":
    unittest.main()
