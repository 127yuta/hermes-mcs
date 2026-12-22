"""Synthetic model and slot probes for managed Strata profiles."""
import json

import pytest

import environment_diagnostics
import llm_switch
import local_llm


@pytest.mark.parametrize("case", [
    "missing_ctx", "short_ctx", "invalid_ctx", "large_ctx", "busy", "bad_profile",
    "managed", "other_port", "wrong_model", "multiple", "missing_id", "missing_data",
    "timeout", "stale_three", "unknown_three", "other_three", "unmanaged_three", "stale_two",
    "journal_three", "short_three",
    "ordinary", "no_marker", "no_profile", "wrong_profile", "zero", "two", "three",
])
def test_strata_slot_requirement(monkeypatch, tmp_path, case):
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path)
    model = "base" if case in {"ordinary", "no_marker"} else "synthetic"
    if case not in {"no_marker", "unmanaged_three"}:
        (tmp_path / "active").write_text(model)
    if case not in {"no_profile", "unmanaged_three"}:
        (tmp_path / "profile.json").write_text(json.dumps({
            "qwen": "base", "inkling": "other" if case == "wrong_profile" else "synthetic",
        }))
    if case == "bad_profile":
        (tmp_path / "profile.json").write_text("{")
    endpoint = llm_switch.ENDPOINT
    if case in {"other_port", "other_three"}:
        endpoint = endpoint.replace(":8080", ":9090")
    models, slots = local_llm.probe_urls(endpoint)
    if case == "other_three":
        (tmp_path / "pending").touch()
    if case in {"journal_three", "other_three"}:
        (tmp_path / "restore.json").write_text("{}")
    metadata = {
        "journal_three": {"data": [{"id": "base"}]},
        "stale_three": {"data": [{"id": "base"}]},
        "stale_two": {"data": [{"id": "base"}]},
        "unknown_three": {},
        "other_three": {},
        "unmanaged_three": {},
        "wrong_model": {"data": [{"id": "other"}]},
        "multiple": {"data": [{"id": model}, {"id": "other"}]},
        "missing_id": {"data": [{}]},
        "missing_data": {},
    }.get(case, {"data": [{"id": model}]})
    count = {"zero": 0, "two": 2, "three": 3}.get(case.split("_")[-1], 1)
    slot = {
        "managed": {"n_ctx": 16384},
        "busy": {"n_ctx": 16384, "is_processing": True},
        "large_ctx": {"n_ctx": 32768},
        "short_ctx": {"n_ctx": 16383},
        "invalid_ctx": {"n_ctx": "16384"},
    }.get(case, {})
    probes = [slot] * count
    if case in {"three", "short_three"}:
        probes = [{"n_ctx": 16384} for _ in range(count)]
        if case == "short_three":
            probes[-1]["n_ctx"] = 8192
    calls = []

    def request(url, method, body, timeout, *, deadline):
        calls.append((url, method, deadline))
        if case == "timeout":
            raise TimeoutError
        return 200, {}, json.dumps({models: metadata, slots: probes}[url]).encode()

    monkeypatch.setattr(local_llm, "bounded_request", request)
    errors, warnings = environment_diagnostics.check_llm(
        {"local_llm": {"url": endpoint, "model": model}}, deadline=42)
    assert not warnings
    if case == "journal_three":
        assert calls == [(models, "GET", 42)]
        assert len(errors) == 1 and "元のモデルに復旧" in errors[0] and "再同期" not in errors[0]
        return
    if case in {"timeout", "wrong_model", "multiple", "missing_id", "missing_data", "ordinary",
                "no_profile", "wrong_profile", "bad_profile", "stale_three", "unknown_three", "stale_two"}:
        assert calls == [(models, "GET", 42)]
        assert len(errors) == 1 and "モデルID" in errors[0] and "qwen" in errors[0]
        assert "再同期" in errors[0] and "SLOT_COUNT" not in errors[0]
        return
    assert calls == [(models, "GET", 42), (slots, "GET", 42)]
    if case in {"missing_ctx", "short_ctx", "invalid_ctx", "short_three"}:
        assert len(errors) == 1 and "n_ctx" in errors[0] and "16384" in errors[0]
        assert ("不足" if case in {"short_ctx", "short_three"} else "不明") in errors[0]
    elif case in {"managed", "large_ctx", "busy", "three", "other_three", "unmanaged_three"}:
        assert not errors
    else:
        assert len(errors) == 1 and "同時処理枠" in errors[0]


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("marker", ["pending", "restore.json", "both"])
def test_strata_reserved(monkeypatch, tmp_path, active, marker):
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path)
    (tmp_path / "profile.json").write_text(json.dumps({"qwen": "base", "inkling": "synthetic"}))
    if active:
        (tmp_path / "active").write_text("synthetic")
    for name in ("pending", "restore.json"):
        if marker in {name, "both"}:
            (tmp_path / name).touch()
    calls = []

    def request(url, method, body, timeout):
        calls.append((url, method))
        return 200, {}, b'{"data":[{"id":"synthetic"}]}'

    monkeypatch.setattr(local_llm, "bounded_request", request)
    errors, warnings = environment_diagnostics.check_llm({"local_llm": {"model": "base"}})
    if marker == "pending":
        assert not warnings and len(errors) == 1 and "切替" in errors[0]
        assert not calls
    else:
        assert not errors and len(warnings) == 1 and "保留" in warnings[0] and "再同期" not in warnings[0]
        probe = active and marker == "restore.json"
        assert calls == ([(local_llm.probe_urls(llm_switch.ENDPOINT)[0], "GET")] if probe else [])
    assert not (tmp_path / "lock").exists()


