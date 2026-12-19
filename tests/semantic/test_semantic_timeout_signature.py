"""Injected timeout compatibility is based on keyword support, not parameter name."""
import time

import pytest

import semantic_drain as drain
from semantic_local_jev import LocalJevClient
import semantic_runtime as runtime


def positional_only(prompt, timeout=None, /):
    return prompt


def variadic_positional(prompt, *timeout):
    return prompt


@pytest.mark.parametrize("model", [positional_only, variadic_positional])
def test_non_keyword_timeout_callable_retains_prompt_only_protocol(model):
    assert runtime.accepts_timeout(model) is False
    assert runtime.llm_call(model, "SYNTH", time.monotonic() + 10) == "SYNTH"
    timed, _ = drain._timed_llm(model)
    assert runtime.accepts_timeout(timed) is False
    assert runtime.llm_call(timed, "SYNTH", time.monotonic() + 10) == "SYNTH"


def test_keyword_callable_receives_capped_timeout_and_max_tokens():
    seen = {}

    def model(prompt, timeout=None, max_tokens=None):
        seen.update(timeout=timeout, max_tokens=max_tokens)
        return prompt

    timed, _ = drain._timed_llm(model)
    guarded = runtime.guarded_llm(timed, lambda stage: None, time.monotonic() + 10)
    assert guarded("SYNTH", timeout=3, max_tokens=7) == "SYNTH"
    assert 0 < seen["timeout"] <= 3
    assert seen["max_tokens"] == 7


def test_token_only_model_keeps_its_default_and_positional_cap():
    def model(prompt, *, max_tokens=19):
        return max_tokens

    timed, acc = drain._timed_llm(model)
    assert runtime.accepts_timeout(timed) is False
    assert timed("SYNTH", 7) == 7
    assert runtime.llm_call(timed, "SYNTH", time.monotonic() + 10, max_tokens=None) == 19
    judge = LocalJevClient(llm_fn=timed, model="synthetic", max_tokens=11)
    assert judge._generate("SYNTH", timeout=3) == 11
    assert acc["dispatched"] is True


def test_internal_type_error_is_timed_and_never_retried(monkeypatch):
    calls = []
    clock = [10.0]

    def model(prompt, **options):
        calls.append(options)
        clock[0] += 0.125
        raise TypeError("model failed")

    monkeypatch.setattr(time, "perf_counter", lambda: clock[0])
    timed, acc = drain._timed_llm(model)
    with pytest.raises(TypeError, match="model failed"):
        runtime.llm_call(timed, "SYNTH", time.monotonic() + 60, timeout=2, max_tokens=7)
    assert calls == [{"timeout": 2, "max_tokens": 7}]
    assert acc == {"s": 0.125, "dispatched": True}
