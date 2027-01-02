"""API key setup uses only synthetic values and a private temporary root."""
import os

import pytest

import api_key_setup
import mcs_cli
import mcs_setup
import mcs_util
import setup_wizard
from test_mcs_setup import _init_env


@pytest.fixture
def terminal(monkeypatch, capsys):
    monkeypatch.setattr(api_key_setup, 'is_terminal', lambda: True)
    return monkeypatch


def answers(monkeypatch, selections, keys=()):
    choices, secrets = iter(selections), iter(keys)
    monkeypatch.setattr('builtins.input', lambda _: next(choices))
    monkeypatch.setattr(api_key_setup.getpass, 'getpass', lambda _: next(secrets))


def fitting_key(index):
    """Key material matching each provider's known prefix, all synthetic."""
    return ['synthetic-key', 'sk-ant-api03-synthetic', 'sk-proj-synthetic'][index]

def test_save_selected_key_preserves_other_credentials_and_never_prints_values(tmp_path, terminal, capsys):
    path = tmp_path / '.env'
    path.write_text('MCS_PASSWORD=synthetic-password\nOTHER=keep\nOTHER=keep-again\n')
    path.chmod(0o600)
    answers(terminal, ['1', '2', '2', '1'], ['synthetic-jev-key'])
    assert api_key_setup.run(tmp_path) == 0
    assert path.read_text() == ('MCS_PASSWORD=synthetic-password\nOTHER=keep\nOTHER=keep-again\n'
                                'TYPESAFE_API_KEY=synthetic-jev-key\n')
    assert mcs_util.private_env_value('TYPESAFE_API_KEY', tmp_path) == 'synthetic-jev-key'
    assert path.stat().st_mode & 0o777 == 0o600
    captured = capsys.readouterr()
    assert 'synthetic-jev-key' not in captured.out + captured.err
    assert 'synthetic-password' not in captured.out + captured.err


def test_jev_warning_precedes_the_first_choice(tmp_path, terminal, capsys):
    def cancel(_):
        notice = capsys.readouterr().out
        assert '判定先と動作モードがどちらも未指定' in notice
        assert 'Jevキーを登録すると次の処理' in notice
        assert '費用上限' in notice and '未処理のまま残っている過去の投稿や要約もAnthropicまたはOpenAI' in notice
        return '0'

    terminal.setattr('builtins.input', cancel)
    assert api_key_setup.run(tmp_path) == 0
    assert not (tmp_path / '.env').exists()


def test_declining_save_preserves_file(tmp_path, terminal):
    path = tmp_path / '.env'
    path.write_text('MCS_PASSWORD=synthetic-password\n')
    path.chmod(0o600)
    before = path.read_bytes()
    answers(terminal, ['1', '2', '2', '2'], ['synthetic-key'])
    assert api_key_setup.run(tmp_path) == 0
    assert path.read_bytes() == before


def test_both_keys_and_quoted_characters_round_trip(tmp_path, terminal):
    answers(terminal, ['1', '1', '2', '1'], ['synthetic-jev', 'sk-ant-api03-synthetic"quoted'])
    assert api_key_setup.run(tmp_path) == 0
    assert mcs_util.private_env_value('TYPESAFE_API_KEY', tmp_path) == 'synthetic-jev'
    assert mcs_util.private_env_value('MCS_ANTHROPIC_API_KEY', tmp_path) == 'sk-ant-api03-synthetic"quoted'


def test_openai_key_can_be_added_without_replacing_other_keys(tmp_path, terminal, capsys):
    path = tmp_path / '.env'
    path.write_text('MCS_ANTHROPIC_API_KEY=synthetic-retained\n')
    path.chmod(0o600)
    answers(terminal, ['2', '2', '1', '1'], ['sk-proj-synthetic-openai'])
    assert api_key_setup.run(tmp_path) == 0
    assert mcs_util.private_env_value('MCS_OPENAI_API_KEY', tmp_path) == 'sk-proj-synthetic-openai'
    assert mcs_util.private_env_value('MCS_ANTHROPIC_API_KEY', tmp_path) == 'synthetic-retained'
    assert 'sk-proj-synthetic-openai' not in capsys.readouterr().out


