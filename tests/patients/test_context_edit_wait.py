"""Patient-local correction waits on the last new overview slot, with synthetic transport."""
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
import patient_context_refresh_state as state
import test_context_ready_edit as support


class EditWait(unittest.TestCase):
    def setUp(self):
        self.case = case = support.ReadyEdit()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.enterContext(patch.object(time, "monotonic", lambda: case.now - support.MIDNIGHT))
        case.history()

    def due(self, at):
        case = self.case
        case.now = support.MIDNIGHT + at
        return refresh.run_due(case.ledger, case.cfg, deadline=time.monotonic() + 900,
                               admit=lambda: True, record_status_enabled=False)

    def test_unknown_publication_time_does_not_borrow_the_generation_time(self):
        case = self.case
        artifact_id = state._shown_row(case.db, 1)[0]
        with case.db:
            case.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.publication_binding.published_at') "
                            "WHERE artifact_id=?", (artifact_id,))
        case.post(1, 32700, support.EDIT)
        self.assertEqual([self.due(at).get("lane") for at in (32700, 32701)], ["B", "C"])
        record = backlog._context_pass_observation(self.due(32702))
        self.assertEqual(record.get("edit_waiting"), 1)
        self.assertNotIn("edit_publication_age_s", record)

    def test_last_slot_wait_survives_restart_and_releases_at_sixty_seconds(self):
        case = self.case
        case.post(1, 32700, support.EDIT)
        self.assertEqual([self.due(at).get("lane") for at in (32700, 32701)], ["B", "C"])
        wait = self.due(32702)
        self.assertEqual(wait.get("edit_review_at"), support.MIDNIGHT + 32760, wait)
        self.assertEqual(wait["reason"], "patient_context_waiting")
        observation = backlog._context_pass_observation(wait)
        self.assertEqual(observation.get("edit_publication_age_s"), 32702 - 21802)
        self.assertEqual(observation.get("edit_waiting"), 1)
        self.assertNotIn("edit_review_at", observation)
        self.assertNotIn("project_id", observation)
        self.assertEqual(case.slots(), 3)
        case.open_ledger()
        resumed = self.due(32759)
        self.assertEqual(resumed.get("edit_review_at"), support.MIDNIGHT + 32760)
        self.assertEqual(backlog._context_pass_observation(resumed).get("edit_publication_age_s"), 32759 - 21802)
        self.assertEqual(selection.edit_wait_for_patient(case.db, 1, case.cfg, now=case.now),
                         {"last_edit_at": support.MIDNIGHT + 32700, "edit_review_at": support.MIDNIGHT + 32760})
        self.assertEqual(self.due(32760).get("lane"), "A")
        self.assertEqual(case.slots(), 4)
        case.published(3)
        self.assertEqual(self.due(32761)["status"], "complete")

    def test_an_arrival_during_the_wait_cannot_consume_the_last_slot_early(self):
        case = self.case
        case.post(1, 32700, support.EDIT)
        self.assertEqual([self.due(at).get("lane") for at in (32700, 32701)], ["B", "C"])
        due = support.MIDNIGHT + 32760
        self.assertEqual(self.due(32702).get("edit_review_at"), due)
        case.post(4, 32703)
        self.assertEqual(self.due(32703).get("lane"), "B")
        self.assertEqual(self.due(32704).get("lane"), "C")
        self.assertEqual(self.due(32759).get("edit_review_at"), due)
        self.assertEqual(case.slots(), 3)
        self.assertEqual(self.due(32760).get("lane"), "A")
        case.published(4)
        self.assertEqual(case.slots(), 4)

    def test_an_arrival_awaiting_extraction_does_not_end_the_wait(self):
        case = self.case
        case.post(1, 32700, support.EDIT)
        self.assertEqual([self.due(at).get("lane") for at in (32700, 32701)], ["B", "C"])
        due = support.MIDNIGHT + 32760
        self.assertEqual(self.due(32702).get("edit_review_at"), due)
        case.now += 1
        case.ledger.save_messages([support.Message(4, 1, None, 1, "合成", "user", "", "",
                                   "2026-10-17T22:01:00+09:00", "合成の新着。", "full", False, 0)])
        self.assertEqual(self.due(32703).get("edit_review_at"), due)
        self.assertEqual(case.slots(), 3)
        case.open_ledger()
        self.assertEqual(selection.edit_wait_for_patient(case.db, 1, case.cfg, now=case.now),
                         {"last_edit_at": support.MIDNIGHT + 32700, "edit_review_at": due})
        self.assertEqual(self.due(32759).get("edit_review_at"), due)
        self.assertEqual(self.due(32760).get("lane"), "A")
        self.assertEqual(case.slots(), 4)
        view, status = support.readiness.context_view_read(case.db, 1, cfg=case.cfg)
        self.assertFalse(status["complete"])
        self.assertEqual(view["coverage"]["unreflected"], 1)
        self.assertEqual({fact["source_key"] for fact in view["facts"]}, {1, 2, 3})

    def test_end_of_day_releases_the_wait_with_two_minutes_left(self):
        case = self.case
        case.post(1, 86276, support.EDIT)
        self.assertEqual([self.due(at).get("lane") for at in (86276, 86277)], ["B", "C"])
        self.assertEqual(self.due(86279).get("edit_review_at"), support.MIDNIGHT + 86280)
        for t in (86280, 86281):
            self.assertIsNone(selection.edit_wait_for_patient(case.db, 1, case.cfg, now=support.MIDNIGHT + t))
        self.assertEqual(self.due(86280).get("lane"), "A")
        for at in (86281, 86400, 97080):
            self.assertEqual(self.due(at)["status"], "complete")
        case.published(3)
        self.assertEqual(case.slots(), 4)

    def test_an_edit_at_the_deadline_renews_only_the_local_wait(self):
        case = self.case
        at = 32700
        for delay in (0, 4, 59, 60, 61):
            at += delay
            case.post(1, at, f"合成の改訂時刻{at}。")
            self.assertEqual([self.due(t).get("lane") for t in (at, at + 1)], ["B", "C"])
            self.assertEqual(self.due(at + 2).get("edit_review_at"), support.MIDNIGHT + at + 60)
            self.assertEqual(case.slots(), 3)
        self.assertEqual(self.due(at + 60).get("lane"), "A")
        self.assertEqual(case.slots(), 4)
        self.assertIn(f"合成の改訂時刻{at}。", [f["evidence"] for f in case.published(3)["facts"]])

    def test_only_one_worker_claims_the_last_slot(self):
        case = self.case
        case.post(1, 32700, support.EDIT)
        self.assertEqual([self.due(t).get("lane") for t in (32700, 32701)], ["B", "C"])
        peer = support.Ledger(case.path)
        self.addCleanup(peer.close)
        attempts = []

        def competing(*args, **kwargs):
            attempts.append(refresh.run_due(peer, case.cfg, deadline=time.monotonic() + 900,
                                            admit=lambda: True, record_status_enabled=False))
            return case.answer(*args, **kwargs)

        with patch.object(state.local_llm, "admitted_chat", competing):
            self.assertEqual(self.due(32760).get("lane"), "A")
        self.assertEqual([r.get("wait_patient_busy") for r in attempts], [1])
        self.assertEqual(case.slots(), 4)
        case.published(3)

    def test_returning_to_the_original_text_is_a_distinct_occurrence(self):
        case = self.case
        case.post(1, 32700, support.EDIT)
        self.assertEqual(self.due(32700).get("lane"), "B")
        case.post(1, 32701)
        self.assertEqual([self.due(at).get("lane") for at in (32701, 32702)], ["B", "C"])
        self.assertEqual(self.due(32703).get("edit_review_at"), support.MIDNIGHT + 32761)
        self.assertEqual(self.due(32761).get("lane"), "A")
        case.published(3)
        self.assertEqual(case.slots(), 4)

    def test_edit_after_format_check_stops_the_local_send(self):
        case = self.case
        case.post(1, 32700, support.EDIT)
        self.assertEqual([self.due(at).get("lane") for at in (32700, 32701)], ["B", "C"])
        send = state.local_llm.formatted_chat

        def changed(*args, **kwargs):
            case.post(1, 32761, "合成の再訂正。")
            return send(*args, **kwargs)

        with patch.object(state.local_llm, "formatted_chat", changed):
            result = self.due(32760)
        self.assertFalse([c for c in case.calls if c[0] == "A"], result)
        self.assertEqual(self.due(32762).get("lane"), "B")

    def test_edit_and_restore_during_send_discards_the_sent_answer(self):
        case = self.case
        case.post(1, 32700, support.EDIT)
        self.assertEqual([self.due(at).get("lane") for at in (32700, 32701)], ["B", "C"])

        def changed(*args, **kwargs):
            result = case.answer(*args, **kwargs)
            case.post(1, 32761, "合成の中間版。")
            case.post(1, 32762, support.EDIT)
            return result

        with patch.object(state.local_llm, "admitted_chat", changed):
            result = self.due(32760)
        self.assertEqual(result["status"], "source_changed", result)
        self.assertEqual(case.slots(), 4)
        self.assertEqual([self.due(at).get("lane") for at in (32763, 32764)], ["B", "C"])
        self.assertEqual(self.due(32765).get("generation_reason"), "patient_context_generation_daily_limit")
        self.assertEqual(self.due(86400).get("lane"), "A")
        case.published(3)

    def test_ten_edits_keep_the_fourth_slot_for_the_latest_version(self):
        case = self.case
        case.post(1, 32700, "合成の第1版。")
        self.assertEqual(self.due(32700).get("lane"), "B")
        case.post(20, 32701, "合成の別患者。", pid=2)
        for i in range(1, 10):
            case.post(1, 32700 + i, f"合成の第{i + 1}版。")
            self.assertEqual(self.due(32700 + i)["status"], "progressed")
        self.assertEqual(case.slots(), 3)
        self.assertEqual(self.due(32710).get("lane"), "A")
        case.published(1, pid=2)
        self.assertEqual([self.due(at).get("lane") for at in (32711, 32712)], ["B", "C"])
        self.assertEqual(self.due(32768).get("edit_review_at"), support.MIDNIGHT + 32769)
        self.assertEqual(self.due(32769).get("lane"), "A")
        self.assertEqual(case.slots(), 4)
        self.assertEqual([f["evidence"] for f in case.published(3)["facts"] if f["source_key"] == 1],
                         ["合成の第10版。"])
        progress = state._latest(case.db, state.PROGRESS, 1)[0]
        self.assertFalse({"edit_turn", "edit_input", "edit_remaining"}.intersection(progress))


if __name__ == "__main__":
    unittest.main()
