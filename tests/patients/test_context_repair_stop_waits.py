"""A cloud repair that was begun and can no longer be sent waits instead of being tried every pass."""
import json
from types import SimpleNamespace

import pytest

import cloud_policy
import patient_context_quality_controller as controller
import patient_context_refresh_state as state
from anthropic_context_testkit import CFG, cloud, runtime, source_repair, step
from test_context_local_source_repair import _rows, _run, _scan, _until_failed

# These tests follow one source through scan, audit and overview in that order.
pytestmark = pytest.mark.usefixtures('audit_before_overview', 'memoized_source_scope')

__all__ = ['runtime', 'cloud', 'source_repair']


@pytest.mark.parametrize('refusal,stop,expected', [
    (('history', 'repeat_failed'), None, 'repeat_failed'),
    (('pre_send', 'provider_monthly_cap'), None, 'provider_monthly_cap'),
    (('pre_send', 'payment_required'), None, 'payment_required'),
    # A begun repair keeps its provider: another one taking new work does not send it, so the
    # stop of its own provider behind the takeover decides.
    (('pre_send', 'provider_failover'), 'provider_monthly_cap', 'provider_failover'),
    (('pre_send', 'provider_failover'), 'provider_daily_cap', None),
    (('pre_send', 'provider_failover'), 'http_429', None),
    (('pre_send', 'provider_failover'), 'account_suspected', None),
    (('pre_send', 'provider_failover'), None, None),
    # A suspected account stop ends with its cooldown.
    (('pre_send', 'account_suspected'), None, None),
    # These end by themselves, are not understood, or leave the sent request open.
    (('pre_send', 'daily_cap'), None, None), (('pre_send', 'cloud_capacity'), None, None),
    (('pre_send', 'deadline'), None, None), (('pre_send', 'unknown'), None, None),
    (('history', 'unknown'), None, None), (('after_send', 'timeout'), None, None), (None, None, None)])
def test_only_a_definitive_stop_of_a_begun_repair_is_named(refusal, stop, expected):
    provider = SimpleNamespace(refusal=refusal, provider_stop=stop)
    assert controller._repair_stop(provider, lambda: False) == expected


@pytest.mark.parametrize('reason,lasting', [
    ('provider_daily_cap', False), ('circuit_open', False), ('account_suspected', False),
    ('provider_monthly_cap', True), ('auth_error', True), ('payment_required', True)])
def test_the_original_stop_of_a_pinned_repair_decides_its_wait(reason, lasting):
    for code in (reason, 'provider_failover'):
        provider = SimpleNamespace(refusal=('pre_send', code), provider_stop=reason)
        assert controller._repair_stop(provider, lambda: False) == (code if lasting else None)


@pytest.mark.parametrize('code', ['result_missing', 'cloud_result_missing'])
def test_a_missing_result_is_a_stop_only_once_it_can_no_longer_arrive(code):
    provider = SimpleNamespace(refusal=('history', code))
    assert controller._repair_stop(provider, lambda: True) is None
    assert controller._repair_stop(provider, lambda: False) == code


def _slots(led):
    return [_rows(led, kind) for kind in (state.SOURCE_REPAIR, state.SOURCE_REPAIR_CANDIDATE)]


def _begun(runtime, source_repair):
    """A repair whose one request went out and lost its answer: that alone holds nothing."""
    led, _, _ = runtime
    _until_failed(runtime)
    source_repair['fault'] = 'lost'
    outcomes = _run(runtime, lambda: source_repair['sent'])
    source_repair['fault'] = None
    assert outcomes[-1]['reason'] == 'source_quality_unknown' and not _scan(led)['_quality_held'], outcomes[-1]
    assert len(source_repair['sent']) == 1
    return led, _slots(led)


def _stop_repairs(monkeypatch, code):
    """The send check of every repair request answers ``code``, after its own paid history passed."""
    check, asked = cloud_policy.request_send_block_reason, []

    def blocked(*args, **kwargs):
        reason = check(*args, **kwargs)
        if 'repair_input_key' not in (kwargs.get('owner') or {}):
            return reason
        asked.append(kwargs['unit_key'])
        return code
    monkeypatch.setattr(cloud_policy, 'request_send_block_reason', blocked)
    return asked


