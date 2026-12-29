"""Shared local-LLM transport/response-metadata adapter tests.

Fake loopback only — no real service is touched.  Canonical acceptance
rejects truncation/empty/malformed output; legacy callers keep their
existing ``{}`` result while recording bounded integrity metadata.
"""
import extract_llm_errors
import extract_llm_provider
import semantic_transport
import extract_schema
import fcntl
import json
import os
import threading
import time
import urllib.error

import pytest

import extract_llm
import local_llm


def _fake_request(payload, *, status=200):
    def send(endpoint, method, body, timeout, deadline=None):
        return status, {}, json.dumps(payload).encode()
    return send


def _response(text, finish="stop", usage=None):
    out = {"choices": [{"message": {"content": text},
                        "finish_reason": finish}]}
    if usage is not None:
        out["usage"] = usage
    return out


def test_chat_returns_text_finish_reason_and_usage():
    response = local_llm.chat(
        "prompt", request_fn=_fake_request(
            _response('{"a": 1}', finish="stop",
                      usage={"prompt_tokens": 5, "completion_tokens": 7,
                             "total_tokens": 12})))
    assert response["status"] == 200
    assert response["text"] == '{"a": 1}'
    assert response["finish_reason"] == "stop"
    assert response["usage"]["total_tokens"] == 12


@pytest.mark.parametrize("body", [
    b'{"choices":[{"message":{"content":"ok"},"finish_reason":"length","finish_reason":"stop"}]}',
    br'{"choices":[{"message":{"content":"\ud800"},"finish_reason":"stop"}]}',
])
def test_chat_rejects_ambiguous_or_unencodable_answers(body):
    error = {}
    assert local_llm.chat("synthetic", request_fn=lambda *args: (200, {}, body), error_out=error) is None
    assert error == {"kind": "protocol"}


def test_format_rejection_marks_ignore_extreme_timestamps(tmp_path, monkeypatch):
    path = tmp_path / "marks.json"
    path.write_text(json.dumps({"large": 10**400, "negative": -10**400, "active": 99, "expired": 90, "future": 101}))
    monkeypatch.setattr(local_llm.time, "time", lambda: 100.0)
    assert local_llm.format_rejection_marks(path, retry_s=10) == {"active": 99}


def test_canonical_acceptance_rejects_length_stop_and_empty():
    assert local_llm.acceptance_error(None) == "transport"
    assert local_llm.acceptance_error(
        {"status": 500, "text": None}) == "http_status"
    assert local_llm.acceptance_error(
        {"status": 200, "text": "", "finish_reason": "stop"}) == "empty"
    assert local_llm.acceptance_error(
        {"status": 200, "text": "  ", "finish_reason": "stop"}) == "empty"
    assert local_llm.acceptance_error(
        {"status": 200, "text": '{"a": 1',
         "finish_reason": "length"}) == "length_stop"
    assert local_llm.acceptance_error(
        {"status": 200, "text": "{}", "finish_reason": "stop"}) is None


@pytest.mark.parametrize("text", [None, "", "  "], ids=["missing", "empty", "blank"])
def test_canonical_length_is_distinct_from_empty_after_the_http_gate(text):
    assert local_llm.acceptance_error(
        {"status": 200, "text": text, "finish_reason": "length"}) == "length_stop"
    assert local_llm.acceptance_error(
        {"status": 500, "text": text, "finish_reason": "length"}) == "http_status"


@pytest.mark.parametrize("finish", [None, "tool_calls", "content_filter", "error", "", True, 1])
def test_canonical_acceptance_requires_explicit_normal_completion(finish):
    response = {"status": 200, "text": '{"synthetic": true}', "finish_reason": finish}
    assert local_llm.acceptance_error(response) == "finish_reason_invalid"


def test_non_loopback_endpoint_and_bad_args_fail_closed():
    with pytest.raises(ValueError, match="local_endpoint_not_allowed"):
        local_llm.chat("p", endpoint="https://example.com/v1/chat")
    with pytest.raises(ValueError, match="prompt_invalid"):
        local_llm.chat("")
    with pytest.raises(ValueError, match="timeout_invalid"):
        local_llm.chat("p", timeout=0)


def test_transport_failure_and_malformed_payloads_return_none():
    assert local_llm.chat(
        "p", request_fn=lambda *a, **k: 1 / 0) is None
    assert local_llm.chat("p", request_fn=_fake_request(
        {"unexpected": True})) is None
    assert local_llm.chat("p", request_fn=_fake_request(
        {"choices": [{"message": {"content": 5}}]})) is None




def test_chat_classifies_context_rejection_without_keeping_error_text():
    def send(endpoint, method, body, timeout, deadline=None):
        return 400, {}, json.dumps({"error": {"code": 400,
            "message": "input is too long for the context window"}}).encode()

    response = local_llm.chat("合成の本文", request_fn=send)
    assert response["status"] == 400 and response["rejection"] == "context_overflow"
    assert "合成の本文" not in json.dumps(response, ensure_ascii=False)


def test_chat_keeps_other_plain_rejections_distinct_from_context_overflow():
    def send(endpoint, method, body, timeout, deadline=None):
        return 400, {}, json.dumps({"error": {"message": "synthetic malformed request"}}).encode()

    response = local_llm.chat("合成の本文", request_fn=send)
    assert response["status"] == 400 and response["rejection"] == "http_rejection"


@pytest.mark.parametrize("status", [400, 404, 422])
@pytest.mark.parametrize("error,expected", [
    # llama.cpp, current and older wording
    ({"code": 400, "type": "exceed_context_size_error",
      "message": "request (20000 tokens) exceeds the available context size (16384 tokens), try increasing it"},
     "context_overflow"),
    ({"code": 400, "type": "invalid_request_error",
      "message": "the request exceeds the available context size. try increasing the context size"},
     "context_overflow"),
    # OpenAI-compatible servers
    ({"code": 400, "message": "This model's maximum context length is 16384 tokens. However, you requested 20000 tokens"},
     "context_overflow"),
    ({"code": "context_length_exceeded", "message": "messages and response schema are over the limit"},
     "context_overflow"),
    ({"message": "prompt is too long"}, "context_overflow"),
    ({"message": "input length exceeds 8192 tokens"}, "context_overflow"),
    ({"message": "total input length (10000 tokens) exceeds the maximum allowed length (8192 tokens)"},
     "context_overflow"),
    ({"code": "context_length_exceeded", "message": "rate limit per minute"}, "context_overflow"),
    ({"message": "too many input tokens"}, "context_overflow"),
    ({"message": "too many tokens in the prompt"}, "context_overflow"),
    ({"message": "request exceeds the model's context window"}, "context_overflow"),
    ({"message": "context window exceeded"}, "context_overflow"),
    ({"message": "request exceeds n_ctx"}, "context_overflow"),
    # Neither an invalid field nor a rate limit can be fixed by splitting the prompt.
    ({"message": "model name is too long"}, "http_rejection"),
    ({"message": "quota exceeded"}, "http_rejection"),
    ({"message": "invalid n_ctx"}, "http_rejection"),
    ({"message": "input length must be positive"}, "http_rejection"),
    ({"message": "too many tokens per minute"}, "http_rejection"),
    ({"message": "input token count exceeds limit per minute"}, "http_rejection"),
    ({"message": "input token count exceeds maximum of 60000 tokens per minute"}, "http_rejection"),
    ({"message": "input token count exceeds max 8000 tokens/min"}, "http_rejection"),
    ({"message": "input token count exceeds limit (60000 TPM)"}, "http_rejection"),
    ({"message": "input length (10000 tokens) exceeds maximum of 60000 tokens per 60 seconds"},
     "http_rejection"),
    # refused formats that also speak of limits, length or context
    ({"code": 400, "message": "Failed to initialize samplers: failed to parse grammar"}, "http_rejection"),
    ({"code": 400, "message": "number of repetitions exceeds sane defaults, please reduce the number of repetitions"},
     "http_rejection"),
    ({"code": 400, "message": "JSON schema conversion failed: pattern is too long"}, "http_rejection"),
    ({"code": 400, "message": "JSON schema is nested more than 64 levels: input length"}, "http_rejection"),
    ({"code": 400, "message": "Invalid schema for response_format 'x': In context=(), 'required' is missing"},
     "http_rejection"),
    ({"code": 400, "message": "complexity limit exceeded"}, "http_rejection"),
    ({"code": 400, "message": "this field is not allowed in this context"}, "http_rejection"),
])
def test_context_overflow_is_never_read_from_a_refused_format(status, error, expected):
    response = local_llm.chat("合成の本文", request_fn=_fake_request({"error": error}, status=status))
    assert response["rejection"] == expected


