"""Synthetic: a raised extraction generation keeps the published overview while its posts are unchanged."""
import hashlib
import json

import pytest

import extract_llm
import extract_llm_context
import extract_llm_historical
import extract_llm_provider
import extract_llm_source_contract
import inference_dependency_loss
import mcs_queries
import patient_context_plan as context_plan
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
from extraction_provenance import internal_proof_hash, provider_result_hash
from inference_version import CURRENT_VERSION, VERSION_KEY
from test_context_refresh_generation_reuse import _bump
from test_patient_context_refresh import CFG, _raw_proof, document, finish, runtime as runtime, seed

__all__ = ['runtime']


def _publish(runtime):
    led, _, _ = runtime
    seed(led, body='生活環境: 合成の住居は階段のみ。')
    seed(led, 2, body='生活環境: 合成の家族が週末に訪問。')
    finish(runtime)
    view = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert view is not None and view['coverage']['unreflected'] == 0 and not view['coverage']['partial']
    return view


def _raise_generation(monkeypatch):
    _bump(monkeypatch, extract_llm, 'EXTRACT_VERSION')


def _extraction(led, mid):
    row = led.db.execute("SELECT artifact_id,content,meta FROM artifacts WHERE kind='extract_llm' AND message_id=? "
                         "ORDER BY artifact_id DESC LIMIT 1", (mid,)).fetchone()
    return row['artifact_id'], json.loads(row['content']), json.loads(row['meta'])


def _withdraw(led, mid, reason):
    """Record why the post's newest extraction is no longer trusted."""
    artifact_id, _, meta = _extraction(led, mid)
    bound = {VERSION_KEY: CURRENT_VERSION, 'hash': meta['hash'], 'extract_version': meta['extract_version'],
             'source_artifact_id': artifact_id}
    if reason == 'human_report':
        led.artifact_add(mcs_queries.EXTRACT_FEEDBACK_KIND, json.dumps({'artifact_id': artifact_id}),
                         project_id=1, message_id=mid, meta=bound)
    elif reason == 'quality_finding':
        led.artifact_add('extract_qc', json.dumps({'qc': 'done', 'items': [{'verdict': 'NO_MATCH'}]}),
                         project_id=1, message_id=mid, meta=bound)
    else:
        with led.db:
            led.db.execute('UPDATE artifacts SET meta=? WHERE artifact_id=?',
                           (json.dumps({**meta, 'human_fix': {'applied': False}}), artifact_id))


WITHDRAWN = pytest.mark.parametrize('reason', ['human_report', 'quality_finding', 'fix_failed'])


def _view(led):
    return readiness.context_view_input(led.db, 1, cfg=CFG)


def _snapshot(led, **kwargs):
    return sources._snapshot(led.db, 1, CFG, hydrate=False, **kwargs)


def _update_scan(led, mid, change, *, column='meta'):
    row_id, raw = led.db.execute(f'SELECT artifact_id,{column} FROM artifacts WHERE kind=? AND message_id=?',
                                 (state.SCAN, mid)).fetchone()
    value = json.loads(raw)
    change(value)
    with led.db:
        led.db.execute(f'UPDATE artifacts SET {column}=? WHERE artifact_id=?', (json.dumps(value), row_id))


def _copy_scan(led, mid, source_sig):
    content, raw = led.db.execute('SELECT content,meta FROM artifacts WHERE kind=? AND message_id=?',
                                  (state.SCAN, mid)).fetchone()
    led.artifact_add(state.SCAN, content, project_id=1, message_id=mid, model='synthetic',
                     meta={**json.loads(raw), 'source_sig': source_sig})


def test_raised_extraction_generation_keeps_showing_the_published_overview(runtime, monkeypatch):
    led, _, _ = runtime
    before = _publish(runtime)
    published = state._shown(led.db, 1)[1]['source_sig']
    _raise_generation(monkeypatch)
    assert _snapshot(led, source_keys=(1, 2))['source_sig'] != published
    shown = _view(led)
    assert shown is not None and shown['summary'] == before['summary']
    assert {fact['id'] for fact in shown['facts']} == {fact['id'] for fact in before['facts']}
    assert shown['coverage']['unreflected'] == 2 and shown['coverage']['partial'] is True
    assert readiness.context_view_read(led.db, 1, cfg=CFG)[0] == shown
    # Shown, never reused: the worker still sees the overview's sources as changed.
    assert readiness._pending(led.db, 1, CFG, now=None)[2]['B']


