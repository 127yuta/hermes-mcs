"""Open the home-care database and apply the core's and each enabled module's forward-only migrations."""
from __future__ import annotations

from contextlib import closing, contextmanager, nullcontext
import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import time
from pathlib import Path

_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
_SHIPPED_PATH = re.compile(r"^mcs/homecare/([a-z0-9_]+)/migrations/([^/]+)$")
FOUNDATION = "0001_foundation.sql"
_CACHE_LOCK = threading.Lock()
_MIGRATIONS_CACHE: dict[Path, tuple[tuple[int, str, str, str], ...]] = {}
_VERIFIED_FILES: set[tuple[str, int, int]] = set()
_MIGRATED_DBS: set[tuple] = set()


def default_path(root) -> Path:
    """Where a site keeps its ledger: ``<MCS_ROOT>/data/homecare.db``, the one place backups are to look for it."""
    return Path(root) / "data" / "homecare.db"


class Conflict(ValueError):
    """The record changed since the client read it; the client keeps its input and reloads."""


def in_values(values):
    """SQL and bindings inside IN (...) for checked IDs or keys, keeping even a large set to one parameter."""
    if len(values) == 1:
        return "?", tuple(values)
    return "SELECT value FROM json_each(?)", (json.dumps(tuple(values)),)


def escape_like(text):
    """The search text as a LIKE literal: `%`, `_` and the escape char itself must never act as wildcards.

    Every clause the result is embedded in needs ``ESCAPE '\\'`` so the backslashes read as escapes.
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _compiled_migrations(folder) -> tuple[tuple[int, str, str, str], ...]:
    """Read the current bytes every time. Only reuse SQL whose name and digest still match."""
    if folder is None or not folder.is_dir():
        return ()
    entries = [(int(match[1]), name) for name in sorted(os.listdir(folder)) if (match := _NAME.match(name))]
    if [number for number, _ in entries] != list(range(1, len(entries) + 1)):
        raise RuntimeError(f"homecare migrations must be numbered 0001.. without gaps: {folder}")
    cache_key = folder.resolve()
    with _CACHE_LOCK:
        cached = _MIGRATIONS_CACHE.get(cache_key, ())
    compiled_list = []
    for number, name in entries:
        with open(os.path.join(folder, name), "rb", buffering=0) as source:
            raw = source.read()
        digest = hashlib.sha256(raw).hexdigest()
        previous = cached[number - 1] if number <= len(cached) else None
        if previous and previous[1] == name and previous[3] == digest:
            compiled_list.append(previous)
        else:
            compiled_list.append((number, name, raw.decode("utf-8"), digest))
    compiled = tuple(compiled_list)
    if cached == compiled:
        return cached
    with _CACHE_LOCK:
        if len(_MIGRATIONS_CACHE) >= 64:
            _MIGRATIONS_CACHE.clear()
        _MIGRATIONS_CACHE[cache_key] = compiled
    return compiled


def _migration_plan(modules) -> tuple:
    """Freeze one set of files per connection for the cache lookup, database checks and application."""
    return tuple((module.name, _compiled_migrations(module.migrations)) for module in modules)


def _migration_signature(plan) -> tuple:
    return tuple((module, tuple((num, name, digest) for num, name, _sql, digest in entries))
                 for module, entries in plan)


def _file_identity(path: Path) -> tuple[str, int, int, int, int, int, int] | None:
    # Content, not just the file slot: a ledger migrated forward by a newer process must miss the
    # migrated-cache below, or the "newer than this code" refusal itself would be skipped. In WAL
    # mode the write lands in the sidecar and the main file keeps its stamp until a checkpoint,
    # so the sidecar's stamp is part of the content. An ordinary write never touches
    # schema_migrations, but the file cannot say which rows changed; re-verifying is a few small
    # reads and the safe direction, while a stale pass is the corruption this cache exists to catch.
    resolved = path.resolve()
    try:
        st = resolved.stat()
    except OSError:
        return None
    if st.st_size <= 0:
        return None
    try:
        wal = resolved.with_name(resolved.name + "-wal").stat()
        wal_key = (wal.st_mtime_ns, wal.st_size)
    except OSError:
        wal_key = (0, 0)
    return (str(resolved), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size) + wal_key


def _is_migrated(path: Path, module_sig: tuple) -> bool:
    file_key = _file_identity(path)
    if file_key is None:
        return False
    with _CACHE_LOCK:
        return (file_key, module_sig) in _MIGRATED_DBS


def _record_migrated(path: Path, module_sig: tuple) -> None:
    file_key = _file_identity(path)
    if file_key is None:
        return
    has_core = any(name == "core" and bool(items) for name, items in module_sig)
    with _CACHE_LOCK:
        if has_core:
            if len(_VERIFIED_FILES) >= 128:
                _VERIFIED_FILES.clear()
            _VERIFIED_FILES.add(file_key[:3])
        if len(_MIGRATED_DBS) >= 128:
            _MIGRATED_DBS.clear()
        _MIGRATED_DBS.add((file_key, module_sig))


def migrations(folder) -> list[tuple[int, str, str]]:
    """A module's ``NNNN_name.sql`` files; a module without a folder has none yet."""
    return [(number, name, sql) for number, name, sql, _digest in _compiled_migrations(folder)]


