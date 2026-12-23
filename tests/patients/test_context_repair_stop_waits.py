"""A cloud repair that was begun and can no longer be sent waits instead of being tried every pass."""
from types import SimpleNamespace

import pytest

import patient_context_quality_controller as controller
import patient_context_refresh_state as state
from anthropic_context_testkit import cloud, runtime, source_repair, step
from test_context_local_source_repair import _rows, _run, _scan, _until_failed

# These tests follow one source through scan, audit and overview in that order.
pytestmark = pytest.mark.usefixtures('audit_before_overview', 'memoized_source_scope')

__all__ = ['runtime', 'cloud', 'source_repair']


@pytest.mark.parametrize('refusal,expected', [
    (('history', 'repeat_failed'), 'repeat_failed'),
    (('pre_send', 'provider_monthly_cap'), 'provider_monthly_cap'),
    (('pre_send', 'payment_required'), 'payment_required'),
    # A begun repair keeps its provider: another one taking new work does not send it.
    (('pre_send', 'provider_failover'), 'provider_failover'),
    # These end by themselves, are not understood, or leave the sent request open.
    (('pre_send', 'daily_cap'), None), (('pre_send', 'cloud_capacity'), None), (('pre_send', 'deadline'), None),
    (('pre_send', 'unknown'), None), (('history', 'unknown'), None), (('after_send', 'timeout'), None), (None, None)])
def test_only_a_definitive_stop_of_a_begun_repair_is_named(refusal, expected):
    assert controller._repair_stop(SimpleNamespace(refusal=refusal)) == expected


def _begun(runtime, source_repair):
    """A repair whose one request went out and got no answer, so its slot is spent."""
    led, _, _ = runtime
    _until_failed(runtime)
    source_repair['fault'] = 'timeout'
    outcomes = _run(runtime, lambda: source_repair['sent'])
    source_repair['fault'] = None
    return led, outcomes[-1], [_rows(led, kind) for kind in (state.SOURCE_REPAIR, state.SOURCE_REPAIR_CANDIDATE)]


def test_a_begun_repair_that_cannot_be_sent_waits_for_the_next_day(runtime, source_repair, monkeypatch):
    clock = runtime[1]
    stops = []
    monkeypatch.setattr(controller, '_repair_stop', lambda provider: stops.append(1) or 'provider_monthly_cap')
    led, outcome, rows = _begun(runtime, source_repair)
    sent = len(source_repair['sent'])
    # The pass that starts the wait names the stop, and the source keeps its unknown state.
    assert outcome['reason'] == 'source_quality_unknown' and outcome['lane'] == 'C', outcome
    assert outcome['cloud_refusal'] == 'provider_monthly_cap'
    held = _scan(led)
    assert held['_quality_held'] and held['quality_state'] == 'unknown' and not held.get('audited')
    assert held['quality_reask_at'] == state.workday_window(clock.wall)[1]
    # Until then no pass takes the repair up again.
    tried = len(stops)
    while clock.wall + 1200 < held['quality_reask_at']:
        clock.wall += 1200
        assert step(runtime).get('reason') != 'source_quality_unknown'
    assert len(stops) == tried and _scan(led)['_quality_held']
    # On the next day it is tried once more, and waits again while the stop stands.
    clock.wall = held['quality_reask_at'] + 1
    _run(runtime, lambda: len(stops) > tried, wall=61)
    assert _scan(led)['_quality_held'] and _scan(led)['quality_reask_at'] > held['quality_reask_at']
    assert len(source_repair['sent']) == sent
    assert [_rows(led, kind) for kind in (state.SOURCE_REPAIR, state.SOURCE_REPAIR_CANDIDATE)] == rows


def test_a_stop_that_may_end_by_itself_keeps_the_ordinary_retry(runtime, source_repair, monkeypatch):
    led, _, _ = _begun(runtime, source_repair)
    tried = []
    monkeypatch.setattr(controller, '_scan', lambda *args, **kwargs: (
        tried.append(1), (_ for _ in ()).throw(state.Deferred('patient_context_capacity_or_deadline'))))
    monkeypatch.setattr(controller, '_repair_stop', lambda provider: None)
    _run(runtime, lambda: len(tried) >= 3, wall=600)
    scan = _scan(led)
    assert scan['quality_state'] == 'unknown' and not scan['_quality_held'] and scan['quality_reask_at'] is None
