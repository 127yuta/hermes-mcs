"""Bound the resident's two per-patient waits independently of the normal scan budget."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    os.environ["MCS_ROOT"] = str(Path.cwd())
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import patient_context_refresh as refresh
import test_context_ready_edit as support


CHILD = {"reason": refresh.CHILD_WAIT_REASON}
HISTORY = {"reason": "patient_context_cloud_not_sent", "cloud_refusal": "repeat_success"}


class WaitBounds(unittest.TestCase):
    def setUp(self):
        self.case = case = support.ReadyEdit()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.clock = 100.0
        self.enterContext(patch.object(time, "monotonic", lambda: self.clock))
        self.ledger = case.ledger

    def wait(self, pid, result):
        refresh._remember_patient(self.ledger, pid, result)

    def children(self):
        return refresh._child_waits(self.ledger, "local_takeover")

    def history(self):
        return refresh._history_waits(self.ledger)

    def test_burst_and_exact_expiry(self):
        before = self.ledger.db.total_changes
        for pid in range(1, 1025):
            self.wait(pid, CHILD)
            self.wait(pid + 1024, HISTORY)
        self.clock += 59.999
        # A lane can defer eight child waits and at most one history conflict per pass.
        self.assertEqual(self.children(), frozenset(range(1, 481)))
        self.assertEqual(self.history(), frozenset(range(1025, 1085)))
        self.wait(1, CHILD)
        self.wait(1025, HISTORY)
        self.clock = 160
        # Insert before a read: reuse expired entries but keep the renewed ones.
        self.wait(2049, CHILD)
        self.wait(2050, HISTORY)
        self.assertEqual(self.children(), {1, 2049})
        self.assertEqual(self.history(), {1025, 2050})
        self.clock += 60
        self.assertFalse(self.children())
        self.assertFalse(self.history())
        self.assertNotIn(refresh._CHILD_WAIT, vars(self.ledger))
        self.assertNotIn(refresh._HISTORY_WAIT, vars(self.ledger))
        self.assertEqual(self.ledger.db.total_changes, before)
        self.assertFalse(self.ledger.db.in_transaction)

    def test_full_waits_skip_only_their_own_patients(self):
        case = self.case
        for pid in (1, 2, 3):
            case.post(pid, 200, f"合成の記録{pid}。", pid=pid)
        for pid in range(4, 483):
            self.wait(pid, CHILD)
        for pid in range(500, 559):
            self.wait(pid, HISTORY)
        self.wait(1, CHILD)
        self.wait(2, HISTORY)
        self.wait(483, CHILD)
        self.wait(559, HISTORY)
        result = refresh.run_due(self.ledger, case.cfg, deadline=self.clock + 900, admit=lambda: True,
                                 role="local_takeover", record_status_enabled=False)
        self.assertEqual(result["status"], "progressed")
        self.assertEqual(case.scanned, ["合成の記録3。"])
        self.assertIn(1, self.children())
        self.assertIn(2, self.history())
        self.assertFalse(self.ledger.db.in_transaction)

    def test_close_without_another_pass_and_switch(self):
        self.wait(1, CHILD)
        self.wait(2, HISTORY)
        self.case.open_ledger()
        self.assertFalse(vars(self.ledger).get(refresh._CHILD_WAIT))
        self.assertFalse(vars(self.ledger).get(refresh._HISTORY_WAIT))
        self.ledger = self.case.ledger
        self.assertFalse(self.children())
        self.assertFalse(self.history())

    def test_completion_and_role_switch(self):
        self.wait(1, CHILD)
        self.wait(2, HISTORY)
        self.wait(1, {"done": 1, "lane": "A"})
        self.assertFalse(self.children())
        self.wait(3, CHILD)
        self.assertFalse(refresh._child_waits(self.ledger, "local"))
        self.assertFalse(self.children())
        self.assertIn(2, self.history())
        self.wait(2, {"done": 1, "lane": "A"})
        self.assertFalse(self.history())


if __name__ == "__main__":
    unittest.main()
