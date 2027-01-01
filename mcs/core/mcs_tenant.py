"""Bind one installation once. Staff, provider settings and the office display name are independent."""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
import os
from pathlib import Path
import sqlite3

import safe_io
import tenant_database
import tenant_record
from tenant_record import CHANGED, INVALID, NAME, PENDING, TenantError, login_digest

_DB_FILES = (("ledger", "ledger.db"), ("homecare", "homecare.db"))
_WRONG_DATA = "この事業所の台帳と確認できません。初期設定と台帳の組み合わせを確認してください。"
_INTERRUPTED = "事業所の初期設定が途中です。同じアカウントで初期設定を完了してください。"
_BUSY = "台帳を使用中です。処理が終わってから初期設定をやり直してください。"


class TenantDatabaseError(TenantError):
    """An unreadable association or unrelated ledger, distinct from a damaged device record."""


def _record(root):
    if os.path.lexists(root / PENDING):
        raise TenantError(_INTERRUPTED)
    record = tenant_record.read(root / NAME)
    tenant_record.check_device(root, record)
    return record


def tenant_id(root):
    """Return the private association id, or None for a previous installation without a binding."""
    record = _record(Path(root))
    return record["tenant_id"] if record else None


def binding_required(root):
    return tenant_id(root) is not None


def registration_started(root):
    """Check the two installation records without treating unfinished setup as a usable identity."""
    root = Path(root)
    return tenant_record.read(root / PENDING) is not None or tenant_record.read(root / NAME) is not None


def should_enroll(root, before, after, *, explicit=False):
    """Recovering lost settings for a collected ledger is not a first login."""
    login = after.get("mcs_login_id")
    if not isinstance(login, str) or not login.strip():
        if explicit:
            raise TenantError("登録する事業所の共有MCSアカウントを指定してください。")
        return False
    if explicit or registration_started(root):
        return True
    old = before.get("mcs_login_id")
    if isinstance(old, str) and old.strip():
        return False
    root = Path(root)
    try:
        with registration_lock(root), _read_sources(root) as (_, databases):
            for kind, db in databases.items():
                tenant_database.require_binding_schema(db, kind)
                if tenant_database.read(db, kind) is not None:
                    raise TenantError(_WRONG_DATA)
            return "ledger" not in databases or not tenant_database.has_collection(
                databases["ledger"], configured_account(after))
    except TenantError:
        raise
    except (OSError, sqlite3.Error, ValueError, RecursionError) as error:
        raise registration_error(error) from None


def configured_account(cfg):
    import mcs_account
    from mcs_util import positive
    if not isinstance(cfg, dict):
        raise TenantError(INVALID)
    stamps = cfg.get("stamps", {})
    if (not isinstance(stamps, dict)
            or "mcs_account_user_id" in cfg and not positive(cfg["mcs_account_user_id"])
            or "account_user_id" in stamps and not positive(stamps["account_user_id"])):
        raise TenantError(INVALID)
    uid, status = mcs_account.resolve_account(cfg)
    if status == "alias_conflict":
        raise TenantError(CHANGED)
    return uid


def validate_registration(record, cfg, *, confirm=False):
    import mcs_config
    source = cfg if isinstance(cfg, dict) else {}
    uid = configured_account(source)
    error = mcs_config.homecare_enabled_modules_problem(cfg)
    if (error or not tenant_record.profession_permitted(record["profession"]) or (confirm and uid is None)
            or record["login_sha256"] != login_digest(source.get("mcs_login_id"), record["tenant_id"])
            or record["account_id"] != uid and not (confirm and record["account_id"] is None)):
        raise TenantError(CHANGED)


def validate_config(root, cfg):
    """Recheck the merged settings before using the shared MCS identity."""
    record = _record(Path(root))
    if record:
        validate_registration(record, cfg)


def restore_confirmed_id(root, cfg):
    """Resume setup after a confirmed id was pinned just before a failed config save.

    Only the already approved value for the same login can fill a missing field.
    Never replace a value supplied by the operator or by the legacy alias.
    """
    if (not isinstance(cfg.get("mcs_login_id"), str) or not cfg["mcs_login_id"].strip()
            or "mcs_account_user_id" in cfg or not isinstance(cfg.get("stamps", {}), dict)
            or "account_user_id" in cfg.get("stamps", {})):
        return False
    root = Path(root)
    record = tenant_record.read(root / NAME)
    if record is None or record["account_id"] is None:
        return False
    tenant_record.check_device(root, record)
    repaired = {**cfg, "mcs_account_user_id": record["account_id"]}
    validate_registration(record, repaired)
    cfg.update(repaired)
    return True


