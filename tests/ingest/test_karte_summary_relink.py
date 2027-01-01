"""Deep collection binds only the newest synthetic summary to the current karte."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

import collection_stages
from ledger import Ledger
from ledger_karte_summary import KARTE_SUMMARY_BACKOFF_S, KARTE_SUMMARY_REFRESH_S
from mcs_contract import UnreadPatient


class KarteSummaryRelink(unittest.TestCase):
    def setUp(self):
        self.now = 1790000000.0
        self.enterContext(patch("time.time", lambda: self.now))
        path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.ledger = self.enterContext(closing(Ledger(str(path))))
        self.db = self.ledger.db
        self.adapter = Mock()
        self.adapter.fetch_memo_summary.side_effect = lambda kid: {"comment": f"合成 {kid}"}
        self.link(10)
        self.ledger.karte_summary_store(1, 10, {"comment": "合成 10"})

    def link(self, karte_id, pid=1):
        self.ledger.upsert_patient_info(UnreadPatient(
            project_id=pid, project_type="patient", patient_name="合成患者",
            disease="", station_name="", url="", karte_id=karte_id))

    def collect(self, *, deep=True, margin=300):
        self.adapter.reset_mock()
        result = {}
        collection_stages.stage_karte_summary(
            self.adapter, self.ledger, result, time.monotonic() + margin, jobs_only=deep)
        calls = [c.args[0] for c in self.adapter.fetch_memo_summary.call_args_list]
        self.assertEqual(result["karte_summary"]["fetched"], len(calls))
        self.assertFalse(result["karte_summary"]["errors"])
        return calls

    def test_switch_and_return_fetch_once_without_new_chat(self):
        for kid in (20, 10):
            self.link(kid)
            self.assertEqual(self.ledger.karte_summary_due(), [])
            self.assertEqual(self.collect(deep=False), [])
            self.assertEqual(self.ledger.karte_summary_missing(1), [1])
            self.assertEqual(self.ledger.karte_summary_stale(1), [])
            self.assertEqual(self.collect(), [kid])
            self.assertEqual(self.collect(), [])
        self.link(10)
        self.now += KARTE_SUMMARY_REFRESH_S - 1
        self.assertEqual(self.collect(), [])
        self.now += 1
        self.assertEqual(self.collect(), [10])

    def test_switch_respects_backoff_archive_and_removed_link(self):
        self.link(20)
        self.ledger.karte_summary_failed(1)
        self.now += KARTE_SUMMARY_BACKOFF_S
        self.assertEqual(self.collect(), [])
        self.now += 1
        with self.db:
            self.db.execute("UPDATE patients SET is_archived=1")
        self.assertEqual(self.collect(), [])
        with self.db:
            self.db.execute("UPDATE patients SET is_archived=0,karte_id=NULL")
        self.assertEqual(self.collect(), [])
        self.link(20)
        self.assertEqual(self.collect(), [20])
        self.assertEqual(self.collect(), [])

    def test_switch_respects_background_limit_and_deadline(self):
        for pid in range(1, 12):
            if pid > 1:
                self.link(pid * 10, pid)
                self.ledger.karte_summary_store(pid, pid * 10, None)
            self.link(pid * 10 + 1, pid)
        self.assertEqual(self.collect(), list(range(11, 102, 10)))
        self.assertEqual(self.collect(margin=1), [])
        self.assertEqual(self.ledger.karte_summary_due(), [11])
        self.assertEqual(self.collect(), [111])
        self.assertEqual(self.collect(), [])

    def test_switch_defers_after_twelve_due_gets(self):
        self.link(20)
        for pid in range(2, 14):
            self.link(pid * 100, pid)
            self.ledger.karte_summary_store(pid, pid * 100, None)
            self.ledger.karte_summary_mark_due(pid)
        self.assertEqual(self.collect(), list(range(200, 1301, 100)))
        self.assertEqual(self.ledger.karte_summary_due(), [1])
        self.assertEqual(self.collect(), [20])
        self.assertEqual(self.collect(), [])

    def test_unbound_latest_has_priority_over_daily_refresh(self):
        self.now += KARTE_SUMMARY_REFRESH_S
        self.link(20, 2)
        self.ledger.karte_summary_store(2, 20, None)
        self.link(30, 2)
        self.assertEqual(self.collect(), [30, 10])
        self.assertEqual(self.collect(), [])

    def test_return_without_intermediate_fetch_requires_one_deep_get(self):
        import mcs_queries
        import notify_digest
        import notify_patient_summary
        import read_model

        def digest():
            return str(notify_digest.build(self.db, {}, self.now - 1, self.now + 1, snapshot_data={}))

        def boundaries():
            return list(self.db.execute(
                "SELECT content,meta FROM artifacts WHERE kind='karte_summary' AND content='null'"))

        original = tuple(mcs_queries.karte_summary_row(self.db, 1))
        self.link(20)
        self.assertEqual(boundaries(), [])
        self.link(10)
        self.link(10)
        self.link(20)
        self.link(10)
        boundary, = boundaries()
        self.assertIsNone(json.loads(boundary["content"]))
        self.assertEqual(json.loads(boundary["meta"]), {"reason": "karte_relinked"})
        self.assertNotIn("連携サマリー更新", digest())
        self.assertEqual(read_model._project_metadata(self.db, "detail", 1, None)["records"][0]["state"],
                         "unknown")
        self.assertIsNone(self.ledger.karte_summary_current(1))
        self.assertIsNone(mcs_queries.karte_summary_current(self.db, 1, karte_id=10))
        self.assertEqual(list(mcs_queries.patient_context_sources(self.db, 1, mid=0, cfg={})), [])
        self.assertEqual(notify_patient_summary.karte_summary_status(self.db, 1)["state"], "unknown")
        self.assertEqual(self.ledger.karte_summary_missing(10), [1])
        self.assertEqual(self.collect(deep=False), [])
        self.assertEqual(self.collect(), [10])
        self.assertEqual(self.collect(), [])
        self.assertIn("連携サマリー更新", digest())
        current, previous = mcs_queries.patient_context_sources(self.db, 1, mid=0, cfg={})
        self.assertFalse(current["historical"])
        self.assertTrue(previous["historical"])
        self.assertEqual(previous["source_artifact_id"], original[0])
        self.assertEqual(tuple(self.db.execute(
            "SELECT artifact_id,content,meta FROM artifacts WHERE artifact_id=?", (original[0],)).fetchone()),
            original)
        self.link(20)
        self.link(10)
        self.assertEqual(len(boundaries()), 2)
        self.assertEqual(self.collect(), [10])
        self.assertEqual(self.collect(), [])

    def test_same_original_only_advances_fetch_time(self):
        import mcs_queries

        before = mcs_queries.karte_summary_row(self.db, 1)
        self.now += KARTE_SUMMARY_REFRESH_S
        self.assertEqual(self.collect(), [10])
        after = mcs_queries.karte_summary_row(self.db, 1)
        self.assertEqual(before["artifact_id"], after["artifact_id"])
        self.assertEqual(before["content"], after["content"])
        self.assertEqual(json.loads(after["meta"]), {**json.loads(before["meta"]), "fetched_at": self.now})
        self.assertEqual(self.collect(), [])

    def test_return_boundary_and_link_roll_back_together(self):
        self.link(20)
        before = self.ledger.artifacts("karte_summary", project_id=1)
        with patch.object(self.ledger, "bump_inference_source_epoch_tx", side_effect=RuntimeError("synthetic")):
            with self.assertRaisesRegex(RuntimeError, "synthetic"):
                self.link(10)
        self.assertEqual(self.ledger.karte_id(1), 20)
        self.assertEqual(self.ledger.artifacts("karte_summary", project_id=1), before)
        self.assertFalse(self.db.in_transaction)

    def test_duplicate_link_cannot_stop_refetch_or_next_project(self):
        self._assert_duplicate_link_recovers(r'{"karte_id":10,"karte_id":"\ud800"}')

    def test_duplicate_overflow_cannot_stop_refetch_or_next_project(self):
        self._assert_duplicate_link_recovers('{"karte_id":10,"karte_id":1e999}')

    def _assert_duplicate_link_recovers(self, raw):
        import inference_dependency_loss as loss
        import mcs_queries
        import original_source_keys

        self.link(20, 2)
        row = mcs_queries.karte_summary_row(self.db, 1)
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (raw, row["artifact_id"]))
        self.assertEqual(self.collect(), [10, 20])
        self.assertEqual(self.collect(), [])
        self.assertFalse(self.ledger.karte_summary_store(1, 10, {"comment": "合成 10"}))
        self.assertEqual(len(self.ledger.artifacts("karte_summary", project_id=1)), 2)
        self.assertEqual(len(self.ledger.artifacts("karte_summary", project_id=2)), 1)
        old = self.db.execute("SELECT content,meta FROM artifacts WHERE artifact_id=?",
                              (row["artifact_id"],)).fetchone()
        self.assertEqual(tuple(old), (row["content"], raw))
        for pid in (1, 2):
            self.assertIsNotNone(mcs_queries.karte_summary_current(self.db, pid, karte_id=pid * 10))
            self.assertTrue(loss.read(self.db, pid)["complete"])
        key = f'karte:{row["artifact_id"]}'
        self.assertIsNone(original_source_keys.source(self.db, 1, key))
        self.assertIsNone(original_source_keys.binding(self.db, 1, key))

    def test_invalidated_original_does_not_clear_a_recorded_gap(self):
        import inference_dependency_loss as loss
        import mcs_queries

        aid = mcs_queries.karte_summary_row(self.db, 1)["artifact_id"]
        self.ledger.karte_summary_store(1, 10, {"comment": "合成の更新"})
        before = loss.read(self.db, 1)
        self.assertEqual(before["coverage"]["repairable"], 1)
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                            ('{"karte_id":10,"karte_id":10}', aid))
        after = loss.read(self.db, 1)
        self.assertFalse(after["complete"])
        self.assertEqual(after["signature"], before["signature"])
        self.assertEqual(after["blocked_sources"], [f"karte:{aid}"])
        self.assertEqual(after["coverage"], {
            "terminal": 1, "repairable": 0, "reasons": {"historical_original_body_unavailable": 1}})

    def test_ambiguous_link_neither_supersedes_nor_hides_valid_dependency(self):
        import inference_dependency_loss as loss
        import mcs_queries
        from mcs_values import payload_hash
        import original_source_keys

        first = mcs_queries.karte_summary_row(self.db, 1)
        key = f'karte:{first["artifact_id"]}'
        expected = payload_hash(["karte-source/v1", 1, first["artifact_id"],
                                 payload_hash(json.loads(first["content"])), 10])
        for raw in ('{"karte_id":10,"karte_id":20}', '{"karte_id":20,"karte_id":10}',
                    '{"karte_id":10.0}', '{"karte_id":"10"}', '{"karte_id":10,"karte_id":10}'):
            with self.subTest(raw=raw):
                aid = self.ledger.artifact_add("karte_summary", first["content"], project_id=1)
                with self.db:
                    self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (raw, aid))
                self.assertTrue(loss.read(self.db, 1)["complete"])
                self.assertIsNone(original_source_keys.binding(self.db, 1, f"karte:{aid}"))
        self.assertEqual(list(mcs_queries.patient_context_sources(self.db, 1, mid=0, cfg={})), [])
        with self.db:
            self.db.execute("BEGIN")
            snapshot = loss.capture_current_karte_tx(self.db, 1)
            self.assertEqual(snapshot["source_key"], key)
            self.assertEqual(snapshot["gaps"][0]["binding"], expected)
        self.assertEqual(self.collect(), [10])
        self.assertEqual(original_source_keys.binding(self.db, 1, key), expected)
        self.assertEqual(loss.read(self.db, 1)["coverage"], {
            "terminal": 0, "repairable": 1, "reasons": {"retained_karte_requires_audit": 1}})
        self.link(20)
        self.assertEqual(original_source_keys.binding(self.db, 1, key), expected)
        with self.db:
            self.db.execute("BEGIN")
            self.assertIsNone(loss.capture_current_karte_tx(self.db, 1))
