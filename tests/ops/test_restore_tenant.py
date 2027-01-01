"""Synthetic adoption and rollback checks with no real installation or service."""
from contextlib import closing
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

import mcs_restore
import mcs_tenant
import tenant_enrollment
import mcs_update
import mcs_util
import safe_io
import tenant_database
import tenant_record
import update_homecare
import update_restore
from ops_testkit import _load, _mk_schema, patch_lifecycle_lookup
from test_backup_restore_consent import approved, held, restored as restored, resumed
from test_restore_staging_ownership import World, _rows, _sha


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "synthetic-installation"
    root.mkdir(mode=0o700)
    tenant_enrollment.enroll(root, {"mcs_login_id": "synthetic", "mcs_account_user_id": 123})
    return root


@pytest.mark.parametrize("already_resumed", [False, True])
def test_adoption_cannot_reuse_a_legacy_receipt_on_a_bound_installation(
        restored, installation, monkeypatch, already_resumed):
    monkeypatch.setattr(mcs_util, "HOME", str(restored.parent))
    receipt = approved(restored)
    if already_resumed:
        resumed(restored, receipt)
    digest = _sha(restored / "ledger.db")
    monkeypatch.setattr(mcs_util, "HOME", str(installation))
    with pytest.raises(mcs_restore.RestoreConsentError, match="^restore_tenant_unverified$"):
        resumed(restored, receipt)
    held(restored)
    assert _sha(restored / "ledger.db") == digest


def test_an_unbound_cli_respects_the_destination_record(restored, installation, monkeypatch):
    monkeypatch.setattr(mcs_util, "HOME", str(restored.parent))
    destination = restored.rename(installation / "data")
    with pytest.raises(mcs_restore.RestoreConsentError, match="^restore_tenant_unverified$"):
        mcs_restore.plan(str(destination), source_sha256="a" * 64)
    held(destination)


