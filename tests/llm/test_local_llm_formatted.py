"""Synthetic contracts for the shared structured local-LLM invocation."""
import json

import pytest

import cloud_profile_contract
import llm_admission
import local_llm


def test_probe_format_memory_is_endpoint_model_keyed(monkeypatch):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    probes = []

    def probe(endpoint, model, schema, **kw):
        probes.append((endpoint, model))
        return "object"

    monkeypatch.setattr(local_llm, "probe_format", probe)
    memory = {}
    first = ("http://127.0.0.1:1/v1/chat/completions", "synthetic-a")
    second = ("http://127.0.0.1:2/v1/chat/completions", "synthetic-a")
    third = (first[0], "synthetic-b")
    for endpoint, model in (first, first, second, third, first):
        assert local_llm.probe_format_cached(
            endpoint, model, None, memory=memory, client_route="mcs.semantic") == "object"
    assert probes == [first, second, third]


def test_unconfirmed_plain_probe_is_not_a_cached_verdict(monkeypatch):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    probes = []

    def probe(endpoint, model, schema, error_out=None, **kw):
        probes.append(1)
        error_out["kind"] = "transport"
        return "plain"

    monkeypatch.setattr(local_llm, "probe_format", probe)
    memory = {}
    endpoint = "http://127.0.0.1:1/v1/chat/completions"
    for _ in range(2):
        assert local_llm.probe_format_cached(
            endpoint, "synthetic", None, memory=memory,
            client_route="mcs.extract") is None
    assert len(probes) == 2 and memory == {}


def test_formatted_chat_downgrades_one_rung_with_fixed_success_code(monkeypatch):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    formats = []
    downgraded = []

    def chat(prompt, **kw):
        formats.append(kw["response_format"])
        if len(formats) == 1:
            return {"status": 422, "text": None, "finish_reason": None}
        return {"status": 200, "text": '{"ok": true}', "finish_reason": "stop"}

    monkeypatch.setattr(local_llm, "chat", chat)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    result = local_llm.formatted_chat(
        "synthetic", endpoint=local_llm.ENDPOINT, model="synthetic", fmt="schema",
        client_route="mcs.extract", schema=schema, schema_name="synthetic_contract",
        on_downgrade=lambda fmt, *_: downgraded.append(fmt))
    assert result.outcome == "answered" and result.acceptance is None
    assert (result.format, result.downgrades, result.sends) == ("object", 1, 2)
    assert downgraded == ["object"]
    assert formats == [
        {"type": "json_schema", "json_schema": {"name": "synthetic_contract", "schema": schema}},
        {"type": "json_object"}]


@pytest.mark.parametrize("response,kind,expected", [
    ({"status": 503, "text": None, "finish_reason": None}, None, "unavailable"),
    ({"status": 200, "text": '{"x":', "finish_reason": "length"}, None, "length_stop"),
    ({"status": 200, "text": "", "finish_reason": "stop"}, None, "empty"),
    ({"status": 400, "text": None, "finish_reason": None}, None, "http_status"),
    (None, "busy", "busy"),
    (None, "unreachable", "unreachable"),
    ({"status": None, "text": None, "finish_reason": None, "admission": "held"}, None, "admission"),
], ids=["503", "length", "empty", "plain-http", "busy", "unreachable", "admission"])
def test_formatted_chat_fixed_result_codes(monkeypatch, response, kind, expected):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)

    def chat(prompt, error_out=None, **kw):
        if kind is not None:
            error_out["kind"] = kind
        return response

    monkeypatch.setattr(local_llm, "chat", chat)
    result = local_llm.formatted_chat(
        "synthetic", endpoint=local_llm.ENDPOINT, model="synthetic", fmt="plain",
        client_route="mcs.extract")
    assert result.outcome == expected


def test_formatted_chat_can_reset_transport_error_memory_each_send(monkeypatch):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    calls = []

    def chat(prompt, error_out=None, **kw):
        calls.append(1)
        if len(calls) == 1:
            error_out["kind"] = "transport"
            return {"status": 422, "text": None, "finish_reason": None}
        return {"status": 200, "text": '{"ok": true}', "finish_reason": "stop"}

    monkeypatch.setattr(local_llm, "chat", chat)
    result = local_llm.formatted_chat(
        "synthetic", endpoint=local_llm.ENDPOINT, model="synthetic", fmt="object",
        client_route="mcs.extract", reset_error_each_send=True)
    assert result.outcome == "answered" and result.error == {}


