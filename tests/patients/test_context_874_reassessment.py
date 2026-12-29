"""Reassessment of #874 holds: stale chunks, old check rows, transient unknown, and waiting vs processable inputs."""
import json
from types import SimpleNamespace

import pytest

import patient_context_artifacts as context_artifacts
import patient_context_plan as context_plan
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_work as work
from test_llm_research_p1_context_keep import TWO_CHUNKS
from test_patient_context_refresh import CFG, document, finish, runtime as runtime, seed, step

__all__ = ['runtime']

pytestmark = pytest.mark.usefixtures('audit_before_overview')


def _chunks(led, pid=1):
    return [(row['artifact_id'], json.loads(row['content']), json.loads(row['meta']))
            for row in led.artifacts(state.CHUNK, project_id=pid)]


def _latest_scan_row(led, pid=1):
    return led.artifacts(state.SCAN, project_id=pid)[-1]


def _update_scan(led, content, *, meta=None, pid=1):
    row = _latest_scan_row(led, pid=pid)
    if meta is None:
        led.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?',
                       (json.dumps(content, ensure_ascii=False), row['artifact_id']))
    else:
        led.db.execute('UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?',
                       (json.dumps(content, ensure_ascii=False), json.dumps(meta, ensure_ascii=False),
                        row['artifact_id']))
    led.db.commit()