def test_semantic_llm_chat_uses_shared_adapter(monkeypatch):
    captured = {}

    def send(endpoint, method, body, timeout, deadline=None):
        captured["endpoint"] = endpoint
        return 200, {}, json.dumps(_response("text-out")).encode()

    monkeypatch.setattr(local_llm, "bounded_request", send)
    assert semantic_transport.llm_chat("hello") == "text-out"
    assert captured["endpoint"] == semantic_transport.LLM_ENDPOINT


def test_extract_llm_keeps_empty_object_contract_and_records_integrity(
        monkeypatch):
    monkeypatch.setattr(extract_llm, "_FMT_MODE", "plain")
    monkeypatch.setattr(extract_llm_provider, '_FMT_MODE', extract_llm._FMT_MODE)

    monkeypatch.setattr(extract_llm, "_opener_request", _fake_request(_response(
        "{}", usage={"prompt_tokens": 3, "completion_tokens": 1,
                     "total_tokens": 4})))
    monkeypatch.setattr(extract_llm_errors, '_opener_request', extract_llm._opener_request)
    monkeypatch.setattr(extract_llm_provider, '_opener_request', extract_llm._opener_request)
    extract_llm._note_list().clear()
    assert extract_llm._llm_call("prompt") == {}
    notes = extract_llm._note_list()
    assert notes[0]["usage"]["total_tokens"] == 4


def test_extract_llm_valid_empty_object_still_empty(monkeypatch):
    """Required empty response fields remain visible in the validated extraction."""
    monkeypatch.setattr(extract_llm, "_FMT_MODE", "plain")
    monkeypatch.setattr(extract_llm_provider, '_FMT_MODE', extract_llm._FMT_MODE)

    monkeypatch.setattr(extract_llm, "_opener_request",
                        _fake_request(_response('{"symptoms":[]}')))
    monkeypatch.setattr(extract_llm_errors, '_opener_request', extract_llm._opener_request)
    monkeypatch.setattr(extract_llm_provider, '_opener_request', extract_llm._opener_request)
    assert extract_llm.llm_extract("なにも記載なし") == {"symptoms": []}


def test_extract_llm_format_degrade_still_walks_ladder(monkeypatch):
    monkeypatch.setattr(extract_llm, "_FMT_MODE", "schema")
    monkeypatch.setattr(extract_llm_provider, '_FMT_MODE', extract_llm._FMT_MODE)
    monkeypatch.setattr(extract_llm_provider, "_FMT_CACHE", {})
    monkeypatch.setattr(extract_llm_provider, "_FMT_TARGET", None)
    calls = []

    def reject(endpoint, method, body, timeout, deadline=None):
        calls.append(body.get("response_format"))
        return 422, {}, b""

    monkeypatch.setattr(extract_llm, "_opener_request", reject)
    monkeypatch.setattr(extract_llm_errors, '_opener_request', extract_llm._opener_request)
    monkeypatch.setattr(extract_llm_provider, '_opener_request', extract_llm._opener_request)
    assert extract_llm._llm_call("prompt") is None
    assert calls == [{"type": "json_schema",
                      "json_schema": extract_schema.SCHEMA},
                     {"type": "json_object"}, None]
    assert extract_llm_provider._FMT_MODE == "plain"


def test_llm_extract_attaches_bounded_integrity_to_nonempty_output(
        monkeypatch):
    monkeypatch.setattr(extract_llm, "_FMT_MODE", "plain")
    monkeypatch.setattr(extract_llm_provider, '_FMT_MODE', extract_llm._FMT_MODE)
    payload = {"symptoms": [], "meds": [{"name": "薬A", "status": "current",
                         "subject": "patient", "negated": False}]}

    monkeypatch.setattr(extract_llm, "_opener_request", _fake_request(_response(
        json.dumps(payload), usage={"prompt_tokens": 9, "completion_tokens": 4,
                                   "total_tokens": 13})))
    monkeypatch.setattr(extract_llm_errors, '_opener_request', extract_llm._opener_request)
    monkeypatch.setattr(extract_llm_provider, '_opener_request', extract_llm._opener_request)
    meta = {}
    out = extract_llm.llm_extract("薬Aを服用中", meta_out=meta)
    assert "_integrity" not in out       # visible dict unchanged
    assert meta["calls"] == 1
    assert meta["usage"]["total_tokens"] == 13
    assert meta["length_stops"] == 0


def test_chat_returns_llama_timings_sanitized():
    """llama.cpp `timings` rides the response dict — prompt eval and
    decode are measured separately so throughput tuning has data."""
    payload = _response('{"a": 1}')
    payload["timings"] = {"prompt_n": 900, "prompt_ms": 3100.5,
                          "predicted_n": 40, "predicted_ms": 2200,
                          "cache_n": 800, "text": "ignored",
                          "nope": -1}
    response = local_llm.chat("prompt", request_fn=_fake_request(payload))
    assert response["timings"] == {
        "prompt_n": 900, "prompt_ms": 3100.5, "predicted_n": 40,
        "predicted_ms": 2200, "cache_n": 800}
    # absent timings -> absent key content, never a crash
    response = local_llm.chat("prompt",
                              request_fn=_fake_request(_response("{}")))
    assert response["timings"] is None


def test_llm_extract_integrity_aggregates_timings(monkeypatch):
    monkeypatch.setattr(extract_llm, "_FMT_MODE", "plain")
    monkeypatch.setattr(extract_llm_provider, '_FMT_MODE', extract_llm._FMT_MODE)
    payload = _response('{"summary": "s", "symptoms": []}')
    payload["timings"] = {"prompt_n": 100, "prompt_ms": 500,
                          "predicted_n": 10, "predicted_ms": 200,
                          "cache_n": 60}
    monkeypatch.setattr(extract_llm, "_opener_request",
                        _fake_request(payload))
    monkeypatch.setattr(extract_llm_errors, '_opener_request', extract_llm._opener_request)
    monkeypatch.setattr(extract_llm_provider, '_opener_request', extract_llm._opener_request)
    meta = {}
    extract_llm.llm_extract("本文", meta_out=meta)
    assert meta["timings"]["cache_n"] == 60
    assert meta["timings"]["predicted_ms"] == 200


