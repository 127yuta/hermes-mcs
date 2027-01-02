"""Synthetic source repairs across backends: with the cloud off, the local model repairs a source Jev
failed and the repair is adopted after Jev's re-check; a paid repair is adopted whichever backend made
the scan and whatever the mode is when it is ready (#851 LP2, #874)."""
import json
import types
from types import SimpleNamespace

import pytest

import cloud_inference
import cloud_policy
import cloud_profile_contract
import extract_llm as worker
import patient_context_artifacts as context_artifacts
import patient_context_quality_controller as controller
import patient_context_refresh as context_refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_unit as refresh_unit
import scan_wire_testkit
from anthropic_context_testkit import CFG, _REPAIR_BED, _REPAIR_HOME, cloud, runtime, source_repair, step

__all__ = ['runtime', 'cloud', 'source_repair']

# These tests follow one source through scan, audit and overview in that order.
pytestmark = pytest.mark.usefixtures('audit_before_overview')

SOURCE_FAIL = 'patient_context_source_quality_fail_v1'


def _local_model(monkeypatch, runtime, texts):
    """The local model finds each of ``texts`` that the chunk holds, in the paid oracle's item shape."""
    led, _, calls = runtime

    def chat(_owner, text, **_kwargs):
        assert not led.db.in_transaction, 'inference must not hold a write transaction'
        payload = json.loads(text)
        calls.append(payload)
        if 'reports' in payload:
            answer = {'fact_ids': [report['id'] for report in payload['reports'][:12]]}
        else:
            answer = scan_wire_testkit.scan_answer(payload, [
                {'category': 'living', 'subject': 'patient', 'evidence': value, 'details': []}
                for value in texts if value in scan_wire_testkit.scan_text(payload)])
        return {'status': 200, 'finish_reason': 'stop', 'text': json.dumps(answer, ensure_ascii=False)}
    monkeypatch.setattr(context_refresh.local_llm, 'admitted_chat', chat)


def _repair_calls(runtime):
    return [payload for payload in runtime[2] if 'source_quality_findings' in payload]


def _cloud_off(monkeypatch, cloud, reason):
    """Turn the cloud off for the patient, as the settings do, and name why."""
    cloud[1][0] = 'off'
    monkeypatch.setattr(worker, 'cloud_off_reason', lambda *_args: reason)


def _scan(led):
    snapshot = sources._snapshot(led.db, 1, CFG, hydrate=False)
    return sources._current_scans(led.db, 1, snapshot['sources'], snapshot['route'], cfg=CFG).get(1, {})


def _adopted_texts(led):
    snapshot = sources._snapshot(led.db, 1, CFG)
    scan = sources._current_scans(led.db, 1, snapshot['sources'], snapshot['route'], cfg=CFG)[1]
    assert scan.get('accepted_candidate_ref') and scan.get('audited'), scan
    return {fact['text'] for fact in sources._scan_facts(led.db, 1, snapshot['sources'][0], snapshot['route'], scan)}


def _rows(led, kind):
    return [tuple(row) for row in led.db.execute(
        'SELECT artifact_id,model,content,meta FROM artifacts WHERE kind=? AND project_id=1 ORDER BY artifact_id',
        (kind,))]


def _run(runtime, done, *, limit=40, wall=61, **kwargs):
    """Step until ``done()``; each tick moves past a deferred source's retry."""
    _, clock, _ = runtime
    outcomes = []
    for _ in range(limit):
        clock.wall += wall
        outcomes.append(step(runtime, **kwargs))
        if done():
            return outcomes
    pytest.fail(f'the synthetic source did not settle: {outcomes[-3:]}')


def _until_failed(runtime):
    """Run the paid scan and its audit until Jev fails the source, before any repair is sent."""
    led = runtime[0]
    for _ in range(20):
        result = step(runtime)
        if led.artifacts(SOURCE_FAIL, project_id=1):
            return
        assert result['status'] in ('progressed', 'deferred'), result
    pytest.fail('independent source coverage oracle did not find the omitted bed')


def _local_header(led):
    (_, _, content, meta), = _rows(led, state.SOURCE_REPAIR)
    meta = json.loads(meta)
    assert meta['repair_backend'] == 'local' and not set(context_artifacts.CLOUD_REPAIR_KEYS) & set(meta)
    return json.loads(content)


