"""Synthetic init conflicts, including the side effects preceding publication."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest
import config_edit
import lifecycle_io
import mcs_setup
import mcs_tenant
import tenant_database
import tenant_enrollment
import external_transfer
import safe_io
import setup_config_snapshot
import tenant_record
from test_mcs_setup import _init_env


def _setup(monkeypatch, tmp_path):
    cfg = {'mcs_login_id': 'synthetic', 'notify_target': 'local'}
    _init_env(monkeypatch, tmp_path, cfg)
    monkeypatch.setattr(mcs_setup, '_init_store_secrets', lambda *_: None)
    return cfg, tmp_path / 'c.json'


def _legacy_pair(tmp_path, *, verified=True):
    import homecare_modules
    import homecare_store
    import ledger
    (tmp_path / 'data').mkdir(exist_ok=True)
    with closing(ledger.Ledger(str(tmp_path / 'data' / 'ledger.db'))) as writer:
        if verified:
            profile = {"sender_id": 434521, "sender_id_source": "users/self"}
            writer.db.execute("INSERT INTO artifacts(kind,content,created_at) VALUES('self_profile_v1',?,1)",
                              (json.dumps(profile),))
            writer.db.commit()
    homecare_store.connect(tmp_path / 'data' / 'homecare.db', [homecare_modules.CORE]).close()


@pytest.mark.parametrize("verified", [False, True])
def test_legacy_pair_only_needs_proof_for_explicit_registration(monkeypatch, tmp_path, verified):
    cfg, path = _setup(monkeypatch, tmp_path)
    _legacy_pair(tmp_path, verified=verified)
    if verified:
        path.write_text(json.dumps({**cfg, "mcs_account_user_id": 434521}))
    # A routine edit does not require or attempt to bind a pair lacking the account proof.
    assert mcs_setup.main(['init', '--yes', '--set', 'self_posts=true']) == 0
    before = path.read_bytes()
    assert json.loads(before)['self_posts'] is True
    assert not mcs_tenant.registration_started(tmp_path)
    if not verified:
        monkeypatch.setattr(mcs_setup, '_init_store_secrets', lambda *_: pytest.fail('credential storage'))
    assert mcs_setup.main(['init', '--yes', '--register-device']) == (0 if verified else 1)
    if not verified:
        assert path.read_bytes() == before
    assert mcs_tenant.binding_required(tmp_path) is verified
    assert not (tmp_path / tenant_record.PENDING).exists()
    for kind in ("ledger", "homecare"):
        source = tmp_path / "data" / (kind + ".db")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
            assert tenant_database.read(db, kind) == mcs_tenant.tenant_id(tmp_path)


@pytest.mark.parametrize("missing", ["file", "broken", "login"])
def test_recreating_settings_does_not_register_an_existing_collection(monkeypatch, tmp_path, missing):
    cfg, path = _setup(monkeypatch, tmp_path)
    _legacy_pair(tmp_path)
    if missing == "file":
        path.unlink()
    elif missing == "broken":
        path.write_text("{")
    else:
        path.write_text(json.dumps({"notify_target": "local", "mcs_account_user_id": 434521}))
    assert mcs_setup.main(["init", "--yes", "--login-id", cfg["mcs_login_id"], "--notify-target", "local"]) == 0
    saved = json.loads(path.read_text())
    assert saved["mcs_login_id"] == cfg["mcs_login_id"]
    assert saved.get("mcs_account_user_id") == (434521 if missing == "login" else None)
    assert not mcs_tenant.registration_started(tmp_path)
    for name in ("ledger", "homecare"):
        source = tmp_path / "data" / (name + ".db")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
            assert tenant_database.read(db, name) is None
    # Recreating a file must never fill the missing account ID from the ledger.
    assert mcs_setup.main(["init", "--yes", "--register-device"]) == (0 if missing == "login" else 1)
    assert mcs_tenant.binding_required(tmp_path) is (missing == "login")


@pytest.mark.parametrize("collected", [False, True])
def test_init_stops_if_collection_changes_the_registration_decision(monkeypatch, tmp_path, collected):
    cfg, path = _setup(monkeypatch, tmp_path)
    path.unlink()
    if collected:
        _legacy_pair(tmp_path)

    def change_after_review(*_args):
        if collected:
            (tmp_path / "data").rename(tmp_path / "previous")
        else:
            _legacy_pair(tmp_path)

    monkeypatch.setattr(mcs_setup, "_init_store_secrets", change_after_review)
    assert mcs_setup.main(["init", "--yes", "--login-id", cfg["mcs_login_id"], "--notify-target", "local"]) == 1
    assert not path.exists() and not mcs_tenant.registration_started(tmp_path)


def test_init_preserves_competing_edit_after_confirmation(monkeypatch, tmp_path, capsys):
    cfg, path = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard', lambda _: 1)
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard_optional_features', lambda *_a, **_k: None)
    def confirm(*_a, **_k):
        path.write_text(json.dumps({**cfg, 'self_posts': True}))
        return True
    monkeypatch.setattr(mcs_setup.setup_wizard, 'confirm_save', confirm)
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard_drug_map', lambda *_a, **_k: None)
    assert mcs_setup.main(['init']) == 1
    assert json.loads(path.read_text())['self_posts'] is True
    assert '認証情報や辞書' in capsys.readouterr().out


def test_init_does_not_replace_a_concurrent_creator(monkeypatch, tmp_path):
    _, path = _setup(monkeypatch, tmp_path)
    path.unlink()
    winner = {'mcs_login_id': 'winner', 'notify_target': 'local'}
    def secret_side_effect(*_):
        path.write_text(json.dumps(winner))
    monkeypatch.setattr(mcs_setup, '_init_store_secrets', secret_side_effect)
    assert mcs_setup.main(['init', '--yes', '--login-id', 'synthetic', '--notify-target', 'local']) == 1
    assert json.loads(path.read_text()) == winner


def test_init_does_not_archive_a_repaired_config(monkeypatch, tmp_path):
    _, path = _setup(monkeypatch, tmp_path)
    path.write_text('{broken')
    winner = {'mcs_login_id': 'winner', 'notify_target': 'local'}
    monkeypatch.setattr(mcs_setup, '_init_store_secrets', lambda *_: path.write_text(json.dumps(winner)) and None)
    assert mcs_setup.main(['init', '--yes', '--login-id', 'synthetic', '--notify-target', 'local']) == 1
    assert json.loads(path.read_text()) == winner
    assert not list(tmp_path.glob('c.json.corrupt-*'))


def test_init_shared_lock_rejects_without_rewriting(monkeypatch, tmp_path):
    cfg, path = _setup(monkeypatch, tmp_path)
    with config_edit._edit_lock(path):
        assert mcs_setup.main(['init', '--yes']) == 1
    assert json.loads(path.read_text()) == cfg


@pytest.mark.parametrize("refusal", ["recheck", "enroll", None])
def test_init_rechecks_then_enrolls_under_the_save_lock(monkeypatch, tmp_path, capsys, refusal):
    cfg, path = _setup(monkeypatch, tmp_path)
    path.unlink()
    steps = []

    def locked_step(name):
        with pytest.raises(config_edit.ConfigConflict, match="config_busy"), config_edit._edit_lock(path):
            pytest.fail("publication lock not held")
        steps.append(name)
        assert not path.exists()
        if refusal == name:
            raise mcs_tenant.TenantError("共有アカウントを確認できません。")

    def validate(root, before, after):
        assert str(root) == str(tmp_path) and before == {}
        assert after["mcs_login_id"] == cfg["mcs_login_id"]
        if not steps:
            steps.append("preflight")
        else:
            locked_step("recheck")

    def enroll(root, after):
        assert str(root) == str(tmp_path) and after["mcs_login_id"] == cfg["mcs_login_id"]
        locked_step("enroll")

    monkeypatch.setattr(mcs_tenant, "validate_change", validate)
    monkeypatch.setattr(tenant_enrollment, "enroll", enroll)
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *_: steps.append("secrets"))
    status = mcs_setup.main(["init", "--yes", "--login-id", cfg["mcs_login_id"], "--notify-target", "local"])
    assert steps == ["preflight", "secrets", "recheck"] + ([] if refusal == "recheck" else ["enroll"])
    if refusal is None:
        assert status == 0 and json.loads(path.read_text())["mcs_login_id"] == cfg["mcs_login_id"]
    else:
        assert status == 1 and not path.exists()
        output = capsys.readouterr().out
        assert "共有アカウントを確認できません" in output and "認証情報や辞書" in output
        assert "設定ファイルを保存しました" not in output


def test_init_detects_change_just_before_publication(monkeypatch, tmp_path):
    cfg, path = _setup(monkeypatch, tmp_path)
    original = safe_io.atomic_write
    winner = {**cfg, 'self_posts': True}
    def raced(name, writer, *args, **kwargs):
        def stage(stream):
            path.write_text(json.dumps(winner))
            writer(stream)
        return original(name, stage, *args, **kwargs)
    monkeypatch.setattr(safe_io, 'atomic_write', raced)
    assert mcs_setup.main(['init', '--yes']) == 1
    assert json.loads(path.read_text()) == winner


def _fail_publication_sync(monkeypatch, path, error):
    """Fail the directory sync for this file only. Other files share the directory."""
    operation = 'atomic_write' if path.exists() else 'publish_new_bytes'
    publish = getattr(safe_io, operation)

    def failed_sync(directory, **kwargs):
        assert Path(directory) == path.parent and path.is_file()
        raise error

    def publish_checked(target, *args, **kwargs):
        if Path(target) != path:
            return publish(target, *args, **kwargs)
        with monkeypatch.context() as scoped:
            scoped.setattr(safe_io, 'fsync_dir', failed_sync)
            return publish(target, *args, **kwargs)

    monkeypatch.setattr(safe_io, operation, publish_checked)


def test_init_reports_uncertain_result_after_rename(monkeypatch, tmp_path, capsys):
    _, path = _setup(monkeypatch, tmp_path)
    _fail_publication_sync(monkeypatch, path, OSError('synthetic'))
    assert mcs_setup.main(['init', '--yes', '--set', 'self_posts=true']) == 1
    assert json.loads(path.read_text())['self_posts'] is True
    assert '保存結果を確認できません' in capsys.readouterr().out


@pytest.mark.parametrize('existing', [True, False])
def test_init_interrupt_after_config_publication_reports_unknown(monkeypatch, tmp_path, capsys, existing):
    _, path = _setup(monkeypatch, tmp_path)
    if not existing:
        path.unlink()
    _fail_publication_sync(monkeypatch, path, KeyboardInterrupt())
    assert mcs_setup.main(['init', '--yes', '--login-id', 'synthetic', '--notify-target', 'local',
                           '--set', 'self_posts=true']) == 130
    assert json.loads(path.read_text())['self_posts'] is True
    assert existing or (path.parent / external_transfer.FILE_NAME).exists()
    out = capsys.readouterr().out
    assert 'config.jsonの保存結果を確認できません' in out
    assert '認証情報や辞書の準備が済んでいる場合があります' in out
    assert '今回の変更はconfig.jsonに保存していません' not in out


@pytest.mark.parametrize('marker', [tenant_record.PENDING, tenant_record.NAME])
def test_init_interrupt_during_enrollment_keeps_config_and_restricts_retry(monkeypatch, tmp_path, capsys, marker):
    cfg, path = _setup(monkeypatch, tmp_path)
    before = path.read_bytes()
    args = ['init', '--yes', '--set', 'self_posts=true']
    with monkeypatch.context() as scoped:
        _fail_publication_sync(scoped, tmp_path / marker, KeyboardInterrupt())
        assert mcs_setup.main([*args, '--register-device']) == 130
    out = capsys.readouterr().out
    assert '今回の変更は設定ファイルに保存していません' in out
    assert '認証情報や辞書の準備が済んでいる場合があります' in out
    assert '保存結果を確認できません' not in out and '設定ファイルを保存しました' not in out
    assert path.read_bytes() == before
    pending = tenant_record.read(tmp_path / tenant_record.PENDING)
    assert pending and tenant_record.read(tmp_path / tenant_record.NAME) == (
        pending if marker == tenant_record.NAME else None)
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.validate_config(tmp_path, cfg)
    assert mcs_setup.main([*args, '--login-id', 'other-synthetic']) == 1
    assert path.read_bytes() == before and tenant_record.read(tmp_path / tenant_record.PENDING) == pending
    assert mcs_setup.main(args) == 0
    assert mcs_tenant.tenant_id(tmp_path) == pending['tenant_id']
    assert json.loads(path.read_text())['self_posts'] is True


def test_init_interrupt_before_publication_reports_prior_side_effects(monkeypatch, tmp_path, capsys):
    cfg, path = _setup(monkeypatch, tmp_path)
    snapshot = mcs_setup._init_config_snapshot
    calls = []
    def interrupted():
        calls.append(True)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return snapshot()
    monkeypatch.setattr(mcs_setup, '_init_config_snapshot', interrupted)
    monkeypatch.setattr(setup_config_snapshot, '_init_config_snapshot', interrupted)
    assert mcs_setup.main(['init', '--yes']) == 130
    assert json.loads(path.read_text()) == cfg
    out = capsys.readouterr().out
    assert '今回の変更は設定ファイルに保存していません' in out
    assert '認証情報や辞書の準備が済んでいる場合があります' in out
    assert '保存結果を確認できません' not in out


def test_init_interrupt_after_dictionary_preparation_reports_partial_state(monkeypatch, tmp_path, capsys):
    cfg, path = _setup(monkeypatch, tmp_path)
    dictionary = tmp_path / 'synthetic-dictionary'
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard', lambda _: 1)
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard_optional_features', lambda *_a, **_k: None)
    monkeypatch.setattr(mcs_setup.setup_wizard, 'confirm_save', lambda *_a, **_k: True)
    def interrupted(*_a, **_k):
        dictionary.write_text('synthetic')
        raise KeyboardInterrupt
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard_drug_map', interrupted)
    monkeypatch.setattr(mcs_setup, '_init_store_secrets', lambda *_: pytest.fail('secret mutation'))
    assert mcs_setup.main(['init']) == 130
    assert json.loads(path.read_text()) == cfg and dictionary.read_text() == 'synthetic'
    assert '認証情報や辞書の準備が済んでいる場合があります' in capsys.readouterr().out


def test_init_env_fsync_failure_reports_unknown_after_keychain_save(monkeypatch, tmp_path, capsys):
    original_store = mcs_setup._init_store_secrets
    cfg, path = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(mcs_setup, '_init_store_secrets', original_store)
    monkeypatch.setenv('MCS_SETUP_PASSWORD', 'SYNTHETIC_PRIVATE_MARKER')
    saved = []
    monkeypatch.setattr(lifecycle_io, 'store_keychain', lambda *_a, **_k: saved.append(True) or True)
    def failed(*_a, **_k):
        raise OSError('synthetic fsync failure')
    monkeypatch.setattr(safe_io, 'fsync_dir', failed)
    assert mcs_setup.main(['init', '--yes']) == 1
    assert saved == [True] and json.loads(path.read_text()) == cfg
    assert (tmp_path / '.env').exists()
    out = capsys.readouterr().out
    assert '.env: 保存結果を確認できません' in out
    assert 'config.jsonは保存していません' in out and '認証情報や辞書' in out
    assert 'SYNTHETIC_PRIVATE_MARKER' not in out


def test_init_saves_environment_api_key_only_after_config(monkeypatch, tmp_path, capsys):
    # A key alone enables cloud sends for every patient, so a failed config
    # save (the old, unscoped config stays) must leave no key behind.
    original_store, original_save = mcs_setup._init_store_secrets, mcs_setup._init_save_config
    cfg, path = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(mcs_setup, '_init_store_secrets', original_store)
    monkeypatch.setenv('MCS_ANTHROPIC_API_KEY', 'synthetic-cloud-key')
    env = tmp_path / '.env'
    argv = ['init', '--yes', '--login-id', 'synthetic', '--notify-target', 'local']

    def conflict(*_a, **_k):
        assert not env.exists()
        raise config_edit.ConfigConflict('synthetic')
    monkeypatch.setattr(mcs_setup, '_init_save_config', conflict)
    assert mcs_setup.main(argv) == 1
    assert json.loads(path.read_text()) == cfg and not env.exists()

    seen = []
    def save(*args, **kwargs):
        seen.append(env.exists())
        return original_save(*args, **kwargs)
    monkeypatch.setattr(mcs_setup, '_init_save_config', save)
    assert mcs_setup.main(argv) == 0
    assert seen == [False] and 'MCS_ANTHROPIC_API_KEY=synthetic-cloud-key' in env.read_text()
    assert 'synthetic-cloud-key' not in capsys.readouterr().out


def test_broken_symlink_backup_keeps_the_target(monkeypatch, tmp_path):
    _, path = _setup(monkeypatch, tmp_path)
    path.unlink()
    target = tmp_path / 'original.json'
    target.write_text('synthetic')
    path.symlink_to(target)
    assert mcs_setup.main(['init', '--yes', '--login-id', 'synthetic', '--notify-target', 'local']) == 0
    (backup,) = tmp_path.glob('c.json.corrupt-*')
    assert backup.is_symlink() and target.read_text() == 'synthetic'
    assert json.loads(path.read_text())['notify_target'] == 'local'


@pytest.mark.parametrize('existing', [True, False])
def test_init_preview_knows_whether_this_save_writes_the_review(monkeypatch, tmp_path, existing):
    cfg, path = _setup(monkeypatch, tmp_path)
    if not existing:
        path.unlink()
    seen = []
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard', lambda current: current.update(cfg) or 1)
    monkeypatch.setattr(mcs_setup.setup_wizard, 'confirm_login_id', lambda login: not existing and login == cfg['mcs_login_id'])
    monkeypatch.setattr(mcs_setup.setup_wizard, 'wizard_optional_features', lambda *_a, **_k: None)
    monkeypatch.setattr(mcs_setup.setup_wizard, 'confirm_save',
                        lambda *_a, **k: seen.append(k['new_installation']) and False)
    assert mcs_setup.main(['init']) == 130
    assert seen == [not existing]


@pytest.mark.parametrize('kind', ['missing', 'broken', 'symlink', 'valid'])
def test_a_fresh_config_is_published_with_the_pending_review(monkeypatch, tmp_path, capsys, kind):
    import external_transfer
    import mcs_util
    _, path = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(mcs_util, 'HOME', str(tmp_path))
    if kind == 'missing':
        path.unlink()
    elif kind == 'broken':
        path.write_text('{broken')
    elif kind == 'symlink':
        path.unlink()
        path.symlink_to(tmp_path / 'absent.json')
    assert mcs_setup.main(['init', '--yes', '--login-id', 'synthetic', '--notify-target', 'local']) == 0
    record = tmp_path / external_transfer.FILE_NAME
    if kind == 'valid':
        # an existing readable config is an existing installation: no record is added
        assert not record.exists() and not mcs_tenant.registration_started(tmp_path)
        return
    assert mcs_tenant.binding_required(tmp_path)
    assert external_transfer.status(tmp_path)['state'] == 'pending'
    assert json.loads(path.read_text())['notify_target'] == 'local'
    out = capsys.readouterr().out
    assert '施設の確認を記録するまで送信しません' in out and '自動では' not in out