def test_chat_ignores_unrepresentable_timing():
    payload = _response('{"summary": "synthetic"}')
    payload["timings"] = {"prompt_ms": 10 ** 400, "predicted_ms": 10}
    response = local_llm.chat("prompt", request_fn=_fake_request(payload))
    assert response["text"] == '{"summary": "synthetic"}'
    assert response["timings"] == {"predicted_ms": 10}


def test_llm_chat_pins_background_slot(monkeypatch):
    """semantic.llm_chat must pin every call to lane 2 (wire id_slot 1)
    so lane 1 stays reserved for real-time traffic."""
    monkeypatch.delenv("MCS_LLM_SLOT", raising=False)
    seen = {}

    def fake_chat(prompt, **kw):
        seen.update(kw)
        return {"status": 200, "text": "ok", "finish_reason": "stop"}

    monkeypatch.setattr(local_llm, "chat", fake_chat)
    assert semantic_transport.llm_chat("hi") == "ok"
    assert seen["extra_payload"] == {"id_slot": local_llm.BACKGROUND_SLOT}
    assert local_llm.BACKGROUND_SLOT == local_llm.LANES[2] == 1


def test_probe_format_pins_background_slot(monkeypatch):
    """probe_format request bodies also carry the background slot pin."""
    monkeypatch.delenv("MCS_LLM_SLOT", raising=False)
    bodies = []

    def send(endpoint, method, body, timeout, deadline=None):
        bodies.append(body)
        return 200, {}, json.dumps(_response('{"ok": true}')).encode()

    mode = local_llm.probe_format("http://127.0.0.1:8080/v1/chat/completions",
                                  "m", None, request_fn=send)
    assert mode == "object"
    assert bodies and all(b.get("id_slot") == local_llm.BACKGROUND_SLOT
                          for b in bodies)


def test_request_slot_rejects_non_ascii_digits(monkeypatch):
    monkeypatch.setenv("MCS_LLM_SLOT", "²")
    assert local_llm.request_slot() == local_llm.BACKGROUND_SLOT
    monkeypatch.setenv("MCS_LLM_SLOT", " 1 ")
    assert local_llm.request_slot() == 1


def test_request_slot_rejects_out_of_range(monkeypatch):
    """A slot index at/past the deployed count is invalid — llama.cpp
    treats out-of-range id_slot as UNPINNED, which could land a
    background call on the real-time slot (T19)."""
    for bad in (str(local_llm.SLOT_COUNT), str(local_llm.SLOT_COUNT + 1),
                "99", "9" * 5000):
        monkeypatch.setenv("MCS_LLM_SLOT", bad)
        assert local_llm.request_slot() == local_llm.BACKGROUND_SLOT


def test_probe_rejects_schema_ignored_by_server():
    formats = []

    def send(endpoint, method, body, timeout, deadline=None):
        formats.append(body["response_format"]["type"])
        return 200, {}, json.dumps(_response('{"ok":true}')).encode()

    mode = local_llm.probe_format(local_llm.ENDPOINT, "synthetic",
                                  {"name": "synthetic"}, request_fn=send)
    assert mode == "object"
    assert formats == ["json_schema", "json_object"]


def test_probe_accepts_enforced_schema_marker():
    def send(endpoint, method, body, timeout, deadline=None):
        required = body["response_format"]["json_schema"]["schema"]
        assert required["required"] == ["probe"]
        return 200, {}, json.dumps(
            _response('{"probe":"schema"}')).encode()

    assert local_llm.probe_format(
        local_llm.ENDPOINT, "synthetic", {"name": "synthetic"},
        request_fn=send) == "schema"


@pytest.mark.parametrize(("schema", "content", "expected"), [
    ({"name": "synthetic"}, '{"probe":"schema"}', "object"),
    (None, '{"ok":true}', "plain"),
])
def test_probe_rejects_length_stops(schema, content, expected):
    def send(endpoint, method, body, timeout, deadline=None):
        finish = ("length" if schema is None
                  or body["response_format"]["type"] == "json_schema"
                  else "stop")
        text = content if finish == "length" else '{"ok":true}'
        return 200, {}, json.dumps(_response(text, finish=finish)).encode()

    assert local_llm.probe_format(
        local_llm.ENDPOINT, "synthetic", schema,
        request_fn=send) == expected


@pytest.mark.parametrize("fail", [
    ConnectionRefusedError("synthetic"),
    503,
])
def test_probe_that_reached_no_model_fixes_no_format(fail):
    """A refused connection or a 503 (server loading) is not a "plain"
    verdict: the probe is unobserved and the caller probes again."""
    def send(endpoint, method, body, timeout, deadline=None):
        if isinstance(fail, Exception):
            raise fail
        return fail, {}, b""

    assert local_llm.probe_format(
        local_llm.ENDPOINT, "synthetic", None, request_fn=send) is None


@pytest.mark.parametrize(("status", "text", "finish", "mode",
                          "answered", "statuses"), [
    # a completed 200 proves the endpoint alive and picks the mode
    (200, '{"ok":true}', "stop", "object", True, [200]),
    # server errors are endpoint trouble, never a health signal
    (500, "", "stop", "plain", False, [500]),
    # a pure format-rejection streak stays distinct from 5xx
    (400, "", "stop", "plain", False, [400]),
    # a 200 whose body cannot complete is not health evidence — and the
    # 200 stays in statuses so it cannot pass as a pure rejection streak
    (200, "", "stop", "plain", False, [200]),
    (200, '{"a":1', "length", "plain", False, [200]),
    # a completed answer that fails the format verify still proves the
    # endpoint alive — format selection and health stay separate
    (200, "not json at all", "stop", "plain", True, [200]),
])
def test_probe_error_out_separates_format_from_endpoint_health(
        status, text, finish, mode, answered, statuses):
    """Real probe_format + synthetic request_fn: the wire evidence
    distinguishes usable answers, unusable 200s, 5xx streaks and pure
    format rejections instead of collapsing them into one flag."""
    def send(endpoint, method, body, timeout, deadline=None):
        return status, {}, json.dumps(
            _response(text, finish=finish)).encode()

    err = {}
    assert local_llm.probe_format(
        local_llm.ENDPOINT, "synthetic", None,
        request_fn=send, error_out=err) == mode
    assert err.get("sent") is True
    assert bool(err.get("answered")) is answered
    assert err.get("statuses", []) == statuses


def test_probe_statuses_keep_mixed_rejection_and_unusable_200():
    """A 400 beside an unusable 200 is not a pure format-rejection
    streak: every response status stays in the evidence, in order."""
    def send(endpoint, method, body, timeout, deadline=None):
        rf = (body.get("response_format") or {}).get("type") \
            if isinstance(body, dict) else None
        if rf == "json_schema":
            return 400, {}, b""
        return 200, {}, json.dumps(_response("", finish="stop")).encode()

    err = {}
    assert local_llm.probe_format(
        local_llm.ENDPOINT, "synthetic", {"name": "synthetic"},
        request_fn=send, error_out=err) == "plain"
    assert err["statuses"] == [400, 200]
    assert "answered" not in err