def test_patient_context_has_a_backlog_admission_route(tmp_path, monkeypatch):
    broker = llm_admission.Broker(str(tmp_path / "admission.db"), slots=3)
    try:
        assert broker.routes["mcs.patient_context"] == "BACKLOG"
        assert broker.open_epoch(lambda: True)
        acquired = broker.acquire("mcs.patient_context", "BACKLOG")
        assert acquired["admitted"], acquired
        broker.terminal(acquired["permit_id"], "done", proof="synthetic_test")

        monkeypatch.setenv(local_llm.SCHEDULE_ENV, str(tmp_path))
        monkeypatch.setenv(local_llm.WORK_CLASS_ENV, "BACKLOG")
        monkeypatch.setattr(local_llm, "_broker", lambda _path: broker)
        wire = []

        def post(_url, _method, body, _timeout, _deadline):
            valid = broker.token_valid(body["admission_token"], "BACKLOG")
            permit = broker._permit(valid["permit_id"])
            wire.append((permit["client"], permit["physical_slot"], body["id_slot"]))
            return 200, {}, b'{"choices":[{"message":{"content":"synthetic"},"finish_reason":"stop"}]}'

        response = local_llm.admitted_chat(
            "mcs.patient_context", "synthetic", timeout=1, request_fn=post)
        assert response["status"] == 200
        assert wire == [("mcs.patient_context", wire[0][1], wire[0][1])]
        assert wire[0][1] in (1, 2)
    finally:
        broker.close()


def test_resolve_runtime_profile_uses_ordered_then_plain_read(monkeypatch):
    calls = []
    fallback_selection = {"provider": "synthetic", "profile": None}

    def resolve(cfg, *, route, purpose, root=None, ledger=None, ordered=False, distribution_key=None):
        calls.append(ordered)
        if ordered:
            return None, ["ordered_wait"]
        return fallback_selection, []

    monkeypatch.setattr(cloud_profile_contract, "resolve_profile", resolve)
    selection, errors = cloud_profile_contract.resolve_runtime_profile(
        {}, route="reextract", purpose="backlog")
    assert selection is fallback_selection and errors == []
    assert calls == [True, False]


def test_resolve_runtime_profile_keeps_a_usable_ordered_selection(monkeypatch):
    calls = []
    ordered_selection = {"provider": "synthetic", "profile": None}

    def resolve(cfg, *, route, purpose, root=None, ledger=None, ordered=False, distribution_key=None):
        calls.append(ordered)
        return (ordered_selection, ["provider_daily_cap"]) if ordered else (None, ["invalid"])

    monkeypatch.setattr(cloud_profile_contract, "resolve_profile", resolve)
    selection, errors = cloud_profile_contract.resolve_runtime_profile(
        {}, route="reextract", purpose="backlog")
    assert selection is ordered_selection and errors == []
    assert calls == [True]


def test_resolve_runtime_profile_falls_back_from_a_blocked_selection(monkeypatch):
    calls = []
    fallback_selection = {"provider": "synthetic", "profile": None}

    def resolve(cfg, *, route, purpose, root=None, ledger=None, ordered=False, distribution_key=None):
        calls.append(ordered)
        if ordered:
            return {"provider": "ordered", "profile": None}, ["provider_daily_cap"]
        return fallback_selection, []

    monkeypatch.setattr(cloud_profile_contract, "resolve_profile", resolve)
    selection, errors = cloud_profile_contract.resolve_runtime_profile(
        {}, route="reextract", purpose="quality_repair", fallback_on_ordered_block=True)
    assert selection is fallback_selection and errors == []
    assert calls == [True, False]


_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}}


def _rejecting_wire(sent, message):
    def send(endpoint, method, body, timeout, deadline=None):
        sent.append((body.get("response_format") or {}).get("type", "plain"))
        return 400, {}, json.dumps({"error": {"code": 400, "message": message}}).encode()
    return send


