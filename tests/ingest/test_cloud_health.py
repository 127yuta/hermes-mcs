"""Cloud stops appear as fixed health reasons, independent of semantic rollout."""
import json
import time

import pytest

import cloud_policy
import external_transfer
import health_report
import backlog_health
import health_alert_text
import mcs_util
import provider_registry
from anthropic_client import AnthropicError
from common_testkit import ledger_fixture
import cloud_circuit

db = ledger_fixture(name="db")
CFG = {"cloud_llm": {"daily_cost_limit_usd": 2}}   # no mode: on with a key and a spending cap


@pytest.mark.parametrize(("provider", "order", "keys", "selected", "reason"), [
    ("anthropic", ["openai", "anthropic"], {"anthropic": True, "openai": False}, "anthropic", None),
    ("openai", ["anthropic", "openai"], {"anthropic": False, "openai": True}, "openai", None),
    ("anthropic", ["openai", "anthropic"], {"anthropic": False, "openai": True}, "anthropic", "no_api_key"),
    ("openai", ["anthropic", "openai"], {"anthropic": True, "openai": False}, "openai", "no_api_key"),
    ("auto", ["openai", "anthropic"], {"anthropic": True, "openai": True}, "openai", None),
    ("auto", ["openai", "anthropic"], {"anthropic": True, "openai": False}, "anthropic", None),
    ("auto", ["openai", "anthropic"], {"anthropic": False, "openai": False}, "openai", "no_api_key"),
])
def test_cloud_stop_uses_the_passed_provider_snapshot(db, monkeypatch, provider, order, keys, selected, reason):
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1],
                         "provider": provider, "provider_order": order},
           "semantic": {"mode": "off"}}
    monkeypatch.setattr(cloud_policy, "provider_key", lambda name, root=None: "synthetic-key" if keys[name] else None)
    monkeypatch.setattr(mcs_util, "load_config", lambda *_args: pytest.fail("unexpected config reread"))
    models = []
    monkeypatch.setattr(cloud_policy, "global_block_reason", lambda _ledger, *, model: models.append(model))
    monkeypatch.setattr(health_report.llm_availability, "llm_down_for_s", lambda *_args, **_kwargs: None)
    before = db.db.total_changes
    assert backlog_health.cloud_stop_reason(db.db, cfg) == reason
    expected_reasons = [] if reason is None else ["cloud_llm_" + reason]
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == expected_reasons
    # A free route also asks about each provider new work may go to, to name a stopped one.
    offered = [name for name in (order if provider == "auto" else [provider]) if keys[name]] if reason is None else []
    assert models == [cloud_policy.PROVIDERS[name] for name in [selected, selected, *offered]]
    assert db.db.total_changes == before


@pytest.mark.parametrize("kind", ["auth_error", "payment_required", "pricing_unverified"])
def test_cloud_stop_is_visible_and_human_reset_clears_it(db, monkeypatch, kind):
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None, route=None: "synthetic-key")
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    cloud_circuit.record_circuit_result(db, AnthropicError(kind), kind="cloud_circuit")
    reason = "cloud_llm_" + kind
    assert health_report.backlog_stalls(db.db, CFG, time.time()) == [reason]
    assert all(health_alert_text._REASON_JA.get(reason) or health_alert_text._CLOUD_REASON_JA.get(reason))
    cloud_circuit.record_circuit_result(db, None, kind="cloud_circuit")
    assert backlog_health.cloud_stop_reason(db.db, CFG) == kind
    assert backlog_health.cloud_stop_reason(db.db, {}) is None   # unreadable config: the route is off
    cloud_policy.resume(db)
    assert backlog_health.cloud_stop_reason(db.db, CFG) is None


def test_disabled_scope_and_intentional_pause_do_not_raise_alarm(db, monkeypatch):
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: "synthetic-key")
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    cloud_circuit.record_circuit_result(db, AnthropicError("auth_error"), kind="cloud_circuit")
    for block in ({"mode": "off"}, {"mode": "dry_run", "project_ids": None},
                  {"project_ids": []}, {"routes": []}):
        assert backlog_health.cloud_stop_reason(db.db, {"cloud_llm": block}) is None
    cloud_policy.stop(db)
    assert backlog_health.cloud_stop_reason(db.db, {}) is None
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: None)
    assert backlog_health.cloud_stop_reason(db.db, {}) is None