def verified_backup_versions(db) -> dict[str, int] | None:
    """Check the backup against all installed module definitions, including inactive modules.

    Every table a backup inventory counts must exist exactly when its introducing migration is applied."""
    import homecare_backup_tables
    import homecare_catalog
    from homecare_modules import CORE

    versions = verified_migration_versions(db, (CORE, *homecare_catalog.AVAILABLE.values()))
    if versions is None:
        return None
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if any((table in tables) != (versions.get(module, 0) >= introduced)
           for table, (module, introduced) in homecare_backup_tables.TABLES.items()):
        return None
    return versions


def verified_migration_versions(db, modules, *, require_current=()) -> dict[str, int] | None:
    """Validate all shipped histories and, for live jobs, require their enabled schemas in full."""
    shipped = dict(_migration_signature(_migration_plan(modules)))
    versions = recorded_versions(db, shipped)
    if versions is None or any(name not in shipped or versions.get(name, 0) != len(shipped[name])
                               for name in require_current):
        return None
    return versions


def shipped_migrations(files) -> dict[str, list[tuple[int, str, str]]]:
    """``{module: [(number, name, sha256)]}`` for another version's ``(repository path, bytes)`` files."""
    shipped = {}
    for path, raw in files:
        match = _SHIPPED_PATH.match(path)
        name = match and _NAME.match(match.group(2))
        if name:
            shipped.setdefault(match.group(1), []).append(
                (int(name.group(1)), name.group(0), hashlib.sha256(raw).hexdigest()))
    for module, entries in shipped.items():
        entries.sort()
        if [number for number, _name, _digest in entries] != list(range(1, len(entries) + 1)):
            raise ValueError(f"homecare migrations have gaps: {module}")
    return shipped


def recorded_versions(db, shipped) -> dict[str, int] | None:
    """The applied number per module when the record is an unbroken prefix of ``shipped``, otherwise None."""
    versions = {}
    for module, number, name, digest in db.execute(
            "SELECT module,number,name,sha256 FROM schema_migrations ORDER BY module,number"):
        known = shipped.get(module, ())
        if type(number) is not int or number != versions.get(module, 0) + 1 or number > len(known):
            return None
        if (number, name, digest) != known[number - 1]:
            return None
        versions[module] = number
    return versions if "core" in versions else None


def _require_new_map_file(path, fd):
    """The reserved empty map inode must still be alone, with no SQLite sidecar to replay."""
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size or not os.path.samestat(info, path.lstat())
            or any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm"))):
        raise ValueError("invalid map staging file")


