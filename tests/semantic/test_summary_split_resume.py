"""A deferred child resumes without another rejected parent request."""
import json

import pytest

import semantic_llm
import semantic_runtime
import semantic_summary_chunks as chunks
import semantic_transport
from test_summary_parts import _answer, _bundle, _facts, _no_failure, _numbers


@pytest.mark.parametrize("failure", ["length_stop", "long_ceiling", "rejected", "bound"])
def test_split_before_first_child_survives_budget_stop(tmp_path, monkeypatch, failure):
    _no_failure(monkeypatch)
    monkeypatch.setattr(semantic_transport, "summary_output_cap", lambda **kw: 2048)
    db, bundle = _bundle(tmp_path)
    try:
        rev = bundle["members"][0]["revision"]
        facts = _facts(4)
        sent = []
        guards = []

        def run(llm, fp="synthetic", **kwargs):
            store = chunks.PartStore(db, 1, 1, fp, "policy", rev, guards.append)
            return semantic_llm.summarize(llm, bundle, 1, facts, {}, part_store=store, **kwargs)

        def cut(prompt, max_tokens=None):
            sent.append(_numbers(prompt))
            if len(sent) > 1:
                raise semantic_runtime.RuntimeBudgetShort("next_call")
            if failure == "rejected":
                raise semantic_runtime.LLMRejected()
            if failure == "bound":
                answer = json.loads(_answer(sent[-1]))
                answer["claims"][0]["text"] = "a" * chunks.CLAIM_TEXT_MAX
                return json.dumps(answer)
            semantic_transport._failed(failure, {"backend": "local"})
            return None

        with pytest.raises(semantic_runtime.RuntimeBudgetShort):
            run(cut)
        assert sent == [[0, 1, 2, 3], [0, 1]]
        assert guards == ["summary_chunk"]

        def finish(prompt, max_tokens=None):
            sent.append(_numbers(prompt))
            semantic_transport._record_inference("local")
            return _answer(sent[-1])

        sent.clear()
        with semantic_transport.trace_inference() as observed:
            summary = run(finish)
        assert sent == [[0, 1], [2, 3]]
        assert observed == ["local", "local"]
        assert [c["fact_refs"] for c in summary["claims"]] == [[i] for i in range(4)]
        sent.clear()
        run(finish, fp="different")
        run(finish, single_part=True)
        assert sent == [list(range(4)), list(range(4))]
    finally:
        db.close()


def test_normal_retry_resumes_after_successful_format_repair(tmp_path, monkeypatch):
    _no_failure(monkeypatch)
    monkeypatch.setattr(semantic_transport, "summary_output_cap", lambda **kw: 2048)
    db, bundle = _bundle(tmp_path)
    try:
        facts = _facts(15)
        sent = []
        error = {}

        def run(llm, **kwargs):
            store = chunks.PartStore(db, 1, 1, "synthetic", "policy", bundle["members"][0]["revision"])
            return semantic_llm.summarize(llm, bundle, 1, facts, {}, part_store=store, **kwargs)

        def normal(prompt, max_tokens=None):
            sent.append(_numbers(prompt))
            semantic_transport._record_inference("local")
            return "invalid" if 0 in sent[-1] else _answer(sent[-1])

        def repair(prompt, max_tokens=None):
            sent.append(_numbers(prompt))
            if sent[-1] == [14]:
                raise semantic_runtime.RuntimeBudgetShort("next_call")
            semantic_transport._record_inference("local")
            return _answer(sent[-1])

        assert run(normal, error_out=error) is None
        dispatch = semantic_runtime.RepairDispatch(repair)
        with pytest.raises(semantic_runtime.RuntimeBudgetShort) as stopped:
            run(dispatch, format_repair=error["code"])
        assert not dispatch.refundable(stopped.value)
        assert sent == [list(range(14)), list(range(14)), [14]]
        sent.clear()
        summary = run(normal)
        assert sent == [[14]]
        assert [c["fact_refs"] for c in summary["claims"]] == [[i] for i in range(15)]
    finally:
        db.close()


def test_repair_prompt_split_resumes_under_plain_key(tmp_path, monkeypatch):
    _no_failure(monkeypatch)
    monkeypatch.setattr(semantic_transport, "summary_output_cap", lambda **kw: 2048)
    db, bundle = _bundle(tmp_path)
    try:
        facts = _facts(14)
        sent = []
        error = {}

        def run(llm, **kwargs):
            store = chunks.PartStore(db, 1, 1, "synthetic", "policy", bundle["members"][0]["revision"])
            return semantic_llm.summarize(llm, bundle, 1, facts, {}, part_store=store, **kwargs)

        def answer(prompt, max_tokens=None):
            sent.append(_numbers(prompt))
            semantic_transport._record_inference("local")
            return _answer(sent[-1])

        lengths = []
        assert run(lambda prompt: lengths.append(len(prompt))) is None
        bundle["members"][0]["body_original"] += "x" * (11990 - lengths[0])
        assert run(lambda prompt: "invalid", error_out=error) is None

        def repair(prompt, max_tokens=None):
            if sent:
                raise semantic_runtime.RuntimeBudgetShort("next_call")
            return answer(prompt)

        with pytest.raises(semantic_runtime.RuntimeBudgetShort):
            run(repair, format_repair=error["code"])
        assert sent == [list(range(7))]
        assert run(answer) is not None
        assert sent == [list(range(7)), list(range(7, 14))]
        assert run(answer, format_repair=error["code"]) is not None
        assert len(sent) == 2
    finally:
        db.close()