@pytest.mark.parametrize("content,finish,object_status,first,retry", [
    ("", "stop", 200, "object", True),
    ("", "stop", 422, "plain", True),
    ('{"probe":"schema"}', "length", 200, "object", True),
    ('{"ok":true}', "stop", 200, "object", False),  # completed but ignored schema
])
def test_incomplete_probe_does_not_pin_a_weaker_format(
        tmp_path, monkeypatch, content, finish, object_status, first, retry):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    posts, memory = [], {}
    path = str(tmp_path / "formats.json")

    def send(endpoint, method, body, timeout, deadline=None):
        if method == "GET":
            return 200, {}, b"[]"
        posts.append(body["response_format"]["type"])
        if len(posts) == 1:
            return 200, {}, json.dumps(_response(content, finish)).encode()
        if posts[-1] == "json_object":
            return object_status, {}, json.dumps(_response('{"ok":true}')).encode()
        return 200, {}, json.dumps(_response('{"probe":"schema"}')).encode()

    def probe():
        return local_llm.probe_format_cached(
            local_llm.ENDPOINT, "synthetic", {}, memory=memory, client_route="mcs.extract",
            durable_path=path, request_fn=send, clock=lambda: 100.0)

    assert probe() == first
    assert posts == ["json_schema", "json_object"]
    assert not local_llm.format_rejection_marks(path)
    assert probe() == ("schema" if retry else first)
    assert posts == ["json_schema", "json_object"] + (["json_schema"] if retry else [])


def test_extract_llm_call_pins_background_slot(monkeypatch):
    """The legacy extract path pins the same background slot."""
    monkeypatch.delenv("MCS_LLM_SLOT", raising=False)
    monkeypatch.setattr(extract_llm, "_FMT_MODE", "plain")
    monkeypatch.setattr(extract_llm_provider, '_FMT_MODE', extract_llm._FMT_MODE)
    seen = {}

    def fake_chat(prompt, **kw):
        seen.update(kw)
        return {"status": 200, "text": "{}", "finish_reason": "stop"}

    monkeypatch.setattr(local_llm, "chat", fake_chat)
    extract_llm.llm_extract("test")
    assert seen["extra_payload"] == {"id_slot": local_llm.BACKGROUND_SLOT}


def test_semantic_llm_chat_rejects_parseable_length_truncation(
        monkeypatch):
    """C05: finish_reason=length stays incomplete even when the text
    happens to parse — llm_chat must return None, not the payload."""
    # llm_chat records its failure code and probed format in module state;
    # restore both so later tests that inject their own model start clean
    for name in ("_LLM_FAILURE", "_FMT_MODE", "_FMT_TS"):
        monkeypatch.setattr(semantic_transport, name, getattr(semantic_transport, name))
    monkeypatch.setattr(
        local_llm, "bounded_request",
        _fake_request(_response('{"facts": []}', finish="length")))
    assert semantic_transport.llm_chat("hello") is None


def test_resolve_defaults_and_config_override():
    assert local_llm.resolve(None) == (local_llm.ENDPOINT,
                                     local_llm.MODEL)
    assert local_llm.resolve({}) == (local_llm.ENDPOINT,
                                    local_llm.MODEL)
    assert local_llm.resolve({"local_llm": {
        "url": "http://127.0.0.1:9999/v1/chat/completions",
        "model": "Other-Model"}}) == (
        "http://127.0.0.1:9999/v1/chat/completions", "Other-Model")
    # malformed values keep the pin — a typo can't reroute PHI
    assert local_llm.resolve({"local_llm": {"url": 7, "model": " "}}) \
        == (local_llm.ENDPOINT, local_llm.MODEL)
    assert local_llm.resolve({"local_llm": "junk"}) == \
        (local_llm.ENDPOINT, local_llm.MODEL)


def test_probe_urls_follow_endpoint_authority():
    models, slots = local_llm.probe_urls(local_llm.ENDPOINT)
    assert models == "http://127.0.0.1:8080/v1/models"
    assert slots == "http://127.0.0.1:8080/slots"
    models, slots = local_llm.probe_urls(
        "http://localhost:1234/v1/chat/completions")
    assert models == "http://localhost:1234/v1/models"
    assert slots == "http://localhost:1234/slots"


def test_deep_json_response_is_a_protocol_failure():
    deep = b'{"nested":' + b'[' * 10000 + b'0' + b']' * 10000 + b'}'
    assert local_llm.chat("synthetic", request_fn=lambda *args: (200, {}, deep)) is None


@pytest.mark.parametrize("lane, wire", [(1, 0), (2, 1), (3, 2)])
def test_lane_slot_maps_lane_to_wire(lane, wire):
    assert local_llm.lane_slot(lane) == wire


@pytest.mark.parametrize("bad", [0, 4, "2", None, 2.0, True])
def test_lane_slot_rejects_unknown_lanes(bad):
    """Anything but the three named lanes would reach llama.cpp out of
    range and go UNPINNED — fail closed instead."""
    with pytest.raises(ValueError, match="invalid_llm_lane"):
        local_llm.lane_slot(bad)


def _lock_is_free(path) -> bool:
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def test_turn_without_env_never_touches_a_lock(monkeypatch):
    monkeypatch.delenv(local_llm.TURN_LOCK_ENV, raising=False)
    monkeypatch.setattr(local_llm.fcntl, "flock",
                        lambda *a: pytest.fail("flock without turn lock"))
    # the direct-send marker has its own lock; only the turn lock is under test
    monkeypatch.setattr(local_llm, "_note_direct_send", lambda body: None)
    response = local_llm.chat("prompt", request_fn=_fake_request(
        _response("{}")))
    assert response["text"] == "{}"


def test_turn_serializes_concurrent_chats_and_releases(tmp_path, monkeypatch):
    """Two backlog callers never decode at once; the flock is dropped
    after each request so a third taker gets it immediately."""
    path = str(tmp_path / "turn.lock")
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, path)
    monkeypatch.setattr(local_llm, "TURN_LOCK_POLL_S", 0.01)
    spans = []

    def send(endpoint, method, body, timeout, deadline=None):
        start = time.monotonic()
        time.sleep(0.05)
        spans.append((start, time.monotonic()))
        return 200, {}, json.dumps(_response("{}")).encode()

    def worker():
        assert local_llm.chat("prompt", request_fn=send)["text"] == "{}"

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(spans) == 2
    first, second = sorted(spans)
    assert first[1] <= second[0]
    assert _lock_is_free(path)


def test_turn_releases_lock_when_request_raises(tmp_path, monkeypatch):
    path = str(tmp_path / "turn.lock")
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, path)
    err = {}
    assert local_llm.chat("prompt", request_fn=lambda *a, **k: 1 / 0,
                          error_out=err) is None
    assert err == {"kind": "transport"}
    assert _lock_is_free(path)


