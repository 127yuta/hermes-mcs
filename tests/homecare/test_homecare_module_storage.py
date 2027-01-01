"""Synthetic home-care module declarations, schema migrations and safe ledger opening."""
import ast
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import time

import pytest

import homecare_api
import homecare_catalog
import homecare_modules
import homecare_store
import mcs_local_chat as chat

from homecare_testkit import REGISTRY, first_staff, patient


def test_modules_declare_only_their_own_namespace_and_unknown_modules_are_refused():
    with pytest.raises(ValueError, match="namespace"):
        homecare_modules.Module("nursing", "訪問看護", qualifications={"pharmacy.pharmacist": "薬剤師"})
    with pytest.raises(ValueError, match="unknown_module"):
        homecare_catalog.registry(["pharmacy", "unknown"])
    with pytest.raises(ValueError, match="setup guide topic"):
        homecare_modules.Module("nursing", "訪問看護", setup_topics={"pharmacy": ("処方", "合成")})
    assert [module.name for module in REGISTRY.modules] == ["core", "pharmacy"]
    assert REGISTRY.describe()["roles"]["pharmacy.primary_pharmacist"]["requires"] == ["pharmacy.pharmacist"]


def test_module_contract_carries_feature_declaration_slots_without_core_changes(db):
    nursing = homecare_modules.Module(
        "nursing", "訪問看護",
        outlook_kinds={"nursing.order_expiry": "指示書の期限"},
        api=SimpleNamespace(read=lambda db, route, params: {"items": []}, write=lambda db, op, body, *, actor: {},
                            run_importer=lambda code, ledger_db, homecare_db, registry, *, limit: {}),
        notices={"nursing.order_expiry": "指示書の期限"},
        schedule_checks={"nursing.visit_frequency": "訪問回数"},
        importers={"nursing.claims": "請求データ"},
        suggesters={"nursing.schedule": "予定の候補"},
        drafters={"nursing.report": "報告の下書き"},
        outputs={"nursing.daily": "日の一覧"},
        event_kinds={"nursing.office_work": "所内業務"},
        system_actors={"nursing.import": homecare_modules.SystemActor("取込", ("visit.",))})
    registry = homecare_modules.Registry([nursing])
    described = registry.describe()
    assert described["outlook_kinds"] == {"nursing.order_expiry": "指示書の期限"}
    assert described["notices"] == {"nursing.order_expiry": "指示書の期限"}
    assert described["event_kinds"] == {"nursing.office_work": "所内業務", **{code: label for code, label in homecare_modules.CORE.event_kinds.items()}}
    assert registry.system_actor("nursing.import", "visit.create") == "取込"
    actor = first_staff(db)["staff_id"]
    row = patient(db, actor)
    sheet = homecare_api.sheet(db, row["patient_id"], registry=registry, mcs_patients=list)
    assert sheet["modules"] == {}  # sheet/outlook/tasks may be omitted until a feature issue implements them
    with pytest.raises(ValueError, match="namespace"):
        homecare_modules.Module("nursing", "訪問看護", notices={"core.notice": "coreの符号"})
    with pytest.raises(ValueError, match="namespace"):
        homecare_modules.Module("nursing", "訪問看護", outlook_kinds={"pharmacy.next_prescription": "次回処方"})


def test_system_audit_names_a_declared_actor_and_never_a_staff_member(db):
    with homecare_store.transaction(db):
        homecare_store.system_audit(db, REGISTRY, "core.import", "import.batch", 1, None,
                                    {"state": "held"}, source={"file": "合成.csv"})
    row = db.execute("SELECT actor_staff_id,system_code,source_json,after_json FROM audit_events").fetchone()
    assert row["actor_staff_id"] is None and row["system_code"] == "core.import"
    assert json.loads(row["source_json"]) == {"file": "合成.csv"}
    assert json.loads(row["after_json"]) == {"state": "held"}
    with pytest.raises(ValueError, match="unknown_system_actor"):
        homecare_store.system_audit(db, REGISTRY, "core.unknown", "import.batch", 1, None, {})


