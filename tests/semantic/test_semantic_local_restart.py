"""A member whose cloud facts request ended for good is redone locally from its first chunk.

The invariant under test: one member's facts are never part cloud, part local. Fully
synthetic fixtures and a temp DB; the provider's HTTP boundary and the local model are stubs."""
import json
import re
import time
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import anthropic_client
import cloud_circuit
import cloud_usage_record
import semantic_assembly
import semantic_drain
import semantic_extraction as extraction
import semantic_job_assessment as assessment
import semantic_job_processor
import semantic_policy
import semantic_runtime as runtime
import semantic_store
import semantic_transport as transport
import semantic_unsent_defers
from semantic_cloud_testkit import cloud as cloud, direct, rows, snapshot
from semantic_testkit import NO_FACTS, _llm_v2, _med_fact, _message, _PassJev, wire_prompt_text
from test_cloud_response_recovery import legacy_cloud_routes
from test_semantic_cloud import _member_targets
from test_semantic_cloud_supersede import STALE_AGE, _dispositions, _member_reservation
from test_semantic_payment_stop_local import CREDIT_400

DRUG_QUOTE = 'アムロジピン5mgを継続'
# Long enough for three extraction chunks; every sentence differs, so every prompt does too.
BODY = DRUG_QUOTE + 'します。' + ''.join(f'架空の連絡その{n:04d}です。' for n in range(500))
LAST = 'その0499です'
FINANCIAL = ('cloud_usage_reserve', 'cloud_usage_result')


def _core(prompt):
    """The chunk a facts prompt asks about, without its reference context; None for another prompt."""
    text = wire_prompt_text(prompt)
    found = None if '要約器' in text else re.search(r'<<<\n(.*?)\n>>>', text, re.S)
    return found.group(1) if found else None


def _answer(prompt):
    text, core = wire_prompt_text(prompt), _core(prompt)
    if core is None:
        return _llm_v2(text)
    found = DRUG_QUOTE in core
    if '原子事実抽出器' in text:
        facts = [_med_fact('アムロジピン', DRUG_QUOTE, 'continue')] if found else []
        return json.dumps({'facts': facts, 'category_presence': dict(
            NO_FACTS, **({'medication': 'one'} if found else {}))}, ensure_ascii=False)
    return json.dumps({'facts': [{
        'statement': DRUG_QUOTE, 'kind': 'medication_event', 'status': 'planned', 'polarity': 'affirmed',
        'evidence_quote': DRUG_QUOTE}] if found else []}, ensure_ascii=False)


