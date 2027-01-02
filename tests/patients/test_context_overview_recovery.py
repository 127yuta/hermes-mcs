"""Damaged overview copies are rebuilt only from usable synthetic source evidence."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "mcs"), str(root / "tests/llm")]
    import _mcs_path  # noqa: F401

import patient_context_quota as quota
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import test_context_partial_ocr_counts as ocr
import test_context_pending_publication as publication


class OverviewRecovery(unittest.TestCase):
    def test_source_keys_use_the_original_source_contract(self):
        for key in (1, "karte:12", "attachment_ocr:2:1"):
            self.assertTrue(sources._valid_source_key(key))
        for key in (True, 1.0, 0, None, [], {}, "1", "karte:0", "attachment_ocr:2"):
            self.assertFalse(sources._valid_source_key(key))

    def local(self):
        fixture = ocr.PartialOcrCounts()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        key, = fixture.attach(1, "合成の住居。")
        fixture.extract(key)
        fixture.overview([key])
        for _ in range(5):
            if fixture.step()["status"] == "complete":
                break
        self.assertTrue(readiness.inference_coverage(fixture.db, 1, fixture.cfg)["complete"])
        return fixture

    def cloud(self, *, publish=True):
        fixture = publication.PendingPublication()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        if publish:
            fixture.assert_published_once()
        fixture.cfg = fixture.fixture.cfg
        return fixture

    def damage(self, db, field):
        row, doc, _ = state._overview_rows(db, 1)[0]
        broken = deepcopy(doc)
        if field == "summary":
            broken["summary"] = None
        elif field == "fact_ids":
            broken["summary"][0]["fact_ids"] = ["missing"]
        elif field == "duplicate":
            broken["summary"] = [doc["summary"][0]] * 2
        elif field == "surrogate":
            broken["facts"][0]["text"] = "\ud800"
        elif field == "source_key":
            broken["facts"][0]["source_key"] = []
        else:
            self.fail(field)
        with db:
            db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(broken), row))
        return doc

    def check_recovery(self, *, quality):
        for field in ("summary", "fact_ids", "source_key", "duplicate", "surrogate"):
            with self.subTest(field=field):
                self.doCleanups()
                fixture = self.cloud() if quality else self.local()
                db, cfg = fixture.db, fixture.cfg
                scan_sig = state._scan_sig(db, 1)
                slots = len(fixture.ledger.artifacts(quota.KIND))
                doc = self.damage(db, field)
                view, coverage = readiness.context_view_read(db, 1, cfg=cfg)
                self.assertIsNone(view)
                self.assertFalse(coverage["summary"]["current"])
                snapshot, _, pending = readiness._pending(db, 1, cfg, now=fixture.now)
                sends = len(fixture.fixture.posts) if quality else None
                judges = fixture.jev if quality else None
                result = fixture.step()
                self.assertEqual((snapshot["unfinished"], pending, result.get("lane"), result["done"]),
                                 (True, {"A": True, "B": False, "C": False}, "A", 1), result)
                if quality:
                    self.assertIsNone(readiness.context_view_input(db, 1, cfg=cfg))
                    result = fixture.step()
                    self.assertEqual((result.get("lane"), result["done"]), ("A", 1), result)
                    self.assertEqual((len(fixture.fixture.posts), fixture.jev), (sends, judges))
                view, coverage = readiness.context_view_read(db, 1, cfg=cfg)
                self.assertTrue(coverage["complete"])
                self.assertEqual(view["summary"], doc["summary"])
                self.assertEqual(state._scan_sig(db, 1), scan_sig)
                self.assertEqual(len(fixture.ledger.artifacts(quota.KIND)), slots)
                with patch.object(sources, "_hydrate_source_body", wraps=sources._hydrate_source_body) as hydrate:
                    self.assertEqual(fixture.step()["done"], 0)
                    hydrate.assert_not_called()

    def test_local_summary_recovers_from_the_ocr_scan(self):
        self.check_recovery(quality=False)

    def test_cloud_summary_waits_for_quality_before_republication(self):
        self.check_recovery(quality=True)

    def test_unencodable_text_invalidates_the_previous_quality_wait(self):
        fixture = self.cloud()
        fixture.remove_pass()
        with patch.object(publication.receipts, "_quality_answers_pass", return_value=False):
            held = fixture.step()
        self.assertEqual(held.get("reason"), "summary_quality_held", held)
        self.damage(fixture.db, "surrogate")
        self.assertIsNone(readiness.context_view_input(fixture.db, 1, cfg=fixture.cfg))
        result = fixture.step()
        self.assertEqual((result.get("lane"), result["done"]), ("A", 1), result)

    def test_private_rebuild_keeps_an_independent_publication(self):
        fixture = self.cloud(publish=False)
        before = state._shown_row(fixture.db, 1)
        self.assertEqual(before[0], fixture.shown)
        self.damage(fixture.db, "summary")
        result = fixture.step()
        self.assertEqual((result.get("lane"), result["done"]), ("A", 1), result)
        self.assertEqual(state._shown_row(fixture.db, 1), before)
        self.assertEqual(readiness.context_view_input(fixture.db, 1, cfg=fixture.cfg)["summary"], before[1]["summary"])

    def test_missing_ocr_evidence_waits_while_another_patient_can_finish_empty(self):
        fixture = self.local()
        db, cfg = fixture.db, fixture.cfg
        self.damage(db, "summary")
        fixture.attach(1, "合成の訂正後の記録。")
        fixture.ledger.ensure_patient(2)
        with db:
            db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=2")
        with patch.object(state.local_llm, "admitted_chat", side_effect=AssertionError("no evidence")):
            for _ in range(3):
                fixture.step()
                if state._shown(db, 2)[0]:
                    break
        self.assertIsNone(readiness.context_view_input(db, 1, cfg=cfg))
        self.assertIsNone(state._latest(db, state.KIND, 1)[0]["summary"])
        view, coverage = readiness.context_view_read(db, 2, cfg=cfg)
        self.assertTrue(coverage["complete"])
        self.assertEqual((view["facts"], view["summary"]), ([], []))
        self.assertEqual(view["facts_sig"], state._facts_sig([]))

    def test_losing_generation_claim_prevents_saving_a_rebuild(self):
        fixture = self.local()
        self.damage(fixture.db, "fact_ids")
        before = state._overview_rows(fixture.db, 1)
        owns = quota.owns
        with (patch.object(state.local_llm, "admitted_chat", wraps=fixture.answer) as chat,
              patch.object(quota, "owns", lambda *a, **kw: not chat.called and owns(*a, **kw))):
            result = fixture.step()
        self.assertTrue(chat.called)
        self.assertEqual(result["done"], 0)
        self.assertEqual(state._overview_rows(fixture.db, 1), before)
        self.assertIsNone(readiness.context_view_input(fixture.db, 1, cfg=fixture.cfg))


if __name__ == "__main__":
    unittest.main()