def test_stale_split_and_corrupt_local_chunks_are_retired_on_rescan(runtime):
    """#874 item 3: stale local chunks outside the next unit key (e.g. a split/overlapping
    or corrupt local shard) are invalidated under the run lock so rescanning finishes cleanly."""
    led, _, calls = runtime
    seed(led, body=TWO_CHUNKS)
    del calls[:]
    assert step(runtime)['lane'] == 'B' and len(calls) == 1
    first_chunk_id, first_doc, first_meta = _chunks(led)[0]
    scan = json.loads(_latest_scan_row(led)['content'])
    # Inject a stale local chunk from an earlier split (different unit_key, overlapping span)
    # and a corrupt/incomplete local shard (part 0 of 2 with no part 1) on the same occurrence.
    split_meta = {**first_meta, 'unit_key': 'a' * 64, 'chunk_key': 'b' * 64}
    split_doc = {'chunk_span': [0, max(1, first_doc['chunk_span'][1] // 2)],
                 'part': 0, 'parts': 1, 'facts': []}
    corrupt_meta = {**first_meta, 'unit_key': 'c' * 64, 'chunk_key': 'd' * 64}
    corrupt_doc = {'chunk_span': first_doc['chunk_span'], 'part': 0, 'parts': 2, 'facts': []}
    with led.db:
        split_id = led.artifact_add_tx(state.CHUNK, json.dumps(split_doc), project_id=1,
                                       message_id=1, model=first_meta['model'], meta=split_meta)
        corrupt_id = led.artifact_add_tx(state.CHUNK, json.dumps(corrupt_doc), project_id=1,
                                         message_id=1, model=first_meta['model'], meta=corrupt_meta)
    # Roll the checkpoint back to cursor=0 (as after a reset or reopened chunk_proof_invalid).
    _update_scan(led, {**scan, 'cursor': 0, 'complete': False, 'facts': []})
    outcome = step(runtime)
    assert outcome['status'] == 'source_changed', outcome
    # Every stale local chunk (stray unit, stale split, corrupt shard) is invalidated.
    by_id = {aid: meta for aid, _, meta in _chunks(led)}
    assert by_id[first_chunk_id].get('invalidated') is True
    assert by_id[split_id].get('invalidated') is True
    assert by_id[corrupt_id].get('invalidated') is True
    # Subsequent passes complete scan, audit, and overview without patient_context_chunk_proof_invalid.
    finish(runtime)
    cov = readiness.inference_coverage(led.db, 1, CFG)
    assert cov['status'] == 'complete' and cov['complete'] is True


def test_local_fallback_stray_chunk_under_cloud_route_retires_without_permanent_hold(runtime, monkeypatch):
    """#874 item 3: a stray local_fallback chunk (no paid cloud provider) under a cloud route
    is retired cleanly instead of raising patient_context_original_unit_unverified."""
    import cloud_policy
    led, _, calls = runtime
    seed(led, body=TWO_CHUNKS)
    monkeypatch.setattr(cloud_policy, 'provider_key', lambda *_args: 'synthetic-key')
    cloud_cfg = {**CFG, 'cloud_llm': {'mode': 'on', 'provider': 'anthropic',
                                      'project_ids': [1], 'routes': ['patient_context']}}
    snapshot = sources._snapshot(led.db, 1, cloud_cfg, hydrate=True)
    provider = snapshot['route']['provider']
    assert provider is not None
    source = snapshot['sources'][0]
    occurrence = context_artifacts.source_occurrence(led.db, 1, source)
    source_sig = context_plan.source_signature(source)
    local_prov = state._local_provenance(cloud_cfg)
    fb_meta = {
        'source_key': 1, 'source_sig': source_sig,
        'original_source_sig': context_plan.original_source_signature(source),
        'contract': snapshot['contract'],
        'route_provider': provider, 'local_fallback': True,
        'model': local_prov['model'], 'provenance': local_prov,
        'source_occurrence_version': 1, 'source_occurrence': occurrence,
        'source_binding': occurrence['source_binding'],
    }
    planned, _, _, _ = context_plan.scan_plan(source, {'cursor': 0})
    span0 = [0, len(planned[0])]
    unit_key = state._stored_unit_key(fb_meta, span0)
    with led.db:
        state._replace(led, state.SCAN, 1, {
            'cursor': 0, 'complete': False, 'audited': False, 'facts': [],
            'source_occurrence_version': 1, 'source_occurrence': occurrence,
        }, fb_meta, 1)
        stray_id = led.artifact_add_tx(
            state.CHUNK, json.dumps({'chunk_span': span0, 'part': 0, 'parts': 1, 'facts': []}),
            project_id=1, message_id=1, model=local_prov['model'],
            meta=state._artifact_meta(state.CHUNK, {**fb_meta, 'unit_key': unit_key,
                                                    'chunk_key': state._digest([unit_key, 0])}, 1))
    saved = sources._current_scans(led.db, 1, [source], snapshot['route'], cfg=cloud_cfg)[1]
    u = SimpleNamespace(
        ledger=led, cfg=cloud_cfg, pid=1, snapshot=snapshot, source=source, saved=saved,
        selected_occurrence=occurrence, meta=dict(fb_meta), rescan=False,
        workday_id='2026-10-18', deadline=1e18, admit=lambda: True, local_admit=lambda: True,
        infer=lambda *_a, **_k: pytest.fail('stray retirement must happen before inference'),
    )
    outcome = work._work_scan(u)
    assert outcome == {'status': 'source_changed', 'done': 0}
    meta_after = json.loads(led.db.execute('SELECT meta FROM artifacts WHERE artifact_id=?',
                                           (stray_id,)).fetchone()[0])
    assert meta_after.get('invalidated') is True


def test_old_check_row_reopening_and_transient_unknown_non_persistence(runtime):
    """#874 item 2: old check rows reopen cleanly (including Lane A progress and stale held rows),
    local audit clears inherited quality_state, and transient unknown is not persisted as unknown."""
    led, clock, _ = runtime
    seed(led)
    # 1. Local audit clears inherited stale quality_state/unknown on a scan row.
    assert step(runtime)['lane'] == 'B'
    scan = json.loads(_latest_scan_row(led)['content'])
    assert scan['complete'] is True
    _update_scan(led, {**scan, 'audited': False, 'quality_state': 'unknown',
                       'quality_hold_key': '0' * 64, 'quality_repeats': 2,
                       'quality_reask_at': clock.wall - 1})
    assert step(runtime)['lane'] == 'C'
    audited = json.loads(_latest_scan_row(led)['content'])
    assert audited['audited'] is True
    assert 'quality_state' not in audited and 'quality_hold_key' not in audited
    # 2. Old-check hold row without failure reopens once when checks differ,
    # while a bare hold without checks stays held.
    older_checks = state._digest([state._SCAN_CODE, state._generation_code('summary', state.SUMMARY_GENERATION + 1)])
    old_hold = {'held': True, 'checks': older_checks, 'retry_generation': state.RETRY_GENERATION,
                'retry_model': 'synthetic', 'attempts': 5, 'next_try': clock.wall + 99999}
    assert readiness._ready(old_hold, clock.wall, CFG) is True
    reopened = readiness._reopened(old_hold, CFG)
    assert not reopened.get('held') and reopened['checks'] == state._checks()
    assert readiness._ready({'held': True}, clock.wall, CFG) is False
    # 3. Transient unknown (no unresolved request problem) is saved as deferred, never persisted as unknown.
    written = []
    orig_replace = state._replace
    try:
        u_c = SimpleNamespace(
            ledger=led, cfg=CFG, pid=1, saved={**audited, '_chunks_sig': 's' * 64},
            source={'message_id': 1}, snapshot={'route': sources._snapshot(led.db, 1, CFG)['route']},
            deferred_reason='source_quality_unknown', source_quality_unknown_held=False,
            source_quality_reask_at=None, _source_quality_transient_unknown=True,
            now=clock.wall, meta={}, rescan=False,
        )
        state._replace = lambda _l, _k, _p, content, _m, _mid=None: written.append(content) or 1
        save._save_audit_hold(u_c)
    finally:
        state._replace = orig_replace
    assert written and written[-1]['quality_state'] == 'deferred'


def test_reassessment_of_legacy_permanent_holds_separates_processable_and_waiting(runtime):
    """#874 item 6 acceptance test:
    Reassess legacy permanent holds across distinct patients, separating:
      - currently processable inputs (reopened old check row -> completed fresh, never adopting old result)
      - input updated after hold (re-submitted on new body -> completed fresh)
      - mid-processing correction (reopened old Lane A progress hold -> completed fresh)
      - inputs that must continue waiting (current-marker hold & unresolved quality hold, with distinct reasons)
    Record completed count and longest wait, and prove stale/old results are never adopted as improvement."""
    led, clock, _ = runtime
    older_checks = state._digest([state._SCAN_CODE, state._generation_code('summary', state.SUMMARY_GENERATION + 1)])
    base_wall = clock.wall

    # Patient 1: old-version permanent hold on stray local unit (currently processable).
    seed(led, pid=1, mid=101, body=TWO_CHUNKS)
    # Patient 2: current-marker permanent hold, then source body is updated (re-submission after input update).
    seed(led, pid=2, mid=201, body='本人の生活環境: 旧本文の完全合成記録。')
    # Patient 3: mid-processing correction — scan finished, old-version Lane A progress held.
    seed(led, pid=3, mid=301, body='本人の服薬管理: 合成記録その三。')
    # Patient 4: must continue waiting — current-marker unsplittable assertion hold.
    seed(led, pid=4, mid=401, body='本人の生活環境: 現行保留の合成記録その四。')
    # Patient 5: must continue waiting — unresolved quality hold on current chunks.
    seed(led, pid=5, mid=501, body='本人の生活環境: 品質保留の合成記録その五。')

    # Finish baseline scans for all 5 patients so we can plant exact realistic hold states.
    for _ in range(40):
        out = step(runtime)
        if out['status'] == 'complete':
            break

    # Plant Patient 1: old-version hold with cursor rolled back before stray local chunk.
    p1_scan = json.loads(_latest_scan_row(led, pid=1)['content'])
    _update_scan(led, {
        **p1_scan, 'cursor': 0, 'complete': False, 'audited': False, 'facts': [],
        'failure': 'patient_context_original_unit_unverified', 'held': True,
        'attempts': 1, 'failure_at': base_wall - 7200, 'next_try': base_wall - 7200,
        'checks': older_checks, 'retry_generation': state.RETRY_GENERATION, 'retry_model': 'synthetic',
    }, pid=1)
    # Delete Patient 1's overview so improvement cannot adopt an old overview.
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE kind=? AND project_id=1', (state.KIND,))

    # Plant Patient 2: current-marker hold on old body, then update the message body (new input).
    p2_scan = json.loads(_latest_scan_row(led, pid=2)['content'])
    _update_scan(led, {
        **p2_scan, 'complete': False, 'audited': False, 'facts': [],
        'failure': 'patient_context_unsplittable_assertion', 'held': True,
        'attempts': 1, 'failure_at': base_wall - 3600, 'next_try': base_wall - 3600,
        'checks': state._checks(), 'retry_generation': state.RETRY_GENERATION, 'retry_model': 'synthetic',
    }, pid=2)
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE kind=? AND project_id=2', (state.KIND,))
    # Confirm Patient 2 is held before input update.
    assert readiness.inference_coverage(led.db, 2, CFG)['status'] == 'held'
    new_body = '本人の生活環境: 更新後の完全合成記録。'
    seed(led, pid=2, mid=201, body=new_body)

    # Plant Patient 3: mid-processing correction (scan complete/audited, old-version Lane A progress held).
    p3_snap = sources._snapshot(led.db, 3, CFG, hydrate=False)
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE kind=? AND project_id=3', (state.KIND,))
        state._replace(led, state.PROGRESS, 3, {
            'source_sig': p3_snap['source_sig'], 'input_sig': p3_snap['input_sig'],
            'failure': 'patient_context_unsupported_summary', 'held': True,
            'attempts': 5, 'failure_at': base_wall - 1800, 'next_try': base_wall + 86400,
            'checks': older_checks, 'retry_generation': state.RETRY_GENERATION, 'retry_model': 'synthetic',
        }, {})

    # Plant Patient 4: current-marker permanent hold (must stay waiting).
    p4_scan = json.loads(_latest_scan_row(led, pid=4)['content'])
    _update_scan(led, {
        **p4_scan, 'complete': False, 'audited': False, 'facts': [],
        'failure': 'patient_context_unsplittable_assertion', 'held': True,
        'attempts': 1, 'failure_at': base_wall - 10800, 'next_try': base_wall - 10800,
        'checks': state._checks(), 'retry_generation': state.RETRY_GENERATION, 'retry_model': 'synthetic',
    }, pid=4)
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE kind=? AND project_id=4', (state.KIND,))

    # Plant Patient 5: unresolved quality hold bound to current chunks (must stay waiting).
    p5_snap = sources._snapshot(led.db, 5, CFG, hydrate=False)
    p5_scans = sources._current_scans(led.db, 5, p5_snap['sources'], p5_snap['route'], cfg=CFG)
    p5_chunks_sig = p5_scans[501]['_chunks_sig']
    p5_hold_key = sources._source_quality_state_key(led.db, 5, CFG, p5_snap['sources'][0], p5_chunks_sig)
    p5_scan = json.loads(_latest_scan_row(led, pid=5)['content'])
    _update_scan(led, {
        **p5_scan, 'audited': False, 'quality_state': 'held',
        'quality_hold_key': p5_hold_key, 'quality_refused_sig': p5_chunks_sig,
        'next_try': base_wall - 5400,
    }, pid=5)
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE kind=? AND project_id=5', (state.KIND,))

    # Verify NONE of the 5 patients has an old result prematurely adopted before reassessment runs.
    for pid in (1, 2, 3, 4, 5):
        assert readiness.context_view_input(led.db, pid, cfg=CFG) is None
        assert readiness.inference_coverage(led.db, pid, CFG)['complete'] is False

    # Advance past the baseline setup's generation-quota window and run bounded reassessment passes.
    clock.wall += 4 * 3600
    clock.mono += 4 * 3600
    for _ in range(60):
        out = step(runtime)
        if out['status'] == 'complete':
            break

    # Classify reassessment outcomes with completed count, longest wait, and distinct hold reasons.
    completed = []
    waiting = {}
    wait_ages = []
    for pid in (1, 2, 3, 4, 5):
        cov = readiness.inference_coverage(led.db, pid, CFG)
        if cov['complete'] and readiness.context_view_input(led.db, pid, cfg=CFG) is not None:
            completed.append(pid)
        else:
            snap = sources._snapshot(led.db, pid, CFG, hydrate=False)
            scans = sources._current_scans(led.db, pid, snap['sources'], snap['route'], cfg=CFG)
            scan = next(iter(scans.values()), {})
            reason = ('quality_hold' if scan.get('_quality_held') or scan.get('quality_state') == 'held'
                      else scan.get('failure') or cov['status'])
            waiting[pid] = reason
            since = scan.get('failure_at') or scan.get('next_try') or clock.wall
            wait_ages.append(max(0.0, clock.wall - since))

    # Processable (1: old check + stray chunk), input-updated (2), mid-processing correction (3) completed fresh.
    assert completed == [1, 2, 3]
    # Patient 2's completed overview reflects the UPDATED body, never the old held body.
    assert '更新後の完全合成記録' in json.dumps(document(led, pid=2), ensure_ascii=False)
    # Waiting inputs (4 and 5) stay held with distinct reasons and measurable longest wait.
    assert waiting == {4: 'patient_context_unsplittable_assertion', 5: 'quality_hold'}
    assert len(completed) == 3 and max(wait_ages) >= 10800
    # Neither waiting patient had an old/invalid result adopted.
    for pid in (4, 5):
        assert readiness.context_view_input(led.db, pid, cfg=CFG) is None
