"""A synthetic second occupation module enabled beside pharmacy: the multi-module composition checks (#1018 F3).

The core carries two occupation modules at once end to end: the registry aggregates both modules'
namespaced declarations, the migrations apply and are tracked per module, a clinical record of one
module's visit kind never accepts the other module's qualification, and the browser's meta surface
describes both. The dummy module is synthetic-only and never ships in ``homecare_catalog.AVAILABLE``.
"""
import contextlib
import datetime
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import homecare_api
import homecare_calendar
import homecare_catalog
import homecare_audio_retention
import homecare_checks
import homecare_counting
import homecare_files
import homecare_history
import homecare_links as links
import homecare_modules
import homecare_output_chain
import homecare_outputs
import homecare_records as records
import homecare_registry
from homecare_report_contract import Report
import homecare_retention
import homecare_schema_contract as contract
import homecare_settings
import homecare_store
import homecare_team as team
import homecare_visits as visits
import homecare_write_requests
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
        if op == "ping":
            return context["actor"], context["staff_id"], context["allowed"]
        raise ValueError("bad_request")

    def sheet(db, patient_id):
        return {"synthetic": True}

    api = SimpleNamespace(read=read, write=write, sheet=sheet,
                          WRITES={"ping": homecare_registry.write(write, level="nonclinical_write")})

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
    """A synthetic registry with the core, pharmacy and nursing, in that order."""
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
        assert homecare_api.write(db, "nursing/ping", {"actor": 2}, registry=registry, allowed={11},
                                  actor_context={"staff_id": 3}) == (2, 3, {11})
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


# --- the installation setting and synthetic compositions --------------------------------------------------------

@pytest.mark.parametrize("names", [["nursing"], ["pharmacy", "nursing"], ["nursing", "pharmacy"], ["nursing", "clinic"]])
def test_bundling_more_modules_does_not_enable_them_in_user_settings(tmp_path, monkeypatch, names):
    import mcs_config
    import run_derive
    monkeypatch.setattr(run_derive, "HOME", str(tmp_path))
    for name in ("nursing", "clinic"):
        monkeypatch.setitem(homecare_catalog.AVAILABLE, name, homecare_modules.Module(name, f"合成{name}"))
    cfg = {"homecare": {"modules": names}}
    errors, _ = mcs_config.validate_config({**cfg, "mcs_login_id": "synthetic", "notify_target": "local"})
    assert any(error.startswith("homecare") and "薬局" in error for error in errors)
    with pytest.raises(ValueError, match="^homecare_modules_invalid$"):
        homecare_catalog.configured(cfg)
    with pytest.raises(ValueError, match="^homecare_modules_invalid$"):
        run_derive._homecare_cooperation_target(cfg)
    assert not homecare_store.default_path(tmp_path).exists()


@pytest.mark.parametrize("names", [("pharmacy", "nursing"), ("nursing", "pharmacy")])
def test_the_synthetic_catalog_preserves_module_order_and_applies_migrations(tmp_path, monkeypatch, names):
    nursing = nursing_module(nursing_migrations(tmp_path))
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "nursing", nursing)
    registry = homecare_catalog.registry(names)
    assert [module.name for module in registry.modules] == ["core", *names]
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


# --- statistics, schedule-check labels and importers declared by a module (#1025 F5-2・F5-3, #1019 F4-1) ---------

def nursing_with(folder=None, **slots):
    """The synthetic module with extra declaration slots; an unknown slot fails at construction."""
    import dataclasses
    return dataclasses.replace(nursing_module(folder), **slots)


def nursing_statistics(**extra):
    """A synthetic statistics contribution: one office count, one overview item per section, one label."""
    return SimpleNamespace(
        LABELS={"nursing_notes": "合成の記録"},
        office_counts=lambda db: {"nursing_notes_total": 2},
        overview=lambda db, day, month_start, month_end: {"patients": {"nursing_open": 1},
                                                          "records": {"nursing_drafts": 3}},
        **extra)


def test_a_modules_statistics_reach_the_overview_and_the_office_counts(tmp_path):
    import homecare_statistics
    import homecare_stats
    folder = nursing_migrations(tmp_path)
    registry = homecare_modules.Registry([pharmacy_module.MODULE, nursing_with(folder, statistics=nursing_statistics())])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        result = homecare_stats.overview(db, registry, today="2026-01-12", now_hhmm="10:00")
        assert result["patients"]["nursing_open"] == 1 and result["records"]["nursing_drafts"] == 3
        # Pharmacy's own contribution is unchanged beside it.
        assert result["patients"]["no_coverage"] == 0 and result["records"]["rx_records_draft"] == 0
        counts = homecare_statistics.office_counts(db, registry)
        assert counts["nursing_notes_total"] == 2 and counts["coop_total"] == 0
        labels = homecare_statistics.office_labels(registry)
        assert labels["nursing_notes"] == "合成の記録" and labels["enrollment"] == "在宅協力薬局の登録"
    finally:
        db.close()


