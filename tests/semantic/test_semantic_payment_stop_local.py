"""The Anthropic account runs out of credit: a semantic member whose only cloud request was
refused for payment is answered by the local model instead of waiting for a person.

Synthetic fixtures and temp DB only; the provider's HTTP boundary is stubbed."""
import json
import time

import pytest

import anthropic_client
import anthropic_errors
import cloud_usage_accounting
import cloud_usage_record
import cloud_circuit
import semantic_runtime as runtime
import semantic_transport as transport
from anthropic_client import AnthropicError
from semantic_cloud_testkit import cloud as cloud, direct, rows, summary_receipt
from test_cloud_response_recovery import legacy_cloud_routes
from test_semantic_cloud import _member_targets

PROMPT = 'synthetic member prompt'
LOCAL_ANSWER = '{"facts": []}'
CREDIT_400 = (400, {}, json.dumps({'type': 'error', 'error': {
    'type': 'invalid_request_error',
    'message': anthropic_errors.CREDIT_BALANCE_400_PREFIX + ' (synthetic).'}}).encode())


def _chat(led, cfg, job, local_fallback, *, dispatch=direct):
    with transport.inference_targets('synthetic-gen'):
        with transport.backlog_inference(led, cfg, job, time.monotonic() + 120, lambda: True, dispatch,
                                         local_fallback=local_fallback) as chat:
            transport.set_inference_target(2)
            return chat(PROMPT)


def _stop(led):
    """The account stop holding the Anthropic provider, from its own stop or the legacy circuit."""
    return cloud_circuit.account_stop(led, 'anthropic')


def _credit_exhausted(led, monkeypatch):
    calls = []

    def request(self, method, body, timeout, **kw):
        calls.append(body)
        return CREDIT_400

    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', request)
    return calls


def _payment_stopped_member(led, cfg, job, monkeypatch):
    """The member's one cloud send (the cloud-only worker, no local lane) met an exhausted
    credit balance: exactly one reservation, its unbilled payment stop, the provider's latched stop."""
    _member_targets(led, job)
    calls = _credit_exhausted(led, monkeypatch)
    try:
        with legacy_cloud_routes():
            first = ('returned', _chat(led, cfg, job, None))
    except Exception as error:   # the outcome is reported, the rows below are the precondition
        first = ('raised', type(error).__name__, str(error))
    assert len(calls) == 1, first
    reservation, = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_reserve')]
    result, = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_result')]
    assert result['reservation_id'] == reservation['reservation_id']
    assert (result['http_class'], result['error_kind'], result['usage'], result['failure_cause']) == (
        'http_400', 'payment_required', None, 'credit_balance')
    assert cloud_usage_accounting._confirmed_account_rejection(result, result['model'])
    assert _stop(led) == 'payment_required'
    assert not rows(led, 'cloud_usage_disposition')
    return calls, first


def test_payment_stopped_member_is_answered_locally(cloud, monkeypatch):
    led, cfg, job, _ = cloud
    calls, first = _payment_stopped_member(led, cfg, job, monkeypatch)
    local = []

    def fallback(prompt, timeout=None):
        local.append(prompt)
        return LOCAL_ANSWER

    try:
        with legacy_cloud_routes():
            answer = _chat(led, cfg, job, fallback)
    except runtime.LLMNotSent as error:
        pytest.fail(repr((str(error), {name: getattr(error, name, None) for name in (
            'unsent', 'worker_wait', 'parked', 'settled_repeat')}, 'first:', repr(first))))
    # The credit stop left nothing paid to wait for: the local model answers the member.
    assert answer == LOCAL_ANSWER and local == [PROMPT]
    # No new cloud send and no new reservation while the account is stopped.
    assert len(calls) == 1 and len(rows(led, 'cloud_usage_reserve')) == 1