@pytest.mark.parametrize("point", ["slot", "directory", "ledger", "record", "installed"])
def test_interrupted_enrollment_on_an_adopted_backup_only_unblocks_enrollment(
        restored, tmp_path, monkeypatch, point):
    import notify_spool
    import writer_lock

    root = restored.parent
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    monkeypatch.setattr(tenant_record, "device_directory", lambda _: tmp_path / "slot")
    cfg = {"mcs_login_id": "synthetic-id", "mcs_account_user_id": 4932}
    resumed(restored, approved(restored))
    with closing(sqlite3.connect(restored / "ledger.db")) as db, db:
        db.execute("INSERT INTO artifacts(kind,content,created_at) VALUES('self_profile_v1',?,1)",
                   (json.dumps({"sender_id": 4932, "sender_id_source": "users/self"}),))
    check, save = tenant_record.check_device, tenant_record.save
    slot = tmp_path / "slot" / "installation"
    publish = safe_io.publish_new_bytes

    def interrupt_slot(directory, record, *, reserve=False):
        if reserve:
            raise OSError
        return check(directory, record)

    def interrupt_after_mkdir(path, raw):
        if path == slot:
            raise OSError
        publish(path, raw)

    def interrupt_record(path, record, *, new):
        if path.name != tenant_record.NAME or point == "installed":
            save(path, record, new=new)
        if path.name == tenant_record.NAME:
            raise OSError

    with monkeypatch.context() as fault:
        if point == "slot":
            fault.setattr(tenant_record, "check_device", interrupt_slot)
        elif point == "directory":
            fault.setattr(safe_io, "publish_new_bytes", interrupt_after_mkdir)
        elif point == "ledger":
            fault.setattr(tenant_database, "bind", lambda *_: (_ for _ in ()).throw(sqlite3.OperationalError()))
        else:
            fault.setattr(tenant_record, "save", interrupt_record)
        with pytest.raises(mcs_tenant.TenantError):
            tenant_enrollment.enroll(root, cfg)
    pending = tenant_record.read(root / tenant_record.PENDING)
    assert pending
    assert tenant_record.read(root / tenant_record.NAME) == (pending if point == "installed" else None)
    held(restored)
    assert writer_lock.writer_blocked(root=root)
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(root, {**cfg, "mcs_login_id": "some-other-login"})
    if point == "directory":
        assert slot.parent.is_dir() and not slot.exists()
        with pytest.raises(mcs_tenant.TenantError):
            tenant_record.check_device(root, None)
        slot.parent.chmod(0o755)
        with pytest.raises(mcs_tenant.TenantError):
            mcs_tenant.preflight(root, cfg, cfg)
        slot.parent.chmod(0o700)
        slot.symlink_to(tmp_path / "missing-device")
        with pytest.raises(mcs_tenant.TenantError):
            mcs_tenant.preflight(root, cfg, cfg)
        assert slot.is_symlink()
        slot.unlink()
        held(restored)
    if point == "installed":
        with closing(sqlite3.connect(restored / "ledger.db")) as db:
            with db:
                db.execute("DELETE FROM artifacts WHERE kind='tenant_binding_v1'")
            with pytest.raises(mcs_tenant.TenantError):
                tenant_enrollment.enroll(root, cfg)
            assert tenant_record.read(root / tenant_record.PENDING) == pending
            with db:
                tenant_database.bind(db, "ledger", pending["tenant_id"], "pharmacy")
    for marker in (mcs_restore.BLOCKED, writer_lock.UPDATE_MARKER_NAME):
        (restored / marker).touch()
        with pytest.raises(mcs_tenant.TenantError):
            mcs_tenant.preflight(root, cfg, cfg)
        with pytest.raises(mcs_tenant.TenantError):
            tenant_enrollment.enroll(root, cfg)
        assert tenant_record.read(root / tenant_record.PENDING) == pending
        (restored / marker).unlink()
    mcs_tenant.preflight(root, cfg, cfg)
    held(restored)
    tenant_enrollment.enroll(root, cfg)
    assert mcs_tenant.tenant_id(root) == pending["tenant_id"] == slot.read_text()
    assert mcs_restore.writers_resumed(str(restored))
    assert not writer_lock.writer_blocked(root=root)
    assert notify_spool.restore_pending(str(restored)) is not None


@pytest.mark.parametrize("tool", ["update", "recover"])
def test_same_schema_retry_never_releases_a_hold_for_an_unmarked_copy(installation, monkeypatch, tool):
    module = mcs_update if tool == "update" else _load()
    data = installation / "data"
    data.mkdir(mode=0o700)
    live, copy = data / "ledger.db", installation / "previous.db"
    _mk_schema(str(live), 7)
    _mk_schema(str(copy), 7)
    with closing(sqlite3.connect(live)) as db:
        tenant_database.bind(db, "ledger", mcs_tenant.tenant_id(installation), "pharmacy")
    with closing(sqlite3.connect(copy)) as db:
        assert tenant_database.read(db, "ledger") is None
    for name, value in (("DATA", data), ("LEDGER", live)):
        patch_lifecycle_lookup(monkeypatch, module, name, str(value))
    marker = data / "restore_pending.json"
    marker.write_text(json.dumps({"v": 1, "by": "mcs_update", "phase": "awaiting_consent",
                                  "backup_path": str(copy), "at": 1}))
    before = marker.read_bytes()
    if tool == "update":
        proposal = {"schema_bump": True, "backup_path": str(copy)}
        assert module._rollback_backup_error(proposal) == "restore_tenant_unverified"
        with pytest.raises(mcs_update.UpdateError, match="^restore_tenant_unverified$"):
            module._restore_db(str(copy))
    else:
        assert module._restore_db(str(copy)) == "restore_tenant_unverified"
    assert marker.read_bytes() == before


