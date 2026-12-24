"""Setup consent previews provider selection from booleans without reading keys."""
import copy

import pytest

import cloud_policy
import cloud_profile_contract
import mcs_util
import semantic_policy
import setup_wizard


@pytest.mark.parametrize('block,presence,provider,mode,sending', [
    ({}, {'openai': True}, 'openai', 'on', True),
    ({}, {'anthropic': True}, 'anthropic', 'on', True),
    ({}, {'anthropic': True, 'openai': True}, 'anthropic', 'on', True),
    ({'provider_order': ['openai', 'anthropic']}, {'anthropic': True, 'openai': True}, 'openai', 'on', True),
    ({'provider': 'openai'}, {'anthropic': True, 'openai': True}, 'openai', 'on', True),
    ({'provider': 'anthropic'}, {'openai': True}, 'anthropic', 'off', False),
    ({'provider': 'openai'}, {'anthropic': True}, 'openai', 'off', False),
    ({}, {}, 'anthropic', 'off', False),
    ({'mode': 'on', 'project_ids': None, 'provider': 'openai'}, {}, 'openai', 'on', False),
    ({'mode': 'off', 'provider': 'openai'}, {'openai': True}, 'openai', 'off', False),
    ({'mode': 'dry_run', 'project_ids': None, 'provider': 'openai'}, {'openai': True}, 'openai', 'dry_run', False),
    ({'mode': 'shadow', 'project_ids': None, 'provider': 'openai'}, {'openai': True}, 'openai', 'shadow', True),
    ({'daily_cost_limit_usd': None, 'monthly_cost_limit_usd': None}, {'openai': True}, 'openai', 'off', False),
])
def test_consent_matches_selected_provider_and_send_mode(monkeypatch, capsys, block, presence,
                                                       provider, mode, sending):
    cfg = {'notify_target': 'slack:synthetic', 'cloud_llm': block}
    before = copy.deepcopy(cfg)
    def no_key_read(*args, **kwargs):
        pytest.fail('consent must use presence, never read a credential')
    for name in ('selected_key', 'provider_key', 'api_key', 'resolve_settings'):
        monkeypatch.setattr(cloud_policy, name, no_key_read)
    monkeypatch.setattr(setup_wizard, 'ask', lambda *args, **kwargs: False)
    assert setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence=presence) is False
    output = capsys.readouterr().out
    assert f"AI利用先: {provider} / モデル {cloud_policy.PROVIDERS[provider]}" in output
    assert f'外部AI追加処理: {mode} /' in output
    assert ('患者名を含む投稿本文・参考文脈を匿名化せず' in output) is sending
    if sending:
        # Under auto every provider with a key receives work, so the consent names them all.
        order = block.get('provider_order', ['anthropic', 'openai']) if 'provider' not in block else [provider]
        labels = '・'.join({'anthropic': 'Anthropic', 'openai': 'OpenAI'}[name] for name in order if presence.get(name))
        assert f'選択した{labels}のAPIへ送信します' in output
        assert '患者コンテキストの作成・更新と同じコンテキストの品質修復' in output
    assert '対象の再抽出で' not in output
    assert 'OpenAI・Anthropicへの個別の投稿・添付OCR・意味解析の新規送信は行いません' in output
    assert '過去の課金済み回答や送信結果不明の回復・保留は維持します' in output
    assert '通常解析:' not in output
    assert cfg == before


@pytest.mark.parametrize("provider,original,label", [("openai", "anthropic", "Anthropic"),
                                                     ("anthropic", "openai", "OpenAI")])
def test_stopped_new_work_keeps_the_running_unit_disclosure(monkeypatch, capsys, provider, original, label):
    import external_transfer
    monkeypatch.setattr(setup_wizard, "ask", lambda *a, **kw: False)
    monkeypatch.setattr(external_transfer, "status", lambda: {"state": "not_required", "auto_enable": True})
    cfg = {"cloud_llm": {"provider": provider}}
    setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={original: True})
    output = capsys.readouterr().out
    assert "外部AI追加処理: off /" in output and "患者コンテキストの新規処理では送信しません" in output
    assert "次の処理回でクラウド送信は再開しません" in output
    assert "すでに実行中の患者コンテキストに限り" in output and f"開始時の提供元が{label}" in output
    assert "患者名を含む投稿本文と参考文脈です。匿名化は行いません" in output


