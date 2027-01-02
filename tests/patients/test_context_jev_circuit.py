"""Synthetic patient QA requests share Jev health without settling unanswered reservations."""
from contextlib import closing
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import patch

import bounded_http
import cloud_circuit
import extract_llm
from ledger import Ledger
import patient_context_quality_controller as controller
import patient_context_quality_receipts as receipts
import patient_context_refresh_state as state
import semantic_audit
import semantic_drain_accounting as accounting
import semantic_jev
import semantic_local_jev
import semantic_runtime


def _step(ledger, pid, post, *, source=False, local=False, automatic=False):
    """Exercise the real page, reservation, answer and circuit paths with an isolated transport."""
    text = 'synthetic'
    src = dict(project_id=pid, message_id=1, source='chat', body_text=text, content_hash='c' * 64)
    fact = dict(src, source_key=1, id='a' * 64, text=text, evidence=text, quote=text,
                evidence_span=[0, len(text)], quote_span=[0, len(text)])
    step = controller._QualityStep(ledger, pid, {}, 'synthetic', {}, time.monotonic() + 600, lambda: True,
        cloud_mode='off', base_doc=None, base_meta=None, quality_route=None, source=src if source else None,
        source_candidate_ref=None)
    step.key = 'synthetic'
    step.judge_local = local
    step.automatic = automatic
    config = {'semantic': {'mode': 'assist', 'project_ids': [pid], 'daily_request_budget': 3000}}
    step.scfg = dict(_judge_model='synthetic', model=semantic_jev.default_model(), mode='assist', daily_request_budget=3000,
                     jev_held=False, job_budget_seconds=60, match_threshold=0.8)
    step.current = lambda *args, **kwargs: True
    step.summary = [dict(text=text, fact_ids=[fact['id']])]
    step.identity = dict(input_key='1' * 64, candidate_key='2' * 64, failure_key='3' * 64,
                         audit_key='4' * 64, fact_ids=[fact['id']])
    step.initial = dict(facts=[fact], sources=[src])
    if source:
        assessment = dict(code='5' * 64, policy='6' * 64)
        page, = semantic_audit.patient_source_quality_pages(src, [], source_input_key='7' * 64,
                                                           assessment=assessment)
        step.initial.update(facts=[], pages=[page])
        step.identity.update(purpose='source', source_input_key='7' * 64, assessment=assessment,
            **{key: page[key] for key in ('question_keys', 'passing_choices', 'fact_ids')})
    client = semantic_jev.JevClient
    with (patch.object(receipts, '_acquire', lambda **kw: os.open(os.devnull, os.O_RDONLY)),
          patch.object(extract_llm, '_writer_current', return_value=True),
          patch.object(extract_llm, 'load_config', return_value=config),
          patch.object(semantic_local_jev.LocalJevClient, '_send', side_effect=TimeoutError),
          patch.object(semantic_jev, 'api_key', return_value=step.key),
          patch.object(semantic_jev, 'JevClient', lambda **kw: client(post_fn=post, **kw))):
        stop = controller._quality_skip(step)
        if stop:
            return stop[0]
        if step.skip_reason:
            return step.skip_reason
        key = step.identity['input_key']
        step.claim = receipts._quality_claim(ledger, pid, key, step.deadline, step.current)
        assert step.claim
        try:
            assert controller._quality_settled(step) is None
            assert controller._quality_bind_client(step) is None
            result = controller._quality_pages(step)
            return result[0] if result else 'reused'
        finally:
            receipts._quality_release(ledger, pid, key, step.claim)


def _success(body, timeout):
    criteria = body['questions']['q0']['criteria']
    choice = 'supports' if 'supports' in criteria else 'complete'
    answer = dict(type='choice', choice=choice, confidence=1.0,
                  probabilities={key: float(key == choice) for key in criteria})
    return 200, {}, json.dumps(dict(model=body['model'], answers={'q0': answer},
        usage=dict(input_tokens=1, output_tokens=1))).encode()


