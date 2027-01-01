"""Only the newest original bound to the linked karte can supply a current memo."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ledger import Ledger
from mcs_contract import Message, UnreadPatient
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
        return self.ledger.karte_summary_store(1, karte_id, {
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

    def check_refetch(self, kind, value):
        from semantic_scheduler_state import _sched_state, _sched_write

        def rows():
            return [tuple(row) for row in self.db.execute(
                "SELECT artifact_id,content,meta FROM artifacts WHERE kind='karte_summary' "
                "AND project_id=1 ORDER BY artifact_id")]

        self.link(1)
        text = "合成本文。"
        self.assertTrue(self.store(1, text))
        aid, raw, meta = rows()[-1]
        if kind == "id":
            meta = meta.replace('"karte_id": 1', '"karte_id": ' + value)
            self.assertIsNone(mcs_queries.bound_karte_meta(meta, 1))
        else:
            raw = json.dumps({**json.loads(raw), kind: value}, ensure_ascii=False, sort_keys=True)
        with self.db:
            self.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?", (raw, meta, aid))
        before = rows()
        _sched_write(self.ledger, {"source_epoch": 0})
        self.assertTrue(self.store(1, text))
        self.assertFalse(self.store(1, text))
        after = rows()
        self.assertEqual(after[:-1], before)
        self.assertEqual(_sched_state(self.ledger)["source_epoch"], 1)
        self.assertIsNotNone(mcs_queries.bound_karte_meta(after[-1][2], 1))
        self.assertEqual(self.sources()[0]["source_artifact_id"], after[-1][0])
        self.check_current(text)

    def test_refetch_boolean_id(self):
        self.check_refetch("id", "true")

    def test_refetch_float_id(self):
        self.check_refetch("id", "1.0")

    def test_refetch_duplicate_id(self):
        self.check_refetch("id", '2,"karte_id":1')

    def test_refetch_updater_string(self):
        self.check_refetch("updater", "合成")

    def test_refetch_updater_array(self):
        self.check_refetch("updater", ["合成"])

    def test_refetch_contradictory_empty(self):
        self.check_refetch("empty", True)

    def test_refetch_matching_hash_with_different_stored_body(self):
        self.check_refetch("comment", "合成の別本文")

    def test_unreadable_updater_preserves_body_without_guessing_author(self):
        import extract_llm_context

        self.link(1)
        self.store(1, "合成本文。")
        row = mcs_queries.karte_summary_row(self.db, 1)
        for updater in ("合成", ["合成"], {"profession": ["合成"], "name": 1}):
            with self.subTest(updater=updater):
                content = {**json.loads(row["content"]), "updater": updater}
                with self.db:
                    self.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                                    (json.dumps(content), row["artifact_id"]))
                source, = self.sources()
                self.assertIsNone(source["sender_name"])
                self.assertEqual(source["body_state"], "full")
                self.assertEqual(source["body_text"], content["comment"])
                block = mcs_queries.karte_summary_block(content)
                self.assertIsNone(block["updater_profession"])
                self.assertIn(content["comment"], extract_llm_context._karte_block(
                    self.db, 1, content["updated_at"]))

    def test_contradictory_empty_summary_is_partial_and_other_sources_survive(self):
        import extract_llm_context

        self.link(1)
        self.ledger.save_messages([Message(
            message_id=11, project_id=1, parent_id=None, sender_id=2, sender_name="合成投稿者",
            sender_type="user", profession="", organization="", posted_at="2026-01-02T09:00:00+09:00",
            body_html="生活環境：合成投稿。", body_state="full", is_unread=False, reply_count=0)])
        self.store(1, "合成履歴。")
        self.store(1, "合成矛盾。")
        row = mcs_queries.karte_summary_row(self.db, 1)
        content = {**json.loads(row["content"]), "empty": True}
        with self.db:
            self.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                            (json.dumps(content), row["artifact_id"]))
        sources = list(mcs_queries.patient_context_sources(self.db, 1, cfg={}))
        chat, broken, previous = sources
        self.assertEqual(chat["message_id"], 11)
        self.assertIn("合成履歴。", previous["body_text"])
        self.assertEqual((broken["body_state"], broken["body_text"], broken["body_length"]),
                         ("partial", "", 0))
        self.assertFalse(broken["empty"])
        self.assertEqual(broken["items"], [])
        self.assertIsNone(mcs_queries.karte_summary_block(content))
        self.assertEqual(extract_llm_context._karte_block(self.db, 1, content["updated_at"]), "")
        self.check_current(None)