def test_a_stored_re_extraction_removes_the_scanned_row_so_the_overview_is_hidden(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    scanned = _extraction(led, 1)[0]
    _raise_generation(monkeypatch)
    row = dict(led.db.execute('SELECT * FROM messages WHERE message_id=1').fetchone())
    row['_source_binding'] = inference_dependency_loss.source_binding(led.db, 1, 1)
    row['_target'] = ('', 'synthetic')
    assert extract_llm._replace_current(led, row, json.dumps({'summary': '合成の再抽出結果'}))
    artifact_id, _, meta = _extraction(led, 1)
    assert artifact_id > scanned and meta['upgrade']['prior_artifact_id'] == scanned
    assert led.db.execute('SELECT 1 FROM artifacts WHERE artifact_id=?', (scanned,)).fetchone() is None
    # What the scan read can no longer be checked, so nothing is restored from it.
    assert _view(led) is None


def test_a_replacement_within_the_same_generation_hides_the_overview(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    _raw_proof(led, 1, 1, summary='合成の再抽出結果')
    assert _view(led) is None
    # Raising the generation afterwards does not bring the replaced extraction back.
    _raise_generation(monkeypatch)
    assert _view(led) is None


@WITHDRAWN
def test_an_extraction_withdrawn_in_its_own_generation_hides_the_overview(runtime, monkeypatch, reason):
    led, _, _ = runtime
    _publish(runtime)
    _withdraw(led, 1, reason)
    assert _view(led) is None
    # The earlier generation's finding is still read after the generation is raised.
    _raise_generation(monkeypatch)
    assert _view(led) is None


@WITHDRAWN
def test_a_new_extraction_that_is_not_adopted_hides_the_overview(runtime, monkeypatch, reason):
    led, _, _ = runtime
    _publish(runtime)
    _raise_generation(monkeypatch)
    assert _view(led) is not None
    _raw_proof(led, 1, 1, summary='合成の再抽出結果')
    _withdraw(led, 1, reason)
    assert _view(led) is None


def _prior_input(led, mid, *, v12=False):
    artifact_id, content, meta = _extraction(led, mid)
    source = dict(led.db.execute('SELECT * FROM messages WHERE message_id=?', (mid,)).fetchone())
    source.update(_target=('', meta['actual_model']), _source_binding=meta['source_binding'])
    context = extract_llm._thread_context(led.db, source)
    args = {}
    if v12:
        head, schema = extract_llm_historical.published_scan_input_v12()
        args = {'prompt_head': head, 'schema': schema}
        meta.update(extract_version=12, context_binding=extract_llm._chunk_context(source, context, **args))
    checkpoint = extract_llm._chunk_context(source, context, checkpoint=True, **args)
    return artifact_id, content, meta, source, checkpoint


def _write_prior(led, artifact_id, content, meta):
    with led.db:
        led.db.execute('UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?',
                       (json.dumps(content), json.dumps(meta), artifact_id))


def test_display_contract_is_the_shipped_generation_12_and_cannot_authorize_material_or_resume():
    head, schema = extract_llm_historical.published_scan_input_v12()
    frame = [CURRENT_VERSION, 12, extract_llm_context.PATIENT_CONTEXT_VERSION, extract_llm.PLAN_VERSION,
             head, schema, extract_llm_context._ERA_CONTEXT_SOURCE, extract_llm_context._ERA_INFERENCE_SOURCE]
    digest = hashlib.sha256(json.dumps(frame, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    assert digest == '272d85b9a3fdc06ce05e1466526051a1000e1e59e2ba9b51821341562e1fc94b'
    for contracts in (extract_llm_historical.material_contracts(), extract_llm_historical.known_old_contracts()):
        assert (head, schema) not in [pair[1:] for pair in contracts]


def _seal_local_claims(content, meta, claims):
    content[extract_llm_source_contract._INTERNAL_LEAF_CLAIMS] = claims
    meta['provider_provenance'] = {
        'stage': 'extract', 'version': 1, 'providers': ['local'], 'complete': True,
        'source_binding': meta['source_binding'], 'result_hash': provider_result_hash(json.dumps(content))}


@pytest.mark.parametrize('seal', ['unmarked', 'leaf', 'damaged_hash', 'changed_claims', 'changed_context'])
def test_generation_12_scan_uses_its_original_prompt_and_schema_only_for_display(runtime, seal):
    led, _, _ = runtime
    published = _publish(runtime)
    for mid in (1, 2):
        aid, content, meta, source, _ = _prior_input(led, mid, v12=True)
        assert meta['context_binding'] != extract_llm._chunk_context(source, extract_llm._thread_context(led.db, source))
        if seal != 'unmarked':
            claims = {} if seal == 'changed_claims' and mid == 1 else meta['integrity']['completeness']
            _seal_local_claims(content, meta, claims)
            if mid == 1 and seal == 'damaged_hash':
                meta['provider_provenance']['result_hash'] = 'e' * 64
            if mid == 1 and seal == 'changed_context':
                meta['context_binding'] = 'e' * 64
        _write_prior(led, aid, content, meta)
    before = led.db.total_changes
    view = _view(led)
    if seal in ('unmarked', 'leaf'):
        assert view is not None and view['summary'] == published['summary'] and view['coverage']['partial']
        assert readiness._pending(led.db, 1, CFG, now=None)[2]['B']
    else:
        assert view is None
    assert led.db.total_changes == before


def test_gen12_partial_scan_restores_only_its_sealed_items_and_never_the_prose(runtime):
    led, _, calls = runtime
    quote = '本人の血圧120/80です。'
    seed(led, body=quote + '本人の脈拍は72回/分です。')
    aid, content, meta = _extraction(led, 1)
    content['patient_context'] = [{'category': 'observations', 'subject': 'patient', 'text': quote,
                                   'evidence': quote, 'details': []}]
    content['vitals'] = {'sbp': 120, 'dbp': 80}
    claims = {'0': {'state': 'unresolved', 'remaining_hint_candidates': 1}}
    meta['integrity']['completeness'] = claims
    _seal_local_claims(content, meta, claims)
    _write_prior(led, aid, content, meta)
    scanned = next(mcs_queries.patient_context_sources(led.db, 1, cfg=CFG))
    assert scanned['extraction_partial']['remaining_hint_candidates'] == 1
    assert any(item['text'] == quote for item in scanned['items'])
    assert content['summary'] and all(s['kind'] != 'extract_llm' for s in scanned['derived_summaries'])
    finish(runtime)
    before = _view(led)
    assert before is not None and before['facts']
    aid, content, meta, _, _ = _prior_input(led, 1, v12=True)
    _write_prior(led, aid, content, meta)
    writes, sends = led.db.total_changes, len(calls)
    shown = _view(led)
    assert shown and shown['summary'] == before['summary'] and shown['coverage']['partial']
    assert shown['coverage']['unreflected'] == 1 and len(calls) == sends and led.db.total_changes == writes
    assert readiness._pending(led.db, 1, CFG, now=None)[2]['B']

    # No terminal claims, no verified input. An interrupted repair cannot
    # substitute for one that exhausted its single retry, even if sealed.
    for state_name in ('pending', 'started', 'dispatch_unknown', 'skipped_budget'):
        claims['0']['state'] = state_name
        meta['integrity']['completeness'] = claims
        _seal_local_claims(content, meta, claims)
        _write_prior(led, aid, content, meta)
        assert _view(led) is None
    claims['0']['state'] = 'unresolved'
    _seal_local_claims(content, meta, claims)
    meta['integrity']['validation'] = {'items_dropped': 0, 'evidence_dropped': True}
    _write_prior(led, aid, content, meta)
    assert _view(led) is None
    del meta['integrity']['validation']
    # A previously unrecorded validation loss must also block a matching scan.
    content['symptoms'] = [{'text': '頭痛', 'evidence': '頭痛', 'subject': 'patient', 'status': 'ongoing'}]
    _seal_local_claims(content, meta, claims)
    _write_prior(led, aid, content, meta)
    assert _view(led) is None
    del content['symptoms']
    del content[extract_llm_source_contract._INTERNAL_LEAF_CLAIMS]
    del meta['provider_provenance']
    _write_prior(led, aid, content, meta)
    assert _view(led) is None


@pytest.mark.parametrize('damage', [None, 'hash', 'unreadable', 'leaf', 'version', 'context'])
def test_a_sealed_earlier_extraction_needs_its_own_seal(runtime, monkeypatch, damage):
    led, _, _ = runtime
    _publish(runtime)
    aid, content, meta, row, checkpoint = _prior_input(led, 1)
    raw = json.dumps(content)
    leaf = {VERSION_KEY: CURRENT_VERSION, 'ver': meta['extract_version'], 'hash': meta['hash'],
            'chunk': 0, 'context': checkpoint, 'plan_version': meta['plan_version'],
            'chunk_size': extract_llm._CHUNK_SIZE, 'actual_model': meta['actual_model'],
            'piece_sha256': hashlib.sha256(row['body_text'].encode()).hexdigest()}
    leaf['provider_leaf'] = extract_llm_provider._leaf_record(
        leaf, row, {'providers': ['local'], 'complete': True}, raw)
    if damage == 'leaf':
        leaf['provider_leaf']['result_hash'] = 'a' * 64
    elif damage == 'version':
        leaf['ver'] += 1
    elif damage == 'context':
        leaf['context'] = 'b' * 64
    proof = {'version': 1, 'chunk_size': leaf['chunk_size'], 'vital_policy': None, 'qc': None, 'rows': [
        {'artifact_id': 1, 'kind': 'extract_llm_chunk', 'project_id': 1, 'message_id': 1,
         'content': raw, 'model': meta['actual_model'], 'meta': json.dumps(leaf)}]}
    if damage == 'unreadable':
        proof = {'synthetic': 'proof'}
    meta.update(internal_proof_version=1, internal_proof_hash='9' * 64 if damage == 'hash' else internal_proof_hash(proof))
    _write_prior(led, aid, {**content, '_model': meta['actual_model'], mcs_queries._INTERNAL_PROOF: proof}, meta)
    _raise_generation(monkeypatch)
    assert (_view(led) is None) is (damage is not None)


@pytest.mark.parametrize('same_source', [True, False])
def test_an_unsuccessful_newer_attempt_on_the_same_post_cannot_revive_an_earlier_scan(runtime, monkeypatch, same_source):
    led, _, _ = runtime
    _publish(runtime)
    _, _, meta = _extraction(led, 1)
    if not same_source:
        meta['hash'] = 'a' * 64
    led.artifact_add('extract_llm', '{}', project_id=1, message_id=1, model=meta['actual_model'],
                     meta={**meta, 'error': 'synthetic'})
    _raise_generation(monkeypatch)
    assert (_view(led) is None) is same_source


@pytest.mark.parametrize('raised', [False, True])
def test_a_changed_semantic_summary_hides_the_overview_even_during_an_upgrade(runtime, monkeypatch, raised):
    led, _, _ = runtime
    text = ['合成の意味解析の要約']
    stored = mcs_queries._context_derived_summaries

    def with_semantic(*args, **kwargs):
        return [*stored(*args, **kwargs), {'kind': 'semantic_summary', 'artifact_id': 1, 'text': text[0]}]

    monkeypatch.setattr(mcs_queries, '_context_derived_summaries', with_semantic)
    _publish(runtime)
    if raised:
        _raise_generation(monkeypatch)
        assert _view(led) is not None
    text[0] = '合成の作り直した要約'
    assert _view(led) is None


@pytest.mark.parametrize("field", [
    "summary", "patient_context", "source_binding", "actual_model", "missing_proof", "context_binding",
    "context_snapshot", "integrity", "unresolved", "plan_version",
])
def test_a_retained_row_must_still_match_the_inputs_at_publication(runtime, monkeypatch, field):
    led, _, _ = runtime
    _publish(runtime)
    _raise_generation(monkeypatch)
    assert _view(led) is not None
    artifact_id, content, meta = _extraction(led, 1)
    if field == "summary":
        content["summary"] = "合成の異なる要約"
    elif field == "patient_context":
        content["patient_context"] = [{"category": "living", "text": "合成の異なる記録"}]
    elif field == "missing_proof":
        content[mcs_queries._INTERNAL_PROOF] = None
    elif field == "unresolved":
        meta["integrity"]["completeness"]["0"]["remaining_hint_candidates"] = 1
    elif field in ("context_snapshot", "plan_version"):
        meta[field] = -1
    else:
        meta[field] = "different"
    with led.db:
        led.db.execute('UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?',
                       (json.dumps(content), json.dumps(meta), artifact_id))
    assert _view(led) is None
    assert readiness.context_view_read(led.db, 1, cfg=CFG)[0] is None


def test_display_exception_never_accepts_a_cloud_produced_overview(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    _raise_generation(monkeypatch)
    current = _snapshot(led)
    meta = state._shown(led.db, 1)[1]
    assert readiness._recorded_publication_snapshot(led.db, 1, CFG, meta, current)
    monkeypatch.setattr(readiness.context_artifacts, "provenance", lambda _: {"backend": "cloud"})
    assert readiness._recorded_publication_snapshot(led.db, 1, CFG, meta, current) is None


@pytest.mark.parametrize('mutation', [
    "UPDATE messages SET content_hash='edited' WHERE message_id=1",
    'DELETE FROM messages WHERE message_id=1',
    'UPDATE messages SET project_id=2 WHERE message_id=1',
    'UPDATE patients SET is_archived=1 WHERE project_id=1',
    "UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1",
])
def test_changed_original_or_scope_hides_the_overview_at_once(runtime, monkeypatch, mutation):
    led, _, _ = runtime
    _publish(runtime)
    _raise_generation(monkeypatch)
    assert _view(led) is not None
    led.db.execute(mutation)
    led.db.commit()
    assert _view(led) is None


def test_scan_without_the_original_signature_is_not_restored(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    _update_scan(led, 1, lambda meta: meta.pop('original_source_sig'))
    assert _view(led) is not None
    _raise_generation(monkeypatch)
    assert _view(led) is None


def test_ambiguous_or_already_rescanned_source_is_not_restored(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    _raise_generation(monkeypatch)
    snapshot, meta = _snapshot(led, source_keys=(1, 2)), state._shown(led.db, 1)[1]
    assert set(sources._recorded_source_sigs(led.db, 1, meta, snapshot)) == {1, 2}
    _copy_scan(led, 1, 'a' * 64)
    _copy_scan(led, 2, context_plan.source_signature(snapshot['sources'][1]))
    assert sources._recorded_source_sigs(led.db, 1, meta, snapshot) == {}
    assert _view(led) is None


def test_newly_published_overview_replaces_the_kept_one(runtime, monkeypatch):
    led, clock, _ = runtime
    before = _publish(runtime)
    _raise_generation(monkeypatch)
    earlier = state._shown(led.db, 1)[1]['source_sig']
    last = led.db.execute('SELECT MAX(artifact_id) FROM artifacts').fetchone()[0]
    for mid in (1, 2):
        _raw_proof(led, 1, mid, summary=f'合成の再抽出結果{mid}')
    # Advance past patient_context_quota.INTERVAL (3 h) so the new overview is eligible.
    current = context_plan.source_signature(_snapshot(led)['sources'][0])
    clock.wall += 4 * 3600
    finish(runtime)
    shown = _view(led)
    assert shown is not None and shown['as_of'] > before['as_of']
    assert shown['coverage']['unreflected'] == 0 and not shown['coverage']['partial']
    assert state._shown(led.db, 1)[1]['source_sig'] != earlier
    # New work signs the current extraction, never the restored signature.
    written = [json.loads(row[0]) for row in led.db.execute(
        'SELECT meta FROM artifacts WHERE kind IN (?,?) AND message_id=1 AND artifact_id>?',
        (state.SCAN, state.CHUNK, last))]
    assert written and all(meta['source_sig'] == current for meta in written)


def test_snapshot_without_recorded_signatures_is_unchanged(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    recorded = {1: context_plan.source_signature(_snapshot(led)['sources'][0])}
    _raise_generation(monkeypatch)
    plain, restored = _snapshot(led), _snapshot(led, recorded=recorded)
    assert 'recorded_sources' not in plain and not any('_recorded_sig' in source for source in plain['sources'])
    assert [row[1] for row in plain['_signed']] == [context_plan.source_signature(s) for s in plain['sources']]
    assert restored['recorded_sources'] == [1] and restored['source_sig'] != plain['source_sig']
    # The marker itself is never part of a signature.
    assert [context_plan.source_signature(s) for s in restored['sources']] == [row[1] for row in plain['_signed']]
    assert _snapshot(led, recorded={}).pop('recorded_sources') == []


def test_a_held_source_audit_stays_held_when_its_source_is_restored(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    snapshot = _snapshot(led)
    scan = sources._current_scans(led.db, 1, snapshot['sources'], snapshot['route'], cfg=CFG)[1]
    key = sources._source_quality_state_key(led.db, 1, CFG, snapshot['sources'][0], scan['_chunks_sig'])
    _update_scan(led, 1, lambda doc: doc.update(quality_state='held', quality_hold_key=key, audited=False),
                 column='content')
    assert _view(led) is None
    recorded = {1: context_plan.source_signature(snapshot['sources'][0])}
    _raise_generation(monkeypatch)
    restored = _snapshot(led, recorded=recorded)
    held = sources._current_scans(led.db, 1, restored['sources'], restored['route'], cfg=CFG)[1]
    assert held['_quality_held'] and held['quality_state'] == 'held'
    assert _view(led) is None


def test_a_failed_whole_patient_progress_still_hides_the_restored_overview(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    whole = _snapshot(led)
    progress = {**document(led, state.PROGRESS), 'failure': 'patient_context_length_stop', 'held': True,
                'source_sig': whole['source_sig'], 'input_sig': whole['input_sig']}
    progress.pop('source_scope', None)
    with led.db:
        state._replace(led, state.PROGRESS, 1, progress, {})
    assert _view(led) is None
    _raise_generation(monkeypatch)
    assert _view(led) is None


def test_a_recorded_summary_refusal_is_never_outlived_by_a_raised_generation(runtime, monkeypatch):
    led, _, _ = runtime
    _publish(runtime)
    # The refusal names another input: it does not concern the overview while that can be proved.
    led.artifact_add(state.QUALITY_FAIL, '{}', project_id=1, model='synthetic',
                     meta={VERSION_KEY: CURRENT_VERSION, 'input_key': 'a' * 64, 'candidate_key': 'b' * 64})
    assert _view(led) is not None
    _raise_generation(monkeypatch)
    # The quality input of the earlier extraction cannot be recomputed, so nothing is shown.
    assert _view(led) is None


@pytest.mark.parametrize('refused', [False, True])
def test_a_recorded_source_refusal_is_judged_on_the_restored_scan(runtime, monkeypatch, refused):
    led, _, _ = runtime
    _publish(runtime)
    _raise_generation(monkeypatch)
    recorded = {1: json.loads(led.db.execute('SELECT meta FROM artifacts WHERE kind=? AND message_id=1',
                                             (state.SCAN,)).fetchone()[0])['source_sig']}
    restored = _snapshot(led, recorded=recorded)
    scan = sources._current_scans(led.db, 1, restored['sources'], restored['route'], cfg=CFG)[1]
    with sources.read_snapshot(led.db, 'synthetic_read', 'synthetic_read_changed'):
        identity = sources._source_quality_capture(
            led.db, 1, CFG, 1, {'code': 'a' * 64, 'policy': 'b' * 64}, route=restored['route'],
            scan_proof=(led.db, 1, recorded[1], restored['route'], led.db.total_changes, scan, None),
            recorded_sig=recorded[1])['identity']
    led.artifact_add(state._quality_kind(state.QUALITY_FAIL, {'purpose': 'source'}), '{}', project_id=1,
                     model='synthetic', meta={VERSION_KEY: CURRENT_VERSION, 'input_key': identity['input_key'],
                                              'candidate_key': identity['candidate_key'] if refused else 'c' * 64})
    assert (_view(led) is None) is refused