def test_a_statistics_key_that_collides_with_the_core_is_refused(tmp_path):
    import homecare_stats
    folder = nursing_migrations(tmp_path)
    clash = SimpleNamespace(overview=lambda db, day, month_start, month_end: {"patients": {"active": 9}})
    registry = homecare_modules.Registry([pharmacy_module.MODULE, nursing_with(folder, statistics=clash)])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        with pytest.raises(ValueError, match="statistics"):
            homecare_stats.overview(db, registry, today="2026-01-12", now_hhmm="10:00")
    finally:
        db.close()


def test_schedule_check_labels_are_declared_per_module_and_reach_the_meta(tmp_path):
    registry = homecare_modules.Registry([pharmacy_module.MODULE, nursing_with(
        nursing_migrations(tmp_path), check_rules={"nursing_visit_frequency": "合成の回数の確認"})])
    rules = registry.describe()["check_rules"]
    assert rules["nursing_visit_frequency"] == "合成の回数の確認"
    # The six pharmacy finding kinds keep their strings and their wording.
    assert {code: label for code, label in rules.items() if code.startswith("pharmacy_")} == {
        "pharmacy_weekly_limit": "週の訪問回数が目安を超過", "pharmacy_no_coverage": "保険の別が未登録",
        "pharmacy_spacing_medical_weekly": "訪問の間隔を確認（医療）",
        "pharmacy_spacing_care_six_days": "訪問の間隔を確認（介護）",
        "pharmacy_spacing_six_days": "訪問の間隔を確認", "pharmacy_spacing_exception": "例外対象者の訪問を確認"}


def test_a_schedule_check_label_outside_the_modules_prefix_is_refused():
    with pytest.raises(ValueError, match="outside its namespace"):
        nursing_with(check_rules={"pharmacy_weekly_limit": "合成"})


def importing_nursing(calls):
    """The synthetic module declaring one importer whose run is recorded."""
    module = nursing_module()

    def run_importer(code, ledger_db, homecare_db, registry, *, limit):
        calls.append((code, ledger_db, limit, [m.name for m in registry.modules]))
        return {"imported": 0, "synthetic": True}
    api = SimpleNamespace(read=module.api.read, write=module.api.write, sheet=module.api.sheet,
                          run_importer=run_importer)
    return nursing_with(importers={"nursing.claims": "合成の取込"}, api=api)


def test_a_declared_importer_runs_through_its_modules_api(tmp_path, monkeypatch):
    import run_derive
    calls = []
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "nursing", importing_nursing(calls))
    monkeypatch.setattr(run_derive, "HOME", str(tmp_path))
    path = homecare_store.default_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    homecare_store.connect(path, homecare_catalog.registry(["nursing"]).modules).close()
    with patch.object(homecare_catalog, "configured", return_value=("nursing",)):
        target, names, skipped = run_derive._homecare_cooperation_target({})
    assert skipped is None and target == path and names == ("nursing",)
    ledger = SimpleNamespace(db=sqlite3.connect(":memory:"))
    result = {"errors": []}
    with contextlib.closing(ledger.db):
        run_derive._derive_homecare_cooperation(ledger, result, time.monotonic() + 30, path, names)
    assert result["homecare_cooperation"] == {"imported": 0, "synthetic": True} and result["errors"] == []
    assert [(code, db, names) for code, db, _, names in calls] == [("nursing.claims", ledger.db, ["core", "nursing"])]
    assert calls[0][2] == 200


def test_a_module_without_importers_runs_nothing_and_keeps_the_skip_reason(tmp_path, monkeypatch):
    import run_derive
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "nursing", nursing_module())
    monkeypatch.setattr(run_derive, "HOME", str(tmp_path))
    with patch.object(homecare_catalog, "configured", return_value=("nursing",)):
        target = run_derive._homecare_cooperation_target({})
    assert target == (None, ("nursing",), "pharmacy_module_disabled")


def test_an_importer_without_a_run_function_is_refused():
    module = nursing_module()
    bare = nursing_with(importers={"nursing.claims": "合成の取込"},
                        api=SimpleNamespace(read=module.api.read, write=module.api.write))
    with pytest.raises(ValueError, match="run_importer"):
        homecare_modules.Registry([bare])


def run_synthetic_imports(monkeypatch, tmp_path, runs, *, seconds=30):
    """The derive stage's result with one synthetic module per ``{name: run}``, in that order."""
    import run_derive
    for name, run in runs.items():
        monkeypatch.setitem(homecare_catalog.AVAILABLE, name, homecare_modules.Module(
            name, f"合成{name}", importers={f"{name}.posts": "合成の取込"}, api=SimpleNamespace(run_importer=run)))
    path = homecare_store.default_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    homecare_store.connect(path, homecare_catalog.registry(list(runs)).modules).close()
    result = {"errors": []}
    with contextlib.closing(sqlite3.connect(":memory:")) as ledger_db:
        run_derive._derive_homecare_cooperation(SimpleNamespace(db=ledger_db), result, time.monotonic() + seconds,
                                                path, tuple(runs))
    return result


def recording_import(calls, error=None):
    def run(code, ledger_db, homecare_db, registry, *, limit):
        calls.append((code, homecare_db, limit))
        if error is not None:
            raise error
        return {"imported": 1}
    return run


