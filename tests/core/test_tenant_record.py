"""Exercise the macOS installation slot using only a synthetic account home and shared directory."""
import os
from pathlib import Path
import pwd
import stat
from types import SimpleNamespace

import pytest

import mcs_tenant
import tenant_enrollment
import safe_io
import tenant_record


ACCOUNT = {"mcs_login_id": "synthetic-site", "mcs_account_user_id": 91001}


@pytest.fixture
def installation(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    root = tmp_path / "installation"
    root.mkdir(mode=0o700)
    standard = home / ".mcs"
    standard.symlink_to(root, target_is_directory=True)
    shared = tmp_path / "shared"
    monkeypatch.setattr(tenant_record, "_DEVICE_DIRECTORY", shared)
    monkeypatch.setattr(tenant_record, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home)))
    return standard, root, shared / "installation"


def test_real_path_and_standard_link_share_one_device_record(installation, tmp_path, monkeypatch):
    standard, root, slot = installation
    other = tmp_path / "other" / ".mcs"
    other.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(other.parent))
    assert tenant_record.device_directory(other) is None
    assert tenant_record.device_directory(root) == tenant_record.device_directory(standard) == slot.parent
    tenant_enrollment.enroll(root, ACCOUNT)
    assert mcs_tenant.tenant_id(standard) == mcs_tenant.tenant_id(root) == slot.read_text()
    assert mcs_tenant.tenant_id(other) is None
    slot.write_text("different-synthetic-device")
    for path in (standard, root):
        with pytest.raises(tenant_record.TenantError):
            mcs_tenant.validate_config(path, ACCOUNT)


@pytest.fixture
def interrupted(installation, monkeypatch):
    """Interrupt enrollment after mkdir, just before exclusive publication of the device id."""
    standard, root, slot = installation
    publish = safe_io.publish_new_bytes

    def interrupt(path, raw):
        if Path(path) == slot:
            raise OSError("synthetic interruption")
        return publish(path, raw)

    with monkeypatch.context() as patch:
        patch.setattr(safe_io, "publish_new_bytes", interrupt)
        with pytest.raises(tenant_record.TenantError):
            tenant_enrollment.enroll(root, ACCOUNT)
    assert stat.S_IMODE(slot.parent.stat().st_mode) == 0o700
    assert not slot.exists() and not (root / tenant_record.NAME).exists()
    pending = tenant_record.read(root / tenant_record.PENDING)
    assert pending is not None
    return standard, root, slot, pending


def test_only_matching_pending_setup_can_finish_the_empty_slot(interrupted):
    standard, root, slot, pending = interrupted
    with pytest.raises(tenant_record.TenantError):
        tenant_enrollment.enroll(standard, {**ACCOUNT, "mcs_account_user_id": 91002})
    assert not slot.exists() and tenant_record.read(root / tenant_record.PENDING) == pending
    tenant_enrollment.enroll(standard, ACCOUNT)
    assert slot.read_text() == pending["tenant_id"] == mcs_tenant.tenant_id(root)
    assert stat.S_IMODE(slot.stat().st_mode) == 0o600 and slot.stat().st_nlink == 1
    assert tenant_record.read(root / tenant_record.NAME) == pending
    assert not (root / tenant_record.PENDING).exists()


def test_empty_device_directory_without_pending_setup_stays_unclaimed(installation):
    _, root, slot = installation
    slot.parent.mkdir(mode=0o700)
    with pytest.raises(tenant_record.TenantError):
        tenant_enrollment.enroll(root, ACCOUNT)
    assert not slot.exists() and not list(root.iterdir())


@pytest.mark.parametrize("conflict", ["different", "extra_link", "symlink", "exposed"])
def test_resume_never_replaces_or_repairs_an_unverified_slot(interrupted, conflict):
    standard, root, slot, pending = interrupted
    other = slot.with_name(".alias-synthetic.tmp")
    other.write_text(pending["tenant_id"])
    other.chmod(0o600)
    if conflict == "extra_link":
        os.link(other, slot)
    elif conflict == "symlink":
        slot.symlink_to(other)
    else:
        slot.write_text("other" if conflict == "different" else pending["tenant_id"])
        slot.chmod(0o600 if conflict == "different" else 0o644)
    before = [(p.lstat().st_ino, p.lstat().st_nlink, p.lstat().st_mode, p.read_bytes()) for p in (slot, other)]
    with pytest.raises(tenant_record.TenantError):
        tenant_enrollment.enroll(standard, ACCOUNT)
    assert before == [(p.lstat().st_ino, p.lstat().st_nlink, p.lstat().st_mode, p.read_bytes()) for p in (slot, other)]
    assert tenant_record.read(root / tenant_record.PENDING) == pending
    assert not (root / tenant_record.NAME).exists()