def test_payment_refusals_share_one_circuit_but_keep_each_request_unknown(tmp_path):
    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        sends = []

        def refused(*_):
            sends.append(1)
            return 402, {}, b''

        results = [_step(ledger, pid, refused, source=bool(pid % 2)) for pid in range(1, 8)]
        assert results == ['unknown'] * 6 + ['circuit_open']
        assert len(sends) == len(ledger.artifacts('semantic_usage')) == len(ledger.artifacts('semantic_circuit')) == 6
        assert all('quality_result' not in json.loads(row['meta']) for row in ledger.artifacts('semantic_usage'))
        assert cloud_circuit._circuit_state(ledger)['failure_class'] == 'http_402'
        for purpose in ('summary', 'source'):
            for kind in (state.QUALITY_SKIP, state.QUALITY_PASS):
                assert not ledger.artifacts(state._quality_kind(kind, {'purpose': purpose}))


def test_automatic_payment_refusal_keeps_the_send_without_marking_an_answer(tmp_path):
    import semantic_usage_receipts as usage

    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        for pid, source in ((1, False), (2, True)):
            assert _step(ledger, pid, lambda *_: (402, {}, b''), source=source, automatic=True) == 'deferred'
            row, = ledger.artifacts('semantic_usage', project_id=pid)
            meta = json.loads(row['meta'])
            assert meta['reserved'] and meta['jev_requests'] == 1
            assert meta['quality_result'] == {'answers': {}, 'invalid': [], 'refused': 'http_402'}
            assert usage.patient_summary_usage_resolved(ledger.db, pid, meta)
            request = meta['quality_request']
            for invalid in ('http_403', True, [], 'not_sent'):
                corrupt = {**meta, 'quality_result': {**meta['quality_result'], 'refused': invalid}}
                assert not usage.patient_summary_usage_resolved(ledger.db, pid, corrupt)
            local = {**meta, 'judge_provider': 'local', 'judge_model': 'synthetic', 'judge_prompt': 'v1'}
            assert not usage.patient_summary_usage_resolved(ledger.db, pid, local)
            assert usage._quality_result_parts(meta, request) == ({}, [])
            for kind in (state.QUALITY_SKIP, state.QUALITY_PASS, state.QUALITY):
                assert not ledger.artifacts(state._quality_kind(kind, {'purpose': 'source' if source else 'summary'}),
                                            project_id=pid)
        assert cloud_circuit._circuit_state(ledger)['consecutive_failures'] == 2


def test_automatic_judge_does_not_infer_refusal_from_the_circuit_or_a_timeout(tmp_path):
    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        def interrupted(*_):
            raise TimeoutError

        cloud_circuit.record_circuit_result(ledger, semantic_jev.JevError('payment_required', status=402))
        assert _step(ledger, 1, interrupted, automatic=True) == 'unknown'
        assert _step(ledger, 2, lambda *_: (503, {}, b''), automatic=True) == 'unknown'
        rows = ledger.artifacts('semantic_usage')
        assert len(rows) == 2 and all('quality_result' not in json.loads(row['meta']) for row in rows)


def test_only_new_success_clears_a_streak_and_never_a_concurrent_stop(tmp_path):
    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        error = semantic_jev.JevError('payment_required', status=402)
        cloud_circuit.record_circuit_result(ledger, error)
        assert _step(ledger, 1, _success) == 'pending'
        assert cloud_circuit._circuit_state(ledger)['consecutive_failures'] == 0
        cloud_circuit.record_circuit_result(ledger, error)
        assert _step(ledger, 1, _success) == 'reused'
        assert cloud_circuit._circuit_state(ledger)['consecutive_failures'] == 1

        def open_during_post(*args):
            for _ in range(5):
                cloud_circuit.record_circuit_result(ledger, error)
            return _success(*args)

        assert _step(ledger, 2, open_during_post, source=True) == 'pending'
        assert cloud_circuit.circuit_open(ledger)
        assert len(ledger.artifacts('semantic_usage')) == 2


