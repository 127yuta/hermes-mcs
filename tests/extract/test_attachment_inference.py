"""Synthetic OCR pages use the real clinical validator and guarded provider lifecycle."""
import json
import time

import pytest

import attachment_inference as worker
import attachment_ocr
import extract_llm_engine
import original_source_keys
from extract_testkit import _message
from test_anthropic_runtime import routed
from test_cloud_after_local import local_then_cloud
from test_cloud_response_recovery import legacy_cloud_routes

__all__ = ['routed', 'local_then_cloud']


@pytest.fixture
def page_store(local_then_cloud, monkeypatch, request):
    ledger, cfg, local_calls, cloud_calls, answers = local_then_cloud
    ledger.ensure_patient(1)
    cfg['attachment_ocr'] = {'enabled': True, 'executable': '/synthetic/yomitoku'}
    monkeypatch.setattr(worker, 'load_config', lambda: cfg)
    monkeypatch.setattr(worker.extract_llm, '_context_memory_available', lambda: True)
    monkeypatch.setattr(worker.extract_llm, '_writer_current', lambda **kw: True)
    monkeypatch.setattr(worker.writer_lock, 'wait_run_lock',
                        lambda path, **kw: worker.writer_lock.acquire_run_lock(path))
    ledger.db.execute("INSERT INTO attachments(attachment_id,message_id,state,sha256,bytes,downloaded_at) "
                      "VALUES(1,1,'downloaded',?,32,1)", ('a' * 64,))
    texts = getattr(request, 'param', ('完全合成の経過記録です。',))
    pages = [{'page': i, 'engine': 'pdf_text', 'text': text} for i, text in enumerate(texts, 1)]
    for page in pages:
        page['text_hash'] = attachment_ocr._hash(page['text'])
    doc = {'schema': attachment_ocr.SCHEMA, 'runtime_contract': attachment_ocr.RUNTIME_CONTRACT,
           'engine': 'yomitoku', 'engine_version': attachment_ocr.ENGINE_VERSION,
           'state': 'complete', 'attachment_id': 1, 'input_sha256': 'a' * 64,
           'input_bytes': 32, 'pages': pages,
           'text_hash': attachment_ocr._hash(json.dumps(pages, ensure_ascii=False, sort_keys=True))}
    artifact = ledger.artifact_add(attachment_ocr.KIND, json.dumps(doc), project_id=1,
                                   message_id=1, meta={'attachment_id': 1})
    assert attachment_ocr.current(ledger.db, 1, project_id=1) is not None
    return ledger, cfg, f'attachment_ocr:{artifact}:1', local_calls, cloud_calls, answers


def run(ledger, cfg, stage):
    # Advancing past EOF takes one bounded idle scan; never redo a completed call.
    result = worker.run_pending(ledger, cfg, stage=stage, deadline=time.monotonic() + 300)
    if not result['done'] and not result['deferred']:
        result = worker.run_pending(ledger, cfg, stage=stage, deadline=time.monotonic() + 300)
    return result


def test_ocr_local_then_cloud_real_accounting_is_separate_from_chat(page_store):
    ledger, cfg, key, local_calls, cloud_calls, _ = page_store
    before = tuple(ledger.db.execute('SELECT body_text,content_hash FROM messages WHERE message_id=1').fetchone())
    assert run(ledger, cfg, 'local')['done'] == 1
    local = worker.current(ledger.db, 1, key, cfg=cfg)
    assert local['ready'] and local['stage'] == 'local' and local_calls and not cloud_calls
    cfg['cloud_llm']['mode'] = 'on'
    with legacy_cloud_routes():
        assert worker.current(ledger.db, 1, key, cfg=cfg)['ready'] is False
    with legacy_cloud_routes():
        assert run(ledger, cfg, 'cloud')['done'] == 1
    cloud = worker.current(ledger.db, 1, key, cfg=cfg)
    assert cloud['ready'] and cloud['stage'] == 'cloud'
    assert cloud['local_artifact_id'] == local['artifact_id']
    assert len(cloud_calls) == len(ledger.artifacts('cloud_usage_reserve')) == 1
    assert not ledger.artifacts(worker.extract_llm.KIND)
    assert tuple(ledger.db.execute('SELECT body_text,content_hash FROM messages WHERE message_id=1').fetchone()) == before
    with legacy_cloud_routes():
        assert run(ledger, cfg, 'cloud')['done'] == 0 and len(cloud_calls) == 1


