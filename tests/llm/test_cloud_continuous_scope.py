"""Receipt-bound continuous history scopes with synthetic source occurrences."""
import extract_llm_context
import extract_llm_prepare
import extract_llm_provider
import extract_llm_qc
import extract_llm_resident
import extract_llm_runner
import extract_llm_selection
import extract_llm_store
import semantic_due_selection
import semantic_job_processor
import semantic_job_run
import json
import time

import pytest

import cloud_policy
import extract_llm
import cloud_inference
import semantic_drain
from semantic_testkit import _cfg, _ledger, _message, _patient
from test_cloud_response_recovery import legacy_cloud_routes


@pytest.fixture
def history(tmp_path):
    ledger = _ledger(tmp_path)
    _patient(ledger)
    ledger.save_messages([_message()])
    with ledger.db:
        ledger.db.execute('UPDATE messages SET first_seen=?', (time.time() - 1200,))
        ledger.db.execute('UPDATE message_revisions SET observed_at=?', (time.time() - 1200,))
    yield ledger
    ledger.close()


def _continuous(ledger, command='synthetic-resume', *, receipt=True):
    meta = {'command_id': command, 'actor': 'synthetic', 'reason': 'synthetic'}
    with ledger.db:
        ledger.db.execute('BEGIN IMMEDIATE')
        cloud_policy.capture_history_tx(ledger.db, command, time.time(), continuous=True)
        ledger.db.execute("INSERT INTO artifacts(kind,content,meta) VALUES('cloud_control','running',?)",
                          (json.dumps(meta),))
        if receipt:
            doc = {**meta, 'outcome': 'applied', 'control': 'running'}
            ledger.db.execute('INSERT INTO command_receipts VALUES(?,?,?,?,?,?,?)',
                              (command, 'synthetic-hash', None, None, 'applied', json.dumps(doc), time.time()))


def test_continuous_scope_requires_the_committed_human_receipt(history):
    _continuous(history, receipt=False)
    assert not cloud_policy.history_thread_allowed(history.db, 1, 1)
    assert cloud_policy.history_thread_snapshot(history.db, 1, 1) is None


@pytest.mark.parametrize('mutation', ['receipt', 'control', 'scope'])
def test_continuous_scope_rejects_unbound_or_ambiguous_evidence(history, mutation):
    _continuous(history)
    with history.db:
        if mutation == 'receipt':
            history.db.execute("UPDATE command_receipts SET outcome='rejected'")
        elif mutation == 'control':
            history.db.execute("UPDATE artifacts SET meta='{}' WHERE kind='cloud_control'")
        else:
            history.db.execute("UPDATE artifacts SET content=? WHERE kind='cloud_history_scope'",
                               ('{"version":2,"version":2,"command_id":"synthetic-resume"}',))
    assert not cloud_policy.history_thread_allowed(history.db, 1, 1)


def test_continuous_scope_binds_current_members_and_latest_receipt(history):
    _continuous(history)
    before = cloud_policy.history_thread_snapshot(history.db, 1, 1)
    assert before and cloud_policy.history_thread_allowed(history.db, 1, 1)
    history.save_messages([_message(2, parent=1, body='synthetic reply')])
    after = cloud_policy.history_thread_snapshot(history.db, 1, 1)
    assert after and after != before
    with history.db:
        history.db.execute("INSERT INTO artifacts(kind,content,meta) VALUES('cloud_control','paused','{}')")
    # Stop blocks new sends through the existing global policy; it does not
    # invalidate an already received result with an unchanged source/scope.
    assert cloud_policy.history_thread_snapshot(history.db, 1, 1) == after
    assert cloud_policy.global_block_reason(history) == 'paused'


@pytest.mark.parametrize('field', ['first_seen', 'notified_at', 'revision'])
@pytest.mark.parametrize('age,ready', [(599, False), (600, True)])
def test_target_age_boundary_is_independent_of_thread_members(history, monkeypatch, field, age, ready):
    now = time.time()
    history.save_messages([_message(1, body='synthetic edited source')])
    with history.db:
        history.db.execute('UPDATE messages SET first_seen=?, notified_at=NULL WHERE message_id=1', (now - 1200,))
        history.db.execute('UPDATE message_revisions SET observed_at=? WHERE message_id=1', (now - 1200,))
        if field == 'revision':
            assert history.db.execute('SELECT 1 FROM message_revisions WHERE message_id=1').fetchone()
            history.db.execute('UPDATE message_revisions SET observed_at=? WHERE message_id=1', (now - age,))
        else:
            history.db.execute(f'UPDATE messages SET {field}=? WHERE message_id=1', (now - age,))
    monkeypatch.setattr(cloud_policy.time, 'time', lambda: now)
    assert cloud_policy.history_target_ready(history.db, 1, 1) is ready


def test_target_without_first_seen_is_not_background_ready(history):
    with history.db:
        history.db.execute('UPDATE messages SET first_seen=NULL WHERE message_id=1')
    assert not cloud_policy.history_target_ready(history.db, 1, 1)