def connect(path, modules, *, migrate=True, existing_only=False, timeout=10, enrollment=None,
            create_map=False) -> sqlite3.Connection:
    """A connection migrated for ``modules`` (core first); applied migrations must be byte-identical.

    With ``migrate=False`` the file opens bare: no schema is written, so callers that only need the
    write lock (never rows) can share this opener without depending on the module registry.
    Use existing_only with migrate=False to refuse creation even if the file vanishes during open.
    create_map only builds a new public road graph. It never accepts an existing file.
    """
    # The release checker imports the migration parser without the application's import path.
    import mcs_tenant
    import tenant_database

    path = Path(path)
    if create_map:
        from safe_io import create_exclusive, fdopen_owned

        if migrate or modules or existing_only or enrollment is not None:
            raise ValueError("a new map cannot open or migrate a ledger")
        if path.suffix != ".sqlite":
            if os.path.lexists(path):
                raise FileExistsError(path)
            raise ValueError("invalid map path")
        with fdopen_owned(create_exclusive(path), "wb") as staging:
            _require_new_map_file(path, staging.fileno())
            db = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=timeout)
            try:
                _require_new_map_file(path, staging.fileno())
                if db.execute("PRAGMA page_count").fetchone()[0]:
                    raise ValueError("nonempty map staging database")
                db.execute("PRAGMA temp_store=MEMORY")
            except BaseException:
                db.close()
                raise
            return db
    if enrollment is not None and (not existing_only or migrate):
        raise ValueError("enrollment requires an existing, unmigrated connection")
    existed = path.exists()
    if existing_only:
        if migrate:
            raise ValueError("existing_only requires migrate=False")
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError("missing homecare database")
        _require_homecare_file(path, timeout=timeout)
    elif not existed:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    else:
        _require_homecare_file(path)
    plan = _migration_plan(modules) if migrate else ()
    module_sig = _migration_signature(plan)
    already_migrated = existed and migrate and _is_migrated(path, module_sig)
    database = path.absolute().as_uri() + "?mode=rw" if existing_only else str(path)
    db = sqlite3.connect(database, uri=existing_only, isolation_level=None, timeout=timeout)
    try:
        db.row_factory = sqlite3.Row
        # A migration cache hit says nothing about which office may open this connection.
        create = migrate and not already_migrated and db.execute("PRAGMA page_count").fetchone()[0] == 0
        if enrollment is not None:
            db.execute("BEGIN IMMEDIATE")
            mcs_tenant.verify_enrollment(path, db, "homecare", enrollment)
            tenant_id = None
        else:
            tenant_id = mcs_tenant.opening(path, db, "homecare", create=create)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA cache_size=-8000")
        if migrate:
            if not already_migrated:
                # Only a new database needs a writer transaction around both schema and binding.
                with transaction(db) if tenant_id is not None else nullcontext():
                    _migrate(db, plan)
                    if tenant_id is not None:
                        tenant_database.bind(db, "homecare", tenant_id)
                # Only once the file has proved itself a home-care database by migrating cleanly.
                db.execute("PRAGMA journal_mode=WAL")
                _record_migrated(path, module_sig)
            db.execute("PRAGMA synchronous=FULL")
    except BaseException:
        db.close()
        raise
    return db


def connect_readonly(path) -> sqlite3.Connection:
    """A read-only connection for a job outside the resident server: it never migrates or writes, and waits about 1 s at most."""
    import mcs_tenant

    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, isolation_level=None, timeout=1)
    try:
        db.row_factory = sqlite3.Row
        mcs_tenant.opening(path, db, "homecare")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA cache_size=-8000")
    except BaseException:
        db.close()
        raise
    return db


def _has_foundation(db):
    return db.execute("SELECT 1 FROM schema_migrations WHERE module='core' AND number=1 AND name=?",
                      (FOUNDATION,)).fetchone() is not None


@contextmanager
def locked_existing(path, *, timeout):
    """Hold a writer reservation for a read-only check through the caller's receipt transaction."""
    path = Path(path)
    before = path.stat()
    with closing(connect(path, (), migrate=False, existing_only=True, timeout=timeout)) as db:
        # A WAL reader alone would allow another writer between the check and the receipt.
        db.execute("BEGIN IMMEDIATE")
        db.execute("PRAGMA query_only=ON")
        if not os.path.samestat(before, path.stat()) or not _has_foundation(db):
            raise ValueError("homecare database changed")
        yield db


