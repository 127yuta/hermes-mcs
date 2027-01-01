"""Synthetic selection costs and the SQL replay boundary before exact proof."""
from contextlib import closing
import json
import sqlite3
import time

import extract_llm
from common_testkit import ledger_fixture
from inference_version import CURRENT_VERSION, VERSION_KEY
from mcs_queries import selected_artifact_proof_valid
from patient_context_quality_receipts import _quality_read

led = ledger_fixture(patients=(1,))


def _seed(led):
    led.db.execute("INSERT INTO messages(message_id,project_id,body_text,content_hash) VALUES(1,1,'synthetic',?)",
                   ('a' * 64,))
    return led.artifact_add('extract_llm', '{}', project_id=1, message_id=1, model='synthetic',
                            meta={VERSION_KEY: CURRENT_VERSION, 'hash': 'a' * 64})


def test_material_selection_reads_twice_and_still_calls_exact_proof(led, monkeypatch):
    aid = _seed(led)
    db = led.db
    calls = []

    def verify(connection, row, **kwargs):
        assert connection is db and db.in_transaction
        calls.append((row['message_id'], row['project_id'], kwargs))
        return {'state': 'attention', 'partial_verified': True}

    monkeypatch.setattr(extract_llm, 'material_proof_for_message', verify)
    statements = []
    db.set_trace_callback(statements.append)
    try:
        assert selected_artifact_proof_valid(db, aid, material=True, adverse_review=False, allow_partial=True)
    finally:
        db.set_trace_callback(None)
    assert not db.in_transaction
    assert len([sql for sql in statements if sql.lstrip().upper().startswith('SELECT')]) == 2
    assert calls == [(1, 1, dict(model='synthetic', expected_artifact_id=aid, adverse_review=False, allow_partial=True))]
    assert not selected_artifact_proof_valid(db, aid, material=True)
    assert calls[-1][2] == dict(model='synthetic', expected_artifact_id=aid, adverse_review=True)


def test_newer_marker_and_source_binding_preserve_legacy_reads(led, monkeypatch):
    aid = _seed(led)
    db = led.db
    monkeypatch.setattr(extract_llm, 'material_proof_for_message', lambda *a, **kw: {'state': 'complete'})
    newer = led.artifact_add('extract_llm', json.dumps({'__mcs_internal_proof_v1': None}),
                             message_id=1, model='synthetic', meta={VERSION_KEY: CURRENT_VERSION})
    for material in (False, True):
        assert not selected_artifact_proof_valid(db, aid, material=material)
        assert not selected_artifact_proof_valid(db, newer, material=material)
    db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',1) WHERE artifact_id=?", (newer,))
    assert selected_artifact_proof_valid(db, aid, material=True)
    db.execute('UPDATE messages SET project_id=2 WHERE message_id=1')
    assert selected_artifact_proof_valid(db, aid)
    assert not selected_artifact_proof_valid(db, aid, material=True)
    assert db.in_transaction
    db.rollback()
    assert not selected_artifact_proof_valid(db, aid, material=True)


def test_quality_replay_ignores_seen_time_but_detects_new_marker(led, monkeypatch):
    aid = _seed(led)
    monkeypatch.setattr(extract_llm, 'material_proof_for_message', lambda *a, **kw: {'state': 'complete'})
    value, matches = _quality_read(led, time.monotonic() + 60, lambda reader:
                                  selected_artifact_proof_valid(reader.db, aid, material=True))
    assert value and matches()
    path = led.db.execute('PRAGMA database_list').fetchone()[2]
    with closing(sqlite3.connect(path)) as writer:
        writer.execute('UPDATE messages SET updated_seen=1 WHERE message_id=1')
        writer.commit()
        assert matches()
        writer.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta) "
                       "VALUES('extract_llm',1,1,'{}',?)",
                       (json.dumps({VERSION_KEY: CURRENT_VERSION, 'internal_proof_version': 1}),))
        writer.commit()
        assert not matches()
