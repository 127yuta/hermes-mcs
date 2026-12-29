"""Content-free provider warnings and dry-run observations from a borrowed snapshot."""
from contextlib import closing
from datetime import datetime
import json

import pytest

import cloud_cli
import cloud_policy
import cloud_usage_accounting
from ledger import Ledger
import setup_doctor


@pytest.fixture
def local(tmp_path, monkeypatch):
    now = datetime(2026, 10, 26, 12, tzinfo=cloud_policy.JST).timestamp()
    monkeypatch.setattr(cloud_cli.time, "time", lambda: now)
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: None)
    monkeypatch.setattr(cloud_cli.jev, "api_key", lambda root=None: None)
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    # max_cost re-checks pricing inside cloud_usage_accounting's own namespace.
    monkeypatch.setattr(cloud_usage_accounting, "pricing_valid", lambda now=None, **kw: True)
    (tmp_path / "data").mkdir()
    with closing(Ledger(str(tmp_path / "data/ledger.db"))) as ledger:
        yield tmp_path, ledger, now


def _dryrun(ledger, at, **changes):
    meta = {"route": "patient_context", "requests": 2, "input_chars": 15,
            "estimated_input_tokens": 5, "estimated_output_tokens": 3200,
            "price_version": cloud_policy.PRICE_VERSION, "private": "synthetic-hidden-metadata"}
    meta.update(changes)
    with ledger.db:
        artifact = ledger.artifact_add_tx("cloud_usage_dryrun", "synthetic-hidden-content", model=cloud_policy.MODEL,
                                          meta=meta)
        ledger.db.execute("UPDATE artifacts SET created_at=? WHERE artifact_id=?", (at, artifact))


def test_doctor_groups_estimates_by_jst_day_without_spending_or_exposing_sources(local):
    root, ledger, now = local
    midnight = datetime(2026, 10, 26, tzinfo=cloud_policy.JST).timestamp()
    for at in (midnight - 1, midnight, now):
        _dryrun(ledger, at)
    _dryrun(ledger, now - 63 * 86400)
    before = [tuple(row) for row in ledger.db.execute("SELECT * FROM artifacts ORDER BY artifact_id")]
    report = cloud_cli.diagnostics({}, root=str(root), probe=True)["anthropic"]
    assert report["accounting"]["daily_requests"] == 0
    assert report["accounting"]["monthly_cost_usd"] == "0"
    dry = report["dry_run"]
    assert dry["timezone"] == "Asia/Tokyo" and dry["input_estimate_basis"] == "character_proxy"
    assert dry["output_estimate_basis"] == "request_ceiling"
    assert dry["days"] == [
        {"day": "2026-10-25", "units": 1, "requests": 2, "input_chars": 15,
         "estimated_input_tokens": 5, "estimated_output_tokens": 3200},
        {"day": "2026-10-26", "units": 2, "requests": 4, "input_chars": 30,
         "estimated_input_tokens": 10, "estimated_output_tokens": 6400},
    ]
    assert [tuple(row) for row in ledger.db.execute("SELECT * FROM artifacts ORDER BY artifact_id")] == before
    raw = json.dumps(report)
    assert "synthetic-hidden" not in raw and "project_id" not in raw and str(root) not in raw


def test_doctor_text_distinguishes_dryrun_estimates_and_missing_key_from_usage(local, monkeypatch, capsys):
    import mcs_setup
    import runtime_inspection

    root, ledger, now = local
    _dryrun(ledger, now)
    cfg = {"mcs_login_id": "synthetic", "notify_target": "local",
           "cloud_llm": {"mode": "on", "project_ids": [1]}}
    monkeypatch.setattr(mcs_setup, "HOME", str(root))
    monkeypatch.setattr(mcs_setup, "AGENTS_DIR", str(root / "LaunchAgents"))
    monkeypatch.setattr(cloud_cli.mcs_util, "HOME", str(root))
    monkeypatch.setattr(mcs_setup, "_diagnostic_config", lambda: cfg)
    monkeypatch.setattr(mcs_setup, "_config_problem", lambda: None)
    monkeypatch.setattr(setup_doctor.sqlite3, "sqlite_version_info", (3, 51, 3))
    monkeypatch.setattr(runtime_inspection, "probe_python", lambda _: {
        "python": "3.14.8", "sqlite": "3.51.3", "packages": {}})
    assert mcs_setup.main(["doctor", "--probe", "data"]) == 0
    text = capsys.readouterr().out
    assert "APIキーが未登録のため、この接続先には送信しません" in text
    assert "ローカルで処理中" not in text and "mcs doctor pipelines" in text
    assert "mcs setup api-keys" in text and "0600" in text
    assert "ドライラン 2026-10-26（JST）: 1単位・2要求相当" in text
    assert "推定5tokens" in text and "出力上限3200tokens（実使用量ではありません）" in text
    assert "synthetic-hidden" not in text