def test_credit_stop_parks_the_cloud_only_workers(cloud, monkeypatch):
    """The credit 400 latches the provider's stop by itself: the cloud-only backlog workers wait
    (or retire) instead of selecting members every minute only to hand each one over."""
    import cloud_backlog_pool
    import cloud_inference
    import cloud_policy
    import mcs_util
    led, cfg, job, _ = cloud
    _member_targets(led, job)
    calls = _credit_exhausted(led, monkeypatch)
    with legacy_cloud_routes():
        assert _chat(led, cfg, job, None) is None   # the cloud-only lane answered nothing
    assert len(calls) == 1
    assert _stop(led) == 'payment_required'
    with legacy_cloud_routes():
        settings = cloud_inference.resolve_cloud_settings(cfg)
        assert cloud_policy.global_block_reason(led, model=settings['model']) == 'payment_required'
        assert cloud_backlog_pool._backlog_admission(
            mcs_util.HOME, cfg, settings, led, 'semantic_backlog')[1] == 'payment_required'
        assert not cloud_backlog_pool.backlog_admits(mcs_util.HOME, cfg, settings, led)


PLAIN_400 = (400, {}, json.dumps({'type': 'error', 'error': {
    'type': 'invalid_request_error', 'message': 'synthetic request error'}}).encode())
SERVER_500 = (500, {}, json.dumps({'type': 'error', 'error': {'type': 'api_error'}}).encode())


def _stopped_after(led, cfg, job, monkeypatch, response):
    """The member's cloud sends got ``response``; the provider's payment stop latched afterwards."""
    _member_targets(led, job)
    calls = []

    def request(self, method, body, timeout, **kw):
        calls.append(body)
        return response

    def dispatch(call, *args, **kwargs):
        if call is not time.sleep:
            return direct(call, *args, **kwargs)

    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', request)
    try:
        with legacy_cloud_routes():
            _chat(led, cfg, job, None, dispatch=dispatch)
    except Exception:   # the outcome is reported by the rows below
        pass
    assert calls and rows(led, 'cloud_usage_result')
    led.db.execute('BEGIN IMMEDIATE')
    with led.db:
        cloud_circuit._write_provider_stop_tx(led, 'anthropic', 'payment_required')
    assert _stop(led) == 'payment_required'
    return calls


def _local_lane(led, cfg, job):
    local = []

    def fallback(prompt, timeout=None):
        local.append(prompt)
        return LOCAL_ANSWER

    with legacy_cloud_routes():
        return _chat(led, cfg, job, fallback), local


def test_unanswered_request_is_released_to_local_during_an_account_stop(cloud, monkeypatch):
    """A request the provider refused with a 400 and no usage (recorded before the credit 400
    was recognised) answered nothing: during the account stop local work replaces it."""
    led, cfg, job, _ = cloud
    calls = _stopped_after(led, cfg, job, monkeypatch, PLAIN_400)
    result, = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_result')]
    assert (result['http_class'], result['usage']) == ('http_400', None)
    answer, local = _local_lane(led, cfg, job)
    assert answer == LOCAL_ANSWER and local == [PROMPT]
    assert len(calls) == 1 and len(rows(led, 'cloud_usage_reserve')) == 1
    assert [json.loads(row['meta'])['disposition'] for row in rows(led, 'cloud_usage_disposition')] == [
        'superseded_local']


def test_possibly_billed_request_stays_held_during_an_account_stop(cloud, monkeypatch):
    """A server error may have run the request and been billed: it stays held, not replaced."""
    led, cfg, job, _ = cloud
    calls = _stopped_after(led, cfg, job, monkeypatch, SERVER_500)
    sent = len(calls)
    assert {(json.loads(row['meta'])['http_class'], json.loads(row['meta'])['usage'])
            for row in rows(led, 'cloud_usage_result')} == {('http_500', None)}
    with pytest.raises(runtime.LLMNotSent):
        _local_lane(led, cfg, job)
    assert len(calls) == sent and not rows(led, 'cloud_usage_disposition')


CHUNK_ONE, CHUNK_TWO = 'synthetic member chunk one', 'synthetic member chunk two'
CLOUD_ANSWER = '{"facts": [], "synthetic": "cloud"}'


def _answer_200(text):
    return 200, {}, json.dumps({
        'model': anthropic_client.MODEL, 'stop_reason': 'end_turn',
        'content': [{'type': 'text', 'text': text}],
        'usage': {'input_tokens': 10, 'output_tokens': 10}}).encode()