def validate_change(root, before, after, *, confirm=False):
    """Called before side effects and again under the configuration edit lock."""
    root = Path(root)
    pending = tenant_record.read(root / PENDING)
    if pending is not None:
        validate_registration(pending, after)
        return
    record = _record(root)
    if record:
        validate_registration(record, after, confirm=confirm)
        return
    # Existing installations keep their working account. In particular, a
    # configuration edit must not replace it just before the first enrollment.
    old_login = before.get("mcs_login_id")
    if isinstance(old_login, str) and old_login.strip():
        new_login = after.get("mcs_login_id")
        if not isinstance(new_login, str) or old_login.strip() != new_login.strip():
            raise TenantError(CHANGED)
    import mcs_account
    if mcs_account.resolve_account(before)[1] == "alias_conflict":
        # Only the canonical id may survive removal of a conflicting legacy alias.
        if (mcs_account.resolve_account(after)[1] != "bound"
                or configured_account(after) != before["mcs_account_user_id"]):
            raise TenantError(CHANGED)
        return
    previous = configured_account(before)
    if previous is not None and previous != configured_account(after):
        raise TenantError(CHANGED)


def _check_old(db, kind, record, *, require_profile=False):
    tenant_database.require_binding_schema(db, kind)
    existing = tenant_database.marker(db, kind)
    if existing is not None:
        if (existing["tenant_id"] != record["tenant_id"]
                or ("profession" in record and existing["industry"] != record["profession"])):
            raise TenantError(_WRONG_DATA)
    elif not tenant_database.check_legacy(db, kind, record["account_id"], require_profile=require_profile):
        raise TenantError(_WRONG_DATA)


def _populated_file(path):
    if path.parent.is_symlink():
        raise TenantError(_WRONG_DATA)
    if not os.path.lexists(path):
        return False
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise TenantError(_WRONG_DATA)
    if path.stat().st_size:
        return True
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise TenantError(_WRONG_DATA)
    return False


@contextmanager
def _read_sources(root):
    """Inspect the same regular files and pinned SQLite snapshots for setup and registration."""
    sources = {}
    for kind, filename in _DB_FILES:
        path = root / "data" / filename
        if _populated_file(path):
            sources[kind] = path
    if "homecare" in sources and "ledger" not in sources:
        raise TenantError(_WRONG_DATA)
    with ExitStack() as stack:
        databases = {}
        for kind, path in sources.items():
            db = stack.enter_context(closing(sqlite3.connect(
                path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)))
            db.execute("BEGIN")
            databases[kind] = db
        yield sources, databases


def registration_sources(root, record):
    """Reject an unrelated pair before writing an enrollment intent."""
    with _read_sources(root) as (sources, databases):
        for kind, db in databases.items():
            _check_old(db, kind, record, require_profile="homecare" in sources)
        return sources


@contextmanager
def registration_lock(root):
    """Wait briefly for a collector, then check the update/restore fence while holding run.lock."""
    import writer_lock
    data = root / "data"
    if data.is_symlink():
        raise TenantError(_WRONG_DATA)
    if not data.is_dir():
        yield
        return
    lock, _ = writer_lock.poll_run_lock(1.0, acquire=lambda: writer_lock.acquire_run_lock(str(data / "run.lock")))
    if lock is None:
        raise TenantError(_BUSY)
    try:
        # Only registration can recheck an already adopted backup through
        # its own unfinished enrollment. Ordinary writers keep the hold.
        pending = tenant_record.read(root / PENDING)
        if writer_lock.writer_blocked(root=root, enrollment=pending):
            raise TenantError("更新または復元が保留中です。完了後に初期設定をやり直してください。")
        yield
    finally:
        os.close(lock)


def registration_error(error):
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return TenantError(_BUSY if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else _WRONG_DATA)


def preflight(root, before, cfg):
    """Reject an unverifiable legacy pair before init stores credentials or prepares channels."""
    root = Path(root)
    validate_change(root, before, cfg)
    login = cfg.get("mcs_login_id")
    if not isinstance(login, str) or not login.strip():
        return
    record = tenant_record.read(root / PENDING)
    if record is None and tenant_record.read(root / NAME):
        return
    try:
        # A previous interrupted registration is the only case in which either file may have a mark.
        with registration_lock(root):
            if record is not None:
                pending_registration(root, record)
            registration_sources(root, record or {"account_id": configured_account(cfg), "tenant_id": None})
    except TenantError:
        raise
    except (OSError, sqlite3.Error, ValueError) as error:
        raise registration_error(error) from None


def verify_enrollment(path, db, kind, record):
    """Verify a locked source before either ledger opener permits the one-time registration."""
    root = path.parent.parent
    names = dict(_DB_FILES)
    if (not db.in_transaction or kind not in names or path != root / "data" / names[kind]
            or path.is_symlink() or path.parent.is_symlink() or path.stat().st_nlink != 1
            or not record or tenant_record.read(root / PENDING) != record or os.path.lexists(root / NAME)):
        raise TenantError(_WRONG_DATA)
    tenant_record.check_device(root, record)
    _check_old(db, kind, record, require_profile=_populated_file(root / "data/homecare.db"))


