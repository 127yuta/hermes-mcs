"""Synthetic install sh config contracts; shared helpers preserve isolated runtime state."""
import hashlib
import os
import json
import subprocess
import pytest
from install_sh_testkit import INSTALL as INSTALL, SAVED_FLAGS as SAVED_FLAGS, _bootstraps as _bootstraps, _calls as _calls, _inject_before_config_persistence as _inject_before_config_persistence, _race_config_writer as _race_config_writer, _real_config_writer as _real_config_writer, _run as _run, _world as _world


def _fresh_config(runtime, *, saved=True):
    config = {
        'runtime_mode': runtime,
        'cloud_llm': {'daily_cost_limit_usd': 40, 'monthly_cost_limit_usd': 360},
        'provider_settings': {
            'anthropic': {'budget': {'daily_cost_limit_usd': 20, 'monthly_cost_limit_usd': 180}},
            'openai': {'budget': {'daily_cost_limit_usd': 20, 'monthly_cost_limit_usd': 180}},
            'jev': {},
        },
    }
    if saved:
        config['install_args'] = SAVED_FLAGS + (['--with-tailscale'] if runtime == 'standalone' else [])
    return config


@pytest.mark.parametrize("decline", [True, False])
def test_new_standalone_prepares_tailnet_without_publishing_or_changing_the_saved_choice(tmp_path, decline):
    home, _, stub, env = _world(tmp_path, tailscale=False)
    _real_config_writer(env)
    for attempt in range(2):
        extra = ["--without-tailscale"] if decline and not attempt else []
        result = _run(env, None, "--no-llm", "--no-plugin", "--no-recovery", "--no-services", *extra)
        assert result.returncode == 0, result.stdout + result.stderr
        cfg = json.loads((home / ".mcs/config.json").read_text())
        assert cfg["runtime_mode"] == "standalone"
        assert ("--with-tailscale" in cfg["install_args"]) is not decline
        assert ("brew install --cask tailscale-app" in _calls(stub)) is not decline
        assert "remote_access" not in cfg
        assert not any(c.startswith("tailscale ") or "mcs_setup.py slack-channels" in c for c in _calls(stub))
        assert ("setup accounts" in result.stdout) is not decline


@pytest.mark.parametrize("selected", [False, True])
def test_configured_standalone_reuses_saved_tailnet_choice(tmp_path, selected):
    home, _, stub, env = _world(tmp_path, configured=True, tailscale=False)
    _real_config_writer(env)
    config = home / ".mcs/config.json"
    flags = ["--no-llm", "--no-plugin", "--no-recovery"]
    saved = flags + (["--with-tailscale"] if selected else [])
    config.write_text(json.dumps({
        "runtime_mode": "standalone", "mcs_login_id": "synthetic-login",
        "notify_target": "off", "install_args": saved,
    }))
    result = _run(env, None, *flags, "--no-services")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(config.read_text())["install_args"] == saved
    assert ("brew install --cask tailscale-app" in _calls(stub)) is selected