def _chunks(led, cfg, job, local_fallback, prompts, *, fallback_current=None):
    outcomes = []
    with transport.inference_targets('synthetic-gen'):
        with legacy_cloud_routes():
            with transport.backlog_inference(led, cfg, job, time.monotonic() + 120, lambda: True, direct,
                                             local_fallback=local_fallback,
                                             fallback_current=fallback_current) as chat:
                transport.set_inference_target(2)
                for prompt in prompts:
                    try:
                        outcomes.append(('returned', chat(prompt)))
                    except runtime.LLMNotSent as error:
                        outcomes.append(('not_sent', str(error)))
    return outcomes


def _paid_first_chunk_then_credit_stop(led, cfg, job, monkeypatch):
    """Chunk one was answered (200) and kept; chunk two met the exhausted credit, which
    latched the account stop. Returns the provider calls and the switch that ends the stop."""
    _member_targets(led, job)
    calls, credit = [], [True]

    def request(self, method, body, timeout, **kw):
        calls.append(body)
        return CREDIT_400 if credit[0] and CHUNK_TWO in json.dumps(body) else _answer_200(CLOUD_ANSWER)

    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', request)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert first[0] == ('returned', CLOUD_ANSWER) and len(calls) == 2, first
    assert _stop(led) == 'payment_required'
    return calls, credit


def _prefix_blocked(mid):
    return False


def _recording_fallback():
    local = []

    def fallback(prompt, timeout=None):
        local.append(prompt)
        return LOCAL_ANSWER
    return fallback, local


def test_a_member_with_a_paid_first_chunk_stays_held_during_the_stop(cloud, monkeypatch):
    """The paid first chunk keeps the member on the cloud, so local work cannot take chunk two
    over: it stays held and is never ended as replaced by local work."""
    led, cfg, job, _ = cloud
    calls, _ = _paid_first_chunk_then_credit_stop(led, cfg, job, monkeypatch)
    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO])
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    assert not rows(led, 'cloud_usage_disposition')


def test_a_member_with_a_paid_first_chunk_restarts_locally_after_the_stop(cloud, monkeypatch):
    """When the chunk-prefix gate proves ordinary fallback unsafe, the stop ends
    every settled request of that member input; the next pass starts locally
    instead of either stitching onto the paid prefix or waiting forever."""
    led, cfg, job, _ = cloud
    calls, _ = _paid_first_chunk_then_credit_stop(led, cfg, job, monkeypatch)
    fallback, local = _recording_fallback()
    prefix_blocked = _prefix_blocked
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    dispositions = rows(led, 'cloud_usage_disposition')
    assert len(dispositions) == 2
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 2 and len(rows(led, 'cloud_usage_disposition')) == 2


def _lose_chunk_result(led, index, *, aged=False):
    """Leave one chunk exactly as a crash did: its reservation kept, its result never written."""
    reservations = led.db.execute(
        "SELECT artifact_id,meta FROM artifacts WHERE kind='cloud_usage_reserve' ORDER BY artifact_id").fetchall()
    results = led.db.execute(
        "SELECT artifact_id,meta FROM artifacts WHERE kind='cloud_usage_result' ORDER BY artifact_id").fetchall()
    reservation = json.loads(reservations[index]['meta'])
    victim, = [row for row in results
               if json.loads(row['meta'])['reservation_id'] == reservation['reservation_id']]
    with led.db:
        led.db.execute("DELETE FROM artifacts WHERE artifact_id=?", (victim['artifact_id'],))
        if aged:
            led.db.execute("UPDATE artifacts SET created_at=? WHERE artifact_id=?",
                           (time.time() - 3000, reservations[index]['artifact_id']))


def _lose_the_second_chunk_result(led):
    _lose_chunk_result(led, 1, aged=True)