class _Member:
    """The synthetic member, its job and the two lanes that may serve it."""

    def __init__(self, cloud, monkeypatch, failure=None):
        self.led, self.cfg, _, _ = cloud
        self.led.save_messages([_message(body=BODY)])
        self.led.semantic_seed(1, [1], {'source': 'history_import'})
        snapshot(self.led)
        self.job = dict(self.led.db.execute(
            "SELECT * FROM fetch_jobs WHERE kind='semantic' ORDER BY job_id DESC LIMIT 1").fetchone())
        self.scfg = semantic_drain.runtime_config(self.cfg)[0]
        bundle = semantic_store.thread_bundle(self.led.db, 1, 1, [1])
        self.member, self.fp = bundle['members'][0], bundle['source_fingerprint']
        self.calls, self.local, self.failure = [], [], failure
        manifest = semantic_assembly.build_manifest(self.member['body_original'], self.fp, 3000)
        assert len(semantic_assembly.manifest_specs(manifest)) == 3

        def request(client, method, body, timeout, **kwargs):
            self.calls.append(body)
            content = body['messages'][0]['content']
            if self.failure is not None and LAST in (_core(content) or ''):
                return self.failure
            return 200, {}, json.dumps({
                'model': body['model'], 'stop_reason': 'end_turn',
                'content': [{'type': 'text', 'text': _answer(content)}],
                'usage': {'input_tokens': 10, 'output_tokens': 10}}).encode()

        monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', request)

    def answer_locally(self, prompt, **kwargs):
        self.local.append(_core(prompt))
        transport._record_inference('local')     # the same trace llm_chat leaves
        return _answer(prompt)

    def _lane(self, local):
        return transport.backlog_inference(
            self.led, self.cfg, self.job, time.monotonic() + 600, lambda: True, direct, local_fallback=local,
            fallback_current=lambda mid: semantic_job_processor.local_fallback_allowed(
                self.led.db, 1, mid, self.fp), restart_facts=True)

    def _generation(self):
        return transport.inference_targets(runtime.execution_generation(self.scfg))

    def pay(self):
        """The cloud lane's own extraction, as far as the provider answers it."""
        with legacy_cloud_routes(), self._generation(), self._lane(None) as chat:
            transport.set_inference_target(1)
            return extraction.extract_facts_v2(chat, self.member, ledger=self.led, project_id=1,
                                               source_fingerprint=self.fp)

    def lose_last_result(self, *, age=STALE_AGE):
        """The newest request's result never arrived, so neither did what it stored; the request
        is ``age`` seconds old."""
        reservation = json.loads(rows(self.led, 'cloud_usage_reserve')[-1]['meta'])
        rid = reservation['reservation_id']
        with self.led.db:
            self.led.db.execute("DELETE FROM artifacts WHERE kind='cloud_usage_result' "
                                "AND json_extract(meta,'$.reservation_id')=?", (rid,))
            self.led.db.execute("DELETE FROM artifacts WHERE kind=? AND "
                                "json_extract(meta,'$.provider_provenance.reservation_id')=?",
                                (extraction.KIND_CHUNK_V2, rid))
            self.led.db.execute("UPDATE artifacts SET created_at=created_at-? WHERE kind='cloud_usage_reserve' "
                                "AND json_extract(meta,'$.reservation_id')=?", (age, rid))
        return reservation

    def facts(self, local, *, open_route=True):
        """The job's real fact stage of the member in one lane; returns its control and the run."""
        run = SimpleNamespace(
            ledger=self.led, scfg=self.scfg, pid=1, fp=self.fp, policy=semantic_policy.policy_fingerprint(self.scfg),
            jev_client=None, jev_skip=None, activate_skip=None, shadow_stats=None, deadline=time.monotonic() + 600,
            fact_source=self.scfg['fact_source'], diagnostics=semantic_drain._job_diagnostics(),
            facts_by_target={}, v2_docs_by_target={}, held_member_targets={},
            incomplete=False, resource_wait=False, retryable_failure=False, hard_fail=False)
        with legacy_cloud_routes() if open_route else nullcontext():
            with self._generation(), self._lane(local) as chat:
                run.llm_fn = chat
                transport.set_inference_target(1)
                control, _ = assessment._target_facts(run, self.member, 1)
        return control, run

    def process(self, *, cloud_only):
        diagnostics = semantic_drain._job_diagnostics()
        with legacy_cloud_routes():
            status = semantic_drain._process_job(
                self.led, self.scfg, self.job, _PassJev(), self.answer_locally, time.monotonic() + 900,
                lane='backlog', diagnostics=diagnostics, cloud_transport=direct, cloud_only=cloud_only)
        return status, diagnostics

    def receipts(self):
        return [tuple(row) for kind in FINANCIAL for row in rows(self.led, kind)]

    def dispositions(self):
        return [json.loads(row['meta']) for row in rows(self.led, 'cloud_usage_disposition')]

    def chunk_providers(self, kind):
        return [json.loads(row['meta'])['provider_provenance']['provider'] for row in rows(self.led, kind)]

    def document_providers(self, kind):
        return [json.loads(row['meta'])['provider_provenance']['providers'] for row in rows(self.led, kind)]

    def assert_all_local(self):
        """Both extractors ran whole on the local model; the paid chunks stay stored, unused."""
        assert self.chunk_providers(extraction.KIND_CHUNK_V2) == ['anthropic', 'anthropic', 'local', 'local', 'local']
        assert self.chunk_providers(extraction.KIND_CHUNK) == ['local', 'local', 'local']
        assert self.document_providers(semantic_policy.KIND_FACTS_V2) == [['local']]
        assert self.document_providers(semantic_policy.KIND_FACTS) == [['local']]


