"""Structured-output ("-s") cloud profiles: one schema conversion, the wire bodies of both
providers, the request-contract checks and the unchanged duplicate-purchase identity."""
from contextlib import closing
import copy
import json
import time
from types import SimpleNamespace

import pytest

import anthropic_client
import cloud_client
import cloud_inference
import cloud_policy as policy
import cloud_profile_contract
import cloud_request_guard
import cloud_usage_accounting as accounting
import extract_schema
import openai_client
import patient_context_plan
import semantic_transport
from anthropic_client import AnthropicError
from ledger import Ledger

# The (model, effort) pairs every earlier release could record; results made under
# them stay displayable only while each pair stays valid.
EARLIER_ANTHROPIC_PAIRS = {(anthropic_client.MODEL, None), (anthropic_client.MODEL, "medium"),
                           (anthropic_client.SONNET_MODEL, "medium"), (anthropic_client.SONNET_MODEL, "high")}
EARLIER_OPENAI_PAIRS = {(openai_client.MODEL, "low"), (openai_client.MODEL, "medium"),
                        (openai_client.SOL_MODEL, "medium"), (openai_client.SOL_MODEL, "high"),
                        (openai_client.SOL62_MODEL, "medium"), (openai_client.SOL62_MODEL, "high")}
SYNTHETIC_SCHEMA = {"type": "object", "additionalProperties": False,
                    "properties": {"items": {"type": "array", "minItems": 1, "maxItems": 5, "uniqueItems": True,
                                             "items": {"type": "string", "minLength": 1, "pattern": "^x"}},
                                   "count": {"type": ["integer", "null"], "minimum": 0}},
                    "required": ["items", "count"]}
CONVERTED = {"type": "object", "additionalProperties": False,
             "properties": {"items": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                            "count": {"type": ["integer", "null"]}},
             "required": ["items", "count"]}


def test_conversion_drops_only_value_constraints_and_is_stable():
    original = copy.deepcopy(SYNTHETIC_SCHEMA)
    converted = cloud_client.structured_schema(SYNTHETIC_SCHEMA)
    assert converted == CONVERTED
    assert cloud_client.structured_schema(converted) == converted
    assert SYNTHETIC_SCHEMA == original, "the local schema is never modified"
    assert "uniqueItems" not in json.dumps(converted)


def test_patient_context_schemas_keep_strict_shape():
    summary = patient_context_plan.summary_response_schema()
    assert cloud_client.structured_schema(summary) == summary
    for count, expected_u in ((None, {"type": "integer"}), (3, {"type": "integer", "enum": [0, 1, 2]})):
        converted = cloud_client.structured_schema(patient_context_plan.scan_response_schema(count))
        assert converted is not None
        assert cloud_client.structured_schema(converted) == converted
        item = converted["properties"]["new"]["items"]
        assert item["properties"]["u"] == {"type": "array", "items": expected_u}
        assert item["properties"]["details"]["items"]["properties"]["value"] == {"type": "string"}
        assert "maxItems" not in json.dumps(converted) and "maxLength" not in json.dumps(converted)


def test_semantic_summary_schema_loses_its_bounds_only():
    converted = cloud_client.structured_schema(semantic_transport._SUMMARY_RESPONSE_SCHEMA)
    claim = converted["properties"]["claims"]["items"]
    assert claim["properties"]["text"] == {"type": "string"}
    assert claim["properties"]["fact_refs"] == {"type": "array", "items": {"type": "integer"}}
    assert claim["required"] == semantic_transport._SUMMARY_RESPONSE_SCHEMA[
        "properties"]["claims"]["items"]["required"]


def test_extraction_schema_has_no_strict_form():
    # Optional properties and more than 16 union-typed fields: neither provider takes it.
    assert cloud_client.structured_schema(extract_schema.SCHEMA_BATCH["schema"]) is None


@pytest.mark.parametrize("schema", [
    {"type": "array", "items": {"type": "string"}},
    {"type": "object", "properties": {"a": {"type": "string"}}, "required": [], "additionalProperties": False},
    {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]},
    {"type": "object", "properties": {"a": {"oneOf": [{"type": "string"}]}}, "required": ["a"],
     "additionalProperties": False},
    {"type": "object", "properties": {"a": {"type": ["object", "null"]}}, "required": ["a"],
     "additionalProperties": False},
    {"type": "object", "properties": {f"p{i}": {"type": ["string", "null"]} for i in range(17)},
     "required": [f"p{i}" for i in range(17)], "additionalProperties": False},
    None,
])
def test_schemas_without_a_strict_form_are_not_sent(schema):
    assert cloud_client.structured_schema(schema) is None