@pytest.mark.parametrize('reason,role', [('mode_off', 'any'), ('scope', 'local')])
def test_a_failed_source_is_repaired_locally_with_the_cloud_off_and_adopted(
        runtime, cloud, source_repair, monkeypatch, reason, role):
    """With the cloud off, the local model repairs the source Jev failed, span by span, and the
    repair is adopted after Jev's re-check: nothing is sent or reserved in the cloud, and the
    original chunks stay as they were."""
    led, _, _ = runtime
    _until_failed(runtime)
    originals = _rows(led, state.CHUNK)
    sent, reserves, scans = len(source_repair['sent']), len(led.artifacts('cloud_usage_reserve')), len(cloud[0])
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    _cloud_off(monkeypatch, cloud, reason)
    _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'), role=role)
    # Adoption and the overview are separate units: the audit turn may finish the repair in lane C,
    # then lane A publishes the overview of the adopted scan.
    _run(runtime, lambda: readiness.context_view_input(led.db, 1, cfg=CFG), role=role)
    assert (len(source_repair['sent']), len(led.artifacts('cloud_usage_reserve')), len(cloud[0])) == (sent, reserves, scans)
    assert _local_header(led)['phase'] == 'ready'
    parts = _rows(led, state.SOURCE_REPAIR_CANDIDATE)
    assert parts and all(model == 'synthetic' and json.loads(meta)['repair_backend'] == 'local'
                         for _, model, _, meta in parts)
    spans = {tuple(json.loads(content)['chunk_span']) for _, _, content, _ in parts}
    assert len(_repair_calls(runtime)) == len(spans) > 1
    assert _rows(led, state.CHUNK) == originals
    assert _adopted_texts(led) == {_REPAIR_HOME, _REPAIR_BED}
    assert readiness.context_view_input(led.db, 1, cfg=CFG)


def test_a_ready_cloud_repair_is_adopted_with_the_cloud_off(runtime, cloud, source_repair, monkeypatch):
    """Reproduction (#874 problem 4): a paid repair that was ready when the cloud went off held for
    good, because its origin was rebuilt from the route, which has no provider with the cloud off.
    The origin is the scan's own, so the ready repair is adopted without another send."""
    led, clock, _ = runtime
    _until_failed(runtime)
    real = controller._quality_step
    stopped = []

    def stop_before_adoption(*args, **kwargs):
        if kwargs.get('source_candidate_ref') is not None and not stopped:
            stopped.append(kwargs['source_candidate_ref'])
            raise state.Deferred('patient_context_source_repair_lock')
        return real(*args, **kwargs)
    monkeypatch.setattr(controller, '_quality_step', stop_before_adoption)
    _run(runtime, lambda: stopped)
    (_, _, content, meta), = _rows(led, state.SOURCE_REPAIR)
    assert json.loads(content)['phase'] == 'ready' and 'repair_backend' not in json.loads(meta)
    assert not _scan(led).get('accepted_candidate_ref')
    sent = len(source_repair['sent'])
    _cloud_off(monkeypatch, cloud, 'mode_off')
    clock.wall += 3600
    _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'))
    assert len(source_repair['sent']) == sent and not _repair_calls(runtime)
    assert _adopted_texts(led) == {_REPAIR_HOME, _REPAIR_BED}


def test_a_paid_repair_of_a_local_scan_is_adopted(runtime, cloud, source_repair, monkeypatch):
    """Reproduction: a scan the local model completed with the cloud off is read under the cloud
    route once the cloud is on. Its paid repair was bound to the route's provider and the scan's
    re-check refused it at every read, so the paid candidate was never adopted."""
    led, _, _ = runtime
    _local_model(monkeypatch, runtime, [_REPAIR_HOME])
    _cloud_off(monkeypatch, cloud, 'mode_off')
    _run(runtime, lambda: _scan(led).get('complete'))
    assert context_artifacts.quality_binding(_scan(led)['_source_meta'])['provider'] is None
    assert not led.artifacts(SOURCE_FAIL, project_id=1) and not source_repair['sent']
    cloud[1][0] = 'on'
    _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'))
    assert source_repair['sent'] and not _repair_calls(runtime)
    (_, _, _, meta), = _rows(led, state.SOURCE_REPAIR)
    meta = json.loads(meta)
    assert 'repair_backend' not in meta and meta.get('provider') is None and meta['repair_provider']
    assert _adopted_texts(led) == {_REPAIR_HOME, _REPAIR_BED}


