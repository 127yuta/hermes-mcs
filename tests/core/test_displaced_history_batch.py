"""Bound archive work to the displaced group and preserve each source's exact identity."""
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

import inference_baseline as archive


def original(key, *, generation=None):
    return dict(artifact_id=key, project_id=7, message_id=17, created_at=1000.25 + key,
                kind="extract_llm" if generation is not None else archive.context_artifacts.ORIGINAL_KIND,
                content=f'{{ "source" : "合成 {key}" }}', model=f"model-{key}",
                meta=json.dumps({"part": key, "extract_version": generation, "source_key": 17, "unit_key": "unit"}))


class DisplacedHistoryBatch(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT, project_id INTEGER, message_id INTEGER, content TEXT, model TEXT, meta TEXT, created_at REAL)""")
        self.db.execute("CREATE INDEX idx_artifacts_lookup ON artifacts(kind,project_id,message_id)")
        self.enterContext(patch.object(archive.time, "time", return_value=200000.0))
        self.db.execute("BEGIN IMMEDIATE")

    def retain(self, parts):
        return archive._retain_displaced_tx(self.db, archive.CHUNK, archive.HISTORY_CHUNK, 7, parts, slot="unit")

    def measured(self, parts):
        queries = []
        writes = self.db.total_changes
        self.db.set_trace_callback(queries.append)
        try:
            with patch.object(json, "loads", wraps=json.loads) as decode:
                copies = self.retain(parts)
        finally:
            self.db.set_trace_callback(None)
        return copies, (sum(q.lstrip().upper().startswith("SELECT") for q in queries),
                        decode.call_count, self.db.total_changes - writes)

    def check_copy(self, copy, source):
        meta = json.loads(copy["meta"])
        for key in ("artifact_id", "kind", "project_id", "created_at", "meta"):
            self.assertEqual(meta[key], source[key])
        for key in ("message_id", "content", "model"):
            self.assertEqual(copy[key], source[key])
        self.assertEqual(copy["project_id"], 7)
        archive.verify_tx(self.db, copy)

    def test_first_and_repeated_batch_read_only_two_groups_in_original_order(self):
        first = [original(i) for i in range(101, 133)]
        later = [original(i) for i in range(232, 200, -1)]
        self.retain(first)
        inserted, new_cost = self.measured(later)
        repeated, replay_cost = self.measured(later[::-1])
        for witnesses, expected in ((inserted, later), (repeated, later[::-1])):
            self.assertEqual(len(witnesses), 64)
            for row, source in zip(witnesses, first + expected, strict=True):
                self.check_copy(row, source)
        self.assertEqual((new_cost, replay_cost), ((2, 32, 32), (2, 64, 0)))

    def test_mixed_generation_extraction_uses_an_exact_prior_copy_only_once(self):
        for generation, kind, alternate in (
                (archive.LLM_EXTRACT_VERSION - 1, archive.UPGRADE_EXTRACTION, archive.HISTORY_EXTRACTION),
                (archive.LLM_EXTRACT_VERSION, archive.HISTORY_EXTRACTION, archive.UPGRADE_EXTRACTION)):
            with self.subTest(generation=generation):
                self.db.execute("DELETE FROM artifacts")
                archive.retain_extraction_tx(self.db, 7, original(101, generation=generation))
                row = dict(original(102, generation=generation), project_id=None)
                first, saved = archive.retain_extraction_tx(self.db, 7, row)
                self.assertEqual(saved["kind"], kind)
                self.db.execute("UPDATE artifacts SET kind=? WHERE artifact_id=?", (alternate, saved["artifact_id"]))
                before = self.db.total_changes
                baseline, reused = archive.retain_extraction_tx(self.db, 7, row)
                self.assertEqual(self.db.total_changes, before)
                self.assertEqual(baseline["artifact_id"], first["artifact_id"])
                self.assertEqual(reused["artifact_id"], saved["artifact_id"])
                self.check_copy(reused, row)

    def test_cross_generation_duplicate_is_rejected_even_after_the_last_write(self):
        archive.retain_extraction_tx(self.db, 7, original(101, generation=archive.LLM_EXTRACT_VERSION))
        old = original(102, generation=archive.LLM_EXTRACT_VERSION - 1)
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            with archive.verify_displacements(self.db):
                archive.retain_extraction_tx(self.db, 7, old)
                self.db.execute("""INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at)
                    SELECT ?,project_id,message_id,'{}',model,meta,created_at FROM artifacts WHERE kind=?""",
                    (archive.HISTORY_EXTRACTION, archive.UPGRADE_EXTRACTION))
        self.assertEqual(self.db.execute("SELECT count(*) FROM artifacts").fetchone()[0], 1)

    def test_partial_replay_with_many_unrelated_rows_only_reads_the_requested_ids(self):
        self.retain([original(1)])
        parts = [original(i) for i in range(100, 112)]
        self.retain(parts[::2])
        self.db.executemany("""INSERT INTO artifacts(kind, project_id, message_id, meta, content)
            VALUES(?, 7, 17, json_object('slot', CAST(? AS TEXT), 'artifact_id', ?), 'unrelated')""",
            ((archive.HISTORY_CHUNK, key, key) for key in range(2000, 12000)))
        copies, cost = self.measured(parts)
        self.assertEqual(cost, (2, 7, 6))
        self.assertEqual([copy["inserted"] for copy in copies[1:]], [False, True] * 6)
        for copy, source in zip(copies[1:], parts, strict=True):
            self.check_copy(copy, source)

    def test_conflicts_or_lost_proof_abort_the_entire_group(self):
        self.retain([original(1)])
        self.retain([original(2), original(3)])
        self.db.commit()
        before = [tuple(row) for row in self.db.execute("SELECT * FROM artifacts")]
        for change in ("content='other'", "model='other'", "meta=json_set(meta,'$.project_id',8)",
                       "meta=json_set(meta,'$.created_at',0)", "meta=json_set(meta,'$.meta','other')",
                       "meta=json_set(meta,'$.kind','other')", "meta=json_set(meta,'$.slot','4')",
                       "meta=json_set(meta,'$.artifact_id',4)"):
            with self.subTest(change=change), self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
                self.db.execute(f"UPDATE artifacts SET {change} WHERE kind=? AND json_extract(meta,'$.slot')='3'",
                                (archive.HISTORY_CHUNK,))
                self.retain([original(4), original(3), original(2)])
            self.assertEqual([tuple(row) for row in self.db.execute("SELECT * FROM artifacts")], before)
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            with archive.verify_displacements(self.db):
                self.retain([original(4), original(3), original(2)])
                self.db.execute("DELETE FROM artifacts WHERE kind=? AND json_extract(meta,'$.slot')='4'",
                                (archive.HISTORY_CHUNK,))
        self.assertEqual([tuple(row) for row in self.db.execute("SELECT * FROM artifacts")], before)

    def test_group_rejects_inconsistent_scope_and_conflicting_originals(self):
        for other in (dict(original(2), message_id=18), dict(original(2), project_id=8),
                      dict(original(1), content="other")):
            with self.subTest(other=other), self.assertRaises(RuntimeError):
                self.retain([original(1), other])
        self.assertFalse(self.db.execute("SELECT 1 FROM artifacts").fetchone())

    def test_corrupt_or_ambiguous_metadata_cannot_authorize_replacing_a_group(self):
        self.retain([original(1)])
        self.retain([original(2)])
        self.db.commit()
        for corrupt in ("'{'", """'{"slot":"wrong",' || substr(meta,2)""",
                        """'{"project_id":8,' || substr(meta,2)"""):
            with self.subTest(corrupt=corrupt), self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
                self.db.execute(f"UPDATE artifacts SET meta={corrupt} WHERE kind=?", (archive.HISTORY_CHUNK,))
                self.retain([original(2), original(3)])

    def test_existing_cross_generation_conflict_prevents_any_replacement(self):
        archive.retain_extraction_tx(self.db, 7, original(101, generation=archive.LLM_EXTRACT_VERSION))
        old = original(102, generation=archive.LLM_EXTRACT_VERSION - 1)
        archive.retain_extraction_tx(self.db, 7, old)
        self.db.execute("""INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at)
            SELECT ?,project_id,message_id,'other',model,meta,created_at FROM artifacts WHERE kind=?""",
            (archive.HISTORY_EXTRACTION, archive.UPGRADE_EXTRACTION))
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            archive.retain_extraction_tx(self.db, 7, old)

    def test_partial_baseline_replay_checks_exact_copy_and_scopes_history_to_the_same_patient_and_post(self):
        self.retain([original(1), original(2)])
        self.retain([original(3)])
        self.db.executemany("""INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at)
            SELECT kind,?,?,'other',model,meta,created_at FROM artifacts
            WHERE kind=? AND project_id=7 AND message_id=17""",
            [(7, 18, archive.HISTORY_CHUNK), (8, 17, archive.HISTORY_CHUNK)])
        witnesses, cost = self.measured([original(3), original(1), original(4)])
        self.assertEqual(cost, (2, 3, 1))
        for copy, key in zip(witnesses, (1, 2, 3, 4), strict=True):
            self.check_copy(copy, original(key))
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"):
            self.retain([dict(original(1), content="other")])
