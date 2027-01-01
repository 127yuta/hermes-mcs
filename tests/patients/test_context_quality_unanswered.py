"""Synthetic pending overviews and source checks with a charged but unanswered question."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sys
from threading import Event
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "mcs"), str(root / "tests/llm")]
    import _mcs_path  # noqa: F401

from ledger import Ledger
import patient_context_quality_receipts as receipts
import patient_context_refresh as refresh
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import semantic_runtime
import semantic_store
import semantic_usage_receipts as usage
import test_context_pending_publication as publication


class UnansweredQuality(unittest.TestCase):
    def setUp(self):
        # The same paid, private overview and second source as the publication checks.
        self.pending = publication.PendingPublication()
        self.addCleanup(self.pending.doCleanups)
        self.pending.setUp()

    def scan(self, key=2):
        p = self.pending
        snapshot = sources._snapshot(p.db, 1, p.fixture.cfg, hydrate=False)
        return sources._current_scans(p.db, 1, snapshot["sources"], snapshot["route"], cfg=p.fixture.cfg)[key]

    @contextmanager
    def other_claim(self):
        p = self.pending
        key = "f" * 64
        owner = receipts._quality_claim(p.ledger, 1, key, time.monotonic() + 600, lambda *_: True)
        self.assertIsNotNone(owner)
        try:
            yield
            self.assertTrue(receipts._quality_claim_held(p.db, 1, key, owner))
        finally:
            receipts._quality_release(p.ledger, 1, key, owner)

    def test_other_claim_before_a_question_is_sent_only_defers(self):
        p = self.pending
        with self.other_claim():
            result = p.step()
            self.assertEqual(result["quality_detail"], "claim_unavailable")
            self.assertEqual(result["reason"], "summary_quality_deferred")
            self.assertEqual(p.jev, p.judged)

    def test_other_claim_does_not_exclude_a_source_without_an_unanswered_question(self):
        p = self.pending
        self.assertEqual(p.step()["reason"], "summary_quality_pending")
        self.assertEqual(p.step()["status"], "progressed")
        sent = p.jev
        with self.other_claim():
            result = p.step()
            self.assertEqual(result["quality_detail"], "claim_unavailable")
            self.assertEqual(result["reason"], "source_quality_deferred")
            self.assertTrue(sources._scan_usable(self.scan()))
            self.assertEqual(p.jev, sent)
        self.assert_source_recovers(sent)

    def due_source(self):
        p = self.pending
        self.assertEqual(p.step()["reason"], "summary_quality_pending")
        p.refuse_next = True
        for _ in range(4):
            if p.step().get("reason") == "source_quality_unknown":
                break
        held = self.scan()
        self.assertFalse(sources._scan_usable(held))
        (request,) = [row for row in p.ledger.artifacts("semantic_usage", project_id=1)
                      if "quality_result" not in json.loads(row["meta"])]
        due = held["quality_reask_at"]
        self.assertEqual(due, request["created_at"] + usage.UNANSWERED_REASK_S)
        # Let the overview settle without this source before its question comes due.
        for _ in range(4):
            if p.step().get("reason") == "patient_context_waiting":
                break
        p.now = due
        return held, request

    def test_other_claim_preserves_the_due_question_until_one_reask(self):
        p = self.pending
        held, request = self.due_source()
        due = held["quality_reask_at"]
        sent = p.jev
        with self.other_claim():
            result = p.step()
            self.assertEqual(result["quality_detail"], "claim_unavailable")
            self.assertEqual(result["reason"], "source_quality_unknown")
            waiting = self.scan()
            self.assertEqual(waiting["quality_reask_at"], due)
            self.assertEqual(waiting["quality_hold_key"], held["quality_hold_key"])
            self.assertEqual(waiting["next_try"], due + 120)
            self.assertFalse(sources._scan_usable(waiting))
        self.assertNotEqual(p.step().get("lane"), "C")  # only 61 seconds have passed
        self.assertEqual(p.jev, sent)
        original = "SELECT meta FROM artifacts WHERE artifact_id=?"
        self.assertEqual(p.db.execute(original, (request["artifact_id"],)).fetchone()[0], request["meta"])
        self.assertEqual(p.step()["reason"], "source_quality_pending")
        sealed = json.loads(p.db.execute(original, (request["artifact_id"],)).fetchone()[0])
        self.assertEqual(sealed["quality_result"]["superseded"], usage.SUPERSEDED_UNANSWERED)
        self.assert_source_recovers(sent)

    def assert_source_recovers(self, sent):
        p = self.pending
        for _ in range(6):
            if sources._scan_ready(self.scan()):
                break
            p.step()
        self.assertTrue(sources._scan_ready(self.scan()))
        self.assertTrue(sources._scan_usable(self.scan()))
        self.assertEqual(p.jev, sent + 1)

    @contextmanager
    def compete_during_reask(self, *, before_reservation=False):
        p = self.pending
        self.due_source()
        judge, seal, observed = p.judge, receipts._quality_seal_unanswered, []

        def scan_rows():
            return p.db.execute("SELECT artifact_id,content,meta FROM artifacts WHERE kind=? AND project_id=1 "
                                "ORDER BY artifact_id", (state.SCAN,)).fetchall()

        def compete():
            before = scan_rows()
            with patch.object(p, "judge", judge):
                result = refresh.run_due(other, p.fixture.cfg, deadline=time.monotonic() + 600,
                                         admit=lambda: True, local_admit=lambda: False, record_status_enabled=False)
            observed.append((result, before == scan_rows(), sources._scan_usable(self.scan())))

        def after_seal(ledger, pid, identity, claim, ids, current):
            count = seal(ledger, pid, identity, claim, ids, current)
            self.assertEqual(count, 1)
            self.assertFalse(ledger.db.in_transaction)
            self.assertIsNone(semantic_runtime.patient_summary_request_problem(
                other.db, pid, identity, ids, purpose="source"))
            compete()
            return count

        def answer(body, timeout):
            compete()
            return judge(body, timeout)

        path = p.db.execute("PRAGMA database_list").fetchone()[2]
        hook = (patch.object(receipts, "_quality_seal_unanswered", after_seal) if before_reservation
                else patch.object(p, "judge", answer))
        with closing(Ledger(path)) as other, hook:
            yield observed

    def test_patient_lock_keeps_normal_workers_apart_during_reask(self):
        p = self.pending
        with self.compete_during_reask() as observed:
            sent = p.jev
            owner = p.step()
        (other, unchanged, usable), = observed
        self.assertEqual(other["wait_patient_busy"], 1)
        self.assertTrue(unchanged)
        self.assertFalse(usable)
        self.assertEqual(owner["reason"], "source_quality_pending")
        self.assert_source_recovers(sent)

    def run_owner_unit(self):
        # Exercise the quality claim independently of the outer worker's patient lock.
        p = self.pending
        unit = refresh._run_due_unit(p.ledger, p.fixture.cfg, deadline=time.monotonic() + 600,
                                     admit=lambda: True, complete=None, local_admit=lambda: False, returned=[])
        with self.assertRaises(StopIteration) as done:
            next(unit)
        return done.exception.value

    def reask_with_competing_claim(self, *, lost=False, before_reservation=False):
        p = self.pending
        with self.compete_during_reask(before_reservation=before_reservation) as observed:
            sent = p.jev
            p.refuse_next = lost
            owner = self.run_owner_unit()
        (other, _, usable), = observed
        self.assertEqual(other["status"], "deferred")
        self.assertEqual(other["quality_detail"], "claim_unavailable")
        self.assertFalse(usable)
        self.assertTrue(sources._scan_ready(self.scan(1)))
        # The other selection moved PROGRESS. The owner may commit its answers, but
        # must not overwrite the newer progress with its own stale scan snapshot.
        self.assertEqual(owner["status"], "source_changed")
        scan = self.scan()
        self.assertEqual(scan["quality_state"], "unknown")
        self.assertIsNone(scan["quality_reask_at"])
        self.assertFalse(scan["_quality_held"])
        self.assertEqual(scan["next_try"], p.now + 60)
        self.assertNotEqual(p.step().get("lane"), "C")
        self.assertEqual(p.jev, sent + 1)
        return sent

    def test_competing_claim_rechecks_the_saved_answer_without_resending(self):
        sent = self.reask_with_competing_claim()
        self.assertEqual(self.pending.step()["lane"], "C")
        self.assertTrue(sources._scan_ready(self.scan()))
        self.assertTrue(sources._scan_usable(self.scan()))
        self.assertEqual(self.pending.jev, sent + 1)

    def test_sealed_question_stays_excluded_until_the_reask_is_reserved_and_answered(self):
        sent = self.reask_with_competing_claim(before_reservation=True)
        self.assert_source_recovers(sent)

    def test_competing_claim_never_allows_a_third_send_after_a_lost_reask(self):
        p = self.pending
        sent = self.reask_with_competing_claim(lost=True)
        self.assertEqual(p.step()["reason"], "source_quality_unknown")
        self.assertTrue(self.scan()["_quality_held"])
        self.assertIsNone(self.scan()["quality_reask_at"])
        p.now += 2 * usage.UNANSWERED_REASK_S
        self.assertNotEqual(p.step().get("lane"), "C")
        self.assertFalse(sources._scan_usable(self.scan()))
        self.assertEqual(p.jev, sent + 1)

    def test_reask_reserved_just_after_the_competitor_reads_the_due_time(self):
        p = self.pending
        held, request = self.due_source()
        path = p.db.execute("PRAGMA database_list").fetchone()[2]
        sent, times = p.jev, []
        read_due, reserved = Event(), Event()
        seal, reask_at, judge = receipts._quality_seal_unanswered, semantic_runtime.patient_source_reask_at, p.judge

        def compete():
            with closing(Ledger(path)) as other:
                return refresh.run_due(other, p.fixture.cfg, deadline=time.monotonic() + 600,
                                       admit=lambda: True, local_admit=lambda: False, record_status_enabled=False)

        def read(*args):
            due = reask_at(*args)
            times.append(due)
            read_due.set()
            self.assertTrue(reserved.wait(15))
            return due

        def seal_after_read(*args):
            nonlocal competitor
            competitor = pool.submit(compete)
            self.assertTrue(read_due.wait(15))
            return seal(*args)

        def answer_after_save(body, timeout):
            reserved.set()
            competitor.result(timeout=15)
            return judge(body, timeout)

        competitor = None
        with (ThreadPoolExecutor(max_workers=1) as pool, patch.object(receipts, "_quality_seal_unanswered", seal_after_read),
              patch.object(semantic_runtime, "patient_source_reask_at", read), patch.object(p, "judge", answer_after_save)):
            try:
                owner = self.run_owner_unit()
            finally:
                reserved.set()
        self.assertEqual(competitor.result()["quality_detail"], "claim_unavailable")
        self.assertEqual(owner["status"], "source_changed")
        sealed = p.db.execute("SELECT meta FROM artifacts WHERE artifact_id=?", (request["artifact_id"],)).fetchone()
        self.assertEqual(json.loads(sealed[0])["quality_result"]["superseded"], usage.SUPERSEDED_UNANSWERED)
        self.assertEqual(times, [held["quality_reask_at"]])
        waiting = self.scan()
        self.assertFalse(sources._scan_usable(waiting))
        self.assertEqual(waiting["quality_reask_at"], held["quality_reask_at"])
        self.assertEqual(waiting["next_try"], p.now + 120)
        p.now = waiting["next_try"]
        self.assert_source_recovers(sent)

    def test_spent_daily_budget_keeps_the_summary_wait_without_a_prior_failure(self):
        p = self.pending
        p.refuse_next = True
        self.assertEqual(p.step()["reason"], "summary_quality_unknown")
        self.assertFalse(p.ledger.artifacts(state.QUALITY_FAIL))
        sent = p.jev
        budget = p.fixture.cfg["semantic"]["daily_request_budget"]
        with patch.object(semantic_store, "jev_usage_today", return_value=budget):
            self.assertEqual(p.step()["reason"], "summary_quality_unknown")
            progress = state._latest(p.db, state.PROGRESS, 1)[0]
            self.assertEqual(progress["quality_wait_until"] - progress["last_attempt"], 120)
            self.assertNotEqual(p.step().get("lane"), "A")
            self.assertEqual(p.step()["reason"], "summary_quality_unknown")
            progress = state._latest(p.db, state.PROGRESS, 1)[0]
            self.assertEqual(progress["quality_wait_until"] - progress["last_attempt"], 240)
        self.assertEqual(p.jev, sent)
        self.assertFalse(p.ledger.artifacts(state.QUALITY_SKIP))
        self.assertEqual([row[0] for row in state._overview_rows(p.db, 1)], [p.private, p.shown])


if __name__ == "__main__":
    unittest.main()