def test_a_failed_import_does_not_stop_the_next_one(tmp_path, monkeypatch):
    calls = []
    result = run_synthetic_imports(monkeypatch, tmp_path, {
        "nursing": recording_import(calls, ValueError("合成の本文")), "clinic": recording_import(calls)})
    assert [code for code, _, _ in calls] == ["nursing.posts", "clinic.posts"]
    assert result["homecare_cooperation"] == {"clinic.posts": {"imported": 1}}
    # The failure names its import and the error type, never the message.
    assert result["errors"] == ["homecare_cooperation: nursing.posts: ValueError"]
    assert calls[0][1] is not calls[1][1]
    for _, connection, _ in calls:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


def test_several_imports_share_one_batch(tmp_path, monkeypatch):
    import run_derive
    calls = []
    result = run_synthetic_imports(monkeypatch, tmp_path, {
        name: recording_import(calls) for name in ("nursing", "clinic", "care")})
    assert list(result["homecare_cooperation"]) == ["nursing.posts", "clinic.posts", "care.posts"]
    assert [limit for _, _, limit in calls] == [200 // 3] * 3
    # With hardly any time left the smallest batch (20) is what they share.
    registry = homecare_catalog.registry(["nursing", "clinic", "care"])
    run_derive._run_homecare_importer(SimpleNamespace(db=None), time.monotonic(), homecare_store.default_path(tmp_path),
                                      registry, "care.posts")
    assert calls[-1][2] == 20 // 3


def test_an_import_that_uses_up_its_time_leaves_the_next_one_its_share(tmp_path, monkeypatch):
    calls, clock = [], [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    def tick():
        clock[0] += 0.01
        return 1

    def endless(code, ledger_db, homecare_db, registry, *, limit):
        # Stands for a long first history: far more than the whole budget, so only the deadline stops it.
        ledger_db.create_function("tick", 0, tick)
        ledger_db.execute("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<10000) "
                          "SELECT SUM(tick()) FROM n").fetchone()

    result = run_synthetic_imports(monkeypatch, tmp_path, {"nursing": endless, "clinic": recording_import(calls)})
    assert result["deferred_stages"] == ["derive_homecare_cooperation.nursing.posts"]
    assert result["homecare_cooperation"] == {"clinic.posts": {"imported": 1}}
    # Half of the 30 seconds, plus the few statements that run between two deadline checks.
    assert 1015 <= clock[0] < 1020


@pytest.mark.parametrize("others", [(), ("clinic",)])
def test_an_import_is_timed_against_the_work_deadline_not_its_share(tmp_path, monkeypatch, others):
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    def overrunning(code, ledger_db, homecare_db, registry, *, limit):
        clock[0] += 40                          # 10 s past the 30 s all imports have; the next one is not started
        return {"imported": 1}

    result = run_synthetic_imports(monkeypatch, tmp_path, {
        "nursing": overrunning, **{name: recording_import([]) for name in others}})
    assert result.get("deferred_stages", []) == [f"derive_homecare_cooperation.{name}.posts" for name in others]
    assert (result["run"]["elapsed_s"], result["run"]["overshoot_s"]) == (490, 10)


def test_the_whole_derive_stage_runs_several_imports(tmp_path, monkeypatch):
    import drug_map
    import extract
    import mcs_signals
    import run_derive
    from extract_testkit import _ledger
    calls = []
    for name, error in (("nursing", ValueError("合成の本文")), ("clinic", None)):
        monkeypatch.setitem(homecare_catalog.AVAILABLE, name, homecare_modules.Module(
            name, f"合成{name}", importers={f"{name}.posts": "合成の取込"},
            api=SimpleNamespace(run_importer=recording_import(calls, error))))
    monkeypatch.setattr(run_derive, "HOME", str(tmp_path))
    monkeypatch.setattr(extract, "run_pending", lambda *a, **k: {"done": 0, "pids": []})
    monkeypatch.setattr(drug_map, "configured", lambda cfg: (None, None))
    monkeypatch.setattr(drug_map, "derive", lambda *a, **k: {"pids": [], "status": "complete"})
    monkeypatch.setattr(mcs_signals, "evaluate", lambda *a, **k: {"errors": []})
    path = homecare_store.default_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    names = ("nursing", "clinic")
    homecare_store.connect(path, homecare_catalog.registry(names).modules).close()
    result = {"errors": []}
    with contextlib.closing(_ledger(tmp_path)) as store, patch.object(homecare_catalog, "configured", return_value=names):
        run_derive.stage_derive(store, result, time.monotonic() + 600, {"homecare": {}}, llm_budget_cap=0)
    assert [code for code, _, _ in calls] == ["nursing.posts", "clinic.posts"]
    assert result["homecare_cooperation"] == {"clinic.posts": {"imported": 1}}
    assert result["errors"] == ["homecare_cooperation: nursing.posts: ValueError"]
    assert {"derive_homecare_cooperation.nursing.posts",
            "derive_homecare_cooperation.clinic.posts"} <= result["stage_elapsed_s"].keys()


def test_imports_past_the_deadline_are_deferred_by_name(tmp_path, monkeypatch):
    calls = []
    result = run_synthetic_imports(monkeypatch, tmp_path, {
        "nursing": recording_import(calls), "clinic": recording_import(calls)}, seconds=-1)
    assert calls == [] and "homecare_cooperation" not in result
    assert result["deferred_stages"] == ["derive_homecare_cooperation.nursing.posts",
                                         "derive_homecare_cooperation.clinic.posts"]


def test_the_only_import_keeps_its_historical_error(tmp_path, monkeypatch):
    result = run_synthetic_imports(monkeypatch, tmp_path, {"nursing": recording_import([], ValueError("合成の本文"))})
    assert result["errors"] == ["homecare_cooperation: ValueError"] and "homecare_cooperation" not in result


def test_only_enabled_modules_importers_are_registered():
    both = homecare_modules.Registry([pharmacy_module.MODULE, importing_nursing([])])
    assert list(both.importers) == ["pharmacy.cooperation_import", "nursing.claims"]
    alone = homecare_modules.Registry([pharmacy_module.MODULE], bundled=[importing_nursing([])])
    assert list(alone.importers) == ["pharmacy.cooperation_import"]


# --- a qualification two occupations share (#1189) ----------------------------------------------------------------

def sharing_module(name, label):
    return homecare_modules.Module(
        name, label, shared_qualifications=("core.nurse",),
        roles={f"{name}.lead": homecare_modules.Role(f"{label}の担当", ("core.nurse",))},
        visit_kinds={f"{name}.visit": f"{label}の訪問"}, done_requires={f"{name}.visit": ("core.nurse",)})


def test_one_shared_qualification_serves_both_modules_and_survives_disabling_them(tmp_path):
    modules = [sharing_module("nursing", "合成甲"), sharing_module("clinic", "合成乙")]
    registry = homecare_modules.Registry(modules)
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        nurse = first_staff(db, registry, ("core.nurse",), "合成 看護")
        clerk = first_staff(db, registry, ("core.clerk",), "合成 事務")
        me = nurse["staff_id"]
        row = patient(db, registry, me)
        for name in ("nursing", "clinic"):
            done = {"patient_id": row["patient_id"], "kind": f"{name}.visit", "visit_date": "2026-11-24",
                    "status": "done"}
            assert visits.create(db, registry, {**done, "staff_id": me}, actor=me)["status"] == "done"
            with pytest.raises(ValueError, match="visit_not_qualified"):
                visits.create(db, registry, {**done, "staff_id": clerk["staff_id"]}, actor=clerk["staff_id"])
        # Neither one nor both modules disabled takes the qualification away when the row is saved again.
        for enabled in (modules[:1], []):
            fewer = homecare_modules.Registry(enabled, bundled=modules)
            nurse = records.update(db, "staff", me, {"kana": f"ゴウセイ{len(enabled)}", "qualifications": ["core.nurse"]},
                                   expected_version=nurse["version"], actor=me, registry=fewer)
            assert nurse["qualifications"] == ["core.nurse"]
        # Either module's role alone holds it back.
        for name in ("nursing", "clinic"):
            team.assign(db, registry, row["patient_id"], me, f"{name}.lead", expected_assignments=[], actor=me)
            with pytest.raises(ValueError, match="still_assigned"):
                records.update(db, "staff", me, {"qualifications": []}, expected_version=nurse["version"], actor=me,
                               registry=registry)
            held, = team.current(db, row["patient_id"])
            team.end(db, registry, held["assignment_id"], actor=me)
    finally:
        db.close()


# --- visits counted by days, by declaration alone (#1187) ---------------------------------------------------------

def _row(visit_id, day, *, staff=1, kind="nursing.home_visit", status="done", round_id=None):
    return {"visit_id": visit_id, "patient_id": 1, "staff_id": staff, "kind": kind, "visit_date": day,
            "status": status, "round_id": round_id}


@pytest.mark.parametrize("rows,first_day,expected", [
    # (days, visits) by the first day of the week; 2026-11-23 is a Monday, 11-29 a Sunday.
    ([_row(1, "2026-11-24"), _row(2, "2026-11-24")], 0, {"2026-11-23": (1, 2)}),
    ([_row(1, "2026-11-24"), _row(2, "2026-11-25", status="cancelled")], 0, {"2026-11-23": (1, 1)}),
    ([_row(1, "2026-11-24"), _row(2, "2026-11-25", kind="core.other")], 0, {"2026-11-23": (1, 1)}),
    ([_row(1, "2026-11-28"), _row(2, "2026-11-29")], 0, {"2026-11-23": (2, 2)}),
    ([_row(1, "2026-11-28"), _row(2, "2026-11-29")], 6, {"2026-11-22": (1, 1), "2026-11-29": (1, 1)}),
    ([_row(1, "2026-11-29"), _row(2, "2026-11-30")], 0, {"2026-11-23": (1, 1), "2026-11-30": (1, 1)}),
])
def test_a_rule_counts_days_and_visits(rows, first_day, expected):
    found = {}
    for unit in ("days", "visits"):
        rule = homecare_modules.CountRule(("nursing.home_visit",), "合成", unit=unit)
        for (subject, first), group in homecare_counting.by_period(rule, rows, first_day).items():
            assert subject == 1
            found.setdefault(first, []).append(homecare_counting.tally(rule, group, merge_rounds=False))
    assert {first: tuple(counts) for first, counts in found.items()} == expected


def test_a_staff_rule_skips_the_unassigned_and_merges_a_round_only_when_asked():
    rule = homecare_modules.CountRule(("nursing.home_visit",), "合成", subject="staff", period="month")
    rows = [_row(1, "2026-11-01", round_id=7), _row(2, "2026-11-01", round_id=7), _row(3, "2026-11-30"),
            _row(4, "2026-11-30", staff=None), _row(5, "2026-12-01")]
    groups = homecare_counting.by_period(rule, rows)
    assert list(groups) == [(1, "2026-11-01"), (1, "2026-12-01")]
    assert [homecare_counting.tally(rule, groups[1, "2026-11-01"], merge_rounds=merge) for merge in (False, True)] == [3, 2]


def test_a_weekly_limit_in_days_is_checked_by_declaration_alone(tmp_path):
    def registry_of(limit):
        return homecare_modules.Registry([nursing_with(
            nursing_migrations(tmp_path), check_rules={"nursing_weekly_days": "週の訪問日数が目安を超過"},
            visit_limits={"nursing.weekly_days": homecare_modules.CountRule(
                ("nursing.home_visit",), "訪問日数", unit="days", limit=limit)})])

    registry = registry_of(3)
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        me = first_staff(db, registry, ("nursing.nurse",), "合成 看護")["staff_id"]
        pid = patient(db, registry, me)["patient_id"]

        def book(day, time_, **extra):
            return visits.create(db, registry, {"patient_id": pid, "staff_id": me, "kind": "nursing.home_visit",
                                                "visit_date": day, "start_time": time_, "status": "planned", **extra}, actor=me)

        def found(rules=registry, allowed=None):
            report = homecare_checks.run(db, rules, "2026-11-01", "2026-11-30", patient_ids=allowed)
            return [item for item in report["findings"] if item["rule"] == "nursing_weekly_days"]

        for day, time_ in (("2026-11-23", "09:00"), ("2026-11-23", "15:00")):
            book(day, time_)
        # Two visits end after midnight, the second in the next week: each counts only on the day it starts.
        for day in ("2026-11-24", "2026-11-29"):
            overnight = book(day, "23:30", status="done", actual_start_time="23:30", actual_end_time="00:30",
                             actual_end_next_day=True)
            assert overnight["actual_end_next_day"] == 1
        book("2026-11-26", "09:00", status="cancelled")
        assert found() == []  # four visits on three days
        book("2026-11-27", "09:00")
        finding, = found()
        assert finding["target_key"] == f"week:{pid}:2026-11-23" and len(finding["visits"]) == 5
        assert finding["detail"] == {"patient_id": pid, "period": "week", "from": "2026-11-23", "count": 4, "limit": 3,
                                     "unit": "days", "label": "訪問日数"}
        assert found(allowed=set()) == []
        homecare_checks.dismiss(db, finding["rule"], finding["target_key"], finding["fingerprint"], note="", actor=me)
        assert found() == [] and len(found(registry_of(2))) == 1  # accepted at three days, not at another limit
    finally:
        db.close()


def test_a_second_module_counts_its_deadline_with_the_office_calendar(tmp_path):
    """The module reads the office's own calendar through the core and has no holiday table or counting of its own."""
    def read(db, route, params, **context):
        due = datetime.date.fromisoformat(params["due"])
        loaded = homecare_calendar.load(db, due - datetime.timedelta(days=30), due)
        return homecare_calendar.business_days_before(due, 2, loaded)._asdict()

    registry = homecare_modules.Registry([pharmacy_module.MODULE, homecare_modules.Module(
        "nursing", "合成職種", api=SimpleNamespace(read=read, WRITES={}))])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)

    def target():
        return homecare_api.read(db, "nursing/deadline", {"due": "2027-02-15"}, registry=registry)

    try:
        admin = first_staff(db, registry, (), "合成 管理者")["staff_id"]
        # Weekends alone: the 12th (Friday) and the 11th, in a year nobody has confirmed.
        assert target() == {"day": datetime.date(2027, 2, 11), "unconfirmed": True}
        homecare_calendar.save(db, {"day": "2027-02-11", "kind": "holiday", "name": "建国記念の日"}, actor=admin,
                               expected_version=0)
        homecare_calendar.confirm_year(db, 2027, True, actor=admin, expected_version=0, expected_revision=1)
        assert target() == {"day": datetime.date(2027, 2, 10), "unconfirmed": False}
    finally:
        db.close()


# --- reports a module contributes (#1177) -------------------------------------------------------------------------

DAY = "2026-11-24"


def _notes_rows(db, registry, scope, *, actor, allowed):
    """One row per patient of the synthetic list, limited as the contract asks."""
    patients = homecare_outputs.scoped_patients(db, scope, actor=actor, allowed=allowed)
    return [{"standard": [row["name"], "=1+1"], "nursing_detail": [row["name"], None, row["phone"]]}
            for row in db.execute("SELECT patient_id,name,phone FROM patients ORDER BY patient_id")
            if patients is None or row["patient_id"] in patients]


def _notes_report(**changes):
    values = {"label": "合成の一覧", "formats": ("print", "csv"),
              "fieldsets": {"standard": ("患者", "メモ"), "nursing_detail": ("患者", "メモ", "電話")},
              "clean_scope": homecare_outputs.day_scope, "rows": _notes_rows, **changes}
    return Report(**values)


def reporting_nursing(reports=None, outputs=None):
    return nursing_with(outputs={"nursing.notes": "合成の一覧"} if outputs is None else outputs,
                        api=SimpleNamespace(REPORTS={"nursing.notes": _notes_report()} if reports is None else reports))


@pytest.fixture
def reporting(tmp_path):
    registry = homecare_modules.Registry([pharmacy_module.MODULE, reporting_nursing()])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    actor = first_staff(db, registry, ("nursing.nurse",), "合成 看護")["staff_id"]
    yield db, registry, actor
    db.close()


def _report(db, registry, actor, *, allowed=None, **body):
    return homecare_api.write(db, "output", {"actor": actor, "report": "nursing.notes", "format": "print",
                                             "scope": {"date": DAY}, **body}, registry=registry, allowed=allowed)


def test_a_contributed_report_prints_and_saves_through_the_core_and_is_recorded(reporting):
    db, registry, actor = reporting
    patient(db, registry, actor)
    assert _report(db, registry, actor, fieldset="nursing_detail") == {
        "title": "合成の一覧", "date": DAY, "columns": ["患者", "メモ", "電話"],
        "rows": [["合成 花子", "", "000-0000-0000"]], "count": 1}
    saved = _report(db, registry, actor, format="csv")
    assert saved.data.decode("utf-8-sig") == "患者,メモ\r\n合成 花子,'=1+1\r\n"  # the core's formula guard
    assert saved.headers == (("Content-Disposition", f'attachment; filename="nursing.notes-{DAY}.csv"'),)
    assert [tuple(row) for row in db.execute(
        "SELECT report,format,fieldset,row_count,actor_staff_id FROM output_events ORDER BY output_id")] == [
        ("nursing.notes", "print", "nursing_detail", 1, actor), ("nursing.notes", "csv", "standard", 1, actor)]
    assert db.execute("SELECT count(*) FROM output_event_chain").fetchone()[0] == 2
    assert homecare_output_chain.verify(db)["ok"]


def test_a_contributed_report_keeps_the_launch_scope(reporting):
    db, registry, actor = reporting
    inside = patient(db, registry, actor)["patient_id"]
    outside = records.create(db, "patient", {"name": "範囲外 太郎", "kana": "ハンイガイ", "phone": "0"},
                             actor=actor, registry=registry)["patient_id"]
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    assert _report(db, registry, actor)["count"] == 2
    assert [row[0] for row in _report(db, registry, actor, allowed={11})["rows"]] == ["合成 花子"]


def test_a_contributed_report_refuses_what_it_cannot_check(reporting):
    db, registry, actor = reporting
    for change in ({"expected_visits": []}, {"fieldset": "address"}, {"scope": {"date": "2026-02-30"}},
                   {"scope": {"date": DAY, "note": "合成"}}, {"format": "pdf"}):
        with pytest.raises(records.InvalidFields):
            _report(db, registry, actor, **change)
    disabled = homecare_modules.Registry([pharmacy_module.MODULE], bundled=(pharmacy_module.MODULE, reporting_nursing()))
    with pytest.raises(ValueError, match="output_unknown"):
        _report(db, disabled, actor)
    assert db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 0
    # The history still names what the disabled module printed, and the columns it held.
    assert disabled.describe()["known_reports"] == {"nursing.notes": {
        "label": "合成の一覧", "fieldsets": {"standard": ["患者", "メモ"], "nursing_detail": ["患者", "メモ", "電話"]}}}
    assert "reports" not in disabled.describe()


def test_a_report_whose_rows_do_not_match_its_columns_is_neither_given_nor_recorded(tmp_path):
    broken = _notes_report(rows=lambda *_args, **_kwargs: [{"standard": ["列が足りない"]}])
    registry = homecare_modules.Registry([reporting_nursing({"nursing.notes": broken})])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        actor = first_staff(db, registry, ("nursing.nurse",), "合成 看護")["staff_id"]
        with pytest.raises(RuntimeError, match="does not match its columns"):
            _report(db, registry, actor)
        assert db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 0
    finally:
        db.close()


def test_the_screen_learns_of_contributed_reports_only_when_there_are_any():
    described = homecare_modules.Registry([pharmacy_module.MODULE, reporting_nursing()]).describe()
    assert described["reports"] == {"nursing.notes": {
        "label": "合成の一覧", "formats": ["print", "csv"], "expects_visits": False,
        "fieldsets": {"standard": ["患者", "メモ"], "nursing_detail": ["患者", "メモ", "電話"]}}}
    checked = reporting_nursing({"nursing.notes": _notes_report(expects_visits=True)})
    assert homecare_modules.Registry([checked]).describe()["reports"]["nursing.notes"]["expects_visits"] is True
    assert {"reports", "known_reports"}.isdisjoint(homecare_catalog.registry(["pharmacy"]).describe())


@pytest.mark.parametrize("reports,outputs", [
    ([], None),
    ({"nursing.other": _notes_report()}, None),
    ({"pharmacy.notes": _notes_report()}, None),
    ({"daily-visits": _notes_report()}, None),
    ({"nursing.notes": {"label": "合成の一覧"}}, None),
    ({"nursing.notes": _notes_report(label="別の名前")}, None),
    ({"nursing." + "n" * 60: _notes_report()}, {"nursing." + "n" * 60: "合成の一覧"}),
])
def test_a_report_its_module_does_not_declare_is_refused_even_while_disabled(reports, outputs):
    module = reporting_nursing(reports, outputs)
    for given in ({"modules": [module]}, {"modules": [], "bundled": (module,)}):
        with pytest.raises(ValueError, match="report"):
            homecare_modules.Registry(**given)


@pytest.mark.parametrize("change", [
    {"label": ""}, {"formats": ()}, {"formats": ("pdf",)}, {"formats": ["print"]}, {"fieldsets": {}},
    {"fieldsets": {"standard": ()}}, {"fieldsets": {"n" * 41: ("患者",)}}, {"rows": None}, {"clean_scope": None}])
def test_a_malformed_report_is_refused(change):
    with pytest.raises(ValueError, match="malformed report"):
        _notes_report(**change)


# --- how long each occupation keeps its records (#1191) -----------------------------------------------------------

def _keeping_module(name, days):
    """A module whose one kind of record was completed on ``days``; None is a record without its completion day."""
    key = f"{name}.keep_years"
    return homecare_modules.Module(name, name, settings={key: {
        "label": "合成の保存期間（年）", "type": "int", "default": None, "nullable": True, "min": 1, "max": 100,
        "admin_only": True}}, record_retention={f"{name}.record": homecare_modules.RecordRetention(
            f"{name}の記録", key, lambda db, patient_ids: [
                {"record_id": number, "patient_id": patient_ids[0], "completed_on": day}
                for number, day in enumerate(days, 1)])})


def _keep_years(db, registry, actor, name, years, version=0):
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, registry, actor, [
            {"key": f"{name}.keep_years", "value": years, "expected_version": version}],
            reason="合成の変更", admin=True, resident=True)


