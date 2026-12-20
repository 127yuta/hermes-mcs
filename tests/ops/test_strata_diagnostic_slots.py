"""Synthetic model and slot probes for managed Strata profiles."""
import json

import pytest

import environment_diagnostics
import llm_switch
import local_llm


@pytest.mark.parametrize("case", [
    "missing_ctx", "short_ctx", "invalid_ctx", "large_ctx", "busy", "bad_profile",
    "managed", "other_port", "wrong_model", "multiple", "missing_id", "missing_data",
    "ordinary", "no_marker", "no_profile", "wrong_profile", "zero", "two", "three",
])
def test_strata_slot_requirement(monkeypatch, tmp_path, case):
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path)
    model = "base" if case == "ordinary" else "synthetic"
    if case != "no_marker":
        (tmp_path / "active").write_text(model)
    if case != "no_profile":
        (tmp_path / "profile.json").write_text(json.dumps({
            "qwen": "base", "inkling": "other" if case == "wrong_profile" else "synthetic",
        }))
    if case == "bad_profile":
        (tmp_path / "profile.json").write_text("{")
    endpoint = llm_switch.ENDPOINT
    if case == "other_port":
        endpoint = endpoint.replace(":8080", ":9090")
    models, slots = local_llm.probe_urls(endpoint)
    metadata = {
        "wrong_model": {"data": [{"id": "other"}]},
        "multiple": {"data": [{"id": model}, {"id": "other"}]},
        "missing_id": {"data": [{}]},
        "missing_data": {},
    }.get(case, {"data": [{"id": model}]})
    count = {"zero": 0, "two": 2, "three": 3}.get(case, 1)
    slot = {
        "managed": {"n_ctx": 16384},
        "busy": {"n_ctx": 16384, "is_processing": True},
        "large_ctx": {"n_ctx": 32768},
        "short_ctx": {"n_ctx": 16383},
        "invalid_ctx": {"n_ctx": "16384"},
    }.get(case, {})
    calls = []

    def request(url, method, body, timeout, *, deadline):
        calls.append((url, method, deadline))
        return 200, {}, json.dumps({models: metadata, slots: [slot] * count}[url]).encode()

    monkeypatch.setattr(local_llm, "bounded_request", request)
    errors, warnings = environment_diagnostics.check_llm(
        {"local_llm": {"url": endpoint, "model": model}}, deadline=42)
    assert calls == [(models, "GET", 42), (slots, "GET", 42)]
    assert not warnings
    if case in {"missing_ctx", "short_ctx", "invalid_ctx"}:
        assert len(errors) == 1 and "n_ctx" in errors[0] and "16384" in errors[0]
        assert ("不足" if case == "short_ctx" else "不明") in errors[0]
    elif case in {"managed", "large_ctx", "busy", "three"}:
        assert not errors
    else:
        assert len(errors) == 1 and "同時処理枠" in errors[0]
