"""Only the newest original bound to the linked karte can supply a current memo."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ledger import Ledger
from mcs_contract import UnreadPatient
import mcs_queries
import rollup


class RollupCurrentKarte(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.ledger = self.enterContext(closing(Ledger(str(path))))
        self.db = self.ledger.db

    def link(self, karte_id):
        self.ledger.save_patient(UnreadPatient(
            project_id=1, project_type="patient", patient_name="合成患者",
            disease="", station_name="", url="", karte_id=karte_id))

    def store(self, karte_id, text):
        self.ledger.karte_summary_store(1, karte_id, {
            "comment": "生活環境：" + text, "updated_at": "2026-01-01T09:00:00+09:00",
            "user": {"profession": "合成職種", "name": "合成記入者"}})

    def sources(self):
        return list(mcs_queries.patient_context_sources(self.db, 1, mid=0, cfg={}))

    def check_current(self, text, *, cached=None):
        result = (rollup.build_rollup(self.db, 1, cfg={}) if cached is None else
                  rollup.current_cached_refs(self.db, 1, cached, {}, cfg={}))
        memo = result["patient_context"]["memo"]
        summary = result["karte_summary"]
        if text is None:
            self.assertIsNone(summary)
            self.assertEqual(memo, {})
        else:
            self.assertEqual(summary, {
                "comment": "生活環境：" + text, "updated_at": "2026-01-01T09:00:00+09:00",
                "updater_profession": "合成職種", "empty": False,
                "fetched_at": self.ledger.karte_summary_current(1)["fetched_at"]})
            self.assertEqual([item["text"] for item in memo["living"]], [text])
        return result

    def test_switch_failed_fetch_and_return_keep_only_matching_history(self):
        self.link(10)
        self.store(10, "合成A。")
        cached = self.check_current("合成A。")
        original, = self.sources()
        self.link(20)
        self.check_current(None)
        self.check_current(None, cached=cached)
        self.assertEqual(self.sources(), [])
        self.ledger.karte_summary_failed(1)
        self.check_current(None)
        self.store(20, "合成B。")
        self.check_current("合成B。")
        self.link(10)
        self.check_current(None)
        self.assertEqual(self.sources(), [])
        self.assertIsNone(mcs_queries.patient_context_source(self.db, 1, original["source_key"], hydrate=False, cfg={}))
        self.store(10, "合成A再取得。")
        self.check_current("合成A再取得。")
        current, old = self.sources()
        self.assertFalse(current["historical"])
        self.assertEqual(old, {**original, "historical": True})

    def test_switch_back_preserves_only_already_superseded_history_until_refetch(self):
        self.link(10)
        self.store(10, "合成A初版。")
        self.store(10, "合成A改訂版。")
        latest, previous = self.sources()
        self.link(20)
        self.store(20, "合成B。")
        self.link(10)
        self.assertEqual(self.sources(), [previous])
        self.assertTrue(previous["historical"])
        self.assertEqual(mcs_queries.patient_context_source(self.db, 1, previous["source_key"], cfg={}), previous)
        self.ledger.karte_summary_store(1, 10, None)
        empty, old, oldest = self.sources()
        self.assertTrue(empty["empty"])
        self.assertFalse(empty["historical"])
        self.assertEqual(old, {**latest, "historical": True})
        self.assertEqual(oldest, previous)

    def test_same_karte_update_failed_refresh_and_empty(self):
        self.link(10)
        self.check_current(None)
        self.store(10, "合成旧版。")
        self.store(10, "合成新版。")
        self.ledger.karte_summary_failed(1)
        self.check_current("合成新版。")
        self.assertEqual([s["historical"] for s in self.sources()], [False, True])
        self.ledger.karte_summary_store(1, 10, None)
        result = rollup.build_rollup(self.db, 1, cfg={})
        self.assertTrue(result["karte_summary"]["empty"])
        self.assertEqual(result["patient_context"]["memo"], {})
        self.assertEqual([s["historical"] for s in self.sources()], [False, True, True])

    def test_missing_link_or_unverifiable_latest_id_never_selects_older_summary(self):
        self.ledger.ensure_patient(1)
        self.store(1, "合成A。")
        self.check_current(None)
        self.assertEqual(self.sources(), [])
        self.link(1)
        self.assertEqual(len(self.sources()), 1)
        for meta in ({}, {"karte_id": True}, {"karte_id": "1"}):
            with self.subTest(meta=meta):
                self.ledger.artifact_add("karte_summary", '{"comment":"生活環境：合成別記録。"}',
                                         project_id=1, meta=meta)
                self.check_current(None)
                self.assertEqual(self.sources(), [])

    def test_duplicate_karte_id_cannot_bind_even_if_last_value_matches(self):
        import extract_llm_context

        self.link(10)
        self.store(10, "合成A。")
        original, = self.sources()
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                            ('{"karte_id":20,"karte_id":10}', original["source_artifact_id"]))
        self.check_current(None)
        self.assertEqual(self.sources(), [])
        self.assertEqual(extract_llm_context._karte_block(self.db, 1, original["posted_at"]), "")