def _interactive_install(env, flags, answers, expected=0):
    import errno
    import pty
    import select
    import time

    master, slave = pty.openpty()
    process = subprocess.Popen(['sh', str(INSTALL), *flags],
                               stdin=slave, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    output = b''
    deadline = time.monotonic() + 60
    try:
        os.write(master, answers)
        while True:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([master], [], [], remaining)[0], output
            try:
                chunk = os.read(master, 4096)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            output += chunk
            assert len(output) < 100000
        assert process.wait(timeout=max(0.1, deadline - time.monotonic())) == expected, output
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
    return output


@pytest.mark.parametrize(("installed", "answer", "selected"), [
    (False, b"\n", True), (True, b"1\n", True), (False, b"2\n", False),
])
def test_first_mac_explains_the_tailnet_choice_before_installing(tmp_path, installed, answer, selected):
    home, _, stub, env = _world(tmp_path, tailscale=installed)
    flags = ["--mode", "standalone", "--no-llm", "--no-plugin", "--no-recovery", "--no-services"]
    output = _interactive_install(env, flags, answer + b"1\n").decode()
    question = "iPhoneや別のMacからもまちそいを開きますか？"
    assert output.index(question) < output.index("この内容で導入する") < output.index("【1/6】")
    assert "固定URLを使う（推奨）" in output
    assert output.index("職員のログインと在宅管理台帳には固定URLが必要") < output.index(question)
    assert output.index("このMacで閲覧専用の画面を開く") < output.index("固定URLの選択")
    assert output.index("テナント種別・事業所・共有MCSアカウントを切り替えられません") < output.index("この内容で導入する")
    assert "AIの常駐設定は省きます" in output and "常駐サービスの登録は省きます" in output
    assert "【3/6】Hermes用プラグイン（単独接続では不要）" in output
    assert "必要な項目だけ設定する" in output and "必要な機能を選ぶ（複数選択可）" in output
    assert ("Homebrewで自動インストール" in output) is not installed
    assert ("Tailscaleは導入済み" in output) is installed
    assert "本人が同意してから" in output
    assert _calls(stub).count("brew install --cask tailscale-app") == int(selected and not installed)
    assert ("setup remote --url" in output) is selected
    assert ("--with-tailscale" in json.loads((home / ".mcs/config.json").read_text())["install_args"]) is selected
    if selected:
        assert output.index("setup browser") < output.index("setup accounts") < output.index("setup remote --url")
        assert output.index("setup remote --url") < output.index("setup postinstall")
        assert "テナント管理者本人" in output and "端末とパスキー" in output
    else:
        assert "setup accounts" not in output and "docs/guides/LOCAL_CHAT.md" in output
    assert not any(call.startswith("tailscale ") for call in _calls(stub))
    rerun = _interactive_install(env, flags, b"1\n").decode()
    assert question not in rerun
    assert ("setup remote --url" in rerun) is selected


def test_first_mac_can_cancel_the_tailnet_choice_before_writing(tmp_path):
    home, _, stub, env = _world(tmp_path, tailscale=False)
    output = _interactive_install(env, ["--mode", "standalone"], b"bad\n0\n", expected=130)
    assert "1 または 2 を入力してください".encode() in output
    assert not (home / ".mcs").exists()
    assert not any(call.startswith(("brew install", "tailscale ", "uv ")) for call in _calls(stub))


@pytest.mark.parametrize('no_services', [True, False])
def test_interactive_no_services_defers_setup_and_preserves_normal_install(tmp_path, no_services):
    _, _, stub, env = _world(tmp_path)
    flags = ['--mode', 'hermes', '--no-brew', '--no-llm', '--no-plugin', '--no-recovery']
    if no_services:
        flags.append('--no-services')
    output = _interactive_install(env, flags, b'1\n1\n')
    assert '固定URLの選択'.encode() not in output
    calls = _calls(stub)
    for action in ('init', 'services'):
        assert sum(f'mcs_setup.py {action}' in call for call in calls) == int(not no_services), calls
    assert not any('mcs_setup.py slack-channels' in call for call in calls)
    assert not any('gateway' in call or 'conversations.' in call for call in calls)
    if no_services:
        assert '初期設定を始める'.encode() not in output
        assert '--no-services のため、サービスを起動する初期設定は後で行います。'.encode() in output
        assert output.index(b"setup browser") < output.index(b"setup services") < output.index(b"setup postinstall")
        assert f"'{env['HOME']}/.local/bin/mcs' setup".encode() in output
    else:
        assert '初期設定を始める'.encode() in output


@pytest.mark.parametrize("skip_services", [False, True])
def test_survey_defers_login_until_selective_setup_without_saving_the_flag(tmp_path, skip_services):
    home, _, stub, env = _world(tmp_path)
    flags = ["--mode", "standalone", "--without-tailscale", "--without-yomitoku",
             "--no-llm", "--no-recovery", "--defer-setup"]
    if skip_services:
        flags.append("--no-services")
    preview = _run(env, None, "--dry-run", *flags)
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "質問票の設定手順" in preview.stdout and not (home / ".mcs/config.json").exists()
    output = _interactive_install(env, flags, b"1\n1\n").decode()
    assert "続けて初期設定を始める" not in output
    assert output.index("質問票の最後") < output.index("この内容で導入する")
    assert output.index("setup init --sections") < output.index("オフで保存") < output.index("setup browser")
    assert "setup survey install" in output
    calls = _calls(stub)
    assert not any("mcs_setup.py init" in c or "mcs_setup.py browser" in c for c in calls)
    assert sum("mcs_setup.py services" in c for c in calls) == int(not skip_services)
    saved = json.loads((home / ".mcs/config.json").read_text())["install_args"]
    assert "--defer-setup" not in saved and "--no-services" not in saved


def test_survey_install_flag_is_not_a_runtime_migration(tmp_path):
    home, _, stub, env = _world(tmp_path, configured=True)
    config = home / ".mcs/config.json"
    config.write_text(json.dumps({"runtime_mode": "hermes", "mcs_login_id": "synthetic",
                                  "notify_target": "off"}))
    before = config.read_bytes()
    result = _run(env, None, "--mode", "standalone", "--defer-setup")
    assert result.returncode == 1 and "新規導入" in result.stderr
    assert config.read_bytes() == before
    assert not any(c.startswith(("brew install", "uv ", "git clone")) for c in _calls(stub))


@pytest.mark.parametrize('existing', [False, True])
def test_config_changed_before_first_lock_stops_before_software(tmp_path, existing):
    home, hermes_home, stub_root, env = _world(tmp_path)
    config = home / '.mcs/config.json'
    if existing:
        config.parent.mkdir(mode=0o700)
        config.write_text('{"runtime_mode":"hermes"}')
        config.chmod(0o600)
    winner = '{"runtime_mode":"standalone"}'
    probe = stub_root / 'runtime-check.py'
    marker = "    case = os.environ.get('STUB_RECOVERY_RUNTIME', 'safe')"
    injection = f'''    os.makedirs({str(config.parent)!r}, mode=0o700, exist_ok=True)
    with open({str(config)!r}, 'w') as stream:
        stream.write({winner!r})
    os.chmod({str(config)!r}, 0o600)
'''
    probe.write_text(probe.read_text().replace(marker, injection + marker))
    result = _run(env, hermes_home, '--no-brew', '--no-llm', '--no-plugin', '--no-services')
    assert result.returncode != 0
    assert '導入前の確認中に設定' in result.stderr
    assert config.read_text() == winner
    assert not any(line.startswith(('brew ', 'git ', 'uv ')) for line in _calls(stub_root))


@pytest.mark.parametrize('provider_trace', [False, True])
def test_existing_data_without_config_keeps_legacy_or_holds_provider_trace(tmp_path, provider_trace):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    data = home / '.mcs/data'
    data.mkdir(mode=0o700, parents=True)
    preserved = data / 'synthetic-user-data'
    preserved.write_bytes(b'preserve')
    if provider_trace:
        marker = data / '.provider-settings-pending.json'
        marker.write_text('{}')
        marker.chmod(0o600)
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert preserved.read_bytes() == b'preserve'
    assert not (data / '.provider-bootstrap-fresh.json').exists()
    if provider_trace:
        assert result.returncode != 0
        assert marker.read_text() == '{}'
        assert not (home / '.mcs/config.json').exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads((home / '.mcs/config.json').read_text()) == {'install_args': SAVED_FLAGS}
        assert not (data / '.provider-settings-authority.json').exists()


def test_noninteractive_install_creates_private_unconfigured_config(tmp_path):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    flags = ('--no-brew', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    result = _run(env, None, *flags)
    assert result.returncode == 0, result.stdout + result.stderr
    config = home / '.mcs/config.json'
    assert json.loads(config.read_text()) == _fresh_config('standalone')
    assert config.stat().st_mode & 0o777 == 0o600
    assert 'まだ利用開始前の初期設定が必要' in result.stdout
    before = (config.read_bytes(), config.stat().st_ino, config.stat().st_mtime_ns)
    result = _run(env, None, *flags)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (config.read_bytes(), config.stat().st_ino, config.stat().st_mtime_ns) == before


@pytest.mark.parametrize('configured', [False, True])
@pytest.mark.parametrize('lineworks', [False, True])
def test_reinstall_over_complete_settings_does_not_ask_for_initial_setup(tmp_path, configured, lineworks):
    home, hermes_home, _, env = _world(tmp_path, configured=True)
    config = home / '.mcs/config.json'
    cfg = {'runtime_mode': 'hermes'}
    if configured:
        cfg.update({'mcs_login_id': 'synthetic-login', 'notify_target': 'synthetic-target'})
    if lineworks:
        cfg['notify_target'] = 'lineworks:synthetic-room'
    config.write_text(json.dumps(cfg))
    result = _run(env, hermes_home, '--no-brew', '--no-llm', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert ('保存済みの基本設定を引き継ぎました' in result.stdout) is configured
    assert '初期設定の開始は不要です' not in result.stdout
    assert result.stdout.count('setup browser') == 1
    assert ('まだ利用開始前の初期設定が必要' in result.stdout) is not configured
    assert '設定は変更していません' not in result.stdout
    assert ('LINE WORKS の接続設定も必要です' in result.stdout) is lineworks
    if lineworks:
        assert result.stdout.index("lineworks_adapter init") < result.stdout.index("lineworks_adapter check")
        assert result.stdout.index("lineworks_adapter check") < result.stdout.index("setup postinstall")
        assert "常駐サービスは不要" in result.stdout
    assert "lineworks_adapter service" not in result.stdout


@pytest.mark.parametrize(("settings", "expected", "staff"), [
    ({"mcs_account_user_id": 582401, "remote_access": {}, "install_args": ["--with-tailscale"]},
     "共有MCSアカウントは登録済み", False),
    ({"stamps": {"account_user_id": 582401},
      "remote_access": {"viewer": "personal", "tailnet_host": "synthetic-mac.example.ts.net"}},
     "既存の固定URLを使う場合", True),
    ({"mcs_account_user_id": 582401, "stamps": {"account_user_id": 582402}},
     "setup check", False),
], ids=["stopped", "existing-viewer", "conflicting-accounts"])
def test_reinstall_follows_saved_account_path_without_repeating_registration(tmp_path, settings, expected, staff):
    home, hermes_home, stub, env = _world(tmp_path, configured=True)
    cfg = {"runtime_mode": "hermes", "mcs_login_id": "synthetic-login", "notify_target": "off", **settings}
    (home / ".mcs/config.json").write_text(json.dumps(cfg))
    result = _run(env, hermes_home, "--no-brew", "--no-llm", "--no-plugin", "--no-services", "--no-recovery")
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout and "setup browser" not in result.stdout
    assert ("setup accounts" in result.stdout) is staff
    assert ("setup remote --url" in result.stdout) is staff
    assert "端末とパスキーを登録" not in result.stdout
    assert ("docs/guides/LOCAL_CHAT.md" in result.stdout) is not staff
    if expected == "setup check":
        assert "共有MCSアカウントは登録済み" not in result.stdout
    assert all(value not in result.stdout + result.stderr
               for value in ("synthetic-login", "582401", "582402", "synthetic-mac.example.ts.net"))
    assert not any("mcs_setup.py init" in call or call.startswith("tailscale ") for call in _calls(stub))


@pytest.mark.parametrize(("mode", "settings", "hint"), [
    ("hermes", {"notify_system_target": "lineworks:synthetic-room"}, "常駐サービスは不要"),
    ("standalone", {"notify": {"interactive": "lineworks"}}, "専用サービスを別に起動しない"),
])
def test_lineworks_connection_check_precedes_postinstall_without_extra_service(tmp_path, mode, settings, hint):
    home, _, stub, env = _world(tmp_path, configured=True)
    cfg = {"runtime_mode": mode, "mcs_login_id": "synthetic-login", "notify_target": "off", **settings}
    (home / ".mcs/config.json").write_text(json.dumps(cfg, indent=2))
    result = _run(env, None, "--no-brew", "--no-llm", "--no-plugin", "--no-recovery")
    assert result.returncode == 0, result.stderr
    assert result.stdout.index("lineworks_adapter init") < result.stdout.index("lineworks_adapter check")
    assert result.stdout.index("lineworks_adapter check") < result.stdout.index("setup postinstall")
    assert hint in result.stdout and "lineworks_adapter service" not in result.stdout
    assert "synthetic-room" not in result.stdout + result.stderr
    assert not any("-m lineworks_adapter" in call for call in _calls(stub))


@pytest.mark.parametrize('raw,expected_configured', [
    ('{\n  "runtime_mode": "hermes",\n  "mcs_login_id":\n    "synthetic-login",\n  "notify_target":\n    "synthetic-target"\n}\n', True),
    ('{"runtime_mode":"hermes","nested":{"mcs_login_id":"synthetic-login","notify_target":"synthetic-target"}}', False),
    ('{"runtime_mode":"hermes","mcs_login_id":"   ","notify_target":"synthetic-target"}', False),
], ids=['multiline_top_level', 'nested_only', 'blank_login_id'])
def test_multiline_and_nested_config_keys_do_not_misclassify_initial_setup(tmp_path, raw, expected_configured):
    home, hermes_home, _, env = _world(tmp_path, configured=True)
    config = home / '.mcs/config.json'
    config.write_text(raw)
    config.chmod(0o600)
    result = _run(env, hermes_home, '--no-brew', '--no-llm', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert ('保存済みの基本設定を引き継ぎました' in result.stdout) is expected_configured
    assert '初期設定の開始は不要です' not in result.stdout
    assert ('まだ利用開始前の初期設定が必要' in result.stdout) is not expected_configured


@pytest.mark.parametrize('runtime', ['hermes', 'standalone'])
def test_explicit_runtime_is_written_into_new_private_config(tmp_path, runtime):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    result = _run(env, None, '--mode', runtime, '--no-brew', '--no-llm',
                  '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    config = home / '.mcs/config.json'
    assert json.loads(config.read_text()) == _fresh_config(runtime)
    assert config.stat().st_mode & 0o777 == 0o600


def test_existing_explicit_install_preserves_other_settings(tmp_path):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    config = home / '.mcs/config.json'
    config.parent.mkdir(mode=0o700)
    initial = {'runtime_mode': 'hermes', 'unknown': {'keep': True}, 'notify_target': 'synthetic'}
    config.write_text(json.dumps(initial))
    result = _run(env, None, '--mode', 'standalone', '--no-brew', '--no-llm',
                  '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(config.read_text()) == {**initial, 'runtime_mode': 'standalone', 'install_args': SAVED_FLAGS}
    assert config.stat().st_mode & 0o777 == 0o600
    data = config.parent / 'data'
    assert data.is_dir()
    assert not (data / '.provider-bootstrap-fresh.json').exists()
    assert not (data / '.provider-bootstrap-complete.json').exists()
    assert not (data / '.provider-settings-authority.json').exists()
    assert not (data / 'provider_settings').exists()


def _split_production_settings(home, **common_overrides):
    """A configured production split system: committed authority and valid common."""
    import provider_settings
    import cloud_policy
    import semantic_jev

    root = home / '.mcs'
    data = root / 'data'
    settings = data / 'provider_settings'
    settings.mkdir(mode=0o700, parents=True)
    data.chmod(0o700)
    common = {'install_args': [], 'cloud_llm': {'mode': 'off'}, 'semantic': {'mode': 'off'},
              'mcs_login_id': 'synthetic-login', 'notify_target': 'off'}
    common.update(common_overrides)
    config = root / 'config.json'
    config.write_text(json.dumps(common))
    config.chmod(0o600)
    providers = {name: {'model': model} for name, model in cloud_policy.PROVIDERS.items()}
    providers['jev'] = {'model': semantic_jev.default_model(), 'daily_request_budget': 0}
    hashes = {}
    for name in provider_settings.PROVIDERS:
        path = settings / (name + '.json')
        path.write_text(json.dumps(providers[name]))
        path.chmod(0o600)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    authority = data / '.provider-settings-authority.json'
    authority.write_text(json.dumps({'version': 2, 'state': 'committed', 'files': hashes,
                                     'common_policy_sha256': provider_settings.common_policy_digest(common)}))
    authority.chmod(0o600)
    return root, config, authority, settings


@pytest.mark.parametrize('option', ['mode', 'recovery'])
def test_split_runtime_switch_commits_during_install(tmp_path, option):
    import provider_settings
    import cloud_policy
    import semantic_jev

    home, _, stub, env = _world(tmp_path)
    root, config, _, _ = _split_production_settings(home)
    initial = json.loads(config.read_text())
    flags = ('--mode', 'standalone') if option == 'mode' else ('--recovery-python', str(stub / 'bin/python3.14'))
    result = _run(env, None, *flags, '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'fresh-runner runtime-edit-decision' in _calls(stub)
    assert 'fresh-runner runtime-edit-apply' in _calls(stub)
    saved = json.loads(config.read_text())
    if option == 'mode':
        assert saved['runtime_mode'] == 'standalone'
    else:
        assert saved['recovery_python'] == str(stub / 'bin/python3.14')
    assert all(saved[key] == value for key, value in initial.items() if key != 'install_args')
    owners = {model: name for name, model in cloud_policy.PROVIDERS.items()}
    checked = provider_settings.read(root, model_owners=owners, jev_model=semantic_jev.default_model())
    assert checked['mode'] == 'split'


def test_split_runtime_switch_defers_missing_scopes_to_setup(tmp_path):
    """A configured Hermes machine without standalone actor scopes still switches:
    the connection setup is install-first and connectors fail closed meanwhile."""
    home, _, stub, env = _world(tmp_path)
    overrides = {
        'notify_target': 'slack:C0123456789', 'notify_system_target': 'slack:C0987654321',
        'notify': {'interactive': 'slack', 'slack': {
            'profile': 'default', 'application_id': 'A0123456789', 'team_id': 'T0123456789',
            'channel_id': 'C0123456789'}},
    }
    _, config, _, _ = _split_production_settings(home, **overrides)
    initial = json.loads(config.read_text())
    result = _run(env, None, '--mode', 'standalone', '--no-llm', '--no-plugin',
                  '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'fresh-runner runtime-edit-decision' in _calls(stub)
    assert 'fresh-runner runtime-edit-apply' in _calls(stub)
    assert '切り替えました' in result.stdout
    saved = json.loads(config.read_text())
    assert saved['runtime_mode'] == 'standalone'
    assert 'allowed_user_ids' not in saved['notify']['slack']
    assert all(saved[key] == value for key, value in initial.items()
               if key not in ('install_args', 'runtime_mode'))


def test_split_runtime_switch_rerun_keeps_migration_guidance(tmp_path):
    """The switch flag describes one run, but the connection debt lives in the
    configuration: a later run no longer switches anything, yet it must keep the
    migration checklist and the setup guidance until init settles the debt."""
    home, _, stub, env = _world(tmp_path)
    overrides = {
        'notify_target': 'slack:C0123456789', 'notify_system_target': 'slack:C0987654321',
        'notify': {'interactive': 'slack', 'slack': {
            'profile': 'default', 'application_id': 'A0123456789', 'team_id': 'T0123456789',
            'channel_id': 'C0123456789'}},
    }
    _split_production_settings(home, **overrides)
    flags = ('--mode', 'standalone', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    first = _run(env, None, *flags)
    assert first.returncode == 0, first.stdout + first.stderr
    assert '切り替えました' in first.stdout
    assert '切替に関する確認' in first.stdout
    second = _run(env, None, *flags)
    assert second.returncode == 0, second.stdout + second.stderr
    assert '切り替えました' not in second.stdout
    assert '切替に関する確認' in second.stdout
    assert '基本設定や接続先の設定をまだ保存していない場合は' in second.stdout
    # The channel preparation needs the missing credentials, so it must not run
    # — not even its --no-services skip note — while the debt is open.
    assert 'Slack専用チャンネル' not in second.stdout


def test_split_runtime_switch_with_complete_shared_scopes_still_offers_setup(tmp_path):
    """The connection credentials live outside the shared configuration, so a
    switch whose shared scopes already validate still owes the setup: the run
    offers it and leaves the channel preparation, which needs those
    credentials, to the init."""
    home, _, stub, env = _world(tmp_path)
    overrides = {
        'notify_target': 'slack:C0123456789', 'notify_system_target': 'slack:C0987654321',
        'notify': {'interactive': 'slack', 'slack': {
            'profile': 'default', 'application_id': 'A0123456789', 'team_id': 'T0123456789',
            'channel_id': 'C0123456789', 'allowed_user_ids': ['U0123456789'], 'project_ids_auto': True}},
    }
    _split_production_settings(home, **overrides)
    result = _run(env, None, '--mode', 'standalone', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert '切り替えました' in result.stdout
    assert '接続情報の登録が必要です' in result.stdout
    assert '基本設定や接続先の設定をまだ保存していない場合は' in result.stdout
    assert 'Slack専用チャンネル' not in result.stdout
    # A later run no longer switches, but the bot credentials are still
    # missing: the debt probe keeps the setup guidance until init stores them.
    again = _run(env, None, '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert again.returncode == 0, again.stdout + again.stderr
    assert '切り替えました' not in again.stdout
    assert '接続情報の登録が必要です' in again.stdout
    assert '基本設定や接続先の設定をまだ保存していない場合は' in again.stdout
    assert 'Slack専用チャンネル' not in again.stdout


def test_standalone_never_installs_beside_a_lingering_hermes_plist(tmp_path):
    """A hermes llama plist that is merely unloaded returns at every login: while
    the file exists the install neither puts in a competing server nor moves the
    pinned models out from under it — removal guidance is shown instead."""
    home, hermes_home, stub, env = _world(tmp_path)
    _split_production_settings(home, runtime_mode='standalone')
    agents = home / 'Library' / 'LaunchAgents'
    agents.mkdir(parents=True, exist_ok=True)
    (agents / 'ai.hermes.llamacpp.plist').write_text('<plist/>')
    models = hermes_home / 'models'
    models.mkdir(parents=True)
    pinned = models / 'Qwen3.5-9B-Q4_K_M.gguf'
    pinned.write_text('stub-model-bytes\n')
    result = _run(env, None, '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert not _bootstraps(stub, 'ai.mcs.llamaserver')
    assert not (home / '.mcs' / 'models' / 'Qwen3.5-9B-Q4_K_M.gguf').exists()
    assert pinned.read_text() == 'stub-model-bytes\n'
    assert '登録を削除してから install.sh を再実行' in result.stderr
    # The epilogue repeats the leftover registration as machine-state debt even
    # for machines without any connection setup outstanding.
    assert 'ログインのたびに読み込まれ、MCS管理のサーバーと競合します' in result.stdout


def test_standalone_moves_pinned_models_once_the_hermes_registration_is_gone(tmp_path):
    """With the plist file removed nothing can come back for the old files, so the
    pinned model moves to the mode's own directory instead of downloading again."""
    home, hermes_home, stub, env = _world(tmp_path)
    _split_production_settings(home, runtime_mode='standalone')
    models = hermes_home / 'models'
    models.mkdir(parents=True)
    source = models / 'Qwen3.5-9B-Q4_K_M.gguf'
    source.write_text('stub-model-bytes\n')
    result = _run(env, None, '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert (home / '.mcs' / 'models' / 'Qwen3.5-9B-Q4_K_M.gguf').read_text() == 'stub-model-bytes\n'
    assert not source.exists()
    assert len(_bootstraps(stub, 'ai.mcs.llamaserver')) == 1
    assert not any(c.startswith('curl') and 'huggingface.co' in c for c in _calls(stub))


@pytest.mark.parametrize('link', ['directory', 'file'])
def test_standalone_keeps_a_model_reached_through_a_symlink(tmp_path, link):
    """A mode directory (or model file) that is a symlink to the other mode's
    copy is the same bytes, not a second hard link: the migration must never
    release the old path, which is the only real file."""
    home, hermes_home, stub, env = _world(tmp_path)
    _split_production_settings(home, runtime_mode='standalone')
    models = hermes_home / 'models'
    models.mkdir(parents=True)
    source = models / 'Qwen3.5-9B-Q4_K_M.gguf'
    source.write_text('stub-model-bytes\n')
    target = home / '.mcs' / 'models'
    if link == 'directory':
        target.symlink_to(models, target_is_directory=True)
    else:
        target.mkdir(parents=True)
        (target / source.name).symlink_to(source)
    result = _run(env, None, '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert source.read_text() == 'stub-model-bytes\n'


def test_split_runtime_switch_refuses_unconfigured_target_before_software(tmp_path):
    import provider_settings

    home, _, stub, env = _world(tmp_path)
    overrides = {'mcs_login_id': None, 'notify_target': None}
    root, config, authority, settings = _split_production_settings(home, **overrides)
    common = json.loads(config.read_text())
    del common['mcs_login_id'], common['notify_target']
    config.write_text(json.dumps(common))
    authority.write_text(json.dumps({**json.loads(authority.read_text()),
        'common_policy_sha256': provider_settings.common_policy_digest(common)}))
    protected = [config, authority, *(settings / (name + '.json') for name in provider_settings.PROVIDERS)]
    before = {path: path.read_bytes() for path in protected}
    result = _run(env, None, '--mode', 'standalone', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    # The decision's exit status must survive the capture under `set -e`: the
    # guided refusal leaves through the installer's own `exit 1`, never the
    # command substitution's raw status.
    assert result.returncode == 1
    assert {path: path.read_bytes() for path in protected} == before
    assert 'fresh-runner runtime-edit-decision' in _calls(stub)
    assert 'fresh-runner runtime-edit-apply' not in _calls(stub)
    assert '変更後の設定に残る問題を先に解消してから' in result.stderr
    assert not any(line.startswith(('brew ', 'git clone', 'uv ', 'launchctl bootstrap')) for line in _calls(stub))
    assert '【1/6】' not in result.stdout


@pytest.mark.parametrize('length', [65536, 65537])
def test_existing_explicit_install_rejects_oversized_update(tmp_path, length):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    config = home / '.mcs/config.json'
    config.parent.mkdir(mode=0o700)
    prefix, suffix = b'{"padding":"', b'"}'
    raw = prefix + b'x' * (length - len(prefix) - len(suffix)) + suffix
    config.write_bytes(raw)
    result = _run(env, None, '--mode', 'standalone', '--no-brew', '--no-llm',
                  '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert '保存せず中止' in result.stderr
    assert config.read_bytes() == raw


def test_existing_explicit_install_respects_shared_edit_lock(tmp_path):
    import config_edit

    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    config = home / '.mcs/config.json'
    config.parent.mkdir(mode=0o700)
    raw = '{"runtime_mode":"hermes","unknown":"kept"}'
    config.write_text(raw)
    with config_edit._edit_lock(config):
        result = _run(env, None, '--mode', 'standalone', '--no-brew', '--no-llm',
                      '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert '別の設定保存が進行中' in result.stderr
    assert config.read_text() == raw


@pytest.mark.parametrize('change', ['edited', 'replaced', 'deleted', 'corrupted', 'symlink'])
def test_existing_explicit_install_refuses_changes_after_initial_read(tmp_path, change):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    config = home / '.mcs/config.json'
    config.parent.mkdir(mode=0o700)
    raw = '{"runtime_mode":"hermes","unknown":{"keep":true}}'
    config.write_text(raw)
    winner = '{"runtime_mode":"hermes","unknown":{"other":true}}'
    action = {
        'edited': f'target.write_text({winner!r})',
        'replaced': "fresh = target.with_name('fresh.json'); fresh.write_text(target.read_text()); fresh.replace(target)",
        'deleted': 'target.unlink()',
        'corrupted': "target.write_text('{broken')",
        'symlink': f"other = target.with_name('other.json'); other.write_text({winner!r}); target.unlink(); target.symlink_to(other)",
    }[change]
    _inject_before_config_persistence(stub, "from pathlib import Path\ntarget = Path(os.environ['HOME']) / '.mcs/config.json'\n" + action)
    result = _run(env, None, '--mode', 'standalone', '--no-brew', '--no-llm',
                  '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert '保存せず中止' in result.stderr
    if change == 'deleted':
        assert not config.exists()
    elif change == 'symlink':
        assert config.is_symlink() and config.read_text() == winner
    else:
        assert config.read_text() == {'edited': winner, 'replaced': raw, 'corrupted': '{broken'}[change]


def test_existing_explicit_install_detects_change_during_publication(tmp_path):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    config = home / '.mcs/config.json'
    config.parent.mkdir(mode=0o700)
    config.write_text('{"runtime_mode":"hermes"}')
    winner = '{"runtime_mode":"hermes","unknown":"kept"}'
    _inject_before_config_persistence(stub, f"""import config_edit
real_snapshot = config_edit._snapshot
calls = []
def raced_snapshot():
    calls.append(1)
    if len(calls) == 2:
        from pathlib import Path
        (Path(os.environ['HOME']) / '.mcs/config.json').write_text({winner!r})
    return real_snapshot()
config_edit._snapshot = raced_snapshot""")
    result = _run(env, None, '--mode', 'standalone', '--no-brew', '--no-llm',
                  '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert '保存せず中止' in result.stderr
    assert config.read_text() == winner


def test_existing_explicit_install_reports_unknown_after_directory_fsync_failure(tmp_path):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    config = home / '.mcs/config.json'
    config.parent.mkdir(mode=0o700)
    config.write_text('{"runtime_mode":"hermes","unknown":"kept"}')
    _inject_before_config_persistence(stub, """import safe_io
def fail_sync(*args, **kwargs):
    raise OSError('synthetic sync failure')
safe_io.fsync_dir = fail_sync""")
    result = _run(env, None, '--mode', 'standalone', '--no-brew', '--no-llm',
                  '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert '保存結果を確認できません' in result.stderr
    assert '保存せず中止' not in result.stderr
    assert json.loads(config.read_text()) == {'runtime_mode': 'standalone', 'unknown': 'kept'}


@pytest.mark.parametrize('mode', ['preflight', 'dry-run'])
def test_config_is_not_created_during_readonly_install_modes(tmp_path, mode):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    _run(env, None, '--' + mode, '--no-brew', '--no-llm', '--no-plugin',
         '--no-services', '--no-recovery')
    assert not (home / '.mcs/config.json').exists()


@pytest.mark.parametrize('explicit', [False, True])
@pytest.mark.parametrize('raw,accepted', [
    ('{"runtime_mode":"hermes","synthetic":{"keep":true}}', True),
    ('{"runtime_mode":"standalone"}', False),
    ('{broken', False),
    ('{"runtime_mode":"hermes","runtime_mode":"standalone"}', False),
    ('{"runtime_mode":"hermes","notify_target":123}', False),
])
def test_config_creation_race_preserves_and_checks_winner(tmp_path, explicit, raw, accepted):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    _race_config_writer(stub, raw)
    flags = (['--mode', 'hermes'] if explicit else []) + [
        '--no-brew', '--no-llm', '--no-plugin', '--no-services', '--no-recovery']
    result = _run(env, None, *flags)
    if not explicit:
        accepted = raw == '{"runtime_mode":"standalone"}'
    assert (result.returncode == 0) is accepted, result.stdout + result.stderr
    if accepted:
        assert json.loads((home / '.mcs/config.json').read_text()) == {**_fresh_config(json.loads(raw)['runtime_mode']), **json.loads(raw)}
    else:
        assert (home / '.mcs/config.json').read_text() == raw
        assert '既存設定を保持' in result.stderr


def test_config_creation_race_rejects_hardlinked_winner(tmp_path):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    raw = '{"runtime_mode":"hermes","synthetic":{"keep":true}}'
    _race_config_writer(stub, raw, hardlink=True)
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert (home / '.mcs/config.json').read_text() == raw
    assert (home / 'synthetic-linked-config').read_text() == raw
    assert (home / '.mcs/data/.provider-bootstrap-fresh.json').is_file()
    assert not (home / '.mcs/data/.provider-settings-authority.json').exists()


def test_config_creation_race_never_follows_a_symlink(tmp_path):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    raw = '{"runtime_mode":"hermes"}'
    _race_config_writer(stub, raw, symlink=True)
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin',
                  '--no-services', '--no-recovery')
    assert result.returncode != 0
    config = home / '.mcs/config.json'
    assert config.is_symlink()
    assert (home / 'synthetic-target.json').read_text() == raw


@pytest.mark.parametrize('mode', [0o644, 0o660, 0o666])
def test_config_creation_race_rejects_nonprivate_winner(tmp_path, mode):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    raw = '{"runtime_mode":"hermes"}'
    _race_config_writer(stub, raw, mode=mode)
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin',
                  '--no-services', '--no-recovery')
    assert result.returncode != 0
    config = home / '.mcs/config.json'
    assert config.read_text() == raw and config.stat().st_mode & 0o777 == mode


@pytest.mark.parametrize('directory', ['home', 'mcs'])
def test_config_creation_rejects_writable_parent_directory(tmp_path, directory):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    root = home / '.mcs'
    if directory == 'mcs':
        root.mkdir(mode=0o700)
    (home if directory == 'home' else root).chmod(0o777)
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin',
                  '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert not (root / 'config.json').exists()
    assert not (root / 'data').exists()
    assert _calls(stub) == []
    assert '本人以外に書き込みを許可' in result.stderr
    assert '設定の改変を防ぐため' in result.stderr
    assert '所有者と権限を管理者に確認' in result.stderr


def test_oversized_config_is_refused_before_installer_changes(tmp_path):
    from mcs_util import CONFIG_MAX_BYTES

    home, _, stub, env = _world(tmp_path)
    root = home / '.mcs'
    root.mkdir(mode=0o700)
    path = root / 'config.json'
    body = b'{"padding":"' + b'x' * CONFIG_MAX_BYTES + b'"}'
    path.write_bytes(body)
    before = (path.stat().st_ino, path.stat().st_mtime_ns)
    args = ['--preflight', '--no-brew', '--no-llm', '--no-plugin', '--no-services', '--no-recovery']
    result = _run(env, None, *args)
    assert result.returncode != 0
    assert 'config.json を読み取れない' in result.stderr
    assert path.read_bytes() == body
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == before
    assert not any(c.startswith(('uv ', 'git clone', 'launchctl bootstrap')) for c in _calls(stub))


def test_mode_detection_accepts_config_at_read_limit(tmp_path):
    from mcs_util import CONFIG_MAX_BYTES

    home, _, _, env = _world(tmp_path)
    root = home / '.mcs'
    root.mkdir(mode=0o700)
    prefix, suffix = b'{"padding":"', b'"}'
    body = prefix + b'x' * (CONFIG_MAX_BYTES - len(prefix) - len(suffix)) + suffix
    path = root / 'config.json'
    path.write_bytes(body)
    result = _run(env, None, '--preflight', '--no-brew', '--no-llm', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert path.read_bytes() == body


def test_config_creation_pins_parent_directory_during_swap(tmp_path):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    _race_config_writer(stub, '{}', swap_parent=True)
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin',
                  '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert not (home / 'synthetic-alternate/config.json').exists()
    assert json.loads((home / 'synthetic-original/config.json').read_bytes()) == {'runtime_mode': 'standalone'}


def test_config_creation_accepts_private_existing_parent_symlink(tmp_path):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    target = tmp_path / 'synthetic-root'
    target.mkdir(mode=0o700)
    (home / '.mcs').symlink_to(target, target_is_directory=True)
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin',
                  '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((target / 'config.json').read_text()) == _fresh_config('standalone')


def test_root_link_target_with_shared_parent_is_refused_before_software(tmp_path):
    home, _, stub, env = _world(tmp_path)
    shared = tmp_path / 'synthetic-shared'
    shared.mkdir()
    shared.chmod(0o770)
    target = shared / 'synthetic-root'
    target.mkdir(mode=0o700)
    (home / '.mcs').symlink_to(target, target_is_directory=True)
    result = _run(env, None, '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert 'リンク先の親フォルダー' in result.stderr
    assert list(target.iterdir()) == []
    assert not any(call.startswith(('brew', 'uv ', 'git clone')) for call in _calls(stub))


@pytest.mark.parametrize('parent_mode', [0o770, 0o1777])
def test_configured_root_link_keeps_shared_parent_unchecked(tmp_path, parent_mode):
    # Only the initial config is created under the parent; an existing install
    # under a shared parent (such as /Users/Shared) must keep reinstalling.
    home, hermes_home, _, env = _world(tmp_path)
    shared = tmp_path / 'synthetic-shared'
    shared.mkdir()
    shared.chmod(parent_mode)
    target = shared / 'synthetic-root'
    (target / 'data').mkdir(mode=0o700, parents=True)
    target.chmod(0o700)
    (target / 'config.json').write_text('{"runtime_mode":"hermes"}')
    (target / 'config.json').chmod(0o600)
    (home / '.mcs').symlink_to(target, target_is_directory=True)
    result = _run(env, hermes_home, '--no-brew', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'リンク先の親フォルダー' not in result.stderr


def test_relative_hermes_home_names_the_invocation_directory_with_root_link(tmp_path):
    home, _, stub, env = _world(tmp_path)
    target = tmp_path / 'synthetic-root'
    (target / 'data').mkdir(mode=0o700, parents=True)
    target.chmod(0o700)
    (target / 'config.json').write_text('{"runtime_mode":"hermes"}')
    (target / 'config.json').chmod(0o600)
    (home / '.mcs').symlink_to(target, target_is_directory=True)
    work = tmp_path / 'synthetic-work'
    work.mkdir()
    result = _run(env, None, '--no-brew', '--no-llm', '--no-plugin', '--no-services',
                  '--no-recovery', './synthetic-hermes', cwd=work)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (work / 'synthetic-hermes/hermes-agent').is_dir()
    assert not (target / 'synthetic-hermes').exists()


def test_fresh_private_root_link_swap_stops_without_writing_new_target(tmp_path):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    original = tmp_path / 'synthetic-original-root'
    alternate = tmp_path / 'synthetic-alternate-root'
    original.mkdir(mode=0o700)
    alternate.mkdir(mode=0o700)
    alias = home / '.mcs'
    alias.symlink_to(original, target_is_directory=True)
    brew = stub / 'bin' / 'brew'
    brew.write_text("#!/bin/sh\n"
                    "if [ ! -e \"$STUB_STATE/root-swapped\" ]; then\n"
                    "  rm \"$HOME/.mcs\"\n"
                    f"  ln -s '{alternate}' \"$HOME/.mcs\"\n"
                    "  touch \"$STUB_STATE/root-swapped\"\n"
                    "fi\nexit 0\n")
    brew.chmod(0o755)
    result = _run(env, None, '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert 'リンクが変更されました' in result.stderr
    assert (original / 'data' / '.provider-bootstrap-fresh.json').is_file()
    assert not (alternate / 'data').exists()
    assert not (alternate / 'config.json').exists()


def test_config_creation_race_rejects_different_recovery_selection(tmp_path):
    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    selected = str(stub / 'bin/python3.14')
    raw = json.dumps({'runtime_mode': 'hermes', 'recovery_python': '/synthetic/other-python'})
    _race_config_writer(stub, raw)
    result = _run(env, None, '--mode', 'hermes', '--recovery-python', selected,
                  '--no-brew', '--no-llm', '--no-plugin', '--no-services', '--no-recovery')
    assert result.returncode != 0
    assert (home / '.mcs/config.json').read_text() == raw
    assert '既存設定を保持' in result.stderr


def test_failed_later_install_stage_keeps_created_config_for_retry(tmp_path):
    home, _, _, env = _world(tmp_path)
    _real_config_writer(env)
    flags = ('--no-brew', '--no-llm', '--no-plugin', '--no-recovery')
    result = _run({**env, 'STUB_FAIL_SERVICES': '1'}, None, *flags)
    assert result.returncode != 0
    config = home / '.mcs/config.json'
    assert json.loads(config.read_bytes()) == _fresh_config('standalone', saved=False)
    result = _run(env, None, *flags)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(config.read_text()) == _fresh_config('standalone')


@pytest.mark.parametrize('race', [False, True])
def test_interactive_resume_can_choose_mode_after_noninteractive_failure(tmp_path, race):
    import errno
    import pty
    import select
    import time

    home, hermes_home, stub, env = _world(tmp_path)
    _real_config_writer(env)
    result = _run({**env, 'STUB_FAIL_SERVICES': '1'}, None, '--no-brew', '--no-llm',
                  '--no-plugin', '--no-recovery')
    assert result.returncode != 0
    config = home / '.mcs/config.json'
    assert json.loads(config.read_bytes()) == _fresh_config('standalone', saved=False)
    winner = '{"runtime_mode":"hermes","synthetic":"kept"}'
    baseline_calls = len(_calls(stub))
    master, slave = pty.openpty()
    process = subprocess.Popen(['sh', str(INSTALL), '--no-brew', '--no-llm',
                                '--no-plugin', '--no-services', '--no-recovery'],
                               stdin=slave, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    output = b''
    deadline = time.monotonic() + 60
    try:
        prompts = [('選択 [1・推奨 / 2 / 0'.encode(), b'1\n'),
                   ('この内容で導入する（推奨）'.encode(), b'1\n')]
        for prompt, answer in prompts:
            while prompt not in output:
                remaining = deadline - time.monotonic()
                assert remaining > 0 and select.select([master], [], [], remaining)[0], output
                output += os.read(master, 4096)
                assert len(output) < 100000
            if race and prompt == 'この内容で導入する（推奨）'.encode():
                # The bootstrap snapshot was captured before this confirmation.
                # Replace the real config before the checked CAS is attempted.
                config.write_text(winner)
            os.write(master, answer)
        while process.poll() is None:
            remaining = deadline - time.monotonic()
            assert remaining > 0
            if select.select([master], [], [], remaining)[0]:
                try:
                    output += os.read(master, 4096)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    break
        status = process.wait(timeout=max(0.1, deadline - time.monotonic()))
        assert (status != 0) is race, output
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
    if race:
        assert config.read_text() == winner
        assert not any('mcs_setup.py services' in call for call in _calls(stub)[baseline_calls:])
    else:
        assert json.loads(config.read_text()) == _fresh_config('standalone')
    assert not hermes_home.joinpath('plugins/mcs-discord-commands').exists()


@pytest.mark.parametrize('outcome', ['save', 'cancel', 'preview_race', 'first_lock_race', 'race'])
def test_interactive_bootstrap_runtime_choice_uses_checked_snapshot(tmp_path, outcome):
    import errno
    import pty
    import select
    import time
    import provider_settings

    home, _, stub, env = _world(tmp_path)
    _real_config_writer(env)
    root = home / '.mcs'
    data = root / 'data'
    providers = data / 'provider_settings'
    providers.mkdir(mode=0o700, parents=True)
    data.chmod(0o700)
    # An existing lock file makes the installer lock before the first read.
    # Without it, the first locked recheck catches the edit before bootstrap apply.
    if outcome == 'race':
        (data / 'update.lock').touch(mode=0o600)
    common = {'install_args': SAVED_FLAGS, 'synthetic_unknown': {'keep': True}}
    config = root / 'config.json'
    config.write_text(json.dumps(common))
    config.chmod(0o600)
    hashes = {}
    for name in provider_settings.PROVIDERS:
        path = providers / (name + '.json')
        path.write_text('{}')
        path.chmod(0o600)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    authority = data / '.provider-settings-authority.json'
    authority.write_text(json.dumps({'version': 2, 'state': 'committed',
        'configuration_state': 'bootstrap', 'files': hashes,
        'common_policy_sha256': provider_settings.common_policy_digest(common)}))
    authority.chmod(0o600)
    before = config.read_bytes()
    master, slave = pty.openpty()
    process = subprocess.Popen(['sh', str(INSTALL), '--no-brew', '--no-llm', '--no-plugin',
                                '--no-services', '--no-recovery'], stdin=slave, stdout=slave,
                               stderr=slave, env=env)
    os.close(slave)
    output = b''
    deadline = time.monotonic() + 60

    def wait_for(prompt=None):
        nonlocal output
        while prompt is None or prompt not in output:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([master], [], [], remaining)[0], output
            try:
                chunk = os.read(master, 4096)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            output += chunk
            assert len(output) < 100000
        if prompt is not None:
            assert prompt in output, output

    try:
        # Edit while the installer is blocked on a prompt, never concurrently
        # with its reads. Verify the refusal at each snapshot check.
        winner = {**common, 'synthetic_unknown': {'keep': False}}
        wait_for('選択 [1・推奨 / 2 / 0'.encode())
        if outcome == 'preview_race':
            config.write_text(json.dumps(winner))
        os.write(master, b'1\n')
        if outcome != 'preview_race':
            wait_for('この内容で導入する（推奨）'.encode())
            if outcome in ('first_lock_race', 'race'):
                config.write_text(json.dumps(winner))
            os.write(master, b'2\n' if outcome == 'cancel' else b'1\n')
        wait_for()  # Drain the refusal reason even after the child exits.
        status = process.wait(timeout=max(0.1, deadline - time.monotonic()))
        assert (status == 0) is (outcome == 'save'), output
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
    if outcome == 'save':
        assert json.loads(config.read_text()) == {**common, 'runtime_mode': 'standalone'}
        # A bootstrap machine never operated in any mode: completing the first
        # installation with a runtime choice is not a migration away from one.
        assert '切り替えました' not in output.decode(errors='replace')
    elif outcome == 'cancel':
        assert config.read_bytes() == before
    else:
        assert json.loads(config.read_text()) == winner
        if outcome == 'preview_race':
            assert '以前の追加ソフトの導入設定を確認できません'.encode() in output
            assert 'この内容で導入する'.encode() not in output
        elif outcome == 'first_lock_race':
            assert '導入前の確認中に設定が変更されました'.encode() in output
        else:
            assert '初回設定が変更されたため停止しました'.encode() in output
    assert not any('mcs_setup.py services' in call for call in _calls(stub))
