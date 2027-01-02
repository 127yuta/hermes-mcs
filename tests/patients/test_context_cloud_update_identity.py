"""Real cloud accounting follows content changes rather than refetch clocks."""
from contextlib import nullcontext
import json
from types import SimpleNamespace

import pytest

import anthropic_client
import attachment_extraction
import attachment_ocr
import cloud_client
import cloud_inference
import cloud_policy
import cloud_request_guard
import cloud_usage_accounting
import cloud_usage_tally
import extract_llm as worker
import ledger as ledger_module
import mcs_queries
import patient_context_plan as plan
import patient_context_quota as quota
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import scan_wire_testkit
import semantic_jev
import semantic_runtime
import semantic_store
import test_context_completed_carry as completed
from anthropic_context_testkit import (CFG, cloud, price_window, runtime,
                                       _REAL_CONTEXT_ORIGIN_GUARD, _REAL_SOURCE_FINANCIAL_GUARD)
import patient_context_refresh_sources as context_sources
from test_context_summary_sources import _ocr_local
from test_patient_context_refresh import _raw_proof, _semantic_proof, document, seed, stamp, step
import ledger_cloud_usage_guard
import ledger_jobs
import ledger_outbox
import cloud_circuit
import semantic_jev_window
import semantic_job_assessment
import semantic_job_summary

# These tests follow one source through scan, audit and overview in that order.
pytestmark = pytest.mark.usefixtures('audit_before_overview')

__all__ = ['cloud', 'runtime']
_REAL_PROVIDER = cloud_inference.CloudInferenceUnit
_REAL_WRITER_CURRENT = worker._writer_current


