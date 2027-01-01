"""The scan signature keeps its stored value while decoding each row once (synthetic table)."""

import json
import sqlite3

import pytest

import patient_context_refresh_state as state
from inference_version import CURRENT_VERSION, VERSION_KEY, current_meta_pred
from mcs_util import loads_dict, valid_hash
from semantic_testkit import _ledger, _message, _patient


def reference(db, pid, source_keys=None):
    """Frozen copy of the pre-change algorithm: the value stored in scan_sig must not move."""
    rows = [tuple(r) for r in db.execute(
        "SELECT message_id,content,meta FROM artifacts WHERE kind IN (?,?) AND project_id=? AND "
        + current_meta_pred("meta", target=CURRENT_VERSION) + " ORDER BY artifact_id", (state.SCAN, state.CHUNK, pid))]
    if source_keys is not None:
        selected = set(source_keys)
        rows = [row for row in rows if loads_dict(row[2]) is None
                or (loads_dict(row[2]) or {}).get('source_key', row[0]) in selected]
    keys = {(loads_dict(content) or {}).get("accepted_candidate_ref", {}).get("repair_input_key")
            for mid, content, meta in rows if isinstance((loads_dict(content) or {}).get("accepted_candidate_ref"), dict)
            and valid_hash((loads_dict(content) or {})["accepted_candidate_ref"].get("repair_input_key"))}
    for key in sorted(keys):
        rows.extend(tuple(row) for row in db.execute("SELECT message_id,content,meta FROM artifacts WHERE kind=? "
            "AND project_id=? AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.repair_input_key') END=? "
            "ORDER BY artifact_id", (state.SOURCE_REPAIR_CANDIDATE, pid, key)))
    return state._digest(rows)


def build():
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind TEXT, project_id INT, message_id INT, content TEXT, meta TEXT)')
    key = 'a' * 64

    def add(kind, mid, content, meta, pid=1):
        db.execute('INSERT INTO artifacts(kind,project_id,message_id,content,meta) VALUES(?,?,?,?,?)',
                   (kind, pid, mid, content, meta))
    add(state.SCAN, 1, json.dumps({'accepted_candidate_ref': {'repair_input_key': key}}), json.dumps({VERSION_KEY: CURRENT_VERSION, 'source_key': 1}))
    add(state.SCAN, 2, '{}', json.dumps({VERSION_KEY: CURRENT_VERSION, 'source_key': 'x'}))
    add(state.CHUNK, 3, 'not json', json.dumps({VERSION_KEY: CURRENT_VERSION}))
    add(state.CHUNK, 4, '{"accepted_candidate_ref": 5}', json.dumps({VERSION_KEY: CURRENT_VERSION, 'source_key': 9}))
    add(state.SCAN, 5, '{}', json.dumps({VERSION_KEY: CURRENT_VERSION, 'source_key': 1}), pid=2)
    add(state.SOURCE_REPAIR_CANDIDATE, 1, '{"c":1}', json.dumps({'repair_input_key': key}))
    return db


def test_scan_sig_value_is_unchanged_and_each_row_decodes_once(monkeypatch):
    db = build()
    for keys in (None, [1], ['x'], [9], [], [1, 'x', 9]):
        assert state._scan_sig(db, 1, source_keys=keys) == reference(db, 1, keys)
    calls = []
    real = state.loads_dict
    monkeypatch.setattr(state, 'loads_dict', lambda v: calls.append(v) or real(v))
    state._scan_sig(db, 1, source_keys=[1])
    assert len(calls) <= 2 * 4  # 4 current rows x (meta + content), was up to 6 per row


def test_scan_sig_does_not_hold_rows_in_python(monkeypatch):
    import tracemalloc
    db = build()
    big = 'x' * 20000
    for mid in range(100, 400):
        db.execute('INSERT INTO artifacts(kind,project_id,message_id,content,meta) VALUES(?,?,?,?,?)',
                   (state.CHUNK, 1, mid, json.dumps({'b': big}), json.dumps({VERSION_KEY: CURRENT_VERSION, 'source_key': 1})))
    expected = reference(db, 1, [1])
    tracemalloc.start()
    try:
        assert state._scan_sig(db, 1, source_keys=[1]) == expected
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000  # Python rows: 300 x 20 kB = 6 MB if held; SQLite may sort them first