def test_two_occupations_show_their_own_keeping_periods_from_their_settings_alone(tmp_path):
    nursing, clinic = _keeping_module("nursing", ["2024-12-20", None]), _keeping_module("clinic", ["2024-12-20"])
    registry = homecare_modules.Registry([nursing, clinic])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        actor = first_staff(db, registry, ("core.other",), "合成 職員")["staff_id"]
        pid = patient(db, registry, actor)["patient_id"]

        def shown(today, rules=registry):
            return [(item["kind"], item["until"], item["past"])
                    for item in homecare_retention.of_patient(db, rules, pid, today=today)]

        # No period set: no last day, and nothing is past.
        assert shown("2099-01-01") == [("nursing.record", None, False)] * 2 + [("clinic.record", None, False)]
        _keep_years(db, registry, actor, "nursing", 2)
        _keep_years(db, registry, actor, "clinic", 5)
        # The day itself is still inside the period; a record without its completion day never gets a last day.
        assert shown("2026-12-20") == [
            ("nursing.record", "2026-12-20", False), ("nursing.record", None, False), ("clinic.record", "2029-12-20", False)]
        assert [past for _kind, _until, past in shown("2026-12-21")] == [True, False, False]
        assert shown("2029-12-21")[2] == ("clinic.record", "2029-12-20", True)
        # A disabled module's records keep their name and period.
        disabled = homecare_modules.Registry([clinic], bundled=(nursing, clinic))
        assert sorted(shown("2026-12-21", disabled), key=repr) == sorted(shown("2026-12-21"), key=repr)
        assert disabled.describe()["record_retention"] == {"nursing.record": "nursingの記録", "clinic.record": "clinicの記録"}
        item = homecare_api.read(db, "record-retention", {"patient": str(pid)}, registry=registry)["items"][0]
        assert (item["label"], item["record_id"], item["completed_on"], item["years"]) == ("nursingの記録", 1, "2024-12-20", 2)
    finally:
        db.close()