def test_enabled_modules_have_one_configured_source():
    import mcs_config
    cfg = {"mcs_login_id": "u", "notify_target": "local",
           "remote_access": {"tailnet_host": "mac.example.ts.net"},
           "homecare": {"modules": ["pharmacy"]}}
    assert not [error for error in mcs_config.validate_config(cfg)[0] if error.startswith("homecare")]
    assert homecare_catalog.configured(cfg) == ("pharmacy",)
    argv = chat.resident_argv(cfg, "/合成/root")
    assert argv.count("--homecare-module") == 1 and "pharmacy" in argv
    # A config that names no modules (every install before this setting existed) is pharmacy only, not an error.
    for unset in ({}, {"homecare": {}}, None):
        assert homecare_catalog.configured(unset) == ("pharmacy",)
    malformed = {**cfg, "homecare": None}
    assert any(error.startswith("homecare") for error in mcs_config.validate_config(malformed)[0])
    with pytest.raises(ValueError, match="homecare_modules_invalid"):
        homecare_catalog.configured(malformed)
    plain = {key: value for key, value in cfg.items() if key != "homecare"}
    assert chat.resident_argv(plain, "/合成/root").count("--homecare-module") == 1
    for modules in ([], ["pharmacy", "pharmacy"], ["unknown"], "pharmacy"):
        bad = {**cfg, "homecare": {"modules": modules}}
        assert any(error.startswith("homecare") for error in mcs_config.validate_config(bad)[0])
        if modules == ["unknown"]:
            with pytest.raises(ValueError, match="unknown_module"):
                homecare_catalog.configured(bad)


def test_modules_import_only_the_core():
    """The catalog is the one place that meets the modules; the core never imports one.

    The manual evaluations run every module together, and gate_no_eval_import keeps them out of the running system."""
    base = Path(homecare_catalog.__file__).parent
    modules = {path.stem for path in base.glob("*/*.py")}
    core = {path.stem for path in (base / "core").glob("*.py")}
    for path in base.glob("*/*.py"):
        tree = ast.parse(path.read_text())
        names = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names] + [
            node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module]
        imported = {name.split(".")[0] for name in names} & modules  # function-level imports included
        owner = path.parent.name
        if owner == "eval":
            continue
        allowed = core if owner == "core" else core | {p.stem for p in path.parent.glob("*.py")}
        assert imported <= allowed, (path.name, imported - allowed)


def test_disabling_a_module_is_not_uninstalling_it_and_reenabling_reuses_its_rows(tmp_path):
    migrations = tmp_path / "nursing-migrations"
    migrations.mkdir()
    (migrations / "0001_notes.sql").write_text(
        "CREATE TABLE nursing_notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);\n")
    nursing = homecare_modules.Module("nursing", "合成看護", migrations)
    enabled = [homecare_modules.CORE, nursing]
    path = tmp_path / "homecare.db"
    db = homecare_store.connect(path, enabled)
    db.execute("INSERT INTO nursing_notes(body) VALUES('合成の既存行')")
    db.commit()
    db.close()

    disabled = homecare_store.connect(path, [homecare_modules.CORE])
    assert disabled.execute("SELECT body FROM nursing_notes").fetchone()["body"] == "合成の既存行"
    disabled.close()
    reopened = homecare_store.connect(path, enabled)
    assert reopened.execute("SELECT body FROM nursing_notes").fetchone()["body"] == "合成の既存行"
    assert reopened.execute("SELECT COUNT(*) AS n FROM schema_migrations WHERE module='nursing'").fetchone()["n"] == 1
    reopened.close()


def test_database_is_private_migrated_per_module_and_reopenable(tmp_path):
    path = tmp_path / "private" / "homecare.db"
    homecare_store.connect(path, REGISTRY.modules).close()
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    again = homecare_store.connect(path, REGISTRY.modules)
    assert [tuple(row) for row in again.execute("SELECT module, number FROM schema_migrations")] == [
        (module, number) for module, last in (("core", 93), ("pharmacy", 88)) for number in range(1, last + 1)
    ]
    again.close()


