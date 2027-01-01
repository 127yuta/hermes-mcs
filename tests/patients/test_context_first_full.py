"""Only the first complete overview may catch up after an in-scope scan failure."""
from contextlib import closing
import json
from unittest.mock import patch

import pytest

import cloud_usage_accounting as accounting
import inference_dependency_loss as loss
from ledger import Ledger
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_unit as unit
from test_context_first_publication import OCR, _pending_attachment
from test_patient_context_refresh import (
    CFG, _mark_latest_scan_dropped, _scan_body, document, runtime as runtime, seed, stamp, step,
)


def _slots(led):
    return [json.loads(row[0]) for row in led.db.execute(
        "SELECT content FROM artifacts WHERE kind=? AND project_id=1 ORDER BY artifact_id", (quota.KIND,))]


def _partial(runtime, *, pending=False):
    led, _, _ = runtime
    if not document(led):
        seed(led)
    seed(led, 2, body='生活環境: 合成の再試行対象。')
    if pending:
        seed(led, 3, proof=False)
    chat = refresh.local_llm.admitted_chat

    def fail_second(owner, text, **kwargs):
        if '再試行対象' in _scan_body(json.loads(text)):
            return {'status': 500, 'text': ''}
        return chat(owner, text, **kwargs)

    with patch.object(refresh.local_llm, 'admitted_chat', fail_second):
        for _ in range(8):
            result = step(runtime)
            if result.get('lane') == 'A' and result['status'] == 'progressed':
                break
    _, meta = state._latest(led.db, state.KIND, 1)
    assert meta['source_scope'] == [1, 2]
    assert meta['source_coverage'] == {'included': 2, 'observed': 2 + pending, 'unreflected': int(pending),
                                       'acquisition_complete': True}
    view = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert view['coverage']['unreflected'] == 1 + pending and view['coverage']['partial']
    assert {fact['message_id'] for fact in view['facts']} == {1}
    return meta


def _settle(runtime, *, cfg=CFG):
    for _ in range(8):
        result = step(runtime, cfg=cfg)
        if result['status'] != 'progressed':
            return result
    raise AssertionError('synthetic work did not settle')


@pytest.mark.parametrize('start', ['2026-10-17T23:00:00', '2026-10-17T23:58:00'])
def test_first_full_after_in_scope_scan_failure_skips_interval_once(runtime, start):
    led, clock, calls = runtime
    clock.wall = stamp(start)
    meta = _partial(runtime)
    first, = _slots(led)
    clock.wall = stamp(start) + 610
    with closing(Ledger(led.db.execute('PRAGMA database_list').fetchone()[2])) as reopened:
        resumed = reopened, clock, calls
        assert step(resumed)['lane'] == 'B'
        assert readiness.context_view_input(reopened.db, 1, cfg=CFG) is None
        assert _settle(resumed)['status'] == 'complete'
    assert meta['all_scans_usable'] is False
    assert state._latest(led.db, state.KIND, 1)[1]['all_scans_usable'] is True
    original, second = _slots(led)
    assert original == first and second['reserved_at'] - first['reserved_at'] < quota.INTERVAL
    assert document(led, state.PROGRESS)['catchup_generation'] == second['input_key']
    view = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert view['coverage']['unreflected'] == 0 and not view['coverage']['partial']
    assert {fact['message_id'] for fact in view['facts']} == {1, 2}
    count = len(calls)
    assert step(runtime)['status'] == 'complete' and len(calls) == count
    seed(led, 3, body='生活環境: 合成の新着。')
    assert _settle(runtime)['generation_reason'] == 'patient_context_generation_interval'
    assert _slots(led) == [first, second]


def test_scan_gap_and_pending_extraction_are_counted_separately(runtime):
    led, clock, _ = runtime
    assert _partial(runtime, pending=True)['all_scans_usable'] is False
    clock.wall += 610
    assert _settle(runtime)['generation_reason'] == 'patient_context_generation_interval'
    assert len(_slots(led)) == 1
    seed(led, 3)
    assert _settle(runtime)['status'] == 'complete'
    assert len(_slots(led)) == 2


