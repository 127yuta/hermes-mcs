"""A scoped overview counts current OCR pages without borrowing their evidence."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import attachment_extraction
import attachment_ocr
from ledger import Ledger
from mcs_contract import Message
import mcs_queries
import original_source_keys
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_selection as selection
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import scan_wire_testkit as wire


class PartialOcrCounts(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch.object(sources.patient_context_room_links, "revision", return_value=None))
        self.enterContext(patch.object(state, "acquire_run_lock", lambda: os.open(os.devnull, os.O_RDONLY)))
        self.enterContext(patch.object(state.local_llm, "resolve", return_value=("", "synthetic")))
        self.enterContext(patch.object(state.local_llm, "admission_enabled", return_value=True))
        self.enterContext(patch.object(state.local_llm, "admitted_probe_format", return_value="schema"))
        self.enterContext(patch.object(state.local_llm, "admitted_chat", self.answer))
        self.enterContext(patch.object(state.local_llm, "chat", side_effect=AssertionError("unstubbed model")))
        self.enterContext(patch.dict(os.environ, MCS_LLM_ADMISSION=str(folder / "admission.db")))
        self.cfg = {"attachment_ocr": {"enabled": True, "executable": "/synthetic/ocr"},
                    "semantic": {"mode": "off"}, "cloud_llm": {"mode": "off"}}
        self.ledger = Ledger(str(folder / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.ledger.ensure_patient(1)
        self.ledger.save_messages([Message(1, 1, None, 1, "合成", "user", "", "",
            "2026-10-10T00:00:00+09:00", "<p></p>", "full", False, 0)])
        with self.db:
            self.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=1")
        self.now = 1791676800.0  # 2026-10-11 09:00 JST, away from the workday boundary
        self.enterContext(patch.object(state.time, "time", lambda: self.now))

    def answer(self, owner, text, **kwargs):
        payload = json.loads(text)
        if "reports" in payload:
            return wire.reply({"fact_ids": [item["id"] for item in payload["reports"]]})
        return wire.reply(wire.whole_chunk_answer(payload))

    def attach(self, aid, *texts, outcome="complete", mid=1):
        if mid != 1:
            self.ledger.save_messages([Message(mid, 1, None, 1, "合成", "user", "", "",
                "2026-10-11T00:00:00+09:00", "合成の抽出待ち投稿。", "full", False, 0)])
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO attachments(attachment_id,message_id,state,sha256,bytes,downloaded_at) "
                            "VALUES(?,?,'downloaded',?,32,1)", (aid, mid, "a" * 64))
        if outcome is None:
            return
        pages = [dict(page=i, engine="pdf_text", text=text, text_hash=attachment_ocr._hash(text))
                 for i, text in enumerate(texts, 1)]
        doc = dict(schema=attachment_ocr.SCHEMA, runtime_contract=attachment_ocr.RUNTIME_CONTRACT,
                   engine="yomitoku", engine_version=attachment_ocr.ENGINE_VERSION,
                   state=outcome, attachment_id=aid, input_sha256="a" * 64, input_bytes=32, pages=pages,
                   text_hash=attachment_ocr._hash(json.dumps(pages, ensure_ascii=False, sort_keys=True)))
        artifact = self.ledger.artifact_add(attachment_ocr.KIND, json.dumps(doc), project_id=1,
                                            message_id=mid, meta={"attachment_id": aid})
        return [f"attachment_ocr:{artifact}:{page['page']}" for page in pages]

    def extract(self, key):
        source = original_source_keys.source(self.db, 1, key)
        proof = {"_provider_evidence": {"complete": True, "providers": ["local"]},
                 "completeness_chunks": 1, "completeness": {
                     "0": {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}}}
        self.assertTrue(attachment_extraction.save(self.ledger, source, self.cfg, "local",
            {"symptoms": [], "summary": "合成の記録。"}, proof, write=lambda save: save()))

    def test_parent_selection_uses_the_coverage_read_and_rechecks_next_time(self):
        with self.db:
            self.db.executemany("INSERT INTO messages(message_id,project_id,body_state,body_text,posted_at_ts) "
                                "VALUES(?,1,'full','',12345)", [(mid,) for mid in range(2, 34)])
            self.db.executemany("INSERT INTO attachments(attachment_id,message_id,state) VALUES(?,?,'pending')",
                                [(mid, mid) for mid in range(2, 34)])

        def select():
            observed = {}
            with self.db:
                self.db.execute("BEGIN")
                with patch.object(mcs_queries, "_attachment_page_status",
                                  wraps=mcs_queries._attachment_page_status) as check:
                    snapshot, _, _ = readiness._pending(self.db, 1, self.cfg, now=self.now,
                        source_keys=list(range(1, 34)), observed_out=observed)
                    keys = selection._summary_keys(snapshot, observed)
                    self.assertNotIn("pending_parents", snapshot["attachment_coverage"])
                    self.assertNotIn("pending_parents", snapshot)
                    return set(keys), check.call_count

        self.assertEqual(select(), ({1}, 32))
        with self.db:
            self.db.execute("UPDATE attachments SET state='withdrawn' WHERE message_id=2")
        self.assertEqual(select(), ({1, 2}, 31))

    def step(self):
        result = refresh.run_due(self.ledger, self.cfg, deadline=time.monotonic() + 600,
                                 admit=lambda: True, record_status_enabled=False)
        self.now += 61
        return result

    def overview(self, keys):
        for _ in range(12):
            result = self.step()
            doc, meta = state._latest(self.db, state.KIND, 1)
            if doc and {fact["source_key"] for fact in doc["facts"]} == set(keys):
                self.assertTrue(meta["published"])
                return doc
            self.assertEqual(result["status"], "progressed", result)
        self.fail("overview never saved")

    def counts(self, value):
        return tuple(value[k] for k in ("pages", "analyzed", "unscanned", "extraction_pending", "analysis"))

    def coverage(self, **scope):
        snapshot = sources._snapshot(self.db, 1, self.cfg, hydrate=False, **scope)
        return sources._coverage(self.db, 1, snapshot["sources"], snapshot["route"], [], cfg=self.cfg)["attachments"]

    def test_partial_to_complete(self):
        first, second = self.attach(1, "合成の住居。", "合成の家族構成。")
        self.extract(first)
        # The worker can scan the ready page, but its parent cannot be published yet.
        for _ in range(12):
            result = self.step()
            if result["status"] == "deferred":
                self.assertEqual(result["reason"], "patient_context_waiting")
                break
            self.assertEqual(result["status"], "progressed", result)
        else:
            self.fail("worker did not settle while waiting for the second page")
        view, status = readiness.context_view_read(self.db, 1, cfg=self.cfg)
        self.assertIsNone(view)
        self.assertFalse(status["complete"])
        self.assertFalse(status["summary"]["published"])
        self.assertEqual(status["attachments"]["clinical_pending"], 1)
        whole = sources._snapshot(self.db, 1, self.cfg, hydrate=False)
        keys = readiness._eligible_source_keys(self.ledger, 1, self.cfg, whole, deadline=time.monotonic() + 60)
        self.assertEqual(keys, (1, first))
        scoped = sources._snapshot(self.db, 1, self.cfg, source_keys=keys)
        facts, _ = sources._all_facts(self.db, 1, scoped, "day", cfg=self.cfg)
        self.assertEqual([fact["source_key"] for fact in facts], [first])
        coverage = sources._coverage(self.db, 1, scoped["sources"], scoped["route"], facts, cfg=self.cfg)
        self.assertEqual(coverage["evidence_supported"], 1)
        self.assertEqual(self.counts(coverage["attachments"]), (2, 1, 1, 1, "partial"))
        self.extract(second)
        self.now += 4 * 3600
        doc = self.overview([first, second])
        view, status = readiness.context_view_read(self.db, 1, cfg=self.cfg)
        self.assertTrue(status["publication_eligible"])
        self.assertTrue(status["attachments"]["complete"])
        self.assertFalse(view["coverage"]["partial"])
        self.assertEqual(view["coverage"]["attachments"], doc["coverage"]["attachments"])
        self.assertEqual(self.counts(view["coverage"]["attachments"]), (2, 2, 0, 0, "complete"))
        self.assertEqual({f["source_key"] for f in view["facts"]}, {first, second})

    def test_partial_publication_excludes_pending_parent_and_rechecks_corrections(self):
        first, = self.attach(1, "合成の住居。")
        self.attach(2, "合成の家族構成。", mid=2)
        self.extract(first)
        doc = self.overview([first])
        view, status = readiness.context_view_read(self.db, 1, cfg=self.cfg)
        self.assertFalse(status["complete"])
        self.assertTrue(status["publication_eligible"])
        self.assertEqual(view["coverage"]["attachments"], doc["coverage"]["attachments"])
        self.assertEqual(self.counts(view["coverage"]["attachments"]), (2, 1, 1, 1, "partial"))
        self.assertEqual({f["source_key"] for f in view["facts"]}, {first})
        self.assertEqual(view["coverage"]["evidence_supported"], 1)
        self.assertEqual(view["coverage"]["unreflected"], 2)
        # A new page outside the publication updates counts, not the signed source set.
        keys = state._latest(self.db, state.KIND, 1)[1]["source_scope"]
        self.assertEqual(keys, [1, first])
        before = sources._snapshot(self.db, 1, self.cfg, hydrate=False, source_keys=keys)
        self.attach(3, "合成の新着ページ。", mid=3)
        after = sources._snapshot(self.db, 1, self.cfg, hydrate=False, source_keys=keys)
        for name in ("scan_source_sig", "source_sig", "scan_input_sig", "input_sig"):
            self.assertEqual(after[name], before[name])
        updated = readiness.context_view_input(self.db, 1, cfg=self.cfg)
        self.assertEqual(self.counts(updated["coverage"]["attachments"]), (3, 1, 2, 2, "partial"))
        self.assertEqual(updated["facts"], view["facts"])
        self.assertEqual(updated["source_sig"], view["source_sig"])
        # A corrected original cannot reuse the old overview or count the old scan.
        replacement, = self.attach(1, "合成の訂正後の住居。")
        self.assertIsNone(readiness.context_view_input(self.db, 1, cfg=self.cfg))
        self.assertIsNone(original_source_keys.source(self.db, 1, first))
        self.assertIsNotNone(original_source_keys.source(self.db, 1, replacement))
        self.assertEqual(self.counts(self.coverage(source_keys=[first])),
                         (3, 0, 3, 3, "partial"))

    def test_excluded_missing_and_mixed(self):
        self.attach(1, outcome="unsupported")
        excluded = self.coverage(source_keys=[1])
        self.assertEqual(excluded["processing"]["excluded"], 1)
        self.assertEqual(self.counts(excluded), (0, 0, 0, 0, "complete"))
        self.attach(2, outcome=None)
        missing = self.coverage(source_keys=[1])
        self.assertEqual(missing["processing"]["pending"], 1)
        self.assertEqual(self.counts(missing), (0, 0, 0, 0, "partial"))
        self.attach(3, "合成の資料。", "", "合成の別紙。")
        mixed = self.coverage(source_keys=[1])
        self.assertEqual(mixed["count"], 3)
        self.assertEqual(self.counts(mixed), (3, 0, 2, 2, "partial"))
        self.assertEqual(mixed["processing"]["clinical_pending"], 1)
        self.assertEqual(mixed["processing"]["excluded"], 1)
        self.assertEqual(mixed["processing"]["pending"], 1)

    def test_ready_outside_scope_and_cutoff_never_add_evidence_or_another_read(self):
        self.now += 60
        first, second, _ = self.attach(1, "合成の住居。", "合成の家族構成。", "")
        self.extract(first)
        self.extract(second)
        self.overview([first, second])
        for scope in ({"source_keys": [first]}, {"cutoff": self.now - 3600}):
            with self.subTest(scope=scope):
                snapshot = sources._snapshot(self.db, 1, self.cfg, **scope)
                facts, _ = sources._all_facts(self.db, 1, snapshot, "day", cfg=self.cfg)
                self.assertEqual({f["source_key"] for f in facts}, set(scope.get("source_keys", [])))
                before = self.db.total_changes
                with (patch.object(mcs_queries, "attachment_ocr_sources", wraps=mcs_queries.attachment_ocr_sources) as rows,
                      patch.object(attachment_extraction, "current", wraps=attachment_extraction.current) as checks,
                      patch.object(sources, "_current_scans", wraps=sources._current_scans) as scans):
                    coverage = sources._coverage(self.db, 1, snapshot["sources"], snapshot["route"], facts, cfg=self.cfg)
                rows.assert_not_called()
                scans.assert_called_once()
                self.assertEqual([call.args[2] for call in checks.call_args_list], [first, second])
                self.assertEqual(self.db.total_changes, before)
                self.assertEqual(self.counts(coverage["attachments"]), (3, len(facts), 2 - len(facts), 0, "partial"))


if __name__ == "__main__":
    unittest.main()
