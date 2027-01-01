"""Check correction wait times across actual resident and patient read paths."""
import unittest
from unittest.mock import patch

import patient_context_refresh_readiness as readiness
import patient_context_refresh_selection as selection
import patient_context_refresh_state as state
import patient_context_status as status
import test_context_ready_edit as fixture


class WaitStatus(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.ReadyEdit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.history()

    def read(self, pid=1):
        f = self.f
        info = readiness.inference_coverage(f.db, pid, cfg=f.cfg)
        return status.freshness(f.db, pid, {"project_id": pid, "coverage": {"inference": info}}, now=f.now)

    def test_only_an_actionable_last_slot_shows_its_patient_specific_wait(self):
        f = self.f
        self.assertNotIn("edit_wait", self.read())
        f.post(1, 32700, fixture.EDIT)
        self.assertNotIn("edit_wait", self.read())
        self.assertEqual([f.step()["lane"] for _ in range(2)], ["B", "C"])
        waiting = f.step()
        self.assertEqual(waiting["edit_review_at"], fixture.MIDNIGHT + 32760)
        f.open_ledger()
        before = f.db.total_changes
        clocks = self.read()
        self.assertEqual(clocks.get("edit_wait"), {"last_edit_at": fixture.MIDNIGHT + 32700,
                                                  "edit_review_at": waiting["edit_review_at"]})
        self.assertEqual(clocks["next_generation"]["state"], "open")
        self.assertEqual(f.db.total_changes, before)
        f.now = waiting["edit_review_at"]
        self.assertNotIn("edit_wait", self.read())
        self.assertEqual(f.step()["lane"], "A")
        self.assertNotIn("edit_wait", self.read())
        f.published(3)

    def test_automatic_mode_without_an_explicit_key_uses_the_local_wait(self):
        f = self.f
        f.post(1, 32700, fixture.EDIT)
        with patch.dict(f.cfg, cloud_llm={}), patch.object(fixture.extract_llm, "_cloud_mode", return_value="off"):
            self.assertEqual([f.step()["lane"] for _ in range(2)], ["B", "C"])
            wait = f.step()
            self.assertIn("edit_review_at", wait)
            self.assertEqual(selection.edit_wait_for_patient(f.db, 1, f.cfg, now=f.now),
                             {"last_edit_at": fixture.MIDNIGHT + 32700, "edit_review_at": wait["edit_review_at"]})
            self.assertIn("edit_wait", self.read())

    def test_damaged_overview_cannot_establish_an_edit(self):
        f = self.f
        f.post(1, 32700, fixture.EDIT)
        snap = readiness._pending(f.db, 1, f.cfg, now=f.now)[0]
        doc, meta = state._shown(f.db, 1)
        self.assertTrue(selection._corrections(f.db, 1, snap, (doc, meta), now=f.now))
        for facts in (None, [None], [{"source_key": []}], [{"source_key": True}]):
            self.assertEqual(selection._corrections(f.db, 1, snap, ({**doc, "facts": facts}, meta), now=f.now), {})