def test_turn_deadline_while_held_is_busy(tmp_path, monkeypatch):
    """The deadline passing while another lane holds the turn sends
    nothing and reports the busy (not-sent, endpoint healthy) class."""
    path = str(tmp_path / "turn.lock")
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, path)
    holder = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        err = {}
        assert local_llm.chat(
            "prompt", deadline=time.monotonic() + 0.1,
            request_fn=lambda *a, **k: pytest.fail("sent while held"),
            error_out=err) is None
        assert err == {"kind": "busy"}
    finally:
        os.close(holder)
    assert _lock_is_free(path)


def test_turn_won_with_too_little_time_left_is_busy(tmp_path, monkeypatch):
    """A turn acquired after the wait ate the time a send needs is not
    sent (busy), so the request cannot time out mid-decode."""
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, str(tmp_path / "turn.lock"))
    err = {}
    assert local_llm.chat(
        "prompt", deadline=time.monotonic() + 1.0, turn_min_s=5.0,
        request_fn=lambda *a, **k: pytest.fail("sent with too little time"),
        error_out=err) is None
    assert err == {"kind": "busy"}


def test_retire_failed_send_treats_busy_as_never_sent():
    calls = []
    broker = type("B", (), {
        "terminal": lambda self, pid, state, proof=None: calls.append(("terminal", pid, state, proof)),
        "mark_unknown": lambda self, pid, proof: calls.append(("unknown", pid, proof))})()
    local_llm._retire_failed_send(broker, 7, "busy", "")
    local_llm._retire_failed_send(broker, 8, "transport", "")
    assert calls == [("terminal", 7, "not_sent", "busy"), ("unknown", 8, "transport")]


def _hold_turn_for(path, seconds, monkeypatch):
    """Hold the turn flock on a second descriptor and drop it *seconds*
    after the FIRST non-blocking lock attempt (same process: flock
    conflicts across descriptors). Arming the timer at the first attempt,
    not at return, keeps a slow test thread from shifting the hold out of
    the probe's window."""
    holder = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    timer = threading.Timer(seconds, os.close, [holder])
    real_flock = fcntl.flock

    def flock(fd, operation):
        if not timer.is_alive() and not timer.finished.is_set() \
                and operation == (fcntl.LOCK_EX | fcntl.LOCK_NB):
            timer.start()
        return real_flock(fd, operation)

    monkeypatch.setattr(local_llm.fcntl, "flock", flock)
    return timer


def test_probe_turn_won_with_scraps_is_busy_not_sent(tmp_path, monkeypatch):
    """A probe that wins the backlog turn with less than its floor left
    is reported busy (nothing sent) instead of being reaped and cached
    as "plain" for the cooldown."""
    path = str(tmp_path / "turn.lock")
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, path)
    timer = _hold_turn_for(path, 1.0, monkeypatch)
    try:
        err = {}
        assert local_llm.probe_format(
            "http://127.0.0.1:8080/v1/chat/completions", "m", None,
            timeout=local_llm.PROBE_TURN_MIN_S + 0.5,
            request_fn=lambda *a, **k: pytest.fail("probe sent with scraps"),
            error_out=err) is None
        assert err == {"kind": "busy"}
    finally:
        if timer.is_alive():
            timer.join()
        else:
            timer.cancel()
    assert _lock_is_free(path)


def test_probe_uncontended_turn_is_sent(tmp_path, monkeypatch):
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, str(tmp_path / "turn.lock"))
    assert local_llm.probe_format(
        "http://127.0.0.1:8080/v1/chat/completions", "m", None, timeout=10,
        request_fn=_fake_request(_response('{"ok": true}'))) == "object"


def test_call_turn_holds_one_slot_across_inner_sends(tmp_path, monkeypatch):
    """One call_turn keeps a single physical turn: inner sends reuse the
    owned slot instead of re-taking the lock, and ownership is released
    on exit."""
    path = str(tmp_path / "turn.lock")
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, path)
    slots = []

    def send(endpoint, method, body, timeout, deadline=None):
        slots.append(body.get("id_slot"))
        return 200, {}, json.dumps(_response("{}")).encode()

    with local_llm.call_turn(time.monotonic() + 30, 1.0) as held:
        assert held == local_llm.request_slot()
        assert local_llm._OWNED_TURN.get() == held
        local_llm.chat("p", request_fn=send)
        local_llm.chat("p", request_fn=send)
    assert local_llm._OWNED_TURN.get() is None
    assert slots == [held, held]
    assert _lock_is_free(path)


def test_call_turn_waits_out_held_lock_then_sends(tmp_path, monkeypatch):
    """A call_turn that waits out a held GPU turn still gets one slot
    for the whole probe+body sequence."""
    path = str(tmp_path / "turn.lock")
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, path)
    monkeypatch.setattr(local_llm, "TURN_LOCK_POLL_S", 0.01)
    timer = _hold_turn_for(path, 0.3, monkeypatch)
    slots = []
    try:
        def send(endpoint, method, body, timeout, deadline=None):
            slots.append(body.get("id_slot"))
            return 200, {}, json.dumps(_response("{}")).encode()

        with local_llm.call_turn(time.monotonic() + 5, 1.0) as held:
            assert held == local_llm.request_slot()
            local_llm.chat("p", request_fn=send)
            local_llm.chat("p", request_fn=send)
        assert slots == [held, held]
    finally:
        if timer.is_alive():
            timer.join()
        else:
            timer.cancel()
    assert _lock_is_free(path)


def test_call_turn_yields_none_when_floor_unmet(tmp_path, monkeypatch):
    """When no turn fits the deadline the block still runs — sends then
    acquire their own turn exactly as before (here: busy, nothing sent)."""
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, str(tmp_path / "turn.lock"))
    err = {}
    with local_llm.call_turn(time.monotonic() + 1.0, 5.0) as held:
        assert held is None
        assert local_llm._OWNED_TURN.get() is None
        assert local_llm.chat(
            "p", deadline=time.monotonic() + 1.0, turn_min_s=5.0,
            request_fn=lambda *a, **k: pytest.fail("sent"),
            error_out=err) is None
    assert err == {"kind": "busy"}


def test_bounded_request_logs_one_allowlisted_metric_line(monkeypatch):
    captured = []
    monkeypatch.setattr(local_llm, "_emit_call_record", captured.append)
    payload = _response('{"a": 1}', finish="stop")
    payload["timings"] = {"prompt_n": 120, "cache_n": 80,
                          "predicted_n": 12, "prompt_ms": 30,
                          "predicted_ms": 20}
    secret = "患者Xの秘密の本文"

    def send(endpoint, method, body, timeout, api_key=None, deadline=None):
        return 200, {}, json.dumps(payload).encode()

    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request", send)
    body = {"messages": [{"role": "user", "content": secret}]}
    with local_llm.call_route("patient_context.scan"):
        status, _headers, _raw = local_llm.bounded_request(
            local_llm.ENDPOINT, "POST", body, 5)
    assert status == 200
    row, = captured
    assert row["event"] == "local_llm_call"
    assert row["route"] == "patient_context.scan"
    assert row["status"] == 200
    assert row["prompt_n"] == 120
    assert row["cache_n"] == 80
    assert row["predicted_n"] == 12
    assert row["finish_reason"] == "stop"
    assert type(row["seconds"]) in (int, float) and row["seconds"] >= 0
    assert row["prompt_ms"] == 30 and row["predicted_ms"] == 20
    assert set(row) <= {"event", "ts", "route", "seconds", "status",
                        "prompt_n", "cache_n", "predicted_n",
                        "prompt_ms", "predicted_ms",
                        "finish_reason", "error",
                        "cap", "fmt", "schema", "prompt_chars", "slot", "slot_ctx",
                        "repeat_ratio"}
    assert "repeat_ratio" not in row   # only a length stop measures repetition
    assert row["prompt_chars"] == len(secret) and row["fmt"] == "plain"
    encoded = json.dumps(row, ensure_ascii=False)
    assert secret not in encoded
    assert "messages" not in row and "prompt" not in row and "content" not in row


