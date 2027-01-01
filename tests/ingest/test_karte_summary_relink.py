"""Deep collection binds only the newest synthetic summary to the current karte."""
from contextlib import closing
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