def test_a_begun_repair_that_cannot_be_sent_waits_for_the_next_day(runtime, source_repair, monkeypatch):
    clock = runtime[1]
    led, rows = _begun(runtime, source_repair)
    asked = _stop_repairs(monkeypatch, 'provider_monthly_cap')
    outcome = _run(runtime, lambda: asked)[-1]
    # The pass that starts the wait names the stop, and the source keeps its unknown state.
    assert outcome['reason'] == 'source_quality_unknown' and outcome['lane'] == 'C', outcome
    assert outcome['cloud_refusal'] == 'provider_monthly_cap'
    held = _scan(led)
    assert held['_quality_held'] and held['quality_state'] == 'unknown' and not held.get('audited')
    assert held['quality_reask_at'] == state.workday_window(clock.wall)[1]
    # Until then no pass takes the repair up again.
    tried = len(asked)
    while clock.wall + 1200 < held['quality_reask_at']:
        clock.wall += 1200
        assert step(runtime).get('reason') != 'source_quality_unknown'
    assert len(asked) == tried and _scan(led)['_quality_held']
    # On the next day it is tried once more, and waits again while the stop stands.
    clock.wall = held['quality_reask_at'] + 1
    _run(runtime, lambda: len(asked) > tried, wall=61)
    assert _scan(led)['_quality_held'] and _scan(led)['quality_reask_at'] > held['quality_reask_at']
    assert len(source_repair['sent']) == 1 and _slots(led) == rows


@pytest.mark.parametrize('code,held', [('provider_monthly_cap', True), ('cloud_capacity', False)])
def test_repair_between_paid_parts_stops_only_for_a_definitive_refusal(
        runtime, source_repair, monkeypatch, code, held):
    """The previous child is complete, and the next one does not yet have a reservation."""
    led, clock, _ = runtime
    source_repair['fault'] = 'length_once'
    _run(runtime, lambda: len(source_repair['sent']) == 2)
    rows = _slots(led)
    assert [json.loads(row[2])['phase'] for row in rows[1]] == ['split', 'complete']
    reserved = len(led.artifacts('cloud_usage_reserve'))
    asked = _stop_repairs(monkeypatch, code)
    outcome = _run(runtime, lambda: asked)[-1]
    if held:
        assert outcome['reason'] == 'source_quality_deferred' and outcome['cloud_refusal'] == code
        assert _scan(led)['quality_state'] == 'deferred' and _scan(led)['_quality_held']
        assert _scan(led)['quality_reask_at'] == state.workday_window(clock.wall)[1]
        for _ in range(3):
            clock.wall += 600
            step(runtime)
        assert len(asked) == 1
        clock.wall = _scan(led)['quality_reask_at'] + 1
        _run(runtime, lambda: len(asked) == 2)
    else:
        assert outcome['reason'] == 'source_quality_deferred' and not _scan(led).get('_quality_held')
        _run(runtime, lambda: len(asked) == 2, wall=600)
    assert asked[0] == asked[1]
    assert len(source_repair['sent']) == 2 and _slots(led) == rows
    assert len(led.artifacts('cloud_usage_reserve')) == reserved


def test_a_begun_repair_whose_slot_is_spent_waits_without_a_named_stop(runtime, source_repair):
    """Nothing stops the send here: the reservation hook finds the unit's slot already used."""
    led, rows = _begun(runtime, source_repair)
    reserved = len(led.artifacts('cloud_usage_reserve'))
    outcome = _run(runtime, lambda: _scan(led)['_quality_held'])[-1]
    assert outcome['reason'] == 'source_quality_unknown' and outcome.get('cloud_refusal') is None, outcome
    assert _scan(led)['quality_reask_at'] == state.workday_window(runtime[1].wall)[1]
    assert len(source_repair['sent']) == 1 and _slots(led) == rows
    assert len(led.artifacts('cloud_usage_reserve')) == reserved


def _tries(runtime, led, count, reason='source_quality_unknown'):
    """Run ``count`` more tries of the repair, none of which starts a wait for the next day."""
    tried = 0
    for _ in range(60):
        runtime[1].wall += 600
        tried += step(runtime).get('reason') == reason
        assert not _scan(led).get('_quality_held') and _scan(led)['quality_reask_at'] is None
        if tried == count:
            return
    pytest.fail(f'the repair was tried {tried} times')


def test_a_stop_that_may_end_by_itself_keeps_the_ordinary_retry(runtime, source_repair, monkeypatch):
    led, rows = _begun(runtime, source_repair)
    asked = _stop_repairs(monkeypatch, 'daily_cap')
    _tries(runtime, led, 3)
    assert len(asked) == 3 and _scan(led)['quality_state'] == 'unknown'
    assert len(source_repair['sent']) == 1 and _slots(led) == rows