@pytest.fixture
def member(cloud, monkeypatch):
    return _Member(cloud, monkeypatch)


def _paid_two_of_three(member, *, age=STALE_AGE):
    """Two answered chunks and a third request whose answer never arrived."""
    assert member.pay()['completed_chunks'] == [0, 1, 2] and len(member.calls) == 3
    missing = member.lose_last_result(age=age)
    assert member.chunk_providers(extraction.KIND_CHUNK_V2) == ['anthropic', 'anthropic']
    return missing


@pytest.mark.parametrize('open_route', [True, False])
def test_two_paid_chunks_and_an_ended_third_are_redone_locally_from_the_first(member, open_route):
    missing = _paid_two_of_three(member)
    before = member.receipts()
    control, run = member.facts(member.answer_locally, open_route=open_route)
    assert control is None and run.held_member_targets == {}
    # three chunks for each of the two extractors, each asked once
    assert len(member.local) == 6 and len(set(member.local)) == 3
    member.assert_all_local()
    assert len(member.calls) == 3 and member.receipts() == before
    ended = member.dispositions()
    assert len(ended) == 3 and {row['disposition'] for row in ended} == {'superseded_local'}
    assert [row['supersede_reason'] for row in ended if row['reservation_id'] == missing['reservation_id']] == [
        'result_missing_stale']


def test_an_account_stop_redoes_the_member_locally_under_the_same_proof(cloud, monkeypatch):
    member = _Member(cloud, monkeypatch, failure=CREDIT_400)
    assert member.pay()['completed_chunks'] == [0, 1] and len(member.calls) == 3
    assert cloud_circuit.account_stop(member.led, 'anthropic') == 'payment_required'
    before = member.receipts()
    control, _ = member.facts(member.answer_locally)
    assert control is None and len(member.local) == 6
    member.assert_all_local()
    assert len(member.calls) == 3 and member.receipts() == before and len(member.dispositions()) == 3


def test_an_interrupted_restart_reuses_its_finished_local_chunks(member):
    _paid_two_of_three(member)

    def busy_at_the_end(prompt, **kwargs):
        if LAST in _core(prompt):
            raise runtime.LLMNotSent('llm_turn_busy')
        return member.answer_locally(prompt, **kwargs)

    with pytest.raises(runtime.LLMNotSent, match='llm_turn_busy'):
        member.facts(busy_at_the_end)
    assert len(member.local) == 2 and len(member.dispositions()) == 3
    del member.local[:]
    control, _ = member.facts(member.answer_locally)
    # the third chunk of the first extractor, then the second extractor
    assert control is None and len(member.local) == 4 and LAST in member.local[0]
    member.assert_all_local()
    assert len(member.calls) == 3 and len(member.dispositions()) == 3


def test_a_late_answer_is_settled_but_never_adopted(member):
    missing = _paid_two_of_three(member)
    member.facts(member.answer_locally)
    del member.local[:]
    settled = len(member.receipts())
    cloud_usage_record.record_result(member.led, missing, {
        'model': missing['model'], 'request_fp': missing['request_fp'],
        'usage': {'input_tokens': 10, 'output_tokens': 2}, 'http_class': 'http_200',
        'request_id': 'req_synthetic', 'error_kind': None})
    assert len(member.receipts()) == settled + 1
    control, _ = member.facts(member.answer_locally)
    assert control is None and member.local == []      # the stored local documents answer
    member.assert_all_local()
    assert len(member.calls) == 3 and len(member.dispositions()) == 3