def test_a_keeping_period_never_deletes_a_record(tmp_path, monkeypatch):
    """Neither changing the period nor the existing deletions touch a record past it, and no deletion reads it."""
    def completed(db, patient_ids):
        return [dict(row) for row in db.execute(
            "SELECT note_id AS record_id,patient_id,'2000-01-01' AS completed_on FROM nursing_case_notes")]

    key = "nursing.notes.keep_years"
    module = nursing_with(
        nursing_migrations(tmp_path),
        settings={key: {"label": "合成の保存期間（年）", "type": "int", "default": None, "nullable": True, "min": 1, "max": 100}},
        record_retention={"nursing.case_note": homecare_modules.RecordRetention("合成の記録", key, completed)})
    registry = homecare_modules.Registry([module])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        actor = first_staff(db, registry, ("nursing.nurse",), "合成 看護")["staff_id"]
        pid = patient(db, registry, actor)["patient_id"]
        db.execute("INSERT INTO nursing_case_notes(patient_id,note,created_at,updated_at) VALUES(?,'合成',1,1)", (pid,))

        def past():
            item, = homecare_retention.of_patient(db, registry, pid)
            return item["past"]

        assert past() is False
        statements, connect = [], sqlite3.connect

        def traced(*args, **kwargs):
            opened = connect(*args, **kwargs)
            opened.set_trace_callback(statements.append)
            return opened

        for version, years in enumerate((2, 1)):
            with homecare_store.transaction(db):
                homecare_settings.update_tx(db, registry, actor, [{"key": key, "value": years, "expected_version": version}],
                                            reason="合成の変更", admin=True, resident=True)
            assert past() is True
            with monkeypatch.context() as patched:
                patched.setattr(sqlite3, "connect", traced)  # a deletion may open its own connection
                db.set_trace_callback(statements.append)
                homecare_audio_retention.purge(db, registry=registry)
                homecare_files.prune_withdrawn(db, homecare_files.root_for(db))
                homecare_write_requests.prune(db)
                db.set_trace_callback(None)
            assert db.execute("SELECT count(*) FROM nursing_case_notes").fetchone()[0] == 1
        # Whatever function reads a setting, SQLite sees the statement: each names one key, and never the period's.
        read = [statement for statement in statements if "homecare_settings" in statement]
        assert any("'core.security.output_retention_days'" in statement for statement in read)
        assert all("WHERE key='" in statement and key not in statement for statement in read)
    finally:
        db.close()