def test_explicit_change_replaces_exported_duplicate(tmp_path, terminal):
    path = tmp_path / '.env'
    path.write_text('export TYPESAFE_API_KEY=synthetic-old\nOTHER=keep\n')
    path.chmod(0o600)
    answers(terminal, ['1', '2', '2', '1'], ['synthetic-new'])
    assert api_key_setup.run(tmp_path) == 0
    assert path.read_text() == 'OTHER=keep\nTYPESAFE_API_KEY=synthetic-new\n'


@pytest.mark.parametrize('index', range(3))
@pytest.mark.parametrize('extra', ['export ', 'export    ', 'export\t', None])
def test_only_a_valid_key_replacement_preserves_an_explicit_grant(tmp_path, terminal, capsys, index, extra):
    key, _ = api_key_setup.KEYS[index]
    switch = mcs_util.provider_switches()[key]
    path = tmp_path / '.env'
    preserved = b'# unrelated\r\nOTHER=keep\r\n'
    duplicate = f'{extra}{key}=synthetic-duplicate\r\n' if extra else ''
    path.write_bytes(preserved + f'{key}=synthetic-old\r\n{duplicate}{switch}=on\r\n'.encode())
    path.chmod(0o600)
    selections = ['2', '2', '2', '1']
    selections[index] = '1'
    answers(terminal, selections, [fitting_key(index)])
    assert api_key_setup.run(tmp_path) == 0
    assert path.read_bytes().startswith(preserved)
    assert path.stat().st_mode & 0o777 == 0o600
    assert mcs_util.stored_provider_key_problem(key, tmp_path) is None
    assert mcs_util.saved_provider_key_matches(key, tmp_path, fitting_key(index))
    assert mcs_util.provider_enabled(key, tmp_path, require_explicit=True) is (extra is None)
    output = capsys.readouterr()
    assert 'synthetic' not in output.out + output.err


@pytest.mark.parametrize('previous', ['', 'MCS_OPENAI_API_KEY="broken\n'])
def test_registration_does_not_reactivate_an_orphaned_grant(tmp_path, terminal, previous):
    path = tmp_path / '.env'
    path.write_text(previous + 'MCS_OPENAI_ENABLED=on\n')
    path.chmod(0o600)
    answers(terminal, ['2', '2', '1', '1'], [fitting_key(2)])
    assert api_key_setup.run(tmp_path) == 0
    assert mcs_util.provider_enabled('MCS_OPENAI_API_KEY', tmp_path, require_explicit=True) is False
    assert mcs_util.saved_provider_key_matches('MCS_OPENAI_API_KEY', tmp_path, fitting_key(2))


def test_repair_cannot_delete_a_neighbour_hidden_by_a_control_character(tmp_path, terminal):
    path = tmp_path / '.env'
    before = b'MCS_OPENAI_API_KEY=synthetic-old\vOTHER=keep\nMCS_OPENAI_ENABLED=on\n'
    path.write_bytes(before)
    path.chmod(0o600)
    answers(terminal, ['2', '2', '1', '1'], [fitting_key(2)])
    assert api_key_setup.run(tmp_path) == 1
    assert path.read_bytes() == before