def _require_homecare_file(path, *, timeout=5):
    """Look before writing: any other SQLite file (a snapshot, the ledger) is left byte-for-byte as it was."""
    resolved = path.resolve()
    try:
        st = resolved.stat()
    except OSError:
        st = None
    file_key = (str(resolved), st.st_dev, st.st_ino) if st is not None and st.st_size > 0 else None
    if file_key is not None:
        with _CACHE_LOCK:
            if file_key in _VERIFIED_FILES:
                return
    probe = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, timeout=timeout)
    try:
        tables = {row[0] for row in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # A table merely named schema_migrations is not enough: the core's first migration must be recorded.
        founded = "schema_migrations" in tables and _has_foundation(probe)
    except sqlite3.DatabaseError as error:
        raise RuntimeError(f"not a homecare database: {path}") from error
    finally:
        probe.close()
    if tables and not founded:
        raise RuntimeError(f"not a homecare database: {path}")
    if founded and file_key is not None:
        with _CACHE_LOCK:
            if len(_VERIFIED_FILES) >= 128:
                _VERIFIED_FILES.clear()
            _VERIFIED_FILES.add(file_key)


def _migrate(db, plan):
    # An up-to-date ledger is only read: a request that opens it never queues behind a writer.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone() \
            and not _apply(db, plan, write=False):
        return
    with transaction(db):
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (module TEXT NOT NULL, number INTEGER NOT NULL, "
                   "name TEXT NOT NULL, sha256 TEXT NOT NULL, applied_at REAL NOT NULL, PRIMARY KEY(module, number))")
        _apply(db, plan, write=True)


def _apply(db, plan, *, write) -> int:
    """Check every applied migration is unchanged; apply the missing ones when ``write``. Returns how many were missing."""
    all_applied: dict[str, dict[int, sqlite3.Row]] = {}
    for row in db.execute("SELECT module, number, sha256 FROM schema_migrations"):
        all_applied.setdefault(row["module"], {})[row["number"]] = row
    missing = 0
    for module, known in plan:
        applied = all_applied.get(module, {})
        if applied and max(applied) > len(known):
            raise RuntimeError(f"homecare database is newer than this code: {module}")
        for number, name, sql, digest in known:
            if number in applied:
                if applied[number]["sha256"] != digest:
                    raise RuntimeError(f"applied homecare migration changed: {module}/{name}")
                continue
            missing += 1
            if write:
                for statement in _statements(sql):
                    db.execute(statement)
                db.execute("INSERT INTO schema_migrations VALUES(?,?,?,?,?)",
                           (module, number, name, digest, time.time()))
    return missing


def _statements(sql):
    statement = ""
    for line in sql.splitlines(keepends=True):
        if line.lstrip().startswith("--"):
            continue
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""
    if statement.strip():
        raise RuntimeError("incomplete homecare migration statement")


def audit(db, actor, kind, entity_id, before, after):
    """Audit a write by a staff member; a row names exactly one staff actor, so a system code is never one."""
    if type(actor) is not int:
        raise ValueError("actor_required")
    db.execute("INSERT INTO audit_events(at,actor_staff_id,kind,entity_id,before_json,after_json) VALUES(?,?,?,?,?,?)",
               (time.time(), actor, kind, entity_id,
                None if before is None else json.dumps(before, ensure_ascii=False, sort_keys=True),
                None if after is None else json.dumps(after, ensure_ascii=False, sort_keys=True)))


def system_audit(db, registry, system, kind, entity_id, before, after, source=None):
    """Audit a write by a declared non-human actor allowed to write ``kind``, never by a synthetic staff member."""
    registry.system_actor(system, kind)
    db.execute("INSERT INTO audit_events(at,actor_staff_id,kind,entity_id,before_json,after_json,system_code,source_json) "
               "VALUES(?,NULL,?,?,?,?,?,?)",
               (time.time(), kind, entity_id,
                None if before is None else json.dumps(before, ensure_ascii=False, sort_keys=True),
                None if after is None else json.dumps(after, ensure_ascii=False, sort_keys=True),
                system, None if source is None else json.dumps(source, ensure_ascii=False, sort_keys=True)))


@contextmanager
def read_snapshot(db):
    """One read transaction, so a page of records and their lines come from the same ledger state."""
    db.execute("BEGIN")
    try:
        yield db
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")


@contextmanager
def transaction(db):
    """BEGIN IMMEDIATE … COMMIT, rolled back on any error. Inside an open transaction the block joins it —
    the outermost block commits or rolls back the whole, so a batching caller and its operations stay atomic."""
    if db.in_transaction:
        yield db
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        # Deferred constraints and storage errors may surface only at commit.
        db.execute("COMMIT")
    except BaseException:
        # A statement with ON CONFLICT ROLLBACK can already have ended it.
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