def test_cloud_page_uses_extraction_prompt_cache(page_store):
    ledger, cfg, _key, _local_calls, cloud_calls, _ = page_store
    assert run(ledger, cfg, 'local')['done'] == 1
    cfg['cloud_llm']['mode'] = 'on'
    with legacy_cloud_routes():
        assert run(ledger, cfg, 'cloud')['done'] == 1
    content = cloud_calls[0]['messages'][0]['content']
    assert content[0] == {'type': 'text', 'text': worker.extract_llm._PROMPT_HEAD,
                          'cache_control': {'type': 'ephemeral'}}
    assert content[1]['type'] == 'text' and content[1]['text']


def test_stale_and_forged_results_never_complete(page_store):
    ledger, cfg, key, *_ = page_store
    assert run(ledger, cfg, 'local')['done'] == 1
    result = worker.current(ledger.db, 1, key, cfg=cfg)
    row = ledger.db.execute('SELECT content FROM artifacts WHERE artifact_id=?', (result['artifact_id'],)).fetchone()
    doc = json.loads(row[0])
    doc['document'] = {}
    doc['result_hash'] = worker.payload_hash({})
    ledger.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(doc), result['artifact_id']))
    assert worker.current(ledger.db, 1, key, cfg=cfg) is None
    ledger.db.rollback()
    ledger.db.execute("UPDATE attachments SET state='withdrawn' WHERE attachment_id=1")
    assert worker.current(ledger.db, 1, key, cfg=cfg) is None


def test_recursive_dispatch_and_post_response_source_loss(page_store):
    ledger, cfg, key, *_ = page_store
    source = original_source_keys.source(ledger.db, 1, key)
    dispatch = worker._dispatcher(ledger, source, cfg, worker.writer_lock.updater_state())
    assert dispatch(lambda: dispatch(lambda: 'nested')) == 'nested'
    ledger.db.execute("UPDATE attachments SET state='withdrawn' WHERE attachment_id=1")
    ledger.db.commit()
    calls = []
    assert dispatch(lambda: calls.append('accounted'), result=True) is None
    assert calls == ['accounted']
    with pytest.raises(ValueError, match='source_changed'):
        dispatch(lambda: None)


@pytest.mark.parametrize('free,code', [(None, 'disk_unknown'), (0, 'disk_low')])
def test_unverified_or_low_disk_never_starts_inference(page_store, monkeypatch, free, code):
    ledger, cfg, _key, local_calls, cloud_calls, _ = page_store
    monkeypatch.setattr(worker.extract_llm, 'disk_free_mb', lambda db: free)
    result = run(ledger, cfg, 'local')
    assert result['deferred'] == 1 and result['defer_reasons'] == {code: 1}
    assert not local_calls and not cloud_calls and not ledger.artifacts(worker.KIND)


def test_page_save_refusal_and_unproven_hold_report_exact_causes_without_retry(page_store, monkeypatch):
    ledger, cfg, _key, local_calls, _, _ = page_store
    real_wait = worker.writer_lock.wait_run_lock
    monkeypatch.setattr(worker.writer_lock, 'wait_run_lock',
                        lambda path, **kw: None)

    def busy_lock(path, **kw):
        worker.writer_lock.record_writer_refusal('run_lock_not_acquired', 'write_lock')
        return None

    monkeypatch.setattr(worker.writer_lock, 'wait_run_lock', busy_lock)
    refused = run(ledger, cfg, 'local')
    assert refused['deferred'] == 1 and refused['defer_reasons'] == {'writer_refused': 1}
    assert len(local_calls) == 1 and not ledger.artifacts(worker.KIND)
    monkeypatch.setattr(worker.writer_lock, 'wait_run_lock', real_wait)
    monkeypatch.setattr(worker.extract_llm, 'llm_extract', lambda *a, **kw: None)
    unproven = run(ledger, cfg, 'local')
    assert unproven['deferred'] == 1 and unproven['defer_reasons'] == {'unclassified': 1}
    assert len(local_calls) == 1


def _visit_local(ledger, cfg, **options):
    # An exhausted priority scan and an exhausted keyset scan can both precede a wrap.
    for _ in range(4):
        stats = worker.run_pending(ledger, cfg, deadline=time.monotonic() + 300, **options)
        if stats['done'] or stats['deferred']:
            return stats
    raise AssertionError('no eligible page')