@pytest.mark.parametrize("profile", ['{"qwen":"base"}', '{}', '{'])
def test_strata_inactive_config_mismatch(monkeypatch, tmp_path, profile):
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path)
    (tmp_path / "profile.json").write_text(profile)
    monkeypatch.setattr(local_llm, "bounded_request", lambda *args: pytest.fail("unexpected probe"))
    errors, warnings = environment_diagnostics.check_llm({"local_llm": {"model": "synthetic"}})
    assert not warnings and len(errors) == 1 and "local_llm.model" in errors[0] and "qwen" in errors[0]


@pytest.mark.parametrize("ids,warned", [
    (["Qwen3.5-9B"], False),
    (["/Users/synthetic/models/Qwen3.5-9B-Q4_K_M.gguf"], False),
    (["embedding", "Qwen3.5-9B"], False),
    ([], False),
    (["/Users/synthetic/models/Qwen3.8-27B-UD-Q4_K_M.gguf"], True),
])
@pytest.mark.parametrize("slots_raw", [b"[{}, {}, {}]", b"{"])
def test_ordinary_server_with_another_model_warns_without_its_path(monkeypatch, tmp_path, ids, warned, slots_raw):
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path / "absent")
    models = json.dumps({"data": [{"id": name} for name in ids]}).encode()
    monkeypatch.setattr(local_llm, "bounded_request",
                        lambda url, *args: (200, {}, slots_raw if url.endswith("/slots") else models))
    errors, warnings = environment_diagnostics.check_llm({"local_llm": {"model": "Qwen3.5-9B"}})
    mismatch = [text for text in warnings if "モデル名" in text]
    assert not errors and len(mismatch) == warned
    assert len(warnings) - len(mismatch) == (slots_raw == b"{")
    if warned:
        assert "Qwen3.8-27B-UD-Q4_K_M" in mismatch[0] and "Qwen3.5-9B" in mismatch[0]
        assert "--alias" in mismatch[0] and "AIモデル名" in mismatch[0] and "/Users" not in mismatch[0]


def test_long_aliases_that_look_alike_are_compared_before_shortening():
    configured = "Synthetic-" + "a" * 80
    models = json.dumps({"data": [{"id": "/synthetic/private/" + configured + "-Q8_0.gguf"}]}).encode()
    warning = environment_diagnostics._served_model_warning(configured + "-Q4_K_M", models)
    assert "先頭の80文字" in warning and "一致しません" in warning and "/synthetic" not in warning
    assert environment_diagnostics._served_model_warning(configured, models) is None


def test_localhost_spelling_reports_an_unfinished_switch(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path)
    (tmp_path / "pending").touch()
    monkeypatch.setattr(local_llm, "bounded_request", lambda *args: pytest.fail("unexpected probe"))
    errors, _ = environment_diagnostics.check_llm(
        {"local_llm": {"url": llm_switch.ENDPOINT.replace("127.0.0.1", "localhost")}})
    assert len(errors) == 1 and "切替" in errors[0]