def test_a_stale_missing_chunk_restarts_the_whole_input_without_an_account_stop(cloud):
    """A crash after chunk one's paid answer and during chunk two is not an account stop.
    Once the missing send is too old to land, the same input is abandoned as one unit:
    the paid prefix is never stitched to local output, while its receipts stay in the ledger."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert first == [('returned', '{"facts": []}'), ('returned', '{"facts": []}')]
    _lose_the_second_chunk_result(led)
    fallback, local = _recording_fallback()
    prefix_blocked = _prefix_blocked
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert len(dispositions) == 2
    assert {row['disposition'] for row in dispositions} == {'superseded_local'}
    assert {row['supersede_reason'] for row in dispositions} == {
        'result_missing_stale', 'cloud_input_restart'}
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 2


def _repair_chunks(led, cfg, job, local_fallback, prompts, *, fallback_current=None):
    outcomes = []
    with transport.inference_targets('synthetic-gen'):
        with legacy_cloud_routes():
            with transport.backlog_inference(led, cfg, job, time.monotonic() + 120, lambda: True, direct,
                                             local_fallback=local_fallback,
                                             fallback_current=fallback_current) as chat:
                transport.set_inference_target(2)
                with transport.quality_repair():
                    for prompt in prompts:
                        try:
                            outcomes.append(('returned', chat(prompt)))
                        except runtime.LLMNotSent as error:
                            outcomes.append(('not_sent', str(error)))
    return outcomes


def test_a_billed_unresendable_failure_restarts_the_whole_input(cloud, monkeypatch):
    """The trigger is the failed chunk's ordinary terminal verdict, not the
    input-wide sibling sweep itself: a billed 4xx ends its own prompt, and only
    then the settled prefix receives cloud_input_restart."""
    led, cfg, job, _ = cloud
    _member_targets(led, job)
    calls = []
    refusal_200 = (200, {}, json.dumps({
        'model': anthropic_client.MODEL, 'stop_reason': 'refusal', 'content': [],
        'usage': {'input_tokens': 10, 'output_tokens': 0}}).encode())

    def request(self, method, body, timeout, **kw):
        calls.append(body)
        return refusal_200 if CHUNK_TWO in json.dumps(body) else _answer_200(CLOUD_ANSWER)

    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', request)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert len(calls) == 2 and len(rows(led, 'cloud_usage_result')) == 2, first
    result_rows = led.db.execute("SELECT meta FROM artifacts WHERE kind='cloud_usage_result' "
                                 "ORDER BY artifact_id").fetchall()
    assert json.loads(result_rows[1]['meta'])['contract_error_detail'] == 'refusal'
    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert len(dispositions) == 2
    assert {row['supersede_reason'] for row in dispositions} == {'resend_refused', 'cloud_input_restart'}
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 2


def test_a_quality_repair_failure_does_not_retire_the_paid_base_input(cloud):
    """A repair is optional refinement work. Even when its own stale request is
    replaced, the completed base chunk receipt is not swept into an input restart."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    assert _chunks(led, cfg, job, None, [CHUNK_ONE]) == [('returned', '{"facts": []}')]
    assert _repair_chunks(led, cfg, job, None, [CHUNK_TWO])[0][0] == 'returned'
    _lose_chunk_result(led, 1, aged=True)
    fallback, local = _recording_fallback()
    held = _repair_chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    assert [json.loads(row['meta'])['supersede_reason']
            for row in rows(led, 'cloud_usage_disposition')] == ['result_missing_stale']
    held = _repair_chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    assert len(rows(led, 'cloud_usage_disposition')) == 1


