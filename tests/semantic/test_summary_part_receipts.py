"""Paid summary parts resume only with their own settled synthetic requests."""
import json
import time
from contextlib import nullcontext

import pytest

import anthropic_client
import cloud_usage_record
import semantic_runtime
import semantic_store
import semantic_summary_chunks as chunks
import semantic_transport as transport
from semantic_cloud_testkit import cloud as cloud, direct, rows
from semantic_summary_stages import _summarize_observed, _summary_row_receipt
from semantic_testkit import wire_prompt_text
from test_cloud_response_recovery import legacy_cloud_routes
from test_summary_parts import _answer, _facts, _numbers


@pytest.fixture
def paid_parts(cloud, monkeypatch, tmp_path):
    led, cfg, job, calls = cloud
    monkeypatch.setattr(transport, "load_config", lambda *args: cfg)
    monkeypatch.setattr(transport, "HOME", str(tmp_path))
    bundle = semantic_store.thread_bundle(led.db, 1, 1, [1])

    def request(self, method, body, timeout, **kwargs):
        numbers = _numbers(wire_prompt_text(body["messages"][0]["content"]))
        calls.append(numbers)
        return 200, {}, json.dumps({
            "model": body["model"], "stop_reason": "end_turn",
            "content": [{"type": "text", "text": _answer(numbers)}],
            "usage": {"input_tokens": 10, "output_tokens": 10}}).encode()

    monkeypatch.setattr(anthropic_client.AnthropicClient, "request", request)

    def run(*, interrupt=False, repair=False, replay=False, fallback=None, split=False, persist=True):
        store = chunks.PartStore(led, 1, 1, bundle["source_fingerprint"], "synthetic-policy",
                                 bundle["members"][0]["revision"], publication_mode="shadow")
        route = nullcontext() if replay else legacy_cloud_routes()
        with route, transport.inference_targets("synthetic"), \
                transport.backlog_inference(led, cfg, job, time.monotonic() + 120, lambda: True, direct) as chat:
            transport.set_inference_target(1, "summary")

            def ask(prompt, max_tokens=None):
                if fallback is not None and calls:
                    return fallback(prompt)
                if replay:
                    pytest.fail("restored part reached the model")
                if interrupt and _numbers(prompt)[0] > 0:
                    raise semantic_runtime.RuntimeBudgetShort("synthetic_interrupt")
                return chat(prompt, max_tokens=max_tokens)

            count = 4 if split else 2
            summary, producer = _summarize_observed(
                ask, bundle, 1, _facts(count), {}, parts=None if split else [[0], [1]],
                part_store=store if persist else None,
                format_repair="claims_not_list" if repair else False)
            assert [claim["fact_refs"] for claim in summary["claims"]] == [[i] for i in range(count)]
            if fallback is not None:
                assert producer["providers"] == ["local"]
                return summary
            return _summary_row_receipt(producer)["requests"]

    return run


@pytest.mark.parametrize("repair", [False, True])
def test_resume_pays_only_for_missing_part_then_plain_replay_is_free(cloud, paid_parts, repair):
    led, _, _, calls = cloud
    with pytest.raises(semantic_runtime.RuntimeBudgetShort, match="synthetic_interrupt"):
        paid_parts(interrupt=True)
    assert calls == [[0]]
    assert len(rows(led, "cloud_usage_reserve")) == len(rows(led, "cloud_usage_result")) == 1
    requests = paid_parts(repair=repair)
    assert paid_parts(replay=True) == requests
    assert calls == [[0], [1]]
    reservations = [json.loads(row["meta"]) for row in rows(led, "cloud_usage_reserve")]
    assert len(reservations) == len(set(requests)) == 2
    assert set(requests) == {r["reservation_id"] for r in reservations}
    results = rows(led, "cloud_usage_result")
    assert len(results) == 2 and all(float(json.loads(r["meta"])["cost_usd"]) > 0 for r in results)


@pytest.mark.parametrize("reject", [False, True])
@pytest.mark.parametrize("mode", ["resume", "same_pass", "without_store"])
def test_local_replacement_discards_earlier_cloud_answers(cloud, paid_parts, monkeypatch, reject, mode):
    led, _, _, calls = cloud
    if reject:
        cap = chunks.FRAME_TOKENS + chunks.LIMITATION_TOKENS + 2 * chunks.TOKENS_PER_FACT
        monkeypatch.setattr(transport, "summary_output_cap", lambda **kwargs: cap)
    if mode == "resume":
        with pytest.raises(semantic_runtime.RuntimeBudgetShort):
            paid_parts(interrupt=True, split=reject)
    local_calls = []

    def replace(prompt):
        if not local_calls:
            reservation = json.loads(rows(led, "cloud_usage_reserve")[0]["meta"])
            with led.db:
                led.db.execute("BEGIN IMMEDIATE")
                cloud_usage_record.record_disposition_tx(
                    led, reservation, cloud_usage_record.SUPERSEDED_LOCAL, reason="cloud_lost")
        transport._job_model.set(None)
        transport._record_inference("local")
        local_calls.append(_numbers(prompt))
        if reject and len(local_calls) == 1:
            raise semantic_runtime.LLMRejected("context")
        return _answer(local_calls[-1]).replace("合成の要約", "合成ローカル")

    summary = paid_parts(fallback=replace, split=reject, persist=mode != "without_store")
    assert local_calls == ([[2, 3], [2], [3], [0, 1]] if reject else [[1], [0]])
    assert all(c["text"].startswith("合成ローカル") for c in summary["claims"])
    assert calls == ([[0, 1]] if reject else [[0]])
    assert len(rows(led, "cloud_usage_reserve")) == 1


@pytest.mark.parametrize("damage", ["other_part", "legacy_other_part", "missing_result", "rejected", "edited"])
def test_unproven_part_holds_without_resending(cloud, paid_parts, damage):
    led, _, _, calls = cloud
    paid_parts()
    first, second = sorted(rows(led, chunks.KIND_SUMMARY_CHUNK), key=lambda r: r["artifact_id"])
    a, b = [json.loads(row["meta"]) for row in rows(led, "cloud_usage_reserve")]
    assert a["owner"] == b["owner"]
    with led.db:
        if damage == "rejected":
            led.db.execute("BEGIN IMMEDIATE")
            cloud_usage_record.record_validation_failure_tx(led, b, failure_reason="json_object_invalid")
        elif damage == "edited":
            led.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                           (json.dumps({"claims": [], "limitations": []}), second["artifact_id"]))
        elif damage != "missing_result":
            # The earlier reservation also passes the artifact ordering check.
            meta = json.loads(second["meta"])
            if damage == "legacy_other_part":
                meta.pop("paid_part_binding")
            meta["inference_requests"] = json.loads(first["meta"])["inference_requests"]
            led.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                           (json.dumps(meta), second["artifact_id"]))
        else:
            led.db.execute("DELETE FROM artifacts WHERE kind='cloud_usage_result'")
    with pytest.raises(semantic_runtime.LLMNotSent, match="cloud_unit_unresolved"):
        paid_parts(replay=True)
    assert calls == [[0], [1]]
    assert len(rows(led, "cloud_usage_reserve")) == 2