def test_opening_a_migrated_ledger_does_not_wait_for_a_writer(tmp_path):
    path = tmp_path / "homecare.db"
    writer = homecare_store.connect(path, REGISTRY.modules)
    writer.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        homecare_store.connect(path, REGISTRY.modules).close()
        assert time.monotonic() - started < 5
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_applied_migration_must_not_change_and_newer_database_is_refused(tmp_path):
    path = tmp_path / "homecare.db"
    homecare_store.connect(path, REGISTRY.modules).close()
    edited = tmp_path / "edited"
    edited.mkdir()
    for number, name, sql in homecare_store.migrations(homecare_modules.CORE.migrations):
        (edited / name).write_text(sql + ("\n-- edited\n" if number == 1 else ""))
    with pytest.raises(RuntimeError, match="changed"):
        homecare_store.connect(path, [homecare_modules.Module("core", "共通", edited)])
    with pytest.raises(RuntimeError, match="newer"):
        homecare_store.connect(path, [homecare_modules.Module("core", "共通", tmp_path / "none")])


def test_migrations_must_be_numbered_without_gaps(tmp_path):
    for name in ("0001_a.sql", "0003_c.sql"):
        (tmp_path / name).write_text("SELECT 1;\n")
    with pytest.raises(RuntimeError, match="gaps"):
        homecare_store.migrations(tmp_path)


def test_compiled_migrations_cache_recomputes_when_sql_file_changes(tmp_path):
    folder = tmp_path / "migs"
    folder.mkdir()
    sql_file = folder / "0001_first.sql"
    sql_file.write_text("SELECT 1;\n")
    first = homecare_store._compiled_migrations(folder)
    second = homecare_store._compiled_migrations(folder)
    assert first is second
    sql_file.write_text("SELECT 1; -- updated\n")
    third = homecare_store._compiled_migrations(folder)
    assert third != first
    assert third[0][2] == "SELECT 1; -- updated\n"


def test_connect_skips_remigration_for_same_inode_and_rechecks_when_replaced(tmp_path, monkeypatch):
    path = tmp_path / "homecare.db"
    homecare_store.connect(path, REGISTRY.modules).close()
    calls = []
    real_migrate = homecare_store._migrate

    def counted_migrate(db, plan):
        calls.append(len(plan))
        return real_migrate(db, plan)

    monkeypatch.setattr(homecare_store, "_migrate", counted_migrate)
    homecare_store.connect(path, REGISTRY.modules).close()
    assert calls == []
    # Replacing the file with a new inode must trigger re-migration and verification.
    replacement = tmp_path / "replacement.db"
    replacement.touch()
    replacement.replace(path)
    homecare_store.connect(path, REGISTRY.modules).close()
    assert len(calls) == 1


def test_an_existing_file_that_is_not_a_homecare_database_is_left_untouched(tmp_path):
    snapshot = tmp_path / "snapshot.db"
    with sqlite3.connect(snapshot) as other:
        other.execute("CREATE TABLE patients(project_id INTEGER)")
    other.close()
    before = snapshot.read_bytes()
    alias = tmp_path / "alias.db"
    alias.symlink_to(snapshot)
    for path in (snapshot, alias):
        with pytest.raises(RuntimeError, match="not a homecare database"):
            homecare_store.connect(path, REGISTRY.modules)
    assert snapshot.read_bytes() == before and not (tmp_path / "snapshot.db-wal").exists()
    # Another tool's migration table, and one shaped like ours but without the core's first migration.
    for name, tables in (("other", ["CREATE TABLE schema_migrations(version TEXT)"]),
                         ("shaped", ["CREATE TABLE schema_migrations(module TEXT, number INTEGER, name TEXT, "
                                     "sha256 TEXT, applied_at REAL, PRIMARY KEY(module, number))",
                                     "CREATE TABLE orders(order_id INTEGER)"])):
        lookalike = tmp_path / f"{name}.db"
        with sqlite3.connect(lookalike) as other:
            for statement in tables:
                other.execute(statement)
        other.close()
        before = lookalike.read_bytes()
        with pytest.raises(RuntimeError, match="not a homecare database"):
            homecare_store.connect(lookalike, REGISTRY.modules)
        assert lookalike.read_bytes() == before
        with sqlite3.connect(f"{lookalike.as_uri()}?mode=ro", uri=True) as other:
            assert other.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        other.close()