def test_an_already_partly_superseded_input_finishes_the_restart(cloud):
    """The parked members that predate the input-wide rule keep their old receipt.
    When the member is retried, that ended chunk is enough proof that the cloud input
    can never complete, so its settled siblings are ended instead of owning it forever."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert len(first) == 2 and all(item[0] == 'returned' for item in first)
    reservations = led.db.execute(
        "SELECT artifact_id,meta FROM artifacts WHERE kind='cloud_usage_reserve' ORDER BY artifact_id").fetchall()
    _lose_chunk_result(led, 1, aged=True)
    ended = json.loads(reservations[1]['meta'])
    with led.db:
        led.db.execute('BEGIN IMMEDIATE')
        cloud_usage_record.record_disposition_tx(
            led, ended, 'superseded_local', reason='result_missing_stale')
    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert len(dispositions) == 2
    assert {row['supersede_reason'] for row in dispositions} == {
        'result_missing_stale', 'cloud_input_restart'}
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 2


def _rewrite_reservation(led, index, change):
    reservations = led.db.execute(
        "SELECT artifact_id,meta FROM artifacts WHERE kind='cloud_usage_reserve' ORDER BY artifact_id").fetchall()
    meta = json.loads(reservations[index]['meta'])
    change(meta)
    bound_results = [row for row in rows(led, 'cloud_usage_result')
                     if json.loads(row['meta']).get('reservation_id') == meta['reservation_id']]
    with led.db:
        led.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                       (json.dumps(meta), reservations[index]['artifact_id']))
        for row in bound_results:
            result = json.loads(row['meta'])
            for key in ('unit_key', 'logical_unit_fp', 'input_binding'):
                if key in meta:
                    result[key] = meta[key]
                else:
                    result.pop(key, None)
            led.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                           (json.dumps(result), row['artifact_id']))


def _previous_attempt(meta):
    """Rewrite one receipt as the re-execution before this attempt wrote it: a real
    retry changes the generation-bound unit key, the owner generation and every
    derived digest together, so only the generation-blind input identity survives."""
    import mcs_util
    owner = dict(meta['owner'])
    owner['semantic_generation'] = 'previous-execution'
    meta['owner'] = owner
    meta['unit_key'] = meta['unit_key'].rsplit(':', 1)[0] + ':previous-execution'
    meta['logical_unit_fp'] = mcs_util.payload_hash({
        'target': meta['logical_target_id'], 'source': owner['semantic_source'],
        'generation': owner['semantic_generation'], 'phase': owner['semantic_phase']})
    # The scope-bound digest cannot survive a different owner generation unchanged.
    meta['input_binding'] = mcs_util.payload_hash(owner)


@pytest.mark.parametrize('mutation', ['unit_key', 'input_binding', 'execution_generation'])
def test_the_input_restart_reaches_siblings_outside_the_current_attempt(cloud, mutation):
    """The member's ownership verdict is generation-blind. Ending only the current
    job attempt's rows would leave an older or pre-input-binding sibling owning the
    member forever, so the restart sweep uses the same verified raw-input identity."""
    import mcs_util
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert len(first) == 2 and all(item[0] == 'returned' for item in first)

    if mutation == 'unit_key':
        def change(meta):
            meta['unit_key'] += ':previous-attempt'
    elif mutation == 'input_binding':
        def change(meta):
            meta.pop('input_binding', None)
    else:
        def change(meta):
            _previous_attempt(meta)
    _rewrite_reservation(led, 0, change)
    _lose_chunk_result(led, 1, aged=True)

    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 2, held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert len(dispositions) == 2
    assert {row['supersede_reason'] for row in dispositions} == {
        'result_missing_stale', 'cloud_input_restart'}
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 2


def test_the_restart_sweeps_a_same_prompt_row_of_another_attempt(cloud):
    """A re-execution reserves the same chunk prompt under a new unit key, so the
    paid answer of the earlier attempt is not the candidate's own unit. It is the
    same verified input, though: the sweep must end it instead of tripping over
    its paid success and leaving the member parked."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert len(first) == 2 and all(item[0] == 'returned' for item in first)
    # Chunk two's first paid answer predates this execution, so the send path
    # (whose matching is generation-aware) buys it again for the retried attempt.
    _rewrite_reservation(led, 1, _previous_attempt)
    assert _chunks(led, cfg, job, None, [CHUNK_TWO]) == [('returned', '{"facts": []}')]
    assert len(rows(led, 'cloud_usage_reserve')) == 3 and len(calls) == 3
    _lose_chunk_result(led, 2, aged=True)   # the retried send's result never landed

    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 3, held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert len(dispositions) == 3
    assert {row['supersede_reason'] for row in dispositions} == {
        'result_missing_stale', 'cloud_input_restart'}
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 3


