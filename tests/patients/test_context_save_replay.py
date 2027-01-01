"""Synthetic context save races and split checkpoints, with no live model or network."""
from contextlib import closing
from itertools import accumulate
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "mcs"), str(root / "tests/llm")]
    import _mcs_path  # noqa: F401

import patient_context_plan as plan
import patient_context_refresh_save as save
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import test_cloud_switch_settlement as settlement


class ContextSaveReplay(unittest.TestCase):
    def setUp(self):
        self.fixture = settlement.CloudSwitchSettlement()
        self.enterContext(self.fixture.callers("patient_context"))
        self.fixture.seed_summary()
        self.unit = self.fixture.context_work()
        self.db = self.unit.ledger.db

    def add_scan(self, db, pid, key):
        meta = {state.VERSION_KEY: state.CURRENT_VERSION, "source_key": key}
        with db:
            db.execute("INSERT INTO artifacts(kind, project_id, content, meta, created_at) "
                       "VALUES(?, ?, '{}', ?, 0)", (state.CHUNK, pid, json.dumps(meta)))

    def test_same_connection_scan_change_cannot_pass_the_save_fence(self):
        # Isolate the last input check, which also protects local results without a provider guard.
        u, db = self.unit, self.db
        self.assertIsNone(save._read_save_proofs(u))
        version = db.execute("PRAGMA data_version").fetchone()[0]
        for pid, key in ((2, 1), (1, 2), (1, 1)):
            with self.subTest(pid=pid, key=key):
                self.add_scan(db, pid, key)
                self.assertEqual(db.execute("PRAGMA data_version").fetchone()[0], version)
                self.assertEqual(state._published_version(db, 1), u.frozen_ver)
                db.execute("BEGIN IMMEDIATE")
                try:
                    result = save._recheck_inputs(u)
                    if (pid, key) == (1, 1):
                        self.assertEqual(result, {"status": "source_changed", "done": 0})
                        self.assertFalse(db.in_transaction)
                    else:
                        self.assertIsNone(result)
                finally:
                    db.rollback()

    def test_another_connection_changes_only_the_selected_scan(self):
        u, db = self.unit, self.db
        self.assertIsNone(save._read_save_proofs(u))
        self.assertIsNotNone(u.write_proof)
        with closing(sqlite3.connect(db.execute("PRAGMA database_list").fetchone()[2])) as writer:
            self.add_scan(writer, 1, 1)
        self.assertEqual(state._published_version(db, 1), u.frozen_ver)
        db.execute("BEGIN IMMEDIATE")
        self.assertEqual(save._recheck_inputs(u), {"status": "source_changed", "done": 0})
        self.assertFalse(db.in_transaction)

    def test_unchanged_inputs_expiring_during_save_keep_the_paid_receipts(self):
        u, db = self.unit, self.db
        self.assertIsNone(save._read_save_proofs(u))
        check = save._selected_occurrence_matches

        def expire_after_check(*args):
            self.assertTrue(check(*args))
            u.deadline = state.time.monotonic()
            return True

        db.execute("BEGIN IMMEDIATE")
        with patch.object(save, "_selected_occurrence_matches", side_effect=expire_after_check):
            result = save._recheck_inputs(u)
        self.assertFalse(db.in_transaction)
        self.assertEqual(result, {"status": "deferred", "done": 0, "reason": "patient_context_completed_expired"})
        self.assertFalse(u.ledger.artifacts("cloud_usage_disposition"))
        self.assertEqual(len(u.ledger.artifacts("cloud_usage_result")), 2)
        self.assertEqual(len(self.fixture.posts), 2)

    def test_paid_overview_resumes_its_save_with_the_same_receipts(self):
        u = self.unit
        receipts = [dict(entry) for entry in u.meta["cloud_receipts"]]
        with patch.object(sources, "_snapshot", wraps=sources._snapshot) as read:
            self.assertTrue(u.current())
            self.assertEqual(read.call_count, 1)
        with patch.object(state, "_scan_sig", wraps=state._scan_sig) as scan:
            self.assertIsNone(save._read_save_proofs(u))
            self.assertIsNotNone(u.write_proof)
            self.assertEqual(scan.call_count, 1)
        with (patch.object(state, "acquire_run_lock", return_value=None),
              patch.object(state, "wait_run_lock", return_value=(None, state.RUN_LOCK_WAIT_S)) as wait):
            saving = save._wait_run_lock(u)
            self.assertEqual(next(saving)["reason"], "run_lock")
            wait.side_effect = lambda **kw: (os.open(os.devnull, os.O_RDONLY), 0)
            with self.assertRaises(StopIteration) as resumed:
                saving.send((u.cfg, u.deadline, u.admit, u.complete))
            fd, stopped = resumed.exception.value
            self.assertIsNone(stopped)
            self.assertIsNone(save._save_unit(u, fd))
        doc, meta = state._latest(self.db, state.KIND, u.pid)
        self.assertEqual(doc["summary"][0]["text"], "synthetic")
        self.assertEqual(meta["cloud_receipts"], receipts)
        self.assertEqual(len(self.fixture.posts), 2)  # One scan, one overview.
        self.assertFalse(u.ledger.artifacts("cloud_usage_disposition"))


class SplitResume(unittest.TestCase):
    def test_exhausted_sentence_and_invalid_initial_cursor_plan_only_once(self):
        source = {"body_text": "合成の記録。", "items": []}
        with patch.object(plan, "plan_chunks", wraps=plan.plan_chunks) as planner:
            self.assertIsNone(plan.split_scan(source, {}, 0))
            self.assertEqual(planner.call_count, 1)
            planner.reset_mock()
            self.assertEqual(plan.scan_plan(source, {"cursor": 2})[1:3], (0, {}))
            self.assertEqual(planner.call_count, 1)

    def test_every_resume_starts_at_the_original_offset_on_the_first_shorter_plan(self):
        # Multiple original chunks with non-power-of-two tails and unequal sentence lengths.
        body = "合成の文章です。追加の合成記録です。" * 6 + "末尾。"
        with patch.object(plan, "SCAN_CHUNK", 53):
            levels = []
            for level in range(plan.MAX_SCAN_SPLIT + 1):
                chunks = plan.scan_chunks(body, level)
                starts = accumulate(map(len, chunks), initial=0)
                levels.append({offset: (index, len(text)) for index, (offset, text) in enumerate(zip(starts, chunks))})
            self.assertGreater(len(levels[0]), 1)
            for level, spans in enumerate(levels):
                for offset, (cursor, length) in spans.items():
                    expected = None
                    for finer in range(level + 1, len(levels)):
                        index, size = levels[finer][offset]
                        if size < length:
                            expected = {"cursor": index, "chunks": len(levels[finer]), "split": finer}
                            break
                    self.assertEqual(plan.split_scan({"body_text": body}, {"split": level}, cursor), expected)


if __name__ == "__main__":
    unittest.main()