def test_doctor_without_data_probe_does_not_read_any_ledger(local, monkeypatch):
    root, _, _ = local
    monkeypatch.setattr(cloud_cli, "_reader", lambda *a: pytest.fail("implicit data access"))
    report = cloud_cli.diagnostics({}, root=str(root))
    assert report["anthropic"]["dry_run"] is None and report["anthropic"]["accounting"] is None


def test_empty_config_selects_available_provider_but_stays_off(local, monkeypatch):
    root, ledger, now = local
    _dryrun(ledger, now)
    meta = {"route": "patient_context", "requests": 1, "input_chars": 12,
            "estimated_input_tokens": 4, "estimated_output_tokens": 200,
            "price_version": cloud_policy.OPENAI_PRICE_VERSION}
    with ledger.db:
        artifact = ledger.artifact_add_tx("cloud_usage_dryrun", "synthetic",
                                          model=cloud_policy.PROVIDERS["openai"], meta=meta)
        ledger.db.execute("UPDATE artifacts SET created_at=? WHERE artifact_id=?", (now, artifact))
    monkeypatch.setattr(cloud_policy, "provider_key",
                        lambda provider, root=None: "synthetic-key" if provider == "openai" else None)
    report = cloud_cli.diagnostics({}, root=str(root), probe=True)
    assert "anthropic" not in report
    assert report["openai"]["mode"] == "off"
    assert report["openai"]["key_present"] is True
    assert report["openai"]["model"] == cloud_policy.PROVIDERS["openai"]
    assert report["openai"]["dry_run"]["days"] == [
        {"day": "2026-10-26", "units": 1, "requests": 1, "input_chars": 12,
         "estimated_input_tokens": 4, "estimated_output_tokens": 200}]


def test_daily_cost_stop_is_visible_in_readonly_diagnostics_and_forecast(local, monkeypatch):
    root, ledger, _ = local
    monkeypatch.setattr(cloud_policy, "api_key", lambda root=None: "synthetic-key")
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1],
                         "daily_cost_limit_usd": 0, "monthly_cost_limit_usd": 40}}
    before = [tuple(row) for row in ledger.db.execute("SELECT * FROM artifacts ORDER BY artifact_id")]
    provider = cloud_cli.diagnostics(cfg, root=str(root), probe=True)["anthropic"]
    assert provider["daily_cost_limit_usd"] == 0 and provider["monthly_cost_limit_usd"] == 40
    assert provider["status"] == "blocked" and provider["block_reason"] == "daily_cap_unreachable"
    forecast = cloud_cli.observe(cfg, root=str(root))
    assert forecast["daily_cost_limit_usd"] == 0 and forecast["monthly_cost_limit_usd"] == 40
    assert forecast["send_decision"] == "daily_cap_unreachable"
    assert [tuple(row) for row in ledger.db.execute("SELECT * FROM artifacts ORDER BY artifact_id")] == before


@pytest.mark.parametrize("failure", ["future_time", "row_limit"])
def test_incomplete_dryrun_observation_remains_unknown(local, monkeypatch, failure):
    root, ledger, now = local
    _dryrun(ledger, now + 60 if failure == "future_time" else now)
    if failure == "row_limit":
        _dryrun(ledger, now)
        monkeypatch.setattr(cloud_cli, "READ_ROWS", 1)
    provider = cloud_cli.diagnostics({}, root=str(root), probe=True)["anthropic"]
    assert provider["status"] == "unknown" and provider["dry_run"] is None


