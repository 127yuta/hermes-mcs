"""A synthetic second occupation module enabled beside pharmacy: the multi-module composition checks (#1018 F3).

The core carries two occupation modules at once end to end: the registry aggregates both modules'
namespaced declarations, the migrations apply and are tracked per module, a clinical record of one
module's visit kind never accepts the other module's qualification, and the browser's meta surface
describes both. The dummy module is synthetic-only and never ships in ``homecare_catalog.AVAILABLE``.
"""
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_modules
import homecare_records as records
import homecare_schema_contract as contract
import homecare_settings
import homecare_store
import homecare_team as team
import homecare_visits as visits
import pharmacy_module

NURSING_SQL = """-- The synthetic module's one table: a mutable root satisfying the schema contract without exemptions.
CREATE TABLE nursing_case_notes (
  note_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX nursing_case_notes_patient ON nursing_case_notes(patient_id);
"""


def nursing_module(folder=None):
    """The synthetic second module: one qualification, one role, one visit kind, one table, a minimal api."""
    def read(db, route, params, **context):
        if route == "ping":
            return {"synthetic": "pong"}
        if route in ("refuse", "leak"):
            raise ValueError("nursing_synthetic_refusal" if route == "refuse" else "nursing_undeclared_refusal")
        raise ValueError("bad_request")

    def write(db, op, body, **context):
        raise ValueError("bad_request")

    def sheet(db, patient_id):
        return {"synthetic": True}

    api = SimpleNamespace(read=read, write=write, sheet=sheet)

    return homecare_modules.Module(
        "nursing", "合成職種",
        migrations=folder,
        qualifications={"nursing.nurse": "合成看護職"},
        roles={"nursing.lead": homecare_modules.Role("合成リーダー", ("nursing.nurse",))},
        visit_kinds={"nursing.home_visit": "合成の訪問"},
        done_requires={"nursing.home_visit": ("nursing.nurse",)},
        event_kinds={"nursing.station_shift": "合成勤務"},
        meeting_kinds={"nursing.service_meeting": "合成の会議"},
        tables={"nursing_case_notes": contract.Table(contract.MUTABLE_ROOT, audit="audited as nursing.case_note.*")},
        settings={"nursing.notes.max_per_visit": {"label": "合成の上限", "type": "int", "default": 3, "min": 1,
                                                  "max": 9, "admin_only": True, "implemented": True}},
        errors=frozenset({"nursing_synthetic_refusal"}),
        api=api)


def nursing_migrations(tmp_path):
    """A one-migration folder for the synthetic module, numbered from 0001 without gaps."""
    folder = tmp_path / "nursing_migrations"
    folder.mkdir(exist_ok=True)
    (folder / "0001_case_notes.sql").write_text(NURSING_SQL, encoding="utf-8")
    return folder


def composed(folder=None):
    """The core plus pharmacy plus the synthetic module, in the order a config would name them."""
    return homecare_modules.Registry([pharmacy_module.MODULE, nursing_module(folder)])


def first_staff(db, registry, codes, name):
    """One staff row; the first in a ledger needs no actor and becomes the administrator, the rest are its work."""
    count = db.execute("SELECT count(*) FROM staff").fetchone()[0]
    actor = db.execute("SELECT staff_id FROM staff ORDER BY staff_id LIMIT 1").fetchone()[0] if count else None
    return records.create(db, "staff", {"name": name, "qualifications": list(codes)}, actor=actor, registry=registry)


def patient(db, registry, actor):
    return records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000"},
                          actor=actor, registry=registry)


# --- registry aggregation: both modules' declarations arrive namespaced -----------------------------------------