def test_repeated_failure_is_bounded_and_error_text_never_enters_reason(db, monkeypatch):
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None, route=None: "synthetic-key")
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    # the unified cloud ceiling: the circuit opens only once consecutive
    # failures reach CLOUD_MAX_ATTEMPTS, never below it
    from llm_retry import CLOUD_MAX_ATTEMPTS
    for _ in range(CLOUD_MAX_ATTEMPTS - 1):
        cloud_circuit.record_circuit_result(db, AnthropicError("timeout", "synthetic-private-detail", retryable=True),
                                              kind="cloud_circuit")
    assert backlog_health.cloud_stop_reason(db.db, CFG) is None
    cloud_circuit.record_circuit_result(db, AnthropicError("timeout", "synthetic-private-detail", retryable=True),
                                          kind="cloud_circuit")
    assert backlog_health.cloud_stop_reason(db.db, CFG) == "circuit_open"
    db.artifact_add("cloud_circuit", json.dumps({"failure_class": "synthetic-private-detail"}))
    assert backlog_health.cloud_stop_reason(db.db, CFG) == "pricing_unverified"


@pytest.mark.parametrize("mode", ["on", "shadow"])
@pytest.mark.parametrize("scope", [None, [1], [1, 2]])
def test_explicit_cloud_without_key_warns_and_explains_local_continuation(db, monkeypatch, mode, scope):
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: None)
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    cfg = {"cloud_llm": {"mode": mode, "project_ids": scope}}
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == ["cloud_llm_no_api_key"]
    meaning, action = health_alert_text._CLOUD_REASON_JA["cloud_llm_no_api_key"]
    assert "ローカルLLM" in meaning and "継続" in meaning
    assert "利用先のキー" in action and ".env" in action and "0600" in action
    assert not db.artifacts("cloud_control") and not db.artifacts("cloud_circuit")


@pytest.mark.parametrize("provider,other", [("anthropic", "openai"), ("openai", "anthropic")])
@pytest.mark.parametrize("mode", ["on", "shadow"])
def test_provider_switch_is_an_intentional_stop_only_for_the_selected_provider(
        db, monkeypatch, tmp_path, provider, other, mode):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda **kw: True)
    key = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
    other_key = provider_registry.PROVIDER_MODULES[other].KEY_ENV
    switch = mcs_util.provider_switches()[key]
    env = tmp_path / ".env"
    env.write_text(f"{key}=synthetic-key\n{switch}=off\n{other_key}=synthetic-other\n")
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": mode, "provider": provider, "project_ids": [1]}}
    before = db.db.total_changes
    assert backlog_health.cloud_route_state(db.db, cfg) == "off"
    assert backlog_health.cloud_stop_reason(db.db, cfg) is None
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == []
    auto = {"cloud_llm": {**cfg["cloud_llm"], "provider": "auto", "provider_order": [provider, other]}}
    assert backlog_health.cloud_route_state(db.db, auto) is None
    assert health_report.backlog_stalls(db.db, auto, time.time()) == []
    env.write_text(f"{key}=synthetic-key\n{switch}=off\n{switch}=on\n")
    assert backlog_health.cloud_route_state(db.db, cfg) == "config_invalid"
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == ["cloud_llm_provider_switch_invalid"]
    assert db.db.total_changes == before


@pytest.mark.parametrize("first,second", [("openai", "anthropic"), ("anthropic", "openai")])
@pytest.mark.parametrize("switch,state,reasons", [
    ("off", "off", []),
    ("invalid", "config_invalid", ["cloud_llm_provider_switch_invalid"]),
])
def test_auto_diagnoses_the_registered_candidate_without_enabling_it(
        db, monkeypatch, tmp_path, first, second, switch, state, reasons):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    key = provider_registry.PROVIDER_MODULES[second].KEY_ENV
    env = tmp_path / ".env"
    env.write_text(f"{key}=synthetic-key\n{mcs_util.provider_switches()[key]}={switch}\n")
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": "on", "provider": "auto", "provider_order": [first, second], "project_ids": [1]}}
    before = db.db.total_changes
    assert backlog_health.cloud_route_state(db.db, cfg) == state
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == reasons
    assert cloud_policy.resolve_settings(cfg)[0]["provider"] == first
    assert cloud_policy.provider_key(second) is None
    assert db.db.total_changes == before


