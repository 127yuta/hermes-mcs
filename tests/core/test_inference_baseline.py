"""Exercise both actual writers with a synthetic source, including interrupted replacements."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import clinical_comparison
import cloud_inference
import extract_llm_progress as progress
import extract_llm_source_contract as contract
import extract_llm_store as store
import extraction_provenance
import inference_baseline as baseline
import inference_dependency_loss
import inference_version as version
from ledger import Ledger
import mcs_contract
import patient_context_refresh_save as save
import patient_context_refresh_state as state
import patient_context_reset
import snapshots
import writer_lock


class InferenceContinuity(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ledger = Ledger(str(Path(temp.name) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.ledger.save_messages([mcs_contract.Message(
            message_id=1, project_id=1, parent_id=None, sender_id=1, sender_name="synthetic",
            sender_type="user", profession="", organization="", posted_at="2026-01-01T00:00:00+09:00",
            body_html="本人は発熱なし。合成の経過報告です。", body_state="full", is_unread=False, reply_count=0)])
        row = dict(self.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone())
        self.source = {**row, "_source_binding": inference_dependency_loss.source_binding(self.db, 1, 1),
                       "_source_revision": 1, "_target": ("synthetic", "local"), "_context": None}
        for target, name, value in ((writer_lock, "updater_state", lambda: (False, 1)),
                                    (writer_lock, "writer_blocked", lambda: False),
                                    (contract, "_WRITER_STATE", (False, 1)),
                                    (store, "_rerender_cards", lambda *args: None)):
            mock = patch.object(target, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    def rows(self, kind):
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM artifacts WHERE kind=? ORDER BY artifact_id", (kind,))]

    def check_copy(self, original, kind):
        copy, = self.rows(kind)
        self.assertEqual(copy["project_id"], 1)
        for field in ("message_id", "content", "model"):
            self.assertEqual(copy[field], original[field])
        meta = json.loads(copy["meta"])
        for field in ("kind", "artifact_id", "project_id", "meta", "created_at"):
            self.assertEqual(meta[field], original[field])

    def seed_extract(self, *, pid=1, content='{ "summary" : "合成の原結果" }', **flags):
        return self.ledger.artifact_add(contract.KIND, content, model="synthetic", project_id=pid, message_id=1,
            meta={version.VERSION_KEY: version.CURRENT_VERSION, "hash": self.source["content_hash"],
                  "extract_version": contract.EXTRACT_VERSION, **flags})

    def replace(self, summary):
        return store._replace_current(self.ledger, self.source, json.dumps({"summary": summary}))

    def overview(self, text, published=True, keep=None):
        with self.db:
            return state._replace(self.ledger, state.KIND, 1, {"summary": text},
                                  {"model": "synthetic", "published": published}, keep=keep)

    def test_first_extract_survives_repeated_backend_switches_without_becoming_current(self):
        self.seed_extract(pid=None)
        original, = self.rows(contract.KIND)
        for target in ("cloud", "local", "cloud"):
            self.source["_target"] = ("synthetic", target)
            self.assertTrue(self.replace(target))
            self.check_copy(original, baseline.EXTRACTION)
            live, = self.rows(contract.KIND)
            self.assertEqual(json.loads(live["content"])["summary"], target)
            self.assertEqual(store._prior_extract(self.db, self.source)["artifact_id"], live["artifact_id"])
            self.assertFalse(self.rows(baseline.UPGRADE_EXTRACTION))

    def _prior_generation_with_comparison(self):
        self.seed_extract(extract_version=contract.EXTRACT_VERSION - 2)
        first, = self.rows(contract.KIND)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            baseline.retain_extraction_tx(self.db, 1, first)
            self.db.execute("DELETE FROM artifacts WHERE artifact_id=?", (first["artifact_id"],))
        self.seed_extract(pid=None, content='{"summary":"合成の直前結果"}', extract_version=contract.EXTRACT_VERSION - 1)
        previous, = self.rows(contract.KIND)
        return first, previous

    def test_upgrade_preserves_both_the_first_comparison_and_the_last_live_generation(self):
        first, previous = self._prior_generation_with_comparison()
        for summary in ("updated", "again"):
            self.assertTrue(self.replace(summary))
            self.check_copy(first, baseline.EXTRACTION)
            self.check_copy(previous, baseline.UPGRADE_EXTRACTION)
            live, = self.rows(contract.KIND)
            self.assertEqual(json.loads(live["content"])["summary"], summary)
            self.assertEqual(baseline.current_extraction(self.db, 1, 1)["artifact_id"], live["artifact_id"])
        self.assertNotIn(baseline.UPGRADE_EXTRACTION, patient_context_reset.ERASED_KINDS)

    def test_generation_13_can_replace_a_generation_12_chat_record_without_losing_its_source(self):
        import extract_validation
        import mcs_queries

        old = {"summary": "合成の経過報告", "symptoms": [
            {"text": "発熱", "negated": True, "subject": "patient", "evidence": "本人は発熱なし"}]}
        self.seed_extract(extract_version=12, content=json.dumps(old), source_binding=self.source["_source_binding"])
        previous, = self.rows(contract.KIND)
        new = extract_validation.validate({"summary": "本人は発熱なし", "symptoms": [
            {**old["symptoms"][0], "status": "ongoing"}]}, self.source["body_text"])
        self.assertFalse(new["symptoms"][0].get("unverified"))
        self.assertTrue(store._replace_current(self.ledger, self.source, json.dumps(new)))
        self.check_copy(previous, baseline.EXTRACTION)
        self.assertEqual(mcs_queries.current_message_extract_version(self.db, contract.KIND, 1), contract.EXTRACT_VERSION)
        self.assertEqual(mcs_queries.current_message_facts(self.db, 1), new)
        self.assertFalse(self.rows("extract_upgrade_v1"))

    def test_upgrade_without_an_earlier_comparison_needs_only_one_copy(self):
        self.seed_extract(extract_version=contract.EXTRACT_VERSION - 1)
        previous, = self.rows(contract.KIND)
        self.assertTrue(self.replace("updated"))
        self.check_copy(previous, baseline.EXTRACTION)
        self.assertFalse(self.rows(baseline.UPGRADE_EXTRACTION))

    def test_edit_before_upgrade_keeps_the_live_generation_prior_to_invalidation(self):
        first, previous = self._prior_generation_with_comparison()
        self._edit_original()
        self.check_copy(first, baseline.EXTRACTION)
        self.check_copy(previous, baseline.UPGRADE_EXTRACTION)
        self.assertIsNone(baseline.current_extraction(self.db, 1, 1))

    def test_losing_the_upgrade_copy_rolls_back_the_replacement(self):
        first, previous = self._prior_generation_with_comparison()
        self.db.execute(f"""CREATE TRIGGER lose_upgrade AFTER DELETE ON artifacts
            WHEN OLD.kind='{contract.KIND}' BEGIN
            DELETE FROM artifacts WHERE kind='{baseline.UPGRADE_EXTRACTION}'; END""")
        with self.assertRaisesRegex(RuntimeError, "extract_insert_unverified"):
            self.replace("updated")
        self.assertEqual(self.rows(contract.KIND), [previous])
        self.check_copy(first, baseline.EXTRACTION)
        self.assertFalse(self.rows(baseline.UPGRADE_EXTRACTION))

    def test_a_mismatched_existing_upgrade_copy_cannot_authorize_deletion(self):
        _, previous = self._prior_generation_with_comparison()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for _ in range(2):
                baseline.retain_extraction_tx(self.db, 1, previous)
            self.check_copy(previous, baseline.UPGRADE_EXTRACTION)
            self.db.execute("UPDATE artifacts SET content='{}' WHERE kind=?", (baseline.UPGRADE_EXTRACTION,))
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"):
            self.replace("updated")
        self.assertEqual(self.rows(contract.KIND), [previous])

    def test_published_snapshot_compares_only_a_committed_replacement(self):
        self.ledger.ensure_patient(1)
        self.source["_provider_evidence"] = {"complete": True, "providers": ["local"]}
        symptom = {"text": "発熱", "evidence": "本人は発熱なし。", "negated": True,
                   "subject": "patient", "status": "ongoing"}

        def replace(summary, item):
            return store._replace_current(self.ledger, self.source, json.dumps(
                {"summary": summary, "symptoms": [item]}))

        self.assertTrue(replace("original", symptom))
        original, = self.rows(contract.KIND)
        self.assertFalse(replace("invalid", dict(symptom, status="current")))
        self.assertEqual(self.rows(contract.KIND), [original])
        self.assertFalse(self.rows(baseline.EXTRACTION))
        self.assertTrue(replace("replacement", symptom))
        self.check_copy(original, baseline.EXTRACTION)

        source = Path(self.db.execute("PRAGMA database_list").fetchone()[2])
        snapshot = source.with_name("published.db")
        snapshots._prepare_snapshot(str(source), str(snapshot), None)
        before = snapshot.read_bytes()
        report = clinical_comparison.evaluate(snapshot)
        self.assertEqual(report["coverage"]["paired"], 1)
        self.assertEqual(report["routes"]["local"]["symptoms.supported"], 1)
        self.assertEqual(report["differences"], {})
        self.assertEqual(snapshot.read_bytes(), before)

    def test_no_copy_of_failure_invalidated_or_unrelated_generation(self):
        self.seed_extract(error=True)
        self.seed_extract(invalidated=True)
        self.seed_extract(content='{"_error":true}')
        old = self.seed_extract(**{version.VERSION_KEY: "0.1"})
        self.assertTrue(self.replace("fresh"))
        self.assertFalse(self.rows(baseline.EXTRACTION))
        self.assertIn(old, [row["artifact_id"] for row in self.rows(contract.KIND)])

    def _edit_original(self):
        self.ledger.save_messages([mcs_contract.Message(
            message_id=1, project_id=1, parent_id=None, sender_id=1, sender_name="synthetic",
            sender_type="user", profession="", organization="", posted_at=self.source["posted_at"],
            body_html="合成の報告を訂正しました。", body_state="full", is_unread=False, reply_count=0)])

    def test_edit_then_reextract_keeps_the_unmodified_extract_scan_and_all_parts(self):
        self.seed_extract(pid=None)
        self._save_parts(state.context_plan.MAX_SOURCE_FACTS + 1)
        with self.db:
            state._replace(self.ledger, state.SCAN, 1, {"complete": True}, {"model": "synthetic"}, 1)
        original, = self.rows(contract.KIND)
        scan, = self.rows(state.SCAN)
        chunks = self.rows(state.CHUNK)
        self.assertEqual(len(chunks), 2)
        self._edit_original()
        self.assertTrue(json.loads(self.rows(contract.KIND)[0]["meta"])["invalidated"])
        self.assertIsNone(baseline.current_extraction(self.db, 1, 1))
        self.assertFalse(self.replace("stale"))
        self.source.update(dict(self.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()),
                           _source_binding=inference_dependency_loss.source_binding(self.db, 1, 1), _source_revision=2)
        for summary in ("updated", "second"):
            self.assertTrue(self.replace(summary))
            self.check_copy(original, baseline.EXTRACTION)
            self.check_copy(scan, baseline.SCAN)
            self.assertCountEqual([(json.loads(row["meta"])["meta"], row["content"])
                                   for row in self.rows(baseline.CHUNK)],
                                  [(row["meta"], row["content"]) for row in chunks])
            self.assertEqual(json.loads(baseline.current_extraction(self.db, 1, 1)["content"])["summary"], summary)

    def test_lost_archive_rolls_back_the_edit_and_invalidation(self):
        self.seed_extract()
        original, = self.rows(contract.KIND)
        self.db.execute(f"""CREATE TRIGGER lose_archive AFTER UPDATE OF meta ON artifacts
            WHEN NEW.kind='{contract.KIND}' BEGIN
            DELETE FROM artifacts WHERE kind='{baseline.EXTRACTION}'; END""")
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"):
            self._edit_original()
        self.assertEqual(self.rows(contract.KIND), [original])
        self.assertFalse(self.rows(baseline.EXTRACTION))
        self.assertEqual(self.db.execute("SELECT content_hash FROM messages WHERE message_id=1").fetchone()[0],
                         self.source["content_hash"])

    def test_cloud_check_uses_one_prior_and_keeps_the_exact_producer_and_source_proof(self):
        def checked():
            with patch.object(progress, "_prior_extract", wraps=progress._prior_extract) as read:
                observed = progress.cloud_completion_any(self.db, self.source)
                self.assertEqual(read.call_count, 1)
                return observed

        self.assertEqual(checked(), (None, None))
        self.assertTrue(self.replace("local"))
        self.assertEqual(checked(), (None, None))
        contracts = cloud_inference.supported_cloud_contracts()
        for provider in sorted({item["backend"] for item in contracts}):
            selected = next(c for c in reversed(contracts) if c["backend"] == provider)
            row = {**self.source, "_target": ("synthetic", selected["model"]), "_provider_contract": selected,
                   "_provider_evidence": extraction_provenance.provider_evidence([provider], True)}
            row.pop("_context")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                integrity = {"completeness_chunks": 1, "completeness": {
                    "0": {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}}}
                self.assertEqual(store._replace_current_tx(self.ledger, row, '{"symptoms":[]}',
                                                           integrity=integrity), "written")
            self.assertEqual(checked(), ("complete", selected))
            wrong = {**selected, "prompt": "unsupported"}
            self.assertIsNone(progress.cloud_completion(self.db, self.source, wrong))
            self.assertEqual(progress.cloud_completion(self.db, self.source, selected), "complete")
        original, = self.rows(contract.KIND)
        for changed in ("content='{}'", "model='other'", "meta=json_remove(meta,'$.provider_provenance')",
                        "meta=json_set(meta,'$.source_binding','stale')", "meta=json_set(meta,'$.prompt',null)"):
            with self.subTest(changed=changed):
                self.db.execute(f"UPDATE artifacts SET {changed} WHERE artifact_id=?", (original["artifact_id"],))
                self.assertEqual(checked(), (None, None))
                self.db.rollback()

    def test_protected_loss_and_changed_source_do_not_move_prior(self):
        self.seed_extract(content=json.dumps({"symptoms": [{"text": "発熱", "negated": True,
            "subject": "patient", "status": "ongoing", "evidence": "本人は発熱なし。"}]}))
        original = self.rows(contract.KIND)
        self.assertFalse(self.replace("missing"))
        self.source["_source_binding"] = "a" * 64
        self.assertFalse(self.replace("stale"))
        self.assertEqual(self.rows(contract.KIND), original)
        self.assertFalse(self.rows(baseline.EXTRACTION))

    def test_mutation_at_delete_rolls_back_extraction_and_its_archive(self):
        self.seed_extract()
        original = self.rows(contract.KIND)
        self.db.execute(f"""CREATE TEMP TRIGGER synthetic_change AFTER DELETE ON artifacts
            WHEN OLD.kind='{contract.KIND}' BEGIN
            UPDATE artifacts SET content='{{}}' WHERE kind='{baseline.EXTRACTION}'; END""")
        with self.assertRaisesRegex(RuntimeError, "extract_insert_unverified"):
            self.replace("new")
        self.assertEqual(self.rows(contract.KIND), original)
        self.assertFalse(self.rows(baseline.EXTRACTION))

    def test_published_overview_held_until_replacement_and_never_reused_as_live(self):
        first = self.overview("original")
        original, = self.rows(state.KIND)
        self.overview("pending", False, keep=first)
        self.assertEqual(state._shown_row(self.db, 1)[0], first)
        self.assertFalse(self.rows(baseline.OVERVIEW))
        self.overview("approved")
        final = self.overview("newest")
        self.assertEqual(state._shown_row(self.db, 1)[0], final)
        self.check_copy(original, baseline.OVERVIEW)
        self.assertIn(baseline.OVERVIEW, patient_context_reset.ERASED_KINDS)
        self.assertIn(baseline.SCAN, patient_context_reset.ERASED_KINDS)
        self.assertIn(baseline.CHUNK, patient_context_reset.ERASED_KINDS)
        self.assertNotIn(baseline.EXTRACTION, patient_context_reset.ERASED_KINDS)

    def test_quality_refusal_keeps_history_but_never_shows_it(self):
        first = self.overview("original")
        original, = self.rows(state.KIND)
        draft = self.overview("pending", False, keep=first)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.assertTrue(state._drop_kept_tx(self.db, 1))
        self.assertEqual(state._shown_row(self.db, 1)[0], draft)
        self.assertIs(state._shown(self.db, 1)[1]["published"], False)
        self.check_copy(original, baseline.OVERVIEW)

    def test_silently_ignored_overview_or_history_write_restores_original(self):
        self.overview("original")
        original = self.rows(state.KIND)
        for kind in (state.KIND, baseline.OVERVIEW):
            with self.subTest(kind=kind):
                self.db.execute(f"""CREATE TEMP TRIGGER synthetic_ignore BEFORE INSERT ON artifacts
                    WHEN NEW.kind='{kind}' BEGIN SELECT RAISE(IGNORE); END""")
                with self.assertRaises(RuntimeError):
                    self.overview("rejected")
                self.db.execute("DROP TRIGGER synthetic_ignore")
                self.assertEqual(self.rows(state.KIND), original)
                self.assertFalse(self.rows(baseline.OVERVIEW))

    def test_later_write_cannot_remove_the_already_retained_original(self):
        self.overview("first")
        self.overview("second")
        copy = self.rows(baseline.OVERVIEW)
        current = self.rows(state.KIND)
        self.db.execute(f"""CREATE TEMP TRIGGER synthetic_erase AFTER INSERT ON artifacts
            WHEN NEW.kind='{state.KIND}' BEGIN DELETE FROM artifacts WHERE kind='{baseline.OVERVIEW}'; END""")
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"):
            self.overview("third")
        self.assertEqual(self.rows(baseline.OVERVIEW), copy)
        self.assertEqual(self.rows(state.KIND), current)

    def test_scan_archives_only_completed_sources_and_counts_adoption_writes(self):
        expected = []
        for source in ("synthetic-1", "synthetic-2"):
            for model in ("local", "cloud"):
                meta = {"source_key": source, "provenance": {"model": model}, "model": model}
                for n in range(4):
                    before = self.db.total_changes
                    writes = [0]
                    with self.db:
                        result_id = state._replace(self.ledger, state.SCAN, 1,
                            {"cursor": n, "complete": n > 0}, meta, 0, write_count=writes)
                    self.assertEqual(writes[0], self.db.total_changes - before)
                    if n == 1:
                        expected.append(result_id)
        self.assertCountEqual(expected, [json.loads(row["meta"])["artifact_id"] for row in self.rows(baseline.SCAN)])
        self.assertEqual(len(self.rows(state.SCAN)), 4)

    def scan(self, content, **changes):
        with self.db:
            return state._replace(self.ledger, state.SCAN, 1, {**content, **changes},
                                  {"source_key": 1, "model": "synthetic"}, 1)

    def test_audit_state_alone_does_not_use_the_place_of_a_displaced_scan(self):
        found = {"complete": True, "facts": [{"item": "合成"}], "dropped": {"invalid": 1}, "audited": False}
        self.scan(found)
        self.scan(found, quality_state="held", quality_hold_key="synthetic", next_try=1)
        audited = self.scan(found, audited=True, audited_chunks_sig="synthetic")
        self.assertFalse(self.rows(baseline.SCAN))
        original, = self.rows(state.SCAN)
        self.assertEqual(original["artifact_id"], audited)
        self.scan(found, facts=[{"item": "再走査"}])
        self.check_copy(original, baseline.SCAN)

    def test_an_older_scan_never_takes_the_place_of_the_one_written_again(self):
        found = {"complete": True, "facts": [{"item": "合成"}], "dropped": {"invalid": 1}}
        meta = state._artifact_meta(state.SCAN, {"source_key": 1, "model": "synthetic"}, 1)
        with self.db:
            for content in ({**found, "facts": [{"item": "以前"}]}, found):
                self.ledger.artifact_add_tx(state.SCAN, json.dumps(content, ensure_ascii=False), project_id=1,
                                            message_id=1, model="synthetic", meta=meta)
        self.scan(found, audited=True)
        self.assertFalse(self.rows(baseline.SCAN))
        self.assertEqual(len(self.rows(state.SCAN)), 1)

    def test_a_scan_is_retained_before_a_row_that_no_longer_holds_it(self):
        found = {"complete": True, "facts": [{"item": "合成"}], "dropped": {"invalid": 1}}
        for change in ({"facts": []}, {"dropped": {}}, {"complete": False}, {"failure": "synthetic"}, {"held": True},
                       {"accepted_candidate_ref": {"chunks_sig": "synthetic"}}, {"synthetic_new_field": 1}):
            with self.subTest(change=change):
                with self.db:
                    self.db.execute("DELETE FROM artifacts WHERE kind IN (?,?)", (state.SCAN, baseline.SCAN))
                self.scan(found)
                original, = self.rows(state.SCAN)
                self.scan(found, audited=True, **change)
                self.check_copy(original, baseline.SCAN)

    def _save_parts(self, n):
        meta = {"source_sig": "b" * 64, "contract": {}, "source_occurrence": {"source_binding": "c" * 64}}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            state._save_source_chunk_tx(self.ledger, 1, 1, 1, [0, 10],
                [{"item": str(i)} for i in range(n)], meta)

    def test_first_unit_is_retained_whole_when_the_number_of_parts_changes(self):
        size = state.context_plan.MAX_SOURCE_FACTS
        self._save_parts(size + 3)
        original = self.rows(state.CHUNK)
        self.assertEqual(len(original), 2)
        self._save_parts(size * 2 + 1)
        self._save_parts(0)
        self.assertEqual(len(self.rows(state.CHUNK)), 1)
        archived = self.rows(baseline.CHUNK)
        self.assertCountEqual([(json.loads(row["meta"])["artifact_id"], row["content"]) for row in archived],
                              [(row["artifact_id"], row["content"]) for row in original])

    def test_retired_local_unit_survives_replay_with_its_original_metadata(self):
        self._save_parts(state.context_plan.MAX_SOURCE_FACTS + 1)
        original = self.rows(state.CHUNK)
        key = json.loads(original[0]["meta"])["unit_key"]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            state._retire_local_unit_tx(self.ledger, 1, key)
        self.assertTrue(all(json.loads(row["meta"])["invalidated"] for row in self.rows(state.CHUNK)))
        self._save_parts(1)
        self.assertEqual(len(self.rows(state.CHUNK)), 1)
        self.assertCountEqual(
            [(json.loads(row["meta"])["meta"], row["content"]) for row in self.rows(baseline.CHUNK)],
            [(row["meta"], row["content"]) for row in original])

    def test_rescan_invalidation_is_fenced_before_new_rows_are_promoted(self):
        self._save_parts(1)
        chunk, = self.rows(state.CHUNK)
        old = {"complete": True, "dropped": {"invalid": 1}}
        meta = {"source_key": 1, "model": "synthetic"}
        with self.db:
            state._replace(self.ledger, state.SCAN, 1, old, meta, 1)
            old = {**old, "audited": True}
            scan_id = state._replace(self.ledger, state.SCAN, 1, old, meta, 1)
        self.assertFalse(self.rows(baseline.SCAN))
        original, = self.rows(state.SCAN)
        key = json.loads(chunk["meta"])["chunk_key"]
        sig = state._digest([state._digest([key, chunk["content"]])])
        result = {"complete": True, "audited": True, "base_chunks_sig": sig}
        unit = SimpleNamespace(ledger=self.ledger, pid=1, source={"message_id": 1, "body_length": 10},
            result=result, snapshot={"route": {}}, meta=meta, rescan_signal_key="synthetic")
        hidden = [(0, chunk["content"], json.loads(chunk["meta"]))]
        self.enterContext(patch.object(save, "_active_scan_row", return_value=(scan_id, old, meta)))
        self.enterContext(patch.object(save.context_artifacts, "original_rows", return_value=[chunk]))
        self.enterContext(patch.object(save.patient_context_refresh_sources, "_rescan_chunk_entries", return_value=hidden))
        count, before = [0], self.db.total_changes
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.assertTrue(save._promote_rescan_tx(unit, result, count)[-1])
        self.assertEqual(self.db.total_changes - before, count[0])
        self.check_copy(original, baseline.SCAN)
        self.check_copy(chunk, baseline.CHUNK)
        self.assertTrue(json.loads(self.rows(state.SCAN)[0]["meta"])["invalidated"])

    def test_displaced_publication_survives_first_comparison_draft_and_other_patient(self):
        self.overview("first")
        first, = self.rows(state.KIND)
        with self.db:
            second = state._replace(self.ledger, state.KIND, 1, {"summary": "second", "facts": [{"id": "f1"}]},
                {"published": True, "model": "synthetic", "contract": {"generation": 2}, "source_sig": "s",
                 "source_scope": [1], "quality": {"assessment": "ok"}, "input_sig": "i"})
            other = state._replace(self.ledger, state.KIND, 2, {"summary": "other"}, {"published": True})
        prior, untouched = self.rows(state.KIND)
        self.overview("pending", False, keep=second)
        self.assertEqual(state._shown_row(self.db, 1)[0], second)
        self.assertFalse(self.rows(baseline.HISTORY_OVERVIEW))
        current = self.overview("new")
        self.check_copy(first, baseline.OVERVIEW)
        self.check_copy(prior, baseline.HISTORY_OVERVIEW)
        self.assertEqual(state._shown_row(self.db, 1)[0], current)
        self.assertEqual(state._shown_row(self.db, 2)[0], other)
        self.assertEqual(self.rows(state.KIND)[0], untouched)

    def test_drop_kept_retains_exactly_one_copy_and_rejects_conflicting_history(self):
        self.overview("first")
        second = self.overview("second")
        prior, = self.rows(state.KIND)
        draft = self.overview("pending", False, keep=second)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for _ in range(2):
                baseline.retain_context_tx(self.db, baseline.OVERVIEW, 1, [prior])
        self.check_copy(prior, baseline.HISTORY_OVERVIEW)
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
            self.db.execute("UPDATE artifacts SET model='conflict' WHERE kind=?", (baseline.HISTORY_OVERVIEW,))
            state._drop_kept_tx(self.db, 1)
        self.assertEqual(state._shown_row(self.db, 1)[0], second)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.assertTrue(state._drop_kept_tx(self.db, 1))
        self.check_copy(prior, baseline.HISTORY_OVERVIEW)
        self.assertEqual(state._shown_row(self.db, 1)[0], draft)

    def test_history_loss_rolls_back_publication_and_all_replaced_parts(self):
        self.overview("first")
        self.overview("second")
        self._save_parts(1)
        self._save_parts(state.context_plan.MAX_SOURCE_FACTS + 1)
        for kind, history, write in ((state.KIND, baseline.HISTORY_OVERVIEW, lambda: self.overview("new")),
                                     (state.CHUNK, baseline.HISTORY_CHUNK, lambda: self._save_parts(0))):
            with self.subTest(kind=kind):
                original = self.rows(kind)
                self.db.execute(f"""CREATE TEMP TRIGGER lose_history AFTER INSERT ON artifacts
                    WHEN NEW.kind='{kind}' BEGIN DELETE FROM artifacts
                    WHERE artifact_id=(SELECT MIN(artifact_id) FROM artifacts WHERE kind='{history}'); END""")
                with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"):
                    write()
                self.db.execute("DROP TRIGGER lose_history")
                self.assertEqual(self.rows(kind), original)
                self.assertFalse(self.rows(history))

    def test_completed_scan_and_all_parts_survive_replacement_and_reset_with_publication(self):
        import cloud_policy

        self.overview("first")
        self.overview("second")
        self.overview("new")
        self.scan({"complete": True, "facts": ["first"]})
        self.scan({"complete": True, "facts": ["second"]})
        self.scan({"complete": True, "facts": ["second"], "audited": True})
        prior, = self.rows(state.SCAN)
        self.scan({"complete": True, "facts": ["new"]})
        self.check_copy(prior, baseline.HISTORY_SCAN)
        self._save_parts(1)
        self._save_parts(2 * state.context_plan.MAX_SOURCE_FACTS + 1)
        parts = self.rows(state.CHUNK)
        self._save_parts(0)
        copies = self.rows(baseline.HISTORY_CHUNK)
        self.assertCountEqual([(json.loads(row["meta"])["artifact_id"], json.loads(row["meta"])["meta"], row["content"])
                               for row in copies], [(row["artifact_id"], row["meta"], row["content"]) for row in parts])
        self.assertTrue(self.replace("first"))
        self.assertTrue(self.replace("second"))
        previous, = self.rows(contract.KIND)
        self.assertTrue(self.replace("new"))
        self.check_copy(previous, baseline.HISTORY_EXTRACTION)
        cloud_policy.stop(self.ledger)
        cfg = {"extract": {"patient_context": {"enabled": False}}}
        with TemporaryDirectory() as folder:
            backup = Path(folder) / "patient-context-reset-synthetic.db"
            backup.write_bytes(b"synthetic")
            now = backup.stat().st_mtime
            preview = patient_context_reset.preview(self.db, cfg=cfg, now=now)
            self.assertIsNone(preview["refusal"])
            req = {"command_id": "synthetic", "reason": "rebuild", "preview_hash": preview["preview_hash"],
                   "backup": {"name": backup.name, "bytes": backup.stat().st_size}}
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                error, result = patient_context_reset.apply_tx(self.db, req, now, cfg=cfg, backup_dir=folder)
            self.assertIsNone(error)
        for kind in (baseline.HISTORY_OVERVIEW, baseline.HISTORY_SCAN, baseline.HISTORY_CHUNK):
            self.assertGreater(result["erased"]["kinds"][kind], 0)
            self.assertFalse(self.rows(kind))
        self.check_copy(previous, baseline.HISTORY_EXTRACTION)

    def test_rewriting_the_same_result_or_progress_does_not_add_displaced_history(self):
        for value in ("first", "second", "second"):
            self.overview(value)
            self.assertTrue(self.replace(value))
            self._save_parts(len(value))
            with self.db:
                state._replace(self.ledger, state.PROGRESS, 1, {"cursor": value}, {})
        for kind in (baseline.HISTORY_OVERVIEW, baseline.HISTORY_EXTRACTION, baseline.HISTORY_CHUNK):
            self.assertFalse(self.rows(kind))

    def test_source_change_is_not_an_audit_only_rewrite_even_with_identical_facts(self):
        for source_sig in ("first", "second", "new"):
            with self.db:
                state._replace(self.ledger, state.SCAN, 1, {"complete": True, "facts": []},
                               {"source_sig": source_sig, "model": "synthetic"}, 1)
            if source_sig == "second":
                prior, = self.rows(state.SCAN)
        self.check_copy(prior, baseline.HISTORY_SCAN)

    def test_edit_captures_second_generation_before_invalidation_and_never_archives_it_twice(self):
        for n in (1, 2):
            self.assertTrue(self.replace(str(n)))
            self.scan({"complete": True, "facts": [str(n)]})
            self._save_parts(n)
        current = [(self.rows(kind)[0], history) for kind, history in (
            (contract.KIND, baseline.HISTORY_EXTRACTION), (state.SCAN, baseline.HISTORY_SCAN),
            (state.CHUNK, baseline.HISTORY_CHUNK))]
        self._edit_original()
        for row, history in current:
            self.assertTrue(json.loads(self.rows(row["kind"])[0]["meta"])["invalidated"])
            self.check_copy(row, history)
        self.scan({"complete": False})
        self._save_parts(0)
        for row, history in current:
            self.check_copy(row, history)

    def test_legacy_part_without_unit_key_survives_chunk_key_replacement(self):
        self._save_parts(1)
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.unit_key') WHERE kind=?", (state.CHUNK,))
        first, = self.rows(state.CHUNK)
        self._save_parts(2)
        self.check_copy(first, baseline.CHUNK)
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.unit_key') WHERE kind=?", (state.CHUNK,))
        second, = self.rows(state.CHUNK)
        self._save_parts(3)
        self.check_copy(second, baseline.HISTORY_CHUNK)

    def test_same_generation_rewrite_still_keeps_the_first_comparison(self):
        self.assertTrue(self.replace("identical"))
        self.overview("identical")
        self._save_parts(1)
        first = [(self.rows(kind)[0], comparison) for kind, comparison in (
            (contract.KIND, baseline.EXTRACTION), (state.KIND, baseline.OVERVIEW), (state.CHUNK, baseline.CHUNK))]
        for _ in range(2):
            self.assertTrue(self.replace("identical"))
            self.overview("identical")
            self._save_parts(1)
            for row, comparison in first:
                self.check_copy(row, comparison)
            for history in (baseline.HISTORY_EXTRACTION, baseline.HISTORY_OVERVIEW, baseline.HISTORY_CHUNK):
                self.assertFalse(self.rows(history))

    def test_last_write_cannot_erase_history_after_a_successful_replacement(self):
        self.overview("first")
        self.overview("second")
        original = self.rows(state.KIND)
        self.db.execute(f"""CREATE TEMP TRIGGER lose_history AFTER INSERT ON artifacts
            WHEN NEW.kind='{state.PROGRESS}' BEGIN
            DELETE FROM artifacts WHERE kind='{baseline.HISTORY_OVERVIEW}'; END""")
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            with baseline.verify_displacements(self.db):
                state._replace(self.ledger, state.KIND, 1, {"summary": "new"}, {"published": True})
                self.assertEqual(len(self.rows(baseline.HISTORY_OVERVIEW)), 1)
                state._replace(self.ledger, state.PROGRESS, 1, {"cursor": 2}, {})
        self.assertEqual(self.rows(state.KIND), original)
        self.assertFalse(self.rows(baseline.HISTORY_OVERVIEW))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            with baseline.verify_displacements(self.db):
                state._replace(self.ledger, state.KIND, 1, {"summary": "unused"}, {"published": True})
                self.db.rollback()
        self.assertEqual(self.rows(state.KIND), original)
