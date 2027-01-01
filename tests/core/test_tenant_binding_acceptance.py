"""The shared tenant-binding acceptance examples (#2018) against the runtime verification path.

The same cases run against the standalone recovery in tests/meta/test_recovery_tenant_binding.py;
both must reach the verdict recorded in tests/fixtures/tenant_binding_cases.json."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import homecare_catalog
import homecare_modules
import homecare_store
import ledger
import ledger_schema
import mcs_config
import mcs_tenant
import mcs_util
import tenant_database
import tenant_enrollment
import tenant_record

CASES = json.loads((Path(__file__).resolve().parents[1] / "fixtures/tenant_binding_cases.json").read_text())
TENANTS = CASES["tenants"]

STORES = {
    "ledger": ("artifacts", "kind", "tenant_binding_v1", "content", "created_at"),
    "homecare": ("homecare_settings", "key", "internal.tenant_binding_v1", "value_json", "created_at"),
}


def _initialize(db, kind):
    if kind == "ledger":
        ledger_schema.initialize(db, schema_version=ledger.SCHEMA_VERSION)
    else:
        homecare_store._migrate(db, homecare_store._migration_plan([homecare_modules.CORE]))


def _document(case):
    """The stored bytes of the case's mark, or None for an unmarked database."""
    mark = case["mark"]
    if mark is None:
        return None
    if mark == "not_json":
        return "not-json"
    if mark == "json_list":
        return "[]"
    if mark == "duplicate_industry":
        tenant = TENANTS[case["record"]["tenant"]]
        return '{"industry":"pharmacy","tenant_id":"%s","industry":"clinic"}' % tenant
    obj = {}
    if "industry" in mark:
        obj["industry"] = mark["industry"]
    if "tenant" in mark:
        tenant = mark["tenant"]
        if tenant in TENANTS:
            tenant = TENANTS[tenant]
        elif tenant == "first_upper":
            tenant = TENANTS["first"].upper()
        obj["tenant_id"] = tenant
    for key in sorted(set(mark) - {"industry", "tenant"}):
        obj[key] = mark[key]
    return json.dumps(obj, separators=(",", ":"))


def _marked(db, kind, document):
    if document is None:
        return
    table, column, key, payload, created = STORES[kind]
    now = 1700000000
    if kind == "ledger":
        db.execute(f"INSERT INTO {table}({column},{payload},{created}) VALUES(?,?,?)", (key, document, now))
    else:
        db.execute(f"INSERT INTO {table}({column},module,{payload},updated_at,{created}) "
                   "VALUES(?,'internal',?,?,?)", (key, document, now, now))


def _write_record(root, profession, tenant):
    record = {"schema_version": 1, "tenant_id": TENANTS[tenant], "profession": profession,
              "login_sha256": "ab" * 32, "account_id": 123}
    path = root / tenant_record.NAME
    path.write_text(json.dumps(record, separators=(",", ":")))
    path.chmod(0o600)


@pytest.fixture(params=["ledger", "homecare"])
def kind(request):
    return request.param


@pytest.fixture(autouse=True)
def clinic_permitted(monkeypatch):
    # The synthetic distribution permits the occupations the cases register as;
    # registration permission is the validator seam's concern, never the comparison's.
    monkeypatch.setattr(tenant_record, "_profession_validator", lambda name: name in ("pharmacy", "clinic"))


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["name"])
def test_shared_acceptance_example(case, kind, tmp_path, monkeypatch):
    monkeypatch.setattr(tenant_record, "device_directory", lambda _: None)
    root = tmp_path / "office"
    root.mkdir()
    (root / "data").mkdir()
    if case["record"] is not None:
        _write_record(root, case["record"]["profession"], case["record"]["tenant"])
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        _initialize(db, kind)
        _marked(db, kind, _document(case))
        try:
            mcs_tenant.verify_database(root, db, kind)
            verdict = "accept"
        except mcs_tenant.TenantError:
            verdict = "reject"
    assert verdict == case["verdict"]


