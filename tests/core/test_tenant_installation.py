"""Exercise a pharmacy setup with two synthetic installations and no external account access."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat

import pytest

import homecare_catalog
import homecare_modules
import homecare_store
import ledger
import mcs_config
import mcs_tenant
import tenant_enrollment
import mcs_util
import tenant_database
import tenant_record
import writer_lock

LOGIN = "synthetic-site-user"
BASE = {"mcs_login_id": LOGIN}
BOUND = {**BASE, "mcs_account_user_id": 91001}
FOREIGN = {"mcs_login_id": "other-synthetic-user", "mcs_account_user_id": 91002}


@pytest.fixture
def device(tmp_path, monkeypatch):
    root = tmp_path / "first"
    root.mkdir()
    slot = tmp_path / "shared"
    monkeypatch.setattr(tenant_record, "device_directory", lambda base: slot if base.parent == tmp_path else None)
    return root, slot


def _new_db(root, *, sender=91001, direct=True):
    data = root / "data"
    data.mkdir()
    with closing(ledger.Ledger(str(data / "ledger.db"))) as writer:
        profile = {"sender_id": sender, "sender_id_source": "users/self" if direct else "project"}
        writer.db.execute("INSERT INTO artifacts(kind,content,created_at) VALUES('self_profile_v1',?,1)",
                          (json.dumps(profile),))
        writer.db.commit()
    homecare_store.connect(data / "homecare.db", [homecare_modules.CORE]).close()


def _marks(root):
    result = {}
    for kind in ("ledger", "homecare"):
        path = root / "data" / (kind + ".db")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            result[kind] = tenant_database.read(db, kind)
    return result


def test_enrollment_separates_installation_identity_from_enabled_modules(monkeypatch, tmp_path):
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "nursing", homecare_modules.Module("nursing", "合成看護"))
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset({"pharmacy", "nursing"}))
    monkeypatch.setattr(mcs_config, "INSTALLATION_MODULE", "nursing")
    nursing_root = tmp_path / "nursing"
    nursing_root.mkdir()
    tenant_enrollment.enroll(nursing_root, {**BOUND, "homecare": {"modules": ["nursing"]}})
    assert tenant_record.read(nursing_root / tenant_record.NAME)["profession"] == "nursing"

    monkeypatch.setattr(mcs_config, "INSTALLATION_MODULE", "pharmacy")
    pharmacy_root = tmp_path / "pharmacy"
    pharmacy_root.mkdir()
    tenant_enrollment.enroll(pharmacy_root, {**BOUND, "homecare": {"modules": ["nursing"]}})
    assert tenant_record.read(pharmacy_root / tenant_record.NAME)["profession"] == "pharmacy"


def test_an_extra_unknown_module_does_not_pass_registration_validation(tmp_path):
    tenant_enrollment.enroll(tmp_path, BOUND)
    record = tenant_record.read(tmp_path / tenant_record.NAME)
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.validate_registration(record, {**BOUND, "homecare": {"modules": ["pharmacy", "unknown"]}})
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.validate_registration({**record, "profession": "nursing"}, BOUND)


def test_device_owner_is_fixed_across_users_and_config_loss(device):
    root, directory = device
    tenant_enrollment.enroll(root, BOUND)
    marker = root / tenant_record.NAME
    content = marker.read_bytes()
    assert LOGIN.encode() not in content
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    record = tenant_record.read(marker)
    assert record["profession"] == "pharmacy" and record["account_id"] == 91001
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert (directory / "installation").read_text() == record["tenant_id"]
    tenant_enrollment.enroll(root, {**BOUND, "homecare": {"modules": ["pharmacy"]}})
    assert marker.read_bytes() == content
    other = root.parent / "second"
    other.mkdir()
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(other, FOREIGN)
    assert not list(other.iterdir())
    marker.unlink()
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(root, FOREIGN)
    assert not marker.exists()


@pytest.mark.parametrize("defect", ["wrong", "invalid", "missing", "link", "hardlink", "readonly", "exposed"])
def test_missing_or_unverifiable_device_binding_blocks_existing_account(device, defect):
    root, directory = device
    tenant_enrollment.enroll(root, BOUND)
    file = directory / "installation"
    if defect == "wrong":
        file.write_bytes(b"-" * 32)
    elif defect == "invalid":
        file.write_bytes(file.read_bytes() + b" ")
    elif defect == "missing":
        file.unlink()
    elif defect == "link":
        file.rename(directory / "earlier")
        file.symlink_to(directory / "earlier")
    elif defect == "hardlink":
        os.link(file, directory / "second-link")
    elif defect == "readonly":
        file.chmod(0o400)
    else:
        directory.chmod(0o755)
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.validate_config(root, BOUND)
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(root, BOUND)


@pytest.mark.parametrize("defect", ["profession", "extra", "number", "duplicate", "symlink", "hardlink", "mode"])
def test_bad_installation_never_becomes_an_unassigned_database(tmp_path, defect):
    tenant_enrollment.enroll(tmp_path, BOUND)
    marker = tmp_path / tenant_record.NAME
    if defect == "duplicate":
        marker.write_bytes(b'{"profession":"pharmacy",' + marker.read_bytes()[1:])
    elif defect == "symlink":
        marker.rename(tmp_path / "old")
        marker.symlink_to(tmp_path / "old")
    elif defect == "hardlink":
        os.link(marker, tmp_path / "old")
    elif defect == "mode":
        marker.chmod(0o640)
    else:
        patch = {"profession": {"profession": "nursing"}, "extra": {"extra": 0},
                 "number": {"account_id": True}}
        marker.write_text(json.dumps({**json.loads(marker.read_bytes()), **patch[defect]}))
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.tenant_id(tmp_path)
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(tmp_path, BOUND)


@pytest.mark.parametrize("new", [FOREIGN, BASE, {**BOUND, "mcs_account_user_id": "91001"},
                                  {**BOUND, "stamps": {"account_user_id": False}},
                                  {**BOUND, "homecare": {"modules": ["nursing"]}},
                                  {**BOUND, "homecare": {"modules": ["pharmacy", "unknown"]}},
                                  {**BOUND, "stamps": {"account_user_id": 91002}}, None, "bad"])
def test_bad_legacy_configuration_never_falls_back_to_defaults(tmp_path, new):
    tenant_enrollment.enroll(tmp_path, BOUND)
    path = tmp_path / "config.json"
    if new is not None:
        path.write_text(json.dumps(new) if isinstance(new, dict) else "{")
        path.chmod(0o600)
    assert mcs_util.load_config_checked(str(path), missing_ok=True) is None
    with pytest.raises(mcs_util.ProviderSettingsUnreadable) as exc:
        mcs_util.load_config(str(path))
    assert LOGIN not in str(exc.value) and FOREIGN["mcs_login_id"] not in str(exc.value)


def test_only_an_already_confirmed_id_can_be_recovered_after_config_save_failure(tmp_path):
    tenant_enrollment.enroll(tmp_path, BASE)
    assert not mcs_tenant.restore_confirmed_id(tmp_path, BASE.copy())
    mcs_tenant.confirm_account(tmp_path, BOUND)
    assert not mcs_tenant.restore_confirmed_id(tmp_path, {})
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.validate_config(tmp_path, BASE)
    other = {"mcs_login_id": FOREIGN["mcs_login_id"]}
    with pytest.raises(mcs_tenant.TenantError, match="テナント種別・事業所・共有MCSアカウント"):
        mcs_tenant.restore_confirmed_id(tmp_path, other)
    assert "mcs_account_user_id" not in other
    for value in ({"mcs_account_user_id": 91002}, {"stamps": {"account_user_id": 91002}}):
        cfg = {**BASE, **value}
        assert not mcs_tenant.restore_confirmed_id(tmp_path, cfg)
        assert cfg == {**BASE, **value}
    corrected = BASE.copy()
    assert mcs_tenant.restore_confirmed_id(tmp_path, corrected)
    assert corrected == BOUND
    tenant_enrollment.enroll(tmp_path, corrected)


def test_enrollment_requires_first_login_or_the_specific_opt_in(tmp_path):
    assert not mcs_tenant.should_enroll(tmp_path, {}, {})
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.should_enroll(tmp_path, BASE, {}, explicit=True)
    assert mcs_tenant.should_enroll(tmp_path, {"notify_target": "off"}, BASE)
    assert not mcs_tenant.should_enroll(tmp_path, BASE, BASE)
    assert mcs_tenant.should_enroll(tmp_path, BASE, BASE, explicit=True)
    tenant_enrollment.enroll(tmp_path, BASE)
    assert mcs_tenant.should_enroll(tmp_path, BASE, BASE)


def test_collected_rooms_without_a_direct_profile_only_allow_unregistered_setup(device):
    root, slot = device
    data = root / "data"
    data.mkdir()
    with closing(ledger.Ledger(str(data / "ledger.db"))) as writer:
        assert mcs_tenant.should_enroll(root, {}, BASE)
        writer.ensure_patient(123)
    assert not mcs_tenant.should_enroll(root, {}, BASE)
    assert not mcs_tenant.should_enroll(root, {}, BOUND)
    assert mcs_tenant.should_enroll(root, {}, BOUND, explicit=True)
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.preflight(root, {}, BOUND)
    assert not slot.exists() and not mcs_tenant.registration_started(root)


@pytest.mark.parametrize("problem", ["other_account", "conflict", "invalid", "marked", "foreign_schema",
                                     "symlink", "hardlink", "unpaired"])
def test_settings_loss_never_turns_an_unsafe_source_into_a_legacy_installation(device, problem):
    root, slot = device
    _new_db(root)
    main = root / "data/ledger.db"
    if problem in ("symlink", "hardlink", "unpaired"):
        other = main.rename(root / "elsewhere")
        if problem == "symlink":
            main.symlink_to(other)
        elif problem == "hardlink":
            os.link(other, main)
    elif problem == "invalid":
        with closing(sqlite3.connect(root / "data/homecare.db")) as db:
            tenant_database.bind(db, "homecare", "a" * 32, "pharmacy")
            db.execute("UPDATE homecare_settings SET value_json='{}' WHERE module='internal'")
            db.commit()
    else:
        with closing(sqlite3.connect(main)) as db:
            if problem == "conflict":
                db.execute("INSERT INTO artifacts(kind,content) VALUES('self_profile_v1',?)",
                           (json.dumps({"sender_id_source": "users/self", "sender_id": 91002}),))
            elif problem == "marked":
                tenant_database.bind(db, "ledger", "a" * 32, "pharmacy")
            elif problem == "foreign_schema":
                db.execute("DROP TABLE patients")
            db.commit()
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.should_enroll(root, {}, FOREIGN if problem == "other_account" else BASE)
    assert not slot.exists() and not mcs_tenant.registration_started(root)


def test_preflight_and_save_treat_an_empty_homecare_file_identically(device):
    root, _ = device
    data = root / "data"
    data.mkdir()
    ledger.Ledger(str(data / "ledger.db")).db.close()
    empty = data / "homecare.db"
    empty.touch()
    assert mcs_tenant.should_enroll(root, {}, BASE)
    mcs_tenant.preflight(root, {}, BASE)
    tenant_enrollment.enroll(root, BASE)
    assert mcs_tenant.tenant_id(root) and empty.stat().st_size == 0
    assert not (root / tenant_record.PENDING).exists()


def test_legacy_homecare_needing_migration_never_reserves_a_slot(device):
    root, slot = device
    _new_db(root)
    with closing(sqlite3.connect(root / "data/homecare.db")) as db:
        db.execute("DROP TABLE homecare_settings")
        db.commit()
    for save in (lambda: mcs_tenant.preflight(root, BOUND, BOUND), lambda: tenant_enrollment.enroll(root, BOUND)):
        with pytest.raises(mcs_tenant.TenantError):
            save()
        assert not mcs_tenant.registration_started(root) and not slot.exists()
        assert _marks(root) == {"ledger": None, "homecare": None}


def test_preflight_can_retry_a_transient_lock_before_saving_anything(device, monkeypatch):
    root, slot = device
    _new_db(root)
    attempts = []
    acquire = writer_lock.acquire_run_lock

    def delayed(path):
        attempts.append(path)
        return acquire(path) if len(attempts) > 1 else None

    monkeypatch.setattr(writer_lock, "acquire_run_lock", delayed)
    mcs_tenant.preflight(root, BOUND, BOUND)
    assert attempts == [str(root / "data/run.lock")] * 2
    assert not mcs_tenant.registration_started(root) and not slot.exists()
    with closing(sqlite3.connect(root / "data/homecare.db")) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("BEGIN EXCLUSIVE")
        with pytest.raises(mcs_tenant.TenantError, match="使用中"):
            mcs_tenant.preflight(root, BOUND, BOUND)
    assert not mcs_tenant.registration_started(root) and not slot.exists()


def test_lock_fence_and_repeat_registration_preserve_the_old_pair(device):
    root, slot = device
    _new_db(root)
    held = writer_lock.acquire_run_lock(str(root / "data/run.lock"))
    try:
        with pytest.raises(mcs_tenant.TenantError):
            tenant_enrollment.enroll(root, BOUND)
    finally:
        os.close(held)
    hold = root / "data" / writer_lock.UPDATE_MARKER_NAME
    hold.touch()
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(root, BOUND)
    hold.unlink()
    assert not slot.exists() and not (root / tenant_record.PENDING).exists()
    assert _marks(root) == {"ledger": None, "homecare": None}
    tenant_enrollment.enroll(root, BOUND)
    ident = mcs_tenant.tenant_id(root)
    assert ident and _marks(root) == {"ledger": ident, "homecare": ident}
    with closing(ledger.LedgerReader(str(root / "data/ledger.db"))) as reader:
        assert reader.db.execute("SELECT count(*) FROM artifacts WHERE kind='self_profile_v1'").fetchone()[0] == 1
    record = tenant_record.read(root / tenant_record.NAME)
    with pytest.raises(mcs_tenant.TenantError):
        with ledger.enrollment_writer(root, record):
            pytest.fail("a normal installation cannot request the enrollment writer")
    with pytest.raises(mcs_tenant.TenantError):
        homecare_store.connect(root / "data/homecare.db", (), existing_only=True,
                               migrate=False, enrollment=record)


@pytest.mark.parametrize("error", ["other", "indirect", "missing", "no-id", "empty"])
def test_no_enrollment_without_proof_for_a_legacy_ledger(device, error):
    root, slot = device
    _new_db(root, sender=91002 if error == "other" else 91001, direct=error != "indirect")
    if error == "missing":
        (root / "data/ledger.db").rename(root / "previous")
    if error == "empty":
        with closing(sqlite3.connect(root / "data/ledger.db")) as db:
            db.execute("DELETE FROM artifacts")
            db.commit()
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(root, BASE if error == "no-id" else BOUND)
    assert not (root / tenant_record.NAME).exists() and not (root / tenant_record.PENDING).exists()
    assert not slot.exists()


@pytest.mark.parametrize("failure", ["homecare_bind", "marker_publication"])
def test_enrollment_retries_only_the_same_identity_when_publication_fails(device, monkeypatch, failure):
    root, slot = device
    _new_db(root)
    bind = tenant_database.bind
    publish = tenant_record.save

    def interrupt_bind(db, kind, tenant_id, industry):
        if kind == "homecare":
            raise sqlite3.OperationalError()
        bind(db, kind, tenant_id, industry)

    def interrupt_save(path, record, *, new):
        if Path(path).name == tenant_record.NAME:
            raise OSError()
        publish(path, record, new=new)

    with monkeypatch.context() as patch:
        if failure == "homecare_bind":
            patch.setattr(tenant_database, "bind", interrupt_bind)
        else:
            patch.setattr(tenant_record, "save", interrupt_save)
        with pytest.raises(mcs_tenant.TenantError):
            tenant_enrollment.enroll(root, BOUND)
    ident = (slot / "installation").read_text()
    expected = None if failure == "homecare_bind" else ident
    assert _marks(root) == {"ledger": expected, "homecare": expected}
    assert (root / tenant_record.PENDING).is_file()
    assert mcs_tenant.should_enroll(root, {}, BOUND)
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.tenant_id(root)
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(root, FOREIGN)
    tenant_enrollment.enroll(root, BOUND)
    assert not (root / tenant_record.PENDING).exists()
    assert mcs_tenant.tenant_id(root) == ident
    assert _marks(root) == {"ledger": ident, "homecare": ident}
