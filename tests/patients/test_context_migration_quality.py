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
    @staticmethod
    def require_source_audit(case):
        # An unrelated past source refusal requires local source QA even with cloud mode off.
        old = {k: state._digest(["older", k]) for k in ("audit_key", "input_key", "candidate_key", "failure_key")}
        case.ledger.artifact_add(state._quality_kind(state.QUALITY_FAIL, {"purpose": "source"}), "{}",
                                 project_id=1, meta={**old, state.VERSION_KEY: state.CURRENT_VERSION})

    def pending(self):
        case = publication.PendingPublication()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.cfg = case.fixture.cfg
        return case

    def prepare(self, *, judge="jev", audit_sources=False):
        case = self.pending()
        if judge == "jev":
            case.assert_published_once()
        else:
            self.enterContext(patch.object(semantic_jev, "api_key", return_value=None))
            if judge == "local":
                case.cfg["semantic"]["judge"] = "local"
                self.enterContext(patch.object(semantic_transport, "llm_chat", local_answer))
            case.cfg["cloud_llm"]["mode"] = "off"
            if audit_sources:
                self.require_source_audit(case)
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

    def remove_binding(self, db):
        row, doc, meta = state._shown_row(db, 1)
        self.assertEqual(meta["publication_binding"]["method"], "pc154.r1")
        with db:
            db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.publication_binding') WHERE artifact_id=?", (row,))
        self.assertNotIn("publication_binding", state._shown(db, 1)[1])
        return doc, meta

    def legacy(self, case, *, local_generation=False):
        view, coverage = readiness.context_view_read(case.db, 1, cfg=case.cfg)
        self.assertTrue(view and coverage["complete"])
        doc, meta = self.remove_binding(case.db)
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

    def finish_source_audits(self, case, count):
        previous = state._shown_row(case.db, 1)
        slots = case.ledger.artifacts(quota.KIND)
        summary = [row for row in self.evidence(case) if row[1].startswith("patient_context_summary_quality")]
        completed = 0
        with patch.object(semantic_transport, "llm_chat", side_effect=local_answer) as local:
            for _ in range(10):
                result = case.step()
                self.assertEqual(result.get("lane"), "C", result)
                if not result["done"]:
                    self.assertEqual(result.get("reason"), "source_quality_pending", result)
                completed += result["done"]
                self.assertEqual(state._shown_row(case.db, 1), previous)
                view = readiness.context_view_input(case.db, 1, cfg=case.cfg)
                self.assertEqual(view["summary"], previous[1]["summary"])
                self.assertEqual(case.ledger.artifacts(quota.KIND), slots)
                if completed == count:
                    break
            self.assertEqual(completed, count)
            self.assertEqual(local.call_count, 2 * count if case.cfg["semantic"]["judge"] == "local" else 0)
        self.assertEqual([row for row in self.evidence(case) if row[1].startswith("patient_context_summary_quality")],
                         summary)

    def reproject(self, case, *, enable_cloud=False, source_audits=0):
        doc, meta = self.legacy(case)
        if enable_cloud:
            self.assertIsNone(state._route(case.cfg, 1)["provider"])
            case.cfg["cloud_llm"]["mode"] = "on"
            self.assertIsNotNone(state._route(case.cfg, 1)["provider"])
            self.assertIsNotNone(readiness.context_view_input(case.db, 1, cfg=case.cfg))
            if source_audits:
                self.finish_source_audits(case, source_audits)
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
        stages = readiness.status(case.db, case.cfg)["migration"]
        self.assertEqual((stages["reproject"], stages["regenerate"]), (1, 0))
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
        case.cfg["semantic"] = {"mode": "assist", "judge": "local", "project_ids": [1]}
        self.enterContext(patch.object(semantic_jev, "api_key", return_value=None))
        self.enterContext(patch.object(semantic_transport, "llm_chat", local_answer))
        self.require_source_audit(case)
        key, = case.attach(1, "合成の住居。")
        case.extract(key)
        for _ in range(12):
            if case.step()["status"] == "complete":
                break
        self.assertFalse(cloud.posts)
        self.assertTrue(case.ledger.artifacts(state._quality_kind(state.QUALITY_PASS, {"purpose": "source"})))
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
        self.reproject(self.prepare(judge="skipped"), enable_cloud=True, source_audits=1)

    def test_required_local_judge_pass_across_cloud_enable(self):
        self.reproject(self.prepare(judge="local"), enable_cloud=True, source_audits=2)

    def test_previously_audited_sources_across_cloud_enable(self):
        self.reproject(self.prepare(judge="local", audit_sources=True), enable_cloud=True)

    def test_unanswered_private_candidate_blocks_migration_of_the_previous_overview(self):
        case = self.pending()
        started = case.now
        case.refuse_next = True
        result = case.step()
        self.assertEqual((result.get("lane"), result["done"], result.get("reason")),
                         ("A", 0, "summary_quality_unknown"), result)
        # Observe inside the 60-second hold. The fixture normally advances by 61 seconds.
        case.now = started + 1
        self.assertEqual(case.coverage()["quality"]["summary"], "held")
        self.remove_binding(case.db)
        shown = state._shown_row(case.db, 1)
        slots = case.ledger.artifacts(quota.KIND)
        for elapsed in range(1, 6):
            case.now = started + elapsed
            result = case.step()
            self.assertNotIn("migration", result)
            if result.get("lane") is None:
                self.assertEqual(result["done"], 0, result)
                break
            self.assertEqual(result["lane"], "C", result)
        else:
            self.fail("the pending overview did not wait after the source audit")
        self.assertEqual(state._shown_row(case.db, 1), shown)
        candidate, _ = state._overview_rows(case.db, 1)
        self.assertEqual(candidate[0], case.private)
        self.assertFalse(candidate[2]["published"])
        self.assertNotIn("publication_binding", candidate[2])
        self.assertEqual(case.ledger.artifacts(quota.KIND), slots)
        self.assertEqual(len(case.fixture.posts), case.posts)

    def check_missing_evidence(self, case, kind):
        _, meta = self.legacy(case)
        with case.db:
            changed = case.db.execute("DELETE FROM artifacts WHERE kind=? AND project_id=1 "
                "AND json_extract(meta,'$.audit_key')=?", (kind, meta["quality_audit_key"]))
            self.assertGreater(changed.rowcount, 0)
        before = self.evidence(case)
        self.assertIsNone(readiness.context_view_input(case.db, 1, cfg=case.cfg))
        started = case.now
        result = case.step()
        self.assertEqual(result["done"], 0, result)
        case.now = started + 1
        self.assertFalse(case.coverage()["publication_eligible"])
        if kind == state.QUALITY:
            self.assertEqual(case.coverage()["quality"]["summary"], "held")
        else:
            retry = state._latest(case.db, state.PROGRESS, 1)[0]["publication_migration"]
            self.assertEqual(retry["reason"], "readiness_unverified")
            self.assertGreater(retry["next_try"], case.now)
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
        remaining = self.evidence(case)

        def revoke(unit, fd):
            with closing(sqlite3.connect(path, timeout=0)) as peer, peer:
                removed, = peer.execute("DELETE FROM artifacts WHERE kind=? AND project_id=1 "
                    "AND json_extract(meta,'$.audit_key')=? RETURNING *",
                    (state.QUALITY_PASS, meta["quality_audit_key"])).fetchall()
                remaining.remove(removed)
            return save(unit, fd)

        with patch.object(refresh, "_save_unit", side_effect=revoke) as saving:
            result = case.step()
        saving.assert_called_once()
        self.assertEqual((result["status"], result["done"]), ("source_changed", 0), result)
        self.assertEqual(self.evidence(case), remaining)
        self.assertNotIn("publication_binding", state._shown(case.db, 1)[1])
        self.assertIsNone(readiness.context_view_input(case.db, 1, cfg=case.cfg))


if __name__ == "__main__":
    unittest.main()
