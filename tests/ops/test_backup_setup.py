"""Fully synthetic interactive setup tests for the encrypted-backup owner contract."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import backup_evidence
import backup_setup
from backup_config import validate_backup_config


def _private(path: Path) -> Path:
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _answers(tmp_path, *, destination=None, snapshot_dir=None):
    destination = destination or _private(tmp_path / "external")
    scratch = _private(tmp_path / "scratch")
    state = _private(tmp_path / "state")
    policy = tmp_path / "state" / "policy.json"
    snapshot_dir = snapshot_dir or _private(tmp_path / "snapshots")
    values = iter([
        "1", str(destination), str(scratch), str(policy), "synthetic-policy",
        "はい", "はい", "3", "manual", "3600", "1048576", "1", str(snapshot_dir),
        "15 3 * * *", "7200", "86400",
    ])
    return values, policy, destination, scratch, state


def test_collect_and_write_policy_uses_existing_contract_with_synthetic_directories(tmp_path):
    values, policy_path, destination, scratch, _ = _answers(tmp_path)
    plan = backup_setup.collect_backup_plan(prompt=lambda _label: next(values), printout=lambda *_args: None)
    assert validate_backup_config(plan.config) is None
    policy = backup_setup.write_backup_policy(plan)
    loaded, scheduled = backup_evidence.load_policy(policy_path, require_scheduled=True)
    assert scheduled is True
    assert loaded == policy
    assert os.stat(policy_path).st_mode & 0o777 == 0o600
    assert policy.destination == str(destination)
    assert policy.destination_device == destination.stat().st_dev
    assert policy.destination_inode == destination.stat().st_ino
    assert policy.scratch_dir == str(scratch)
    assert policy.deletion == "manual"
    assert "periodic_drill" not in json.loads(policy_path.read_text())


def test_first_run_custody_question_is_a_responsibility_not_a_completed_copy(tmp_path):
    values, *_ = _answers(tmp_path)
    labels = []
    backup_setup.collect_backup_plan(prompt=lambda label: labels.append(label) or next(values),
                                     printout=lambda *_args: None)
    custody = next(label for label in labels if "回復責任" in label)
    assert "保管方法" in custody and "控えた" not in custody


def _cloud_values():
    return [
        "https://s3.ap-northeast-1.amazonaws.com", "synthetic-backup-bucket",
        "ap-northeast-1", "jp", "path",
        "SYNTHETIC_WRITE_ACCESS_KEY", "SYNTHETIC_WRITE_SECRET_KEY",
        "SYNTHETIC_READ_ACCESS_KEY", "SYNTHETIC_READ_SECRET_KEY",
        "10", "はい", "3024000",
    ]


def test_cloud_destination_adds_policy_metadata_without_credential_values(tmp_path):
    values, policy_path, *_ = _answers(tmp_path)
    values = list(values)
    values[0] = "2"
    values.extend(_cloud_values())
    printed = []
    answers = iter(values)
    plan = backup_setup.collect_backup_plan(prompt=lambda _label: next(answers), printout=printed.append)
    policy = backup_setup.write_backup_policy(plan)
    assert policy.cloud is not None
    assert policy.cloud.endpoint == "https://s3.ap-northeast-1.amazonaws.com"
    assert policy.cloud.write_access_key_env == "SYNTHETIC_WRITE_ACCESS_KEY"
    document = json.loads(policy_path.read_text())
    assert document["cloud"]["require_object_lock"] is True
    assert "SECRET_VALUE" not in policy_path.read_text()
    assert any("認証情報の値はsetupに入力せず" in line for line in printed)


def test_cloud_endpoint_and_credential_names_are_owner_validated(tmp_path):
    values, policy_path, *_ = _answers(tmp_path)
    values = list(values)
    values[0] = "2"
    cloud = _cloud_values()
    cloud[0] = "http://cloud.example"
    values.extend(cloud)
    answers = iter(values)
    with pytest.raises(backup_setup.BackupSetupError, match="HTTPS"):
        backup_setup.collect_backup_plan(prompt=lambda _label: next(answers), printout=lambda *_args: None)
    assert not policy_path.exists()

    values, policy_path, *_ = _answers(tmp_path)
    values = list(values)
    values[0] = "2"
    cloud = _cloud_values()
    cloud[7] = cloud[5]
    values.extend(cloud)
    answers = iter(values)
    with pytest.raises(backup_setup.BackupSetupError, match="4つの変数名"):
        backup_setup.collect_backup_plan(prompt=lambda _label: next(answers), printout=lambda *_args: None)
    assert not policy_path.exists()


def test_wrong_permissions_symlink_and_pin_mismatch_do_not_save_policy(tmp_path):
    bad_destination = _private(tmp_path / "external")
    bad_destination.chmod(0o755)
    values, policy_path, *_ = _answers(tmp_path, destination=bad_destination)
    with pytest.raises(backup_setup.BackupSetupError, match="権限0700"):
        backup_setup.collect_backup_plan(prompt=lambda _label: next(values), printout=lambda *_args: None)
    assert not policy_path.exists()

    real = _private(tmp_path / "real-external")
    link = tmp_path / "linked-external"
    link.symlink_to(real, target_is_directory=True)
    values, policy_path, *_ = _answers(tmp_path, destination=Path(link))
    with pytest.raises(backup_setup.BackupSetupError, match="symlink"):
        backup_setup.collect_backup_plan(prompt=lambda _label: next(values), printout=lambda *_args: None)
    assert not policy_path.exists()

    values, policy_path, *_ = _answers(tmp_path, destination=_private(tmp_path / "good-external"))
    plan = backup_setup.collect_backup_plan(prompt=lambda _label: next(values), printout=lambda *_args: None)
    broken = backup_setup.BackupSetupPlan(
        plan.policy_path, {**plan.policy_document, "destination_inode": plan.policy_document["destination_inode"] + 1},
        plan.config)
    with pytest.raises(backup_setup.BackupSetupError, match="device/inode"):
        backup_setup.write_backup_policy(broken)
    assert not Path(plan.policy_path).exists()


def test_retention_and_deletion_require_explicit_owner_values(tmp_path):
    values, *_ = _answers(tmp_path)
    prompts = iter(values)

    def prompt(label):
        value = next(prompts)
        if "max_snapshots" in label:
            return ""
        return value

    with pytest.raises(backup_setup.BackupSetupAbort):
        backup_setup.collect_backup_plan(prompt=prompt, printout=lambda *_args: None)

    values, *_ = _answers(tmp_path)
    prompts = iter(values)

    def prompt_deletion(label):
        value = next(prompts)
        if "deletion" in label:
            return "automatic"
        return value

    with pytest.raises(backup_setup.BackupSetupError, match="manual"):
        backup_setup.collect_backup_plan(prompt=prompt_deletion, printout=lambda *_args: None)


@pytest.fixture
def backup_cli(tmp_path, monkeypatch):
    import builtins

    import cloud_policy
    import mcs_setup
    import setup_config_snapshot

    tmp_path.chmod(0o700)
    config_path = tmp_path / "config.json"
    original = {"mcs_login_id": "synthetic", "mcs_account_user_id": 77, "notify_target": "local"}
    config_path.write_text(json.dumps(original))
    config_path.chmod(0o600)
    monkeypatch.setattr(mcs_setup, "CONF_PATH", str(config_path))
    monkeypatch.setattr(setup_config_snapshot, "CONF_PATH", str(config_path))
    monkeypatch.setattr(mcs_setup.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cloud_policy, "provider_key", lambda name, root=None: None)
    values, policy_path, *_ = _answers(tmp_path)
    values = iter(list(values) + ["no"])
    monkeypatch.setattr(builtins, "input", lambda _label: next(values))
    return config_path, policy_path


def test_cmd_backup_saves_policy_and_existing_config_without_keygen(backup_cli, capsys):
    import mcs_setup

    config_path, policy_path = backup_cli
    assert mcs_setup.cmd_backup(SimpleNamespace()) == 0
    saved = json.loads(config_path.read_text())
    assert saved["backup"]["enabled"] is True
    assert saved["backup"]["policy"] == str(policy_path)
    assert saved["backup"]["schedule"] == "15 3 * * *"
    assert saved["mcs_login_id"] == "synthetic"
    assert policy_path.exists()
    assert "暗号化外部バックアップのpolicyとconfig.json.backupを保存しました" in capsys.readouterr().out


@pytest.mark.parametrize("single", [False, True], ids=["v2", "v3"])
def test_cmd_backup_records_settings_and_preserves_provider_limits(backup_cli, single):
    import config_edit
    import mcs_setup
    import provider_settings

    config_path, policy_path = backup_cli
    root = config_path.parent
    (root / "data").mkdir(mode=0o700)
    common = {**json.loads(config_path.read_text()), "cloud_llm": {"mode": "off", "provider": "openai"},
              "semantic": {"mode": "off"}}
    providers = {
        "openai": {"budget": {"daily_cost_limit_usd": 0, "monthly_cost_limit_usd": 3}},
        "anthropic": {"budget": {"daily_cost_limit_usd": 1, "monthly_cost_limit_usd": 2}},
        "jev": {"daily_request_budget": 0, "until": None},
    }
    with config_edit._edit_lock(config_path) as fd:
        initial = provider_settings.read(root)
        state = provider_settings.commit_locked(
            root, initial["snapshot"], common, providers, selected_provider="openai",
            model_owners={}, lock_fd=fd, origin="cloud_llm_budget")
        if single:
            provider_settings.consolidate_locked(root, state["snapshot"], selected_provider="openai",
                                                 model_owners={}, lock_fd=fd)
    before = provider_settings.change_records(root, 10)
    assert len(before["records"]) == (2 if single else 1)

    assert mcs_setup.cmd_backup(SimpleNamespace()) == 0
    saved = provider_settings.read(root)
    assert (saved.get("layout") == "single") is single
    assert saved["providers"] == providers
    assert saved["common"]["backup"]["policy"] == str(policy_path) and policy_path.exists()
    assert saved["common"] == {**common, "backup": saved["common"]["backup"]}
    history = provider_settings.change_records(root, 10)
    record, *previous = history["records"]
    assert previous == before["records"] and history["rejected_records"] == 0
    assert record["version"] == 1 and str(policy_path) not in json.dumps(record)
    assert record["origin"] == "settings" and record["command_id"] is None
    assert record["changed"] == [] and record["limits"]["before"] == record["limits"]["after"]
    assert record["authority"] == {"before": before["current"], "after": history["current"]}


@pytest.mark.parametrize("failure,started,expected", [
    ("conflict", False, "競合したため、今回の設定変更は保存していません"),
    ("conflict", True, "競合したため、今回の設定変更は保存していません"),
    ("io", False, "設定の書き込み前に処理が止まりました"),
    ("io", True, "設定の保存結果を確認できません"),
])
def test_cmd_backup_config_failure_reports_both_files(backup_cli, monkeypatch, capsys, failure, started, expected):
    import config_edit
    import mcs_setup

    config_path, policy_path = backup_cli
    original = config_path.read_bytes()
    save = mcs_setup._init_save_config

    def fail_save(candidate, initial, args, *, origin):
        assert policy_path.exists()
        if failure == "conflict":
            args._config_publication_started = started
            raise config_edit.ConfigConflict("synthetic-conflict")
        if started:
            save(candidate, initial, args, origin=origin)
        raise OSError("synthetic-io")

    monkeypatch.setattr(mcs_setup, "_init_save_config", fail_save)
    monkeypatch.setattr(backup_setup, "offer_keygen", lambda _: pytest.fail("unexpected follow-up"))
    assert mcs_setup.cmd_backup(SimpleNamespace()) == 1
    out = capsys.readouterr().out
    assert "policy JSONを作成しました" in out and expected in out
    assert "再実行前に、config.json の backup 欄と作成した policy JSON を確認してください" in out
    assert "保存しました" not in out and "synthetic-" not in out and str(policy_path) not in out
    assert policy_path.exists()
    if failure == "io" and started:
        assert json.loads(config_path.read_text())["backup"]["policy"] == str(policy_path)
        assert "保存していません" not in out
    else:
        assert config_path.read_bytes() == original


@pytest.mark.parametrize("readback", [False, True], ids=["input", "policy-readback"])
def test_cmd_backup_does_not_claim_an_unconfirmed_policy(backup_cli, monkeypatch, capsys, readback):
    import mcs_setup

    config_path, policy_path = backup_cli
    original = config_path.read_bytes()

    def fail_io(*args, **kwargs):
        raise OSError("synthetic-io")

    if readback:
        monkeypatch.setattr(backup_evidence, "load_policy", fail_io)
    else:
        monkeypatch.setattr(backup_setup, "collect_backup_plan", fail_io)
    assert mcs_setup.cmd_backup(SimpleNamespace()) == 1
    out = capsys.readouterr().out
    assert ("保存・再検証できませんでした" if readback else "保存に失敗しました") in out
    assert "policy JSONを作成しました" not in out and "backup 欄" not in out
    assert config_path.read_bytes() == original and policy_path.exists() is readback


def test_cmd_backup_followup_failure_preserves_save_result(backup_cli, monkeypatch, capsys):
    import mcs_setup

    config_path, policy_path = backup_cli

    def fail_followup(policy):
        raise backup_setup.BackupSetupAbort("合成の中止")

    monkeypatch.setattr(backup_setup, "offer_keygen", fail_followup)
    assert mcs_setup.cmd_backup(SimpleNamespace()) == 1
    out = capsys.readouterr().out
    assert "保存しました" in out and "合成の中止" in out and "backup 欄" not in out
    assert json.loads(config_path.read_text())["backup"]["policy"] == str(policy_path)


def test_keygen_offer_uses_existing_keygen_only_after_private_state_check(tmp_path):
    values, _, _, scratch, state = _answers(tmp_path)
    plan = backup_setup.collect_backup_plan(prompt=lambda _label: next(values), printout=lambda *_args: None)
    policy = backup_setup.write_backup_policy(plan)
    prompts = iter(["はい", str(state), "合成のescrow確認"])
    printed = []
    calls = []

    def keygen(state_dir, *, show_escrow, confirm_human, reason):
        calls.append((state_dir, show_escrow, confirm_human, reason))
        return {"escrow_key_hex": "a" * 64}

    assert backup_setup.offer_keygen(policy, prompt=lambda _label: next(prompts), printout=printed.append, keygen=keygen) is True
    assert calls == [(str(state), True, True, "合成のescrow確認")]
    assert "a" * 64 in printed
    assert any("escrow訓練" in line for line in printed)
    assert str(scratch) != str(state)


def test_fixed_snapshot_remains_available_for_same_day_pair_layout(tmp_path):
    values, policy_path, *_ = _answers(tmp_path)
    values = list(values)
    fixed_source = str(tmp_path / "backups" / "ledger-20261207.db")
    values[11] = "2"
    values[12] = fixed_source
    answers = iter(values)
    plan = backup_setup.collect_backup_plan(prompt=lambda _label: next(answers),
                                            printout=lambda *_args: None)
    assert plan.config["snapshot"] == fixed_source
    assert "snapshot_dir" not in plan.config
    assert not policy_path.exists()


def _collect_cloud(tmp_path, mutate):
    values, policy_path, *_ = _answers(tmp_path)
    values = list(values)
    values[0] = "2"
    cloud = _cloud_values()
    mutate(cloud)
    values.extend(cloud)
    answers = iter(values)
    labels = []

    def prompt(label):
        labels.append(label)
        return next(answers)

    return policy_path, prompt, labels


@pytest.mark.parametrize("index,value,message", [
    (0, "https://cloud.example/path", "HTTPS"),
    (0, "https://cloud.example?x=1", "HTTPS"),
    (0, "https://user:pw@cloud.example", "HTTPS"),
    (3, "us", "jp"),
    (4, "bucket", "path"),
    (9, "31", "1〜30"),
])
def test_cloud_endpoint_jurisdiction_style_and_timeout_are_rejected(tmp_path, index, value, message):
    def mutate(cloud):
        cloud[index] = value

    policy_path, prompt, _ = _collect_cloud(tmp_path, mutate)
    with pytest.raises(backup_setup.BackupSetupError, match=message):
        backup_setup.collect_backup_plan(prompt=prompt, printout=lambda *_args: None)
    assert not policy_path.exists()


@pytest.mark.parametrize("secret", ["AKIAIOSFODNN7EXAMPLE", "ASIAIOSFODNN7EXAMPLE", "NOUNDERSCOREHERE"])
def test_credential_value_shaped_names_are_rejected_without_echo(tmp_path, secret):
    def mutate(cloud):
        cloud[5] = secret

    policy_path, prompt, _ = _collect_cloud(tmp_path, mutate)
    with pytest.raises(backup_setup.BackupSetupError, match="名前") as raised:
        backup_setup.collect_backup_plan(prompt=prompt, printout=lambda *_args: None)
    assert secret not in str(raised.value)
    assert not policy_path.exists()


def test_cloud_field_errors_are_reported_at_collection_and_not_as_pin_errors(tmp_path):
    def mutate(cloud):
        cloud[1] = "Bad_Bucket"

    policy_path, prompt, _ = _collect_cloud(tmp_path, mutate)
    with pytest.raises(backup_setup.BackupSetupError, match="クラウドの項目") as raised:
        backup_setup.collect_backup_plan(prompt=prompt, printout=lambda *_args: None)
    assert "device/inode" not in str(raised.value)
    assert not policy_path.exists()


def test_object_lock_prompt_states_the_requirement_and_policy_is_private(tmp_path):
    policy_path, prompt, labels = _collect_cloud(tmp_path, lambda cloud: None)
    plan = backup_setup.collect_backup_plan(prompt=prompt, printout=lambda *_args: None)
    lock = next(label for label in labels if "Object Lock" in label and "必須" in label)
    assert "必須にしますか" not in lock
    backup_setup.write_backup_policy(plan)
    assert os.stat(policy_path).st_mode & 0o777 == 0o600
