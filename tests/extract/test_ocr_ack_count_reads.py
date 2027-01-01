"""Count OCR availability reads on synthetic ledger snapshots."""
from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

import attachment_ocr as ocr
import attachment_ocr_ack as ack
import ledger
import ledger_schema


def _seed(db, projects):
    db.row_factory = sqlite3.Row
    ledger_schema.initialize(db, schema_version=ledger.SCHEMA_VERSION)
    with db:
        db.executemany("INSERT INTO patients(project_id) VALUES(?)", [(p,) for p in set(projects)])
        for mid, pid in enumerate(projects, 1):
            db.execute("INSERT INTO messages(message_id,project_id,body_state) VALUES(?,?,'full')", (mid, pid))
            db.execute("INSERT INTO attachments(attachment_id,message_id,state,sha256,bytes,downloaded_at) "
                       "VALUES(?,?,'downloaded',?,32,1)", (mid, mid, 'a' * 64))
            doc = dict(schema=ocr.SCHEMA, runtime_contract=ocr.RUNTIME_CONTRACT, attachment_id=mid,
                       input_sha256='a' * 64, input_bytes=32, state='failed', reason='timeout', attempts=1)
            db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES(?,?,?,?,?,1)",
                       (ocr.KIND, pid, mid, json.dumps(doc), json.dumps({'attachment_id': mid})))


def _counts(db, **kwargs):
    statements = []
    db.execute('BEGIN')
    db.set_trace_callback(statements.append)
    try:
        counts = ack.failure_counts(db, **kwargs)
        assert db.in_transaction
    finally:
        db.set_trace_callback(None)
        db.rollback()
    return counts, sum('FROM patients WHERE project_id=' in sql for sql in statements)


def test_individual_source_reads_check_current_scope_in_one_statement(tmp_path):
    with closing(sqlite3.connect(tmp_path / 'synthetic.db')) as db:
        _seed(db, [1, 2])
        statements = []
        db.set_trace_callback(statements.append)
        try:
            source = ocr._source(db, 1, 1)
        finally:
            db.set_trace_callback(None)
        assert len(statements) == 1
        assert source['project_id'] == source['attachment_id'] == 1
        assert ocr._source(db, 1, 2) is None
        for archived, state, reason in [(1, None, None), (0, 'forbidden', None),
                                        (0, None, 'access_revoked'), (0, 'あ' * 342, None), (0, None, b'bad')]:
            with db:
                db.execute('UPDATE patients SET is_archived=?,fetch_state=?,fetch_reason=? WHERE project_id=1',
                           (archived, state, reason))
            assert ocr._source(db, 1, _scope_by_project={1: True}) is None
            assert ocr._source(db, 2)['project_id'] == 2
        with db:
            db.execute('UPDATE patients SET is_archived=0,fetch_state=NULL,fetch_reason=NULL WHERE project_id=1')
        assert ocr._source(db, 1) == source
        with db:
            db.execute("UPDATE messages SET body_state='deleted' WHERE message_id=1")
        assert ocr._source(db, 1) is None


def test_counts_share_only_availability_and_keep_attachment_order(tmp_path):
    with closing(sqlite3.connect(tmp_path / 'synthetic.db')) as db:
        _seed(db, [1, 2, 1, 2, 1, 1])
        with db:
            db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=2")
            db.execute("UPDATE messages SET body_state='deleted' WHERE message_id=5")
            db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                       "SELECT kind,project_id,message_id,json_set(content,'$.state','empty'),meta,2 "
                       "FROM artifacts WHERE message_id=3")
        db.execute('PRAGMA query_only=ON')
        counts, reads = _counts(db)
        assert reads == 2
        assert counts['queue_status'] == 'known'
        assert counts['pending_failed'] == counts['unacknowledged_pending_failed'] == 2
        cohort = []
        for aid in (1, 6):
            _, prior, pending = ack.observe_failure(db, aid)
            assert pending
            cohort.append([prior['artifact_id'], ack.payload_hash(prior), None, False])
        assert counts['failure_cohort'] == ack.payload_hash(cohort)


def test_scope_is_rechecked_on_each_read_and_each_single_observation(tmp_path):
    with closing(sqlite3.connect(tmp_path / 'synthetic.db')) as db:
        _seed(db, [1, 1])
        original, reads = _counts(db)
        assert reads == 1 and original['pending_failed'] == 2
        for archived, state, reason in [(1, None, None), (0, 'forbidden', None), (0, None, 'permission_denied'),
                                        (0, b'bad', None), (0, None, b'bad'), (0, 'x' * 1025, None)]:
            with db:
                db.execute('UPDATE patients SET is_archived=?,fetch_state=?,fetch_reason=?', (archived, state, reason))
            denied, reads = _counts(db)
            assert reads == 1 and denied['pending_failed'] == 0
            assert ack.observe_failure(db, 1) == (None, None, False)
            with db:
                db.execute('UPDATE patients SET is_archived=0,fetch_state=NULL,fetch_reason=NULL')
            assert ack.observe_failure(db, 1)[2]
            assert _counts(db) == (original, 1)


def test_exhausted_failure_rechecks_scope_for_each_proof(tmp_path):
    with closing(sqlite3.connect(tmp_path / 'synthetic.db')) as db:
        _seed(db, [1, 1])
        with db:
            db.execute("UPDATE artifacts SET content=json_set(content,'$.attempts',3,"
                       "'$.reason','output_schema_table_overlap')")
        counts, reads = _counts(db)
        assert reads == 3  # One initial check and two independent target checks.
        assert counts['exhausted_failed'] == counts['unacknowledged_pending_failed'] == 2
        assert counts['acknowledged_exhausted'] == 0


def test_deadline_and_overflow_leave_a_partial_prefix(tmp_path):
    with closing(sqlite3.connect(tmp_path / 'synthetic.db')) as db:
        _seed(db, [1] * 256 + [2])
        expired, reads = _counts(db, deadline=0)
        assert reads == expired['pending_failed'] == 0
        assert expired['queue_status'] == 'partial'
        with patch.object(ack, 'time') as clock:
            clock.monotonic.side_effect = [0, 0, 0, 1]
            prefix, reads = _counts(db, deadline=1)
        assert reads == 1 and prefix['pending_failed'] == 2
        assert prefix['queue_status'] == 'partial'
        limited, reads = _counts(db)
        assert reads == 1 and limited['pending_failed'] == 256
        assert limited['queue_status'] == 'partial'
