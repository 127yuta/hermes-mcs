"""Exercise local edit-wait pacing with a disposable ledger and synthetic selection outcomes."""
from contextlib import closing, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import extract_llm_call_context
import extract_llm_resident as resident
from ledger import Ledger
import patient_context_refresh as refresh
import patient_context_refresh_state as state


class EditWait(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "ledger.db"
        self.ledger = self.enterContext(closing(Ledger(str(self.path))))
        self.db = self.ledger.db
        self.ledger.ensure_patient(1)
        self.clock = self.enterContext(patch.object(resident, "time"))
        self.now = 1792191600
        self.at(0)
        self.cfg = {"cloud_llm": {"mode": "off"}, "extract": {"patient_context": {"enabled": True}}}
        self.initial = (False, 123)
        self.enterContext(patch.object(resident, "load_config", return_value=self.cfg))
        self.enterContext(patch.object(resident, "_writer_current", return_value=True))
        self.enterContext(patch.object(resident.writer_lock, "updater_state", return_value=self.initial))
        self.enterContext(patch.object(resident, "disk_free_mb", return_value=100000))
        self.enterContext(patch.object(resident, "circuit_open_s", return_value=0))
        self.enterContext(patch.object(resident, "_context_memory_available", return_value=True))
        self.enterContext(patch.object(extract_llm_call_context, "_SLOT_OVERRIDE", resident.local_llm.LANES[3]))
        self.select = self.enterContext(patch.object(refresh, "run_due", side_effect=self.waiting))
        self.reason = "patient_context_waiting"
        self.review = self.now + 60
        self.arrival = None

    def at(self, elapsed):
        self.clock.time.return_value = self.now + elapsed
        self.clock.monotonic.return_value = 500 + elapsed

    def waiting(self, ledger, cfg, **kwargs):
        self.assertTrue(kwargs["admit"]())
        # Even an empty real scan replaces the global bookmark on this connection.
        with ledger.db:
            state._replace(ledger, state.PROGRESS, 0, {"cursor": 1}, {})
        if self.arrival:
            self.arrival()
            self.arrival = None
        return {"status": "deferred", "reason": self.reason, "done": 0, "covered": True,
                "edit_review_at": self.review}

    def step(self, calls):
        result = resident._background_context_refresh(self.ledger, self.initial)
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(self.select.call_count, calls)
        self.assertFalse(self.ledger.db.in_transaction)
        self.clock.sleep.assert_not_called()
        return result

    def append(self, kind="extract_llm"):
        with self.db:
            self.ledger.artifact_add_tx(kind, "{}", project_id=1)

    def peer(self):
        # Independent interpreter, no environment or model access.
        subprocess.run([sys.executable, "-I", "-B", "-c",
                        "import sqlite3, sys\nwith sqlite3.connect(sys.argv[1], timeout=0) as db:\n"
                        " db.execute(\"INSERT INTO artifacts(kind,project_id) VALUES('attachment_ocr_v1',1)\")",
                        str(self.path)], env={}, check=True, timeout=10)

    def test_arrivals_between_scan_and_wait_or_during_pause(self):
        self.step(1)
        self.at(1)
        self.append()
        self.step(2)
        self.at(2)
        self.peer()
        self.step(3)
        self.at(3)
        self.step(3)

    def test_arrival_before_wait_is_not_absorbed_as_baseline(self):
        with self.db:
            self.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,payload) "
                            "VALUES('semantic_sched',0,0,'{}')")

        def semantic_only():
            with self.db:
                self.db.execute("BEGIN")
                self.ledger.bump_inference_analysis_epoch_tx()

        for arrive in (self.append, self.peer, semantic_only):
            with self.subTest(arrival=arrive.__name__):
                self.ledger.__dict__.pop(resident._CONTEXT_PAUSE, None)
                self.select.reset_mock()
                self.arrival = arrive
                self.step(1)
                self.step(2)
                self.step(2)

    def test_unchanged_ledger_only_rechecks_at_earliest_deadline(self):
        self.review = self.now + 17
        self.step(1)
        for elapsed in range(1, 17):
            self.at(elapsed)
            self.step(1)
        self.at(17)
        self.step(2)

    def test_ordinary_wait_is_not_shortened_by_new_work(self):
        self.review = None
        self.step(1)
        self.append()
        self.at(59)
        self.step(1)
        self.at(60)
        self.step(2)

    def test_replacement_attachment_and_chart_without_recent_index(self):
        with self.db:
            self.db.execute("DROP INDEX idx_artifacts_extract_recent")
            self.db.execute("UPDATE patients SET karte_id=10 WHERE project_id=1")
            self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(1,1)")
        self.append()
        self.step(1)
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=json_object('changed',1) WHERE kind='extract_llm'")
        self.step(2)
        with self.db:
            self.db.execute("DELETE FROM artifacts WHERE kind='extract_llm'")
            self.ledger.artifact_add_tx("extract_llm", "{}", project_id=1)
        self.step(3)
        with self.db:
            self.db.execute("INSERT INTO attachments(message_id,file_id,state) VALUES(1,'a','pending')")
        self.step(4)
        with self.db:
            self.db.execute("UPDATE attachments SET state='downloaded'")
        self.step(5)
        self.assertTrue(self.ledger.karte_summary_store(1, 10, None))
        self.step(6)
        self.step(6)

    def test_reopened_connection_cannot_reuse_another_database_pause(self):
        self.step(1)
        with closing(Ledger(str(self.root / "replacement.db"))) as replacement:
            with patch.object(self.ledger, "db", replacement.db):
                self.step(2)
                self.step(2)
        self.step(3)

    def test_selection_lock_cloud_and_child_waits_keep_their_delay(self):
        for reason, delay in (("patient_context_selection_busy", 20), (refresh.CHILD_WAIT_REASON, 20),
                              ("patient_context_cloud_deferred:cloud_budget", 60),
                              ("patient_context_cloud_deferred:cloud_capacity", 5),
                              ("patient_context_nothing_due", 60)):
            with self.subTest(reason=reason):
                self.ledger.__dict__.pop(resident._CONTEXT_PAUSE, None)
                self.select.reset_mock()
                self.reason = reason
                self.at(0)
                self.step(1)
                self.append()
                if delay > resident._IDLE_FLOOR_S:
                    self.at(delay - 1)
                    self.assertEqual(self.step(1)["reason"], reason)
                self.at(delay)
                self.step(2)

    def test_wakeup_preserves_admission_and_update_fences(self):
        for target, value in (("disk_free_mb", 0), ("circuit_open_s", 120),
                              ("_context_memory_available", False)):
            with self.subTest(gate=target):
                self.step(self.select.call_count or 1)
                self.append()
                before = self.select.call_count
                with patch.object(resident, target, return_value=value):
                    self.step(before)
                self.step(before + 1)
        self.append()
        before = self.select.call_count
        with patch.object(resident.writer_lock, "updater_state", return_value=(True, 124)):
            self.assertEqual(self.step(before)["run_lock_lost"], "updated")
        self.step(before + 1)

    def test_day_end_deadline_and_already_due_results(self):
        # Selection reports the earlier of the edit deadline and the 23:58 JST exception.
        self.now += 16 * 3600 - 121
        self.review = self.now + 1
        self.at(0)
        self.step(1)
        self.at(1)
        self.step(2)
        self.at(2)
        self.step(3)

    def test_unchanged_wait_cost_does_not_grow_with_history(self):
        with self.db:
            self.db.execute("DROP INDEX idx_artifacts_extract_recent")
            self.db.executemany("INSERT INTO artifacts(kind,project_id) VALUES('extract_llm',?)",
                                ((1,) for _ in range(5000)))
        # A history walk, even once, exceeds this VM instruction budget.
        calls = []
        self.db.set_progress_handler(lambda: calls.append(1) or 0, 100)
        try:
            self.step(1)
            for _ in range(30):
                self.step(1)
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertLess(len(calls), 50)

    def run_lane(self, seconds, report):
        args = SimpleNamespace(lane=3, semantic=False, workers=1, batch=1)
        pauses = []

        def advance(seconds):
            pauses.append(seconds)
            self.assertLess(len(pauses), 10)
            self.at(sum(pauses))

        self.clock.sleep.side_effect = advance
        with (redirect_stdout(io.StringIO()), patch.object(resident, "_context_priority_pending", return_value=False),
              patch.object(resident, "_admitted", return_value=(None, None)),
              patch.object(resident, "_next_due_in", return_value=None),
              patch.object(resident, "run_pending", side_effect=lambda *a, **kw: report.copy()) as extract):
            resident._run_resident(self.ledger, args, 500 + seconds, None, None, Mock())
        self.assertEqual(extract.call_count, len(pauses))
        return pauses

    def test_resident_idle_wakes_at_review_without_skipping_extraction(self):
        self.review = self.now + 7
        idle = {"done": 0, "failed": 0, "left": 0, "selected": 0}
        self.assertEqual(self.run_lane(8, idle), [5, 2, 1])
        self.assertEqual(self.select.call_count, 2)

    def test_endpoint_deferral_retains_its_own_backoff(self):
        self.review = self.now + 7
        deferred = {"done": 0, "failed": 0, "left": 1, "selected": 1, "deferred": 1}
        self.assertEqual(self.run_lane(31, deferred), [30, 1])
        self.assertEqual(self.select.call_count, 2)


if __name__ == "__main__":
    unittest.main()