def _real_ledger(tmp_path, count, with_analyze):
    """A ledger with the real indexes: ``count`` scan rows whose message order reverses the artifact order.

    Scans and chunks alternate, every third row has no message, some values are broken, and each
    repair key has two candidates. Another patient and unrelated kinds surround them."""
    ledger = _ledger(tmp_path)
    for pid in (1, 2):
        _patient(ledger, pid)
        ledger.save_messages([_message(pid * 1000 + mid, pid=pid, body='完全合成の投稿です。')
                              for mid in range(count + 1)], project_id=pid)

    def unrelated():
        with ledger.db:
            ledger.db.executemany("INSERT INTO artifacts(kind,project_id,content,meta) VALUES(?,?,'{}','{}')",
                                  [(f'unrelated_{index % 30}', 1 + index % 5) for index in range(1500)])

    def add(kind, pid, mid, content, meta):
        with ledger.db:
            ledger.db.execute('INSERT INTO artifacts(kind,project_id,message_id,content,meta) VALUES(?,?,?,?,?)',
                              (kind, pid, mid, content, meta))
    unrelated()
    for pid in (1, 2):
        for index in range(count):
            mid = None if index % 3 == 2 else pid * 1000 + count - index
            key = f'{index % 2:064x}'
            content = 'not json' if index == 3 else json.dumps(
                {'row': index, 'accepted_candidate_ref': {'repair_input_key': key}})
            add((state.SCAN, state.CHUNK)[index % 2], pid, mid, content, json.dumps(
                {VERSION_KEY: CURRENT_VERSION, 'source_key': mid or f'ocr:{index}',
                 'contract': {'version': index % 2}}))
            if index < 4:
                add(state.SOURCE_REPAIR_CANDIDATE, pid, pid * 1000 + count - index, json.dumps({'candidate': index}),
                    json.dumps({'repair_input_key': key}))
        if count:
            add(state.SCAN, pid, None, '{}', 'not json')
            add(state.SOURCE_REPAIR_CANDIDATE, pid, None, '{}', 'not json')
    unrelated()
    if with_analyze:
        ledger.db.execute('ANALYZE')
    return ledger


@pytest.mark.parametrize('with_analyze', [False, True])
@pytest.mark.parametrize('count', [0, 1, 7])
def test_scan_sig_reads_by_kind_and_keeps_artifact_order(tmp_path, with_analyze, count):
    """The patient's unrelated artifacts are not walked, and the digest input stays in artifact order."""
    ledger = _real_ledger(tmp_path, count, with_analyze)
    try:
        db, statements = ledger.db, []
        db.set_trace_callback(statements.append)
        try:
            state._scan_sig(db, 1)
        finally:
            db.set_trace_callback(None)
        # One scan read, then at most one read for all the referenced repair keys.
        assert len(statements) == 1 + int(count > 0)
        for sql in statements:
            plan = ' '.join(row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + sql))
            assert 'idx_artifacts_lookup' in plan and 'idx_artifacts_project' not in plan

        for pid in (1, 2):
            for keys in (None, [], [pid * 1000 + count], [pid * 1000 + count, 'ocr:2', 'missing']):
                assert state._scan_sig(db, pid, source_keys=keys) == reference(db, pid, keys)
        contract = {'version': 1}
        kept = [tuple(row) for row in db.execute(
            'SELECT message_id,content,meta FROM artifacts NOT INDEXED WHERE kind=? AND project_id=1 '
            'ORDER BY artifact_id', (state.CHUNK,))]
        candidates = [tuple(row) for row in db.execute(
            'SELECT message_id,content,meta FROM artifacts NOT INDEXED WHERE kind=? AND project_id=1 '
            "AND json_valid(meta) AND json_extract(meta,'$.repair_input_key')=? ORDER BY artifact_id",
            (state.SOURCE_REPAIR_CANDIDATE, f'{1:064x}'))]
        assert state._scan_sig(db, 1, contract=contract) == state._digest(kept + (candidates if kept else []))
    finally:
        ledger.close()
