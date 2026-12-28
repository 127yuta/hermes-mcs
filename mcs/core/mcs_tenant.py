"""Bind a pharmacy installation once. Staff, provider settings and the office display name are independent."""
from __future__ import annotations

from contextlib import ExitStack, closing
import os
from pathlib import Path
import secrets
import sqlite3

import safe_io
import tenant_database
import tenant_record
from tenant_record import CHANGED, INVALID, NAME, PENDING, TenantError, login_digest

_DB_FILES = (("ledger", "ledger.db"), ("homecare", "homecare.db"))
_WRONG_DATA = "この事業所の台帳と確認できません。初期設定と台帳の組み合わせを確認してください。"
_INTERRUPTED = "事業所の初期設定が途中です。同じアカウントで初期設定を完了してください。"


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


def _account(cfg):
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


def _check(record, cfg, *, confirm=False):
    import mcs_config
    uid = _account(cfg)
    modules, error = mcs_config.homecare_module_list(cfg.get("homecare", {}))
    if (error or modules != [record["profession"]] or (confirm and uid is None)
            or record["login_sha256"] != login_digest(cfg.get("mcs_login_id"), record["tenant_id"])
            or record["account_id"] != uid and not (confirm and record["account_id"] is None)):
        raise TenantError(CHANGED)


def validate_config(root, cfg):
    """Recheck the merged settings before using the shared MCS identity."""
    record = _record(Path(root))
    if record:
        _check(record, cfg)


def restore_confirmed_id(root, cfg):
    """Resume setup after a confirmed id was pinned just before a failed config save.

    Only the already approved value for the same login can fill a missing field.
    Never replace a value supplied by the operator or by the legacy alias.
    """
    if ("mcs_account_user_id" in cfg or not isinstance(cfg.get("stamps", {}), dict)
            or "account_user_id" in cfg.get("stamps", {})):
        return False
    root = Path(root)
    record = tenant_record.read(root / NAME)
    if record is None or record["account_id"] is None:
        return False
    tenant_record.check_device(root, record)
    repaired = {**cfg, "mcs_account_user_id": record["account_id"]}
    _check(record, repaired)
    cfg.update(repaired)
    return True


def validate_change(root, before, after, *, confirm=False):
    """Called before side effects and again under the configuration edit lock."""
    root = Path(root)
    pending = tenant_record.read(root / PENDING)
    if pending is not None:
        _check(pending, after)
        return
    record = _record(root)
    if record:
        _check(record, after, confirm=confirm)
        return
    # Existing installations keep their working account. In particular, a
    # configuration edit must not replace it just before the first enrollment.
    old_login = before.get("mcs_login_id")
    if isinstance(old_login, str) and old_login.strip():
        new_login = after.get("mcs_login_id")
        if not isinstance(new_login, str) or old_login.strip() != new_login.strip():
            raise TenantError(CHANGED)
    previous = _account(before)
    if previous is not None and previous != _account(after):
        raise TenantError(CHANGED)


def _check_old(db, kind, record, *, require_profile=False):
    existing = tenant_database.read(db, kind)
    if existing is not None:
        if existing != record["tenant_id"]:
            raise TenantError(_WRONG_DATA)
    elif not tenant_database.check_legacy(db, kind, record["account_id"], require_profile=require_profile):
        raise TenantError(_WRONG_DATA)


def _candidates(root, record):
    """Reject an unrelated pair before writing an enrollment intent."""
    sources = {}
    if (root / "data").is_symlink():
        raise TenantError(_WRONG_DATA)
    for kind, filename in _DB_FILES:
        path = root / "data" / filename
        if not os.path.lexists(path):
            continue
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise TenantError(_WRONG_DATA)
        if not path.stat().st_size:
            continue
        sources[kind] = path
    if "homecare" in sources and "ledger" not in sources:
        raise TenantError(_WRONG_DATA)
    for kind, path in sources.items():
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            _check_old(db, kind, record, require_profile="homecare" in sources)
    return sources


def preflight(root, before, cfg):
    """Reject an unverifiable legacy pair before init stores credentials or prepares channels."""
    root = Path(root)
    validate_change(root, before, cfg)
    login = cfg.get("mcs_login_id")
    if not isinstance(login, str) or not login.strip() or tenant_record.read(root / NAME):
        return
    record = tenant_record.read(root / PENDING)
    try:
        # A previous interrupted registration is the only case in which either file may have a mark.
        _candidates(root, record or {"account_id": _account(cfg), "tenant_id": None})
    except TenantError:
        raise
    except (OSError, sqlite3.Error, ValueError):
        raise TenantError(_WRONG_DATA) from None