@pytest.mark.parametrize("mutation", [{"requests": -1}, {"estimated_input_tokens": True},
                                     {"estimated_output_tokens": "hidden"}, {"route": "unknown"}])
def test_unreadable_dryrun_is_unknown_instead_of_a_zero_estimate(local, mutation):
    root, ledger, now = local
    _dryrun(ledger, now, **mutation)
    report = cloud_cli.diagnostics({}, root=str(root), probe=True)["anthropic"]
    assert report["status"] == "unknown" and report["dry_run"] is None
    assert "hidden" not in json.dumps(report)


@pytest.mark.parametrize("mode", ["on", "shadow"])
def test_explicit_cloud_scope_without_key_is_a_fixed_warning(local, mode):
    root, _, _ = local
    report = cloud_cli.diagnostics({"cloud_llm": {"mode": mode, "project_ids": [1]}}, root=str(root))
    provider = report["anthropic"]
    assert provider["mode"] == mode and provider["status"] == "local"
    assert provider["block_reason"] == "no_api_key" and provider["key_present"] is False


@pytest.mark.parametrize("name", ["anthropic", "openai"])
@pytest.mark.parametrize("switch, enabled, reason, label", [
    ("off", False, "provider_disabled", "オフ"),
    ("invalid", None, "provider_switch_invalid", "確認が必要"),
])
def test_saved_keys_are_distinct_from_send_switches(tmp_path, capsys, name, switch, enabled, reason, label):
    import environment_diagnostics

    env = tmp_path / ".env"
    env.write_text("".join(f"{key}=synthetic-canary\n{setting}={switch}\n"
                           for key, setting in cloud_cli.mcs_util.provider_switches().items()))
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": "on", "provider": name, "project_ids": [1]},
           "semantic": {"mode": "assist", "judge": "jev", "project_ids": [1], "daily_request_budget": 10}}
    report = cloud_cli.diagnostics(cfg, root=tmp_path)
    for provider in (report[name], report["jev"]):
        assert provider["key_present"] is True and provider["provider_enabled"] is enabled
        assert provider["block_reason"] == reason and provider["status"] != "configured"
    assert cloud_policy.provider_key(name, tmp_path) is None and cloud_cli.jev.api_key(tmp_path) is None
    setup_doctor._show_providers(report, cfg, tmp_path)
    text = capsys.readouterr().out
    assert text.count(f"キー=登録済み、送信設定={label}") == 2
    assert "未登録" not in text and "mcs setup api-keys" not in text
    _, _, mode, stops = cloud_policy.send_stops(cfg, tmp_path)
    assert mode == "off" and "key:" + reason in stops
    message = environment_diagnostics.cloud_stop_message("key:" + reason, name, tmp_path)
    assert reason in message and "登録" not in message
    warnings = environment_diagnostics.cloud_setting_warnings(cfg, tmp_path)
    assert sum(reason in warning for warning in warnings) == 3
    assert "synthetic-canary" not in text + message + json.dumps([warnings, report])


@pytest.mark.parametrize("order", [("anthropic", "openai"), ("openai", "anthropic")])
def test_second_key_off_in_settings_and_facility_diagnostics(tmp_path, monkeypatch, order):
    import environment_diagnostics
    import external_transfer
    import provider_registry
    import settings_cli

    provider = order[1]
    key = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
    switch = cloud_cli.mcs_util.provider_switches()[key]
    env = tmp_path / ".env"
    env.write_text(f"{key}=synthetic-canary\n{switch}=off\n")
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": "on", "provider_order": list(order), "project_ids": [1]}}
    review = {"state": "acknowledged", "auto_enable": True, "acknowledged": {"services": [provider]}}
    for state in ({"state": "not_required", "auto_enable": True}, review):
        monkeypatch.setattr(external_transfer, "status", lambda root=None, state=state: state)
        cloud = settings_cli._cloud_state(cfg, tmp_path)
        assert cloud["provider"]["value"] == provider
        assert cloud["decision"] == {"mode": "off", "stops": ["key:provider_disabled"]}
        warnings = environment_diagnostics.cloud_setting_warnings(cfg, tmp_path)
        assert len(warnings) == 1 and "provider_disabled" in warnings[0]
        assert provider_registry.PROVIDER_MODULES[provider].DISPLAY_NAME in warnings[0]
        assert cloud_policy.selected_key(tmp_path, cfg) is None
        assert "synthetic-canary" not in json.dumps([warnings, cloud])