@pytest.mark.parametrize('page_store', [('体温は38.5℃。発熱あり。', '合成の経過記録。')], indirect=True)
def test_identical_failed_repairs_pause_one_page_without_consuming_the_next_slot(page_store, monkeypatch):
    ledger, cfg, key, local_calls, cloud_calls, answers = page_store
    cp = worker.attachment_inference_checkpoints
    with monkeypatch.context() as scope:
        scope.setattr(worker.upgrade_scope, 'attachment_admitted',
                      lambda db, scope, pid, k, *a: k == key)
        for visit in range(1, 4):
            assert _visit_local(ledger, cfg) == {
                'done': 0, 'deferred': 1, 'defer_reasons': {'quality_unresolved': 1}}
            assert len(local_calls) == 2  # the first pass and its one repair; later visits replay them
            assert len(ledger.artifacts(cp.REPAIR_KIND)) == visit
        assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_paused': 1}
        assert len(local_calls) == 2 and not ledger.artifacts(worker.KIND)
    records = [json.loads(row[0]) for row in ledger.db.execute(
        'SELECT content FROM artifacts WHERE kind=?', (cp.REPAIR_KIND,))]
    assert len(records) == 3 and records[0] == records[1] == records[2]
    assert set(records[0]) == {'basis', 'outcome'} and all(cp.valid_hash(v) for v in records[0].values())
    # Both pages are now admitted. Start this bounded scan at the first page.
    (attachment_ocr._data_root(ledger) / 'attachment_inference_local_cursor.json').unlink()
    assert _visit_local(ledger, cfg) == {'done': 1, 'deferred': 1, 'defer_reasons': {'quality_paused': 1}}
    assert len(local_calls) == 3 and worker.current(ledger.db, 1, key[:-1] + '2', cfg=cfg)
    assert not worker.current(ledger.db, 1, key, cfg=cfg)
    answers['local'] = {'symptoms': [], 'vitals': {'bt': 38.5}}
    assert _visit_local(ledger, cfg, retry_failed_before=time.time()+1)['done'] == 1
    assert len(local_calls) == 4 and not cloud_calls
    assert worker.current(ledger.db, 1, key, cfg=cfg)['ready']
    assert attachment_ocr.current(ledger.db, 1, project_id=1)


def _rescan(ledger):
    (attachment_ocr._data_root(ledger) / 'attachment_inference_local_cursor.json').unlink()


@pytest.mark.parametrize('page_store', [('体温は38.5℃。発熱あり。', '合成の経過記録。', '別の合成記録。')], indirect=True)
def test_replayed_visit_leaves_its_slot_to_the_next_page(page_store):
    ledger, cfg, key, local_calls, cloud_calls, _ = page_store
    # The model was called for the first page, so the visit used the only slot.
    unresolved = {'quality_unresolved': 1}
    assert worker.run_pending(ledger, cfg, limit=1) == {'done': 0, 'deferred': 1, 'defer_reasons': unresolved}
    assert len(local_calls) == 2
    _rescan(ledger)
    # The first page is only replayed. The second page gets the slot, and the third one waits.
    assert worker.run_pending(ledger, cfg, limit=1) == {'done': 1, 'deferred': 1, 'defer_reasons': unresolved}
    assert len(local_calls) == 3
    assert worker.current(ledger.db, 1, key[:-1] + '2', cfg=cfg)
    assert worker.current(ledger.db, 1, key[:-1] + '3', cfg=cfg) is None
    # A replay that can be saved does not use the slot either.
    with ledger.db:
        ledger.db.execute('DELETE FROM artifacts WHERE kind=?', (worker.KIND,))
    _rescan(ledger)
    assert worker.run_pending(ledger, cfg, limit=1) == {'done': 2, 'deferred': 1, 'defer_reasons': unresolved}
    assert len(local_calls) == 4 and not cloud_calls


@pytest.mark.parametrize('page_store', [('体温は38.5℃。発熱あり。', '合成の経過記録。')], indirect=True)
def test_refused_repair_call_keeps_its_slot(page_store, monkeypatch):
    ledger, cfg, key, local_calls, _, _ = page_store
    assert worker.run_pending(ledger, cfg, limit=1)['deferred'] == 1
    source = original_source_keys.source(ledger.db, 1, key)
    checkpoint = worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state())
    finished = checkpoint['chunks_in'][0]
    leaf = worker.extract_llm._EvidenceLeaf(
        {name: value for name, value in finished.items() if name != '_quality_result'}, finished.provider_evidence)
    leaf['_quality_status'] = 'pending'
    assert checkpoint['on_chunk'](0, leaf)
    asked = []

    def busy(*args, **kwargs):
        asked.append(kwargs['kind'])
        extract_llm_engine._CALL_NOTES.defer_reason = 'busy'
        return worker.extract_llm._DEFERRED

    monkeypatch.setattr(extract_llm_engine, '_llm_call', busy)
    _rescan(ledger)
    result = worker.run_pending(ledger, cfg, limit=1)
    assert result['done'] == 0 and result['deferred'] == 1
    assert asked == ['repair'] and len(local_calls) == 2  # the next page is not tried while the model is busy