def test_unsent_and_unanswered_replay_leave_the_circuit_alone(tmp_path):
    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        def unsent(*_):
            raise bounded_http.NotSentTimeout()

        assert _step(ledger, 1, unsent) == 'unknown'
        assert not ledger.artifacts('semantic_circuit')
        assert _step(ledger, 2, lambda *_: (429, {}, b'')) == 'unknown'
        assert _step(ledger, 2, _success) == 'unknown'
        assert len(ledger.artifacts('semantic_usage')) == 2
        assert len(ledger.artifacts('semantic_circuit')) == 1
        assert cloud_circuit._circuit_state(ledger)['failure_class'] == 'http_429'


def test_local_failure_and_unverified_response_do_not_change_health(tmp_path):
    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        cloud_circuit.record_circuit_result(ledger, semantic_jev.JevError('payment_required', status=402))
        assert _step(ledger, 1, _success, local=True) == 'deferred'
        assert _step(ledger, 2, lambda *_: (200, {}, b'bad json')) == 'deferred'
        assert len(ledger.artifacts('semantic_circuit')) == 1
        ledger.artifact_add('semantic_circuit', '{')
        assert _step(ledger, 3, _success) == 'deferred'
        assert len(ledger.artifacts('semantic_usage')) == len(ledger.artifacts('semantic_circuit')) == 2


def _malformed(body, timeout):
    response = json.loads(_success(body, timeout)[2])
    response['answers']['q0']['choice'] = 'invalid'
    return 200, {}, json.dumps(response).encode()


def test_malformed_answer_then_payment_refusal_counts_just_one_failure(tmp_path):
    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        def malformed_then_refused(body, timeout):
            if len(ledger.artifacts('semantic_usage')) == 2:
                return 402, {}, b''
            return _malformed(body, timeout)

        assert _step(ledger, 1, malformed_then_refused) == 'unknown'
        assert len(ledger.artifacts('semantic_usage')) == 2
        assert len(ledger.artifacts('semantic_circuit')) == 1
        assert cloud_circuit._circuit_state(ledger)['failure_class'] == 'http_402'


def test_expired_step_and_replaced_writer_cannot_change_the_circuit(tmp_path):
    with closing(Ledger(str(tmp_path / 'ledger.db'))) as ledger:
        def expire(*_):
            clock.return_value += 601
            return 402, {}, b''

        with patch.object(state.time, 'monotonic', return_value=time.monotonic()) as clock:
            assert _step(ledger, 1, expire) == 'unknown'

        def replace_writer(*_):
            extract_llm._writer_current.side_effect = [True, False]
            return 402, {}, b''

        assert _step(ledger, 2, replace_writer) == 'unknown'
        assert not ledger.artifacts('semantic_circuit')
        assert len(ledger.artifacts('semantic_usage')) == 2
        assert not ledger.db.in_transaction


def _refusals(ledger, count):
    for _ in range(count):
        cloud_circuit.record_circuit_result(ledger, semantic_jev.JevError('payment_required', status=402))


def _stopped_stage(ledger, post, *, source=False):
    try:
        _step(ledger, 1, post, source=source)
    except semantic_runtime.RuntimeStale as stop:
        return stop.stage
    raise AssertionError('expected the new circuit stop to prevent dispatch')


def test_other_worker_opens_while_waiting_for_reservation_or_before_post(tmp_path):
    reserve = controller._QualityStep.reserve_locked
    for committed in (False, True):
        path = str(tmp_path / f'ledger-{committed}.db')
        with closing(Ledger(path)) as ledger, closing(Ledger(path)) as other:
            _refusals(other, 5)

            def interrupted(step, body, timeout):
                if not committed:
                    _refusals(other, 1)
                result = reserve(step, body, timeout)
                if committed:
                    _refusals(other, 1)
                return result

            def forbidden(*_):
                raise AssertionError('sent during the cooldown')

            with patch.object(controller._QualityStep, 'reserve_locked', interrupted):
                stage = _stopped_stage(ledger, forbidden, source=committed)
            assert stage == ('jev_attempt' if committed else 'jev_reserve')
            usage = ledger.artifacts('semantic_usage')
            assert len(usage) == int(committed)
            if committed:
                meta = json.loads(usage[0]['meta'])
                assert meta['quality_result'] == {'answers': {}, 'invalid': [], 'not_sent': 'runtime_stale'}
                assert semantic_runtime.patient_summary_usage_resolved(ledger.db, 1, meta)
            assert len(ledger.artifacts('semantic_circuit')) == 6
            assert not ledger.db.in_transaction