def test_disabled_provider_does_not_gain_a_key_or_preempt_an_available_one(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MCS_ANTHROPIC_ENABLED=off\nMCS_OPENAI_API_KEY=synthetic-canary\n")
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": "on", "provider": "anthropic", "project_ids": [1]}}
    disabled = cloud_cli.diagnostics(cfg, root=tmp_path)["anthropic"]
    assert disabled["key_present"] is False and disabled["block_reason"] == "provider_disabled"
    cfg["cloud_llm"]["provider"] = "auto"
    selected = cloud_cli.diagnostics(cfg, root=tmp_path)["openai"]
    assert selected["key_present"] is True and selected["provider_enabled"] is True


@pytest.mark.parametrize("switch, reason", [("off", "provider_disabled"), ("invalid", "provider_switch_invalid")])
def test_cloud_estimate_distinguishes_a_saved_key_from_dispatch(local, switch, reason):
    root, _, _ = local
    env = root / ".env"
    env.write_text(f"MCS_OPENAI_API_KEY=synthetic-canary\nMCS_OPENAI_ENABLED={switch}\n")
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": "on", "provider": "openai", "project_ids": [1]}}
    report = cloud_cli.observe(cfg, root=root)
    assert report["key_present"] is True and report["send_decision"] == reason
    assert "synthetic-canary" not in json.dumps(report)


@pytest.mark.parametrize("settings", [{}, {"mode": "off"}, {"mode": "dry_run", "project_ids": None},
    {"mode": "on", "project_ids": []}, {"mode": "on", "project_ids": [1], "exclude_project_ids": [1]},
    {"mode": "shadow", "project_ids": None, "routes": []}])
def test_unrequested_or_excluded_cloud_does_not_warn_about_missing_key(local, settings):
    root, _, _ = local
    provider = cloud_cli.diagnostics({"cloud_llm": settings}, root=str(root))["anthropic"]
    assert provider["status"] == "local" and provider["block_reason"] is None


def test_intentional_pause_is_not_replaced_by_a_missing_key_warning_when_probed(local):
    root, ledger, _ = local
    cloud_policy.stop(ledger)
    provider = cloud_cli.diagnostics({"cloud_llm": {"mode": "on", "project_ids": None}},
                                     root=str(root), probe=True)["anthropic"]
    assert provider["status"] == "local" and provider["block_reason"] == "paused"


def test_doctor_text_explains_a_provider_the_facility_review_holds(local, monkeypatch, capsys):
    import external_transfer
    import mcs_setup
    import runtime_inspection

    root, _, _ = local
    cfg = {"mcs_login_id": "synthetic", "notify_target": "local",
           "cloud_llm": {"mode": "on", "project_ids": [1], "provider": "openai"},
           "semantic": {"mode": "assist", "project_ids": None, "daily_request_budget": 10}}
    monkeypatch.setattr(cloud_policy, "provider_key", lambda name, root=None: "synthetic-key")
    monkeypatch.setattr(mcs_setup, "HOME", str(root))
    monkeypatch.setattr(mcs_setup, "AGENTS_DIR", str(root / "LaunchAgents"))
    monkeypatch.setattr(cloud_cli.mcs_util, "HOME", str(root))
    monkeypatch.setattr(mcs_setup, "_diagnostic_config", lambda: cfg)
    monkeypatch.setattr(mcs_setup, "_config_problem", lambda: None)
    monkeypatch.setattr(setup_doctor.sqlite3, "sqlite_version_info", (3, 51, 3))
    monkeypatch.setattr(runtime_inspection, "probe_python", lambda _: {
        "python": "3.14.8", "sqlite": "3.51.3", "packages": {}})
    external_transfer.require(root)
    mcs_setup.main(["doctor"])
    text = capsys.readouterr().out
    state = external_transfer.status(root)
    assert external_transfer.hold_message("OpenAI", state) in text
    assert external_transfer.hold_message("Jev", state) in text
