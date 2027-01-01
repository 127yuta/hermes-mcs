"""Recheck the original and patient after a local turn wait, using a temporary ledger only."""
from contextlib import closing, contextmanager, nullcontext
import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

import extract_llm_resident as resident
import llm_switch
import local_llm
import patient_context_quota as quota
import patient_context_refresh_readiness as readiness
import test_context_chat_revision_review as revisions
import test_context_publication_migration as publication


class LocalDispatchFence(unittest.TestCase):
    def setUp(self):
        self.real_chat = local_llm.chat
        self.real_admitted = local_llm.admitted_chat
        self.fixture = publication.PublicationMigration()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f = self.fixture.f

    def revoke(self):
        self.assertFalse(self.f.db.in_transaction)
        with closing(sqlite3.connect(self.f.path)) as db, db:
            self.assertEqual(db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=1").rowcount, 1)

    def overview(self):
        f = self.f
        f.post(1, 0)
        self.assertEqual([f.step()["lane"] for _ in range(2)], ["B", "C"])
        f.calls.clear()

    def slot(self):
        return json.loads(self.f.db.execute(
            "SELECT content FROM artifacts WHERE project_id=1 AND kind=? ORDER BY artifact_id DESC LIMIT 1",
            (quota.KIND,)).fetchone()[0])

    def after_probe(self):
        send = local_llm.formatted_chat

        def revoke_before_send(*args, **kwargs):
            self.revoke()
            return send(*args, **kwargs)

        with patch.object(local_llm, "formatted_chat", side_effect=revoke_before_send) as hook:
            result = self.f.step()
        hook.assert_called_once()
        self.assertEqual(self.f.calls, [])
        self.assertEqual(result["done"], 0)
        self.assertIsNone(readiness.context_view_input(self.f.db, 1, cfg=self.f.cfg))

    def test_local_migration_rechecks_access_after_the_format_probe(self):
        self.f.history(1)
        self.fixture.legacy(1)
        self.f.now += quota.INTERVAL
        self.after_probe()

    def test_resumed_local_overview_rechecks_access_after_the_format_probe(self):
        self.overview()
        with patch.object(local_llm, "admitted_chat", return_value={"status": 500}):
            self.assertEqual(self.f.step()["lane"], "A")
        previous = self.slot()
        self.f.open_ledger()
        self.f.now += 21600
        self.after_probe()
        self.assertEqual(self.slot()["input_key"], previous["input_key"])
        self.assertEqual(self.f.slots(), 1)
        self.assertNotEqual(self.slot()["state"], "released")

    def wire_attempt(self, *, invalidate=None):
        transport = Mock(return_value=(503, {}, b""))
        broker = Mock(routes={"mcs.patient_context": "backlog"})
        broker.acquire.return_value = {"admitted": True, "permit_id": 9}
        broker.sent.return_value = {"sent": True, "token": "synthetic"}

        @contextmanager
        def turn(deadline, minimum, slot, **kwargs):
            if invalidate:
                invalidate()
            yield slot

        with (patch.object(local_llm, "admitted_chat", self.real_admitted),
              patch.object(local_llm, "chat", self.real_chat),
              patch.object(local_llm, "_request_turn", turn),
              patch.object(local_llm, "scheduling_enabled", return_value=False),
              patch.object(local_llm, "_broker", return_value=broker),
              patch.object(local_llm, "bounded_request", transport),
              patch.object(llm_switch, "wire", lambda endpoint, body: nullcontext(body))):
            result = self.f.step()
        broker.sent.assert_called_once_with(9)
        self.assertEqual(transport.call_count, int(invalidate is None))
        if invalidate:
            broker.terminal.assert_called_once_with(9, "not_sent", proof="not_sent")
            broker.mark_unknown.assert_not_called()
            self.assertIsNone(readiness.context_view_input(self.f.db, 1, cfg=self.f.cfg))
        self.assertEqual(result["done"], 0)

    def test_local_overview_rechecks_access_after_obtaining_the_turn(self):
        self.overview()
        self.wire_attempt(invalidate=self.revoke)
        self.assertEqual(self.slot()["state"], "released")

    def test_local_scan_rechecks_access_after_obtaining_the_turn(self):
        self.f.post(1, 0)
        self.wire_attempt(invalidate=self.revoke)

    def test_unreadable_before_dispatch_does_not_strand_a_permit(self):
        self.overview()

        def stop():
            mock = self.enterContext(patch.object(resident, "load_config"))

            def unreadable_once():
                mock.side_effect = None
                mock.return_value = self.f.cfg
                raise OSError("unavailable")

            mock.side_effect = unreadable_once

        self.wire_attempt(invalidate=stop)
        self.assertEqual(self.slot()["state"], "released")

    def test_expiry_during_the_turn_wait_stops_the_displaced_revision(self):
        f = self.f
        f.ledger.ensure_patient(1)
        with f.db:
            f.db.execute("UPDATE patients SET project_type='medical' WHERE project_id=1")
        review = revisions.ChatRevisionReview()
        review.f = f
        review.displace()

        def expire():
            f.now += 86400

        self.wire_attempt(invalidate=expire)
        self.assertEqual(f.slots(), 1)
        self.assertFalse(review.gaps()["complete"])

    def test_unchanged_local_overview_reaches_the_transport_once(self):
        self.overview()
        self.wire_attempt()
        self.assertNotEqual(self.slot()["state"], "released")
