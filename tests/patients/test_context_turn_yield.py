"""The first ordinary turn after a bounded continuation still uses one scan budget."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import cloud_backlog_codes as backlog
import patient_context_refresh as refresh
import patient_context_refresh_selection as selection
import test_context_ready_edit as support


class TurnYield(unittest.TestCase):
    def test_regular_and_idle_bookmarks_are_independent_of_lane_ownership(self):
        observed = ({"lane": "A"}, 7)
        for name in ("patient_scan", "patient_scan_local", "patient_scan_idle", "patient_scan_local_idle"):
            moved = dict(observed[0], **{name: {"after": 1}})
            self.assertTrue(selection._same_turn((moved, 7), observed, refresh._SCAN_KEYS))
            self.assertFalse(selection._same_turn((moved, 8), observed, refresh._SCAN_KEYS))
            self.assertFalse(selection._same_turn(({**moved, "lane": "B"}, 7), observed, refresh._SCAN_KEYS))
        self.assertFalse(selection._same_turn(({"lane": "A", "other_idle": 0}, 7), observed, refresh._SCAN_KEYS))

    def setUp(self):
        self.case = case = support.ReadyEdit()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.enterContext(patch.object(time, "monotonic", lambda: case.now - support.MIDNIGHT))
        case.post(1, 200, "合成の先頭患者。")

    def peer(self):
        self.case.post(2, 200, "合成の別患者。", pid=2)

    def run_turn(self, units=8, age=0):
        case = self.case
        case.ledger.__dict__[refresh._PREFER] = (1, units, time.monotonic() - age)
        return refresh.run_due(case.ledger, case.cfg, deadline=time.monotonic() + 900,
                               admit=lambda: True, record_status_enabled=False)

    def test_eight_units_give_the_next_ready_patient_a_turn(self):
        self.peer()
        result = self.run_turn()
        self.assertEqual(self.case.scanned, ["合成の別患者。"])
        self.assertEqual(result.get("continuation_yielded"), 1)
        self.assertNotIn("continued", result)
        self.assertEqual(backlog._context_pass_observation(result).get("continuation_yielded"), 1)
        self.assertEqual(self.case.ledger.__dict__[refresh._PREFER][:2], (2, 1))

    def test_edit_observations_accept_only_bounded_numbers(self):
        for field, limit in (("continuation_yielded", 1), ("edit_waiting", 1), ("edit_publication_age_s", 253402268399)):
            for value in (True, None, -1, limit + 1, "1", [], 1.5):
                self.assertNotIn(field, backlog._context_pass_observation({field: value}))
            for value in (0, 1):
                self.assertEqual(backlog._context_pass_observation({field: value}).get(field), value)

    def test_time_limit_is_inclusive(self):
        self.peer()
        result = self.run_turn(units=1, age=120)
        self.assertEqual(self.case.scanned, ["合成の別患者。"])
        self.assertEqual(result.get("continuation_yielded"), 1)

    def test_just_below_both_limits_still_continues(self):
        self.peer()
        result = self.run_turn(units=7, age=119)
        self.assertEqual(result.get("continued"), 1)
        self.assertNotIn("continuation_yielded", result)
        self.assertEqual(self.case.scanned, ["合成の先頭患者。"])

    def test_only_patient_starts_again_in_the_same_pass(self):
        result = self.run_turn()
        self.assertEqual((result["lane"], result["scanned"]), ("B", 1))
        self.assertEqual(self.case.ledger.__dict__[refresh._PREFER][:2], (1, 1))
        self.assertNotIn("continued", result)
        self.assertNotIn("continuation_yielded", result)

    def test_reservation_is_charged_even_when_the_patient_is_postponed(self):
        self.peer()
        with patch.object(selection, "_CANDIDATE_LIMIT", 1):
            result = self.run_turn()
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(self.case.scanned, ["合成の先頭患者。"])
        self.assertFalse(result["covered"])

    def test_busy_peer_never_loses_its_lock(self):
        self.peer()
        lock = refresh._patient_lock(self.case.db, 2)
        self.assertIsNotNone(lock)
        try:
            result = self.run_turn()
            self.assertEqual(result.get("wait_patient_busy"), 1)
            self.assertIsNone(refresh._patient_lock(self.case.db, 2))
            self.assertEqual(self.case.scanned, ["合成の先頭患者。"])
        finally:
            os.close(lock)

    def test_paid_history_wait_does_not_gain_a_turn(self):
        self.peer()
        self.case.ledger.__dict__[refresh._HISTORY_WAIT] = {2: time.monotonic() + 10}
        result = self.run_turn()
        self.assertEqual(result["wait_paid_history"], 1)
        self.assertEqual(self.case.scanned, ["合成の先頭患者。"])
        self.assertNotIn("continuation_yielded", result)

    def test_suspension_and_close_keep_neither_patient_lock(self):
        self.peer()
        case = self.case
        case.ledger.__dict__[refresh._PREFER] = (1, 8, time.monotonic())
        closed = []

        def suspend(unit):
            try:
                yield {"status": "deferred", "done": 0, "reason": "run_lock"}
            finally:
                closed.append(unit.pid)

        with patch.object(refresh, "_wait_run_lock", suspend):
            run = refresh._run_due(case.ledger, case.cfg, deadline=time.monotonic() + 900, admit=lambda: True)
            try:
                self.assertEqual(next(run)["reason"], "run_lock")
                for pid in (1, 2):
                    lock = refresh._patient_lock(case.db, pid)
                    self.assertIsNotNone(lock)
                    os.close(lock)
            finally:
                run.close()
        self.assertEqual(closed, [2])
        self.assertFalse(case.db.in_transaction)

    def test_held_peer_allows_fresh_read_of_the_postponed_patient(self):
        self.peer()
        case = self.case
        with case.db:
            case.ledger.artifact_add("semantic_intake_hold_v1", "{}", project_id=2, model="2")
        read = selection._read_patient
        order = []

        def replace(sel, reader, pid):
            order.append(pid)
            if pid == 2:
                case.post(1, 200, "合成の入替後の投稿。")
            return read(sel, reader, pid)

        with patch.object(selection, "_read_patient", replace):
            result = self.run_turn()
        self.assertEqual(order, [2, 1])
        self.assertEqual(result["scanned"], 2)
        self.assertEqual(case.scanned, ["合成の入替後の投稿。"])
        self.assertNotIn("continuation_yielded", result)


if __name__ == "__main__":
    unittest.main()