@pytest.mark.parametrize('change', ['arrival', 'acquisition'])
def test_first_full_rechecks_coverage_under_reservation_lock(runtime, change):
    led, clock, calls = runtime
    start = clock.wall
    _partial(runtime)
    first, = _slots(led)
    clock.wall = start + 610
    begin = unit._Unit.begin_generation
    capture = readiness._capture_readiness
    changed = False

    def capture_then_change(*args, **kwargs):
        nonlocal changed
        observed = capture(*args, **kwargs)
        if not changed:
            assert observed[0] and observed[1] is not None
            with closing(Ledger(led.db.execute('PRAGMA database_list').fetchone()[2])) as writer:
                if change == 'arrival':
                    seed(writer, 3, body='生活環境: 合成の新着。')
                else:
                    with writer.db:
                        writer.db.execute("UPDATE patients SET fetch_state='incomplete',history_floor=NULL")
            changed = True
        return observed

    def race(overview, **kwargs):
        assert overview.generation_plan['catchup']
        with patch.object(readiness, '_capture_readiness', capture_then_change):
            return begin(overview, **kwargs)

    with patch.object(unit._Unit, 'begin_generation', race):
        for _ in range(5):
            step(runtime)
            if changed:
                break
    assert changed and _slots(led) == [first]
    assert sum('reports' in call for call in calls) == 1
    progress = document(led, state.PROGRESS)
    assert 'catchup_generation' not in progress
    if change == 'acquisition':
        with led.db:
            led.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1")
    clock.wall = max(clock.wall, progress.get('next_try', 0))
    assert _settle(runtime)['status'] == 'complete'
    _, full = _slots(led)
    assert full['reserved_at'] - first['reserved_at'] < quota.INTERVAL
    assert document(led, state.PROGRESS)['catchup_generation'] == full['input_key']
    assert not readiness.context_view_input(led.db, 1, cfg=CFG)['coverage']['partial']


def test_later_scan_failure_does_not_reopen_first_full_exemption(runtime):
    led, clock, _ = runtime
    seed(led)
    assert _settle(runtime)['status'] == 'complete'
    assert not readiness.context_view_input(led.db, 1, cfg=CFG)['coverage']['partial']
    clock.wall += quota.INTERVAL
    _partial(runtime)
    first, partial = _slots(led)
    clock.wall += 610
    result = _settle(runtime)
    assert result.get('generation_reason') == 'patient_context_generation_interval'
    assert _slots(led) == [first, partial]
    assert 'catchup_generation' not in document(led, state.PROGRESS)
    clock.wall = partial['reserved_at'] + quota.INTERVAL
    assert _settle(runtime)['status'] == 'complete'
    assert len(_slots(led)) == 3
    assert not readiness.context_view_input(led.db, 1, cfg=CFG)['coverage']['partial']


@pytest.mark.parametrize('condition', ['legacy', 'taken', 'acquisition', 'attachment', 'dependency', 'quality'])
def test_first_full_requires_proof_and_available_sources(runtime, condition):
    led, clock, _ = runtime
    _partial(runtime)
    clock.wall += 610
    assert step(runtime)['lane'] == 'B'
    cfg = CFG
    with led.db:
        if condition == 'legacy':
            led.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.all_scans_usable') WHERE kind=?", (state.KIND,))
        elif condition == 'taken':
            progress = document(led, state.PROGRESS)
            state._replace(led, state.PROGRESS, 1, {**progress, 'catchup_generation': 'f' * 64}, {})
        elif condition == 'acquisition':
            led.db.execute("UPDATE patients SET fetch_state='incomplete',history_floor=NULL WHERE project_id=1")
        elif condition == 'attachment':
            cfg = OCR
            _pending_attachment(led)
        elif condition == 'dependency':
            led.artifact_add(loss.KIND, '{}', project_id=1)
        elif condition == 'quality':
            current = sources._snapshot(led.db, 1, cfg, source_keys=[2])
            scan = sources._current_scans(led.db, 1, current['sources'], current['route'], cfg=cfg)[2]
            hold = sources._source_quality_state_key(led.db, 1, cfg, current['sources'][0], scan['_chunks_sig'])
            led.db.execute("UPDATE artifacts SET content=json_set(content,'$.quality_state','failed',"
                           "'$.quality_hold_key',?) WHERE kind=? AND message_id=2", (hold, state.SCAN))
    snapshot = sources._snapshot(led.db, 1, cfg, hydrate=False, source_keys=[1, 2])
    if condition == 'dependency':
        assert snapshot['dependencies']['coverage']['terminal'] == 1
    assert not refresh._generation_plan(led.db, 1, cfg, snapshot, clock.wall)['catchup']
    assert _settle(runtime, cfg=cfg)['status'] == 'deferred'
    assert len(_slots(led)) == 1


