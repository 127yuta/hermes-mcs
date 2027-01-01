"""Keep one private installation identity outside configuration, snapshots and data restores."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

import safe_io

NAME = ".machisoi-tenant.json"
PENDING = ".machisoi-tenant.pending"
_DEVICE_DIRECTORY = Path("/Users/Shared/.machisoi-tenant")
LIMIT = 4096
INVALID = "この端末の事業所を確認できません。初期設定の記録を確認してください。"
CHANGED = "この端末では初期設定と異なるテナント種別・事業所・共有MCSアカウントに切り替えられません。"


class TenantError(ValueError):
    """A fixed explanation suitable for display, without names, login or database values."""


_profession_validator = None


def register_profession_validator(validator):
    """The feature catalog registers how it checks the installation occupation once its declarations are loaded."""
    global _profession_validator
    _profession_validator = validator


def _profession_permitted(name):
    if _profession_validator is not None:
        return _profession_validator(name)
    import mcs_config
    return name == mcs_config.INSTALLATION_MODULE


def profession_permitted(name):
    """Whether ``name`` may be this installation's tenant occupation."""
    return _profession_permitted(name)


def login_digest(login, tenant_id):
    """Check login equality without retaining another copy of the login name."""
    if not isinstance(login, str) or not login.strip():
        raise TenantError(INVALID)
    try:
        return hashlib.sha256((tenant_id + "\0" + login.strip()).encode("utf-8")).hexdigest()
    except UnicodeError:
        raise TenantError(INVALID) from None


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise TenantError(INVALID)
    return values


def _private(path, limit):
    raw, info = safe_io.read_regular_nofollow(path, limit, ValueError, with_stat=True)
    if (len(raw) > limit or info.st_uid != os.geteuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError
    return raw


def read(path):
    """Only real absence is a legacy installation. Never reinterpret a damaged marker as absence."""
    try:
        raw = _private(path, LIMIT)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise TenantError(INVALID) from None
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise TenantError(INVALID) from None
    if (not isinstance(data, dict)
            or set(data) != {"schema_version", "tenant_id", "profession", "login_sha256", "account_id"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["profession"], str) or not re.fullmatch("[a-z][a-z0-9]{1,30}", data["profession"])
            or not _profession_permitted(data["profession"])
            or not isinstance(data["tenant_id"], str) or not re.fullmatch("[0-9a-f]{32}", data["tenant_id"])
            or not isinstance(data["login_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", data["login_sha256"])
            or data["account_id"] is not None and not (type(data["account_id"]) is int and 0 < data["account_id"] < 2**63)):
        raise TenantError(INVALID)
    return data


def device_directory(root):
    """Only the supported macOS install under the account's real home can reserve this Mac."""
    if sys.platform == "darwin":
        import pwd
        try:
            standard = Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".mcs"
            # Setup resolves the installation path. Later commands can still use its symlink.
            if root.absolute() == standard or root.samefile(standard):
                return _DEVICE_DIRECTORY
        except FileNotFoundError:
            return None
        except (KeyError, OSError):
            raise TenantError(INVALID) from None
    return None


def _device_slot(directory, *, create=False):
    # /Users/Shared is sticky. A second macOS user may not claim or replace the first user's slot.
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise TenantError(INVALID)
    return directory / "installation"


def check_device(root, record, *, reserve=False):
    """A private device-wide slot stores just the random installation identity."""
    directory = device_directory(root)
    if directory is None:
        return
    try:
        slot = _device_slot(directory, create=reserve)
        if slot is None:
            if record is not None:
                raise TenantError(INVALID)
            return
        if reserve:
            try:
                safe_io.publish_new_bytes(slot, record["tenant_id"].encode("ascii"))
            except FileExistsError:
                pass
        identity = _private(slot, 32)
    except (OSError, ValueError):
        raise TenantError(INVALID) from None
    if record is None or identity != record["tenant_id"].encode("ascii"):
        raise TenantError(CHANGED)


def save(path, record, *, new):
    """Use exclusive publication for a new binding and atomic replacement for the confirmed user id."""
    raw = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("ascii")
    try:
        if new:
            safe_io.publish_new_bytes(path, raw)
        else:
            safe_io.atomic_write(path, lambda stream: stream.write(raw), 0o600, binary=True, makedirs=False)
    except (OSError, ValueError):
        raise TenantError(INVALID) from None