@pytest.mark.parametrize('spent_by', ['local', 'cloud'])
def test_another_spent_repair_of_the_raw_source_does_not_block_the_free_local_repair(
        runtime, cloud, source_repair, monkeypatch, spent_by):
    """Another input's spent repair reserves only the paid allowance. With the cloud off the free
    local repair still runs; the paid path keeps its own reservation-time guard."""
    led, _, _ = runtime
    _until_failed(runtime)
    led.db.execute('BEGIN')
    try:
        captured = sources._source_quality_capture(led.db, 1, CFG, 1, {'code': 'a' * 64, 'policy': 'b' * 64})
    finally:
        led.db.rollback()
    source = captured['sources'][0]
    origin = context_artifacts.repair_origin(
        source, context_artifacts.source_occurrence(led.db, 1, source), captured['qa_binding'],
        repair_input_key='f' * 64, audit_key='c' * 64, failure_key='d' * 64, chunks_sig=captured['chunks_sig'],
        protected_sig=state._facts_sig([]), receipts_sig='e' * 64, local=spent_by == 'local')
    led.artifact_add(state.SOURCE_REPAIR, json.dumps({'phase': 'held', 'cursor': 0, 'split': 0}),
                     project_id=1, meta=origin)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    _cloud_off(monkeypatch, cloud, 'mode_off')
    _run(runtime, lambda: len(_rows(led, state.SOURCE_REPAIR)) == 2)
    assert _repair_calls(runtime) and len(_rows(led, state.SOURCE_REPAIR)) == 2
    assert not led.artifacts('cloud_usage_reserve', project_id=1)


@pytest.mark.parametrize('code,attempts', [('patient_context_prompt_capacity', 1),
                                           ('patient_context_source_repair_protected', 1),
                                           ('patient_context_invalid_response', 3)])
def test_a_refused_local_repair_holds_after_its_bounded_attempts(
        runtime, cloud, source_repair, monkeypatch, code, attempts):
    """A refusal the same input always gives holds at once; any other holds after three attempts.
    A held repair asks the local model no more."""
    led, _, _ = runtime
    _until_failed(runtime)
    real, asked = controller._scan, []

    def refuse(*args, **kwargs):
        if kwargs.get('source_repair') is None:
            return real(*args, **kwargs)
        assert kwargs.get('provider') is None
        asked.append(args[2])
        raise ValueError(code)
    monkeypatch.setattr(controller, '_scan', refuse)
    _cloud_off(monkeypatch, cloud, 'mode_off')
    _run(runtime, lambda: _scan(led).get('quality_state') == 'held', wall=3600)
    header = _local_header(led)
    assert (header['phase'], header['attempts'], len(asked)) == ('held', attempts, attempts)
    assert not _rows(led, state.SOURCE_REPAIR_CANDIDATE) and not source_repair['sent']
    for _ in range(4):
        runtime[1].wall += 3600
        step(runtime)
    assert len(asked) == attempts


def test_a_failed_local_candidate_holds_without_asking_again(runtime, cloud, source_repair, monkeypatch):
    """A local candidate Jev fails holds the source: later ticks ask neither the local model nor Jev."""
    led, _, _ = runtime
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME])   # the repair finds nothing new
    _cloud_off(monkeypatch, cloud, 'mode_off')
    _run(runtime, lambda: _scan(led).get('quality_state') == 'held', wall=3600)
    assert _local_header(led)['phase'] == 'ready' and not _scan(led).get('accepted_candidate_ref')
    calls, judged = len(runtime[2]), len(led.synthetic_jev_requests)
    for _ in range(4):
        runtime[1].wall += 3600
        step(runtime)
    assert (len(runtime[2]), len(led.synthetic_jev_requests)) == (calls, judged)
    assert not source_repair['sent']


@pytest.mark.parametrize('turned_on', ['while_scanning', 'after_adoption'])
def test_a_local_repair_stays_local_when_the_cloud_comes_back(runtime, cloud, source_repair, monkeypatch, turned_on):
    """The header fixes who makes the repair: a local repair begun with the cloud off is finished by
    the local model once the cloud is on, and an adopted local repair stays adopted."""
    led, _, _ = runtime
    _until_failed(runtime)
    sent = len(source_repair['sent'])
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    _cloud_off(monkeypatch, cloud, 'mode_off')
    if turned_on == 'while_scanning':
        _run(runtime, lambda: _rows(led, state.SOURCE_REPAIR_CANDIDATE))
        assert _local_header(led)['phase'] == 'scanning'
        cloud[1][0] = 'on'
        _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'))
    else:
        _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'))
        cloud[1][0] = 'on'
        for _ in range(4):
            runtime[1].wall += 3600
            step(runtime)
    assert len(source_repair['sent']) == sent
    assert _local_header(led)['phase'] == 'ready'
    assert _adopted_texts(led) == {_REPAIR_HOME, _REPAIR_BED}