def test_the_registry_aggregates_both_modules_namespaced_declarations(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    assert [module.name for module in registry.modules] == ["core", "pharmacy", "nursing"]
    assert registry.qualifications["nursing.nurse"] == "合成看護職"
    assert registry.qualifications["pharmacy.pharmacist"] == "薬剤師"
    assert registry.roles["nursing.lead"].requires == ("nursing.nurse",)
    assert registry.visit_kinds["nursing.home_visit"] == "合成の訪問"
    assert registry.visit_kinds["pharmacy.home_visit"] == "定期の訪問"
    assert registry.done_requires["nursing.home_visit"] == ("nursing.nurse",)
    assert registry.event_kinds["nursing.station_shift"] == "合成勤務"
    assert registry.meeting_kinds["nursing.service_meeting"] == "合成の会議"
    # No code leaks across the namespaces: every key starts with its owning module's prefix.
    for slot in ("qualifications", "roles", "visit_kinds", "event_kinds", "meeting_kinds", "done_requires"):
        for code in getattr(registry, slot):
            assert any(code.startswith(module.name + ".") for module in registry.modules), (slot, code)


def test_describe_lists_both_modules_with_the_occupation_kinds_before_the_core_catchall(tmp_path):
    described = composed(nursing_migrations(tmp_path)).describe()
    assert [module["name"] for module in described["modules"]] == ["core", "pharmacy", "nursing"]
    kinds = list(described["visit_kinds"])
    assert kinds[-1] == "core.other"
    assert kinds.index("pharmacy.home_visit") < kinds.index("core.other")
    assert kinds.index("nursing.home_visit") < kinds.index("core.other")
    assert described["done_requires"]["nursing.home_visit"] == ["nursing.nurse"]
    assert described["roles"]["nursing.lead"] == {"label": "合成リーダー", "requires": ["nursing.nurse"], "single": True}


# --- declaration refusals hold in composition --------------------------------------------------------------------

def test_a_module_declaring_a_code_outside_its_namespace_is_refused():
    with pytest.raises(ValueError, match="outside its namespace"):
        homecare_modules.Module("nursing", "合成職種", visit_kinds={"pharmacy.home_visit": "合成"})


def test_a_role_requiring_an_unknown_qualification_is_refused_at_composition(tmp_path):
    broken = homecare_modules.Module("nursing", "合成職種",
                                     qualifications={"nursing.nurse": "合成看護職"},
                                     roles={"nursing.lead": homecare_modules.Role("合成", ("nursing.unknown",))})
    with pytest.raises(ValueError, match="unknown qualification"):
        homecare_modules.Registry([pharmacy_module.MODULE, broken])


def test_done_requires_on_an_undeclared_visit_kind_is_refused():
    with pytest.raises(ValueError, match="does not declare"):
        homecare_modules.Module("nursing", "合成職種", done_requires={"nursing.home_visit": ("nursing.nurse",)})


def test_duplicate_or_reserved_module_names_are_refused_in_composition(tmp_path):
    nursing = nursing_module(nursing_migrations(tmp_path))
    with pytest.raises(ValueError, match="duplicate or reserved"):
        homecare_modules.Registry([nursing, nursing_module(nursing_migrations(tmp_path))])
    with pytest.raises(ValueError, match="duplicate or reserved"):
        homecare_modules.Registry([homecare_modules.Module("core", "合成の偽共通")])


def test_a_system_actor_writes_only_its_own_modules_kinds(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        with pytest.raises(ValueError, match="unknown_system_actor"), homecare_store.transaction(db):
            homecare_store.system_audit(db, registry, "pharmacy.cooperation_import", "nursing.case_note.create", 1, None, {})
        assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == 0
    finally:
        db.close()


# --- migrations: applied per module, byte-checked per module ------------------------------------------------------

def test_migrations_of_both_modules_apply_and_are_tracked_per_module(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        tracked = {(row["module"], row["number"]) for row in db.execute("SELECT module, number FROM schema_migrations")}
        assert ("core", 1) in tracked and ("pharmacy", 1) in tracked and ("nursing", 1) in tracked
        assert db.execute("SELECT 1 FROM schema_migrations WHERE module='nursing' AND name='0001_case_notes.sql'").fetchone()
        assert "nursing_case_notes" in {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        # The synthetic table works beside the core's patients.
        me = first_staff(db, registry, ("nursing.nurse",), "合成 看護")
        row = patient(db, registry, me["staff_id"])
        now = 1.0
        db.execute("INSERT INTO nursing_case_notes(patient_id,note,version,created_at,updated_at) VALUES(?,?,?,?,?)",
                   (row["patient_id"], "合成", 1, now, now))
        assert db.execute("SELECT note FROM nursing_case_notes").fetchone()[0] == "合成"
    finally:
        db.close()


def test_a_tampered_module_migration_is_refused(tmp_path):
    folder = nursing_migrations(tmp_path)
    registry = composed(folder)
    path = tmp_path / "homecare.db"
    homecare_store.connect(path, registry.modules).close()
    (folder / "0001_case_notes.sql").write_text(NURSING_SQL + "\n-- tampered\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="migration changed: nursing"):
        homecare_store.connect(path, registry.modules)


def test_a_ledger_newer_than_the_module_code_is_refused_per_module(tmp_path):
    folder = nursing_migrations(tmp_path)
    registry = composed(folder)
    path = tmp_path / "homecare.db"
    homecare_store.connect(path, registry.modules).close()
    # The older code knows no nursing migration at all: the ledger is newer than it.
    older = homecare_modules.Registry([pharmacy_module.MODULE, nursing_module(tmp_path / "empty")])
    with pytest.raises(RuntimeError, match="newer than this code: nursing"):
        homecare_store.connect(path, older.modules)


def test_the_schema_contract_lint_passes_on_the_composed_database(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        assert contract.lint_tables(db, registry.modules) == []
    finally:
        db.close()


# --- clinical isolation: one module's visit kind never accepts the other module's qualification -------------------

def test_done_requires_does_not_mix_across_modules(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        pharmacist = first_staff(db, registry, ("pharmacy.pharmacist",), "合成 薬剤師")
        nurse = first_staff(db, registry, ("nursing.nurse",), "合成 看護")
        clerk = first_staff(db, registry, ("core.clerk",), "合成 事務")
        row = patient(db, registry, pharmacist["staff_id"])

        def record(kind, actor, staff_id, status="done"):
            return visits.create(db, registry, {"patient_id": row["patient_id"], "kind": kind,
                                                "visit_date": "2026-11-24", "status": status,
                                                "staff_id": staff_id}, actor=actor)

        # Each module's clinical kind accepts only its own qualification, in the writer and the visitor alike.
        assert record("nursing.home_visit", nurse["staff_id"], nurse["staff_id"])["status"] == "done"
        assert record("pharmacy.home_visit", pharmacist["staff_id"], pharmacist["staff_id"])["status"] == "done"
        for kind, actor, staff_id in (
                ("nursing.home_visit", pharmacist["staff_id"], pharmacist["staff_id"]),   # a pharmacist is not a nurse
                ("nursing.home_visit", nurse["staff_id"], pharmacist["staff_id"]),          # nor the named visitor
                ("pharmacy.home_visit", nurse["staff_id"], nurse["staff_id"]),              # nor the other way round
                ("pharmacy.home_visit", pharmacist["staff_id"], nurse["staff_id"]),
                ("nursing.home_visit", clerk["staff_id"], clerk["staff_id"])):
            with pytest.raises(ValueError, match="visit_not_qualified"):
                record(kind, actor, staff_id)
        # Planning is not clinical: a clerk plans either module's visit.
        for kind in ("nursing.home_visit", "pharmacy.home_visit"):
            assert record(kind, clerk["staff_id"], clerk["staff_id"], status="planned")["status"] == "planned"
    finally:
        db.close()


# --- the browser surface: meta and the module-routed reads ---------------------------------------------------------

def test_the_meta_read_carries_both_modules(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        meta = homecare_api.read(db, "meta", {}, registry=registry)
        assert [module["name"] for module in meta["modules"]] == ["core", "pharmacy", "nursing"]
        assert meta["visit_kinds"]["nursing.home_visit"] == "合成の訪問"
        assert meta["done_requires"]["nursing.home_visit"] == ["nursing.nurse"]
    finally:
        db.close()


def test_the_sheet_composes_each_modules_part_by_module_name(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        me = first_staff(db, registry, ("pharmacy.pharmacist",), "合成 薬剤師")
        row = patient(db, registry, me["staff_id"])
        sheet = homecare_api.sheet(db, row["patient_id"], registry=registry)
        assert sheet["modules"]["nursing"] == {"synthetic": True}
        assert "pharmacy" in sheet["modules"]
    finally:
        db.close()


def test_module_routes_reach_their_own_modules_api(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        assert homecare_api.read(db, "nursing/ping", {}, registry=registry) == {"synthetic": "pong"}
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(db, "nursing/unknown", {}, registry=registry)
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(db, "uninstalled/ping", {}, registry=registry)
    finally:
        db.close()


# --- one patient seen by two occupations: the cross-module care team ------------------------------------------------

def test_a_patients_team_composes_roles_of_both_modules(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        pharmacist = first_staff(db, registry, ("pharmacy.pharmacist",), "合成 薬剤師")
        nurse = first_staff(db, registry, ("nursing.nurse",), "合成 看護")
        row = patient(db, registry, pharmacist["staff_id"])
        with homecare_store.transaction(db):
            team.assign_tx(db, registry, row["patient_id"], pharmacist["staff_id"], "pharmacy.primary_pharmacist",
                           expected_assignments=[], actor=pharmacist["staff_id"])
            team.assign_tx(db, registry, row["patient_id"], nurse["staff_id"], "nursing.lead",
                           expected_assignments=[], actor=pharmacist["staff_id"])
        roles = sorted(member["role"] for member in team.current(db, row["patient_id"]))
        assert roles == ["nursing.lead", "pharmacy.primary_pharmacist"]
        # A role of one module never accepts a holder of only the other module's qualification.
        with pytest.raises(ValueError, match="not_qualified"), homecare_store.transaction(db):
            team.assign_tx(db, registry, row["patient_id"], nurse["staff_id"], "pharmacy.primary_pharmacist",
                           expected_assignments=[], actor=pharmacist["staff_id"])
        # An unknown role is refused even in composition.
        with pytest.raises(ValueError, match="role_not_allowed"), homecare_store.transaction(db):
            team.assign_tx(db, registry, row["patient_id"], nurse["staff_id"], "nursing.unknown",
                           expected_assignments=[], actor=pharmacist["staff_id"])
    finally:
        db.close()


def test_a_dual_qualified_staff_member_records_both_modules_kinds(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        both = first_staff(db, registry, ("pharmacy.pharmacist", "nursing.nurse"), "合成 兼任")
        row = patient(db, registry, both["staff_id"])
        for kind in ("nursing.home_visit", "pharmacy.home_visit"):
            done = visits.create(db, registry, {"patient_id": row["patient_id"], "kind": kind,
                                                "visit_date": "2026-11-24", "status": "done",
                                                "staff_id": both["staff_id"]}, actor=both["staff_id"])
            assert done["status"] == "done"
    finally:
        db.close()


def test_enabling_a_second_module_on_an_existing_pharmacy_ledger_keeps_its_rows(tmp_path):
    # The upgrade path of every real site: pharmacy-only first, the second module enabled later.
    pharmacy_only = homecare_modules.Registry([pharmacy_module.MODULE])
    path = tmp_path / "homecare.db"
    db = homecare_store.connect(path, pharmacy_only.modules)
    me = first_staff(db, pharmacy_only, ("pharmacy.pharmacist",), "合成 薬剤師")
    row = patient(db, pharmacy_only, me["staff_id"])
    db.close()
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(path, registry.modules)
    try:
        assert db.execute("SELECT name FROM patients WHERE patient_id=?",
                          (row["patient_id"],)).fetchone()[0] == "合成 花子"
        assert db.execute("SELECT 1 FROM schema_migrations WHERE module='nursing' AND number=1").fetchone() is not None
        assert "nursing_case_notes" in {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert contract.lint_tables(db, registry.modules) == []
    finally:
        db.close()


# --- the configured composition end to end -------------------------------------------------------------------------

def test_the_configured_list_builds_the_same_composition(tmp_path, monkeypatch):
    nursing = nursing_module(nursing_migrations(tmp_path))
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "nursing", nursing)
    cfg = {"homecare": {"modules": ["pharmacy", "nursing"]}}
    registry = homecare_catalog.registry(homecare_catalog.configured(cfg))
    assert [module.name for module in registry.modules] == ["core", "pharmacy", "nursing"]
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        assert db.execute("SELECT 1 FROM schema_migrations WHERE module='nursing'").fetchone() is not None
    finally:
        db.close()


# --- settings and error codes come from each module's declaration (#1017 F2, #1025 F5-1) -----------------------------

def test_a_second_modules_settings_are_read_written_and_labelled_beside_pharmacy(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        admin = first_staff(db, registry, ("nursing.nurse",), "合成 管理")["staff_id"]
        snapshot = homecare_settings.read(db, registry, module="nursing")["settings"]
        assert list(snapshot) == ["nursing.notes.max_per_visit"]
        assert snapshot["nursing.notes.max_per_visit"]["value"] == 3
        assert snapshot["nursing.notes.max_per_visit"]["module"] == "nursing"
        assert "pharmacy.report.footer_note" in homecare_settings.read(db, registry)["settings"]
        with homecare_store.transaction(db):
            homecare_settings.update_tx(db, registry, admin, [
                {"key": "nursing.notes.max_per_visit", "value": 5, "expected_version": 0}],
                reason="合成の決定", admin=True, resident=True)
        assert homecare_settings.value(db, registry, "nursing.notes.max_per_visit") == 5
        with pytest.raises(ValueError, match="invalid_fields"), homecare_store.transaction(db):
            homecare_settings.update_tx(db, registry, admin, [
                {"key": "nursing.notes.max_per_visit", "value": 10, "expected_version": 1}],
                reason="合成の決定", admin=True, resident=True)
        item = homecare_settings.history(db, registry)["items"][0]
        assert (item["key"], item["label"], item["before"], item["after"]) == ("nursing.notes.max_per_visit",
                                                                              "合成の上限", 3, 5)
    finally:
        db.close()


def test_a_disabled_bundled_modules_keys_stay_known_and_labelled(tmp_path):
    nursing = nursing_module(nursing_migrations(tmp_path))
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        admin = first_staff(db, registry, ("nursing.nurse",), "合成 管理")["staff_id"]
        with homecare_store.transaction(db):
            homecare_settings.update_tx(db, registry, admin, [
                {"key": "nursing.notes.max_per_visit", "value": 4, "expected_version": 0}],
                reason="合成の決定", admin=True, resident=True)
        pharmacy_only = homecare_modules.Registry([pharmacy_module.MODULE], bundled=[pharmacy_module.MODULE, nursing])
        with pytest.raises(ValueError, match="module_disabled"), homecare_store.transaction(db):
            homecare_settings.update_tx(db, pharmacy_only, admin, [
                {"key": "nursing.notes.max_per_visit", "value": 5, "expected_version": 1}],
                reason="合成の決定", admin=True, resident=True)
        assert "nursing.notes.max_per_visit" not in homecare_settings.read(db, pharmacy_only)["settings"]
        assert homecare_settings.history(db, pharmacy_only)["items"][0]["label"] == "合成の上限"
        # A registry given only the enabled modules knows nothing of the other module's keys.
        unaware = homecare_modules.Registry([pharmacy_module.MODULE])
        with pytest.raises(ValueError, match="unknown_setting"), homecare_store.transaction(db):
            homecare_settings.update_tx(db, unaware, admin, [
                {"key": "nursing.notes.max_per_visit", "value": 5, "expected_version": 1}],
                reason="合成の決定", admin=True, resident=True)
        assert homecare_settings.history(db, unaware)["items"][0]["label"] == "nursing.notes.max_per_visit"
    finally:
        db.close()


def test_a_setting_outside_the_modules_namespace_is_refused():
    with pytest.raises(ValueError, match="outside its namespace"):
        homecare_modules.Module("nursing", "合成職種", settings={"pharmacy.report.footer_note": {
            "label": "合成", "type": "str", "default": ""}})


def test_a_modules_declared_error_code_reaches_the_browser_and_an_undeclared_one_stays_hidden(tmp_path):
    registry = composed(nursing_migrations(tmp_path))
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        with pytest.raises(ValueError) as raised:
            homecare_api.read(db, "nursing/refuse", {}, registry=registry)
        assert homecare_api.error_body(raised.value) == {"error": "nursing_synthetic_refusal"}
        with pytest.raises(ValueError) as raised:
            homecare_api.read(db, "nursing/leak", {}, registry=registry)
        assert homecare_api.error_body(raised.value) == {"error": "bad_request"}
        # The same code raised outside a registry that enables the module is not shown.
        assert homecare_api.error_body(ValueError("nursing_synthetic_refusal")) == {"error": "bad_request"}
    finally:
        db.close()


@pytest.mark.parametrize("bundled", [False, True])
def test_an_error_code_declared_by_two_modules_is_refused(bundled):
    clash = homecare_modules.Module("nursing", "合成職種", errors=frozenset({"pharmacist_required"}))
    with pytest.raises(ValueError, match="two modules"):
        if bundled:
            homecare_modules.Registry([clash], bundled=[pharmacy_module.MODULE])
        else:
            homecare_modules.Registry([pharmacy_module.MODULE, clash])


@pytest.mark.parametrize("codes", ["nursing_refusal", frozenset({"Nursing Refusal"}), frozenset({""})])
def test_a_malformed_error_code_declaration_is_refused(codes):
    with pytest.raises(ValueError, match="malformed error code"):
        homecare_modules.Module("nursing", "合成職種", errors=codes)


def test_the_catalog_registry_knows_every_shipped_module_even_when_one_is_enabled():
    registry = homecare_catalog.registry(["pharmacy"])
    assert all(module in registry.bundled for module in homecare_catalog.AVAILABLE.values())


def test_a_setting_declared_without_label_type_and_default_is_refused():
    with pytest.raises(ValueError):
        homecare_modules.Module("probe", "試験", None, settings={"probe.flag": {"type": "bool", "default": False}})
