"""Reproject legacy publications only while their stored quality evidence still holds."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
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
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import semantic_jev
import semantic_transport
import test_cloud_switch_settlement as settlement
import test_context_partial_ocr_counts as ocr
import test_context_pending_publication as publication


def local_answer(prompt, **kwargs):
    answers = {}
    for name, question in json.loads(prompt.rsplit("\nquestions:\n", 1)[1]).items():
        choices = question["criteria"]
        choice = next(option for option in ("supports", "omission_ok", "complete") if option in choices)
        answers[name] = dict(type="choice", choice=choice, confidence=1.0,
                             probabilities={item: float(item == choice) for item in choices})
    return json.dumps({"answers": answers})


class MigrationQuality(unittest.TestCase):
    def prepare(self, *, judge="jev"):
        case = publication.PendingPublication()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.cfg = case.fixture.cfg
        if judge == "jev":
            case.assert_published_once()
        else:
            self.enterContext(patch.object(semantic_jev, "api_key", return_value=None))
            if judge == "local":
                case.cfg["semantic"]["judge"] = "local"
                self.enterContext(patch.object(semantic_transport, "llm_chat", local_answer))
            case.cfg["cloud_llm"]["mode"] = "off"
            case.now += 4 * 3600
            for _ in range(12):
                result = case.step()
                if case.coverage()["complete"]:
                    break
            self.assertTrue(case.coverage()["complete"], result)
            meta = state._shown(case.db, 1)[1]
            if judge == "local":
                self.assertIsNone(meta.get("quality_audit_status"))
                self.assertTrue(case.db.execute("SELECT 1 FROM artifacts WHERE kind='semantic_usage' "
                    "AND model LIKE 'local-jev/%' AND json_extract(meta,'$.quality_request.audit_key')=?",
                    (meta["quality_audit_key"],)).fetchone())
            else:
                self.assertEqual(meta.get("quality_audit_status"), "SKIPPED")
                self.assertTrue(case.ledger.artifacts(state.QUALITY_SKIP))
        return case

    def legacy(self, case, *, local_generation=False):
        db = case.db
        view, coverage = readiness.context_view_read(db, 1, cfg=case.cfg)
        self.assertTrue(view and coverage["complete"])
        row, doc, meta = state._shown_row(db, 1)
        self.assertEqual(meta["publication_binding"]["method"], "pc154.r1")
        with db:
            db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.publication_binding') WHERE artifact_id=?", (row,))
        self.assertNotIn("publication_binding", state._shown(db, 1)[1])
        forbidden = [(case.fixture, "post"), (semantic_jev, "JevClient"),
                     (semantic_transport, "llm_chat"), (state.local_llm, "chat")]
        if not local_generation:
            forbidden.append((state.local_llm, "admitted_chat"))
        for obj, name in forbidden:
            guard = self.enterContext(patch.object(obj, name, side_effect=AssertionError("unexpected dispatch")))
            self.addCleanup(guard.assert_not_called)
        return doc, meta

    @staticmethod
    def evidence(case, *, include_slots=True):
        return [tuple(r) for r in case.db.execute(
            "SELECT * FROM artifacts WHERE kind GLOB 'cloud_*' OR kind GLOB 'semantic_*' "
            "OR kind GLOB 'patient_context_*quality*' OR kind IN (?,?,?) ORDER BY artifact_id",
            (quota.KIND if include_slots else None, state.SCAN, state.CHUNK))]

    def reproject(self, case, *, enable_cloud=False):
        doc, meta = self.legacy(case)
        if enable_cloud:
            self.assertIsNone(state._route(case.cfg, 1)["provider"])
            case.cfg["cloud_llm"]["mode"] = "on"
            self.assertIsNotNone(state._route(case.cfg, 1)["provider"])
            self.assertIsNotNone(readiness.context_view_input(case.db, 1, cfg=case.cfg))
        before = self.evidence(case)
        result = case.step()
        self.assertEqual((result.get("lane"), result.get("migration"), result["done"]),
                         ("A", "reproject", 1), result)
        after, saved = state._shown(case.db, 1)
        self.assertEqual(saved["publication_binding"]["method"], "pc154.r1")
        self.assertEqual(saved["publication_binding"]["sources"], meta["publication_binding"]["sources"])
        self.assertEqual(after["generated_at"], doc["generated_at"])
        self.assertEqual(after["facts"], doc["facts"])
        self.assertEqual(after["summary"], doc["summary"])
        for key in ("source_scope", "provenance", "quality_audit_key", "quality_audit_status"):
            self.assertEqual(saved.get(key), meta.get(key), key)
        self.assertTrue(self.evidence(case) == before, "reprojection changed usage, QA, sources or generation slots")
        view, coverage = readiness.context_view_read(case.db, 1, cfg=case.cfg)
        self.assertTrue(view and coverage["complete"] and coverage["publication_eligible"])
        self.assertEqual(view["coverage"]["unreflected"], 0)
        self.assertEqual(case.step()["done"], 0)
        self.assertEqual(self.evidence(case), before)

    def test_local_overview_across_cloud_enable(self):
        cloud = settlement.CloudSwitchSettlement()
        self.enterContext(cloud.callers("patient_context"))
        case = ocr.PartialOcrCounts()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.fixture = cloud
        case.cfg["cloud_llm"] = cloud.block
        cloud.block["mode"] = "off"
        cloud.cfg = case.cfg
        # A prior, unrelated source refusal makes the initial local audit mandatory.
        # Turning the cloud on then has no new source checks to schedule.
        case.cfg["semantic"] = {"mode": "assist", "judge": "local", "project_ids": [1]}
        self.enterContext(patch.object(semantic_jev, "api_key", return_value=None))
        self.enterContext(patch.object(semantic_transport, "llm_chat", local_answer))
        source = {"purpose": "source"}
        old = {k: state._digest(["older", k]) for k in ("audit_key", "input_key", "candidate_key", "failure_key")}
        case.ledger.artifact_add(state._quality_kind(state.QUALITY_FAIL, source), "{}", project_id=1,
                                 meta={**old, state.VERSION_KEY: state.CURRENT_VERSION})
        key, = case.attach(1, "合成の住居。")
        case.extract(key)
        for _ in range(12):
            if case.step()["status"] == "complete":
                break
        self.assertFalse(cloud.posts)
        self.assertTrue(case.ledger.artifacts(state._quality_kind(state.QUALITY_PASS, source)))
        doc, meta = self.legacy(case, local_generation=True)
        self.assertFalse(meta.get("quality_audit_key"))
        self.assertIsNone(state._route(case.cfg, 1)["provider"])
        before = self.evidence(case, include_slots=False)
        slots = case.ledger.artifacts(quota.KIND)
        cloud.block["mode"] = "on"
        self.assertIsNotNone(state._route(case.cfg, 1)["provider"])
        with patch.object(state.local_llm, "admitted_chat", wraps=case.answer) as local:
            case.now = doc["generated_at"] + quota.INTERVAL - 1
            waiting = case.step()
            self.assertEqual((waiting["done"], waiting.get("generation_reason")),
                             (0, "patient_context_generation_interval"), waiting)
            local.assert_not_called()
            self.assertEqual(case.ledger.artifacts(quota.KIND), slots)
            view = readiness.context_view_input(case.db, 1, cfg=case.cfg)
            self.assertEqual(view["summary"], doc["summary"])
            self.assertNotIn("publication_binding", state._shown(case.db, 1)[1])
            # step() advances the synthetic clock by 61 seconds.
            result = case.step()
            self.assertEqual((result.get("lane"), result.get("migration"), result["done"]),
                             ("A", "regenerate", 1), result)
            self.assertEqual(case.step()["done"], 0)
            local.assert_called_once()
            self.assertIn("reports", json.loads(local.call_args.args[1]))
        current, saved = state._shown(case.db, 1)
        self.assertEqual(saved["publication_binding"]["method"], "pc154.r1")
        self.assertGreater(current["generated_at"], doc["generated_at"])
        self.assertEqual(saved["provenance"]["backend"], "local")
        self.assertEqual(current["facts"], doc["facts"])
        self.assertEqual(len(case.ledger.artifacts(quota.KIND)), len(slots) + 1)
        self.assertEqual(self.evidence(case, include_slots=False), before)

    def test_valid_skip(self):
        self.reproject(self.prepare(judge="skipped"))

    def test_required_local_judge_pass(self):
        self.reproject(self.prepare(judge="local"))

    def test_required_pass(self):
        self.reproject(self.prepare())

    def test_valid_skip_across_cloud_enable(self):
        self.reproject(self.prepare(judge="skipped"), enable_cloud=True)

    def test_required_local_judge_pass_across_cloud_enable(self):
        self.reproject(self.prepare(judge="local"), enable_cloud=True)

    def check_missing_evidence(self, case, kind):
        _, meta = self.legacy(case)
        with case.db:
            changed = case.db.execute("DELETE FROM artifacts WHERE kind=? AND project_id=1 "
                "AND json_extract(meta,'$.audit_key')=?", (kind, meta["quality_audit_key"]))
            self.assertGreater(changed.rowcount, 0)
        before = self.evidence(case)
        self.assertIsNone(readiness.context_view_input(case.db, 1, cfg=case.cfg))
        result = case.step()
        self.assertEqual(result["done"], 0, result)
        self.assertNotIn("publication_binding", state._shown(case.db, 1)[1])
        self.assertIsNone(readiness.context_view_input(case.db, 1, cfg=case.cfg))
        self.assertEqual(self.evidence(case), before)

    def test_missing_answer_cannot_authorize_reprojection(self):
        self.check_missing_evidence(self.prepare(), state.QUALITY)

    def test_missing_skip_cannot_authorize_reprojection(self):
        self.check_missing_evidence(self.prepare(judge="skipped"), state.QUALITY_SKIP)

    def test_pass_revoked_on_another_connection_before_save(self):
        case = self.prepare()
        _, meta = self.legacy(case)
        path = case.db.execute("PRAGMA database_list").fetchone()[2]
        save = refresh._save_unit

        def revoke(unit, fd):
            with closing(sqlite3.connect(path, timeout=0)) as peer, peer:
                changed = peer.execute("DELETE FROM artifacts WHERE kind=? AND project_id=1 "
                    "AND json_extract(meta,'$.audit_key')=?", (state.QUALITY_PASS, meta["quality_audit_key"]))
                self.assertEqual(changed.rowcount, 1)
            return save(unit, fd)

        with patch.object(refresh, "_save_unit", side_effect=revoke) as saving:
            result = case.step()
        saving.assert_called_once()
        self.assertEqual(result["done"], 0, result)
        self.assertNotIn("publication_binding", state._shown(case.db, 1)[1])
        self.assertIsNone(readiness.context_view_input(case.db, 1, cfg=case.cfg))


if __name__ == "__main__":
    unittest.main()