def test_automatic_rollback_cannot_skip_an_unverified_homecare_tenant(monkeypatch):
    refusal = "restore_tenant_unverified: rollback_blocked_homecare_schema"
    monkeypatch.setattr(update_homecare, "plan_restore", lambda entry: {"needed": True, "error": refusal})
    checked = []
    monkeypatch.setattr(update_restore, "put_back_homecare", lambda: checked.append(True))
    with pytest.raises(mcs_update.UpdateError, match="^restore_tenant_unverified:"):
        update_restore._restore_homecare({}, required=False)
    assert checked == [True]


def _mark(path, kind, tenant):
    with closing(sqlite3.connect(path)) as db:
        if kind == "ledger":
            db.execute("CREATE TABLE artifacts(kind,content,project_id,message_id,model,meta,created_at)")
        else:
            db.execute("CREATE TABLE homecare_settings(key,module,value_json,version DEFAULT 1,"
                       "updated_by,updated_at,created_at)")
        tenant_database.bind(db, kind, tenant, "pharmacy")


@pytest.mark.parametrize("linked", [False, True])
def test_recovery_consults_the_device_only_for_the_os_users_standard_mac_root(tmp_path, monkeypatch, linked):
    import pwd

    tool = _load()
    home = tmp_path / "account"
    standard, physical = home / ".mcs", tmp_path / "installation"
    other, worktree = tmp_path / "other" / ".mcs", home / "worktree"
    for folder in (physical, other, worktree):
        folder.mkdir(parents=True)
    if linked:
        standard.symlink_to(physical, target_is_directory=True)
    monkeypatch.setenv("HOME", str(tmp_path / "other"))
    account = SimpleNamespace(geteuid=lambda: 712, getuid=lambda: 999)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(
        pw_dir=str(home if uid == account.geteuid() else tmp_path / "other")))
    for platform in ("darwin", "linux"):
        for module in (tool, tenant_record):
            monkeypatch.setattr(module, "os", account)
            monkeypatch.setattr(module, "sys", SimpleNamespace(platform=platform))
        for root in (standard, physical, other, worktree):
            expected = tenant_record.device_directory(root)
            assert tool._device_directory(root) == expected
            assert (expected is not None) == (platform == "darwin" and (root == standard or linked and root == physical))


@pytest.mark.parametrize("case", ["legacy", "same", "missing_directory", "missing_file", "orphaned_slot",
                                  "foreign", "oversized", "file_mode", "readonly", "directory_mode",
                                  "file_link", "directory_link", "hardlink"])
def test_recovery_matches_the_app_for_a_synthetic_mac_reservation(tmp_path, monkeypatch, case):
    root, directory = tmp_path / "root", tmp_path / "device"
    root.mkdir(mode=0o700)
    tool = _load()
    monkeypatch.setattr(tool.mcs_recovery_core, "DATA", str(root / "data"))
    monkeypatch.setattr(tool, "_device_directory", lambda base: directory)
    monkeypatch.setattr(tenant_record, "device_directory", lambda base: directory)
    slot = directory / "installation"
    copy = tmp_path / "copy.db"
    if case != "legacy":
        tenant_enrollment.enroll(root, {"mcs_login_id": "synthetic", "mcs_account_user_id": 123})
        tenant = mcs_tenant.tenant_id(root)
        if case == "orphaned_slot":
            (root / tenant_record.NAME).unlink()
        else:
            _mark(copy, "ledger", tenant)
        if case == "missing_directory":
            directory.rename(tmp_path / "removed")
        elif case == "missing_file":
            slot.unlink()
        elif case == "foreign":
            slot.write_text("0" * 32 if tenant != "0" * 32 else "1" * 32)
        elif case == "oversized":
            slot.write_text(tenant + "\n")
        elif case in ("file_mode", "readonly"):
            slot.chmod(0o644 if case == "file_mode" else 0o400)
        elif case == "directory_mode":
            directory.chmod(0o755)
        elif case in ("file_link", "directory_link"):
            item = slot if case == "file_link" else directory
            original = item.rename(tmp_path / "original")
            item.symlink_to(original)
        elif case == "hardlink":
            os.link(slot, tmp_path / "other-link")
    with closing(sqlite3.connect(copy)) as db:
        if case in ("same", "legacy"):
            mcs_tenant.verify_database(root, db, "ledger")
            tool.mcs_recovery_database._verify_restore_tenant(db, "ledger")
        else:
            with pytest.raises(mcs_tenant.TenantError):
                mcs_tenant.verify_database(root, db, "ledger")
            with pytest.raises(OSError, match="^restore_tenant_unverified$"):
                tool.mcs_recovery_database._verify_restore_tenant(db, "ledger")
    if case in ("legacy", "missing_directory"):
        assert not directory.exists()
    if case == "missing_file":
        assert not slot.exists()