def test_post_publication_failure_reports_unknown(tmp_path, terminal, capsys):
    answers(terminal, ['1', '2', '2', '1'], ['synthetic-key'])
    original = api_key_setup.safe_io.atomic_write
    def write(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('synthetic directory sync failure')
    terminal.setattr(api_key_setup.safe_io, 'atomic_write', write)
    assert api_key_setup.run(tmp_path) == 1
    assert mcs_util.private_env_value('TYPESAFE_API_KEY', tmp_path) == 'synthetic-key'
    text = capsys.readouterr().out
    assert '保存結果を確認できません' in text and 'synthetic-key' not in text


def test_concurrent_change_is_not_overwritten(tmp_path, terminal, capsys):
    path = tmp_path / '.env'
    path.write_text('MCS_PASSWORD=before\n')
    path.chmod(0o600)
    def enter(_):
        path.write_text('MCS_PASSWORD=after\n')
        return 'synthetic-key'
    terminal.setattr(api_key_setup.getpass, 'getpass', enter)
    terminal.setattr('builtins.input', lambda _: next(selections))
    selections = iter(['1', '2', '2', '1'])
    assert api_key_setup.run(tmp_path) == 1
    assert path.read_text() == 'MCS_PASSWORD=after\n'
    assert 'synthetic-key' not in capsys.readouterr().out


@pytest.mark.parametrize('bad', ['symlink', 'public', 'hardlink'])
def test_untrusted_env_is_not_replaced(tmp_path, terminal, bad):
    path = tmp_path / '.env'
    target = tmp_path / 'other'
    target.write_text('MCS_PASSWORD=synthetic\n')
    target.chmod(0o600)
    if bad == 'symlink':
        path.symlink_to(target)
    elif bad == 'hardlink':
        os.link(target, path)
    else:
        path.write_text('MCS_PASSWORD=synthetic\n')
        path.chmod(0o644)
    assert api_key_setup.run(tmp_path) == 1
    assert target.read_text() == 'MCS_PASSWORD=synthetic\n'
    assert path.is_symlink() if bad == 'symlink' else path.exists()


def test_untrusted_env_reports_nothing_was_saved(tmp_path, terminal, capsys):
    path = tmp_path / '.env'
    path.write_text('MCS_PASSWORD=synthetic\n')
    path.chmod(0o644)
    terminal.setattr('builtins.input', lambda _: pytest.fail('unexpected prompt'))
    assert api_key_setup.run(tmp_path) == 1
    text = capsys.readouterr().out
    assert 'APIキーは保存していません' in text and '保存結果を確認できません' not in text


@pytest.mark.parametrize('cause,expected', [
    ('configuration_changed', 'この操作を始めた後に設定が変更されました'),
    ('no_hidden_input', '入力を非表示にできません'),
    ('not_utf8', 'UTF-8の文字として読み取れません')])
def test_refusal_before_saving_names_its_own_cause(tmp_path, terminal, capsys, cause, expected):
    # Only a storage refusal points at the .env permissions.
    path = tmp_path / '.env'
    path.write_bytes(b'\xffSYNTHETIC=1\n' if cause == 'not_utf8' else b'MCS_PASSWORD=synthetic\n')
    path.chmod(0o600)
    before = path.read_bytes()

    def hidden_input_unavailable(_prompt):
        raise api_key_setup.getpass.GetPassWarning('synthetic')

    terminal.setattr('builtins.input', lambda _: '1')
    terminal.setattr(api_key_setup.getpass, 'getpass', hidden_input_unavailable)
    admission = (lambda: False) if cause == 'configuration_changed' else None
    assert api_key_setup.run(tmp_path, admission=admission) == 1
    text = capsys.readouterr().out
    assert 'APIキーは保存していません' in text and expected in text
    assert '権限0600' not in text and '保存結果を確認できません' not in text
    assert path.read_bytes() == before


def test_noninteractive_does_not_prompt_or_write(tmp_path, monkeypatch):
    monkeypatch.setattr(api_key_setup, 'is_terminal', lambda: False)
    monkeypatch.setattr('builtins.input', lambda _: pytest.fail('unexpected prompt'))
    assert api_key_setup.run(tmp_path) == 2
    assert not (tmp_path / '.env').exists()


@pytest.mark.parametrize('index', range(3))
def test_config_change_during_entry_prevents_saving(tmp_path, terminal, index, capsys):
    selections = ['2', '2', '2', '1']
    selections[index] = '1'
    current = [True]
    answers(terminal, selections)
    def enter(_):
        current[0] = False
        return fitting_key(index)
    terminal.setattr(api_key_setup.getpass, 'getpass', enter)
    assert api_key_setup.run(tmp_path, admission=lambda: current[0]) == 1
    assert not (tmp_path / '.env').exists()
    assert fitting_key(index) not in capsys.readouterr().out


@pytest.mark.parametrize('index', range(3))
def test_replaced_root_during_entry_never_receives_key(tmp_path, terminal, index):
    root = tmp_path / 'root'
    root.mkdir(mode=0o700)
    original = tmp_path / 'original'
    selections = ['2', '2', '2', '1']
    selections[index] = '1'
    answers(terminal, selections)
    def enter(_):
        root.rename(original)
        root.mkdir(mode=0o700)
        return fitting_key(index)
    terminal.setattr(api_key_setup.getpass, 'getpass', enter)
    assert api_key_setup.run(root) == 1
    assert not (root / '.env').exists() and not (original / '.env').exists()


@pytest.mark.parametrize('index', range(3))
def test_post_publication_replacement_is_not_reported_as_success(tmp_path, terminal, index, capsys):
    selections = ['2', '2', '2', '1']
    selections[index] = '1'
    answers(terminal, selections, [fitting_key(index)])
    original = api_key_setup.safe_io.atomic_write
    def replace(*args, **kwargs):
        original(*args, **kwargs)
        path = tmp_path / '.env'
        path.write_text('OTHER=synthetic\n')
    terminal.setattr(api_key_setup.safe_io, 'atomic_write', replace)
    assert api_key_setup.run(tmp_path) == 1
    assert '保存結果を確認できません' in capsys.readouterr().out


@pytest.mark.parametrize('damage', ['mode', 'hardlink', 'reader'])
def test_post_publication_requires_private_readable_single_file(tmp_path, terminal, damage):
    answers(terminal, ['1', '2', '2', '1'], ['synthetic-key'])
    original = api_key_setup.safe_io.atomic_write
    def write(*args, **kwargs):
        original(*args, **kwargs)
        path = tmp_path / '.env'
        if damage == 'mode':
            path.chmod(0o644)
        elif damage == 'hardlink':
            os.link(path, tmp_path / 'copy')
        else:
            terminal.setattr(mcs_util, 'private_env_value', lambda *args: None)
    terminal.setattr(api_key_setup.safe_io, 'atomic_write', write)
    assert api_key_setup.run(tmp_path) == 1


def test_config_guard_exception_fails_closed(tmp_path, terminal):
    def unavailable():
        raise RuntimeError('synthetic')
    terminal.setattr('builtins.input', lambda _: pytest.fail('unexpected prompt'))
    assert api_key_setup.run(tmp_path, admission=unavailable) == 1
    assert not (tmp_path / '.env').exists()


def test_stale_config_refuses_before_prompt(tmp_path, terminal):
    terminal.setattr('builtins.input', lambda _: pytest.fail('unexpected prompt'))
    terminal.setattr(api_key_setup.getpass, 'getpass', lambda _: pytest.fail('unexpected secret prompt'))
    assert api_key_setup.run(tmp_path, admission=lambda: False) == 1
    assert not (tmp_path / '.env').exists()


def test_cli_routes_to_api_key_setup(monkeypatch):
    calls = []
    monkeypatch.setenv('MCS_LIFECYCLE_PINNED', '1')
    monkeypatch.setattr(mcs_setup, 'main', lambda args: calls.append(args) or 0)
    assert mcs_cli.main(['setup', 'api-keys']) == 0
    assert calls == [['api-keys']]


def test_interactive_init_offers_keys_after_config_is_saved(tmp_path, terminal):
    _init_env(terminal, tmp_path, {'mcs_login_id': 'synthetic', 'notify_target': 'local'})
    terminal.setattr(setup_wizard, 'wizard', lambda cfg: 1)
    terminal.setattr(setup_wizard, 'wizard_optional_features', lambda cfg: None)
    terminal.setattr(setup_wizard, 'wizard_drug_map', lambda *a, **k: None)
    terminal.setattr(setup_wizard, 'confirm_save', lambda *a, **k: True)
    terminal.setattr(mcs_setup, '_init_store_secrets', lambda *a: None)
    calls = []
    def setup_keys(root):
        assert (tmp_path / 'c.json').is_file()
        calls.append(root)
        return 0
    terminal.setattr(api_key_setup, 'run', setup_keys)
    assert mcs_setup.main(['init']) == 0
    assert calls == [str(tmp_path)]


@pytest.mark.parametrize('key_result, expected, proceeds', [(1, 1, True), (130, 130, False)])
def test_init_handles_key_failure_without_hiding_partial_state(tmp_path, terminal, key_result, expected, proceeds, capsys):
    _init_env(terminal, tmp_path, {'mcs_login_id': 'synthetic', 'notify_target': 'local'})
    terminal.setattr(setup_wizard, 'wizard', lambda cfg: 1)
    terminal.setattr(setup_wizard, 'wizard_optional_features', lambda cfg: None)
    terminal.setattr(setup_wizard, 'wizard_drug_map', lambda *a, **k: None)
    terminal.setattr(setup_wizard, 'confirm_save', lambda *a, **k: True)
    terminal.setattr(mcs_setup, '_init_store_secrets', lambda *a: None)
    terminal.setattr(api_key_setup, 'run', lambda _: key_result)
    called = []
    terminal.setattr(mcs_setup, '_apply_plugin_integration', lambda *a: called.append(True) or True)
    assert mcs_setup.main(['init']) == expected
    assert bool(called) is proceeds
    out = capsys.readouterr().out
    # stopping here leaves the sign-in and account steps undone, which the key menu alone never finishes
    assert '設定は保存済み' in out and ('初期設定は途中です' in out) is not proceeds
@pytest.mark.parametrize("key", api_key_setup.KNOWN_PREFIXES)
def test_prefix_alone_is_not_a_complete_key(key):
    assert "先頭部分" in api_key_setup._format_warning(key, api_key_setup.KNOWN_PREFIXES[key])


def test_format_warning_detects_cross_provider_paste():
    assert api_key_setup._format_warning('MCS_OPENAI_API_KEY', 'sk-ant-api03-synthetic') is not None
    assert api_key_setup._format_warning('MCS_ANTHROPIC_API_KEY', 'sk-proj-synthetic') is not None
    assert api_key_setup._format_warning('MCS_ANTHROPIC_API_KEY', 'synthetic-no-prefix') is not None
    assert api_key_setup._format_warning('MCS_OPENAI_API_KEY', 'synthetic-no-prefix') is not None


def test_format_warning_accepts_known_prefixes_and_skips_jev():
    assert api_key_setup._format_warning('MCS_ANTHROPIC_API_KEY', 'sk-ant-api03-synthetic') is None
    assert api_key_setup._format_warning('MCS_OPENAI_API_KEY', 'sk-proj-synthetic') is None
    assert api_key_setup._format_warning('MCS_OPENAI_API_KEY', 'sk-synthetic-legacy') is None
    assert api_key_setup._format_warning('TYPESAFE_API_KEY', 'synthetic-any-format') is None


def test_warning_then_reentry_uses_corrected_key(tmp_path, terminal, capsys):
    answers(terminal, ['2', '1', '1', '2', '1'], ['synthetic-wrong', 'sk-ant-api03-synthetic'])
    assert api_key_setup.run(tmp_path) == 0
    assert mcs_util.private_env_value('MCS_ANTHROPIC_API_KEY', tmp_path) == 'sk-ant-api03-synthetic'
    text = capsys.readouterr().out
    assert '既知の形式' in text and 'synthetic-wrong' not in text


def test_warning_then_keep_saves_unusual_key(tmp_path, terminal):
    answers(terminal, ['2', '1', '2', '2', '1'], ['synthetic-unusual'])
    assert api_key_setup.run(tmp_path) == 0
    assert mcs_util.private_env_value('MCS_ANTHROPIC_API_KEY', tmp_path) == 'synthetic-unusual'


def test_warning_then_abort_saves_nothing(tmp_path, terminal):
    answers(terminal, ['2', '1', '0'], ['synthetic-unusual'])
    assert api_key_setup.run(tmp_path) == 0
    assert mcs_util.private_env_value('MCS_ANTHROPIC_API_KEY', tmp_path) is None


def test_cross_provider_warning_mentions_anthropic(tmp_path, terminal, capsys):
    answers(terminal, ['2', '2', '1', '0'], ['sk-ant-api03-synthetic'])
    assert api_key_setup.run(tmp_path) == 0
    assert 'Anthropicの形式' in capsys.readouterr().out