@pytest.fixture
def real_cloud(runtime, cloud, monkeypatch):
    monkeypatch.setattr(context_sources, 'guard_cloud_sources', _REAL_SOURCE_FINANCIAL_GUARD)
    monkeypatch.setattr(cloud_request_guard, 'guard_context_origins', _REAL_CONTEXT_ORIGIN_GUARD)
    assert context_sources.guard_cloud_sources is _REAL_SOURCE_FINANCIAL_GUARD
    assert cloud_request_guard.guard_context_origins is _REAL_CONTEXT_ORIGIN_GUARD
    ledger, clock, _ = runtime
    settings, errors = cloud_policy.cloud_config({'cloud_llm': {
        'mode': 'on', 'provider': 'anthropic', 'project_ids': [1],
        'routes': ['patient_context'], 'daily_request_budget': 100}})
    assert not errors
    cfg = {**CFG, 'cloud_llm': settings,
           'attachment_ocr': {'enabled': True, 'executable': '/synthetic/yomitoku'}}
    modules = (worker, completed.extract_llm_context, completed.extract_llm_prepare,
               completed.extract_llm_provider, completed.extract_llm_qc,
               completed.extract_llm_resident, completed.extract_llm_runner,
               completed.extract_llm_selection, completed.extract_llm_store, cloud_inference)
    for module in modules:
        monkeypatch.setattr(module, 'load_config', lambda: cfg)
    for module in (worker, completed.extract_llm_carry, completed.extract_llm_errors,
                   completed.extract_llm_resident, completed.extract_llm_runner,
                   completed.extract_llm_selection, completed.extract_llm_source_contract):
        monkeypatch.setattr(module, '_writer_current', _REAL_WRITER_CURRENT)
    monkeypatch.setattr(worker.writer_lock, 'updater_state', lambda: worker._WRITER_STATE)
    monkeypatch.setattr(cloud_inference, 'CloudInferenceUnit', _REAL_PROVIDER)
    monkeypatch.setattr(cloud_inference, 'resolve_cloud_settings', lambda _cfg, *, route=None, root=None: settings)
    monkeypatch.setattr(cloud_policy, 'api_key', lambda *_args: 'synthetic-key')
    monkeypatch.setattr(cloud_policy, 'provider_key', lambda *_args: 'synthetic-key')
    monkeypatch.setattr(worker.cloud_backlog, 'request_slot', lambda *_args: nullcontext(True))
    monkeypatch.setattr(worker.cloud_backlog, 'owner_alive', lambda: True)
    clock.wall = stamp(f'{price_window()[0]}T12:00:00')
    fake_time = SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.mono,
                               perf_counter=lambda: clock.mono,
                               sleep=lambda seconds: setattr(clock, 'mono', clock.mono + seconds))
    for module in (worker, cloud_inference, cloud_client, cloud_policy, cloud_request_guard,
                   cloud_usage_accounting, cloud_usage_tally, anthropic_client,
                   ledger_module, ledger_cloud_usage_guard, ledger_jobs, ledger_outbox,
                   cloud_circuit, semantic_jev_window, semantic_job_assessment, semantic_job_summary,
                   semantic_jev, semantic_runtime, semantic_store, state):
        monkeypatch.setattr(module, 'time', fake_time)
    posts = []
    # Every send must be preceded by exactly one fresh reserve. Bounded retries
    # re-send a unit whose earlier send may have failed before this synthetic
    # ran, so the first observation only records the count; every later send
    # must add exactly one reserve since the previous observation.
    reserves_seen = [None]

    def request(_client, method, body, timeout, *, deadline, max_bytes):
        assert method == 'POST' and timeout > 0 and deadline > clock.mono
        assert not ledger.db.in_transaction
        reserves = len(ledger.artifacts('cloud_usage_reserve'))
        if not posts:
            # A reset wipes the paid rows and the wire's send log together, so
            # the first send after it re-baselines the count like the first ever.
            reserves_seen[0] = None
        if reserves_seen[0] is not None:
            assert reserves == reserves_seen[0] + 1
        reserves_seen[0] = reserves
        payload = json.loads(body['messages'][0]['content'])
        if scan_wire_testkit.is_scan(payload):
            sources = list(mcs_queries.patient_context_sources(ledger.db, 1, cfg=cfg))
            source = next(item for item in sources
                          if plan.source_key(item) == payload['source_identity']['key'])
            assert payload['source_identity']['signature'] == plan.source_signature(source)
            answer = scan_wire_testkit.whole_chunk_answer(payload)
        else:
            answer = {'fact_ids': [item['id'] for item in payload['reports']]}
        posts.append(payload)
        response = {'model': body['model'], 'stop_reason': 'end_turn',
            'content': [{'type': 'text', 'text': json.dumps(answer)}],
            'usage': {'input_tokens': 10, 'output_tokens': 2}}
        return 200, {'Request-Id': 'synthetic-update'}, json.dumps(response).encode()

    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', request)
    seed(ledger, body='本人は合成の自宅で生活しています。',
         posted_at='2026-09-19T00:00:00+09:00')
    return cfg, posts


def finish(runtime, cfg):
    for _ in range(30):
        result = step(runtime, cfg=cfg, local_admit=lambda: False)
        if result['status'] == 'complete':
            return
        acceptable = result['status'] == 'progressed' or (
            result['status'] == 'deferred' and result['reason'] in (
                'source_quality_pending', 'summary_quality_pending'))
        if not acceptable:
            snapshot, progress, pending = readiness._pending(runtime[0].db, 1, cfg)
            pytest.fail(repr((result, {key: snapshot[key] for key in (
                'acquisition', 'attachment_coverage', 'dependencies')}, progress, pending)))
    pytest.fail('synthetic cloud context did not finish')


def receipts(ledger):
    return [(row['artifact_id'], row['content'], row['meta'])
            for kind in ('cloud_usage_reserve', 'cloud_usage_result')
            for row in ledger.artifacts(kind)]


