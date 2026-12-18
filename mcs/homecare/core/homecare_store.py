"""Open the home-care database and apply the core's and each enabled module's forward-only migrations."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
FOUNDATION = "0001_foundation.sql"
_CACHE_LOCK = threading.Lock()
_MIGRATIONS_CACHE: dict[tuple, tuple[tuple[int, str, str, str], ...]] = {}
_VERIFIED_FILES: set[tuple[str, int, int]] = set()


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


def _compiled_migrations(folder) -> tuple[tuple[int, str, str, str], ...]:
    """``(number, name, sql, sha256)`` tuples verified from live file bytes and cached by SHA-256 digest."""
    if folder is None or not folder.is_dir():
        return ()
    entries = []
    for path in sorted(folder.iterdir()):
        match = _NAME.match(path.name)
        if match:
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            entries.append((int(match.group(1)), path, raw, digest))
    numbers = [num for num, _p, _r, _d in entries]
    if numbers != list(range(1, len(numbers) + 1)):
        raise RuntimeError(f"homecare migrations must be numbered 0001.. without gaps: {folder}")
    cache_key = (str(folder.resolve()), tuple((p.name, d) for _n, p, _r, d in entries))
    with _CACHE_LOCK:
        cached = _MIGRATIONS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    compiled = tuple(
        (number, path.name, raw.decode("utf-8"), digest)
        for number, path, raw, digest in entries
    )
    with _CACHE_LOCK:
        if len(_MIGRATIONS_CACHE) >= 64:
            _MIGRATIONS_CACHE.clear()
        _MIGRATIONS_CACHE[cache_key] = compiled
    return compiled


def migrations(folder) -> list[tuple[int, str, str]]:
    """A module's ``NNNN_name.sql`` files; a module without a folder has none yet."""
    return [(number, name, sql) for number, name, sql, _digest in _compiled_migrations(folder)]


def connect(path, modules, *, migrate=True) -> sqlite3.Connection:
    """A connection migrated for ``modules`` (core first); applied migrations must be byte-identical.

    With ``migrate=False`` the file opens bare: no schema is written, so callers that only need the
    write lock (never rows) can share this opener without depending on the module registry.
    """
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    else:
        _require_homecare_file(path)
    db = sqlite3.connect(str(path), isolation_level=None, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA cache_size=-8000")
        if migrate:
            _migrate(db, modules)
            # Only once the file has proved itself a home-care database by migrating cleanly.
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
    except BaseException:
        db.close()
        raise
    return db


def connect_readonly(path) -> sqlite3.Connection:
    """A read-only connection for a job outside the resident server: it never migrates or writes, and waits about 1 s at most."""
    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, isolation_level=None, timeout=1)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA cache_size=-8000")
    return db


def _require_homecare_file(path):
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
    probe = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
    try:
        tables = {row[0] for row in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # A table merely named schema_migrations is not enough: the core's first migration must be recorded.
        founded = "schema_migrations" in tables and probe.execute(
            "SELECT 1 FROM schema_migrations WHERE module='core' AND number=1 AND name=?",
            (FOUNDATION,)).fetchone() is not None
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


def _migrate(db, modules):
    # An up-to-date ledger is only read: a request that opens it never queues behind a writer.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone() \
            and not _apply(db, modules, write=False):
        return
    with transaction(db):
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (module TEXT NOT NULL, number INTEGER NOT NULL, "
                   "name TEXT NOT NULL, sha256 TEXT NOT NULL, applied_at REAL NOT NULL, PRIMARY KEY(module, number))")
        _apply(db, modules, write=True)


def _apply(db, modules, *, write) -> int:
    """Check every applied migration is unchanged; apply the missing ones when ``write``. Returns how many were missing."""
    all_applied: dict[str, dict[int, sqlite3.Row]] = {}
    for row in db.execute("SELECT module, number, sha256 FROM schema_migrations"):
        all_applied.setdefault(row["module"], {})[row["number"]] = row
    missing = 0
    for module in modules:
        applied = all_applied.get(module.name, {})
        known = _compiled_migrations(module.migrations)
        if applied and max(applied) > len(known):
            raise RuntimeError(f"homecare database is newer than this code: {module.name}")
        for number, name, sql, digest in known:
            if number in applied:
                if applied[number]["sha256"] != digest:
                    raise RuntimeError(f"applied homecare migration changed: {module.name}/{name}")
                continue
            missing += 1
            if write:
                for statement in _statements(sql):
                    db.execute(statement)
                db.execute("INSERT INTO schema_migrations VALUES(?,?,?,?,?)",
                           (module.name, number, name, digest, time.time()))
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
    """Audit an authorized system write, such as a pharmacy import, without inventing a staff identity."""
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