def test_response_format_needs_a_wire_safe_name():
    assert cloud_client.response_format(SYNTHETIC_SCHEMA, "synthetic_scan") == {
        "name": "synthetic_scan", "schema": CONVERTED}
    assert cloud_client.response_format(SYNTHETIC_SCHEMA, "合成") is None
    assert cloud_client.response_format(SYNTHETIC_SCHEMA, None) is None


def test_structured_profiles_reuse_their_base_pair_and_contract():
    for module, earlier in ((anthropic_client, EARLIER_ANTHROPIC_PAIRS), (openai_client, EARLIER_OPENAI_PAIRS)):
        assert earlier <= module.VALID_MODEL_EFFORTS
        structured = [name for name in module.PROFILE_DEFINITIONS if module.structured_profile(name)]
        assert structured
        for name in structured:
            base = name.removesuffix("-s")
            assert module.PROFILE_DEFINITIONS[name] == module.PROFILE_DEFINITIONS[base]
            assert not module.structured_profile(base)
        assert set(module.ATTEMPT_TIMEOUTS) == module.VALID_MODEL_EFFORTS
    assert not anthropic_client.structured_profile("unknown-s")
    assert not openai_client.structured_profile(None)


def _anthropic_body(profile, response_format=None):
    model, effort = anthropic_client.PROFILE_DEFINITIONS[profile]
    client = anthropic_client.AnthropicClient("synthetic", model=model, effort=effort)
    return (client.body("synthetic prompt", 100, None) if response_format is None
            else client.body("synthetic prompt", 100, None, response_format=response_format))


def test_anthropic_wire_body_and_contract():
    fmt = cloud_client.response_format(SYNTHETIC_SCHEMA, "synthetic_scan")
    body = _anthropic_body("haiku-medium-s", fmt)
    assert body["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": CONVERTED}}
    structured = {"effort": "medium", "profile": "haiku-medium-s"}
    plain = {"effort": "medium", "profile": "haiku-medium"}
    assert anthropic_client.request_contract_error(body, structured) is None
    assert anthropic_client.request_contract_error(_anthropic_body("haiku-medium-s"), structured) is None
    assert anthropic_client.request_contract_error(_anthropic_body("haiku-medium"), plain) is None
    assert anthropic_client.request_contract_error(body, plain) == "cloud_profile_invalid"
    assert anthropic_client.request_contract_error(body, None) == "cloud_profile_invalid"
    raw = {**body, "output_config": {"effort": "medium", "format": {"type": "json_schema",
                                                                    "schema": SYNTHETIC_SCHEMA}}}
    assert anthropic_client.request_contract_error(raw, structured) == "cloud_profile_invalid"
    extra = {**body, "output_config": {**body["output_config"], "task_budget": {}}}
    assert anthropic_client.request_contract_error(extra, structured) == "cloud_profile_invalid"
    # The original Haiku contract keeps its exact wire body and check.
    assert anthropic_client.request_contract_error({"output_config": {"effort": "low"}}, {"effort": None}) is None


def _openai_body(profile, response_format=None):
    model, effort = openai_client.PROFILE_DEFINITIONS[profile]
    client = openai_client.OpenAIClient("synthetic", model=model, effort=effort)
    return (client.body("synthetic prompt", 100, None) if response_format is None
            else client.body("synthetic prompt", 100, None, response_format=response_format))