def test_refetch_timestamp_day_and_fresh_ledger_do_not_repeat_paid_work(runtime, real_cloud):
    ledger, clock, local_calls = runtime
    cfg, posts = real_cloud
    finish(runtime, cfg)
    before, saved, count = receipts(ledger), document(ledger), len(posts)
    assert count and len(before) == count * 2 and not local_calls
    aid = ledger.artifacts('extract_llm', message_id=1)[-1]['artifact_id']
    meta = json.loads(ledger.db.execute('SELECT meta FROM artifacts WHERE artifact_id=?', (aid,)).fetchone()[0])
    meta.update(fetched_at=clock.wall + 200, generated_at=clock.wall + 200)
    with ledger.db:
        ledger.db.execute('UPDATE messages SET updated_seen=updated_seen+200 WHERE message_id=1')
        ledger.db.execute('UPDATE artifacts SET created_at=created_at+200,meta=? WHERE artifact_id=?',
                          (json.dumps(meta), aid))
    import patient_context_refresh_readiness as readiness
    first = step(runtime, cfg=cfg, local_admit=lambda: False)
    _snap, _prog, _pend = readiness._pending(ledger.db, 1, cfg)
    assert first['status'] == 'complete', repr(first) + repr(_prog) + repr({k: v for k, v in _pend.items() if v})
    clock.wall += 86400
    assert step(runtime, cfg=cfg, local_admit=lambda: False)['status'] == 'complete'
    path = ledger.db.execute('PRAGMA database_list').fetchone()[2]
    ledger.close()
    reopened = ledger_module.Ledger(path)
    try:
        assert step((reopened, clock, local_calls), cfg=cfg, local_admit=lambda: False)['status'] == 'complete'
        assert receipts(reopened) == before and document(reopened) == saved
        assert len(posts) == count
    finally:
        reopened.close()


def test_a_profile_change_never_rebuilds_a_finished_context(runtime, real_cloud):
    """The owner's invariant: a finished patient context is never reprocessed for a mere
    settings change. Building under one profile and switching the resolution to another
    model afterwards must not rescan, resend or locally rework anything -- the context
    stays current on the evidence it already holds."""
    ledger, clock, local_calls = runtime
    cfg, posts = real_cloud
    import cloud_profile_contract
    settings = cfg['cloud_llm']
    chosen, errors = cloud_profile_contract.profile_for_settings(
        cfg, settings, route='patient_context', purpose='patient_context')
    assert not errors and chosen['model'] == 'claude-haiku-5-5'
    finish(runtime, cfg)
    before, saved, count = receipts(ledger), document(ledger), len(posts)
    assert count and not local_calls
    settings['provider_profiles'] = {'anthropic': {'patient_context': 'sonnet-high'}}
    chosen, errors = cloud_profile_contract.profile_for_settings(
        cfg, settings, route='patient_context', purpose='patient_context')
    assert not errors and chosen['model'] == 'claude-sonnet-5-5'
    outcomes = []
    for _ in range(30):
        result = step(runtime, cfg=cfg, local_admit=lambda: False)
        outcomes.append(result)
        clock.wall += 86400
        clock.mono += 86400
        if result['status'] == 'complete':
            break
    assert outcomes[-1]['status'] == 'complete', repr(outcomes)
    after = receipts(ledger)
    assert len(after) == len(before)
    assert [(aid, content) for aid, content, _ in after] == [(aid, content) for aid, content, _ in before]
    # The kept overview may be re-stamped with a fresh read time; its clinical
    # content -- facts, summary, temporal view -- must be byte-identical.
    now_doc = document(ledger)
    assert {k: v for k, v in now_doc.items() if k != 'as_of'} == {k: v for k, v in saved.items() if k != 'as_of'}
    assert len(posts) == count and not local_calls


def _wait_for_late_ocr(runtime, cfg, posts):
    """A complete first publication already used the one chance to skip the interval."""
    ledger, clock, _ = runtime
    for _ in range(12):
        result = step(runtime, cfg=cfg, local_admit=lambda: False)
        if result.get('reason') == 'patient_context_waiting':
            break
        assert result['status'] == 'progressed' or result.get('reason') in (
            'source_quality_pending', 'summary_quality_pending'), result
    assert result.get('reason') == 'patient_context_waiting'
    assert result['generation_reason'] == 'patient_context_generation_interval'
    assert readiness.context_view_input(ledger.db, 1, cfg=cfg)['coverage']['unreflected'] == 1
    slots = ledger.artifacts(quota.KIND)
    assert len(slots) == 2
    due = max(json.loads(row['content'])['reserved_at'] for row in slots) + quota.INTERVAL
    before = len(posts), receipts(ledger)
    clock.mono += due - 1 - clock.wall
    clock.wall = due - 1
    result = step(runtime, cfg=cfg, local_admit=lambda: False)
    assert result['generation_reason'] == 'patient_context_generation_interval'
    assert (len(posts), receipts(ledger)) == before
    assert len(ledger.artifacts(quota.KIND)) == 2
    assert clock.wall == due


