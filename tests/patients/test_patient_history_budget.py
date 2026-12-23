"""Only inert comparison copies are outside the row and byte budgets of live patient reads."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import care_event_sources as events
import inference_baseline as baseline
from ledger import Ledger
import mcs_contract
import measurement_reader as measurements
import office_report
from patient_artifact_scope import PATIENT_ARTIFACTS, POST_ARTIFACTS


class PatientHistoryBudget(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ledger = Ledger(str(Path(temp.name) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.ledger.ensure_patient(1)
        self.ledger.save_messages([mcs_contract.Message(
            message_id=11, project_id=1, parent_id=None, sender_id=1, sender_name="synthetic",
            sender_type="user", profession="", organization="", posted_at="2026-01-01T00:00:00+09:00",
            body_html="合成の投稿", body_state="full", is_unread=False, reply_count=0)])
        self.db = self.ledger.db
        self.db.execute("BEGIN")

    def budgets(self):
        before = self.db.total_changes
        scope = [measurements.read_measurements(self.db, 1, cfg={}, message_id=mid)["coverage"]["reader_state"]
                 for mid in (None, 11)]
        scope.append(events.collect(self.db, 1, cfg={})["coverage"]["resource_state"])
        self.assertEqual(self.db.total_changes, before)
        self.assertTrue(self.db.in_transaction)
        return scope

    def test_history_does_not_hide_an_existing_patient_or_post_at_the_limit(self):
        for kind in ("extract_v1", None, "inference_baseline_future"):
            self.ledger.artifact_add_tx(kind, "{}", project_id=None, message_id=11)
        with patch.object(measurements, "_MAX_ROWS", 3), patch.object(events, "_MAX_PREFLIGHT_ROWS", 3):
            self.assertEqual(self.budgets(), ["bounded"] * 3)
            for kind in baseline.KINDS:
                self.ledger.artifact_add_tx(kind, "{}", project_id=1,
                                            message_id=None if kind == baseline.OVERVIEW else 11)
            self.assertEqual(self.budgets(), ["bounded"] * 3)
            self.ledger.artifact_add_tx("another_kind", "{}", project_id=1, message_id=11)
            self.assertEqual(self.budgets(), ["resource_limit", "resource_limit", "row_limit"])

    def test_oversize_history_is_ignored_but_unrecognized_artifacts_are_still_bounded(self):
        oversized = "x" * (measurements._MAX_FIELD_BYTES + 1)
        self.ledger.artifact_add_tx(baseline.EXTRACTION, oversized, project_id=1, message_id=11)
        self.assertEqual(self.budgets(), ["bounded"] * 3)
        self.ledger.artifact_add_tx(None, oversized, project_id=None, message_id=11)
        self.assertEqual(self.budgets(), ["resource_limit", "resource_limit", "oversize_or_nul"])

    def test_post_lookup_stays_indexed(self):
        for scope, params in ((PATIENT_ARTIFACTS, (1, 1)), (POST_ARTIFACTS, (1, 11))):
            plan = [row[3] for row in self.db.execute(
                f"EXPLAIN QUERY PLAN SELECT sum(octet_length(content)) FROM artifacts WHERE {scope}", params)]
            self.assertFalse(any(step in ("SCAN artifacts", "SCAN a") for step in plan), plan)
            self.assertTrue(any(step.startswith("SEARCH a USING") and "message_id=?" in step
                                for step in plan), plan)

    def test_an_archive_copy_is_not_a_generation_on_the_original_reporting_day(self):
        def generated():
            r = office_report.Report((date(2026, 1, 1), date(2026, 1, 1)), None, None)
            office_report.system(r, self.db, r.hi)
            return dict(r.sections["解析記録・作成日基準"])["全生成記録"]
        with patch("inflow_stats._card_confirmation", return_value={}):
            self.db.execute("INSERT INTO artifacts(kind,created_at) VALUES('extract_llm',1767225600)")
            self.assertEqual(generated(), 1)
            self.db.executemany("INSERT INTO artifacts(kind,created_at) VALUES(?,1767225600)",
                                [(kind,) for kind in baseline.KINDS])
            self.assertEqual(generated(), 1)
            self.db.execute("INSERT INTO artifacts(kind,created_at) VALUES(NULL,1767225600)")
            self.assertEqual(generated(), 2)