def test_circuit_opened_during_a_malformed_answer_blocks_only_the_reask(tmp_path):
    path = str(tmp_path / 'ledger.db')
    with closing(Ledger(path)) as ledger, closing(Ledger(path)) as other:
        def malformed(body, timeout):
            _refusals(other, 6)
            return _malformed(body, timeout)

        assert _stopped_stage(ledger, malformed) == 'jev_attempt'
        usage, = ledger.artifacts('semantic_usage')
        assert json.loads(usage['meta'])['quality_result']['invalid'] == ['a' * 64]
        assert cloud_circuit.circuit_open(ledger)
        assert _step(ledger, 2, _success, local=True) == 'deferred'
        assert len(ledger.artifacts('semantic_circuit')) == 6


def test_drain_success_after_a_patient_stop_preserves_the_wait(tmp_path):
    path = str(tmp_path / 'ledger.db')
    with closing(Ledger(path)) as ledger, closing(Ledger(path)) as other:
        _refusals(ledger, 5)

        def post(body, timeout):
            assert not ledger.db.in_transaction
            assert _step(other, 2, lambda *_: (402, {}, b'')) == 'unknown'
            assert cloud_circuit.circuit_open(ledger)
            return 200, {}, json.dumps(dict(model=body['model'], answers={},
                usage=dict(input_tokens=1, output_tokens=1))).encode()

        client = semantic_jev.JevClient('synthetic', post_fn=post, max_attempts=1)
        job = dict(job_id=1, project_id=1, message_id=1, created_at=0, kind=accounting.QC_JOB_KIND)
        token = SimpleNamespace(generation=1, payload_raw='{}', attempts=0)
        out = dict(job_metrics=[], done_by_kind={})
        account = accounting._JobAccounting(ledger, job, client, lambda *_: None, out)
        client.evaluate({}, {}, time.monotonic() + 60)
        account.stop('done')
        assert account.record(token, 'qc', 'done', {'mode': 'assist'}, reserve_fn=lambda *_: None) == 1
        assert len(ledger.artifacts('semantic_circuit')) == 6
        assert cloud_circuit.circuit_open(other)
        assert not ledger.db.in_transaction
        assert not cloud_circuit.record_circuit_result(ledger, None, reset=True)
        assert not cloud_circuit.circuit_open(other)


def test_repair_audit_defers_if_another_worker_stops_the_judge(tmp_path):
    import patient_context_refresh_sources as sources
    import patient_context_refresh_work as work

    with closing(Ledger(str(tmp_path / 'audit.db'))) as ledger:
        candidate = {'candidate_key': 'a' * 64}
        for rescan in (False, True):
            calls = []

            def check(*args, **kwargs):
                calls.append(kwargs)
                if len(calls) == 1:
                    return 'source_candidate', candidate
                raise semantic_runtime.RuntimeStale('jev_attempt')

            unit = SimpleNamespace(ledger=ledger, cfg={}, pid=1, snapshot={'route': {}}, meta={}, workday_id=1,
                                   source={'message_id': 1}, saved={'_chunks_sig': 'b' * 64}, rescan=rescan,
                                   cloud_requested=True, quality_step=check, deadline=time.monotonic() + 30,
                                   admit=None, rescan_signal_key='synthetic')
            with (patch.object(sources, '_source_chunks', return_value=[]),
                  patch.object(sources, '_rescan_chunks', return_value=[])):
                try:
                    work._work_audit(unit)
                except state.Deferred as error:
                    assert str(error).startswith('source_quality_unavailable:')
                else:
                    raise AssertionError('interrupted review did not defer')
            assert unit.result is None and len(calls) == 2
            assert calls[1]['source_candidate_ref'] == candidate
            assert all(call['source_rescan_key'] == ('synthetic' if rescan else None) for call in calls)