@pytest.mark.parametrize('changed', ['original', 'summary', 'delayed_ocr', 'ocr_during_interval'])
def test_changed_input_reaches_full_paid_payload_and_updates_context(runtime, real_cloud, changed):
    ledger, clock, _ = runtime
    cfg, posts = real_cloud
    finish(runtime, cfg)
    before, count = receipts(ledger), len(posts)
    old_sources = {plan.source_key(source): plan.source_signature(source)
                   for source in mcs_queries.patient_context_sources(ledger.db, 1, cfg=cfg)}
    same_day = int(clock.wall // 86400)
    same_jst_day = state.workday_window(clock.wall)[0]
    expected_body = '本人は合成の自宅で生活しています。'
    expected_summary = None
    if changed == 'original':
        expected_body = '本人は合成の集合住宅へ転居しました。'
        seed(ledger, body=expected_body)
    elif changed == 'summary':
        aid = ledger.artifacts('extract_llm', message_id=1)[-1]['artifact_id']
        expected_summary = '変更後の合成の補助要約です。'
        with ledger.db:
            ledger.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?',
                (json.dumps({'summary': expected_summary}), aid))
    else:
        expected_body = '本人は合成の介護ベッドを使用しています。'
        ledger.db.execute("INSERT INTO attachments(attachment_id,message_id,state,sha256,bytes,downloaded_at) "
                          "VALUES(1,1,'downloaded',?,32,1)", ('a' * 64,))
        pages = [{'page': 1, 'engine': 'pdf_text', 'text': expected_body,
                  'text_hash': attachment_ocr._hash(expected_body)}]
        value = {'schema': attachment_ocr.SCHEMA, 'runtime_contract': attachment_ocr.RUNTIME_CONTRACT,
            'engine': 'yomitoku', 'engine_version': attachment_ocr.ENGINE_VERSION,
            'state': 'complete', 'attachment_id': 1, 'input_sha256': 'a' * 64, 'input_bytes': 32,
            'pages': pages, 'text_hash': attachment_ocr._hash(json.dumps(pages, ensure_ascii=False, sort_keys=True))}
        aid = ledger.artifact_add(attachment_ocr.KIND, json.dumps(value), project_id=1,
                                  message_id=1, meta={'attachment_id': 1})
        ledger.db.commit()
        key = f'attachment_ocr:{aid}:1'
        _ocr_local(ledger, key, cfg, '合成の添付要約です。')
        assert attachment_extraction.current(ledger.db, 1, key, cfg=cfg)['ready'] is True
        _raw_proof(ledger, 1, 1)
        _semantic_proof(ledger, 1, 1, cfg=cfg)
    current = {plan.source_key(source): plan.source_signature(source)
               for source in mcs_queries.patient_context_sources(ledger.db, 1, cfg=cfg)}
    assert current != old_sources
    if changed == 'ocr_during_interval':
        scan = step(runtime, cfg=cfg, local_admit=lambda: False)
        assert scan['status'] == 'progressed' and scan['lane'] == 'B', scan
    clock.wall += 3 * 60 * 60
    clock.mono += 3 * 60 * 60
    if changed == 'delayed_ocr':
        # The first update used a slot for the message before its attachment was scanned.
        _wait_for_late_ocr(runtime, cfg, posts)
    finish(runtime, cfg)
    assert len(ledger.artifacts(quota.KIND)) == (3 if changed == 'delayed_ocr' else 2)
    assert int(clock.wall // 86400) == same_day
    assert state.workday_window(clock.wall)[0] == same_jst_day
    fresh = [payload for payload in posts[count:] if scan_wire_testkit.is_scan(payload)]
    matching = [payload for payload in fresh if scan_wire_testkit.scan_text(payload) == expected_body]
    assert matching, fresh
    if expected_summary is not None:
        assert any(item['text'] == expected_summary for payload in matching
                   for item in payload['derived_summaries'])
    assert any(payload['source_identity']['signature'] not in old_sources.values() for payload in matching)
    after = receipts(ledger)
    assert len(after) == len(posts) * 2 > len(before)
    assert all(row in after for row in before)
    view = readiness.context_view_input(ledger.db, 1, cfg=cfg)
    assert view and any(fact['quote'] == expected_body for fact in view['facts'])
    assert view['coverage']['unreflected'] == 0
    count_after = len(posts), len(ledger.artifacts(quota.KIND))
    assert step(runtime, cfg=cfg, local_admit=lambda: False)['status'] == 'complete'
    assert (len(posts), len(ledger.artifacts(quota.KIND))) == count_after


@pytest.mark.parametrize('receipt', ['kept', 'missing'])
def test_install_without_jev_publishes_a_cloud_context_only_on_its_receipts(runtime, real_cloud, monkeypatch, receipt):
    ledger, _, _ = runtime
    cfg, posts = real_cloud
    # Explicit external Jev selection without a key tests the optional-Jev skip path;
    # an omitted semantic block without a Jev key defaults to the local judge (LP6).
    cfg['semantic'] = {'judge': 'jev'}
    monkeypatch.setattr(semantic_jev, 'api_key', lambda *_args: None)
    monkeypatch.setattr(semantic_jev, 'JevClient',
                        lambda **_kwargs: pytest.fail('an install without Jev must not construct a client'))
    guard = cloud_request_guard.guard_context_origins
    if receipt == 'missing':
        def guard_without_receipt(ledger_, pid, origins):
            return guard(ledger_, pid, [(*binding, {**meta, 'cloud_receipts': [
                {'artifact_id': 10 ** 9, 'witness': ref['witness']} for ref in meta['cloud_receipts']]})
                for *binding, meta in origins])
        monkeypatch.setattr(cloud_request_guard, 'guard_context_origins', guard_without_receipt)
    outcomes = [step(runtime, cfg=cfg, local_admit=lambda: False) for _ in range(30)]
    skipped = ledger.artifacts(state.QUALITY_SKIP)
    assert posts and not ledger.synthetic_jev_requests
    assert not ledger.artifacts(state.QUALITY_PASS)
    if receipt == 'kept':
        assert outcomes[-1]['status'] == 'complete', outcomes[-3:]
        assert [json.loads(row['content'])['reason'] for row in skipped] == ['not_configured']
        assert readiness.context_view_input(ledger.db, 1, cfg=cfg)
    else:
        # the source stage verifies the same receipts first and holds there
        assert 'source_quality_unknown' in {result.get('reason') for result in outcomes}
        assert outcomes[-1]['status'] != 'complete' and not skipped
        assert not ledger.artifacts('patient_context_source_quality_skipped_v1')
        assert readiness.context_view_input(ledger.db, 1, cfg=cfg) is None



def test_context_deferred_before_the_fix_publishes_without_a_jev_key(runtime, real_cloud, monkeypatch):
    """A patient left waiting by the old scope rule is picked up again on its next retry."""
    ledger, clock, _ = runtime
    cfg, _posts = real_cloud
    cfg['semantic'] = {'judge': 'jev'}
    monkeypatch.setattr(semantic_jev, 'api_key', lambda *_args: None)
    import patient_context_quality_receipts as receipts_module
    with monkeypatch.context() as before_fix:   # the old rule left every patient outside the scope
        before_fix.setattr(receipts_module, '_quality_scope_allowed', lambda *_args: False)
        held = [step(runtime, cfg=cfg, local_admit=lambda: False) for _ in range(5)]
    assert 'source_quality_deferred' in {result.get('reason') for result in held}
    for _ in range(12):   # one hour of ten-minute ticks
        clock.wall += 300
        clock.mono += 300
        if step(runtime, cfg=cfg, local_admit=lambda: False)['status'] == 'complete':
            break
    else:
        pytest.fail('the waiting context was not retried')
    assert ledger.artifacts(state.QUALITY_SKIP)
    assert readiness.context_view_input(ledger.db, 1, cfg=cfg)



def _write_past_jev_deadline(monkeypatch, tmp_path):
    """Point the live config at one whose semantic.until has passed; the real deadline check reads it."""
    import mcs_util
    conf = tmp_path / 'config.json'
    conf.write_text(json.dumps({'semantic': {'until': '2000-01-01T00:00:00+09:00'}}))
    monkeypatch.setattr(mcs_util, 'CONF_PATH', str(conf))
    with pytest.raises(semantic_jev.JevError, match='budget_exceeded') as raised:
        semantic_jev_window._jev_window_check()
    assert raised.value.detail == 'semantic_until_expired'


@pytest.mark.parametrize('semantic, jev_key', [
    ({'judge': 'jev', 'project_ids': [2]}, None),   # explicit external judge scope without a mode or key
    ({'mode': 'assist', 'summary_mode': 'assist', 'project_ids': [2], 'daily_request_budget': 3000},
     'synthetic-jev-key'),
])
@pytest.mark.parametrize('expired', [False, True])
def test_a_patient_outside_the_jev_scope_publishes_with_an_out_of_scope_skip(runtime, real_cloud, monkeypatch, tmp_path,
                                                                              semantic, jev_key, expired):
    ledger, _, _ = runtime
    cfg, posts = real_cloud
    cfg['semantic'] = semantic   # cloud covers patient 1, the Jev scope does not
    monkeypatch.setattr(semantic_jev, 'api_key', lambda *_args: jev_key)
    if expired:
        # semantic.until has passed: it only refuses new Jev requests, and none is made here
        _write_past_jev_deadline(monkeypatch, tmp_path)
    outcomes = []
    for _ in range(30):
        outcomes.append(step(runtime, cfg=cfg, local_admit=lambda: False))
        if outcomes[-1]['status'] == 'complete':
            break
    else:
        pytest.fail(repr(outcomes[:3] + outcomes[-1:]))
    assert posts and not ledger.synthetic_jev_requests
    assert not any('source_changed' in str(result.get('reason')) for result in outcomes)
    assert [json.loads(row['content'])['reason'] for row in ledger.artifacts(state.QUALITY_SKIP)] == ['out_of_scope']
    assert ledger.artifacts('patient_context_source_quality_skipped_v1')
    assert readiness.context_view_input(ledger.db, 1, cfg=cfg)
    snapshot, _, pending = readiness._pending(ledger.db, 1, cfg)
    assert not any(pending.values())   # an out-of-scope skip is final, even with Jev available


def test_an_in_scope_patient_past_the_jev_deadline_is_neither_sent_nor_skipped(runtime, real_cloud, monkeypatch, tmp_path):
    """The control for the out-of-scope case: an expired semantic.until still holds an in-scope patient."""
    ledger, _, _ = runtime
    cfg, posts = real_cloud
    assert cfg['semantic']['project_ids'] == [1]   # the fixture's Jev scope covers the cloud patient
    monkeypatch.setattr(semantic_jev, 'api_key', lambda *_args: 'synthetic-jev-key')

    _write_past_jev_deadline(monkeypatch, tmp_path)
    outcomes = [step(runtime, cfg=cfg, local_admit=lambda: False) for _ in range(20)]
    assert posts and not ledger.synthetic_jev_requests
    assert 'source_quality_deferred' in {result.get('reason') for result in outcomes}
    assert outcomes[-1]['status'] != 'complete'
    assert not ledger.artifacts('patient_context_source_quality_skipped_v1')
    assert not ledger.artifacts(state.QUALITY_SKIP)
    assert readiness.context_view_input(ledger.db, 1, cfg=cfg) is None