def test_openai_wire_body_and_contract():
    fmt = cloud_client.response_format(SYNTHETIC_SCHEMA, "synthetic_scan")
    body = _openai_body("luna-medium-s", fmt)
    assert body["text"] == {"format": {"type": "json_schema", "name": "synthetic_scan",
                                       "schema": CONVERTED, "strict": True}}
    posted = openai_client.OpenAIClient("synthetic", model=openai_client.MODEL, effort="medium").wire(body, None)
    assert posted["text"] == body["text"]
    structured = {"effort": "medium", "profile": "luna-medium-s"}
    assert openai_client.request_contract_error(body, structured) is None
    assert openai_client.request_contract_error(_openai_body("luna-medium-s"), structured) is None
    assert openai_client.request_contract_error(body, {"effort": "medium", "profile": "luna-medium"}) == \
        "cloud_profile_invalid"
    assert openai_client.request_contract_error({**body, "reasoning": {"effort": "low"}}, None) == \
        "cloud_profile_invalid"
    loose = {**body, "text": {"format": {**body["text"]["format"], "strict": False}}}
    assert openai_client.request_contract_error(loose, structured) == "cloud_profile_invalid"


def test_openai_legacy_low_proof_ignores_the_schema():
    plain = openai_client.OpenAIClient("synthetic").body("synthetic prompt", 8192, None)
    previous = {"model": openai_client.MODEL, "max_tokens": 8192, "request_fp": policy.payload_hash(plain)}
    fmt = cloud_client.response_format(SYNTHETIC_SCHEMA, "synthetic_scan")
    structured = openai_client.OpenAIClient("synthetic").body("synthetic prompt", 8192, None, response_format=fmt)
    assert openai_client.legacy_request_effort(previous, plain) == "low"
    assert openai_client.legacy_request_effort(previous, structured) == "low"


def test_schema_never_changes_the_duplicate_purchase_identity():
    fmt = cloud_client.response_format(SYNTHETIC_SCHEMA, "synthetic_scan")
    for build, base in ((_anthropic_body, "haiku-medium"), (_openai_body, "luna-medium")):
        plain, structured = build(base), build(base + "-s", fmt)
        assert cloud_request_guard._logical_request_fp(plain) == cloud_request_guard._logical_request_fp(structured)
        assert policy.payload_hash(plain) != policy.payload_hash(structured)
    # A success bought under the base profile is not bought again under its "-s" twin.
    previous = {"model": anthropic_client.MODEL, "effort": "medium"}
    candidate = {"model": anthropic_client.MODEL, "effort": "medium", "profile": "haiku-medium-s"}
    assert not cloud_request_guard._selection_differs(previous, candidate, _anthropic_body("haiku-medium-s", fmt))
    assert not cloud_request_guard._answer_stale(previous, candidate, _anthropic_body("haiku-medium-s", fmt),
                                                 lambda contract: False)
    for module in (anthropic_client, openai_client):
        for name, (model, effort) in module.PROFILE_DEFINITIONS.items():
            if module.structured_profile(name):
                assert cloud_inference.cloud_provider_contract(selection={
                    "provider": module.client_class().PROVIDER, "model": model, "effort": effort,
                    "profile": name}) == module.provider_contract(model, effort)