# --- audit names and dated request keys by declaration alone (#1011) ----------------------------------------------

AUDIT_NAMES = {"audit_kinds": {"nursing.case_note.sign": "合成記録の署名"},
               "audit_nouns": {"nursing": "合成職種の記録", "nursing.case_note": "合成記録"}}


def test_a_modules_audit_kinds_are_named_by_its_declaration_even_while_disabled(tmp_path):
    module = nursing_with(nursing_migrations(tmp_path), **AUDIT_NAMES)
    registry = homecare_modules.Registry([module])
    names = {"nursing.case_note.sign": "合成記録の署名", "nursing.case_note.create": "合成記録の登録",
             "nursing.shift.update": "合成職種の記録の変更", "nursing.case_note.unheard": "その他の操作",
             "patient.create": "患者の登録"}
    disabled = homecare_modules.Registry([], bundled=(module,))
    for rules in (registry, disabled):
        assert {kind: homecare_history.kind_label(kind, rules) for kind in names} == names
    # An installation whose code does not ship the module has no name for its kinds, and shows no code.
    assert homecare_history.kind_label("nursing.case_note.sign", homecare_modules.Registry([])) == "その他の操作"
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        actor = first_staff(db, registry, ("nursing.nurse",), "合成 看護")["staff_id"]
        with homecare_store.transaction(db):
            homecare_store.audit(db, actor, "nursing.case_note.sign", 1, None, {"note_id": 1})
        page = homecare_api.read(db, "audit-log", {"actor": str(actor), "kind_label": "合成記録の署名"}, registry=disabled)
        assert [(item["kind"], item["kind_label"]) for item in page["items"]] == [
            ("nursing.case_note.sign", "合成記録の署名")]
        assert {"label": "合成記録の署名"} in page["kinds"]
    finally:
        db.close()


