"""A summary the cloud refuses is planned again for the local model before it is asked.

Fully synthetic: a temp DB, a refused cloud unit and a stub for the local model."""
import json
import time
from types import SimpleNamespace

import pytest

import anthropic_client
import cloud_inference
import semantic_llm
import semantic_runtime as runtime
import semantic_store
import semantic_summary_chunks as chunks
import semantic_transport as transport
from semantic_cloud_testkit import cloud as cloud, direct, rows
from semantic_testkit import wire_prompt_text
from test_cloud_response_recovery import legacy_cloud_routes
from test_summary_parts import _answer, _bundle, _facts, _full_slot as _full_slot, _numbers


def _at_bound(numbers):
    """An answer that fills the claims bound: a part of several facts is split, one fact is kept."""
    answer = json.loads(_answer(numbers))
    answer["claims"] = [answer["claims"][i % len(numbers)] for i in range(len(numbers) + chunks.CLAIMS_EXTRA)]
    return json.dumps(answer, ensure_ascii=False)


def _cloud_selected():
    return transport._job_model.set(SimpleNamespace(
        selection={"provider": "anthropic", "max_tokens": 8192}, model="synthetic-cloud"))


def _switch_before_answer():
    """What backlog_inference does when the cloud refuses a summary part that can be planned again."""
    transport._job_model.set(None)
    error = runtime.LLMNotSent("cloud_superseded_local")
    error.unsent = error.restart_local = True
    raise error


@pytest.fixture
def refused(cloud, monkeypatch):
    """The real routing of one summary whose every cloud send is refused before it leaves."""
    led, cfg, job, calls = cloud
    monkeypatch.setattr(transport, "load_config", lambda *args: cfg)
    bundle = semantic_store.thread_bundle(led.db, 1, 1, [1])
    state = SimpleNamespace(led=led, bundle=bundle, attempts=0, calls=calls,
                            error=lambda: cloud_inference.CloudFallback("cloud_send_blocked"))

    def refuse(provider, *args, **kwargs):
        state.attempts += 1
        raise state.error()

    monkeypatch.setattr(cloud_inference.CloudInferenceUnit, "__call__", refuse)

    def route(local, **kwargs):
        return transport.backlog_inference(led, cfg, job, time.monotonic() + 120, lambda: True, direct,
                                           local_fallback=local, **kwargs)

    def store(fp):
        return chunks.PartStore(led, 1, 1, fp, "synthetic-policy", bundle["members"][0]["revision"])

    def passes(fp, facts, *, cloud_first, per_pass=2, limit=60):
        """Run passes of ``per_pass`` local calls until the summary is written; the prompts per pass."""
        log = []
        while len(log) < limit:
            sent = []
            log.append(sent)

            def local(prompt, max_tokens=None):
                if len(sent) >= per_pass:
                    raise runtime.RuntimeBudgetShort("next_call")
                sent.append(prompt)
                transport._record_inference("local")
                return _at_bound(_numbers(prompt))

            try:
                if cloud_first:
                    with legacy_cloud_routes(), transport.inference_targets("synthetic"), route(local) as chat:
                        transport.set_inference_target(1, "summary")
                        assert transport.inference_provider() == "anthropic"
                        summary = semantic_llm.summarize(chat, bundle, 1, facts, {}, part_store=store(fp))
                else:
                    summary = semantic_llm.summarize(local, bundle, 1, facts, {}, part_store=store(fp))
            except runtime.RuntimeBudgetShort:
                continue
            return summary, log
        pytest.fail("the summary never finished")

    state.route, state.store, state.passes = route, store, passes
    return state


def test_refused_passes_ask_what_local_passes_ask_and_never_twice(refused):
    facts = _facts(40)
    local_summary, local_log = refused.passes("local", facts, cloud_first=False)
    summary, log = refused.passes("refused", facts, cloud_first=True)
    assert log == local_log and len(log) > 2
    asked = [tuple(_numbers(prompt)) for sent in log for prompt in sent]
    assert len(asked) == len(set(asked)) and max(map(len, asked)) == 14
    assert summary == local_summary
    assert {n for claim in summary["claims"] for n in claim["fact_refs"]} == set(range(40))
    # one refusal per pass: after the switch the rest of the pass goes to the local model directly
    assert 0 < refused.attempts <= len(log)
    assert not refused.calls and not rows(refused.led, "cloud_usage_reserve")


def test_answers_stored_by_earlier_passes_are_reused_and_old_markers_kept(refused):
    """Passes that answered cloud-sized parts locally left one-fact answers; they are not asked again."""
    facts = _facts(40)
    old = []

    def answered_in_place(prompt, max_tokens=None):
        if len(old) % 8 == 7:
            old.append(None)
            raise runtime.RuntimeBudgetShort("next_call")
        transport._job_model.set(None)
        transport._record_inference("local")
        old.append(tuple(_numbers(prompt)))
        return _at_bound(old[-1])

    for _ in range(2):
        token = _cloud_selected()
        try:
            with pytest.raises(runtime.RuntimeBudgetShort):
                semantic_llm.summarize(answered_in_place, refused.bundle, 1, facts, {},
                                       part_store=refused.store("mixed"))
        finally:
            transport._job_model.reset(token)
    singles = {part for part in old if part is not None and len(part) == 1}
    before = [tuple(row) for row in rows(refused.led, chunks.KIND_SUMMARY_CHUNK)]
    assert singles and old.count(tuple(range(40))) == 2
    _summary, log = refused.passes("mixed", facts, cloud_first=True)
    asked = [tuple(_numbers(prompt)) for sent in log for prompt in sent]
    assert not singles & set(asked) and len(asked) == len(set(asked))
    after = [tuple(row) for row in rows(refused.led, chunks.KIND_SUMMARY_CHUNK)]
    assert set(before) <= set(after)


