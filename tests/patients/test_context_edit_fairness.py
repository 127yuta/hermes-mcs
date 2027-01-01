"""Repeated synthetic corrections through the resident's ordinary patient and lane rotation."""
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

import notify_views
import patient_context_refresh_state as state
import patient_context_status
import patient_context_view
import test_context_ready_edit as support


class EditFairness(unittest.TestCase):
    def setUp(self):
        # Reuse the real ledger, extraction and stub transport without inheriting its tests.
        self.run_case = case = support.ReadyEdit()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.enterContext(patch.object(time, "monotonic", lambda: case.now - support.MIDNIGHT))

    def test_ten_edits_do_not_extend_the_eight_unit_turn(self):
        case = self.run_case
        case.history(2)
        prior = state._shown_row(case.db, 1)[0]
        # A is interval-limited. Each correction supersedes the preceding B
        # before its audit, so this patient always has another scan ready.
        edits = [f"合成の訂正第{i}版。" for i in range(1, 11)]
        peer = "合成の別患者の投稿。"
        turns = []
        for index, body in enumerate(edits):
            case.post(1, 11000 + index, body)
            if index == 1:
                case.post(20, 11001, peer, pid=2)
            result = case.step()
            self.assertEqual(result["status"], "progressed")
            turns.append(result.get("continued", 0))
            self.assertEqual(state._shown_row(case.db, 1)[0], prior)
        self.assertEqual(turns[:9], [0] + [1] * 7 + [0])
        self.assertEqual(case.scanned, edits[:8] + [peer])
        self.assertEqual(case.step().get("lane"), "A")
        self.assertEqual(case.published(1, pid=2)["facts"][0]["evidence"], peer)
        self.assertEqual([case.step().get("lane") for _ in range(2)], ["B", "C"])
        self.assertEqual(case.scanned, edits[:8] + [peer, edits[-1]])
        self.assertEqual(case.slots(), 2)
        self.assertEqual(case.step().get("generation_reason"), "patient_context_generation_interval")

    def test_recorrection_at_119_seconds_does_not_restart_the_clock(self):
        case = self.run_case
        case.history(2)
        prior = state._shown_row(case.db, 1)[0]
        turns = []
        for elapsed in (0, 119, 120):
            case.post(1, 11000 + elapsed, f"合成の訂正時刻{elapsed}。")
            result = case.step()
            self.assertEqual(result.get("lane"), "B")
            turns.append(result.get("continued", 0))
            self.assertEqual(state._shown_row(case.db, 1)[0], prior)
        self.assertEqual(turns, [0, 1, 0])

    def assert_status(self, unreflected, reason, label):
        case = self.run_case
        evidence = patient_context_view.evidence(case.db, 1, cfg=case.cfg)
        coverage = evidence["coverage"]
        if unreflected is None:
            self.assertIsNone(coverage["context"])
            self.assertFalse(evidence["context_facts"])
        else:
            self.assertEqual(coverage["context"]["unreflected"], unreflected)
        self.assertFalse(coverage["inference"]["complete"])
        fresh = patient_context_status.freshness(case.db, 1, evidence, now=case.now)
        self.assertEqual(fresh["analysis"], reason)
        self.assertEqual(fresh["next_generation"],
                         {"state": "daily_limit", "at": support.MIDNIGHT + 86400})
        lines = notify_views.context_status_lines(case.db, 1, evidence, now=case.now,
                                                  history=False, next_run=True)
        if unreflected is not None:
            self.assertIn(f"まとめ未反映 {unreflected}件", lines)
        self.assertIn(label, lines)
        self.assertTrue(any("10/19 00:00" in line and "1日の作成回数の上限" in line for line in lines))

    def test_new_edits_after_the_fourth_publication_name_the_daily_wait(self):
        case = self.run_case
        case.history()
        case.post(1, 32700, "合成の初回訂正。")
        self.assertEqual([case.step().get("lane") for _ in range(2)], ["B", "C"])
        case.now = support.MIDNIGHT + 32760
        self.assertEqual(case.step().get("lane"), "A")
        case.published(3)
        for index in range(10):
            case.post(1, 32820 + index, f"合成の訂正第{index + 1}版。")
            if index == 0:
                self.assert_status(None, "scan_pending", "原文の解析待ち")
            self.assertEqual(case.step().get("lane"), "B")
            if index == 0:
                self.assert_status(None, "audit_pending", "原文の根拠照合待ち")
        self.assertEqual(case.slots(), 4)
        self.assertEqual(case.step().get("lane"), "C")
        self.assertEqual(case.step().get("generation_reason"), "patient_context_generation_daily_limit")
        self.assert_status(None, "summary_pending", "患者コンテキストの更新待ち")
        case.now = support.MIDNIGHT + 86400
        case.open_ledger()
        self.assertEqual(case.step().get("lane"), "A")
        view = case.published(3)
        self.assertEqual([f["evidence"] for f in view["facts"] if f["source_key"] == 1],
                         ["合成の訂正第10版。"])

    def test_zero_unreflected_during_the_last_audit_is_not_completion(self):
        case = self.run_case
        case.history()
        case.post(1, 32700, "合成の訂正初版。")
        self.assertEqual(case.step().get("lane"), "B")
        case.post(1, 32701, "合成の再訂正。")
        case.post(4, 32701)
        self.assertEqual([case.step().get("lane") for _ in range(3)], ["B", "B", "C"])
        case.now = support.MIDNIGHT + 32761
        self.assertEqual(case.step().get("lane"), "A")
        self.assert_status(0, "audit_pending", "原文の根拠照合待ち")
        self.assertEqual(case.step().get("lane"), "C")
        case.published(4)
        self.assertEqual(case.slots(), 4)

    def test_resumed_subset_during_repeated_edits_cannot_grant_a_new_interval_exception(self):
        case = self.run_case
        case.history()
        # The subset without post 3 has a reservation from the second overview.
        # Repeated edits can make that subset publishable again during the interval.
        for index in range(10):
            case.post(3, 21900 + index, f"合成の再訂正第{index + 1}版。")
            self.assertEqual(case.step()["status"], "progressed")
        self.assertEqual(case.step().get("lane"), "C")
        self.assertEqual(case.step().get("generation_reason"), "patient_context_generation_interval")
        self.assertEqual(case.slots(), 3)
        evidence = patient_context_view.evidence(case.db, 1, cfg=case.cfg)
        self.assertIsNone(evidence["coverage"]["context"])
        self.assertFalse(evidence["context_facts"])
        self.assertFalse(evidence["coverage"]["inference"]["complete"])
        self.assertFalse([call for call in case.calls if call[0] == "A"])
        case.now = support.MIDNIGHT + 32700
        case.open_ledger()
        self.assertEqual(case.step().get("lane"), "A")
        view = case.published(3)
        self.assertEqual([f["evidence"] for f in view["facts"] if f["source_key"] == 3],
                         ["合成の再訂正第10版。"])


if __name__ == "__main__":
    unittest.main()