def test_an_account_stop_restarts_the_input_whose_next_chunk_was_never_reserved(cloud):
    """The stop itself is the proof that the input cannot finish in the cloud: chunk
    two was never reserved, so no row of its own can trigger the write. The paid
    sibling's terminal replacement must trigger the sweep instead of writing nothing."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    assert _chunks(led, cfg, job, None, [CHUNK_ONE]) == [('returned', '{"facts": []}')]
    cloud_circuit.record_circuit_result(led, AnthropicError('payment_required'), kind='cloud_circuit')
    assert _stop(led) == 'payment_required' and len(rows(led, 'cloud_usage_reserve')) == 1

    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 1, held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert [row['supersede_reason'] for row in dispositions] == ['cloud_input_restart']
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 1


def test_a_terminal_cloud_loss_restarts_the_input_whose_next_chunk_was_never_reserved(cloud):
    """The same trigger gap with the cloud period expired instead of an account stop:
    the fresh chunk's send is refused before reservation, so the sibling sweep must
    not depend on a row of the chunk that could never be sent."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    assert _chunks(led, cfg, job, None, [CHUNK_ONE]) == [('returned', '{"facts": []}')]
    cfg['cloud_llm']['until'] = '2000-01-01T00:00:00+00:00'

    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 1, held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert [row['supersede_reason'] for row in dispositions] == ['cloud_input_restart']
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(calls) == 1


def test_an_old_restart_receipt_does_not_preselect_local_without_a_cloud_prefix(cloud, monkeypatch):
    """A durable restart receipt may release the local path only when the prefix
    gate still says this input needs restart. Without a refused prefix the ordinary
    cloud guard must judge the member first instead of the producer depending on
    which lane happens to select it."""
    import cloud_inference
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert len(first) == 2 and all(item[0] == 'returned' for item in first)
    reservations = led.db.execute(
        "SELECT meta FROM artifacts WHERE kind='cloud_usage_reserve' ORDER BY artifact_id").fetchall()
    with led.db:
        led.db.execute('BEGIN IMMEDIATE')
        for row in reservations:
            cloud_usage_record.record_disposition_tx(
                led, json.loads(row['meta']), 'superseded_local', reason='cloud_input_restart')

    unit_calls = []
    original = cloud_inference.CloudInferenceUnit.__call__

    def counted(self, *args, **kwargs):
        unit_calls.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(cloud_inference.CloudInferenceUnit, '__call__', counted)
    fallback, local = _recording_fallback()
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=lambda mid: True)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO]
    assert len(unit_calls) == 1 and len(calls) == 2


def test_a_facts_restart_leaves_the_summary_phase_input_outside_the_sweep(cloud):
    """Facts and summary are separate phase inputs. A facts restart must not retire
    a settled summary receipt; completed upstream artifacts keep their own provenance."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert len(first) == 2 and all(item[0] == 'returned' for item in first)
    base = json.loads(rows(led, 'cloud_usage_reserve')[0]['meta'])
    owner = dict(base['owner'], semantic_phase='summary')
    summary_id = summary_receipt(led, owner, 'synthetic summary prompt')
    _lose_chunk_result(led, 1, aged=True)

    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [], held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert len(dispositions) == 2
    assert summary_id not in {row['reservation_id'] for row in dispositions}
    assert {row['supersede_reason'] for row in dispositions} == {
        'result_missing_stale', 'cloud_input_restart'}


def test_a_base_input_restart_does_not_retire_a_quality_repair_request(cloud):
    """The sweep covers the base facts input only. A repair request shares that
    target and binding but belongs to optional refinement work, so its receipt is
    not ended with the base input's siblings."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO])
    assert len(first) == 2 and all(item[0] == 'returned' for item in first)
    repair_prompt = 'synthetic quality repair prompt'
    assert _repair_chunks(led, cfg, job, None, [repair_prompt])[0][0] == 'returned'
    assert len(rows(led, 'cloud_usage_reserve')) == 3
    _lose_chunk_result(led, 1, aged=True)

    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [], held
    dispositions = [json.loads(row['meta']) for row in rows(led, 'cloud_usage_disposition')]
    assert len(dispositions) == 2
    assert {row['supersede_reason'] for row in dispositions} == {
        'result_missing_stale', 'cloud_input_restart'}
    repair_reservation = json.loads(rows(led, 'cloud_usage_reserve')[2]['meta'])
    assert repair_reservation['reservation_id'] not in {
        row['reservation_id'] for row in dispositions}
    restarted = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert restarted == [('returned', LOCAL_ANSWER)] and local == [CHUNK_TWO], restarted


