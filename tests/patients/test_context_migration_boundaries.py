"""Exercise the publication handoff at its durable failure and concurrency boundaries."""
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

from adapters.common import envelopes
import extract_llm
import extract_llm_engine
import inference_baseline as baseline
from ledger import Ledger
from mcs_contract import Message
import mcs_requests
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import test_context_publication_migration as publication


class MigrationBoundaries(unittest.TestCase):
    def setUp(self):
        self.fixture = publication.PublicationMigration()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f = self.fixture.f

    def rows(self, kind):
        return [dict(row) for row in self.f.db.execute(
            "SELECT * FROM artifacts WHERE project_id=1 AND kind=? ORDER BY artifact_id", (kind,))]

    def legacy(self, count):
        self.f.history(count)
        self.f.now += quota.INTERVAL
        return self.fixture.legacy(1)

    def assert_copy(self, kind, original):
        copy, = self.rows(kind)
        envelope = json.loads(copy["meta"])
        for key in ("artifact_id", "kind", "project_id", "meta", "created_at"):
            self.assertEqual(envelope[key], original[key], key)
        for key in ("project_id", "message_id", "model", "content"):
            self.assertEqual(copy[key], original[key], key)

    def assert_previous_visible(self, previous):
        self.assertEqual(state._shown_row(self.f.db, 1), previous)
        view = self.f.published(len(previous[1]["facts"]))
        for key in ("summary", "generated_at", "as_of"):
            self.assertEqual(view[key], previous[1][key], key)
        progress = state._latest(self.f.db, state.PROGRESS, 1)[0]
        self.assertFalse(progress.get("failure") or progress.get("held"))
        return progress["publication_migration"]

    def phase(self):
        return readiness.inference_coverage(self.f.db, 1, self.f.cfg)["migration"]

    def resume(self, at, previous):
        f = self.f
        slots = self.rows(quota.KIND)
        claim = json.loads(slots[-1]["content"])
        calls = list(f.calls)
        f.now = at - 1
        waiting = f.step()
        self.assertEqual(waiting["done"], 0, waiting)
        if claim["state"] == "started":
            self.assertEqual(waiting["generation_reason"], "patient_context_generation_active")
        self.assertEqual(f.calls, calls)
        self.assertEqual(self.rows(quota.KIND), slots)
        self.assert_previous_visible(previous)
        f.open_ledger()
        f.now = at + 1
        result = f.step()
        self.assertEqual((result.get("lane"), result["done"], result.get("migration")),
                         ("A", 1, "regenerate"), result)
        current = self.rows(quota.KIND)
        self.assertEqual(current[:-1], slots[:-1])
        self.assertEqual(current[-1]["artifact_id"], slots[-1]["artifact_id"])
        completed = json.loads(current[-1]["content"])
        self.assertEqual(completed["input_key"], claim["input_key"])
        self.assertEqual((completed["state"], completed["resumes"]), ("complete", claim["resumes"] + 1))
        _, _, meta = state._shown_row(f.db, 1)
        self.assertEqual(meta["publication_binding"]["previous_id"], previous[0])
        self.assertEqual(meta["publication_binding"]["method"], "pc154.r1")
        self.assertEqual(self.phase()["state"], "current")
        self.assertNotIn("publication_migration", state._latest(f.db, state.PROGRESS, 1)[0])
        f.published(2)
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual(f.calls, calls + [("A", 2)])

    def test_aborted_history_insert_rolls_back_and_resumes_the_same_slot(self):
        f = self.f
        f.history(1)
        first, = self.rows(state.KIND)
        f.post(2, quota.INTERVAL + 100)
        self.assertEqual([f.step()["lane"] for _ in range(3)], ["B", "C", "A"])
        f.published(2)
        previous = self.fixture.legacy(1)
        second, = self.rows(state.KIND)
        self.assert_copy(baseline.OVERVIEW, first)
        saved_first = self.rows(baseline.OVERVIEW)
        f.now += quota.INTERVAL
        f.calls.clear()
        f.db.execute(f"""CREATE TEMP TRIGGER refuse_history BEFORE INSERT ON artifacts
            WHEN NEW.kind='{baseline.HISTORY_OVERVIEW}'
            BEGIN SELECT RAISE(ABORT, 'synthetic history failure'); END""")
        result = f.step()
        self.assertEqual((result["status"], result["done"], result.get("error")),
                         ("error", 0, "IntegrityError"), result)
        self.assertFalse(f.db.in_transaction)
        f.open_ledger()  # A new connection has no TEMP trigger.
        self.assertEqual(self.rows(state.KIND), [second])
        self.assertEqual(self.rows(baseline.OVERVIEW), saved_first)
        self.assertFalse(self.rows(baseline.HISTORY_OVERVIEW))
        retry = self.assert_previous_visible(previous)
        claim = json.loads(self.rows(quota.KIND)[-1]["content"])
        self.assertEqual((f.slots(), claim["state"], retry["reason"]), (3, "started", "processing"))
        self.assertEqual(self.phase(), {"state": "running", "reason": "processing", "next_try": retry["next_try"]})
        self.assertEqual(retry["input_key"], claim["input_key"])
        self.assertEqual(f.calls, [("A", 2)])
        self.resume(claim["lease_until"], previous)
        self.assertEqual(self.rows(baseline.OVERVIEW), saved_first)
        self.assert_copy(baseline.HISTORY_OVERVIEW, second)

    def test_duplicate_answer_keys_keep_the_old_publication_visible_until_retry(self):
        f = self.f
        previous = self.legacy(2)
        # Last-key-wins decoding would accept this otherwise complete selection.
        bad = {"status": 200, "finish_reason": "stop", "text": '{"fact_ids":[],"fact_ids":["1","2"]}'}
        with patch.object(state.local_llm, "admitted_chat", return_value=bad) as model:
            result = f.step()
        model.assert_called_once()
        self.assertEqual((result["done"], result.get("reason")), (0, "patient_context_invalid_response"), result)
        f.open_ledger()
        retry = self.assert_previous_visible(previous)
        self.assertEqual((retry["reason"], retry["previous_id"]), ("invalid_response", previous[0]))
        claim = json.loads(self.rows(quota.KIND)[-1]["content"])
        self.assertEqual((claim["state"], claim["input_key"]), ("failed", retry["input_key"]))
        self.assertEqual(self.phase(), {"state": "waiting", "reason": "invalid_response", "next_try": retry["next_try"]})
        self.assertGreater(retry["next_try"], f.now)
        self.assertFalse(self.rows(baseline.HISTORY_OVERVIEW))
        self.assertEqual(f.slots(), 3)
        self.resume(retry["next_try"], previous)

    def test_verified_empty_overview_is_reprojected_once_without_inference(self):
        f = self.f
        f.ledger.ensure_patient(1)
        f.ledger.save_messages([Message(1, 1, None, 1, "合成", "user", "", "",
            "2026-10-17T22:00:00+09:00", "<p></p>", "full", False, 0)])
        with f.db:
            f.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=1")
        self.assertEqual(f.step()["done"], 1)
        previous, doc, _ = self.fixture.legacy(1)
        self.assertEqual(f.published(0)["summary"], [])
        self.assertEqual(self.phase()["state"], "pending")
        f.open_ledger()
        result = f.step()
        self.assertEqual((result.get("lane"), result.get("migration"), result["done"]),
                         ("A", "reproject", 1), result)
        _, current, meta = state._shown_row(f.db, 1)
        binding = meta["publication_binding"]
        self.assertEqual((binding["previous_id"], binding["method"]), (previous, "pc154.r1"))
        self.assertEqual(current["generated_at"], doc["generated_at"])
        f.open_ledger()
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual(f.published(0)["summary"], [])
        self.assertEqual(self.phase()["state"], "current")
        self.assertEqual(readiness.inference_coverage(f.db, 1, f.cfg)["status"], "empty")
        self.assertEqual((f.calls, f.slots(), self.rows(state.SCAN)), ([], 0, []))

    def interleave(self, change):
        f = self.f
        save = refresh._save_unit
        committed = []

        def before_save(unit, fd):
            self.assertFalse(f.db.in_transaction)
            self.assertEqual(unit.migration, "regenerate")
            with closing(Ledger(f.path)) as peer:
                change(peer)
                self.assertFalse(peer.db.in_transaction)
            committed.append(state._shown_row(f.db, 1))
            return save(unit, fd)

        with patch.object(refresh, "_save_unit", side_effect=before_save) as saving:
            result = f.step()
        saving.assert_called_once()
        self.assertEqual(len(committed), 1, result)
        self.assertIn(result["status"], ("source_changed", "deferred"), result)
        self.assertEqual(result["done"], 0, result)
        f.open_ledger()
        self.assertEqual(state._shown_row(f.db, 1), committed[0])
        self.assertFalse(self.rows(baseline.HISTORY_OVERVIEW))
        self.assertEqual(f.calls, [("A", 2)])
        return readiness.context_view_input(f.db, 1, cfg=f.cfg)

    def test_chart_changed_before_save(self):
        self.legacy(2)

        def switch(peer):
            with peer.db:
                peer.db.execute("UPDATE patients SET karte_id=99 WHERE project_id=1")

        self.assertIsNone(self.interleave(switch))

    def test_access_revoked_before_save(self):
        self.legacy(2)

        def revoke(peer):
            with peer.db:
                peer.db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=1")

        self.assertIsNone(self.interleave(revoke))

    def report(self, peer):
        original, = peer.artifacts("extract_llm", message_id=1)
        ref = {"project_id": 1, "extract_ref": {"message_id": 1, "artifact_id": original["artifact_id"]}}
        request = envelopes.extract_feedback("synthetic-operator", ref, "patient_context", "合成の確認結果")
        self.assertEqual(mcs_requests.apply_command(peer, request, cfg=self.f.cfg)["outcome"], "applied")

    def test_confirmed_extraction_feedback_before_save(self):
        self.legacy(2)
        self.assertIsNone(self.interleave(self.report))
        self.assertEqual(len(self.rows("extract_feedback_v1")), 1)

    def test_correction_applied_after_confirmed_feedback_before_save(self):
        self.legacy(2)
        text, = self.f.db.execute("SELECT body_text FROM messages WHERE message_id=1").fetchone()
        corrected = {"category": "living", "text": text, "evidence": text, "subject": "patient"}

        def reextract(peer):
            self.report(peer)
            answer = {"summary": "合成の再確認結果", "symptoms": [], "patient_context": [corrected]}
            with patch.object(extract_llm_engine, "_llm_call", return_value=answer):
                self.assertEqual(extract_llm.run_pending(peer, limit=1, allow_cloud=False)["done"], 1)

        self.assertIsNone(self.interleave(reextract))
        feedback, = self.rows("extract_feedback_v1")
        fixed, = self.f.ledger.artifacts("extract_llm", message_id=1)
        self.assertEqual(json.loads(fixed["meta"])["human_fix"],
                         {"feedback_id": feedback["artifact_id"], "applied": True})
        item, = json.loads(fixed["content"])["patient_context"]
        self.assertEqual(item["evidence"], text)

    def test_in_place_publication_edit_wins_without_changing_the_row_id(self):
        previous, doc, _ = self.legacy(2)
        revised = list(reversed(doc["summary"]))
        self.assertNotEqual(revised, doc["summary"])

        def edit(peer):
            with peer.db:
                peer.db.execute("UPDATE artifacts SET content=json_set(content,'$.summary',json(?)) "
                                "WHERE artifact_id=?", (json.dumps(revised), previous))

        self.assertEqual(self.interleave(edit)["summary"], revised)


if __name__ == "__main__":
    unittest.main()
