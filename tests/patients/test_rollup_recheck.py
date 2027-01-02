"""Synthetic context-worker commits during rollup publication on a second WAL connection."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import inference_dependency_loss as loss
from ledger import Ledger
import patient_context_quota as quota
import patient_context_refresh_state as context
import rollup
import rollup_builder
import rollup_scan
import rollup_source_pages
import run_derive


class RollupRecheck(unittest.TestCase):
    def setUp(self):
        path = str(Path(self.enterContext(TemporaryDirectory())) / 'synthetic.db')
        self.ledger = self.enterContext(closing(Ledger(path)))
        self.other = self.enterContext(closing(Ledger(path)))
        self.ledger.ensure_patient(1)
        self.db = self.ledger.db
        with self.db:
            self.db.execute("INSERT INTO messages(message_id,project_id,body_text,body_state,posted_at_ts) "
                            "VALUES(1,1,'完全合成の記録','full',1)")

    def race(self, write):
        build = rollup.build_rollup

        def concurrent(*args, **kwargs):
            result = build(*args, **kwargs)
            with self.other.db:
                write(self.other.db)
            return result

        return patch.object(rollup, 'build_rollup', concurrent)

    def progress(self, db):
        context._replace(self.other, context.PROGRESS, 1, {'last_attempt': 10, 'last_attempt_unit': 1}, {})

    def lease(self, db):
        db.execute("INSERT OR REPLACE INTO fetch_jobs(kind,project_id,message_id,payload,state,next_try,created_at,updated_at) "
                   "VALUES(?,1,0,?,'pending',100,10,10)",
                   (context.QUALITY_CLAIM, json.dumps({'token': 'a' * 32, 'input_key': 'b' * 64})))

    def reserve(self, db):
        self.progress(db)
        now = time.time()
        decision = quota.reserve_tx(db, 1, 'b' * 64, now=now, lease_until=now + 300)
        self.assertTrue(quota.begin_tx(db, 1, decision['claim'], now=now))

    def cached(self):
        return self.db.execute("SELECT * FROM artifacts WHERE kind='patient_rollup'").fetchall()

    def test_context_bookkeeping_does_not_keep_deferring_derive(self):
        for write in (self.progress, self.lease, self.reserve, self.progress, self.lease):
            result = {'errors': [], 'extracted_pids': [1]}
            with self.race(write), patch.object(rollup, '_publication_source_signature',
                                                wraps=rollup._publication_source_signature) as witness:
                run_derive._derive_rollups(self.ledger, result, time.monotonic() + 30, {})
            self.assertEqual(result['errors'], [])
            self.assertEqual(result['rollups'], 1)
            self.assertEqual(witness.call_count, 2)
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(rollup_scan.scan_dirty_projects(self.ledger, cfg={}).dirty, ())
        self.assertEqual(len(self.cached()), 1)

    def test_progress_does_not_mask_input_quality_or_unknown_changes(self):
        rollup.rebuild(self.ledger, 1)
        before = self.cached()
        for kind in (context.SCAN, context.CHUNK, context.KIND, context.QUALITY_PASS, context.SOURCE_REPAIR,
                     'extract_llm_context_v1', 'extract_feedback_v1', loss.KIND, 'patient_context_unknown', None):
            def write(db):
                self.progress(db)
                db.execute("INSERT INTO artifacts(kind,project_id,content) VALUES(?,1,'{}')", (kind,))

            with self.subTest(kind=kind), self.race(write), self.assertRaises(rollup_builder.RollupSourceChanged):
                rollup.rebuild(self.ledger, 1)
            self.assertEqual(self.cached(), before)
            self.assertFalse(self.db.in_transaction)

    def test_corrupt_bookkeeping_and_source_edits_are_still_guarded(self):
        for write, sql in (
            (self.lease, "UPDATE messages SET body_text='完全合成の修正' WHERE message_id=1"),
            (self.reserve, "UPDATE artifacts SET content='{}' WHERE kind='patient_context_generation_v1'"),
            (self.progress, "UPDATE artifacts SET content='{' WHERE kind='patient_context_progress_v1'"),
            (self.progress, "UPDATE artifacts SET meta='{}' WHERE kind='patient_context_progress_v1'"),
            (self.lease, "UPDATE fetch_jobs SET payload='{}'"),
        ):
            with self.subTest(sql=sql), self.race(lambda db: (write(db), db.execute(sql))), self.assertRaises(
                    rollup_builder.RollupSourceChanged):
                rollup.rebuild(self.ledger, 1)
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(self.cached(), [])

    def test_bookkeeping_never_extends_expiry_or_work_deadline(self):
        with self.race(self.progress), patch.object(rollup, '_completion_valid_until', return_value=1), \
                self.assertRaises(rollup_builder.RollupSourceChanged):
            rollup.rebuild(self.ledger, 1)
        with patch.object(rollup_source_pages.time, 'monotonic', return_value=1) as clock:
            def expire(db):
                self.lease(db)
                clock.return_value = 2

            with self.race(expire), self.assertRaises(rollup_source_pages.RollupDeadlineExceeded):
                rollup.rebuild(self.ledger, 1, deadline=2)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.cached(), [])

    def test_one_dependency_read_per_rebuild_matches_independent_readers(self):
        for _ in range(2):
            with patch.object(loss, 'read', wraps=loss.read) as read:
                rollup.rebuild(self.ledger, 1)
            read.assert_called_once_with(self.db, 1)
            saved, = self.cached()
            expected = rollup.build_rollup(self.db, 1)
            self.assertEqual(rollup.content_fingerprint(expected), rollup.content_fingerprint(json.loads(saved['content'])))
            self.assertEqual(json.loads(saved['meta'])['message_sig'],
                             rollup._message_source_signature(self.db, 1, time.time()))
            with self.db:
                self.db.execute("INSERT INTO artifacts(kind,project_id,content,meta) VALUES(?,1,'{}','{}')", (loss.KIND,))
        self.assertFalse(expected['clinical_state']['dependencies']['complete'])