@pytest.mark.parametrize('mode,reason,requested,takeover,expected', [
    ('off', 'mode_off', True, False, 'local'),
    ('off', 'scope', True, False, 'local'),
    # a transient reason waits only where the settings ask the cloud for the patient
    ('off', 'env_file_unreadable', True, False, 'wait'),
    ('off', 'env_file_unreadable', False, False, 'local'),
    ('off', 'profile_invalid', True, False, 'local'),
    ('off', 'cloud_worker_unavailable', True, True, 'local'),
    ('shadow', None, False, False, 'local'),
    ('dry_run', None, False, False, 'local'),
])
def test_the_unit_names_who_repairs_by_the_scans_reading_of_the_cloud_stop(
        monkeypatch, mode, reason, requested, takeover, expected):
    """The quality step learns from the unit whether a repair with no cloud work is made locally or
    waits, by the same classification a scan uses; a stop of the cloud's own repair still reports
    a wait for a child only under the takeover."""
    unit = SimpleNamespace(mode=mode, off_reason=reason, cloud_requested=requested, takeover=takeover,
                           deadline=float('inf'), local_admit=lambda: True, repair_waits=False, quality_detail=None)
    unit.cloud_stop = types.MethodType(refresh_unit._Unit.cloud_stop, unit)
    unit.cloud_off = types.MethodType(refresh_unit._Unit.cloud_off, unit)
    unit.local_repair = types.MethodType(refresh_unit._Unit.local_repair, unit)
    seen, answer = [], ['passed', {}]

    def quality_step(*args, **kwargs):
        seen.append(kwargs)
        return tuple(answer)
    monkeypatch.setattr(controller, '_quality_step', quality_step)
    assert refresh_unit._Unit.quality_step(unit, 'synthetic') == ('passed', {})
    assert (seen[0]['cloud_mode'], seen[0]['local_repair']()) == (mode, expected)
    assert seen[0]['local_admit'] is unit.local_admit
    answer[:] = ['cloud_off', None]
    assert refresh_unit._Unit.quality_step(unit, 'synthetic') == ('deferred', None)
    assert unit.repair_waits is takeover


def _stop_cloud(monkeypatch, code):
    """Stop the sends the way each reason does, with ``cloud_llm.mode`` still ``on``."""
    if code == 'price_expired':
        monkeypatch.setattr(cloud_policy, 'pricing_valid', lambda *_args, **_kwargs: False)
    elif code in ('monthly_cap', 'provider_monthly_cap', 'daily_cap', 'daily_cost_cap', 'provider_daily_cap'):
        monkeypatch.setattr(cloud_policy, 'budget_block_reason', lambda *_args, **_kwargs: code)
    else:
        monkeypatch.setattr(cloud_policy, 'global_block_reason', lambda *_args, **_kwargs: code)


DEFINITIVE = ['price_expired', 'monthly_cap', 'provider_monthly_cap', 'payment_required', 'auth_error']
TRANSIENT = ['circuit_open', 'transport', 'http_429', 'daily_cap', 'daily_cost_cap', 'provider_daily_cap']


def _mode_on_unit(led):
    unit = object.__new__(refresh_unit._Unit)
    unit.ledger, unit.cfg, unit.pid, unit.mode = led, CFG, 1, 'on'
    return unit


@pytest.mark.parametrize('code,expected', [(None, None), *((code, 'local') for code in [*DEFINITIVE, 'paused']),
                                           *((code, None) for code in [*TRANSIENT, 'pricing_unverified'])])