def test_a_switch_discards_what_the_cloud_answered_and_plans_again(tmp_path):
    db, bundle = _bundle(tmp_path)
    token = _cloud_selected()
    try:
        facts = _facts(80)
        cloud_asked, local_asked, parts = [], [], [("earlier", "kept")]

        def llm(prompt, max_tokens=None):
            numbers = _numbers(prompt)
            if transport.inference_provider() != "local":
                cloud_asked.append(numbers)
                if len(cloud_asked) == 2:
                    _switch_before_answer()
                transport._record_inference("anthropic")
                return _answer(numbers).replace("合成の要約", "合成クラウド")
            local_asked.append(numbers)
            transport._record_inference("local")
            return _answer(numbers)

        with transport.trace_inference() as observed:
            summary = semantic_llm.summarize(llm, bundle, 1, facts, {}, parts_out=parts)
        plan = chunks.plan_parts(facts, 14)
        assert cloud_asked == [list(range(67)), list(range(67, 80))]
        assert local_asked == plan and observed == ["local"] * len(plan)
        assert [claim["text"] for claim in summary["claims"]] == [f"合成の要約{n}" for n in range(80)]
        assert parts[0] == ("earlier", "kept") and [part for part, _digest in parts[1:]] == plan
    finally:
        transport._job_model.reset(token)
        db.close()


@pytest.mark.parametrize("fixed", [{"single_part": True}, {"parts": [[0, 1], [2]]}])
def test_fixed_parts_are_answered_in_place(refused, fixed):
    local = []

    def answer(prompt, max_tokens=None):
        local.append(_numbers(prompt))
        transport._record_inference("local")
        return _answer(local[-1])

    with legacy_cloud_routes(), transport.inference_targets("synthetic"), refused.route(answer) as chat:
        transport.set_inference_target(1, "summary")
        summary = semantic_llm.summarize(chat, refused.bundle, 1, _facts(3), {}, **fixed)
    assert local == fixed.get("parts", [[0, 1, 2]]) and refused.attempts == 1
    assert [claim["fact_refs"] for claim in summary["claims"]] == [[0], [1], [2]]


@pytest.mark.parametrize("case", ["plain", "still_cloud", "fixed", "again"])
def test_other_refusals_still_stop_the_summary(tmp_path, case):
    db, bundle = _bundle(tmp_path)
    token = _cloud_selected()
    asked = []

    def llm(prompt, max_tokens=None):
        asked.append(_numbers(prompt))
        if case != "still_cloud":
            transport._job_model.set(None)
        error = runtime.LLMNotSent("cloud_superseded_local")
        error.restart_local = case != "plain"
        raise error

    try:
        with pytest.raises(runtime.LLMNotSent, match="cloud_superseded_local"):
            semantic_llm.summarize(llm, bundle, 1, _facts(3), {}, single_part=case == "fixed")
        assert len(asked) == (2 if case == "again" else 1)
    finally:
        transport._job_model.reset(token)
        db.close()


@pytest.mark.parametrize("error", [lambda: cloud_inference.CloudFallback("cloud_send_blocked"),
                                   lambda: cloud_inference.CloudBusy("synthetic_busy")])
@pytest.mark.parametrize("replan", [True, False])
def test_the_route_hands_a_replannable_part_back_before_the_local_call(refused, error, replan):
    refused.error = error
    local = []

    def answer(prompt, max_tokens=None):
        local.append(prompt)
        return '{"claims": []}'

    with legacy_cloud_routes(), transport.inference_targets("synthetic"), refused.route(answer) as chat:
        transport.set_inference_target(1, "summary")
        with transport.summary_request(system=None, schema=None, replan=replan):
            if replan:
                with pytest.raises(runtime.LLMNotSent, match="cloud_superseded_local") as restart:
                    chat("synthetic cloud-sized part")
                assert restart.value.restart_local is True and restart.value.unsent is True and local == []
            else:
                assert chat("synthetic cloud-sized part") == '{"claims": []}'
            assert transport.inference_provider() == "local"
            assert chat("synthetic local part") == '{"claims": []}'
    assert local == ([] if replan else ["synthetic cloud-sized part"]) + ["synthetic local part"]
    assert refused.attempts == 1


