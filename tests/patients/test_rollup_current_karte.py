"""Only the newest original bound to the linked karte can supply a current memo."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ledger import Ledger
from mcs_contract import Message, UnreadPatient
from mcs_values import text_sha256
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

    def set_signed_content(self, row, content):
        # Isolate field validation from the independent stored-byte check.
        raw = json.dumps(content, ensure_ascii=False, sort_keys=True)
        meta = {**json.loads(row["meta"]), "sha256": text_sha256(raw)}
        with self.db:
            self.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                            (raw, json.dumps(meta), row["artifact_id"]))

    def test_unreadable_updater_preserves_body_without_guessing_author(self):
        import extract_llm_context

        self.link(1)
        self.store(1, "合成本文。")
        row = mcs_queries.karte_summary_row(self.db, 1)
        for updater in ("合成", ["合成"], {"profession": ["合成"], "name": 1}):
            with self.subTest(updater=updater):
                content = {**json.loads(row["content"]), "updater": updater}
                self.set_signed_content(row, content)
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
        self.set_signed_content(row, content)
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

    def test_return_after_failed_intermediate_fetch_cannot_revive_saved_summary(self):
        import extract_llm_context

        self.link(10)
        self.store(10, "合成旧版。")
        self.store(10, "合成新版。")
        latest, historical = self.sources()
        cached = self.check_current("合成新版。")
        self.link(20)
        self.ledger.karte_summary_failed(1)
        self.link(10)
        self.check_current(None)
        self.check_current(None, cached=cached)
        self.assertEqual(self.sources(), [historical])
        self.assertEqual(extract_llm_context._karte_block(self.db, 1, latest["posted_at"]), "")
        self.assertEqual(self.ledger.karte_summary_missing(1), [])
        self.assertTrue(self.store(10, "合成新版。"))
        self.assertFalse(self.store(10, "合成新版。"))
        self.assertEqual(self.sources()[1:], [{**latest, "historical": True}, historical])

    def test_invalid_original_cannot_supply_present_or_historical_text(self):
        import extract_llm_context
        import notify_patient_summary
        import read_model
        from types import SimpleNamespace
        import view_status

        self.link(1)
        self.store(1, "合成A。")
        row = mcs_queries.karte_summary_row(self.db, 1)
        legacy = '{"karte_id":1,"fetched_at":1}'
        for raw, meta in (
            (row["content"].replace("合成A", "合成B"), row["meta"]),
            ('{"comment":"合成A","comment":"合成B","empty":false}', legacy),
            ('{"comment":"合成A","empty":false,"empty":false}', legacy),
            (r'{"comment":"\ud800","empty":false}', legacy),
            ('{"comment":"合成A","updater":1e999,"empty":false}', legacy),
        ):
            with self.subTest(raw=raw):
                with self.db:
                    self.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                                    (raw, meta, row["artifact_id"]))
                self.assertEqual(notify_patient_summary.karte_summary_status(self.db, 1)["state"], "unknown")
                self.assertEqual(view_status.karte_summary_state(SimpleNamespace(db=self.db), 1), (None, None))
                self.assertEqual(read_model._project_metadata(self.db, "detail", 1, None)["records"][0]["state"],
                                 "unknown")
                self.check_current(None)
                self.assertEqual(extract_llm_context._karte_block(self.db, 1, "2026-01-02T09:00:00+09:00"), "")
                broken, = self.sources()
                self.assertEqual((broken["body_state"], broken["body_text"]), ("partial", ""))
        with self.db:
            self.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                            (row["content"].replace("合成A", "合成B"), row["meta"], row["artifact_id"]))
        self.assertTrue(self.store(1, "合成A。"))
        current, broken = self.sources()
        self.assertEqual(current["body_state"], "full")
        self.assertTrue(broken["historical"])
        self.assertEqual((broken["body_state"], broken["body_text"]), ("partial", ""))

    def test_refetch_after_unencodable_or_nonfinite_original(self):
        self.link(1)
        self.store(1, "合成本文。")
        for raw in (r'{"comment":"\ud800"}', '{"comment":"合成","updater":1e999}'):
            with self.subTest(raw=raw):
                aid = mcs_queries.karte_summary_row(self.db, 1)["artifact_id"]
                with self.db:
                    self.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                                    (raw, '{"karte_id":1}', aid))
                self.assertTrue(self.store(1, "合成本文。"))
                self.assertFalse(self.store(1, "合成本文。"))
                self.check_current("合成本文。")
                self.assertEqual(self.db.execute("SELECT content FROM artifacts WHERE artifact_id=?",
                                                 (aid,)).fetchone()[0], raw)
                self.assertEqual(self.sources()[1]["body_state"], "partial")

    def test_timeline_requires_strict_binding_of_original_and_later_row(self):
        from patient_context_view import _historical_karte_items

        self.link(1)
        self.store(1, "合成履歴。")
        self.store(1, "合成最新。")
        current, old = self.sources()
        body = old["body_text"]
        fact = {**old, "category": "living", "text": body, "evidence": body, "quote": body,
                "evidence_span": [0, len(body)], "quote_span": [0, len(body)]}

        def items():
            return _historical_karte_items(self.db, 1, {"historical_facts": [fact]})

        self.assertEqual(len(items()), 1)
        for source in (old, current):
            aid = source["source_artifact_id"]
            before = self.db.execute("SELECT meta FROM artifacts WHERE artifact_id=?", (aid,)).fetchone()[0]
            for raw in ('{"karte_id":true}', '{"karte_id":1.0}', '{"karte_id":1,"karte_id":2}'):
                with self.subTest(aid=aid, raw=raw), self.db:
                    self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (raw, aid))
                    self.assertEqual(items(), [])
            with self.db:
                self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (before, aid))
        self.assertEqual(len(items()), 1)

    def test_legacy_comment_without_digest_or_empty_is_still_readable(self):
        import extract_llm_context
        import notify_patient_summary

        self.link(1)
        content = {"comment": "生活環境：合成旧形式。", "updated_at": "2026-01-01T09:00:00+09:00",
                   "updater": {"profession": "合成職種"}}
        self.ledger.artifact_add("karte_summary", json.dumps(content), project_id=1, meta={"karte_id": 1})
        self.check_current("合成旧形式。")
        self.assertEqual(self.sources()[0]["body_text"], content["comment"])
        self.assertEqual(notify_patient_summary.karte_summary_status(self.db, 1)["state"], "present")
        self.assertIn(content["comment"], extract_llm_context._karte_block(self.db, 1, content["updated_at"]))