def test_with_the_cloud_on_only_a_definitive_stop_moves_a_repair(
        runtime, cloud, source_repair, monkeypatch, code, expected):
    """The unit reads the stop of the repair's own profile and output limit: a definitive one names
    the local side; a transient or unproven one, or none, leaves the repair to the cloud path."""
    led, _, _ = runtime
    unit, asked = _mode_on_unit(led), []
    if code == 'paused':
        cloud_policy.stop(led)
    elif code == 'pricing_unverified':
        monkeypatch.setattr(cloud_policy, 'budget_block_reason', lambda *_args, **_kwargs: code)
    elif code is not None:
        _stop_cloud(monkeypatch, code)
    judge = cloud_policy.budget_block_reason

    def budget(*args, **kwargs):
        asked.append(kwargs)
        return judge(*args, **kwargs)
    monkeypatch.setattr(cloud_policy, 'budget_block_reason', budget)
    assert unit.local_repair(input_bound=4321) == expected
    if code in (None, 'monthly_cap'):
        selection, _ = cloud_profile_contract.resolve_runtime_profile(
            CFG, route='patient_context', purpose='quality_repair', root=worker.HOME)
        own, = [call for call in asked if call.get('input_bound') == 4321]
        assert dict(own['selection']) == dict(selection) and own['max_tokens'] == selection['max_tokens']


def test_a_damaged_stop_record_keeps_a_repair_from_going_local_at_an_expired_price(
        runtime, cloud, source_repair, monkeypatch):
    """The repair asks about its own provider only, and still reads the ledger to tell the two apart."""
    led, _, _ = runtime
    _stop_cloud(monkeypatch, 'price_expired')
    unit = _mode_on_unit(led)
    assert unit.local_repair() == 'local'
    led.artifact_add('cloud_circuit', 'not json')
    assert unit.local_repair() is None


@pytest.mark.parametrize('alternate,expected', [(True, None), (False, 'local')])
def test_a_stopped_provider_moves_a_repair_only_when_no_other_provider_repairs(
        runtime, cloud, source_repair, monkeypatch, alternate, expected):
    """Under ``provider: auto`` an account stop of one provider leaves the repair to the other one;
    once every provider is stopped the local side makes it."""
    led, _, _ = runtime
    monkeypatch.setitem(CFG, 'cloud_llm', {'mode': 'on', 'provider': 'auto', 'project_ids': [1],
                                           'routes': ['patient_context']})
    monkeypatch.setattr(cloud_policy, 'provider_key', lambda *_args: 'synthetic-key')
    settings = cloud_policy.resolve_settings(CFG, worker.HOME)[0]
    monkeypatch.setattr(cloud_inference, 'resolve_cloud_settings', lambda _cfg, *, route=None, root=None: settings)
    stopped = settings['provider']
    monkeypatch.setattr(cloud_policy, 'global_block_reason', lambda _ledger, *, model: (
        'payment_required' if not alternate or cloud_policy.model_provider(model) == stopped else None))
    assert _mode_on_unit(led).local_repair() == expected


def test_a_failed_judgment_or_a_stop_that_left_cloud_work_keeps_the_cloud_path(runtime, cloud, monkeypatch):
    """Nothing is moved to the local side on a reading that failed, or for a stop after a send or by
    the paid history."""
    unit = _mode_on_unit(runtime[0])
    assert unit.local_repair(refusal=('pre_send', 'monthly_cap')) == 'local'
    for refusal in [('pre_send', 'daily_cap'), ('pre_send', 'unknown'), ('pre_send', 'cloud_capacity'),
                    ('after_send', 'http_5xx'), ('history', 'result_missing')]:
        assert unit.local_repair(refusal=refusal) is None, refusal

    def unreadable(*_args, **_kwargs):
        raise OSError('synthetic read failure')
    monkeypatch.setattr(cloud_profile_contract, 'resolve_runtime_profile', unreadable)
    assert unit.local_repair() is None


@pytest.mark.parametrize('code', DEFINITIVE)
def test_a_definitive_stop_with_the_cloud_on_repairs_the_source_locally(
        runtime, cloud, source_repair, monkeypatch, code):
    """With ``mode`` still on, a source Jev failed is repaired by the local model and adopted: nothing
    is sent or reserved. The cloud coming back halfway takes nothing over."""
    led, _, _ = runtime
    _until_failed(runtime)
    reserves = len(led.artifacts('cloud_usage_reserve'))
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    with monkeypatch.context() as stopped:
        _stop_cloud(stopped, code)
        _run(runtime, lambda: _rows(led, state.SOURCE_REPAIR_CANDIDATE))
    assert _local_header(led)['phase'] == 'scanning'
    _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'))
    assert not source_repair['sent'] and len(led.artifacts('cloud_usage_reserve')) == reserves
    assert _local_header(led)['phase'] == 'ready' and _adopted_texts(led) == {_REPAIR_HOME, _REPAIR_BED}