@pytest.mark.parametrize('entry', [None, 'unresolved', {}, {'state': 'dispatch_unknown'}])
def test_malformed_or_unfinished_chunk_is_not_a_replay(entry):
    replayed = worker.attachment_inference_checkpoints.replayed
    finished = {'state': 'unresolved', 'remaining_hint_candidates': 1}
    assert replayed({'calls': 0, 'completeness': {'0': finished}})
    assert not replayed({'calls': 0, 'completeness': {'0': finished, '1': entry}})
    assert not replayed({'calls': 1, 'completeness': {'0': finished}})


def test_only_completed_local_repairs_with_identical_evidence_count(page_store, monkeypatch):
    ledger, cfg, key, _, _, _ = page_store
    cp = worker.attachment_inference_checkpoints
    source = original_source_keys.source(ledger.db, 1, key)
    source['_feedback_revision'] = 0
    meta = {'repair_calls': 1, 'completeness_chunks': 1,
            '_provider_evidence': {'complete': True, 'providers': ['local']},
            'completeness': {'0': {'state': 'unresolved', 'remaining_hint_candidates': 1}}}

    def record(result=None, **kw):
        return cp.record_unresolved(ledger, source, cfg, result or {'symptoms': []}, {**meta, **kw},
                                    write=lambda fn: fn())

    assert not cp.record_unresolved(ledger, source, cfg, {'meds': []}, meta, write=lambda fn: fn())
    assert not record(_quality_hold=True) and not record(completeness_chunks=2)
    assert not record(_provider_evidence={'complete': True, 'providers': ['cloud']})
    assert not record(_provider_evidence={'complete': 1, 'providers': ['local']})
    for state in ('pending', 'dispatch_unknown', 'skipped_budget', 'hint_gaps_resolved'):
        assert not record(completeness={'0': {'state': state, 'remaining_hint_candidates': 1}})
        # One finished chunk does not make a visit count while another chunk is still open.
        if state != 'hint_gaps_resolved':
            assert not record(completeness_chunks=2, completeness={
                **meta['completeness'], '1': {'state': state, 'remaining_hint_candidates': 1}})
    resolved = {'state': 'hint_gaps_resolved', 'remaining_hint_candidates': 0}
    assert not record(completeness={'0': resolved})  # a page that can be saved is never counted
    assert not ledger.artifacts(cp.REPAIR_KIND)
    # The repairs sent in this visit do not matter: a replayed unresolved result counts as well.
    assert record(repair_calls=0) and record(completeness_chunks=2, completeness={
        **meta['completeness'], '1': meta['completeness']['0']})
    assert record() and record() and record({'symptoms': [], 'vitals': {'bt': 37.5}})
    assert not cp.repair_paused(ledger.db, source, cfg)
    assert record() and record() and not cp.repair_paused(ledger.db, source, cfg)
    # Newer chunk work is looked up only for a page whose last three records are identical.
    lookups = []
    monkeypatch.setattr(cp, '_saved_after', lambda *args, real=cp._saved_after: lookups.append(args) or real(*args))
    assert not cp.repair_paused(ledger.db, source, cfg) and not lookups
    assert record() and cp.repair_paused(ledger.db, source, cfg) and len(lookups) == 1
    # Newer chunk work of another page or another post does not reopen this one.
    ledger.save_messages([_message(mid=2, project_id=1, body='合成の別の投稿')], project_id=1)
    binding = worker.payload_hash(cp._identity(source, cfg))
    for message_id, source_key, paused in ((2, key, True), (1, key[:-1] + '2', True), (1, key, False)):
        ledger.artifact_add(cp.KIND, '{}', project_id=1, message_id=message_id,
                            meta={'source_key': source_key, 'binding': binding})
        assert cp.repair_paused(ledger.db, source, cfg) is paused
    ledger.db.execute('DELETE FROM artifacts WHERE kind=?', (cp.KIND,))
    ledger.db.commit()
    assert cp.repair_paused(ledger.db, source, cfg)
    assert not cp.repair_paused(ledger.db, {**source, '_feedback_revision': 1}, cfg)
    monkeypatch.setattr(worker.attachment_extraction, 'local_model', lambda cfg: 'changed-synthetic')
    assert not cp.repair_paused(ledger.db, source, cfg)
