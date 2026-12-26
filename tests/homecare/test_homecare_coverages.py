"""患者の保険の別を core の経路で登録・読取りする（#1186）: 薬局が無効の事業所と、移行が済む前の拒否 — 完全合成。"""
from contextlib import closing
from datetime import date

import pytest

import homecare_api
import homecare_coverages as coverages
import homecare_history
import homecare_modules
import homecare_records
import homecare_stats
import homecare_store
import homecare_testkit as kit
import office_report
import office_report_homecare
import pharmacy_coverages
from homecare_testkit import REGISTRY
from test_homecare_composition import nursing_migrations, nursing_module
from test_pharmacy_migration_acceptance import LEGACY, before_the_move, seed_coverages

CORE_ONLY = homecare_modules.Registry([], bundled=REGISTRY.modules[1:])


def _values(patient, **changed):
    return {"patient_id": patient, "kind": "care", "care_level": "要介護1", "started_on": "2026-01-01",
            "confirmed_on": "2026-01-01", "confirmed_method": "card", **changed}


def _write(db, op, registry=CORE_ONLY, **body):
    return homecare_api.write(db, op, body, registry=registry, allowed=None)["record"]


def _read(db, route, registry=CORE_ONLY, **params):
    return homecare_api.read(db, route, params, registry=registry, allowed=None)


def _last_kind(db):
    return db.execute("SELECT kind FROM audit_events ORDER BY event_id DESC").fetchone()[0]


@pytest.mark.parametrize("second", [False, True], ids=["core-only", "synthetic-module"])
def test_an_office_without_the_pharmacy_registers_corrects_and_reads_a_coverage(tmp_path, second):
    registry = homecare_modules.Registry([nursing_module(nursing_migrations(tmp_path))]) if second else CORE_ONLY
    with closing(homecare_store.connect(tmp_path / "homecare.db", registry.modules)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (LEGACY,)).fetchone()
        actor, patient = kit.staff_and_patient(db)
        assert _read(db, "coverage-on", registry, patient=str(patient), date="2026-01-15") == {
            "coverage": None, "pending": False}
        first = _write(db, "coverage.create", registry, actor=actor, values=_values(patient))
        assert _last_kind(db) == "coverage.create"
        with pytest.raises(ValueError, match="coverage_overlap") as refusal:
            _write(db, "coverage.create", registry, actor=actor, values=_values(patient, started_on="2026-02-01"))
        assert homecare_api.error_body(refusal.value) == {"error": "coverage_overlap"}
        _write(db, "coverage.update", registry, actor=actor, id=first["coverage_id"], expected_version=1,
               values={"ended_on": "2026-01-15"})
        assert _last_kind(db) == "coverage.update"
        # 月の途中で医療保険に切り替わる。
        _write(db, "coverage.create", registry, actor=actor,
               values=_values(patient, kind="medical", care_level="", started_on="2026-01-16"))
        for day, kind in (("2026-01-15", "care"), ("2026-01-16", "medical")):
            assert _read(db, "coverage-on", registry, patient=str(patient), date=day)["coverage"]["kind"] == kind
        listed = _read(db, "coverages", registry, patient=str(patient))
        assert [row["kind"] for row in listed["items"]] == ["medical", "care"] and listed["pending"] is False
        with pytest.raises(ValueError, match="bad_request"):
            _read(db, "coverage-on", registry, patient=str(patient), date="2026-13-01")


def test_the_pharmacy_and_the_core_share_the_periods_and_keep_their_own_audit_kinds(db):
    actor, patient = kit.staff_and_patient(db)
    row = _write(db, "pharmacy/coverage.create", REGISTRY, actor=actor, values=_values(patient))
    assert _last_kind(db) == "pharmacy.coverage.create"
    for op in ("coverage.create", "pharmacy/coverage.create"):
        with pytest.raises(ValueError, match="coverage_overlap") as refusal:
            _write(db, op, REGISTRY, actor=actor, values=_values(patient, started_on="2026-02-01"))
        assert homecare_api.error_body(refusal.value) == {"error": "coverage_overlap"}
    _write(db, "coverage.update", REGISTRY, actor=actor, id=row["coverage_id"], expected_version=1, values={"note": "合成"})
    _write(db, "pharmacy/coverage.update", REGISTRY, actor=actor, id=row["coverage_id"], expected_version=2,
           values={"note": ""})
    assert _last_kind(db) == "pharmacy.coverage.update"
    assert _read(db, "coverages", REGISTRY, patient=str(patient))["items"] == \
        _read(db, "pharmacy/coverages", REGISTRY, patient=str(patient))["items"]
    assert homecare_history.kind_label("coverage.create") == "保険の別の登録"


