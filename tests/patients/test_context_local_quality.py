"""Separate a source audit requiring the local judge from a first, unjudged local scan."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from context_local_recovery_support import MODEL, run_step


def prior_refusal(ledger, cfg):
    """An earlier source failed QA. No answer or PASS is supplied for the new input."""
    from inference_version import CURRENT_VERSION, VERSION_KEY
    from patient_context_refresh_state import QUALITY_FAIL, _digest, _quality_kind

    previous = {k: _digest(["older", k]) for k in ("input_key", "candidate_key", "failure_key", "audit_key")}
    ledger.artifact_add(_quality_kind(QUALITY_FAIL, {"purpose": "source"}), "{}", project_id=1,
                        meta={VERSION_KEY: CURRENT_VERSION, **previous})


def check_pass(ledger, cfg):
    import semantic_policy
    import patient_context_refresh_sources as sources
    import patient_context_refresh_state as state
    import patient_context_quality_receipts as receipts

    policy, errors = semantic_policy.runtime_config(cfg)
    assert not errors
    ledger.db.execute("BEGIN")
    try:
        captured = sources._source_quality_capture(ledger.db, 1, cfg, 1, state._quality_assessment(policy))
        assert receipts._quality_passed(ledger.db, 1, captured["identity"])
    finally:
        ledger.db.rollback()


class LocalQuality(unittest.TestCase):
    def test_existing_source_refusal_requires_local_evidence_on_a_new_input(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            first = run_step(root, 0, posts=[(1, 1, "本人は合成の自宅で生活しています。")],
                             hook="test_context_local_quality.prior_refusal")
            second = run_step(root, 1)
            for page in (first, second):
                self.assertEqual(page["calls"].count("QA"), 1)
                self.assertEqual(page["outcomes"][-1]["reason"], "source_quality_pending")
                self.assertFalse(page["patients"]["1"]["coverage"]["complete"])
            step = run_step(root, 2)
            calls = first["calls"] + second["calls"] + step["calls"]
            self.assertEqual([calls.count(k) for k in ("extract", "B", "QA", "A")], [1, 1, 2, 1])
            self.assertEqual(step["patients"]["1"]["view"]["coverage"]["unreflected"], 0)
            self.assertTrue(step["patients"]["1"]["coverage"]["complete"])
            with closing(sqlite3.connect(root / "ledger.db")) as db:
                records = list(db.execute("SELECT model,meta FROM artifacts WHERE kind='semantic_usage'"))
                self.assertEqual(len(records), 2)
                self.assertTrue(all(model == f"local-jev/{MODEL}" and json.loads(meta)["judge_provider"] == "local"
                                    for model, meta in records))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM artifacts WHERE "
                    "kind='patient_context_source_quality_pass_v1'").fetchone()[0], 1)
            again = run_step(root, 30, hook="test_context_local_quality.check_pass")
            self.assertEqual(again["calls"], [])
            self.assertEqual(again["patients"]["1"]["pending"], dict.fromkeys("ABC", False))
            self.assertTrue(again["patients"]["1"]["coverage"]["publication_eligible"])