def finish_registration(root, record):
    """Remove only this intent, with both the device slot and final registration in place."""
    if pending_registration(root, record) != (True, True):
        raise TenantError(INVALID)
    try:
        (root / PENDING).unlink()
        safe_io.fsync_dir(root)
    except OSError:
        raise TenantError(_INTERRUPTED) from None


def confirm_account(root, cfg):
    """Pin the verified /users/self id during the browser setup's locked save."""
    root = Path(root)
    record = _record(root)
    if record:
        validate_registration(record, cfg, confirm=True)
        uid = configured_account(cfg)
        if uid is None:
            raise TenantError(INVALID)
        if record["account_id"] is None:
            tenant_record.save(root / NAME, {**record, "account_id": uid}, new=False)


def verify_database(root, db, kind):
    """Check a restore source against the destination, never including it in the setup."""
    try:
        record = _record(Path(root))
        found = tenant_database.marker(db, kind)
        if record and found is not None and found["tenant_id"] == record["tenant_id"] \
                and found["industry"] == record["profession"]:
            return
        if record is None and found is None:
            return
    except ValueError:
        pass
    raise TenantError(_WRONG_DATA)


def pending_registration(root, pending) -> tuple[bool, bool]:
    """Return whether the device slot and final record exist for this exact pending registration."""
    if pending is None or tenant_record.read(root / PENDING) != pending:
        raise TenantError(_WRONG_DATA)
    installed = tenant_record.read(root / NAME)
    if installed is not None and installed != pending:
        raise TenantError(INVALID)
    directory = tenant_record.device_directory(root)
    if directory is not None and installed is None:
        # Check ownership and mode before interpreting an absent installation
        # as unfinished. A dangling link still requires strict verification.
        try:
            slot = tenant_record._device_slot(directory)
            if slot is None:
                return False, False
            slot.lstat()
        except FileNotFoundError:
            return False, False
        except OSError:
            raise TenantError(INVALID) from None
    tenant_record.check_device(root, pending)
    return True, installed is not None


def verify_pending_database(root, path, db, kind, pending):
    """Recheck a resumed legacy backup only while completing this exact initial enrollment."""
    if path != (root / "data" / (kind + ".db")).resolve():
        raise TenantError(_WRONG_DATA)
    reserved, installed = pending_registration(root, pending)
    # No marks can precede the slot. Every mark must precede the final registration.
    if ((not reserved and tenant_database.read(db, kind) is not None)
            or (installed and not tenant_database.verify(db, kind, pending["tenant_id"], pending["profession"]))):
        raise TenantError(_WRONG_DATA)
    _check_old(db, kind, pending, require_profile=_populated_file(root / "data/homecare.db"))


def _root_for(path):
    path = Path(path).absolute()
    folder = path.parent
    if folder.name == "snapshots":
        folder = folder.parent
    if folder.name in ("data", "shared"):
        return folder.parent
    return None


def validate_database_path(root, path):
    """Manual collection may not borrow another installation's ledger for this login."""
    root = Path(root).absolute()
    location = Path(path).absolute()
    owner = _root_for(location.resolve())
    if binding_required(root):
        if (location != root / "data" / "ledger.db"
                or location.is_symlink() or location.parent.is_symlink()):
            raise TenantError(_WRONG_DATA)
    elif owner is not None and owner != root and binding_required(owner):
        raise TenantError(_WRONG_DATA)


def _identity(root):
    record = _record(Path(root))
    return (record["tenant_id"], record["profession"]) if record else (None, None)


def opening(path, db, kind, *, create=False):
    """Validate an application's live database before migration, or return the identity to mark a new one.

    The pair is ``(tenant id, profession)`` from the office record; the marker's industry must match
    the record's profession exactly, and an enabled-module list never enters the comparison."""
    import mcs_util
    root = _root_for(path)
    current = Path(mcs_util.HOME)
    ident, industry = _identity(current)
    if root is not None and current != root:
        assigned, assigned_industry = _identity(root)
        if assigned is not None:
            if ident is not None and (assigned != ident or assigned_industry != industry):
                raise TenantError(_WRONG_DATA)
            ident, industry = assigned, assigned_industry
    if ident is None and root is None:
        return None
    if ident is not None and create and not db.execute("PRAGMA main.page_count").fetchone()[0]:
        return ident, industry
    try:
        assigned = tenant_database.marker(db, kind)
    except ValueError:
        raise TenantDatabaseError(_WRONG_DATA) from None
    if assigned is None and ident is None:
        return None
    if (assigned is None or ident is None
            or assigned["tenant_id"] != ident or assigned["industry"] != industry):
        raise TenantDatabaseError(_WRONG_DATA)
    return None
