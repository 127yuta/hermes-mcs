"""Recheck the original and patient after a local turn wait, using a temporary ledger only."""
from contextlib import closing, contextmanager, nullcontext
import json
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch

import extract_llm_resident as resident
import llm_switch
import local_llm
from mcs_util import ProviderSettingsUnreadable
import patient_context_quality_controller as controller
import patient_context_quality_receipts as receipts
import patient_context_quota as quota
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_unit as unit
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

    def wire_attempt(self, *, invalidate=None, repair=None):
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
            result = self.f.step() if repair is None else repair()
        broker.sent.assert_called_once_with(9)
        self.assertEqual(transport.call_count, int(invalidate is None))
        if invalidate:
            broker.terminal.assert_called_once_with(9, "not_sent", proof="not_sent")
            broker.mark_unknown.assert_not_called()
            self.assertIsNone(readiness.context_view_input(self.f.db, 1, cfg=self.f.cfg))
        if repair is None:
            self.assertEqual(result["done"], 0)
        else:
            self.assertEqual(result, ("deferred", None))

    def repair_attempt(self, invalidate):
        f = self.f
        f.post(1, 0)
        source, = sources._source_rows(f.db, 1, f.cfg, hydrate=True)
        identity = {"input_key": "a" * 64, "source_input_key": "b" * 64}
        captured = {"identity": identity, "sources": [source], "facts": []}
        deadline = time.monotonic() + 600

        def current(*_):
            return f.db.execute("SELECT fetch_state FROM patients WHERE project_id=1").fetchone()[0] != "forbidden"

        claim = receipts._quality_claim(f.ledger, 1, identity["input_key"], deadline, current)
        self.assertIsNotNone(claim)

        def repair():
            return controller._local_source_repair_step(
                f.ledger, 1, f.cfg, "2026-10-18", captured, claim, current, deadline, lambda: True, lambda: True,
                origin={"repair_backend": "local"}, binding={}, header=None, protected=[], codes=[])

        self.wire_attempt(invalidate=invalidate, repair=repair)
        self.assertEqual(f.slots(), 0)

    def test_source_repair_rechecks_access_after_obtaining_the_turn(self):
        self.repair_attempt(self.revoke)

    def test_source_repair_rechecks_the_quality_claim_after_obtaining_the_turn(self):
        def expire():
            self.f.now += 3600

        self.repair_attempt(expire)

    def test_current_source_repair_reaches_the_transport_once(self):
        self.repair_attempt(None)

    def test_local_overview_rechecks_access_after_obtaining_the_turn(self):
        self.overview()
        self.wire_attempt(invalidate=self.revoke)
        self.assertEqual(self.slot()["state"], "released")

    def test_local_scan_rechecks_access_after_obtaining_the_turn(self):
        self.f.post(1, 0)
        self.wire_attempt(invalidate=self.revoke)

    def reject_settings(self, owner, method, *, probe_sent=False):
        self.overview()
        real = getattr(owner, method)

        def deny(*args, **kwargs):
            with patch.object(resident, "load_config", side_effect=ProviderSettingsUnreadable("missing")) as read:
                outcome = real(*args, **kwargs)
            read.assert_called()
            return outcome

        def probe(*args, **kwargs):
            kwargs["error_out"]["sent"] = True
            return "schema"

        with (patch.object(owner, method, autospec=True, side_effect=deny) as hook,
              patch.object(local_llm, "cached_format", return_value=None if probe_sent else "schema"),
              patch.object(local_llm, "probe_format_cached", side_effect=probe) as probe_call):
            result = self.f.step()
        hook.assert_called_once()
        self.assertEqual(probe_call.call_count, int(probe_sent))
        self.assertEqual(self.f.calls, [])
        self.assertEqual(result["done"], 0)
        self.assertEqual(self.slot()["state"] == "released", not probe_sent)

    def test_unreadable_settings_at_first_local_check_release_the_new_slot(self):
        self.reject_settings(unit._Unit, "infer")
        self.f.open_ledger()
        progress, _ = state._latest(self.f.db, state.PROGRESS, 1)
        self.assertEqual(progress["wait_reason"], "patient_context_local_capacity")
        self.assertEqual(progress["next_try"], progress["last_attempt"] + 60)
        self.f.now = progress["next_try"] - 1
        self.assertEqual(self.f.step()["done"], 0)
        self.assertEqual(self.f.calls, [])
        self.f.open_ledger()  # A new worker sees the durable deadline without the previous idle pause.
        self.f.now = progress["next_try"]
        self.assertEqual(self.f.step()["done"], 1)
        self.f.published(1)
        self.assertEqual(self.f.calls, [("A", 1)])

    def test_unreadable_settings_before_local_overview_admission_release_new_slot(self):
        self.reject_settings(controller, "_summary")

    def test_unreadable_settings_at_cached_format_preparation_release_new_slot(self):
        self.reject_settings(local_llm, "formatted_chat")

    def test_unreadable_settings_after_a_sent_probe_preserve_the_slot(self):
        self.reject_settings(local_llm, "formatted_chat", probe_sent=True)

    def test_unreadable_before_dispatch_does_not_strand_a_permit(self):
        self.fail_read_before_dispatch(OSError)

    def test_provider_settings_failure_does_not_strand_a_permit(self):
        self.fail_read_before_dispatch(ProviderSettingsUnreadable)

    def fail_read_before_dispatch(self, error):
        self.overview()

        def stop():
            mock = self.enterContext(patch.object(resident, "load_config"))

            def unreadable_once():
                mock.side_effect = None
                mock.return_value = self.f.cfg
                raise error("unavailable")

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
