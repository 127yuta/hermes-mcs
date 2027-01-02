"""A publication remains usable only on its own, still verifiable evidence."""
import json
import sqlite3
import unittest
from unittest.mock import patch

import inference_baseline as baseline
import patient_context_quality_controller as controller
import patient_context_refresh_readiness as readiness
import patient_context_refresh_selection as selection
import patient_context_refresh_state as state
import patient_context_status as status
import test_context_pending_publication as pending
import test_context_ready_edit as resident


class PublicationHandoff(unittest.TestCase):
    def local(self):
        f = resident.ReadyEdit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.history(2)
        f.post(3, 21800)
        self.assertEqual([f.step()["lane"] for _ in range(2)], ["B", "C"])
        return f

    def test_previous_publication_changed_under_newer_progress_fences_commit(self):
        f = self.local()
        prior_id, doc, _ = state._shown_row(f.db, 1)

        def update(*args, **kwargs):
            reply = f.answer(*args, **kwargs)
            self.assertFalse(f.db.in_transaction)
            with sqlite3.connect(f.path, timeout=0) as other:
                other.execute("UPDATE artifacts SET content=json_set(content, '$.generated_at', ?) "
                              "WHERE artifact_id=?", (doc["generated_at"] + 1, prior_id))
            other.close()
            return reply

        with patch.object(state.local_llm, "admitted_chat", update):
            result = f.step()
        self.assertEqual((result["status"], result["done"]), ("source_changed", 0))
        f.open_ledger()
        self.assertEqual(state._shown_row(f.db, 1)[0], prior_id)
        self.assertEqual(self.view(f)["generated_at"], doc["generated_at"] + 1)

    def view(self, f, pid=1):
        return readiness.context_view_input(f.db, pid, cfg=f.cfg)

    def test_accounting_cannot_destroy_displaced_publication_before_commit(self):
        f = self.local()
        previous = state._shown_row(f.db, 1)
        f.db.execute(f"""CREATE TEMP TRIGGER damage_archive AFTER INSERT ON artifacts
            WHEN NEW.kind='{state.PROGRESS}' AND NEW.project_id=1
            BEGIN DELETE FROM artifacts WHERE kind='{baseline.HISTORY_OVERVIEW}'; END""")
        try:
            result = f.step()
        except RuntimeError as error:
            self.assertEqual(str(error), "inference_baseline_unverified")
        else:
            self.assertEqual(result["done"], 0)
        f.open_ledger()
        self.assertEqual(state._shown_row(f.db, 1), previous)
        self.assertEqual(self.view(f)["coverage"]["unreflected"], 1)
        self.assertEqual(f.slots(), 3)

    def test_only_the_live_publication_is_considered_behind_two_candidates(self):
        f = self.local()
        prior_id, doc, meta = state._shown_row(f.db, 1)
        before = status.recorded_times(f.db, 1)
        self.assertIsNotNone(before["published"])
        with f.db:
            for _ in range(2):
                f.ledger.artifact_add_tx(state.KIND, json.dumps(doc), project_id=1,
                                         meta={**meta, "published": False})
        self.assertEqual(state._shown_row(f.db, 1)[0], prior_id)
        times = status.recorded_times(f.db, 1)
        self.assertEqual(times["published"], before["published"])
        self.assertGreater(times["generated"], times["published"])
        self.assertEqual(self.view(f)["coverage"]["unreflected"], 1)
        with f.db:
            f.db.execute("UPDATE messages SET body_text='訂正',content_hash='changed' WHERE message_id=2")
        self.assertIsNone(self.view(f))

    def test_recorded_publication_time_does_not_cross_an_unknown_predecessor(self):
        f = self.local()
        _, doc, meta = state._shown_row(f.db, 1)
        with f.db:
            for flag in (None, False, False):
                f.ledger.artifact_add_tx(state.KIND, json.dumps(doc), project_id=1,
                                         meta={**meta, "published": flag})
        self.assertIsNone(status.recorded_times(f.db, 1)["published"])
        self.assertIsNone(self.view(f))

    def test_an_addition_cannot_replace_the_previous_cohort_with_a_different_subset(self):
        f = self.local()
        before = state._shown_row(f.db, 1)
        # A delayed dependency temporarily narrows the proposed overview to a different pair.
        with patch.object(selection, "_summary_keys", return_value=[2, 3]):
            f.step()
        self.assertEqual(state._shown_row(f.db, 1)[0], before[0])
        self.assertEqual(self.view(f)["coverage"]["unreflected"], 1)
        self.assertEqual(f.slots(), 2)
        f.open_ledger()  # A fresh worker is not subject to the previous pass's idle pause.
        self.assertEqual(f.step()["lane"], "A")
        f.published(3)

    def test_rejected_addition_does_not_revoke_an_independent_verified_overview(self):
        f = pending.PendingPublication()
        self.addCleanup(f.doCleanups)
        f.setUp()
        cfg = f.fixture.cfg
        before = readiness.context_view_input(f.db, 1, cfg=cfg)
        self.assertEqual(before["coverage"]["unreflected"], 1)
        with patch.object(controller, "_quality_step", return_value=("failed", None)):
            for _ in range(6):
                if f.step().get("reason") == "summary_quality_failed":
                    break
            else:
                self.fail("no refusal")
        self.assertEqual(state._shown_row(f.db, 1)[0], f.shown)
        self.assertEqual(readiness.context_view_input(f.db, 1, cfg=cfg), before)
        with f.db:
            f.db.execute("DELETE FROM artifacts WHERE kind=? AND project_id=1", (state.QUALITY_PASS,))
        self.assertIsNone(readiness.context_view_input(f.db, 1, cfg=cfg))