def test_an_account_stop_does_not_move_a_quality_repair_over_a_cloud_prefix(cloud, monkeypatch):
    """Restart authority exists only when the base input restart was actually requested.
    A quality repair during an account stop must not bypass the persisted cloud-prefix
    gate merely because the replacement transaction is asked to judge admission."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    assert _chunks(led, cfg, job, None, [CHUNK_ONE])[0][0] == 'returned'

    def credit_request(self, method, body, timeout, **kw):
        calls.append(body)
        return CREDIT_400

    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', credit_request)
    first_repair = _repair_chunks(led, cfg, job, None, [CHUNK_TWO])
    assert first_repair == [('returned', None)] and _stop(led) == 'payment_required', first_repair
    fallback, local = _recording_fallback()
    held = _repair_chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=_prefix_blocked)
    assert held[0][0] == 'not_sent' and local == [], held
    assert len(calls) == 2 and not rows(led, 'cloud_usage_disposition')


def test_a_young_missing_sibling_blocks_the_input_restart(cloud):
    """The input-wide abandonment never discards a send that may still land:
    one young missing sibling keeps every receipt untouched."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    three = 'synthetic member chunk three'
    first = _chunks(led, cfg, job, None, [CHUNK_ONE, CHUNK_TWO, three])
    assert len(first) == 3 and all(item[0] == 'returned' for item in first)
    _lose_chunk_result(led, 1, aged=True)
    _lose_chunk_result(led, 2)
    fallback, local = _recording_fallback()
    held = _chunks(led, cfg, job, fallback, [CHUNK_TWO], fallback_current=lambda mid: False)
    assert held[0][0] == 'not_sent' and local == [] and len(calls) == 3, held
    assert not rows(led, 'cloud_usage_disposition')


def test_a_held_chunk_is_sent_once_a_person_resumes_the_cloud(cloud, monkeypatch):
    import cloud_policy
    led, cfg, job, _ = cloud
    calls, credit = _paid_first_chunk_then_credit_stop(led, cfg, job, monkeypatch)
    fallback, local = _recording_fallback()
    _chunks(led, cfg, job, fallback, [CHUNK_TWO])   # a local-lane pass during the stop
    credit[0] = False
    cloud_policy.resume(led)
    resumed = _chunks(led, cfg, job, fallback, [CHUNK_TWO])
    assert resumed == [('returned', CLOUD_ANSWER)] and local == [] and len(calls) == 3, resumed


def test_a_request_replaced_during_an_auth_stop_is_not_bought_again_after_resume(cloud, monkeypatch):
    """A key fixed and the cloud resumed: the request local work already replaced during the
    stop is never sent again, and its member keeps the local path."""
    import cloud_policy
    led, cfg, job, _ = cloud
    _member_targets(led, job)
    calls = []

    def request(self, method, body, timeout, **kw):
        calls.append(body)
        return PLAIN_400

    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', request)
    with legacy_cloud_routes():
        try:
            _chat(led, cfg, job, None)
        except Exception:   # the outcome is reported by the rows below
            pass
    # A stop an earlier version latched on the provider-neutral circuit holds the same way.
    cloud_circuit.record_circuit_result(led, AnthropicError('auth_error'), kind='cloud_circuit')
    assert _stop(led) == 'auth_error' and len(calls) == 1
    answer, local = _local_lane(led, cfg, job)
    assert answer == LOCAL_ANSWER and local == [PROMPT]
    assert len(rows(led, 'cloud_usage_disposition')) == 1
    cloud_policy.resume(led)
    answer, local = _local_lane(led, cfg, job)
    assert answer == LOCAL_ANSWER and local == [PROMPT]
    assert len(calls) == 1 and len(rows(led, 'cloud_usage_reserve')) == 1
    assert len(rows(led, 'cloud_usage_disposition')) == 1