def test_a_repair_cut_off_before_its_result_waits_once_the_result_can_no_longer_arrive(
        runtime, source_repair, monkeypatch):
    led = runtime[0]
    _until_failed(runtime)
    reserver = cloud_policy.usage_reserver

    def cut_off(*args, **kwargs):
        reserve = reserver(*args, **kwargs)

        def stop(body, timeout):
            reserve(body, timeout)
            raise RuntimeError('synthetic process boundary after durable reserve')
        return stop
    with monkeypatch.context() as patch:
        patch.setattr(cloud_policy, 'usage_reserver', cut_off)
        _run(runtime, lambda: led.artifacts(state.SOURCE_REPAIR_CANDIDATE, project_id=1))
    rows = _slots(led)
    _tries(runtime, led, 2)
    with led.db:
        led.db.execute("UPDATE artifacts SET created_at=created_at-7200 WHERE artifact_id="
                       "(SELECT json_extract(meta,'$.reservation_artifact_id') FROM artifacts WHERE kind=?)",
                       (state.SOURCE_REPAIR_CANDIDATE,))
    outcome = _run(runtime, lambda: _scan(led)['_quality_held'], wall=600)[-1]
    assert outcome['cloud_refusal'] == 'cloud_result_missing', outcome
    assert not source_repair['sent'] and _slots(led) == rows


def _first_span_saved(runtime, source_repair):
    """A repair of two spans whose first answer is saved and whose second has no reservation yet."""
    led = runtime[0]
    _until_failed(runtime)

    def header():
        rows = _rows(led, state.SOURCE_REPAIR)
        return json.loads(rows[0][2]) if rows else {}
    _run(runtime, lambda: header().get('cursor') == 1)
    assert header()['phase'] == 'scanning' and len(source_repair['sent']) == 1
    slots = _slots(led)
    assert {json.loads(content)['phase'] for _, _, content, _ in slots[1]} == {'complete'}
    return led, slots


@pytest.mark.parametrize('stop', ['monthly_cap', 'provider_monthly_cap'])
def test_a_repair_stopped_between_its_spans_waits_for_the_next_day(runtime, source_repair, monkeypatch, stop):
    clock = runtime[1]
    led, rows = _first_span_saved(runtime, source_repair)
    reserved = len(led.artifacts('cloud_usage_reserve'))
    asked = _stop_repairs(monkeypatch, stop)
    outcome = _run(runtime, lambda: asked)[-1]
    # Nothing of the second span was sent, so the source is deferred, not unknown.
    assert (outcome['reason'], outcome['lane']) == ('source_quality_deferred', 'C'), outcome
    assert outcome['cloud_refusal'] == stop
    held = _scan(led)
    assert held['_quality_held'] and held['quality_state'] == 'deferred' and not held.get('audited')
    assert held['quality_reask_at'] == state.workday_window(clock.wall)[1]
    while clock.wall + 1200 < held['quality_reask_at']:
        clock.wall += 1200
        assert step(runtime).get('reason') != 'source_quality_deferred'
    assert len(asked) == 1 and _scan(led)['_quality_held']
    # On the next day it is tried once more, and waits again while the stop stands.
    clock.wall = held['quality_reask_at'] + 1
    _run(runtime, lambda: len(asked) > 1)
    assert _scan(led)['_quality_held'] and _scan(led)['quality_reask_at'] > held['quality_reask_at']
    assert len(source_repair['sent']) == 1 and _slots(led) == rows
    assert len(led.artifacts('cloud_usage_reserve')) == reserved


def test_a_repair_deferred_between_its_spans_keeps_the_ordinary_retry(runtime, source_repair, monkeypatch):
    led, rows = _first_span_saved(runtime, source_repair)
    asked = _stop_repairs(monkeypatch, 'daily_cap')
    _tries(runtime, led, 3, reason='source_quality_deferred')
    assert len(asked) == 3 and _scan(led)['quality_state'] == 'deferred'
    assert len(source_repair['sent']) == 1 and _slots(led) == rows


def test_changed_settings_end_the_wait_of_a_repair_stopped_between_its_spans(runtime, source_repair, monkeypatch):
    led, _ = _first_span_saved(runtime, source_repair)
    _stop_repairs(monkeypatch, 'monthly_cap')
    _run(runtime, lambda: _scan(led).get('_quality_held'))
    monkeypatch.setitem(CFG, 'synthetic_setting', 1)
    assert not _scan(led)['_quality_held']