def test_legacy_scope_remains_fixed_when_new_reply_arrives(history):
    with history.db:
        history.db.execute('UPDATE messages SET first_seen=?', (time.time() - 1200,))
        history.db.execute('UPDATE message_revisions SET observed_at=?', (time.time() - 1200,))
        cloud_policy.capture_history_tx(history.db, 'synthetic-old-resume', time.time())
    assert cloud_policy.history_thread_allowed(history.db, 1, 1)
    history.save_messages([_message(2, parent=1, body='synthetic reply')])
    assert not cloud_policy.history_thread_allowed(history.db, 1, 1)


def test_scope_snapshot_changes_after_new_resume_even_with_same_members(history):
    _continuous(history)
    before = cloud_policy.history_thread_snapshot(history.db, 1, 1)
    _continuous(history, 'synthetic-other-resume')
    assert cloud_policy.history_thread_snapshot(history.db, 1, 1) != before


@pytest.mark.parametrize('lane', ['extract', 'semantic'])
def test_continuous_scope_selects_history_with_a_later_reply(history, monkeypatch, lane):
    cfg = _cfg('assist', fact_source='shadow', summary_mode='shadow', loop_mode='shadow')
    cfg['cloud_llm'] = {'mode': 'on', 'project_ids': [1]}
    monkeypatch.setattr(extract_llm, 'load_config', lambda *args: cfg)
    monkeypatch.setattr(extract_llm_context, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(extract_llm_prepare, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(extract_llm_provider, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(extract_llm_qc, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(extract_llm_resident, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(extract_llm_runner, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(extract_llm_selection, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(extract_llm_store, 'load_config', extract_llm.load_config)
    monkeypatch.setattr(cloud_inference, 'load_config', lambda *args: cfg)
    monkeypatch.setattr(semantic_drain, 'load_config', lambda *args: cfg)
    monkeypatch.setattr(semantic_due_selection, 'load_config', semantic_drain.load_config)
    for _module in (semantic_job_processor, semantic_job_run):
        monkeypatch.setattr(_module, 'load_config', semantic_drain.load_config)
    monkeypatch.setattr(cloud_policy, 'api_key', lambda *args: 'synthetic-key')
    history.semantic_seed(1, [1], {'source': 'history_import'})
    _continuous(history)
    history.save_messages([_message(2, parent=1, body='synthetic reply')])
    # Under the real closed policy this same non-empty fixture selects nothing;
    # local progression is the live path (covered by the local+POST0 contract
    # tests). The open-route branch only inspects the dormant selector's scope
    # binding for historical paid work.
    if lane == 'semantic':
        assert not semantic_drain._select_cloud_due(history, 'backlog', ('semantic',), False, 4)[0]
    else:
        closed, _ = extract_llm._select_pending(history, 4, None, None, False,
                                                cloud_only=True, prioritize_patients=True)
        assert not closed
    with legacy_cloud_routes():
        if lane == 'semantic':
            rows = semantic_drain._select_cloud_due(history, 'backlog', ('semantic',), False, 4)[0]
        else:
            rows, _ = extract_llm._select_pending(history, 4, None, None, False,
                                                   cloud_only=True, prioritize_patients=True)
    assert any(row['message_id'] == 1 for row in rows)


def test_snapshot_reuses_exact_authorized_occurrences_once(history, monkeypatch):
    import inference_dependency_loss as loss
    from mcs_util import payload_hash
    history.save_messages([_message(2, parent=1, body='synthetic reply')])
    _continuous(history)
    mids = [r[0] for r in history.db.execute('SELECT message_id FROM messages ORDER BY message_id')]
    scope = history.db.execute("SELECT MAX(artifact_id) FROM artifacts WHERE kind='cloud_history_scope'").fetchone()[0]
    members = [(mid, loss.source_binding(history.db, 1, mid)) for mid in mids]
    expected = payload_hash({'scope_id': scope, 'project_id': 1, 'target_id': 1, 'members': members})
    read, calls, queries = loss.source_binding_from_columns, [], []

    def counted(columns):
        binding = read(columns)
        calls.append(binding)
        return binding

    monkeypatch.setattr(loss, 'source_binding_from_columns', counted)
    history.db.set_trace_callback(queries.append)
    try:
        assert cloud_policy.history_thread_snapshot(history.db, 1, 1) == expected
    finally:
        history.db.set_trace_callback(None)
    assert sorted(calls) == sorted(binding for _, binding in members)
    assert sum('FROM message_revisions' in statement for statement in queries) == 1


def _fixed(ledger, sources):
    with ledger.db:
        ledger.db.execute("INSERT INTO artifacts(kind,content,model,meta,created_at) VALUES(?,?,?,?,?)",
                          ('cloud_history_scope', json.dumps({'version': 1, 'sources': sources}), '',
                           json.dumps({'command_id': 'synthetic-fixed', 'targets': len(sources)}), time.time()))


def _target_ids(ledger):
    sql = cloud_policy.history_scope_target_sql('m.message_id')
    return [row[0] for row in ledger.db.execute(f"SELECT m.message_id FROM messages m WHERE {sql}")]


def test_history_check_never_joins_a_previous_scope_to_newer_messages(history, monkeypatch):
    import sqlite3
    from contextlib import closing
    import cloud_history_scope
    import inference_dependency_loss as loss

    db = history.db
    original = db.execute('SELECT body_text FROM messages WHERE message_id=1').fetchone()[0]
    original_binding = loss.source_binding(db, 1, 1)
    with db:
        db.execute("UPDATE messages SET body_text='synthetic other content' WHERE message_id=1")
    _fixed(history, {'1:1': original_binding})
    assert not cloud_policy.history_thread_allowed(db, 1, 1)
    path = db.execute("PRAGMA database_list").fetchone()[2]
    resolve = cloud_history_scope._history_scope

    def change(connection, scope):
        result = resolve(connection, scope)
        # Neither snapshot permits the message. Only combining the old receipt with
        # the later content would make the fixed binding look current.
        with closing(sqlite3.connect(path)) as writer, writer:
            writer.execute('UPDATE messages SET body_text=? WHERE message_id=1', (original,))
            writer.execute("INSERT INTO artifacts(kind,content,meta) VALUES('cloud_history_scope',?,'{}')",
                           (json.dumps({'version': 1, 'sources': {}}),))
        return result

    with monkeypatch.context() as changed:
        changed.setattr(cloud_history_scope, '_history_scope', change)
        assert not cloud_policy.history_thread_allowed(db, 1, 1)
    assert loss.source_binding(db, 1, 1) == original_binding
    assert not cloud_policy.history_thread_allowed(db, 1, 1)
    assert cloud_policy.history_thread_snapshot(db, 1, 1) is None


def test_cached_fixed_sources_cannot_be_changed_by_a_reader():
    raw = json.dumps({'version': 1, 'sources': {'523:19': 'b' * 64}})
    document = cloud_policy._history_document(raw)
    document['version'] = 2
    with pytest.raises(TypeError):
        document['sources']['523:19'] = 'c' * 64
    assert cloud_policy._history_document(raw)['version'] == 1
    assert cloud_policy._history_sources(raw) == {'523:19': 'b' * 64}


def test_no_recorded_scope_is_the_default_continuous_scope(history):
    history.save_messages([_message(2, parent=1, body='synthetic reply')])
    assert cloud_policy.history_thread_allowed(history.db, 1, 1)
    snapshot = cloud_policy.history_thread_snapshot(history.db, 1, 1)
    assert snapshot
    assert sorted(_target_ids(history)) == [1, 2]
    with cloud_policy.history_selection_check(history.db) as check:
        assert check(1, 1) == 1
    # The first resume receipt replaces the default, so a unit bound to it is re-read.
    _continuous(history)
    assert cloud_policy.history_thread_snapshot(history.db, 1, 1) not in (None, snapshot)


def test_a_fixed_scope_stops_at_the_first_excluded_member(history, monkeypatch):
    import inference_dependency_loss as loss
    history.save_messages([_message(mid, parent=1, body='synthetic reply') for mid in range(2, 32)])
    _fixed(history, {'1:99': 'a' * 64})
    calls = []
    original = loss.source_binding_from_columns

    def counted(columns):
        calls.append(1)
        return original(columns)

    monkeypatch.setattr(loss, 'source_binding_from_columns', counted)
    assert not cloud_policy.history_thread_allowed(history.db, 1, 1)
    assert cloud_policy.history_thread_snapshot(history.db, 1, 1) is None
    assert len(calls) == 2  # one row per check, regardless of SQLite's row order


def test_a_recorded_fixed_scope_is_kept_over_the_default(history):
    import inference_dependency_loss as loss
    _fixed(history, {'1:1': loss.source_binding(history.db, 1, 1)})
    assert cloud_policy.history_thread_allowed(history.db, 1, 1)
    history.save_messages([_message(2, parent=1, body='synthetic reply')])
    assert not cloud_policy.history_thread_allowed(history.db, 1, 1)
    assert cloud_policy.history_thread_snapshot(history.db, 1, 1) is None
    assert _target_ids(history) == [1]


@pytest.mark.parametrize('content', ['not json', json.dumps({'version': 3})])
def test_an_unreadable_recorded_scope_admits_nothing(history, content):
    with history.db:
        history.db.execute("INSERT INTO artifacts(kind,content,meta) VALUES('cloud_history_scope',?,'{}')",
                           (content,))
    assert not cloud_policy.history_thread_allowed(history.db, 1, 1)
    assert cloud_policy.history_thread_snapshot(history.db, 1, 1) is None
    assert _target_ids(history) == []
    with cloud_policy.history_selection_check(history.db) as check:
        assert check(1, 1) == 0


def test_selection_check_reads_each_thread_root_once(history):
    history.save_messages([_message(2, parent=1, body='synthetic reply')])
    statements = []
    history.db.set_trace_callback(statements.append)
    try:
        with cloud_policy.history_selection_check(history.db) as check:
            assert check(1, 2) == 1
            assert check(1, 1) == 1
    finally:
        history.db.set_trace_callback(None)
    # One root read per checked message; the thread check reuses it rather than reading it again.
    assert sum('SELECT COALESCE(parent_id,message_id) FROM messages' in s for s in statements) == 2
