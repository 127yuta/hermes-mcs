"""Current original chunks keep the checkpoint's membership and all-part checks."""
import json
import sqlite3
import unittest

from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger_schema import ARTIFACTS_LOOKUP_INDEX_SQL
import patient_context_artifacts as artifacts


class OriginalRows(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind TEXT, project_id INTEGER, '
                        'message_id INTEGER, content TEXT, model TEXT, meta TEXT, created_at REAL)')
        self.db.execute(ARTIFACTS_LOOKUP_INDEX_SQL)
        occurrence = dict(source_binding='a' * 64, first_seen=1,
                          scope=dict(project_id=1, project_type=None, karte_id=None, is_archived=0))
        self.scan = dict(source_occurrence_version=1, source_occurrence=occurrence, complete=True)
        self.meta = {VERSION_KEY: CURRENT_VERSION, 'contract': {}, 'source_sig': 'b' * 64,
                     'source_binding': occurrence['source_binding'], 'source_key': 7,
                     'unit_key': 'c' * 64, 'chunk_key': 'd' * 64, **self.scan}

    def add(self, *, pid=1, mid=7, part=0, parts=1, content=None, **meta):
        if content is None:
            content = json.dumps(dict(chunk_span=[0, 8], part=part, parts=parts, facts=[]))
        return self.db.execute('INSERT INTO artifacts VALUES(NULL,?,?,?,?,?,?,1)',
            (artifacts.ORIGINAL_KIND, pid, mid, content, '合成', json.dumps({**self.meta, **meta}))).lastrowid

    def read(self, **kwargs):
        return artifacts.original_rows(self.db, 1, self.meta['source_key'], self.meta, self.scan,
                                       body_size=8, current_only=True, **kwargs)

    def test_one_read_keeps_order_scope_and_checks_parts_outside_requested_ids(self):
        first = self.add(part=1, parts=2)
        self.add(pid=2)
        self.add(mid=8, source_key=8)
        self.add(**{VERSION_KEY: '0.1'})
        self.add(source_occurrence={**self.scan['source_occurrence'], 'first_seen': 2})
        self.add(contract={'generation': 2})
        self.add(invalidated=True, content='x' * 500000)
        last = self.add(part=0, parts=2)
        self.db.execute("UPDATE artifacts SET content=CAST(x'ff' AS TEXT) WHERE artifact_id=2 OR message_id=8 "
                        "OR json_extract(meta,'$.source_occurrence.first_seen')=2")
        self.db.row_factory = sqlite3.Row
        expected = [dict(row) for row in self.db.execute(
            'SELECT * FROM artifacts WHERE artifact_id IN (?,?) ORDER BY artifact_id', (first, last))]
        self.db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 3)
        self.db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 262144)
        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            self.assertEqual(self.read(), expected)
        finally:
            self.db.set_trace_callback(None)
        self.assertEqual(sum(sql.startswith('SELECT') for sql in statements), 1)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.read(artifact_ids=[last]), expected[1:])
        self.db.execute('DELETE FROM artifacts WHERE artifact_id=?', (first,))
        with self.assertRaisesRegex(ValueError, 'patient_context_artifact_invalid'):
            self.read(artifact_ids=[last])

    def test_small_invalidated_body_is_not_prefetched(self):
        ignored = self.add(invalidated=True, content='synthetic')
        kept = self.add()
        bodies = []

        def observe(cursor, values):
            if len(values) > 4 and values[0] == ignored:
                bodies.append(values[4])
            return values

        self.db.row_factory = observe
        self.assertEqual([row['artifact_id'] for row in self.read()], [kept])
        self.assertEqual(bodies, [None])

    def test_large_selected_part_retains_full_rows_and_rechecks_the_next_read(self):
        self.meta['source_key'] = 'attachment_ocr:2:1'
        self.add(mid=None, part=1, parts=2)
        large = json.dumps(dict(chunk_span=[0, 8], part=0, parts=2, facts=[], extra='合' * 33000), ensure_ascii=False)
        aid = self.add(mid=0, content=large)
        self.assertEqual([row['content'] for row in self.read(artifact_ids=[aid])], [large])
        self.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.source_sig',?) WHERE artifact_id=?", ('e' * 64, aid))
        with self.assertRaisesRegex(ValueError, 'patient_context_artifact_invalid'):
            self.read()

    def test_large_middle_part_only_fetches_missing_body_and_keeps_order(self):
        first = self.add(part=2, parts=3)
        large = json.dumps(dict(chunk_span=[0, 8], part=0, parts=3, facts=[], extra='x' * 33000))
        middle = self.add(content=large)
        last = self.add(part=1, parts=3)
        fetched = []

        def track_full_rows(cursor, values):
            if len(cursor.description) > 1 and cursor.description[1][0] == 'kind':
                fetched.append(values[0])
            return values

        self.db.row_factory = track_full_rows
        rows = self.read()
        self.assertEqual(fetched, [middle])
        self.assertEqual([row['artifact_id'] for row in rows], [first, middle, last])
        self.assertEqual(rows[1]['content'], large)
        self.assertEqual(self.read(artifact_ids=[last, first]), [rows[0], rows[2]])

    def test_partial_scan_and_legacy_id_filter_keep_their_selection_rules(self):
        self.scan['complete'] = False
        aid = self.add(content=json.dumps(dict(chunk_span=[0, 4], part=0, parts=1, facts=[])))
        self.assertEqual([row['artifact_id'] for row in self.read()], [aid])
        self.scan['complete'] = True
        with self.assertRaisesRegex(ValueError, 'patient_context_artifact_invalid'):
            self.read()
        self.db.execute("UPDATE artifacts SET meta='{}'")
        self.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta) VALUES(?,1,7,CAST(x'ff' AS TEXT),'{}')",
                        (artifacts.ORIGINAL_KIND,))
        rows = artifacts.original_rows(self.db, 1, 7, {}, {}, artifact_ids=[aid])
        self.assertEqual([row['artifact_id'] for row in rows], [aid])

    def test_invalid_metadata_is_rejected_before_selection_and_changes_are_fenced(self):
        aid = self.add()
        self.add(invalidated=True)
        self.db.execute("""UPDATE artifacts SET meta='{"source_key":7,' || substr(meta,2) WHERE artifact_id!=?""", (aid,))
        with self.assertRaisesRegex(ValueError, 'patient_context_artifact_invalid'):
            self.read(artifact_ids=[aid])
        self.db.execute('DELETE FROM artifacts WHERE artifact_id!=?', (aid,))

        def change(cursor, values):
            if cursor.description[0][0] == 'artifact_id':
                self.db.execute('UPDATE artifacts SET created_at=2')
            return values

        self.db.row_factory = change
        with self.assertRaisesRegex(ValueError, 'patient_context_artifact_changed'):
            self.read()