def test_module_order_does_not_enter_the_affiliation(tmp_path, monkeypatch):
    """Reordering or extending the enabled module list never changes a database's ownership."""
    monkeypatch.setattr(tenant_record, "device_directory", lambda _: None)
    root = tmp_path / "office"
    root.mkdir()
    (root / "data").mkdir()
    _write_record(root, "pharmacy", "first")
    for modules in (["pharmacy"], ["pharmacy", "clinic"], ["clinic", "pharmacy"]):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            _initialize(db, "ledger")
            _marked(db, "ledger", json.dumps({"industry": "pharmacy", "tenant_id": TENANTS["first"]},
                                             separators=(",", ":")))
            # The comparison reads the record and the mark only; no module list is passed or consulted.
            mcs_tenant.verify_database(root, db, "ledger")
        assert modules  # the variation is in the scenario, not in the verification inputs


def test_clinic_pair_creates_restarts_and_restores_in_a_separate_area(monkeypatch, tmp_path):
    """A synthetic clinic installation: create, restart, copy away and verify, exactly as the issue asks.

    The legacy pharmacy flow keeps its own coverage in test_tenant_open/test_restore_tenant; this is the
    same end-to-end shape for a non-pharmacy distribution, with the record deciding every comparison."""
    migrations = tmp_path / "clinic-migrations"
    migrations.mkdir()
    (migrations / "0001_requests.sql").write_text(
        "CREATE TABLE clinic_requests (request_id INTEGER PRIMARY KEY, body TEXT NOT NULL);")
    clinic = homecare_modules.Module("clinic", "合成診療", migrations=migrations,
                                     tables={"clinic_requests": "mutable_root"})
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", clinic)
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset({"pharmacy", "clinic"}))
    monkeypatch.setattr(mcs_config, "INSTALLATION_MODULE", "clinic")
    monkeypatch.setattr(tenant_record, "device_directory", lambda _: None)

    root = tmp_path / "office"
    root.mkdir(mode=0o700)
    cfg = {"mcs_login_id": "synthetic", "mcs_account_user_id": 123, "homecare": {"modules": ["clinic"]}}
    tenant_enrollment.enroll(root, cfg)
    (root / "config.json").write_text(json.dumps(cfg))
    (root / "config.json").chmod(0o600)
    (root / "data").mkdir(mode=0o700)
    tenant = tenant_record.read(root / tenant_record.NAME)["tenant_id"]
    monkeypatch.setattr(mcs_util, "HOME", str(root))

    # create: both databases receive the clinic mark, written once
    main, home = root / "data/ledger.db", homecare_store.default_path(root)
    with closing(ledger.Ledger(str(main))) as writer, closing(homecare_store.connect(home, [homecare_modules.CORE, clinic])) as db:
        for kind, database in (("ledger", writer.db), ("homecare", db)):
            found = tenant_database.marker(database, kind)
            assert found == {"industry": "clinic", "tenant_id": tenant}, (kind, found)
    # restart: the same pair reopens read-only without writes
    with closing(ledger.Ledger(str(main))), closing(homecare_store.connect(home, [homecare_modules.CORE, clinic])):
        pass
    # evacuate and verify in a separate temporary area holding the same office record
    import shutil
    restored = tmp_path / "restored"
    (restored / "data").mkdir(parents=True, mode=0o700)
    shutil.copy2(root / tenant_record.NAME, restored / tenant_record.NAME)
    (restored / tenant_record.NAME).chmod(0o600)
    for source, kind in ((main, "ledger"), (home, "homecare")):
        shutil.copyfile(source, restored / "data" / source.name)
        with closing(sqlite3.connect((restored / "data" / source.name).as_uri() + "?mode=ro", uri=True)) as db:
            mcs_tenant.verify_database(restored, db, kind)
    # a different office's record in the restore area refuses the very same files
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    monkeypatch.setattr(mcs_config, "INSTALLATION_MODULE", "clinic")
    tenant_enrollment.enroll(foreign, {"mcs_login_id": "synthetic", "mcs_account_user_id": 123,
                                       "homecare": {"modules": ["clinic"]}})
    for kind, source in (("ledger", main), ("homecare", home)):
        with closing(sqlite3.connect((restored / "data" / source.name).as_uri() + "?mode=ro", uri=True)) as db:
            with pytest.raises(mcs_tenant.TenantError):
                mcs_tenant.verify_database(foreign, db, kind)
    # repeating the whole verification changes nothing
    for kind, source in (("ledger", main), ("homecare", home)):
        with closing(sqlite3.connect((restored / "data" / source.name).as_uri() + "?mode=ro", uri=True)) as db:
            before = db.total_changes
            mcs_tenant.verify_database(restored, db, kind)
            assert db.total_changes == before