def test_only_configured_and_approved_candidates_count_for_diagnosis(db, monkeypatch, tmp_path):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    env = tmp_path / ".env"
    env.write_text("MCS_OPENAI_API_KEY=synthetic-key\nMCS_OPENAI_ENABLED=off\n")
    env.chmod(0o600)
    block = {"mode": "on", "project_ids": [1]}
    caps = {"daily_cost_limit_usd": 2, "monthly_cost_limit_usd": 20}
    for selection in ({"provider": "anthropic"}, {"provider_order": ["anthropic"]},
                      {"provider_budgets": {"anthropic": caps}}):
        assert backlog_health.cloud_route_state(db.db, {"cloud_llm": {**block, **selection}}) == "no_api_key"
    external_transfer.require(tmp_path)
    external_transfer.acknowledge(by="管理者", reason="合成の確認", services=["anthropic"],
                                  confirm_human=True, root=tmp_path)
    assert backlog_health.cloud_route_state(db.db, {"cloud_llm": block}) == "no_api_key"
    # When only the second provider is approved, the first provider's hold is irrelevant.
    external_transfer.acknowledge(by="管理者", reason="合成の確認", services=["openai"],
                                  confirm_human=True, root=tmp_path)
    assert health_report.backlog_stalls(db.db, {"cloud_llm": block}, time.time()) == []


@pytest.mark.parametrize("kind", ["no_api_key", "payment_required", "budget_exceeded", "auth_error"])
def test_jev_switch_suppresses_only_the_unavailable_key_alarm(db, monkeypatch, tmp_path, kind):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    env = tmp_path / ".env"
    env.write_text("TYPESAFE_API_KEY=synthetic-key\nMCS_JEV_ENABLED=off\n")
    env.chmod(0o600)
    cfg = {"semantic": {"mode": "assist", "judge": "jev", "project_ids": [1], "daily_request_budget": 10}}
    db.artifact_add("semantic_assess", "{}", meta={"technical_status": "error", "error_kind": kind})
    assert backlog_health.jev_block_reason(db.db) == kind
    expected = [] if kind == "no_api_key" else ["semantic_jev_" + kind]
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == expected


@pytest.mark.parametrize("block", [None, {}, {"project_ids": None}, {"mode": "off"},
    {"mode": "dry_run", "project_ids": None}, {"mode": "on", "project_ids": []},
    {"mode": "on", "project_ids": None, "routes": []},
    {"mode": "shadow", "project_ids": [1], "exclude_project_ids": [1]},
    {"mode": "on", "project_ids": None, "unknown": True}])
def test_keyless_auto_disabled_or_empty_cloud_scope_has_no_warning(db, monkeypatch, block):
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: None)
    cfg = {} if block is None else {"cloud_llm": block}
    assert backlog_health.cloud_stop_reason(db.db, cfg) is None


@pytest.mark.parametrize("mode", ["on", "shadow"])
def test_intentional_pause_suppresses_keyless_warning_without_clearing_stop(db, monkeypatch, mode):
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: None)
    cfg = {"cloud_llm": {"mode": mode, "project_ids": None}}
    cloud_policy.stop(db)
    before = [dict(row) for row in db.artifacts("cloud_control")]
    assert backlog_health.cloud_stop_reason(db.db, cfg) is None
    assert [dict(row) for row in db.artifacts("cloud_control")] == before


def test_keyless_warning_never_resets_terminal_cloud_failure(db, monkeypatch):
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    cloud_circuit.record_circuit_result(db, AnthropicError("auth_error"), kind="cloud_circuit")
    before = [dict(row) for row in db.artifacts("cloud_circuit")]
    cfg = {"cloud_llm": {"mode": "on", "project_ids": None}}
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None, route=None: None)
    assert backlog_health.cloud_stop_reason(db.db, cfg) == "no_api_key"
    assert [dict(row) for row in db.artifacts("cloud_circuit")] == before
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None, route=None: "synthetic-private-key")
    assert backlog_health.cloud_stop_reason(db.db, cfg) == "auth_error"
    assert "synthetic-private-key" not in str(health_alert_text._CLOUD_REASON_JA["cloud_llm_no_api_key"])


def test_database_restore_stops_cloud_sends_once_until_a_human_resumes(db, monkeypatch):
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: "synthetic-key")
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    restored_at = 1_790_000_000.123457
    with db.db:
        assert cloud_policy.pause_for_restore(db.db, restored_at, CFG) is True
        assert cloud_policy.pause_for_restore(db.db, restored_at, CFG) is False
    assert cloud_policy.global_block_reason(db) == "paused"
    assert backlog_health.cloud_stop_reason(db.db, CFG) == "restore_paused"
    assert health_report.backlog_stalls(db.db, CFG, time.time()) == ["cloud_llm_restore_paused"]
    summary, action = health_alert_text._CLOUD_REASON_JA["cloud_llm_restore_paused"]
    assert "復元" in summary and "cloud-llm resume --help" in action
    assert "--confirm-human" in action and "上限の集計にも入りません" in action
    assert "先に提供元の利用明細を確認" in action
    cloud_policy.resume(db)
    with db.db:   # the same restore never overrides the human decision
        assert cloud_policy.pause_for_restore(db.db, restored_at, CFG) is False
    assert cloud_policy.global_block_reason(db) is None
    assert backlog_health.cloud_stop_reason(db.db, CFG) is None
    with db.db:   # a later restore loses records again
        assert cloud_policy.pause_for_restore(db.db, restored_at + 60, CFG) is True
    cloud_policy.stop(db)   # a human stop on top is intended, not an alarm
    assert backlog_health.cloud_stop_reason(db.db, CFG) is None