@pytest.mark.parametrize('code,moves', [('monthly_cap', True), ('daily_cap', False)])
def test_a_cap_only_the_exact_request_reaches_is_judged_the_same(
        runtime, cloud, source_repair, monkeypatch, code, moves):
    """Near a cap the estimate still fits and the exact request does not: the refusal the cloud unit
    met before reserving decides, so the repair does not wait out the month."""
    led, _, _ = runtime
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    monkeypatch.setattr(cloud_policy, 'budget_block_reason',
                        lambda *_args, **kwargs: code if 'input_bound' in kwargs else None)
    if moves:
        _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'))
        assert _local_header(led)['phase'] == 'ready'
    else:
        for _ in range(4):
            runtime[1].wall += 3600
            step(runtime)
        assert not _repair_calls(runtime) and not _rows(led, state.SOURCE_REPAIR)
    assert not source_repair['sent'] and not led.artifacts('cloud_usage_reserve', project_id=1)


@pytest.mark.parametrize('code', ['circuit_open', 'daily_cap'])
def test_a_transient_stop_with_the_cloud_on_waits_for_the_cloud(runtime, cloud, source_repair, monkeypatch, code):
    """A cooldown or a daily cap writes nothing and asks nobody; the cloud then makes the repair."""
    led, _, _ = runtime
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    with monkeypatch.context() as stopped:
        _stop_cloud(stopped, code)
        for _ in range(4):
            runtime[1].wall += 3600
            step(runtime)
        assert not _repair_calls(runtime) and not source_repair['sent'] and not _rows(led, state.SOURCE_REPAIR)
    _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'), wall=3600)
    assert source_repair['sent'] and not _repair_calls(runtime)
    assert 'repair_backend' not in json.loads(_rows(led, state.SOURCE_REPAIR)[0][3])


@pytest.mark.parametrize('work', ['reservation', 'unknown', 'scanning'])
def test_a_definitive_stop_never_redoes_a_repair_that_holds_cloud_work(
        runtime, cloud, source_repair, monkeypatch, work):
    """One reservation of the repair's input, a request with an unknown result or a cloud repair
    under way keeps the source from the local model; its rows stay as they were."""
    led, clock, _ = runtime
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    if work == 'reservation':
        real = controller._headerless_repair_work

        def reserved(db, pid, repair_key):
            if not led.artifacts('cloud_usage_reserve', project_id=1):
                led.artifact_add('cloud_usage_reserve', '{}', project_id=1,
                                 meta={'route': 'patient_context', 'project_id': 1,
                                       'owner': {'repair_input_key': repair_key}})
            return real(db, pid, repair_key)
        monkeypatch.setattr(controller, '_headerless_repair_work', reserved)
    else:
        source_repair['fault'] = 'timeout' if work == 'unknown' else None
        _run(runtime, lambda: source_repair['sent'])
    before = [_rows(led, kind) for kind in (state.SOURCE_REPAIR, state.SOURCE_REPAIR_CANDIDATE)]
    sent = len(source_repair['sent'])
    _stop_cloud(monkeypatch, 'payment_required')
    for _ in range(5):
        clock.wall += 3600
        step(runtime)
    if work == 'reservation':
        assert led.artifacts('cloud_usage_reserve', project_id=1)
    assert not _repair_calls(runtime) and len(source_repair['sent']) == sent
    assert [_rows(led, kind) for kind in (state.SOURCE_REPAIR, state.SOURCE_REPAIR_CANDIDATE)] == before
    assert not _scan(led).get('accepted_candidate_ref')


def test_cloud_stop_still_stops_the_external_judge_before_any_repair(runtime, cloud, source_repair, monkeypatch):
    """``cloud-llm stop`` also stops Jev: with the external judge the audit waits, so no repair starts
    until the stop is lifted."""
    led, clock, _ = runtime
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    cloud_policy.stop(led)
    judged = len(led.synthetic_jev_requests)
    for _ in range(4):
        clock.wall += 3600
        step(runtime)
    assert not _repair_calls(runtime) and not source_repair['sent'] and not _rows(led, state.SOURCE_REPAIR)
    assert len(led.synthetic_jev_requests) == judged