@pytest.mark.parametrize("tool", ["update", "recover"])
def test_interrupted_rollback_keeps_a_foreign_set_aside_quarantined(installation, monkeypatch, tool):
    tenant = mcs_tenant.tenant_id(installation)
    other = "0" * 32 if tenant != "0" * 32 else "1" * 32
    world = World(tool, installation, monkeypatch)
    patch_lifecycle_lookup(monkeypatch, world.mod, "DATA", str(world.data))
    current = world.live.rename(world.data / "homecare.db")
    _mark(current, "homecare", tenant)
    _mark(world.backup, "homecare", other)
    record = {"path": str(world.backup), "sha256": _sha(world.backup), "restored_last": None}
    world.journal(homecare_set_aside=record)
    before = _sha(current)
    with pytest.raises((OSError, mcs_update.UpdateError), match="^restore_tenant_unverified$"):
        if tool == "update":
            update_homecare.put_back(lambda *a, **kw: pytest.fail("foreign copy reached replacement"))
        else:
            world.mod._put_back_homecare(world.state()["applying"])
    assert _sha(current) == before
    assert world.state()["applying"]["homecare_set_aside"] == record


@pytest.mark.parametrize("tool", ["update", "recover"])
@pytest.mark.parametrize("kind", ["ledger", "homecare"])
@pytest.mark.parametrize("case", ["same", "foreign", "unmarked", "foreign_live", "missing_record", "bad_record",
                                  "pending", "duplicate_mark"])
def test_staging_checks_both_databases_before_consuming_consent(installation, monkeypatch, tool, kind, case):
    tenant = mcs_tenant.tenant_id(installation)
    other = "0" * 32 if tenant != "0" * 32 else "1" * 32
    world = World(tool, installation, monkeypatch)
    patch_lifecycle_lookup(monkeypatch, world.mod, "DATA", str(world.data))
    if kind == "homecare":
        world.live = world.live.rename(world.data / "homecare.db")
    _mark(world.live, kind, other if case == "foreign_live" else tenant)
    if case != "unmarked":
        _mark(world.backup, kind, other if case == "foreign" else tenant)
    if case == "duplicate_mark":
        table = "artifacts" if kind == "ledger" else "homecare_settings"
        with closing(sqlite3.connect(world.backup)) as db, db:
            db.execute(f"INSERT INTO {table} SELECT * FROM {table}")
    record = installation / ".machisoi-tenant.json"
    if case == "missing_record":
        record.unlink()
    elif case == "pending":
        (installation / ".machisoi-tenant.pending").touch(mode=0o600)
    elif case == "bad_record":
        data = json.loads(record.read_bytes())
        data["account_id"] = True
        record.write_text(json.dumps(data))
    world.journal()
    seen = []

    def replace():
        world.mod._replace_database(str(world.backup), _sha(world.backup), lambda: seen.append("approved"),
                                    database=str(world.live) if kind == "homecare" else None)

    if case == "same":
        replace()
        assert seen == ["approved"] and _rows(world.live) == ["backup"]
    else:
        before = _sha(world.live)
        with pytest.raises((OSError, mcs_update.UpdateError), match="^restore_tenant_unverified$"):
            replace()
        assert not seen and _sha(world.live) == before and _rows(world.live) == ["live"]
    assert world.staging() == [] and "restore_staging" not in world.state()["applying"]
