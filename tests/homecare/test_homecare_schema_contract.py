"""The home-care schema contract (#935): table classification lint, migration file invariants,
and the fresh-install versus stepwise-upgrade schema equality test."""
from __future__ import annotations

import dataclasses
import sqlite3

import pytest

import homecare_modules
import homecare_schema_contract as contract
import homecare_store
from homecare_schema_contract import APPEND_ONLY, CHILD, MUTABLE_ROOT, PROJECTION, Table

import homecare_testkit

REGISTRY = homecare_testkit.REGISTRY


def bare_db():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def module_with(tables):
    return homecare_modules.Module("core", "共通", tables=tables)


# The central invariant: the real schema as migrated passes every rule without violations.

def test_the_migrated_schema_passes_the_contract_lint(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    try:
        assert contract.lint_tables(db, REGISTRY.modules) == []
    finally:
        db.close()


def test_migration_files_carry_no_masking_clause_or_double_creation():
    assert contract.lint_migration_files(REGISTRY.modules) == []


def test_recorded_migration_digests_match_the_current_files(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    try:
        recorded = {(row["module"], row["number"]): row["sha256"]
                    for row in db.execute("SELECT module, number, sha256 FROM schema_migrations")}
    finally:
        db.close()
    current = {}
    for module in REGISTRY.modules:
        for number, _name, _sql, digest in homecare_store._compiled_migrations(module.migrations):
            current[(module.name, number)] = digest
    assert recorded == current


# Fresh install versus stepwise upgrade: grouping of migration application must not shape the schema.

def _partial_module(module, count, folder):
    folder.mkdir(exist_ok=True)
    entries = homecare_store._compiled_migrations(module.migrations)
    for number, name, sql, _digest in entries[:count]:
        (folder / name).write_text(sql)
    return dataclasses.replace(module, migrations=folder), len(entries)


def test_fresh_install_and_stepwise_upgrade_produce_the_same_schema(tmp_path):
    fresh = homecare_store.connect(tmp_path / "fresh.db", REGISTRY.modules)
    try:
        fresh_shape = contract.schema_dump(fresh)
    finally:
        fresh.close()

    # Apply one migration per connection, core first as in production: grouping must not shape the schema.
    stepped_path = tmp_path / "stepped.db"
    core = REGISTRY.modules[0]
    expected = set()
    for module in REGISTRY.modules:
        folder = tmp_path / module.name
        folder.mkdir()
        partial = dataclasses.replace(module, migrations=folder)
        modules = [partial] if module is core else [core, partial]
        for number, name, sql, digest in homecare_store._compiled_migrations(module.migrations):
            (folder / name).write_text(sql, encoding="utf-8")
            expected.add((module.name, number, name, digest))
            db = homecare_store.connect(stepped_path, modules)
            try:
                # The next connection could silently catch up a skipped migration.
                assert not db.in_transaction
                rows = db.execute("SELECT module, number, name, sha256 FROM schema_migrations")
                assert {tuple(row) for row in rows} == expected
            finally:
                db.close()
    stepped = homecare_store.connect(stepped_path, REGISTRY.modules)
    try:
        stepped_shape = contract.schema_dump(stepped)
    finally:
        stepped.close()
    assert fresh_shape == stepped_shape


# Every released ledger upgrades in one step, all or nothing.

# One example per distinct set of released files. Patch versions in each range have the same schema.
RELEASED_COUNTS = {
    "v1.3.0–v1.3.2": {"core": 3, "pharmacy": 1},
    "v1.3.3–v1.3.6": {"core": 4, "pharmacy": 1},
    "v1.4.0–v1.4.3": {"core": 14, "pharmacy": 2},
    "v1.5.0": {"core": 50, "pharmacy": 27},
    "v1.5.1": {"core": 55, "pharmacy": 30},
    "v1.5.2": {"core": 66, "pharmacy": 48},
}


@pytest.mark.parametrize("release", RELEASED_COUNTS)
def test_a_released_ledger_upgrades_to_the_fresh_schema_or_not_at_all(tmp_path, release):
    fresh = homecare_store.connect(tmp_path / "fresh.db", REGISTRY.modules)
    try:
        fresh_shape = contract.schema_dump(fresh)
    finally:
        fresh.close()
    # その時代に同梱しなかった職種は件数を持たず、移行なしの状態から今回の版で新規に入る。
    released = [_partial_module(module, RELEASED_COUNTS[release].get(module.name, 0), tmp_path / f"released-{module.name}")[0]
                for module in REGISTRY.modules]
    path = tmp_path / "upgraded.db"
    db = homecare_store.connect(path, released)
    try:
        db.execute("INSERT INTO patients(name,phone,created_at,updated_at) VALUES('合成 患者','000',1,1)")
        db.execute("INSERT INTO pharmacy_prescriptions(patient_id,issued_on,created_at,updated_at) "
                   "VALUES(1,'2026-12-01',1,1)")
        db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id,position,drug_name,days) "
                   "VALUES(1,1,'合成薬',7)")
        released_shape = contract.schema_dump(db)
        released_rows = db.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
    finally:
        db.close()

    def check_history(db):
        rows = db.execute("SELECT p.name,r.issued_on,l.drug_name,l.days FROM patients p "
                          "JOIN pharmacy_prescriptions r USING(patient_id) "
                          "JOIN pharmacy_prescription_lines l USING(prescription_id)")
        assert [tuple(row) for row in rows] == [("合成 患者", "2026-12-01", "合成薬", 7)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    # A failure after the real pending migrations leaves the released ledger as it was.
    last = REGISTRY.modules[-1]
    broken, total = _partial_module(last, len(homecare_store._compiled_migrations(last.migrations)),
                                    tmp_path / "broken")
    (broken.migrations / f"{total + 1:04d}_broken.sql").write_text("INSERT INTO missing_table VALUES(1);\n")
    with pytest.raises(sqlite3.OperationalError):
        homecare_store.connect(path, [*REGISTRY.modules[:-1], broken])
    db = homecare_store.connect(path, released, migrate=False)
    try:
        assert contract.schema_dump(db) == released_shape
        assert db.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == released_rows
        check_history(db)
    finally:
        db.close()

    for _attempt in ("upgrade", "reapply"):
        db = homecare_store.connect(path, REGISTRY.modules)
        try:
            assert contract.schema_dump(db) == fresh_shape
            check_history(db)
            assert db.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == sum(
                len(homecare_store._compiled_migrations(module.migrations)) for module in REGISTRY.modules)
        finally:
            db.close()


# Violations fail with guidance: what to fix, reclassify, or record as a noted exemption.

def test_an_unregistered_table_is_reported_with_registration_guidance():
    db = bare_db()
    db.execute("CREATE TABLE mystery (id INTEGER PRIMARY KEY)")
    violations = contract.lint_tables(db, (module_with({}),))
    assert len(violations) == 1
    assert "mystery" in violations[0] and "register" in violations[0] and "mutable_root" in violations[0]


def test_a_registered_but_absent_table_is_reported():
    db = bare_db()
    violations = contract.lint_tables(db, (module_with({"ghost": Table(PROJECTION)}),))
    assert len(violations) == 1
    assert "ghost" in violations[0] and "absent" in violations[0]


def test_a_mutable_root_without_updated_at_is_reported_with_the_exemption_path():
    db = bare_db()
    db.execute("CREATE TABLE thing (thing_id INTEGER PRIMARY KEY, version INTEGER NOT NULL, "
               "created_at REAL NOT NULL)")
    violations = contract.lint_tables(db, (module_with({"thing": Table(MUTABLE_ROOT, audit="audited as thing.*")}),))
    assert len(violations) == 1
    assert "updated_at" in violations[0] and "mutable_root.updated_at" in violations[0] and "note" in violations[0]


def test_the_same_deviation_passes_when_recorded_with_a_note():
    db = bare_db()
    db.execute("CREATE TABLE thing (thing_id INTEGER PRIMARY KEY, version INTEGER NOT NULL, "
               "created_at REAL NOT NULL)")
    tables = {"thing": Table(MUTABLE_ROOT, audit="audited as thing.*",
                             allow=("mutable_root.updated_at",), note="legacy shape")}
    assert contract.lint_tables(db, (module_with(tables),)) == []


def test_an_append_only_table_without_guards_is_reported():
    db = bare_db()
    db.execute("CREATE TABLE events (event_id INTEGER PRIMARY KEY, at REAL NOT NULL)")
    violations = contract.lint_tables(db, (module_with({"events": Table(APPEND_ONLY)}),))
    assert len(violations) == 2
    assert any("update" in v and "append_only.update_guard" in v for v in violations)
    assert any("delete" in v and "append_only.delete_guard" in v for v in violations)


def test_an_append_only_table_with_partial_guards_reports_only_the_missing_one():
    db = bare_db()
    db.execute("CREATE TABLE events (event_id INTEGER PRIMARY KEY, at REAL NOT NULL)")
    db.execute("CREATE TRIGGER events_append_only_update BEFORE UPDATE ON events "
               "BEGIN SELECT RAISE(ABORT, 'append_only'); END")
    violations = contract.lint_tables(db, (module_with({"events": Table(APPEND_ONLY)}),))
    assert len(violations) == 1 and "delete" in violations[0]


def test_a_child_table_without_a_reference_is_reported():
    db = bare_db()
    db.execute("CREATE TABLE rows_ (id INTEGER PRIMARY KEY)")
    violations = contract.lint_tables(db, (module_with({"rows_": Table(CHILD)}),))
    assert len(violations) == 1 and "child.foreign_key" in violations[0]


def test_an_index_outside_the_naming_convention_is_reported():
    db = bare_db()
    db.execute("CREATE TABLE thing (thing_id INTEGER PRIMARY KEY, version INTEGER NOT NULL, "
               "created_at REAL NOT NULL, updated_at REAL NOT NULL)")
    db.execute("CREATE INDEX idx_thing_lookup ON thing(thing_id)")
    violations = contract.lint_tables(db, (module_with({"thing": Table(MUTABLE_ROOT, audit="audited as thing.*")}),))
    assert len(violations) == 1 and "idx_thing_lookup" in violations[0] and "naming.index" in violations[0]


def test_a_rebuild_leftover_table_is_reported():
    db = bare_db()
    db.execute("CREATE TABLE thing_v2 (id INTEGER PRIMARY KEY)")
    violations = contract.lint_tables(db, (module_with({"thing_v2": Table(PROJECTION)}),))
    assert any("leftover" in v for v in violations)


def test_tables_of_a_non_core_module_must_carry_its_prefix():
    db = bare_db()
    db.execute("CREATE TABLE plain (id INTEGER PRIMARY KEY)")
    module = homecare_modules.Module("pharmacy", "薬局", tables={"plain": Table(PROJECTION)})
    violations = contract.lint_tables(db, (module,))
    assert any("pharmacy_*" in v for v in violations)


def test_one_table_cannot_be_declared_by_two_modules():
    db = bare_db()
    db.execute("CREATE TABLE shared (id INTEGER PRIMARY KEY)")
    first = homecare_modules.Module("core", "共通", tables={"shared": Table(PROJECTION)})
    second = homecare_modules.Module("pharmacy", "薬局", tables={"shared": Table(PROJECTION)})
    violations = contract.lint_tables(db, (first, second))
    assert any("exactly one owning module" in v for v in violations)


def test_a_conditional_guard_without_a_documenting_note_is_reported():
    db = bare_db()
    db.execute("CREATE TABLE events (event_id INTEGER PRIMARY KEY, content TEXT, state TEXT)")
    db.execute("CREATE TRIGGER events_append_only_update BEFORE UPDATE ON events "
               "WHEN NEW.content IS NOT OLD.content BEGIN SELECT RAISE(ABORT, 'x'); END")
    db.execute("CREATE TRIGGER events_append_only_delete BEFORE DELETE ON events "
               "BEGIN SELECT RAISE(ABORT, 'x'); END")
    violations = contract.lint_tables(db, (module_with({"events": Table(APPEND_ONLY)}),))
    assert len(violations) == 1 and "conditional" in violations[0] and "note" in violations[0]
    documented = module_with({"events": Table(APPEND_ONLY, note="state may change as matching proceeds")})
    assert contract.lint_tables(db, (documented,)) == []


def test_a_reference_spelled_in_a_different_case_is_not_a_violation():
    db = bare_db()
    db.execute("CREATE TABLE Parents (id INTEGER PRIMARY KEY)")
    db.execute("CREATE TABLE rows_ (id INTEGER PRIMARY KEY, pid INTEGER REFERENCES parents(id))")
    violations = contract.lint_tables(db, (module_with({"rows_": Table(APPEND_ONLY, note="x")}),))
    assert not any("absent" in v for v in violations)


def test_a_non_ascii_reference_difference_is_still_a_violation():
    # SQLite folds identifiers ASCII-only: É and é are distinct objects there, unlike str.lower().
    db = bare_db()
    db.execute('CREATE TABLE "É" (id INTEGER PRIMARY KEY)')
    db.execute('CREATE TABLE rows_ (id INTEGER PRIMARY KEY, pid INTEGER REFERENCES "é"(id))')
    violations = contract.lint_tables(db, (module_with({"rows_": Table(PROJECTION)}),))
    assert any("absent" in v for v in violations)


def test_a_reference_to_an_absent_table_is_reported():
    db = bare_db()
    db.execute("CREATE TABLE rows_ (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES nonexistent(id))")
    violations = contract.lint_tables(db, (module_with({"rows_": Table(PROJECTION)}),))
    assert any("nonexistent" in v and "absent" in v for v in violations)


def test_migration_files_with_if_not_exists_are_reported(tmp_path):
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE IF NOT EXISTS thing (id INTEGER PRIMARY KEY);\n")
    module = homecare_modules.Module("core", "共通", tmp_path)
    violations = contract.lint_migration_files((module,))
    assert len(violations) == 1 and "IF NOT EXISTS" in violations[0]


def test_a_table_created_twice_across_migrations_is_reported(tmp_path):
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE thing (id INTEGER PRIMARY KEY);\n")
    (tmp_path / "0002_b.sql").write_text("CREATE TABLE thing (id INTEGER PRIMARY KEY, extra TEXT);\n")
    module = homecare_modules.Module("core", "共通", tmp_path)
    violations = contract.lint_migration_files((module,))
    assert len(violations) == 1 and "exactly once" in violations[0]


# The declaration itself validates: unknown kinds, unknown rule ids, exemptions without reasons.

def test_a_table_rejects_an_unknown_kind_or_rule_or_a_reasonless_exemption():
    with pytest.raises(ValueError, match="unknown table kind"):
        Table("versioned")
    with pytest.raises(ValueError, match="unknown rule ids"):
        Table(MUTABLE_ROOT, audit="x", allow=("mutable_root.created_by",), note="n")
    with pytest.raises(ValueError, match="note"):
        Table(MUTABLE_ROOT, audit="x", allow=("mutable_root.updated_at",))
    with pytest.raises(ValueError, match="audit policy"):
        Table(MUTABLE_ROOT)


def test_projection_and_child_tables_need_no_audit_policy():
    assert Table(PROJECTION).audit == "" and Table(CHILD).audit == ""


# The audit policy strings name real audit ops: a declared ``audited as <family>`` must be backed
# by at least one audit() call in the module's own code, so the registry cannot drift stale again.

def _audit_ops_in_homecare():
    """Audit op names written anywhere under mcs/homecare: literal ops, same-file constant
    references, and the constant prefix of f-string ops like ``f"visit_round.{status}"``."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "mcs" / "homecare"
    ops = set()
    prefixes = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        constants = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                    and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                constants[node.targets[0].id] = node.value.value

        def resolve(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                ops.add(node.value)
            elif isinstance(node, ast.Name) and node.id in constants:
                ops.add(constants[node.id])
            elif isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant) \
                    and isinstance(node.values[0].value, str) and node.values[0].value:
                prefixes.add(node.values[0].value)
            elif isinstance(node, ast.IfExp):
                resolve(node.body)
                resolve(node.orelse)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
            if name == "audit" and len(node.args) >= 3:
                resolve(node.args[2])
            if name == "system_audit" and len(node.args) >= 4:
                resolve(node.args[3])
    return ops, prefixes


def _audit_op_evidence():
    ops, prefixes = _audit_ops_in_homecare()

    def covered(family):
        if family.endswith(".*"):
            stem = family[:-1]
            return any(op.startswith(stem) for op in ops) or any(pre.startswith(stem) for pre in prefixes)
        return family in ops

    return covered


def test_declared_audit_families_are_backed_by_real_audit_calls():
    import re

    import homecare_tables
    import pharmacy_tables

    pattern = re.compile(r"^audited as ([a-z0-9_\-]+(?:\.[a-z0-9_\-]+)*(?:\.\*)?)(?=\s|$)")
    covered = _audit_op_evidence()
    problems = []
    for source, tables in (("homecare_tables", homecare_tables.TABLES), ("pharmacy_tables", pharmacy_tables.TABLES)):
        for name, table in sorted(tables.items()):
            if table.kind != MUTABLE_ROOT:
                continue
            match = pattern.match(table.audit)
            if match and not covered(match.group(1)):
                problems.append(f"{source}: {name} declares {match.group(1)!r} but no such audit op exists")
    assert problems == []
