"""A pending rollback uses only consent that is still authorized at replacement (#1306)."""
from contextlib import closing
import hashlib
import json
import sqlite3
from types import SimpleNamespace
import uuid

import pytest

import mcs_requests
import mcs_update
import mcs_util
import notify_spool
import provider_settings
import restore_evidence
import run_command_modes
import update_launch
import update_restore
from mcs_update_testkit import _journal_kept, _rollback_journal
from ops_testkit import _load, _mk_schema, patch_lifecycle_lookup, patch_updater

DEV = "slack:T0SYNTH:U0DEV"


@pytest.fixture
def restore(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    live, backup = data / "ledger.db", data / "backup.db"
    _mk_schema(live, 8, messages=2)
    _mk_schema(backup, 7, messages=1)
    watchdog = _load()
    for key, value in (("DATA", data), ("LEDGER", live), ("STATE_PATH", data / "update_state.json")):
        patch_updater(monkeypatch, key, str(value))
        patch_lifecycle_lookup(monkeypatch, watchdog, key, str(value))
    report_path = str(data / "restore_report.json")
    patch_updater(monkeypatch, "RESTORE_REPORT_PATH", report_path)
    _rollback_journal(mcs_update, backup)
    report = restore_evidence.create_loss_report(live_path=str(live), backup_path=str(backup), report_path=report_path)
    developers = [{"actor": DEV, "registered_at": 1}]
    cfg = {"update": {"developers": developers}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: cfg)
    config = tmp_path / "config.json"

    def save():
        config.write_text(json.dumps(cfg))
        config.chmod(0o600)

    save()

    def request(actor=DEV, **fields):
        return {"version": 1, "cmd": "ops.restore_approve", "command_id": str(uuid.uuid4()), "actor": actor,
                "human_confirmed": True, "project_id": None, "reason": "synthetic",
                **{k: report[k] for k in ("report_id", "backup_sha256", "backup_schema")}, **fields}

    def approve(actor=DEV, **fields):
        req = request(actor, **fields)
        with closing(sqlite3.connect(live)) as db:
            db.row_factory = sqlite3.Row
            receipt = mcs_requests.apply_command(SimpleNamespace(db=db), req)
        assert receipt["outcome"] == "applied"
        return receipt

    return SimpleNamespace(request=request, approve=approve, developers=developers, report=report, live=live, backup=str(backup),
                           scan=lambda: restore_evidence.find_restore_consent(report, live_path=str(live)),
                           watchdog=watchdog.mcs_recovery_database, save=save, config=config, cfg=cfg)


@pytest.mark.parametrize("claim", [{}, {"origin": "terminal"}])
def test_removed_and_reregistered_developer_must_approve_again(restore, claim):
    receipt = restore.approve(**claim)
    assert receipt["origin"] == "developer" and restore.scan() == receipt["command_id"]
    assert restore.watchdog._consent_for(restore.report) == receipt["command_id"]
    restore.developers.clear()
    restore.save()
    assert restore.scan() is None and restore.watchdog._consent_for(restore.report) is None
    restore.developers.append({"actor": DEV, "registered_at": receipt["processed_at"] + 1})
    restore.save()
    assert restore.scan() is None and restore.watchdog._consent_for(restore.report) is None
    with pytest.raises(update_restore.RestoreConsentPending) as pending:
        update_restore._restore_db(restore.backup)
    assert not pending.value.unverified
    assert restore.watchdog._restore_db(restore.backup) == "restore_consent_pending:" + restore.report["report_id"]
    assert restore_evidence.database_version(str(restore.live)) == 8


@pytest.mark.parametrize("problem", ["settings", "providers", "staff"])
def test_unreadable_registration_keeps_the_receipt_and_the_hold(restore, monkeypatch, problem):
    def unreadable():
        if problem == "providers":
            raise mcs_util.ProviderSettingsUnreadable("synthetic")
        return mcs_util.UnreadableConfig()

    if problem == "staff":
        import local_backup
        actor = "tailscale:synthetic@example.invalid"
        restore.developers[:] = [{"actor": actor}]
        receipt = restore.approve(actor)
        restore.developers[0]["staff_id"] = 1
        restore.save()
        monkeypatch.setattr(local_backup, "HOMECARE_DB", str(restore.live.parent / "missing.db"))
    else:
        receipt = restore.approve()
        restore.config.write_text("{" if problem == "settings" else '{"provider_settings": {}}')
    with monkeypatch.context() as patch:
        if problem != "staff":
            patch.setattr(mcs_util, "load_config_marked", unreadable)
        with pytest.raises(update_restore.RestoreConsentPending) as pending:
            update_restore._restore_db(restore.backup)
        assert pending.value.unverified
        assert restore.watchdog._restore_db(restore.backup) == "restore_consent_pending:" + restore.report["report_id"]
        assert restore_evidence.database_version(str(restore.live)) == 8
        assert notify_spool.restore_awaiting_consent(str(restore.live.parent))["report_id"] == restore.report["report_id"]
    restore.developers[0].pop("staff_id", None)
    restore.save()
    assert restore.scan() == restore.watchdog._consent_for(restore.report) == receipt["command_id"]


@pytest.mark.parametrize("problem", ["settings", "providers"])
def test_unverified_chat_command_does_not_block_a_later_terminal_consent(restore, monkeypatch, problem):
    def unreadable():
        if problem == "providers":
            raise mcs_util.ProviderSettingsUnreadable("synthetic")
        return mcs_util.UnreadableConfig()

    data = restore.live.parent
    inbox = data / "cmd"
    inbox.mkdir(mode=0o700)
    notify_spool.mark_restored(str(data), backup_path=restore.backup, phase="awaiting_consent")
    chat = restore.request()
    terminal = restore.request("synthetic operator", origin="terminal")
    mcs_requests.enqueue(chat, str(inbox))
    mcs_requests.enqueue(terminal, str(inbox))
    spawned = []
    monkeypatch.setattr(update_launch, "spawn_detached", lambda **_kw: spawned.append(True))
    with closing(sqlite3.connect(restore.live)) as db:
        db.row_factory = sqlite3.Row
        ledger = SimpleNamespace(db=db)
        with monkeypatch.context() as patch:
            patch.setattr(mcs_util, "load_config_marked", unreadable)
            patch.setattr(mcs_util, "load_config", unreadable if problem == "providers" else lambda: {})
            result = {"errors": []}
            run_command_modes.command_drain.drain_commands(ledger, result, str(inbox))
            assert not db.in_transaction and result["errors"] == ["developer_unverified"]
            assert result["command_commands"] == 1 and spawned == [True]
            assert [mcs_requests.read_command(path) for path in inbox.glob("*.json")] == [chat]
            assert [r[0] for r in db.execute("SELECT command_id FROM command_receipts")] == [terminal["command_id"]]
            assert restore.scan() == terminal["command_id"]
        # The earlier approval has no receipt. Recheck it against the current registration.
        restore.developers.clear()
        result = {"errors": []}
        run_command_modes.command_drain.drain_commands(ledger, result, str(inbox))
        assert result["errors"] == ["cmd_invalid: developer_not_registered"]
        assert not list(inbox.glob("*.json")) and spawned == [True]
        assert restore.scan() == terminal["command_id"]


def test_the_consent_tick_does_not_respawn_on_unverified_consent(restore, monkeypatch):
    restore.approve()
    data = restore.live.parent
    notify_spool.mark_restored(str(data), backup_path=restore.backup, phase="awaiting_consent")
    monkeypatch.setattr(run_command_modes, "HOME", str(data.parent))
    monkeypatch.setattr(run_command_modes, "DB", str(restore.live))
    monkeypatch.setattr(run_command_modes.command_drain, "drain_commands", lambda *_a, **_k: None)
    spawned = []
    monkeypatch.setattr(update_launch, "spawn_detached", lambda **_kw: spawned.append(True))
    with monkeypatch.context() as patch:
        patch.setattr(mcs_util, "load_config_marked", mcs_util.UnreadableConfig)
        assert run_command_modes._drain_consent(None, None, False)["errors"] == ["developer_unverified"]
    assert not spawned
    assert run_command_modes._drain_consent(None, None, False)["errors"] == [] and spawned == [True]


@pytest.mark.parametrize("actor", ["synthetic operator", DEV, "discord:42", "lineworks:tenant:person",
                                  "tailscale:synthetic@example.invalid"])
def test_legacy_consent_uses_the_actor_prefix_only_for_stored_receipts(restore, actor):
    terminal = actor == "synthetic operator"
    restore.developers[:] = [] if terminal else [{"actor": actor}]
    restore.save()
    old = restore.approve(actor, **({"origin": "terminal"} if terminal else {}))
    del old["origin"]
    with closing(sqlite3.connect(restore.live)) as db, db:
        db.execute("UPDATE command_receipts SET receipt_json=? WHERE command_id=?",
                   (json.dumps(old), old["command_id"]))
    assert restore.scan() == restore.watchdog._consent_for(restore.report) == old["command_id"]
    restore.developers.clear()
    restore.save()
    if terminal:
        assert restore.watchdog._restore_db(restore.backup) == "restore_reconcile_pending"
        assert restore_evidence.database_version(str(restore.live)) == 7
    else:
        assert restore.scan() is None and restore.watchdog._consent_for(restore.report) is None


@pytest.mark.parametrize("version", [2, 3])
def test_independent_restore_uses_only_the_verified_registry(restore, version):
    data = restore.live.parent
    providers = {"anthropic": {}, "openai": {}, "jev": {}}
    raw = provider_settings._json_bytes
    hashes = {name: hashlib.sha256(raw(values)).hexdigest() for name, values in providers.items()}
    if version == 2:
        directory = data / "provider_settings"
        directory.mkdir(mode=0o700)
        for name, values in providers.items():
            path = directory / (name + ".json")
            path.write_bytes(raw(values))
            path.chmod(0o600)
    else:
        restore.config.write_bytes(raw({**restore.cfg, "provider_settings": providers}))
    authority = data / ".provider-settings-authority.json"
    authority.write_bytes(raw({"version": version, "state": "committed", "files": hashes,
                               "common_policy_sha256": provider_settings.common_policy_digest(restore.cfg)}))
    authority.chmod(0o600)
    receipt = restore.approve()
    assert restore.watchdog._consent_for(restore.report) == receipt["command_id"]
    original = restore.config.read_bytes()
    # The actor still matches, but the common policy no longer matches the committed digest.
    restore.config.write_bytes(raw({**json.loads(original), "runtime_mode": "standalone"}))
    assert restore.watchdog._restore_db(restore.backup) == "restore_consent_pending:" + restore.report["report_id"]
    assert restore_evidence.database_version(str(restore.live)) == 8
    restore.config.write_bytes(original)
    assert restore.watchdog._restore_db(restore.backup) == "restore_reconcile_pending"
    assert restore_evidence.database_version(str(restore.live)) == 7


@pytest.mark.parametrize("bad", [
    {"actor": DEV}, {"actor": "discord:synthetic"}, {"actor": "discord:2", "staff_id": 1},
    {"actor": "tailscale:synthetic", "staff_id": True}, {"actor": "discord:2", "unknown": True},
    {"actor": "discord:2", "registered_at": -1}, {"actor": "discord:2", "registered_at": True},
])
def test_a_malformed_registration_list_holds_even_a_matching_receipt(restore, bad):
    restore.approve()
    restore.developers.append(bad)
    restore.save()
    assert restore.scan() is None and restore.watchdog._consent_for(restore.report) is None


def test_an_independent_restore_never_guesses_a_staff_binding(restore, monkeypatch):
    import homecare_staff_login
    actor = "tailscale:synthetic@example.invalid"
    restore.developers[:] = [{"actor": actor}]
    receipt = restore.approve(actor)
    restore.developers[0]["staff_id"] = 1
    restore.save()
    monkeypatch.setattr(homecare_staff_login, "_read_login", lambda _staff, _path=None: actor.partition(":")[2])
    assert restore.scan() == receipt["command_id"]
    assert restore.watchdog._consent_for(restore.report) is None


@pytest.mark.parametrize("tool", ["update", "watchdog"])
def test_removal_while_staging_prevents_the_swap(restore, monkeypatch, tool):
    restore.approve()
    copy = update_restore.shutil.copyfileobj

    def remove_while_copying(src, dst):
        copy(src, dst)
        restore.developers.clear()
        restore.save()

    monkeypatch.setattr(update_restore.shutil, "copyfileobj", remove_while_copying)
    if tool == "update":
        with pytest.raises(update_restore.RestoreConsentPending):
            update_restore._restore_db(restore.backup)
    else:
        assert restore.watchdog._restore_db(restore.backup) == "restore_consent_pending:" + restore.report["report_id"]
    assert not restore.developers and restore_evidence.database_version(str(restore.live)) == 8
    assert notify_spool.restore_awaiting_consent(str(restore.live.parent))["report_id"] == restore.report["report_id"]
    _journal_kept(mcs_update)


@pytest.mark.parametrize("tool", ["update", "watchdog"])
def test_terminal_consent_and_post_swap_recovery_need_no_registration(restore, monkeypatch, tool):
    def unavailable():
        raise mcs_util.ProviderSettingsUnreadable("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(mcs_util, "load_config", unavailable)
        patch.setattr(mcs_util, "load_config_marked", unavailable)
        terminal = restore.approve("synthetic operator", origin="terminal")
    assert terminal["origin"] == "terminal"
    restore.approve()  # A more recent but unverifiable chat approval cannot mask the terminal.
    monkeypatch.setattr(mcs_util, "load_config_marked", unavailable)
    restore.config.write_text("{")
    assert restore.scan() == restore.watchdog._consent_for(restore.report) == terminal["command_id"]
    if tool == "update":
        with pytest.raises(update_restore.UpdateError, match="restore_reconcile_schema_blocked"):
            update_restore._restore_db(restore.backup)
    else:
        assert restore.watchdog._restore_db(restore.backup) == "restore_reconcile_pending"
    assert restore_evidence.database_version(str(restore.live)) == 7
    assert json.loads((restore.live.parent / "restore_pending.json").read_text())["phase"] == "restored"
    restore.developers.clear()

    def unexpected(*_a, **_kw):
        pytest.fail("the restored DB need not contain the original consent")

    monkeypatch.setattr(restore_evidence, "find_restore_consent", unexpected)
    monkeypatch.setattr(restore.watchdog, "_consent_for", unexpected)
    if tool == "update":
        reconciled = []
        monkeypatch.setattr(update_restore, "_reconcile_restored", lambda: reconciled.append(True))
        update_restore._restore_db(restore.backup)
        assert reconciled == [True]
    else:
        monkeypatch.setattr(restore.watchdog, "_restored_writer_compatible", lambda: True)
        assert restore.watchdog._restore_db(restore.backup) is None