def test_first_full_waits_for_owner_then_resumes_the_same_slot(runtime):
    led, clock, _ = runtime
    _partial(runtime)
    clock.wall += 610
    assert step(runtime)['lane'] == 'B'
    snapshot = sources._snapshot(led.db, 1, CFG, hydrate=False, source_keys=[1, 2])
    plan = refresh._generation_plan(led.db, 1, CFG, snapshot, clock.wall)
    assert plan['catchup']
    with led.db:
        led.db.execute('BEGIN IMMEDIATE')
        claim = quota.reserve_tx(led.db, 1, plan['input_key'], now=clock.wall, lease_until=clock.wall + 60,
                                 catchup=plan['catchup'])['claim']
        assert quota.begin_tx(led.db, 1, claim, now=clock.wall)
    assert _settle(runtime)['generation_reason'] == 'patient_context_generation_active'
    assert quota.owns(led.db, 1, claim, now=clock.wall)
    clock.wall = _slots(led)[1]['lease_until'] + 1
    assert _settle(runtime)['status'] == 'complete'
    _, resumed = _slots(led)
    assert resumed['input_key'] == plan['input_key'] and resumed['resumes'] == 1


def test_usable_scan_with_dropped_items_does_not_grant_catchup(runtime):
    led, _, _ = runtime
    seed(led)
    assert step(runtime)['lane'] == 'B'
    _mark_latest_scan_dropped(led, old_generation=False)
    _settle(runtime)
    assert state._latest(led.db, state.KIND, 1)[1]['all_scans_usable'] is True
    assert readiness.context_view_input(led.db, 1, cfg=CFG)['coverage']['unreflected'] == 1
    seed(led, 2)
    assert _settle(runtime)['generation_reason'] == 'patient_context_generation_interval'
    assert len(_slots(led)) == 1


def test_first_full_preserves_daily_limit_and_prior_spending(runtime):
    led, clock, _ = runtime
    clock.wall = stamp('2026-10-17T23:45:00')
    led.ensure_patient(1)
    with led.db:
        led.db.execute('BEGIN IMMEDIATE')
        for i in range(3):
            at = clock.wall - (3 - i) * quota.INTERVAL
            claim = quota.reserve_tx(led.db, 1, str(i) * 64, now=at, lease_until=at + 60)['claim']
            assert quota.begin_tx(led.db, 1, claim, now=at)
            assert quota.finish_tx(led.db, 1, claim, now=at, outcome='complete')
    entry = {'at': clock.wall, 'provider': min(accounting.carryover_providers()), 'requests': 1,
             'cost_usd': '0.01', 'settled': True}
    led.artifact_add(accounting.CARRYOVER_KIND, json.dumps({'schema': accounting.CARRYOVER_KIND, 'entries': [entry]}))
    spent = accounting.carryover_entries(led.db, 0)
    _partial(runtime)
    used = _slots(led)
    assert len(used) == quota.DAILY_LIMIT
    clock.wall += 610
    assert _settle(runtime)['generation_reason'] == 'patient_context_generation_daily_limit'
    assert _slots(led) == used and 'catchup_generation' not in document(led, state.PROGRESS)
    clock.wall = stamp('2026-10-18T00:00:00')
    assert _settle(runtime)['status'] == 'complete'
    assert len(_slots(led)) == 5 and _slots(led)[:4] == used
    assert spent and accounting.carryover_entries(led.db, 0) == spent
