"""Synthetic: a raised scan generation keeps the published overview until the new one is published."""
import json

import pytest

import patient_context_refresh as context_refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
from test_patient_context_refresh import CFG, finish, runtime as runtime, seed, step

__all__ = ['runtime']


def _raise_scan_generation(monkeypatch, generation=None):
    if generation is None:
        generation = state.SCAN_GENERATION + 1
    monkeypatch.setattr(state, 'SCAN_GENERATION', generation)
    monkeypatch.setattr(state, '_SCAN_CODE', state._generation_code('scan', generation))


def _shown_meta(led):
    return state._shown(led.db, 1)[1]


def test_only_an_earlier_scan_generation_is_a_prior_contract(monkeypatch):
    _raise_scan_generation(monkeypatch, 1)
    first = state._contract()
    assert not state._prior_scan_contract(first)
    _raise_scan_generation(monkeypatch, 3)
    current = state._contract()
    assert not state._prior_scan_contract(current)
    assert state._prior_scan_contract(first)
    assert state._prior_scan_contract({**current, 'scan_code': state._generation_code('scan', 2)})
    assert not state._prior_scan_contract({**current, 'scan_code': state._generation_code('scan', 4)})
    assert not state._prior_scan_contract({**first, 'chunks': first['chunks'] + 1})
    assert not state._prior_scan_contract({**first, 'extra': 1})
    assert not state._prior_scan_contract(None)


def test_raised_scan_generation_keeps_showing_the_published_overview(runtime, monkeypatch):
    led, _, _ = runtime
    seed(led)
    finish(runtime)
    before = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert before is not None
    _raise_scan_generation(monkeypatch)
    assert state._prior_scan_contract(_shown_meta(led)['contract'])
    shown = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert shown is not None and shown['summary'] == before['summary']
    assert {fact['id'] for fact in shown['facts']} == {fact['id'] for fact in before['facts']}
    # The earlier generation is shown, never reused: the sources are scanned again.
    assert readiness._pending(led.db, 1, CFG, now=None)[2]['B']


def test_other_contract_version_change_still_hides_the_overview(runtime, monkeypatch):
    led, _, _ = runtime
    seed(led)
    finish(runtime)
    monkeypatch.setattr(state, 'PLAN_VERSION', state.PLAN_VERSION + 1)
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


@pytest.mark.parametrize('mutation', [
    "UPDATE messages SET content_hash='edited' WHERE message_id=1",
    'DELETE FROM messages WHERE message_id=1',
])
def test_edited_or_deleted_source_hides_the_earlier_generation_at_once(runtime, monkeypatch, mutation):
    led, _, _ = runtime
    seed(led)
    finish(runtime)
    _raise_scan_generation(monkeypatch)
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None
    led.db.execute(mutation)
    led.db.commit()
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


def test_rescan_replaces_the_earlier_overview_without_a_blank_view(runtime, monkeypatch):
    led, clock, _ = runtime
    seed(led, body='生活環境: 合成の住居は階段のみ。')
    seed(led, 2, body='生活環境: 合成の家族が週末に訪問。')
    finish(runtime)
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None
    _raise_scan_generation(monkeypatch)
    # Advance past patient_context_quota.INTERVAL (3 h) so the new generation's overview is eligible.
    clock.wall += 4 * 3600
    for _ in range(60):
        result = step(runtime)
        # Every intermediate state still shows an overview: the earlier one, then the new one.
        assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None
        if result['status'] == 'complete':
            break
        assert result['status'] == 'progressed', result
    else:
        pytest.fail('finite synthetic workload did not finish')
    meta = _shown_meta(led)
    assert meta['published'] is True and meta['contract'] == state._contract()
    # Only the published current overview is left: the kept earlier one was replaced.
    assert len(state._overview_rows(led.db, 1)) == 1


def test_failed_rescan_keeps_the_earlier_generation_facts(runtime, monkeypatch):
    led, clock, _ = runtime
    seed(led, body='生活環境: 合成の住居は階段のみ。')
    seed(led, 2, body='生活環境: 合成の家族が週末に訪問。')
    finish(runtime)
    before = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert {fact['message_id'] for fact in before['facts']} == {1, 2}
    _raise_scan_generation(monkeypatch)
    answered = context_refresh.local_llm.admitted_chat
    failed = []

    def fail_the_second_source(owner, text, **kwargs):
        # Every scan of the second source returns a malformed answer: that rescan fails.
        if '家族が週末' in text and 'reports' not in json.loads(text):
            failed.append(1)
            return {'status': 200, 'finish_reason': 'stop', 'text': 'not json'}
        return answered(owner, text, **kwargs)

    monkeypatch.setattr(context_refresh.local_llm, 'admitted_chat', fail_the_second_source)
    for _ in range(60):
        step(runtime)
        assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None
        meta = _shown_meta(led)
        if meta.get('published') is True and meta['contract'] == state._contract():
            break
        clock.wall += 3600
    else:
        pytest.fail('the current generation was never published')
    assert failed
    shown = readiness.context_view_input(led.db, 1, cfg=CFG)
    # The failed source keeps its earlier-generation facts and is reported as unreflected.
    assert {fact['message_id'] for fact in shown['facts']} == {1, 2}
    assert shown['coverage']['unreflected'] >= 1