@pytest.mark.parametrize("lane", ["cloud_only", "cloud_prefix"])
def test_a_route_without_a_local_path_refuses_as_before(refused, lane):
    local = None if lane == "cloud_only" else lambda *args, **kwargs: pytest.fail("local model asked")
    with legacy_cloud_routes(), transport.inference_targets("synthetic"), \
            refused.route(local, fallback_current=lambda mid: lane == "cloud_only") as chat:
        transport.set_inference_target(1, "summary")
        with transport.summary_request(system=None, schema=None, replan=True), \
                pytest.raises(runtime.LLMNotSent) as stopped:
            chat("synthetic cloud-sized part")
        assert transport.inference_provider() == "anthropic"
    assert stopped.value.stage == ("cloud_not_sent" if lane == "cloud_only" else transport.LOCAL_REFUSED_STAGE)
    assert getattr(stopped.value, "restart_local", False) is False


def test_a_refused_facts_request_is_still_answered_in_place(refused):
    """Only an ended facts request restarts its stage; a refused fresh one goes to the local model."""
    local = []

    def answer(prompt, max_tokens=None):
        local.append(prompt)
        return '{"facts": []}'

    with legacy_cloud_routes(), transport.inference_targets("synthetic"), \
            refused.route(answer, restart_facts=True) as chat:
        transport.set_inference_target(1)
        assert chat("synthetic facts prompt") == '{"facts": []}'
        assert transport.inference_provider() == "local"
    assert local == ["synthetic facts prompt"] and refused.attempts == 1


def test_an_ended_paid_part_is_replaced_by_a_local_plan_across_passes(cloud, monkeypatch):
    """The cloud answered and stored the first part; its period then expires before the second.

    The real refusal and supersede_refused end the paid request with a superseded_local receipt."""
    led, cfg, job, _ = cloud
    monkeypatch.setattr(transport, "load_config", lambda *args: cfg)
    bundle = semantic_store.thread_bundle(led.db, 1, 1, [1])
    facts = _facts(80)
    paid, log, signals = [], [], []

    def request(self, method, body, timeout, **kwargs):
        paid.append(_numbers(wire_prompt_text(body["messages"][0]["content"])))
        return 200, {}, json.dumps({
            "model": body["model"], "stop_reason": "end_turn",
            "content": [{"type": "text", "text": _answer(paid[-1]).replace("合成の要約", "合成クラウド")}],
            "usage": {"input_tokens": 10, "output_tokens": 10}}).encode()

    monkeypatch.setattr(anthropic_client.AnthropicClient, "request", request)

    def run(*, stop_after_paid=False):
        sent = []

        def local(prompt, max_tokens=None):
            if len(sent) >= 10:
                raise runtime.RuntimeBudgetShort("next_call")
            sent.append(tuple(_numbers(prompt)))
            transport._record_inference("local")
            return _at_bound(list(sent[-1]))

        with legacy_cloud_routes(), transport.inference_targets("synthetic"), transport.backlog_inference(
                led, cfg, job, time.monotonic() + 120, lambda: True, direct, local_fallback=local) as chat:
            transport.set_inference_target(1, "summary")

            def ask(prompt, max_tokens=None):
                if stop_after_paid and paid:
                    raise runtime.RuntimeBudgetShort("next_call")
                try:
                    return chat(prompt, max_tokens=max_tokens)
                except runtime.LLMNotSent as error:
                    signals.append((error.stage, getattr(error, "restart_local", False),
                                    len(rows(led, "cloud_usage_disposition"))))
                    raise

            store = chunks.PartStore(led, 1, 1, "paid", "synthetic-policy", bundle["members"][0]["revision"])
            try:
                with transport.trace_inference() as observed:
                    return semantic_llm.summarize(ask, bundle, 1, facts, {}, part_store=store), observed
            except runtime.RuntimeBudgetShort:
                return None
            finally:
                log.append(sent)

    kinds = ("cloud_usage_reserve", "cloud_usage_result", chunks.KIND_SUMMARY_CHUNK)
    assert run(stop_after_paid=True) is None
    before = {kind: [tuple(row) for row in rows(led, kind)] for kind in kinds}
    assert paid == [list(range(67))] and log == [[]] and [len(before[kind]) for kind in kinds] == [1, 1, 1]
    cfg["cloud_llm"]["until"] = "2000-01-01T00:00:00+00:00"
    done = None
    while done is None and len(log) < 40:
        done = run()
    assert done is not None and len(log) > 3
    summary, observed = done
    # the first refusal already ended the paid request, and the part went back to the planner
    assert signals[0] == ("cloud_superseded_local", True, 1)
    ended, = [json.loads(row["meta"]) for row in rows(led, "cloud_usage_disposition")]
    reservation, = [json.loads(row["meta"]) for row in rows(led, "cloud_usage_reserve")]
    assert (ended["reservation_id"], ended["disposition"]) == (reservation["reservation_id"], "superseded_local")
    asked = [part for sent in log for part in sent]
    assert max(map(len, asked)) == 14 and len(asked) == len(set(asked))
    assert all(set(before[kind]) <= {tuple(row) for row in rows(led, kind)} for kind in kinds)
    assert set(observed) == {"local"} and len(paid) == 1
    assert all(claim["text"].startswith("合成の要約") for claim in summary["claims"])
    assert {n for claim in summary["claims"] for n in claim["fact_refs"]} == set(range(80))
