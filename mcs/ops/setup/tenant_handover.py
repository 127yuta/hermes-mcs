"""Verify pharmacy registration evidence and claim an empty Mac under a held restore decision."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat

import mcs_tenant
import mcs_util
import provider_settings
import safe_io
import tenant_database
import tenant_record
from tenant_record import INVALID, TenantError


def _destination(root, data):
    if (not root.is_absolute() or tenant_record.device_directory(root) is None
            or data != root.resolve(strict=True) / "data" or data.is_symlink() or not data.is_dir()):
        raise TenantError(INVALID)


def _unregistered(root):
    if mcs_tenant.registration_started(root):
        raise TenantError(INVALID)
    tenant_record.check_device(root, None)


def _check_config(root, record):
    # The common snapshot carries the login in both layouts. Read it without
    # choosing a provider, probing credentials or waiting for the edit lock.
    if provider_settings.probe(root)["state"] == "uninitialized_or_legacy_unverified":
        return
    import cloud_policy
    import semantic_jev

    owners = {model: name for name, model in cloud_policy.PROVIDERS.items()}
    cfg = provider_settings.read(root, model_owners=owners, jev_model=semantic_jev.default_model())["common"]
    if mcs_tenant.configured_account(cfg) is None:
        # Only a genuinely omitted id can be recovered by setup after adoption.
        cfg = {**cfg, "mcs_account_user_id": record["account_id"]}
    mcs_tenant.validate_registration(record, cfg)


def _copy(path, data):
    if (not path.is_absolute() or path.resolve(strict=True) != path
            or any(parent.samefile(data) for parent in path.parents)):
        raise TenantError(INVALID)
    before = path.lstat()
    record = tenant_record.read(path)
    if record is None or not mcs_util.positive(record["account_id"]):
        raise TenantError(INVALID)
    # Pin the exact bytes in addition to the record that setup will publish.
    # The schema reader and the bounded byte reader must see the same file.
    raw, info = safe_io.read_regular_nofollow(path, tenant_record.LIMIT, ValueError, with_stat=True)
    identity = provider_settings._identity
    if (identity(before) != identity(info) or identity(info) != identity(path.lstat())
            or info.st_uid != os.geteuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
            or len(raw) != info.st_size or path.resolve(strict=True) != path
            or mcs_util.canonical(mcs_util.parse_config(raw)) != mcs_util.canonical(record)):
        raise TenantError(INVALID)
    return record, {"device": info.st_dev, "inode": info.st_ino, "sha256": hashlib.sha256(raw).hexdigest(),
                    "record_sha256": mcs_util.payload_hash(record)}


def inspect(root: Path, data: Path, source: str, *, retry=False) -> tuple[dict, dict]:
    """Return a validated private record and a path- and account-free receipt binding."""
    try:
        _destination(root, data)
        if not retry:
            _unregistered(root)
        if not isinstance(source, str):
            raise TenantError(INVALID)
        record, proof = _copy(Path(source), data)
        _check_config(root, record)
        if retry:
            mcs_tenant.pending_registration(root, record)
        else:
            _unregistered(root)
        return record, proof
    except (OSError, ValueError, TypeError, RuntimeError):
        raise TenantError(INVALID) from None


def verify_database(db, kind, record) -> None:
    """Require each mark, plus a direct, consistent account history through the newest ledger profile."""
    if (not isinstance(record, dict) or not mcs_util.positive(record.get("account_id"))
            or not tenant_database.verify(db, kind, record.get("tenant_id"))):
        raise TenantError(INVALID)
    if kind == "ledger":
        try:
            latest = db.execute("SELECT content FROM main.artifacts WHERE kind='self_profile_v1' "
                                "ORDER BY artifact_id DESC LIMIT 1").fetchone()
            if (not latest or tenant_database._document(latest[0]).get("sender_id_source") != "users/self"
                    or not tenant_database._legacy_account_matches(db, record["account_id"], True)):
                raise TenantError(INVALID)
        except (ValueError, RecursionError):
            raise TenantError(INVALID) from None


def verify_active(root: Path, data: Path, proof: dict) -> None:
    """After adoption, verify the local record and device slot without requiring the old copy."""
    if (not isinstance(proof, dict) or set(proof) != {"device", "inode", "sha256", "record_sha256"}
            or type(proof["device"]) is not int or proof["device"] < 0
            or type(proof["inode"]) is not int or proof["inode"] <= 0
            or not mcs_util.valid_hash(proof["sha256"]) or not mcs_util.valid_hash(proof["record_sha256"])):
        raise TenantError(INVALID)
    try:
        _destination(root, data)
        record = mcs_tenant._record(root)
    except (OSError, TenantError, RuntimeError):
        raise TenantError(INVALID) from None
    if (record is None or not mcs_util.positive(record["account_id"])
            or mcs_util.payload_hash(record) != proof["record_sha256"]):
        raise TenantError(INVALID)


def claim(root: Path, record: dict, *, retry=False) -> None:
    """Consume an approved identity under the restore hold, run lock and configuration edit lock."""
    _destination(root, root.resolve(strict=True) / "data")
    _check_config(root, record)
    if retry:
        reserved, installed = mcs_tenant.pending_registration(root, record)
    else:
        _unregistered(root)
        tenant_record.save(root / tenant_record.PENDING, record, new=True)
        reserved = installed = False
    if not reserved:
        tenant_record.check_device(root, record, reserve=True)
    if not installed:
        tenant_record.save(root / tenant_record.NAME, record, new=True)
    mcs_tenant.finish_registration(root, record)