@pytest.mark.parametrize("switch", ["on", "off"])
def test_restore_pause_is_visible_with_only_jev_registered(db, monkeypatch, tmp_path, switch):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    env = tmp_path / ".env"
    env.write_text(f"TYPESAFE_API_KEY=synthetic-key\nMCS_JEV_ENABLED={switch}\n")
    env.chmod(0o600)
    cfg = {"semantic": {"judge": "jev"}}
    with db.db:
        assert cloud_policy.pause_for_restore(db.db, 1_790_000_000, cfg)
    before = db.db.total_changes
    assert backlog_health.cloud_route_state(db.db, cfg) == "restore_paused"
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == ["cloud_llm_restore_paused"]
    assert db.db.total_changes == before
    cloud_policy.resume(db)
    assert backlog_health.cloud_route_state(db.db, cfg) == "off"
    assert health_report.backlog_stalls(db.db, cfg, time.time()) == []


@pytest.mark.parametrize(("cfg", "key", "reserved", "paused"), [
    ({}, None, False, False),                              # never configured, never used
    ({}, "synthetic-key", False, True),                    # a key alone turns the cloud on
    ({}, None, True, True),                                # paid requests are on record
    ({"cloud_llm": {"mode": "off"}}, None, False, True),   # configured: use after the backup is unknown
    (None, None, False, True),                             # unreadable config
])
def test_restore_spares_only_an_installation_without_any_cloud_trace(db, monkeypatch, cfg, key, reserved, paused):
    monkeypatch.setattr(cloud_policy, "provider_key", lambda name, root=None: key)
    if reserved:
        db.artifact_add(cloud_policy.KINDS[0], "{}")
    with db.db:
        assert cloud_policy.pause_for_restore(db.db, 1_790_000_000, cfg) is paused
    assert cloud_policy.restore_paused(db.db) is paused


@pytest.mark.parametrize("restored_at", [True, None, "1790000000", float("nan"), float("inf")])
def test_restore_pause_refuses_an_unusable_restore_time(db, restored_at):
    before = db.db.total_changes
    with pytest.raises(ValueError, match="restore_time_invalid"):
        cloud_policy.pause_for_restore(db.db, restored_at, CFG)
    assert db.db.total_changes == before


@pytest.mark.parametrize("stopped,keys,state", [
    (["anthropic"], ("anthropic", "openai"), None),                        # the other provider takes over
    (["openai"], ("anthropic", "openai"), None),
    (["anthropic"], ("anthropic",), "payment_required"),                   # nothing else can send
    (["anthropic", "openai"], ("anthropic", "openai"), "payment_required"),
])
def test_one_stopped_provider_is_degraded_not_stalled_while_another_can_send(
        db, monkeypatch, tmp_path, stopped, keys, state):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(cloud_policy, "provider_key", lambda name, root=None, route=None: "synthetic" if name in keys else None)
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    db.db.execute("BEGIN IMMEDIATE")
    with db.db:
        for name in stopped:
            cloud_circuit._write_provider_stop_tx(db, name, "payment_required")
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "provider": "auto",
                         "daily_cost_limit_usd": 50, "monthly_cost_limit_usd": 500}}
    assert backlog_health.cloud_route_state(db.db, cfg) == backlog_health.cloud_stop_reason(db.db, cfg) == state
    assert backlog_health.cloud_provider_stops(db.db, cfg) == dict.fromkeys(stopped, "payment_required")
    # the stop only a person ends is still alerted while the other provider carries the work
    assert backlog_health.backlog_stalls(db.db, cfg, time.time(), carried_since=lambda *_: None, marks={}) == [
        "cloud_llm_provider_payment_required" if state is None else "cloud_llm_payment_required"]
    # a named provider never moves its work, so its stop stays a stop
    named = {"cloud_llm": {**cfg["cloud_llm"], "provider": stopped[0]}}
    assert backlog_health.cloud_route_state(db.db, named) == "payment_required"
    # a shared stop holds every provider
    cloud_circuit.record_circuit_result(db, AnthropicError("pricing_unverified"), kind="cloud_circuit")
    assert backlog_health.cloud_route_state(db.db, cfg) == "pricing_unverified"