def test_cloud_stop_repairs_locally_where_the_judge_is_local(runtime, cloud, source_repair, monkeypatch):
    """With ``semantic.judge=local`` the stop leaves the judge running: the failed source is repaired
    by the local model, judged again locally and adopted."""
    import semantic_local_jev
    led, _, _ = runtime
    monkeypatch.setitem(CFG, 'semantic', {**CFG['semantic'], 'judge': 'local'})

    def judge(prompt, timeout=None, max_tokens=None):
        assert not led.db.in_transaction and timeout > 0 and max_tokens > 0
        lines = prompt.split('\n')
        target = json.loads(lines[lines.index('state:') + 1])['target']
        answers = {}
        for qid, question in json.loads(lines[lines.index('questions:') + 1]).items():
            options = question['criteria']
            choice = 'supports' if 'supports' in options else 'omission_ok'
            if target['id'] == 'source_coverage':
                found = {fact['text'] for fact in target['candidate_facts']}
                choice = 'complete' if {_REPAIR_HOME, _REPAIR_BED} <= found else 'missing'
            answers[qid] = {'type': 'choice', 'choice': choice, 'confidence': 1.0,
                            'probabilities': {option: float(option == choice) for option in options}}
        return json.dumps({'answers': answers})
    monkeypatch.setattr(semantic_local_jev.LocalJevClient, '_llm', lambda _self: judge)
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    cloud_policy.stop(led)
    _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'))
    assert _local_header(led)['phase'] == 'ready' and _adopted_texts(led) == {_REPAIR_HOME, _REPAIR_BED}
    assert not source_repair['sent'] and not led.artifacts('cloud_usage_reserve', project_id=1)
    assert not led.synthetic_jev_requests


def test_a_local_repair_without_a_local_slot_writes_nothing_and_resumes(runtime, cloud, source_repair, monkeypatch):
    """Without a local slot the repair asks nothing and writes no header; once a slot is free it
    repairs and is adopted as before."""
    led, _, _ = runtime
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME, _REPAIR_BED])
    _cloud_off(monkeypatch, cloud, 'mode_off')
    for _ in range(4):
        runtime[1].wall += 3600
        step(runtime, local_admit=lambda: False)
    assert not _repair_calls(runtime) and not _rows(led, state.SOURCE_REPAIR)
    _run(runtime, lambda: _scan(led).get('accepted_candidate_ref'), wall=3600)
    assert _local_header(led)['phase'] == 'ready'
    assert _adopted_texts(led) == {_REPAIR_HOME, _REPAIR_BED}


def _asked(runtime, source_repair):
    return len(runtime[2]), len(runtime[0].synthetic_jev_requests), len(source_repair['sent'])


def test_the_repair_rule_version_re_evaluates_a_held_source_once_without_asking(
        runtime, cloud, source_repair, monkeypatch):
    """Rule 4 (#851 LP2, #874): a source held under rule 3 passes lane C once more and settles
    from its stored answers and repair rows, asking neither Jev nor the local model."""
    led, clock, _ = runtime
    assert context_artifacts.SOURCE_REPAIR_RULE == 4
    _until_failed(runtime)
    _local_model(monkeypatch, runtime, [_REPAIR_HOME])   # the repair finds nothing new
    _cloud_off(monkeypatch, cloud, 'mode_off')
    with monkeypatch.context() as previous_release:
        previous_release.setattr(context_artifacts, 'SOURCE_REPAIR_RULE', 3)
        _run(runtime, lambda: _scan(led).get('quality_state') == 'held', wall=3600)
        held, asked = _scan(led)['quality_hold_key'], _asked(runtime, source_repair)
        # Under the old hold key the stored hold stays: nothing is asked again.
        for _ in range(4):
            clock.wall += 3600
            step(runtime)
        assert (_scan(led)['quality_hold_key'], _asked(runtime, source_repair)) == (held, asked)
    _run(runtime, lambda: _scan(led).get('quality_state') == 'held'
         and _scan(led)['quality_hold_key'] != held, wall=3600)
    assert _asked(runtime, source_repair) == asked
    assert _local_header(led)['phase'] == 'ready' and not _scan(led).get('accepted_candidate_ref')
    again = _scan(led)['quality_hold_key']
    for _ in range(4):
        clock.wall += 3600
        step(runtime)
    assert (_scan(led)['quality_hold_key'], _asked(runtime, source_repair)) == (again, asked)
