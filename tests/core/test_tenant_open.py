"""Only the enrolled installation opens its live ledgers and their published copies."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

import homecare_modules
import homecare_store
import ledger
import ledger_schema
import mcs_tenant
import tenant_enrollment
import mcs_util
import mcs_view
import tenant_database


def _installation(root):
    root.mkdir(mode=0o700)
    cfg = {"mcs_login_id": "synthetic", "mcs_account_user_id": 123}
    tenant_enrollment.enroll(root, cfg)
    (root / "config.json").write_text(json.dumps(cfg))
    (root / "config.json").chmod(0o600)
    (root / "data").mkdir(mode=0o700, exist_ok=True)
    return root


def _homecare(path):
    return homecare_store.connect(path, [homecare_modules.CORE])


def test_only_initial_creation_binds_and_subsequent_opens_recheck(tmp_path, monkeypatch):
    root = _installation(tmp_path / "site")
    other = _installation(tmp_path / "other")
    expected = mcs_tenant.tenant_id(root)
    assert expected
    main, home = root / "data/ledger.db", homecare_store.default_path(root)
    main.touch(mode=0o600)
    home.touch(mode=0o600)
    with pytest.raises(mcs_tenant.TenantError):
        ledger.LedgerReader(str(main))
    with pytest.raises(mcs_tenant.TenantError):
        homecare_store.connect_readonly(home)
    with pytest.raises(mcs_tenant.TenantError):
        homecare_store.connect(home, (), migrate=False)
    assert main.stat().st_size == home.stat().st_size == 0
    with closing(ledger.Ledger(str(main))) as writer, closing(_homecare(home)) as db:
        assert tenant_database.read(writer.db, "ledger") == tenant_database.read(db, "homecare") == expected
        assert not db.in_transaction and not writer.db.in_transaction

    def unexpected(*args, **kwargs):
        pytest.fail("an existing database must never be rebound")

    monkeypatch.setattr(tenant_database, "bind", unexpected)
    with closing(ledger.Ledger(str(main))), closing(ledger.LedgerReader(str(main))) as reader:
        assert not reader.db.in_transaction and reader.db.total_changes == 0
    with closing(_homecare(home)), closing(homecare_store.connect_readonly(home)) as db:
        assert tenant_database.read(db, "homecare") == expected and db.total_changes == 0
        # Another installation must be refused even on a migration cache hit.
        monkeypatch.setattr(mcs_util, "HOME", str(other))
        with pytest.raises(mcs_tenant.TenantError):
            _homecare(home)
        with pytest.raises(mcs_tenant.TenantError):
            ledger.LedgerReader(str(main))


@pytest.mark.parametrize("marked", [False, True])
def test_unverified_or_foreign_files_stop_before_migration_or_repair(tmp_path, monkeypatch, marked):
    destination = _installation(tmp_path / "destination")
    source = _installation(tmp_path / "source") / "data" if marked else tmp_path
    main, home = destination / "data/ledger.db", homecare_store.default_path(destination)
    ledger.Ledger(str(source / main.name)).close()
    _homecare(source / home.name).close()
    for path in (main, home):
        shutil.copyfile(source / path.name, path)
        path.chmod(0o640)
    before = [(path.read_bytes(), path.stat().st_mode) for path in (main, home)]

    def unexpected(*args, **kwargs):
        pytest.fail("migrated or enrolled an unverified file")

    monkeypatch.setattr(ledger_schema, "initialize", unexpected)
    monkeypatch.setattr(homecare_store, "_migrate", unexpected)
    monkeypatch.setattr(tenant_database, "bind", unexpected)
    with pytest.raises(mcs_tenant.TenantError):
        ledger.Ledger(str(main))
    with pytest.raises(mcs_tenant.TenantError):
        ledger.LedgerReader(str(main))
    with pytest.raises(mcs_tenant.TenantError):
        _homecare(home)
    with pytest.raises(mcs_tenant.TenantError):
        homecare_store.connect_readonly(home)
    for existing_only in (False, True):
        with pytest.raises(mcs_tenant.TenantError):
            homecare_store.connect(home, (), migrate=False, existing_only=existing_only)
    assert [(path.read_bytes(), path.stat().st_mode) for path in (main, home)] == before


def test_view_checks_the_same_published_generation_it_reads(tmp_path, monkeypatch):
    root, other = _installation(tmp_path / "site"), _installation(tmp_path / "other")
    main = root / "data/ledger.db"
    ledger.Ledger(str(main)).close()
    published = root / "data/snapshots/ledger-snapshot.db"
    assert ledger.publish_snapshot(str(main), str(published.parent)) == str(published)
    opening = mcs_tenant.opening

    def pinned(path, db, kind, *, create=False):
        assert db.in_transaction and not create
        return opening(path, db, kind, create=create)

    monkeypatch.setattr(mcs_tenant, "opening", pinned)
    for relative in (published.relative_to(root), Path("shared/ledger-snapshot.db")):
        for site in (root, other):
            path = site / relative
            if path != published:
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(published, path)
        with closing(mcs_view.View(root / relative)) as view:
            assert tenant_database.read(view.db, "ledger") == mcs_tenant.tenant_id(root)
            assert view.db.in_transaction and view.db.total_changes == 0
        with pytest.raises(mcs_tenant.TenantError):
            mcs_view.View(other / relative)


@pytest.mark.parametrize("after_insert", [False, True])
def test_new_ledger_retries_after_interrupted_binding(tmp_path, monkeypatch, after_insert):
    root = _installation(tmp_path / "site")
    path = root / "data/ledger.db"
    bind = tenant_database.bind

    def interrupted(db, kind, tenant_id, industry):
        assert kind == "ledger" and db.in_transaction
        assert db.execute("PRAGMA user_version").fetchone()[0] == ledger.SCHEMA_VERSION
        if after_insert:
            bind(db, kind, tenant_id, industry)
            assert tenant_database.read(db, kind) == tenant_id
        raise ValueError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(tenant_database, "bind", interrupted)
        with pytest.raises(ValueError, match="interrupted"):
            ledger.Ledger(str(path))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA page_count").fetchone()[0] == 0
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
        assert tenant_database.read(db, "ledger") is None
    with closing(ledger.Ledger(str(path))) as writer:
        assert not writer.db.in_transaction
    with closing(ledger.LedgerReader(str(path))) as reader:
        assert tenant_database.read(reader.db, "ledger") == mcs_tenant.tenant_id(root)
        assert reader.db.execute("PRAGMA user_version").fetchone()[0] == ledger.SCHEMA_VERSION


def test_ledger_does_not_claim_a_database_created_after_preflight(tmp_path, monkeypatch):
    path = _installation(tmp_path / "site") / "data/ledger.db"
    preflight = ledger_schema.preflight

    def concurrent_create(*args, **kwargs):
        preflight(*args, **kwargs)
        with closing(sqlite3.connect(path)) as other:
            other.execute("CREATE TABLE other(id INTEGER)")

    monkeypatch.setattr(ledger_schema, "preflight", concurrent_create)
    with pytest.raises(ledger.MigrationError, match="no longer empty"):
        ledger.Ledger(str(path))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == [("other",)]


def test_homecare_initial_binding_failure_rolls_back_the_schema(tmp_path, monkeypatch):
    path = homecare_store.default_path(_installation(tmp_path / "site"))

    def interrupted(db, kind, tenant_id, industry):
        assert kind == "homecare" and db.in_transaction and homecare_store._has_foundation(db)
        raise ValueError("interrupted")

    monkeypatch.setattr(tenant_database, "bind", interrupted)
    with pytest.raises(ValueError, match="interrupted"):
        _homecare(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