def test_the_day_of_many_patients_matches_each_patients_day(db):
    actor, first = kit.staff_and_patient(db)
    others = [homecare_records.create(db, "patient", {"name": f"合成 {n}", "phone": "0"}, actor=actor,
                                      registry=REGISTRY)["patient_id"] for n in range(2)]
    patients = [first, *others]
    pharmacy_coverages.create(db, _values(first, ended_on="2026-01-31"), actor=actor)
    pharmacy_coverages.create(db, _values(first, started_on="2026-02-01", care_level="要介護2"), actor=actor)
    pharmacy_coverages.create(db, _values(others[0], started_on="2026-02-01"), actor=actor)
    for day in ("2025-12-31", "2026-01-31", "2026-02-01"):
        assert coverages.on_day_of(db, patients, day) == {pid: coverages.on_day(db, pid, day) for pid in patients}
    assert coverages.on_day_of(db, [], "2026-02-01") == {}
    assert [row and row["care_level"] for row in coverages.on_day_of(db, patients, "2026-02-01").values()] == [
        "要介護2", "要介護1", None]


def _insurance_counts(db, registry):
    """画面の「保険の登録なし」と、業務月報の保険の人数・集計できなかった項目。"""
    day = date(2026, 6, 1)
    report = office_report.Report((day, day), "", 0)
    report.collect("患者", office_report_homecare.patients, db, day, set())
    counts = {row[0]: row[1] for row in report.sections.get("利用中の患者・現在", ()) if row[0] in ("医療保険", "介護保険")}
    return homecare_stats._module_parts(db, registry, day)["patients"]["no_coverage"], counts, report.missing


def test_the_statistics_leave_unmoved_coverages_unread_instead_of_counting_none(tmp_path):
    path = tmp_path / "homecare.db"
    seed_coverages(path, before_the_move(tmp_path))
    with closing(homecare_store.connect(path, CORE_ONLY.modules)) as db:
        assert _insurance_counts(db, CORE_ONLY) == (None, {}, ["患者"])
    # 移した後は、薬局が有効でも無効でも同じ人数になる。
    for registry in (REGISTRY, CORE_ONLY):
        with closing(homecare_store.connect(path, registry.modules)) as db:
            assert _insurance_counts(db, registry) == (0, {"医療保険": 1, "介護保険": 1}, [])


def test_an_unmoved_pharmacy_row_holds_the_core_writes_until_the_pharmacy_is_back(tmp_path):
    path = tmp_path / "homecare.db"
    actor, patient, rows, _reviews = seed_coverages(path, before_the_move(tmp_path))
    with closing(homecare_store.connect(path, CORE_ONLY.modules)) as db:
        listed = _read(db, "coverages", patient=str(patient))
        assert (listed["items"], listed["pending"]) == ([], True)
        assert _read(db, "coverage-on", patient=str(patient), date="2026-01-15") == {"coverage": None, "pending": True}
        for op, body in (("coverage.create", {"values": _values(patient, started_on="2030-01-01")}),
                         ("coverage.update", {"id": 3, "expected_version": 4, "values": {"note": "合成"}})):
            with pytest.raises(ValueError, match="coverage_migration_pending") as refusal:
                _write(db, op, actor=actor, **body)
            assert homecare_api.error_body(refusal.value) == {"error": "coverage_migration_pending"}
        assert not db.execute("SELECT 1 FROM patient_coverages").fetchone()
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM patient_coverages ORDER BY 1")] == rows
    # 移した後は、薬局をまた無効にしても登録できる。
    with closing(homecare_store.connect(path, CORE_ONLY.modules)) as db:
        assert _read(db, "coverages", patient=str(patient))["pending"] is False
        _write(db, "coverage.update", actor=actor, id=7, expected_version=1, values={"ended_on": "2026-06-30"})
        assert _write(db, "coverage.create", actor=actor, values=_values(patient, started_on="2026-07-01"))["version"] == 1


@pytest.mark.parametrize("used", [False, True], ids=["never-pharmacy", "pharmacy-without-rows"])
def test_with_nothing_to_move_the_core_registers_first_and_the_pharmacy_still_opens(tmp_path, used):
    path = tmp_path / "homecare.db"
    if used:
        homecare_store.connect(path, before_the_move(tmp_path)).close()
    with closing(homecare_store.connect(path, CORE_ONLY.modules)) as db:
        actor, patient = kit.staff_and_patient(db)
        row = _write(db, "coverage.create", actor=actor, values=_values(patient))
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
        assert _read(db, "pharmacy/coverages", REGISTRY, patient=str(patient))["items"] == [row]
        assert not db.execute(f"SELECT 1 FROM {LEGACY}").fetchone()
