"""A pending rollback uses only consent that is still authorized at replacement (#1306)."""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
import uuid

import pytest

import mcs_requests
import mcs_update
import mcs_util
import notify_spool
import restore_evidence
import run_command_modes
import update_launch
import update_restore
from mcs_update_testkit import _journal_kept, _rollback_journal
from ops_testkit import _load, _mk_schema, patch_lifecycle_lookup, patch_updater

DEV = "slack:T0SYNTH:U0DEV"


@pytest.fixture
def restore(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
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

    def approve(actor=DEV, **fields):
        req = {"version": 1, "cmd": "ops.restore_approve", "command_id": str(uuid.uuid4()), "actor": actor,
               "human_confirmed": True, "project_id": None, "reason": "synthetic",
               **{k: report[k] for k in ("report_id", "backup_sha256", "backup_schema")}, **fields}
        with closing(sqlite3.connect(live)) as db:
            db.row_factory = sqlite3.Row
            receipt = mcs_requests.apply_command(SimpleNamespace(db=db), req)
        assert receipt["outcome"] == "applied"
        return receipt

    return SimpleNamespace(approve=approve, developers=developers, report=report, live=live, backup=str(backup),
                           scan=lambda: restore_evidence.find_restore_consent(report, live_path=str(live)),
                           watchdog=watchdog.mcs_recovery_database)


@pytest.mark.parametrize("claim", [{}, {"origin": "terminal"}])
def test_removed_and_reregistered_developer_must_approve_again(restore, claim):
    receipt = restore.approve(**claim)
    assert receipt["origin"] == "developer" and restore.scan() == receipt["command_id"]
    # Even a registered chat cannot supply a terminal approval to the independent tool.
    assert restore.watchdog._consent_for(restore.report) is None
    restore.developers.clear()
    assert restore.scan() is None and restore.watchdog._consent_for(restore.report) is None
    restore.developers.append({"actor": DEV, "registered_at": receipt["processed_at"] + 1})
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
        monkeypatch.setattr(local_backup, "HOMECARE_DB", str(restore.live.parent / "missing.db"))
    else:
        receipt = restore.approve()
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
    assert restore.scan() == receipt["command_id"]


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


def test_a_legacy_consent_needs_a_new_command_before_either_tool_can_use_it(restore):
    old = restore.approve("synthetic operator", origin="terminal")
    del old["origin"]
    with closing(sqlite3.connect(restore.live)) as db, db:
        db.execute("UPDATE command_receipts SET receipt_json=? WHERE command_id=?",
                   (json.dumps(old), old["command_id"]))
    assert restore.scan() is None and restore.watchdog._consent_for(restore.report) is None
    new = restore.approve("synthetic operator", origin="terminal")
    assert new["command_id"] != old["command_id"]
    assert restore.scan() == restore.watchdog._consent_for(restore.report) == new["command_id"]


def test_removal_while_staging_prevents_the_swap(restore, monkeypatch):
    restore.approve()
    copy = update_restore.shutil.copyfileobj

    def remove_while_copying(src, dst):
        copy(src, dst)
        restore.developers.clear()

    monkeypatch.setattr(update_restore.shutil, "copyfileobj", remove_while_copying)
    with pytest.raises(update_restore.RestoreConsentPending):
        update_restore._restore_db(restore.backup)
    assert not restore.developers and restore_evidence.database_version(str(restore.live)) == 8
    assert notify_spool.restore_awaiting_consent(str(restore.live.parent))["report_id"] == restore.report["report_id"]
    _journal_kept(mcs_update)


@pytest.mark.parametrize("tool", ["update", "watchdog"])
def test_terminal_consent_and_post_swap_recovery_need_no_registration(restore, monkeypatch, tool):
    def unavailable():
        raise mcs_util.ProviderSettingsUnreadable("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(mcs_util, "load_config", unavailable)
        terminal = restore.approve("synthetic operator", origin="terminal")
    assert terminal["origin"] == "terminal"
    restore.approve()  # A more recent but unverifiable chat approval cannot mask the terminal.
    monkeypatch.setattr(mcs_util, "load_config_marked", unavailable)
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