@pytest.mark.parametrize("slots", [{"audit_kinds": {"pharmacy.prescription.void": "合成"}},
                                   {"audit_kinds": {"nursing": "合成"}},
                                   {"audit_nouns": {"patient": "合成"}}])
def test_an_audit_name_outside_the_modules_namespace_is_refused(slots):
    with pytest.raises(ValueError, match="outside its namespace"):
        homecare_modules.Module("nursing", "合成職種", **slots)


def test_a_module_op_takes_a_dated_request_key_by_declaration_alone(tmp_path):
    runs = []

    def write(db, op, body, *, registry, staff_id, allowed, **_context):
        return homecare_write_requests.once(db, "nursing/" + op, body, lambda clean: runs.append(clean) or {"run": len(runs)},
                                            staff_id=staff_id, allowed=allowed, registry=registry)

    def entry(**declared):
        return homecare_registry.write(write, level="nonclinical_write", **declared)

    api = SimpleNamespace(write=write, WRITES={"note.create": entry(dated_request_key=True), "note.update": entry()})
    registry = homecare_modules.Registry([pharmacy_module.MODULE, homecare_modules.Module("nursing", "合成職種", api=api)])
    assert registry.dated_ops == {
        "pharmacy/prescription.create", "pharmacy/prescription.reconcile",
        "pharmacy/life-rule.save", "pharmacy/life-event.save",
        "pharmacy/life-exception.save", "pharmacy/onsite.save", "pharmacy/home-observation.save",
        "nursing/note.create",
    }
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        def post(op, age=0):
            key = f"{int((time.time() - age) * 1000)}-synthetic-request-key"
            body = {"values": {"note": "合成"}, "request_key": key}
            return body, homecare_api.write(db, op, body, registry=registry, allowed=None)

        body, answer = post("nursing/note.create")
        assert answer == {"run": 1}
        assert homecare_api.write(db, "nursing/note.create", body, registry=registry, allowed=None) == answer
        assert runs == [{"values": {"note": "合成"}}]
        # Too old to be new, no date at all, and a route that does not declare it.
        with pytest.raises(records.InvalidFields):
            post("nursing/note.create", age=homecare_write_requests.RETENTION_S)
        with pytest.raises(records.InvalidFields):
            homecare_api.write(db, "nursing/note.create", {"request_key": "synthetic-request-key"}, registry=registry, allowed=None)
        with pytest.raises(records.InvalidFields):
            post("nursing/note.update")
        assert len(runs) == 1
    finally:
        db.close()
