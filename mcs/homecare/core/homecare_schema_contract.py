"""The schema contract of the home-care database: every table's classification and the invariant lint (#935).

Every table a migration creates belongs to exactly one kind, declared in the owning module's ``tables``:

- ``mutable_root``: a versioned, audited entity. Requires ``version INTEGER NOT NULL``,
  ``created_at REAL NOT NULL`` and ``updated_at REAL NOT NULL``, plus a non-empty audit policy.
- ``child``: rows owned by a parent entity; the parent's version and audit cover them.
  Must reference at least one other table.
- ``append_only``: written once and never updated or deleted; guarded by abort triggers
  on update and delete. Revision sequence numbers are fine — no ``version`` column is required.
- ``projection``: derived or operational state (current locations, sync cursors, queues).
  Rebuildable or transient; carries no column or audit contract.
- ``audit``: the operational audit trail itself; the same trigger contract as ``append_only``.

``lint_tables`` inspects a migrated database, so ALTERs and rebuild migrations are seen in their
final shape. Violations name the rule and how to fix or legitimately exempt it: a table that deviates
for a reason records the rule id in ``allow`` with a ``note`` saying why, which keeps the exceptions
visible instead of silently weakening the contract.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

MUTABLE_ROOT = "mutable_root"
CHILD = "child"
APPEND_ONLY = "append_only"
PROJECTION = "projection"
AUDIT = "audit"
KINDS = (MUTABLE_ROOT, CHILD, APPEND_ONLY, PROJECTION, AUDIT)

# Rule ids a table may record in ``allow`` (with a ``note``) when it legitimately deviates.
RULES = (
    "mutable_root.version",
    "mutable_root.created_at",
    "mutable_root.updated_at",
    "append_only.update_guard",
    "append_only.delete_guard",
    "child.foreign_key",
    "foreign_key.target",
    "naming.index",
)

# Tables created by the opener rather than by module migrations, and SQLite's own bookkeeping.
META_TABLES = {"schema_migrations", "sqlite_sequence"}

_TRIGGER_EVENT = re.compile(r"create\s+trigger\s+\S+\s+(?:before|after)\s+(update|delete|insert)", re.IGNORECASE)
_CREATE_TABLE = re.compile(r"create\s+table\s+(if\s+not\s+exists\s+)?[\"'\[]?(\w+)", re.IGNORECASE)
_REBUILD_LEFTOVER = re.compile(r"(_v\d+|_new|_old|_backup|_tmp)$")


@dataclass(frozen=True)
class Table:
    """One table's classification; ``audit`` states the mutable root's audit policy in plain words.

    ``allow`` lists the rule ids this table is exempt from and ``note`` says why — an exemption
    without a reason is a contract violation, because the next table should copy neither.
    """
    kind: str
    audit: str = ""
    allow: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"unknown table kind: {self.kind}")
        unknown = [rule for rule in self.allow if rule not in RULES]
        if unknown:
            raise ValueError(f"unknown rule ids in allow: {unknown}")
        if self.allow and not self.note.strip():
            raise ValueError("an exempted table must carry a note saying why")
        if self.kind == MUTABLE_ROOT and not self.audit.strip():
            raise ValueError("a mutable_root must state its audit policy")


def _ascii_fold(name: str) -> str:
    """SQLite compares identifiers ASCII-case-insensitively only: non-ASCII bytes compare exactly,
    so folding must not touch them (``str.lower`` would fold É onto é, which SQLite treats as distinct)."""
    return name.encode("utf-8").lower().decode("utf-8")


def _columns(db, table):
    return {row["name"]: row for row in db.execute(f"PRAGMA table_info({table})")}


def _column_check(columns, name, type_name):
    """None when the column is present with the type and NOT NULL; a description of the defect otherwise."""
    column = columns.get(name)
    if column is None:
        return "missing"
    defects = []
    if column["type"].upper() != type_name:
        defects.append(f"type {column['type']!r} instead of {type_name}")
    if not column["notnull"]:
        defects.append("nullable")
    return ", ".join(defects) if defects else None


def _guards(db, table):
    """The update/delete abort-trigger coverage of one table, parsed from the applied schema.

    A guard whose head carries a WHEN clause is partial: it protects the columns it names
    and lets the rest change, so the table is not immutable in the strict sense.
    """
    update = delete = partial_update = partial_delete = False
    for row in db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)):
        sql = row["sql"] or ""
        event = _TRIGGER_EVENT.search(sql)
        if event is not None and "RAISE" in sql.upper():
            head = re.split(r"\bbegin\b", sql, flags=re.IGNORECASE)[0]
            if event.group(1).lower() == "update":
                update = True
                partial_update = partial_update or "when" in head.lower()
            elif event.group(1).lower() == "delete":
                delete = True
                partial_delete = partial_delete or "when" in head.lower()
    return update, delete, partial_update, partial_delete


def _fix(rule_id, table_name):
    """The remediation guidance each violation ends with."""
    if rule_id.startswith("mutable_root."):
        return (f"add the column in a new migration, reclassify {table_name} if it is not a versioned entity, "
                f"or record allow=(\"{rule_id}\",) with a note if it legitimately lacks it")
    if rule_id.startswith("append_only."):
        return (f"add the guarding trigger in a new migration, reclassify {table_name} if rows do change, "
                f"or record allow=(\"{rule_id}\",) with a note")
    if rule_id == "child.foreign_key":
        return (f"declare the reference in a new migration, reclassify {table_name}, "
                f"or record allow=(\"{rule_id}\",) with a note")
    return f"rename in a new migration or record allow=(\"{rule_id}\",) with a note"


def lint_tables(db, modules) -> list[str]:
    """Contract violations of a migrated home-care database, as guidance-carrying messages.

    ``modules`` is the registry's module tuple (core first). Every table in the database must be
    registered in exactly one module's ``tables``, and every registered table must exist.
    """
    violations = []
    declared: dict[str, tuple[object, Table]] = {}
    for module in modules:
        for name, table in module.tables.items():
            if name in declared:
                violations.append(
                    f"{name}: declared by both {declared[name][0].name} and {module.name}; "
                    "a table has exactly one owning module")
            else:
                declared[name] = (module, table)
        if module.name != "core":
            unprefixed = [name for name in module.tables if not name.startswith(module.name + "_")]
            for name in unprefixed:
                violations.append(
                    f"{module.name}.{name}: tables of a non-core module must be named {module.name}_*; "
                    "rename the table or move its declaration")
    present = {row["name"] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")} - META_TABLES
    for name in sorted(present - set(declared)):
        violations.append(
            f"{name}: not registered in any module's tables declaration; register it in the owning module "
            f"as one of {'/'.join(KINDS)} (see homecare_schema_contract.py)")
    for name in sorted(set(declared) - present):
        violations.append(
            f"{name}: registered in {declared[name][0].name}'s tables but absent from the database; "
            "remove the registration or add the migration that creates it")
    for name in sorted(present & set(declared)):
        module, table = declared[name]
        if _REBUILD_LEFTOVER.search(name):
            violations.append(
                f"{name}: looks like a rebuild leftover; rebuild migrations must drop or rename their "
                "temporary tables so the final schema carries none")
        allowed = set(table.allow)
        columns = _columns(db, name)
        if table.kind == MUTABLE_ROOT:
            for rule, column, type_name in (("mutable_root.version", "version", "INTEGER"),
                                            ("mutable_root.created_at", "created_at", "REAL"),
                                            ("mutable_root.updated_at", "updated_at", "REAL")):
                defect = _column_check(columns, column, type_name)
                if defect is not None and rule not in allowed:
                    violations.append(
                        f"{name} (mutable_root): {column} {defect}; {_fix(rule, name)}")
        if table.kind in (APPEND_ONLY, AUDIT):
            update, delete, partial_update, partial_delete = _guards(db, name)
            if not update and "append_only.update_guard" not in allowed:
                violations.append(
                    f"{name} ({table.kind}): no abort trigger guards updates; "
                    f"{_fix('append_only.update_guard', name)}")
            if not delete and "append_only.delete_guard" not in allowed:
                violations.append(
                    f"{name} ({table.kind}): no abort trigger guards deletes; "
                    f"{_fix('append_only.delete_guard', name)}")
            if (partial_update or partial_delete) and not table.note.strip():
                violations.append(
                    f"{name} ({table.kind}): a guard is conditional (WHEN), so some columns may change; "
                    "document which columns remain mutable in the table's note")
        foreign_keys = list(db.execute(f"PRAGMA foreign_key_list({name})"))
        if table.kind == CHILD and "child.foreign_key" not in allowed:
            if not foreign_keys:
                violations.append(
                    f"{name} (child): references no other table; {_fix('child.foreign_key', name)}")
        if "foreign_key.target" not in allowed:
            lowered = {_ascii_fold(table_name) for table_name in present} | {_ascii_fold(meta) for meta in META_TABLES}
            for reference in foreign_keys:
                target = reference["table"]
                if _ascii_fold(target) not in lowered:
                    violations.append(
                        f"{name}: foreign key references {target}, which is absent from the schema; "
                        "fix the reference or create the referenced table first")
        if "naming.index" not in allowed:
            for index in db.execute(f"PRAGMA index_list({name})"):
                index_name = index["name"]
                if index_name.startswith("sqlite_"):
                    continue
                if not index_name.startswith(name + "_"):
                    violations.append(
                        f"{name}: index {index_name} is not named {name}_*; {_fix('naming.index', name)}")
    return violations


def lint_migration_files(modules) -> list[str]:
    """Static migration-file violations: masking clauses and tables created more than once.

    Migrations deliberately avoid ``IF NOT EXISTS``: a table created twice is a mistake the
    database must refuse, not silently skip. The final shape is linted by ``lint_tables``;
    these checks scan the files as written.

    A rebuild goes through a temporary table. When rows of another table reference the rebuilt one, renaming
    a filled temporary table fails the foreign key check, deferred or not. The core's 0071 sets
    ``PRAGMA defer_foreign_keys=ON``, puts the rows aside, renames the empty table into place and copies the
    rows back.
    """
    from homecare_store import _compiled_migrations  # the same bytes the opener applies

    violations = []
    created: dict[str, str] = {}
    for module in modules:
        for number, name, sql, _digest in _compiled_migrations(module.migrations):
            for match in _CREATE_TABLE.finditer(sql):
                clause, table = match.groups()
                origin = f"{module.name}/{name}"
                if clause:
                    violations.append(
                        f"{origin}: CREATE TABLE IF NOT EXISTS masks a double-creation mistake; "
                        "drop the clause so a repeated creation fails")
                if table in created and not _REBUILD_LEFTOVER.search(table):
                    violations.append(
                        f"{origin}: {table} is also created in {created[table]}; a table is created "
                        "exactly once — rebuild through a temporary table and DROP/RENAME instead; if other rows "
                        "reference it, set PRAGMA defer_foreign_keys=ON, rename it empty and copy the rows back "
                        "(core 0071)")
                else:
                    created.setdefault(table, origin)
    return violations


def schema_dump(db) -> list[tuple]:
    """The database's shape as ordered rows — fresh-install and stepwise-upgraded ledgers must agree."""
    return [tuple(row) for row in db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name, type")]