@pytest.mark.parametrize("choice", [{"provider": "anthropic"}, {"provider_order": ["anthropic"]}])
def test_existing_context_may_keep_its_original_approved_destination(monkeypatch, capsys, choice):
    import external_transfer
    monkeypatch.setattr(setup_wizard, "ask", lambda *a, **kw: False)
    monkeypatch.setattr(cloud_policy, "provider_key", lambda *a: pytest.fail("credential read"))
    approved = ["anthropic", "openai"]
    monkeypatch.setattr(external_transfer, "status", lambda: {
        "state": "acknowledged", "acknowledged": {"services": list(approved)}})
    cfg = {"cloud_llm": choice}
    def preview(**kwargs):
        setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={"anthropic": True, "openai": True}, **kwargs)
        return capsys.readouterr().out
    output = preview()
    assert "選択したAnthropicのAPIへ送信します" in output and "開始時の提供元がOpenAI" in output
    # An existing review survives a first save after the previous config was lost.
    assert "開始時の提供元がOpenAI" in preview(new_installation=True)
    approved.remove("openai")
    assert "開始時の提供元" not in preview()


@pytest.mark.parametrize("settings,reason", [
    ({"provider_budgets": {"openai": {"daily_cost_limit_usd": 1, "monthly_cost_limit_usd": 5}}}, "API別の費用上限"),
    ({"provider_budgets": {"anthropic": {"daily_cost_limit_usd": 0, "monthly_cost_limit_usd": 5}}}, "API別の費用上限"),
    ({"daily_cost_limit_usd": 0}, "上限が0です"),
    ({"until": "2020-01-01T00:00:00+09:00"}, "送信期間が終了"),
    ({"routes": ["reextract"]}, "送信対象がありません"),
    ({"project_ids": [1], "exclude_project_ids": [1]}, "送信対象がありません"),
])
def test_context_preview_does_not_claim_send_without_an_eligible_destination(monkeypatch, capsys, settings, reason):
    monkeypatch.setattr(setup_wizard, "ask", lambda *a, **kw: False)
    cfg = {"cloud_llm": {"mode": "on", "provider": "anthropic", "project_ids": [1], **settings}}
    setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={"anthropic": True})
    output = capsys.readouterr().out
    assert reason in output and "患者コンテキストの新規処理では送信しません" in output
    assert "選択したAnthropicのAPIへ送信" not in output and "開始時の提供元" not in output


def test_backlog_alone_names_only_its_destination_and_discloses_post_transfer(monkeypatch, capsys):
    monkeypatch.setattr(setup_wizard, "ask", lambda *a, **kw: False)
    cfg = {"cloud_llm": {"routes": ["reextract"], "provider": "anthropic", "project_ids": [1, 2],
                         "exclude_project_ids": [2], "window_start": "2999-01-01T00:00:00+09:00",
                         "window_budget_usd": 1}}
    setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={"anthropic": True, "openai": True})
    output = capsys.readouterr().out
    assert "患者コンテキストの新規処理では送信しません" in output
    assert "送信期間は 2999-01-01" in output and "除外 [2]" in output
    assert "Anthropicへの個別の投稿・意味解析の送信期間: 保存済み投稿の再抽出" in output
    assert "患者名を含む投稿本文を匿名化せず送ります" in output and "開始時の提供元" not in output


def test_openai_preview_uses_only_patient_context_profiles(monkeypatch, capsys):
    calls = []

    def profile(cfg, settings, *, route, purpose):
        assert route == 'patient_context'
        calls.append(purpose)
        return {'model': 'synthetic-' + purpose, 'effort': 'low'}, []

    monkeypatch.setattr(cloud_profile_contract, 'profile_for_settings', profile)
    monkeypatch.setattr(setup_wizard, 'ask', lambda *a, **k: False)
    cfg = {'cloud_llm': {'provider': 'openai'}}
    before = copy.deepcopy(cfg)
    assert setup_wizard.confirm_save(cfg, plugin_profile=None,
                                     key_presence={'openai': True}) is False
    assert calls == ['patient_context', 'quality_repair']
    assert '同じ患者コンテキストの品質修復: synthetic-quality_repair' in capsys.readouterr().out
    assert cfg == before


def test_existing_key_preview_reads_only_presence_problem_codes(monkeypatch, capsys):
    seen = []
    def problem(name):
        seen.append(name)
        return None if name == 'MCS_OPENAI_API_KEY' else 'key_missing'
    monkeypatch.setattr(mcs_util, 'private_env_problem', problem)
    monkeypatch.setattr(cloud_policy, 'selected_key', lambda *a, **k: pytest.fail('credential read'))
    monkeypatch.setattr(cloud_policy, 'provider_key', lambda *a, **k: pytest.fail('credential read'))
    # confirm_save asks runtime_key_present, which reads the Jev key through semantic_jev.
    monkeypatch.setattr(semantic_policy.jev, 'api_key', lambda root: None)
    monkeypatch.setattr(setup_wizard, 'ask', lambda *args, **kwargs: False)
    setup_wizard.confirm_save({'notify_target': 'slack:synthetic'}, plugin_profile=None)
    assert seen == ['MCS_ANTHROPIC_API_KEY', 'MCS_OPENAI_API_KEY']
    assert 'AI利用先: openai' in capsys.readouterr().out