def test_an_ended_request_without_a_source_binding_also_restarts_the_stage(cloud):
    """A request from before the source binding ends, yet no receipt names the member's source.

    The stage that selected the cloud still may hold cloud chunks, so the prompt that met the
    ended request is never answered locally in place."""
    led, cfg, job, calls = cloud
    _member_targets(led, job)
    _member_reservation(led, cfg, job, 'synthetic member prompt', age=STALE_AGE)
    local = []

    def answer(prompt, timeout=None):
        local.append(prompt)
        return '{"facts": []}'

    with transport.inference_targets('synthetic-gen'), transport.backlog_inference(
            led, cfg, job, time.monotonic() + 120, lambda: True, direct, local_fallback=answer,
            restart_facts=True) as chat:
        transport.set_inference_target(2)
        with pytest.raises(runtime.LLMNotSent, match='cloud_superseded_local') as restart:
            chat('synthetic member prompt')
        assert restart.value.restart_local is True and local == []
        assert transport.facts_restarted_at(led.db, 1, 2) is None
        transport.set_inference_target(2)
        assert transport.inference_model() == transport.scoped_local_model()
        assert chat('synthetic first prompt') == '{"facts": []}'
    assert local == ['synthetic first prompt'] and not calls and len(_dispositions(led)) == 1


def test_a_young_missing_result_still_holds_the_member(member):
    _paid_two_of_three(member, age=0)
    control, run = member.facts(member.answer_locally)
    assert control == assessment.NEXT and run.held_member_targets == {1: 'cloud_unit_unresolved'}
    assert member.local == [] and member.dispositions() == [] and len(member.calls) == 3


def test_the_cloud_only_lane_hands_the_member_over_without_counting_a_hold(member):
    _paid_two_of_three(member)
    for _ in range(2):       # the pass that ends the requests, and one that finds them ended
        status, diagnostics = member.process(cloud_only=True)
        assert status in ('deferred', 'deferred_backoff')
        assert diagnostics['code'] == 'cloud_superseded_local'
        assert diagnostics['unsent_settled'] is False and 'unsent_parked' not in diagnostics
        assert not semantic_unsent_defers.counted(status, diagnostics)
        assert member.local == [] and len(member.calls) == 3 and len(member.dispositions()) == 3
    control, _ = member.facts(member.answer_locally)
    assert control is None and len(member.local) == 6
    member.assert_all_local()


def test_the_real_job_redoes_the_facts_without_any_new_facts_send(member):
    _paid_two_of_three(member)
    _status, diagnostics = member.process(cloud_only=False)
    assert 1 not in (diagnostics.get('held_target_codes') or {})
    assert len([core for core in member.local if core is not None]) == 6
    member.assert_all_local()
    # a later phase may still use the cloud; the member's facts never do
    assert len([body for body in member.calls if _core(body['messages'][0]['content']) is not None]) == 3


def test_a_summary_that_ended_over_cloud_facts_stays_held(member, monkeypatch):
    """All facts were answered by the cloud and only the summary request ended: unchanged hold."""
    assert member.pay()['extraction_complete'] and len(member.calls) == 3
    prompt = '要約器 synthetic summary prompt'
    monkeypatch.setattr(anthropic_client.AnthropicClient, 'request', lambda *args, **kwargs: (200, {}, json.dumps({
        'model': anthropic_client.MODEL, 'stop_reason': 'end_turn',
        'content': [{'type': 'text', 'text': '{"claims": []}'}],
        'usage': {'input_tokens': 10, 'output_tokens': 10}}).encode()))
    with legacy_cloud_routes(), member._generation(), member._lane(None) as chat:
        transport.set_inference_target(1, 'summary')
        chat(prompt)
    summary = member.lose_last_result()
    with legacy_cloud_routes(), member._generation(), member._lane(member.answer_locally) as chat:
        transport.set_inference_target(1, 'summary')
        with pytest.raises(runtime.LLMNotSent, match=transport.LOCAL_REFUSED_STAGE) as refused:
            chat(prompt)
    assert refused.value.parked is True and member.local == []
    assert [row['reservation_id'] for row in member.dispositions()] == [summary['reservation_id']]
    assert transport.facts_restarted_at(member.led.db, 1, 1) is None
    assert not semantic_job_processor.local_fallback_allowed(member.led.db, 1, 1, member.fp)