def verify_enrollment(path, db, kind, record):
    """Verify a locked source before either ledger opener permits the one-time registration."""
    root = path.parent.parent
    names = dict(_DB_FILES)
    if (not db.in_transaction or kind not in names or path != root / "data" / names[kind]
            or path.is_symlink() or path.parent.is_symlink() or path.stat().st_nlink != 1
            or not record or tenant_record.read(root / PENDING) != record or os.path.lexists(root / NAME)):
        raise TenantError(_WRONG_DATA)
    tenant_record.check_device(root, record)
    _check_old(db, kind, record, require_profile=(root / "data/homecare.db").exists())


def _bind_existing(root, record, sources, stack):
    """Each database owns its writer. Check both under reservation before marking either."""
    databases = {}
    if "ledger" in sources:
        import ledger
        databases["ledger"] = stack.enter_context(ledger.enrollment_writer(root, record))
    if "homecare" in sources:
        import homecare_store
        databases["homecare"] = stack.enter_context(closing(homecare_store.connect(
            sources["homecare"], (), migrate=False, existing_only=True, timeout=1, enrollment=record)))
    for kind, db in databases.items():
        tenant_database.bind(db, kind, record["tenant_id"])
    for db in databases.values():
        db.commit()


def enroll(root, cfg):
    """Publish once under the setup lock. A partial setup can resume only with the identical account."""
    root = Path(root)
    existing = tenant_record.read(root / NAME)
    pending = tenant_record.read(root / PENDING)
    if existing:
        tenant_record.check_device(root, existing)
        _check(existing, cfg)
        if pending is not None:
            if pending != existing:
                raise TenantError(INVALID)
            _finish(root)
        return
    if not pending:
        tenant_record.check_device(root, None)
        ident = secrets.token_hex(16)
        pending = {"schema_version": 1, "profession": "pharmacy", "tenant_id": ident,
                   "login_sha256": login_digest(cfg.get("mcs_login_id"), ident), "account_id": _account(cfg)}
    _check(pending, cfg)
    try:
        with ExitStack() as stack:
            if (root / "data").is_symlink():
                raise TenantError(_WRONG_DATA)
            if (root / "data").is_dir():
                import writer_lock
                lock = writer_lock.acquire_run_lock(str(root / "data" / "run.lock"))
                if lock is None:
                    raise TenantError("台帳を使用中です。処理が終わってから初期設定をやり直してください。")
                stack.callback(os.close, lock)
                if writer_lock.writer_blocked(root=root):
                    raise TenantError("更新または復元が保留中です。完了後に初期設定をやり直してください。")
            sources = _candidates(root, pending)
            if not os.path.lexists(root / PENDING):
                tenant_record.save(root / PENDING, pending, new=True)
            tenant_record.check_device(root, pending, reserve=True)
            _bind_existing(root, pending, sources, stack)
            tenant_record.save(root / NAME, pending, new=True)
            _finish(root)
    except TenantError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        raise TenantError(_WRONG_DATA) from None


def _finish(root):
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
        _check(record, cfg, confirm=True)
        uid = _account(cfg)
        if uid is None:
            raise TenantError(INVALID)
        if record["account_id"] is None:
            tenant_record.save(root / NAME, {**record, "account_id": uid}, new=False)


def verify_database(root, db, kind):
    """Check a restore source against the destination, never including it in the setup."""
    try:
        if tenant_database.read(db, kind) == tenant_id(root):
            return
    except ValueError:
        pass
    raise TenantError(_WRONG_DATA)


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


def opening(path, db, kind, *, create=False):
    """Validate an application's live database before migration, or return the id to mark a new database."""
    import mcs_util
    root = _root_for(path)
    current = Path(mcs_util.HOME)
    ident = tenant_id(current)
    if root is not None and current != root:
        assigned = tenant_id(root)
        if assigned is not None:
            if ident is not None and assigned != ident:
                raise TenantError(_WRONG_DATA)
            ident = assigned
    if ident is None:
        if root is not None and tenant_database.read(db, kind) is not None:
            raise TenantError(_WRONG_DATA)
        return None
    if create and not db.execute("PRAGMA main.page_count").fetchone()[0]:
        return ident
    if not tenant_database.verify(db, kind, ident):
        raise TenantError(_WRONG_DATA)
    return None