def test_reservation_input_counts_the_schema():
    fmt = cloud_client.response_format(SYNTHETIC_SCHEMA, "synthetic_scan")
    for build, base in ((_anthropic_body, "haiku-medium"), (_openai_body, "luna-medium")):
        extra = len(json.dumps(CONVERTED, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        assert accounting.input_bound(build(base + "-s", fmt)) == accounting.input_bound(build(base)) + extra


def test_unit_sends_the_schema_only_under_a_structured_profile():
    sent = []

    class Client:
        def body(self, prompt, tokens, prefix, **kw):
            sent.append(kw)
            return {}

    def unit(profile):
        return SimpleNamespace(client=Client(), selection={"provider": "anthropic", "profile": profile})

    method = cloud_inference.CloudInferenceUnit
    structured = unit("haiku-medium-s")
    fmt = method._response_format(structured, SYNTHETIC_SCHEMA, "synthetic_scan")
    assert fmt == {"name": "synthetic_scan", "schema": CONVERTED}
    assert method._response_format(unit("haiku-medium"), SYNTHETIC_SCHEMA, "synthetic_scan") is None
    assert method._response_format(unit(None), SYNTHETIC_SCHEMA, "synthetic_scan") is None
    assert method._response_format(structured, None, "synthetic_scan") is None
    assert method._response_format(structured, extract_schema.SCHEMA_BATCH["schema"], "extract") is None
    method._body(structured, "p", 10, None, None)
    method._body(structured, "p", 10, None, fmt)
    assert sent == [{}, {"response_format": fmt}]


def test_structured_profile_reserves_and_refuses_a_foreign_schema(tmp_path, monkeypatch):
    monkeypatch.setattr(policy, "pricing_valid", lambda *args, **kwargs: True)
    cfg = {"cloud_llm": {"mode": "on", "provider": "openai", "project_ids": [1],
                         "provider_profiles": {"openai": {"patient_context": "luna-medium-s"}}}}
    selection, errors = cloud_profile_contract.resolve_profile(cfg, route="patient_context", purpose="patient_context")
    assert not errors and selection["profile"] == "luna-medium-s"
    instance = openai_client.OpenAIClient("synthetic", model=selection["model"], effort=selection["effort"])
    fmt = cloud_client.response_format(patient_context_plan.summary_response_schema(), "patient_context_summary")
    body = instance.body("synthetic prompt", selection["max_tokens"], None, response_format=fmt)
    with closing(Ledger(str(tmp_path / "synthetic.db"))) as ledger:
        reserve = policy.usage_reserver(ledger, cfg, route="patient_context", project_id=1,
                                        unit_key="synthetic", selection=selection)
        loose = {**body, "text": {"format": {**body["text"]["format"], "strict": False}}}
        with pytest.raises(AnthropicError, match="contract_error"):
            reserve(loose, 2)
        assert not ledger.artifacts("cloud_usage_reserve")
        reservation = reserve(body, 2)
        assert (reservation["model"], reservation["effort"], reservation["profile"]) == (
            openai_client.MODEL, "medium", "luna-medium-s")
        assert reservation["request_fp"] == policy.payload_hash(body)
        assert reservation["logical_request_fp"] == cloud_request_guard._logical_request_fp(
            instance.body("synthetic prompt", selection["max_tokens"], None))


def test_complete_posts_the_validated_schema():
    posted = []
    reply = {"model": anthropic_client.MODEL, "stop_reason": "end_turn",
             "content": [{"type": "text", "text": '{"fact_ids":[]}'}],
             "usage": {"input_tokens": 10, "output_tokens": 5}}
    client = anthropic_client.AnthropicClient(
        "synthetic", model=anthropic_client.MODEL, effort="medium",
        post_fn=lambda body, timeout: (posted.append(body) or 200, {}, json.dumps(reply).encode()))
    fmt = cloud_client.response_format(patient_context_plan.summary_response_schema(), "patient_context_summary")
    result = client.complete("synthetic prompt", deadline=time.monotonic() + 10, max_tokens=100,
                             reserve_fn=lambda *args: None, response_format=fmt)
    assert result["text"] == '{"fact_ids":[]}'
    assert posted[0]["output_config"]["format"] == {"type": "json_schema", "schema": fmt["schema"]}
    with pytest.raises(ValueError, match="response_format_invalid"):
        client.complete("synthetic prompt", deadline=time.monotonic() + 10, max_tokens=100,
                        reserve_fn=lambda *args: None,
                        response_format={"name": "x", "schema": SYNTHETIC_SCHEMA})


def test_cloud_summary_part_sends_the_schema_of_the_part_being_asked():
    import semantic_llm
    import semantic_summary_chunks as chunks
    part = chunks.part_schema([0, 1, 2], semantic_llm.CLAIM_SECTIONS, semantic_llm.CLAIM_KINDS,
                              semantic_llm.FACT_STATUSES, semantic_llm.POLARITIES)
    with semantic_transport.inference_targets("synthetic-generation"):
        assert semantic_transport._cloud_summary_schema() == {}
        semantic_transport.set_inference_target(1, "facts")
        assert semantic_transport._cloud_summary_schema() == {}
        semantic_transport.set_inference_target(1, "summary")
        whole = semantic_transport._cloud_summary_schema()
        assert whole["response_schema"] is semantic_transport._SUMMARY_RESPONSE_SCHEMA
        with semantic_transport.summary_request(system="synthetic fixed head", schema=part):
            asked = semantic_transport._cloud_summary_schema()
    # The cloud answer must follow the same part schema the local call uses.
    assert asked == {"response_schema": part, "schema_name": semantic_transport._SUMMARY_SCHEMA_NAME}
    assert cloud_client.structured_schema(part) is not None