@pytest.mark.parametrize("message,sent_formats,rejection", [
    ("model name is too long", ["json_schema"], "http_rejection"),
    ("quota exceeded", ["json_schema"], "http_rejection"),
    ("You exceeded your current quota. The request used structured output.", ["json_schema"], "http_rejection"),
    ("The request used structured output. You exceeded your current quota.", ["json_schema"], "http_rejection"),
    ("Structured output requests: you exceeded your current quota.", ["json_schema"], "http_rejection"),
    ("Your structured output request was rejected because you exceeded your current quota.",
     ["json_schema"], "http_rejection"),
    ("Structured output requests: you have not exceeded your current quota.",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("invalid grammar: Structured output requests: you exceeded your current quota.",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("invalid schema: model_not_found field is required.",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("Rate limit exceeded for structured output requests.", ["json_schema"], "http_rejection"),
    ("Input token count exceeds 60,000 tokens per minute. Schema enabled.", ["json_schema"], "http_rejection"),
    ("invalid grammar: quota exceeded", ["json_schema", "json_object", "plain"], "http_rejection"),
    ('Invalid grammar: "Unexpected literal. Structured output requests: quota exceeded."',
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ('Invalid grammar: "Unexpected literal. The maximum context window is 8,192 tokens. '
     'However, you requested 10,000 tokens."', ["json_schema", "json_object", "plain"], "http_rejection"),
    (r'Invalid schema: "Expected \"field\". context_length_exceeded"',
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ('Structured output: "You exceeded your current quota."', ["json_schema"], "http_rejection"),
    ('Invalid grammar: "Unexpected literal. Quota exceeded." The maximum context window is 8,192 tokens. '
     'However, you requested 10,000 tokens.', ["json_schema"], "context_overflow"),
    ("structured output not supported for this context window",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("input token count exceeds maximum of 60000 tokens per minute", ["json_schema"], "http_rejection"),
    ("field quota has invalid type", ["json_schema", "json_object", "plain"], "http_rejection"),
    ("expected one update per minute", ["json_schema", "json_object", "plain"], "http_rejection"),
    ("invalid grammar: model name is too long", ["json_schema", "json_object", "plain"], "http_rejection"),
    ("The input (10000 tokens) is too long for this context window (8192 tokens).",
     ["json_schema"], "context_overflow"),
    ("This model's maximum context length is 8,192 tokens", ["json_schema"], "context_overflow"),
    ("This model's maximum context window is 8,192 tokens. However, you requested 10,000 tokens.",
     ["json_schema"], "context_overflow"),
    ("This model's context limit is 8192 tokens. However, you requested 10000 tokens.",
     ["json_schema"], "context_overflow"),
    ("The maximum context window is 8192 tokens. Unsupported response format.",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("The request used structured output. The maximum context window is 8,192 tokens. "
     "However, you requested 10,000 tokens.", ["json_schema"], "context_overflow"),
    ("The request used structured output. The maximum context window is 8,192 tokens.",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("invalid grammar: the maximum context window is 8,192 tokens. However, you requested 10,000 tokens.",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("The context window is 8,192 tokens. However, you requested 100 tokens. Unsupported schema.",
     ["json_schema", "json_object", "plain"], "http_rejection"),
    ("maximum context size of 1,048,576 tokens", ["json_schema"], "context_overflow"),
    ("input token count exceeds 8,192 tokens", ["json_schema"], "context_overflow"),
    ("maximum context length is 8,19 tokens", ["json_schema", "json_object", "plain"], "http_rejection"),
    ("request (20000 tokens) exceeds the available context size (16384 tokens), try increasing it",
     ["json_schema"], "context_overflow"),
    ("number of repetitions exceeds sane defaults, please reduce the number of repetitions",
     ["json_schema", "json_object", "plain"], "http_rejection"),
])
def test_formatted_chat_steps_down_only_for_a_refused_format(monkeypatch, message, sent_formats, rejection):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    sent, downgraded = [], []
    result = local_llm.formatted_chat(
        "synthetic", endpoint=local_llm.ENDPOINT, model="synthetic", fmt="schema",
        client_route="mcs.extract", schema=_SCHEMA, request_fn=_rejecting_wire(sent, message),
        on_downgrade=lambda fmt, *_: downgraded.append(fmt))
    assert sent == sent_formats
    assert (result.sends, result.downgrades, len(downgraded)) == (len(sent), len(sent) - 1, len(sent) - 1)
    assert result.outcome == "http_status" and result.response["rejection"] == rejection


@pytest.mark.parametrize("status", [400, 404, 422])
@pytest.mark.parametrize("error", [
    {"code": "rate_limit_exceeded"}, {"type": "insufficient_quota"},
    {"code": "rate_limit_exceeded", "message": "rate limit for structured output"},
    {"type": "insufficient_quota", "message": "schema requests exceed available quota"},
    {"code": "model_not_found", "message": "structured output unavailable"},
    {"type": "model_not_found"},
    {"code": "model_not_found", "message": 'Invalid grammar: "Unexpected literal. Quota exceeded."'},
    {"message": 'Invalid grammar: "Unexpected literal. context_length_exceeded". You exceeded your current quota.'},
    {"code": "invalid_request_error", "message": "Structured output requests: you exceeded your current quota."},
    {"message": "You exceeded your current quota. The request used structured output."},
    {"message": "This model's maximum context window is 8,192 tokens. However, you requested 10,000 tokens."},
    {"message": "maximum context length is 8,192 tokens"},
    {"message": "model name is too long"},
    {"message": "input token count exceeds maximum of 60000 tokens per minute"},
    {"code": "context_length_exceeded", "message": "schema"},
])
def test_probe_keeps_send_evidence_without_downgrading_an_unrelated_refusal(monkeypatch, status, error):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    memory, evidence, posts = {}, {}, []

    def send(endpoint, method, body, timeout, deadline):
        if method == "GET":
            return 200, {}, b"[]"
        posts.append(body["response_format"]["type"])
        if len(posts) == 1:
            return status, {}, json.dumps({"error": error}).encode()
        return 200, {}, json.dumps({"choices": [{
            "message": {"content": '{"probe":"schema"}'}, "finish_reason": "stop"}]}).encode()

    def probe(out):
        return local_llm.probe_format_cached(local_llm.ENDPOINT, "synthetic", _SCHEMA, memory=memory,
                                             client_route="mcs.extract", request_fn=send, error_out=out)

    assert probe(evidence) is None and not memory
    assert evidence["sent"] is True and evidence["statuses"] == [status] and evidence["status"] == status
    assert posts == ["json_schema"]
    assert probe({}) == "schema" and posts == ["json_schema", "json_schema"]


@pytest.mark.parametrize("schema,statuses,probes_again", [
    (None, [500], True), (_SCHEMA, [500, 502], True), (_SCHEMA, [400, 500], True),
    (None, [400], False), (_SCHEMA, [400, 422], False),
])
def test_plain_verdict_reached_past_a_server_error_is_not_remembered(
        monkeypatch, schema, statuses, probes_again):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    replies = list(statuses)
    posts = []

    def send(endpoint, method, body, timeout, deadline=None):
        if method == "GET":
            return 200, {}, b"[]"
        posts.append(body["response_format"]["type"])
        if replies:
            return replies.pop(0), {}, b""
        content = '{"probe": "schema"}' if posts[-1] == "json_schema" else '{"ok": true}'
        return 200, {}, json.dumps({"choices": [{
            "message": {"content": content}, "finish_reason": "stop"}]}).encode()

    memory = {}
    probe = lambda: local_llm.probe_format_cached(  # noqa: E731
        local_llm.ENDPOINT, "synthetic", schema, memory=memory,
        client_route="mcs.extract", request_fn=send)
    assert probe() == "plain" and len(posts) == len(statuses)
    recovered = "object" if schema is None else "schema"
    assert probe() == (recovered if probes_again else "plain")
    assert len(posts) == len(statuses) + probes_again


@pytest.mark.parametrize("status,first_mode,expected_posts", [
    (400, None, ["json_schema"]),  # deadline between formats
    (408, None, ["json_schema"]),
    (429, None, ["json_schema"]),
    (503, None, ["json_schema"]),
    (200, "plain", ["json_schema"]),  # malformed HTTP 200
    (500, "object", ["json_schema", "json_object"]),
])
def test_transient_probe_failure_recovers_schema_on_next_call(
        monkeypatch, status, first_mode, expected_posts):
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    now = [100.0]
    monkeypatch.setattr(local_llm.time, "monotonic", lambda: now[0])
    posts = []
    memory = {}

    def send(endpoint, method, body, timeout, deadline):
        if method == "GET":
            return 200, {}, b"[]"
        posts.append(body["response_format"]["type"])
        if len(posts) == 1:
            if status == 400:
                now[0] = deadline
            return status, {}, b""
        text = '{"probe":"schema"}' if posts[-1] == "json_schema" else '{"ok":true}'
        return 200, {}, json.dumps({"choices": [{
            "message": {"content": text}, "finish_reason": "stop"}]}).encode()

    def probe(error):
        return local_llm.probe_format_cached(
            local_llm.ENDPOINT, "synthetic", _SCHEMA, memory=memory,
            client_route="mcs.extract", request_fn=send, error_out=error)

    error = {}
    assert probe(error) == first_mode
    assert posts == expected_posts
    assert error["sent"] is True
    if first_mode is None:
        assert not memory
        assert error["statuses"] == [status]
    assert probe({}) == "schema"
    assert posts == [*expected_posts, "json_schema"]
