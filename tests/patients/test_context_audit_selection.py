"""Lane C must choose the same eligible sources it found while planning."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import external_transfer
from ledger import Ledger
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_work as work
import semantic_jev
import semantic_runtime
import semantic_store
from test_context_quality_scan_reuse import _seed


class AuditSelection(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch.object(external_transfer, "status", return_value={"state": "not_required", "auto_enable": True}))
        self.key = self.enterContext(patch.object(semantic_jev, "api_key", return_value="synthetic"))
        self.window = self.enterContext(patch.object(semantic_runtime, "_jev_window_check"))
        self.circuit = self.enterContext(patch.object(semantic_runtime, "circuit_open", return_value=False))
        self.used = self.enterContext(patch.object(semantic_store, "jev_usage_today", return_value=90))
        self.cfg = {"semantic": {"mode": "assist", "project_ids": [1], "daily_request_budget": 100}}
        folder = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(str(Path(folder) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.route = dict(contract=state._contract(), local_model="synthetic", local_model_pinned=True,
                          provider={"backend": "synthetic"})
        _seed(self.ledger, 2, self.route)
        snapshot = sources._snapshot(self.ledger.db, 1, self.cfg, route=self.route)
        self.first, self.second = [row["message_id"] for row in snapshot["sources"]]
        self.scans = {key: {"complete": True, "audited": False} for key in (self.first, self.second)}
        self.enterContext(patch.object(sources, "_current_scans", return_value=self.scans))
        self.audit = self.enterContext(patch.object(work, "_work_audit"))

    def plan(self, **kwargs):
        snapshot, _, pending = readiness._pending(
            self.ledger.db, 1, self.cfg, route=self.route, now=100, **kwargs)
        return snapshot, pending["C"]

    def choose(self, snapshot):
        unit = SimpleNamespace(ledger=self.ledger, pid=1, lane="C", cfg=self.cfg, snapshot=snapshot,
                               meta={}, now=100, rescan=False)
        with (patch.object(semantic_jev, "api_key", side_effect=AssertionError("duplicate key read")),
              patch.object(semantic_store, "jev_usage_today", side_effect=AssertionError("duplicate budget read"))):
            self.assertIsNone(work._work_sources(unit))
        self.audit.assert_called_once_with(unit)
        self.audit.reset_mock()
        return unit.source["message_id"], unit.rescan

    def test_skipped_source_does_not_starve_another_and_returns_when_budget_recovers(self):
        self.scans[self.first].update(_audit_skipped=True, source_quality_state="skipped")
        snapshot, due = self.plan()
        self.assertTrue(due)
        self.assertEqual(self.choose(snapshot), (self.second, False))
        self.scans[self.second]["audited"] = True
        self.assertFalse(self.plan()[1])
        self.used.return_value = 89
        snapshot, due = self.plan()
        self.assertTrue(due)
        self.assertEqual(self.choose(snapshot), (self.first, False))

    def test_unanswered_reask_requires_a_judge_even_when_another_source_is_due(self):
        self.scans[self.first].update(quality_state="unknown", quality_reask_at=90,
                                      _source_meta={"provider": self.route["provider"]})
        self.used.return_value = 0
        self.circuit.return_value = True
        snapshot, due = self.plan()
        self.assertTrue(due)
        self.assertEqual(self.choose(snapshot), (self.second, False))
        self.scans[self.second]["audited"] = True
        self.assertFalse(self.plan()[1])
        self.key.reset_mock()
        self.assertTrue(self.plan(estimate=True)[1])
        self.key.assert_not_called()
        self.circuit.return_value = False
        snapshot, due = self.plan()
        self.assertTrue(due)
        self.assertEqual(self.choose(snapshot), (self.first, False))

    def test_newly_due_reask_waits_for_a_plan_with_judge_availability(self):
        # The first source is still held when lane C starts for the second one.
        self.scans[self.first].update(quality_state="unknown", quality_reask_at=110, _quality_held=True,
                                      _source_meta={"provider": self.route["provider"]})
        self.circuit.return_value = True
        self.used.return_value = 0
        with patch.object(state.time, "time", return_value=100) as wall:
            self.key.reset_mock()
            snapshot, due = self.plan()
            self.assertTrue(due)
            self.key.assert_not_called()
            wall.return_value = 111
            self.scans[self.first]["_quality_held"] = False
            self.assertEqual(self.choose(snapshot), (self.second, False))
            self.assertEqual(self.choose(self.plan()[0]), (self.second, False))
            self.circuit.return_value = False
            self.assertEqual(self.choose(self.plan()[0]), (self.first, False))

    def test_scope_window_and_fresh_holds_are_respected(self):
        self.used.return_value = 0
        self.scans[self.first].update(_audit_skipped=True)
        self.cfg["semantic"]["project_ids"] = [2]
        self.assertEqual(self.choose(self.plan()[0]), (self.second, False))
        self.cfg["semantic"]["project_ids"] = [1]
        self.window.side_effect = semantic_jev.JevError("budget_exceeded", "semantic_until_expired")
        self.assertEqual(self.choose(self.plan()[0]), (self.second, False))
        self.window.side_effect = None
        for hold in ({"_quality_held": True}, {"next_try": 101}, {"held": True}, {"complete": False}):
            with self.subTest(hold=hold), patch.dict(self.scans[self.first]):
                snapshot, due = self.plan()
                self.assertTrue(due)
                self.scans[self.first].update(hold)
                self.assertEqual(self.choose(snapshot), (self.second, False))

    def test_skipped_active_scan_does_not_displace_a_hidden_rescan(self):
        self.scans[self.first].update(_audit_skipped=True)
        self.scans[self.second].update(audited=True, dropped={"invalid": 1})
        hidden = dict(rescan_state="complete", complete=True, checks=state._checks(),
                      retry_generation=state.RETRY_GENERATION, retry_model=readiness.local_llm.resolve(self.cfg)[1])
        with patch.object(sources, "_current_rescan", return_value=hidden):
            snapshot, due = self.plan()
            self.assertFalse(due)
            self.assertTrue(snapshot["_rescan_pending"]["C"])
            self.assertEqual(self.choose(snapshot), (self.second, True))
            # An unverified skip needs an ordinary audit, which still precedes the rescan.
            self.scans[self.first].update(_audit_skipped=False, source_quality_state="skipped")
            snapshot, due = self.plan()
            self.assertTrue(due)
            self.assertEqual(self.choose(snapshot), (self.first, False))


if __name__ == "__main__":
    unittest.main()