@pytest.mark.parametrize("finish,logged", [
    ("length", "length"), ("synthetic-id", None), ("Synthetic_Token.1", None),
    (["stop"], None), (7, None)])
def test_bounded_request_logs_only_known_finish_reasons(monkeypatch, finish, logged):
    """A token-shaped finish_reason the server returns is not a fixed name: only the
    known finish reasons reach the call record, and an unhashable one never raises."""
    captured = []
    monkeypatch.setattr(local_llm, "_emit_call_record", captured.append)
    payload = _response('{"a": 1}', finish=finish)

    def send(endpoint, method, body, timeout, api_key=None, deadline=None):
        return 200, {}, json.dumps(payload).encode()

    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request", send)
    with local_llm.call_route("extract"):
        status, _headers, _raw = local_llm.bounded_request(
            local_llm.ENDPOINT, "POST", {"messages": [{"role": "user", "content": "x"}]}, 5)
    assert status == 200
    row, = captured
    assert row["finish_reason"] == logged


def test_bounded_request_logs_transport_failure_and_skips_slot_probe(monkeypatch):
    captured = []
    monkeypatch.setattr(local_llm, "_emit_call_record", captured.append)

    def fail(endpoint, method, body, timeout, api_key=None, deadline=None):
        raise OSError("synthetic transport failure")

    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request", fail)
    with local_llm.call_route("extract"):
        with pytest.raises(OSError):
            local_llm.bounded_request(
                local_llm.ENDPOINT, "POST",
                {"messages": [{"role": "user", "content": "secret"}]}, 5)
    row, = captured
    assert row["route"] == "extract" and row["error"] == "transport"
    assert row["prompt_n"] is None and row["cache_n"] is None
    assert row["predicted_n"] is None and row["finish_reason"] is None

    def get_ok(endpoint, method, body, timeout, api_key=None, deadline=None):
        return 200, {}, b"[]"

    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request", get_ok)
    local_llm.bounded_request("http://127.0.0.1:8080/slots", "GET", None, 2)
    assert len(captured) == 1


def test_call_route_inherit_preserves_specific_outer_route():
    assert local_llm._metric_route() == "unscoped"
    with local_llm.call_route("ocr"):
        with local_llm.call_route("extract", inherit=True):
            assert local_llm._metric_route() == "ocr"
        assert local_llm._metric_route() == "ocr"
    assert local_llm._metric_route() == "unscoped"


def test_extract_llm_scopes_first_call_route(monkeypatch):
    import extract_llm_engine
    routes = []

    def fake_call(prompt, **kwargs):
        routes.append((local_llm._metric_route(), kwargs.get("kind", "first")))
        return {"symptoms": []}

    monkeypatch.setattr(extract_llm_engine, "_llm_call", fake_call)
    assert extract_llm.llm_extract("なにも記載なし") == {"symptoms": []}
    assert routes == [("extract", "first")]


def test_semantic_llm_chat_scopes_route_to_inference_stage(monkeypatch):
    routes = []

    def fake_chat(prompt, **kwargs):
        routes.append(local_llm._metric_route())
        return {"status": 200, "text": "out", "finish_reason": "stop"}

    monkeypatch.setattr(local_llm, "chat", fake_chat)
    monkeypatch.setattr(semantic_transport, "_long_marks", lambda: {})
    monkeypatch.setattr(semantic_transport, "_FMT_MODE", "plain")
    monkeypatch.setattr(semantic_transport, "_FMT_TS", time.monotonic())
    with semantic_transport.inference_targets():
        semantic_transport.set_inference_target(3, "summary")
        assert semantic_transport.llm_chat("hello") == "out"
    assert routes == ["semantic.summary"]


def test_patient_context_ask_scopes_scan_and_summary_routes(monkeypatch):
    import patient_context_quality_controller as controller
    routes = []

    def fake_chat(prompt, **kwargs):
        routes.append(local_llm._metric_route())
        return {"status": 200, "text": "{}", "finish_reason": "stop", "usage": {}}

    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    monkeypatch.setattr(local_llm, "chat", fake_chat)
    monkeypatch.setattr(local_llm, "probe_format", lambda *a, **k: "object")
    monkeypatch.setattr(controller, "_FORMAT_MODES", {})
    deadline = time.monotonic() + 400
    controller._ask({}, {"x": 1}, deadline, lambda: True,
                    schema={}, schema_name="patient_context_scan")
    controller._ask({}, {"x": 1}, deadline, lambda: True,
                    schema={}, schema_name="patient_context_summary")
    assert routes == ["patient_context.scan", "patient_context.summary"]


def test_emit_call_record_appends_one_json_line_to_run_log(monkeypatch):
    import run_log
    writes = []
    monkeypatch.setattr(run_log, "is_captured", lambda: False)
    monkeypatch.setattr(run_log, "append",
                        lambda data_dir, payload: writes.append((data_dir, payload)))
    record = {"event": "local_llm_call", "route": "extract",
              "seconds": 0.1, "prompt_n": 1}
    local_llm._emit_call_record(record)
    (data_dir, payload), = writes
    assert os.path.basename(data_dir) == "data"
    assert payload.endswith(b"\n") and payload.count(b"\n") == 1
    assert json.loads(payload.decode("utf-8")) == record


_CHAT_BODY = {"messages": [{"role": "user", "content": "synthetic"}]}


def _failing_wire(monkeypatch, error):
    def fail(endpoint, method, body, timeout, api_key=None, deadline=None):
        raise error

    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request", fail)


@pytest.mark.parametrize("error,kind", [
    (local_llm.bounded_http.NotSentTimeout("synthetic"), "not_sent"),
    (ConnectionRefusedError("synthetic"), "unreachable"),
    (urllib.error.URLError(ConnectionRefusedError("synthetic")), "unreachable"),
    (ValueError("request_invalid"), "invalid"),
    (TimeoutError("synthetic"), "transport"),
    (OSError("synthetic"), "transport"),
])
def test_bounded_request_failure_record_tells_unsent_and_refused_from_transport(
        monkeypatch, error, kind):
    captured = []
    monkeypatch.setattr(local_llm, "_emit_call_record", captured.append)
    _failing_wire(monkeypatch, error)
    with local_llm.call_route("extract"):
        with pytest.raises(type(error)):
            local_llm.bounded_request(local_llm.ENDPOINT, "POST", _CHAT_BODY, 5)
    row, = captured
    assert row["error"] == kind and row["status"] is None
    assert row["prompt_n"] is None and row["predicted_n"] is None


