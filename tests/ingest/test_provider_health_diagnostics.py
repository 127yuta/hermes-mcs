"""Synthetic provider-aware health labels contain no credentials."""
import json

import pytest

import external_transfer
import health_watch
import health_alert_text
import mcs_util
import provider_registry


def _config(provider="auto"):
    return {"cloud_llm": {"mode": "on", "project_ids": None, "provider": provider}}


def _health(root, reason):
    data = root / "data"
    data.mkdir()
    (data / "health.json").write_text(json.dumps({"overall": "degraded", "at": 1000,
                                                  "state_reasons": [reason]}))


def _env(root, content):
    path = root / ".env"
    path.write_text(content)
    path.chmod(0o600)


@pytest.mark.parametrize("provider,key,expected,found", [
    ("auto", "MCS_OPENAI_API_KEY=synthetic-secret-canary\n", "openai", True),
    ("auto", "MCS_ANTHROPIC_API_KEY=synthetic-secret-canary\n", "anthropic", True),
    ("openai", "MCS_ANTHROPIC_API_KEY=synthetic-secret-canary\n", "openai", False),
])
def test_health_reports_current_provider_and_key_presence_without_secret(tmp_path, provider, key, expected, found):
    _env(tmp_path, key)
    _health(tmp_path, "cloud_llm_no_api_key")
    report = health_watch.evaluate(home=str(tmp_path), now=1000, cfg=_config(provider))
    assert report["cloud_selection"] == {"provider": expected, "key_present": found}
    lines = "\n".join(health_alert_text._reason_rows(report, report["state_reasons"]))
    assert ("OpenAI" if expected == "openai" else "Anthropic") in lines
    assert ("登録あり" if found else "未登録") in lines
    assert ("setup api-keys" in lines) is not found
    assert "記録時点" in lines and "現在の利用先" in lines
    assert "synthetic-secret-canary" not in json.dumps(report, ensure_ascii=False) + lines


@pytest.mark.parametrize("provider,order", [
    ("anthropic", None), ("openai", None),
    ("anthropic", ["openai", "anthropic"]), ("openai", ["anthropic", "openai"]),
])
@pytest.mark.parametrize("reason,switch,enabled,label", [
    ("cloud_llm_no_api_key", "off", False, "オフ"),
    ("cloud_llm_no_api_key", "invalid", None, "確認が必要"),
    ("cloud_llm_provider_switch_invalid", "invalid", None, "確認が必要"),
    ("cloud_llm_payment_required", "off", False, "オフ"),
])
def test_health_distinguishes_a_stored_key_from_the_current_switch(
        tmp_path, provider, order, reason, switch, enabled, label):
    key = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
    _env(tmp_path, f"{key}=synthetic-secret-canary\n{mcs_util.provider_switches()[key]}={switch}\n")
    _health(tmp_path, reason)
    cfg = _config(provider if order is None else "auto")
    if order is not None:
        cfg["cloud_llm"]["provider_order"] = order
    report = health_watch.evaluate(home=str(tmp_path), now=1000, cfg=cfg)
    assert report["cloud_selection"] == {"provider": provider, "key_present": True, "provider_enabled": enabled}
    lines = "\n".join(health_alert_text._reason_rows(report, report["state_reasons"]))
    assert provider_registry.display_name(provider) in lines
    assert "登録あり" in lines and f"送信設定: {label}" in lines
    assert "未登録" not in lines and "setup api-keys" not in lines
    assert health_alert_text._CLOUD_REASON_JA[reason][0] in lines
    if reason == "cloud_llm_payment_required":
        assert "契約と残高" in lines
    assert "synthetic-secret-canary" not in json.dumps(report, ensure_ascii=False) + lines


def test_auto_reports_the_disabled_candidate_when_only_it_is_approved(tmp_path):
    _env(tmp_path, "MCS_OPENAI_API_KEY=synthetic-secret-canary\nMCS_OPENAI_ENABLED=off\n")
    external_transfer.require(tmp_path)
    external_transfer.acknowledge(by="管理者", reason="合成の確認", services=["openai"],
                                  confirm_human=True, root=tmp_path)
    _health(tmp_path, "cloud_llm_no_api_key")
    report = health_watch.evaluate(home=str(tmp_path), now=1000, cfg=_config())
    assert report["cloud_selection"] == {"provider": "openai", "key_present": True, "provider_enabled": False}
    lines = "\n".join(health_alert_text._reason_rows(report, report["state_reasons"]))
    assert "setup api-keys" not in lines and "送信設定: オフ" in lines
    assert "synthetic-secret-canary" not in json.dumps(report, ensure_ascii=False) + lines


def test_restore_alert_covers_jev_without_naming_a_provider_or_asking_for_a_key(tmp_path):
    _env(tmp_path, "TYPESAFE_API_KEY=synthetic-secret-canary\n")
    _health(tmp_path, "cloud_llm_restore_paused")
    report = health_watch.evaluate(home=str(tmp_path), now=1000, cfg=_config())
    assert "cloud_selection" not in report
    # Another reason in the same report can still have a current provider.
    report["cloud_selection"] = {"provider": "openai", "key_present": False}
    lines = "\n".join(health_alert_text._reason_rows(report, report["state_reasons"]))
    assert "Jev" in lines and "復元" in lines and "--confirm-human" in lines
    assert "OpenAI" not in lines and "APIキー" not in lines and "setup api-keys" not in lines
    assert "synthetic-secret-canary" not in json.dumps(report, ensure_ascii=False) + lines


@pytest.mark.parametrize("reason", ["cloud_llm_no_api_key", "cloud_llm_provider_switch_invalid", "cloud_llm_auth_error",
                                    "cloud_llm_payment_required", "cloud_llm_pricing_unverified",
                                    "cloud_llm_circuit_open", "cloud_llm_restore_paused",
                                    "cloud_llm_provider_auth_error", "cloud_llm_provider_payment_required"])
def test_cloud_reason_without_trusted_selection_never_invents_provider(reason):
    report = {"cloud_selection": {"provider": "synthetic-secret-canary", "key_present": True}}
    text = "\n".join(health_alert_text._reason_rows(report, [reason]))
    assert "Anthropic" not in text and "OpenAI" not in text and "synthetic-secret-canary" not in text


def test_jev_budget_action_names_real_semantic_setting():
    text = "\n".join(health_alert_text._reason_rows({}, ["semantic_jev_budget_exceeded"]))
    assert "semantic.daily_request_budget" in text


@pytest.mark.parametrize("mode", ["standalone", "lineworks"])
def test_provider_context_follows_transport_specific_action(monkeypatch, mode):
    reason = "cloud_llm_no_api_key"
    report = {"cloud_selection": {"provider": "openai", "key_present": False}}
    if mode == "standalone":
        report["runtime_mode"] = "standalone"
        monkeypatch.setitem(health_alert_text._STANDALONE_ACTION, reason, "独立実行の合成対処")
        expected = "独立実行の合成対処"
    else:
        report["notify_transport"] = "lineworks"
        monkeypatch.setattr(health_alert_text, "_lineworks_actions",
                            lambda: {reason: "LINE WORKSの合成対処"})
        expected = "LINE WORKSの合成対処"
    text = "\n".join(health_alert_text._reason_rows(report, [reason]))
    assert expected in text
    assert "現在の利用先: OpenAI" in text and "APIキー: 未登録" in text