@pytest.mark.parametrize("error", [
    local_llm.bounded_http.NotSentTimeout("synthetic"),
    ConnectionRefusedError("synthetic"),
    urllib.error.URLError(ConnectionRefusedError("synthetic")),
    TimeoutError("synthetic"),
    OSError("synthetic"),
])
def test_wire_failure_kind_matches_chat_error_kind(error):
    def request_fn(*_a):
        raise error

    out = {}
    assert local_llm.chat("p", request_fn=request_fn, error_out=out) is None
    assert out["kind"] == local_llm._wire_failure_kind(error)


def test_bounded_request_survives_a_failing_metric_sink(monkeypatch):
    def broken(record):
        raise RuntimeError("synthetic sink failure")

    monkeypatch.setattr(local_llm, "_emit_call_record", broken)
    raw = json.dumps(_response("{}")).encode()
    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request",
                        lambda *a, **k: (200, {"x": "y"}, raw))
    assert local_llm.bounded_request(local_llm.ENDPOINT, "POST", _CHAT_BODY, 5) \
        == (200, {"x": "y"}, raw)
    refused = ConnectionRefusedError("synthetic")
    _failing_wire(monkeypatch, refused)
    with pytest.raises(ConnectionRefusedError) as caught:
        local_llm.bounded_request(local_llm.ENDPOINT, "POST", _CHAT_BODY, 5)
    assert caught.value is refused
def _probe_router(health=None, slots=None, health_status=200, slots_status=200):
    def send(endpoint, method, body, timeout, deadline=None):
        if endpoint.endswith('/health'):
            return health_status, {}, json.dumps(health).encode() if health is not None else b'not json'
        if endpoint.endswith('/slots'):
            return slots_status, {}, json.dumps(slots).encode() if slots is not None else b'not json'
        raise AssertionError('unexpected probe target: ' + endpoint)
    return send


def test_probe_status_returns_fixed_gauges_only():
    slots = [{'is_processing': True}, {'is_processing': False}, {'is_processing': False}]
    out = local_llm.probe_status('http://127.0.0.1:8080/v1/chat/completions',
                                 request=_probe_router(health={'status': 'ok'}, slots=slots))
    assert out == {'health': 'ok', 'slots_total': 3, 'slots_busy': 1}


def test_probe_status_never_probes_non_loopback():
    def fail(endpoint, *args, **kwargs):
        raise AssertionError('must not probe a non-loopback endpoint')
    assert local_llm.probe_status('http://192.0.2.1:8080/v1/chat/completions', request=fail) == {}
    assert local_llm.probe_status('http://user:pw@127.0.0.1:8080/v1/chat/completions', request=fail) == {}


def test_probe_status_drops_malformed_and_inconsistent_answers():
    slots = [{'is_processing': 'yes'}, {'is_processing': False}]
    out = local_llm.probe_status('http://127.0.0.1:8080/v1/chat/completions',
                                 request=_probe_router(health={'status': 'ok'}, slots=slots))
    assert 'slots_total' not in out and 'slots_busy' not in out
    assert out['health'] == 'ok'
    out = local_llm.probe_status('http://127.0.0.1:8080/v1/chat/completions',
                                 request=_probe_router(health={'status': 'loading model'}, slots=[{'is_processing': False}]))
    assert 'health' not in out
    out = local_llm.probe_status('http://127.0.0.1:8080/v1/chat/completions',
                                 request=_probe_router(health=None, slots=None))
    assert out == {}
    out = local_llm.probe_status('http://127.0.0.1:8080/v1/chat/completions',
                                 request=_probe_router(health={'status': 'ok'}, slots=[{'is_processing': True}], health_status=503))
    assert 'health' not in out and out['slots_total'] == 1


def test_probe_status_survives_transport_errors():
    def boom(endpoint, method, body, timeout, deadline=None):
        raise OSError('synthetic transport failure')
    assert local_llm.probe_status('http://127.0.0.1:8080/v1/chat/completions', request=boom) == {}


def _capture_body(payload=None):
    seen = []

    def send(endpoint, method, body, timeout, deadline=None):
        seen.append(body)
        return 200, {}, json.dumps(payload or _response('{"a": 1}')).encode()
    return seen, send


def test_chat_without_system_or_history_keeps_the_single_user_message_body():
    # Penalties stay with the server's own defaults until a stage raises its generation with them.
    seen, send = _capture_body()
    local_llm.chat("synthetic prompt", request_fn=send)
    body, = seen
    assert body["messages"] == [{"role": "user", "content": "synthetic prompt"}]
    assert body["temperature"] == 0
    assert not {"presence_penalty", "frequency_penalty", "repeat_penalty", "dry_multiplier"} & set(body)
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


def test_chat_history_continues_the_conversation_before_the_prompt():
    seen, send = _capture_body()
    history = [{"role": "user", "content": "synthetic first"},
               {"role": "assistant", "content": '{"draft": 1}'}]
    local_llm.chat("synthetic fix", request_fn=send, history=history)
    assert seen[0]["messages"] == [*history, {"role": "user", "content": "synthetic fix"}]


@pytest.mark.parametrize("history", [
    [], [{"role": "user", "content": "x"}],
    [{"role": "assistant", "content": "x"}, {"role": "user", "content": "y"}],
    [{"role": "user", "content": "x"}, {"role": "assistant", "content": ""}],
    [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y", "name": "z"}],
    [{"role": "system", "content": "x"}, {"role": "assistant", "content": "y"}],
    "synthetic", [["user", "x"], ["assistant", "y"]],
    [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}] * 9,
])
def test_invalid_history_fails_before_any_send(history):
    seen, send = _capture_body()
    with pytest.raises(ValueError, match="history_invalid"):
        local_llm.chat("synthetic", request_fn=send, history=history)
    assert seen == []


def test_formatted_chat_passes_history_only_when_given():
    kwargs = []

    def sender(prompt, **kw):
        kwargs.append(kw)
        return {"text": '{"a": 1}', "finish_reason": "stop", "status": 200}
    history = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    for given in (None, history):
        local_llm.formatted_chat("synthetic", endpoint=local_llm.ENDPOINT, model="m", fmt="object",
                                 client_route="mcs.extract", sender=sender, history=given)
    assert "history" not in kwargs[0]
    assert kwargs[1]["history"] == history


def _record_of(monkeypatch, body, payload):
    captured = []
    monkeypatch.setattr(local_llm, "_emit_call_record", captured.append)

    def send(endpoint, method, body, timeout, api_key=None, deadline=None):
        return 200, {}, json.dumps(payload).encode()

    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request", send)
    with local_llm.call_route("semantic.summary"):
        local_llm.bounded_request(local_llm.ENDPOINT, "POST", body, 5)
    row, = captured
    return row


def test_call_record_keeps_request_shape_as_numbers_and_codes(monkeypatch):
    monkeypatch.setattr(local_llm, "_SLOT_CTX_SEEN", 16384)
    secret = "合成の本文"
    body = {"messages": [{"role": "user", "content": secret},
                         {"role": "assistant", "content": "ab"},
                         {"role": "user", "content": "cde"}],
            "max_tokens": 2048, "id_slot": 2,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "mcs_extract", "schema": {"type": "object"}}}}
    row = _record_of(monkeypatch, body, _response('{"a": 1}'))
    assert row["cap"] == 2048 and row["fmt"] == "schema" and row["schema"] == "mcs_extract"
    assert row["prompt_chars"] == len(secret) + 5 and row["slot"] == 2 and row["slot_ctx"] == 16384
    assert secret not in json.dumps(row, ensure_ascii=False)


@pytest.mark.parametrize("response_format,fmt,schema", [
    (None, "plain", None),
    ({"type": "json_object"}, "object", None),
    ({"type": "json_schema", "json_schema": {"name": "患者A", "schema": {}}}, "schema", "other"),
    ({"type": "json_schema", "json_schema": {"name": "Upper", "schema": {}}}, "schema", "other"),
    ({"type": "grammar"}, "other", None),
    ("json", "other", None),
])
def test_call_record_formats_and_schema_names_are_allowlisted(monkeypatch, response_format, fmt, schema):
    body = {"messages": [{"role": "user", "content": "x"}], "max_tokens": True, "id_slot": 7}
    if response_format is not None:
        body["response_format"] = response_format
    row = _record_of(monkeypatch, body, _response('{"a": 1}'))
    assert (row["fmt"], row["schema"]) == (fmt, schema)
    assert row["cap"] is None and row["slot"] is None
    assert "患者A" not in json.dumps(row, ensure_ascii=False)


def test_call_record_measures_repetition_of_length_stops_only(monkeypatch):
    loop = "合成の繰返し文。" * 400
    body = {"messages": [{"role": "user", "content": "x"}], "max_tokens": 8}
    row = _record_of(monkeypatch, body, _response(loop, finish="length"))
    assert row["repeat_ratio"] > 0.9
    assert "合成" not in json.dumps(row, ensure_ascii=False)
    varied = "".join(f"{n:05d}" for n in range(2000))
    assert _record_of(monkeypatch, body, _response(varied, finish="length"))["repeat_ratio"] == 0.0
    assert "repeat_ratio" not in _record_of(monkeypatch, body, _response(loop, finish="stop"))


def test_repeat_ratio_counts_any_period_and_short_text():
    assert local_llm.repeat_ratio("") == 0.0
    assert local_llm.repeat_ratio("x" * 63) == 0.0
    assert local_llm.repeat_ratio("abcdefg" * 1000) > 0.9   # period not a divisor of the chunk


@pytest.mark.parametrize("prompt_tokens,chars,room", [
    (100, 9, 8192), (None, 3000, 8192), (-1, 15000, 1128), (16000, 1, 128), (True, 50, 8192)])
def test_output_room_matches_the_semantic_long_budget(monkeypatch, prompt_tokens, chars, room):
    monkeypatch.setattr(local_llm, "_SLOT_CTX_SEEN", None)
    prompt = "字" * chars
    assert local_llm.output_room(prompt_tokens, len(prompt), 8192) == room


def test_output_room_is_only_lowered_by_the_live_slot_length(monkeypatch):
    monkeypatch.setattr(local_llm, "_SLOT_CTX_SEEN", 8192)
    assert local_llm.output_room(1000, 0, 8192) == 8192 - 1000 - local_llm.SLOT_TOKEN_RESERVE
    monkeypatch.setattr(local_llm, "_SLOT_CTX_SEEN", 65536)
    assert local_llm.output_room(1000, 0, 65536) == local_llm.SLOT_CTX_TOKENS - 1000 - local_llm.SLOT_TOKEN_RESERVE
    with pytest.raises(ValueError):
        local_llm.output_room(None, None, 10)
    with pytest.raises(ValueError):
        local_llm.output_room(1, 1, -1)


@pytest.mark.parametrize("slots,seen", [
    ([{"id": 0, "n_ctx": 16384}, {"id": 1, "n_ctx": 16384}], 16384),
    ([{"id": 0, "n_ctx": 16384}, {"id": 1, "n_ctx": 8192}], 8192),
    ([{"id": 0, "n_ctx": 16384}, {"id": 1}], 4096),
    ([{"id": 0, "n_ctx": "16384"}], 4096),
    ({"n_ctx": 16384}, 4096),
])
def test_slots_answers_set_the_observed_slot_length(monkeypatch, slots, seen):
    monkeypatch.setattr(local_llm, "_SLOT_CTX_SEEN", 4096)

    def get(endpoint, method, body, timeout, api_key=None, deadline=None):
        return 200, {}, json.dumps(slots).encode()

    monkeypatch.setattr(local_llm.bounded_http, "bounded_http_request", get)
    local_llm.bounded_request("http://127.0.0.1:8080/slots", "GET", None, 2)
    assert local_llm.observed_slot_ctx() == seen


def test_chat_system_leads_with_the_fixed_part_and_counts_it_in_the_wire_floor():
    seen, timeouts = [], []

    def send(endpoint, method, body, timeout, deadline=None):
        seen.append(body)
        timeouts.append(timeout)
        return 200, {}, json.dumps(_response('{"a": 1}')).encode()
    fixed, variable = "合成の固定指示" * 2000, "合成の本文"
    history = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    local_llm.chat(variable, request_fn=send, timeout=0.001, system=fixed)
    local_llm.chat(variable, request_fn=send, timeout=0.001, system=fixed, history=history)
    local_llm.chat(variable, request_fn=send, timeout=0.001)
    assert seen[0]["messages"] == [{"role": "system", "content": fixed},
                                   {"role": "user", "content": variable}]
    assert seen[1]["messages"] == [{"role": "system", "content": fixed}, *history,
                                   {"role": "user", "content": variable}]
    assert seen[2]["messages"] == [{"role": "user", "content": variable}]
    assert timeouts[0] == local_llm.wire_floor(fixed + variable, local_llm.MAX_TOKENS)
    assert timeouts[2] == local_llm.wire_floor(variable, local_llm.MAX_TOKENS) < timeouts[0]
    assert local_llm.message_chars(variable, system=fixed, history=history) == len(fixed) + 2 + len(variable)
    assert local_llm.message_chars(variable) == len(variable)


@pytest.mark.parametrize("system", ["", 7, ["fixed"]])
def test_invalid_system_fails_before_any_send(system):
    seen, send = _capture_body()
    with pytest.raises(ValueError, match="system_invalid"):
        local_llm.chat("synthetic", request_fn=send, system=system)
    assert seen == []


def test_formatted_chat_passes_system_only_when_given():
    kwargs = []

    def sender(prompt, **kw):
        kwargs.append(kw)
        return {"text": '{"a": 1}', "finish_reason": "stop", "status": 200}
    for given in (None, "合成の固定指示"):
        local_llm.formatted_chat("synthetic", endpoint=local_llm.ENDPOINT, model="m", fmt="object",
                                 client_route="mcs.extract", sender=sender, system=given)
    assert "system" not in kwargs[0] and kwargs[1]["system"] == "合成の固定指示"


def test_call_record_counts_the_system_part_and_leaves_non_text_parts_unobserved(monkeypatch):
    body = {"messages": [{"role": "system", "content": "固定" * 10}, {"role": "user", "content": "可変"}]}
    assert _record_of(monkeypatch, body, _response('{"a": 1}'))["prompt_chars"] == 22
    image = {"messages": [{"role": "user", "content": [{"type": "image_url"}]}],
             "response_format": {"type": ["unhashable"]}}
    row = _record_of(monkeypatch, image, _response('{"a": 1}'))
    assert row["prompt_chars"] is None and row["fmt"] == "other"
