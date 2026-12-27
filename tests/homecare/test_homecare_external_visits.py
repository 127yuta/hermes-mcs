"""他の事業所の訪問の予定 — 完全合成。"""
from contextlib import closing
import dataclasses
import sqlite3
from unittest.mock import Mock

import pytest

import homecare_api
import homecare_catalog
import homecare_external_visits as external
import homecare_modules
import homecare_records
import homecare_schema_contract as contract
import homecare_search
import homecare_store
import homecare_testkit
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db, name="合成 職員")


def test_biweekly_expansion(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, REGISTRY, {"patient_id": pid, "kind": "house_call", "rule": "biweekly", "weekday": 2,
                                      "start_date": "2026-01-07", "end_date": "2026-03-31"}, actor=actor)
    dates = external.occurrences(row, horizon_days=120, today="2026-01-01")
    assert dates[0] == "2026-01-07" and dates[1] == "2026-01-21"
    assert len(dates) == 6  # 1/7, 1/21, 2/4, 2/18, 3/4, 3/18
    assert all(d <= "2026-03-31" for d in dates)


def test_single_date_and_target_xor(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, REGISTRY, {"patient_id": pid, "kind": "nursing", "start_date": "2026-01-10"}, actor=actor)
    assert external.occurrences(row) == ["2026-01-10"]
    import homecare_facilities as facilities
    facility = facilities.create_facility(db, {"name": "合成施設", "address": "合成市1-1"}, actor=actor)
    for target in ({"patient_id": pid, "facility_id": facility["facility_id"]}, {}):
        with pytest.raises(homecare_records.InvalidFields) as exc, homecare_store.transaction(db):
            external.create_tx(db, REGISTRY, {**target, "kind": "nursing", "start_date": "2026-01-10"}, actor=actor)
        assert exc.value.fields == ["patient_id"]
    assert db.execute("SELECT COUNT(*) FROM external_visits").fetchone()[0] == 1


def test_facility_rows_default_to_residents_with_individual_exception(world):
    db, actor, pid = world
    import homecare_facilities as facilities
    facility = facilities.create_facility(db, {"name": "合成施設", "address": "合成市1-1"}, actor=actor)
    fid = facility["facility_id"]
    with homecare_store.transaction(db):
        external.create_tx(db, REGISTRY, {"facility_id": fid, "kind": "house_call", "rule": "weekly",
                                               "weekday": 4, "start_date": "2026-01-08"}, actor=actor)
    # 入居していない患者には出ない
    assert external.of_patient(db, pid) == []
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,?)",
               (pid, fid, "2026-01-01"))
    rows = external.of_patient(db, pid)
    assert len(rows) == 1 and rows[0].get("from_facility") is True
    # 患者個別の行があると施設の行は隠れる
    with homecare_store.transaction(db):
        external.create_tx(db, REGISTRY, {"patient_id": pid, "kind": "house_call", "rule": "weekly", "weekday": 4,
                                "start_date": "2026-01-08"}, actor=actor)
    rows = external.of_patient(db, pid)
    assert len(rows) == 1 and not rows[0].get("from_facility")


@pytest.mark.parametrize("invalid,field", [
    ({"start_date": "2026-02-29"}, "start_date"), ({"end_date": "2026-02-31"}, "end_date"),
    ({"start_time": "26:15"}, "start_time"), ({"start_time": "15:00", "end_time": "14:00"}, "end_time"),
    ({"end_time": "15:60"}, "end_time"), ({"rule": "weekly", "weekday": True}, "weekday"),
])
def test_off_schedule_data_is_rejected_before_insert(world, invalid, field):
    db, actor, pid = world
    values = {"patient_id": pid, "kind": "house_call", "start_date": "2026-02-28"}
    with pytest.raises(homecare_records.InvalidFields) as exc, homecare_store.transaction(db):
        external.create_tx(db, REGISTRY, {**values, **invalid}, actor=actor)
    assert field in exc.value.fields
    assert not external.of_patient(db, pid)


def test_occurrence_preview_keeps_the_patient_and_month_end(world, monkeypatch):
    db, actor, pid = world
    monkeypatch.setattr(visits, "site_today", lambda: "2028-02-01")
    with homecare_store.transaction(db):
        row = external.create_tx(db, REGISTRY, {"patient_id": pid, "kind": "house_call", "start_date": "2028-01-31",
                                      "rule": "monthly", "weekday": 0, "end_date": "2028-04-30"}, actor=actor)
    assert external.preview(db, row, pid)["dates"] == ["2028-02-29", "2028-03-31"]
    assert not external.preview(db, row, pid, day="2028-03-29")["days"]
    assert external.preview(db, row, pid, day="2028-04-30")["dates"] == ["2028-04-30"]
    with pytest.raises(homecare_records.InvalidFields):
        external.preview(db, row, pid, day="2028-02-30")
    with pytest.raises(ValueError, match="not_found"):
        external.preview(db, row, pid + 1)


def test_shared_occurrence_follows_residency_through_the_last_day(world, monkeypatch):
    db, actor, pid = world
    import homecare_facilities as facilities
    fid = facilities.create_facility(db, {"name": "合成施設", "address": "合成市2"}, actor=actor)["facility_id"]
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (pid, fid, "2027-02-01", "2027-02-28"))
    with homecare_store.transaction(db):
        row = external.create_tx(db, REGISTRY, {"facility_id": fid, "kind": "helper", "start_date": "2027-03-02"}, actor=actor)
    monkeypatch.setattr(visits, "site_today", lambda: "2027-01-31")
    assert not external.of_patient(db, pid)
    monkeypatch.setattr(visits, "site_today", lambda: "2027-02-28")
    shared, = external.of_patient(db, pid)
    assert shared["from_facility"] and shared["facility_name"] == "合成施設"
    with pytest.raises(homecare_records.InvalidFields), homecare_store.transaction(db):
        external.update_tx(db, REGISTRY, row["external_id"], {"patient_id": pid, "facility_id": None},
                           expected_version=row["version"], actor=actor, context_patient=pid)
    monkeypatch.setattr(visits, "site_today", lambda: "2027-03-01")
    assert not external.of_patient(db, pid)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"), homecare_store.transaction(db):
        external.update_tx(db, REGISTRY, row["external_id"], {"active": 0},
                           expected_version=row["version"], actor=actor, context_patient=pid)
    assert external.get(db, row["external_id"])["active"]


def test_update_keeps_done_visits(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, REGISTRY, {"patient_id": pid, "kind": "house_call", "start_date": "2026-01-10"}, actor=actor)
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.physician_joint",
                                         "visit_date": "2026-01-10", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        external.update_tx(db, REGISTRY, row["external_id"], {"start_date": "2026-01-17"},
                           expected_version=row["version"], actor=actor)
    unchanged = db.execute("SELECT visit_date FROM visits WHERE visit_id=?", (visit["visit_id"],)).fetchone()
    assert unchanged["visit_date"] == "2026-01-10"


# --- kinds declared by a module (#1179) ---

@pytest.fixture
def care(monkeypatch):
    """The registries with a synthetic second module enabled and disabled; it is shipped either way."""
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "care", homecare_modules.Module(
        "care", "合成職種", external_visit_kinds={"care.monitoring": "合成のモニタリング訪問",
                                              "care.survey": "合成の調査訪問"}))
    return homecare_catalog.registry(["pharmacy", "care"]), homecare_catalog.registry(["pharmacy"])


def _create(db, registry, actor, **values):
    return homecare_api.write(db, "external-visit.create", {"actor": actor, "values": {
        "start_date": "2026-01-10", **values}}, registry=registry, allowed=None)["record"]


def _update(db, registry, actor, row, **values):
    return homecare_api.write(db, "external-visit.update", {"actor": actor, "id": row["external_id"],
                              "expected_version": row["version"], "values": values}, registry=registry, allowed=None)["record"]


def _read(db, registry, patient):
    return homecare_api.read(db, "external-visits", {"patient": str(patient)}, registry=registry)


def test_a_module_adds_a_kind_that_stays_readable_after_it_is_disabled(world, care):
    db, actor, pid = world
    enabled, disabled = care
    row = _create(db, enabled, actor, patient_id=pid, kind="care.monitoring")
    reply = _read(db, enabled, pid)
    assert reply["items"][0]["kind"] == "care.monitoring"
    assert list(reply["kinds"]) == [*external.KINDS, "care.monitoring", "care.survey"]

    reply = _read(db, disabled, pid)
    assert reply["items"][0]["external_id"] == row["external_id"]
    assert reply["kinds"] == external.KINDS
    assert reply["labels"]["care.monitoring"] == "合成のモニタリング訪問"
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _create(db, disabled, actor, patient_id=pid, kind="care.monitoring")
    assert refused.value.fields == ["kind"]

    # The stored row can still be corrected and ended, but not moved to another kind of the disabled module.
    row = _update(db, disabled, actor, row, note="合成のメモ")
    assert (row["kind"], row["note"]) == ("care.monitoring", "合成のメモ")
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _update(db, disabled, actor, row, kind="care.survey")
    assert refused.value.fields == ["kind"]
    row = _update(db, disabled, actor, row, active=0)
    assert row["active"] == 0

    # Reopening the ended row would be a new plan of the disabled kind.
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _update(db, disabled, actor, row, active=1, start_date="2026-02-10")
    assert refused.value.fields == ["active"]
    assert external.get(db, row["external_id"]) == row
    assert _update(db, enabled, actor, row, active=1)["active"] == 1


@pytest.mark.parametrize("kind", ["care.unknown", "unknown", "", None, ["house_call"], {}])
def test_an_undeclared_kind_is_refused(world, care, kind):
    db, actor, pid = world
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _create(db, care[0], actor, patient_id=pid, kind=kind)
    assert refused.value.fields == ["kind"]
    row = _create(db, care[0], actor, patient_id=pid, kind="helper")
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _update(db, care[0], actor, row, kind=kind)
    assert refused.value.fields == ["kind"]


def test_a_module_declares_external_kinds_in_its_own_namespace():
    with pytest.raises(ValueError, match="outside its namespace"):
        homecare_modules.Module("care", "合成職種", external_visit_kinds={"house_call": "合成"})


def test_a_module_kind_hides_the_same_kind_of_the_facility(world, care):
    db, actor, pid = world
    import homecare_facilities as facilities
    fid = facilities.create_facility(db, {"name": "合成施設", "address": "合成市1-1"}, actor=actor)["facility_id"]
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,?)",
               (pid, fid, "2026-01-01"))
    for kind in ("care.monitoring", "care.survey"):
        _create(db, care[0], actor, facility_id=fid, kind=kind)
    own = _create(db, care[0], actor, patient_id=pid, kind="care.monitoring")
    assert [(row["external_id"] == own["external_id"], row["kind"], bool(row.get("from_facility")))
            for row in external.of_patient(db, pid)] == [(True, "care.monitoring", False), (False, "care.survey", True)]


def test_search_names_the_kind_of_a_disabled_module(world, care):
    db, actor, pid = world
    _create(db, care[0], actor, patient_id=pid, kind="care.monitoring")
    results = Mock()
    homecare_search.LedgerSearch(db, results, registry=care[1], allowed=None, patients=None, projects=None,
                                 actor=actor).visits()
    assert [call.kwargs["title"] for call in results.add.call_args_list] == ["合成のモニタリング訪問"]


# --- the migration that lifted the fixed list ---

def _core_with(folder, count, **extra):
    """The core with only its first ``count`` migrations, plus ``extra`` files."""
    folder.mkdir()
    core = REGISTRY.modules[0]
    for _number, name, sql, _digest in homecare_store._compiled_migrations(core.migrations)[:count]:
        (folder / name).write_text(sql, encoding="utf-8")
    for name, sql in extra.items():
        (folder / f"{name}.sql").write_text(sql, encoding="utf-8")
    pharmacy = homecare_testkit.pharmacy_before_core_coverages(folder)
    return [dataclasses.replace(core, migrations=folder), pharmacy]


def _state(db):
    return ([tuple(row) for row in db.execute("SELECT * FROM external_visits ORDER BY external_id")],
            [tuple(row) for row in db.execute("SELECT * FROM pharmacy_visit_run_details")])


def test_lifting_the_fixed_kinds_keeps_every_row_and_the_visit_that_refers_to_one(tmp_path):
    entries = homecare_store._compiled_migrations(REGISTRY.modules[0].migrations)
    (number,) = [entry[0] for entry in entries if entry[1].endswith("_external_visit_kinds.sql")]
    before = _core_with(tmp_path / "before", number - 1)
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, before)) as db:
        import homecare_facilities as facilities
        actor = homecare_testkit.first_staff(db)["staff_id"]
        pid = homecare_testkit.old_row(db, "patients", name="合成 患者", phone="0")
        fid = facilities.create_facility(db, {"name": "合成施設", "address": "合成市1-1"}, actor=actor)["facility_id"]
        gone = _create(db, REGISTRY, actor, patient_id=pid, kind="helper")
        db.execute("DELETE FROM external_visits WHERE external_id=?", (gone["external_id"],))
        _create(db, REGISTRY, actor, facility_id=fid, kind="daycare", rule="weekly", weekday=2, end_date="2026-06-30")
        ended = _create(db, REGISTRY, actor, patient_id=pid, kind="nursing", note="合成のメモ", source="candidate")
        _update(db, REGISTRY, actor, ended, active=0)
        call = _create(db, REGISTRY, actor, patient_id=pid, kind="house_call", start_time="13:30", end_time="14:00")
        # Without a row that refers to the table, a rebuild that breaks the reference would pass unnoticed.
        visit = homecare_testkit.old_row(db, "visits", patient_id=pid, staff_id=actor, kind="pharmacy.physician_joint",
                                         visit_date="2026-01-10")
        episode = db.execute("INSERT INTO pharmacy_visit_episodes(visit_id,patient_id,created_at,updated_at) "
                             "VALUES(?,?,0,0)", (visit, pid)).lastrowid
        db.execute("INSERT INTO pharmacy_visit_run_details VALUES(?,?,NULL,'','','','','','','',0)",
                   (episode, call["external_id"]))
        rows, shape = _state(db), contract.schema_dump(db)
    assert len(rows[0]) == 3 and len(rows[1]) == 1

    broken = _core_with(tmp_path / "broken", number, **{f"{number + 1:04d}_broken": "INSERT INTO missing_table VALUES(1);"})
    with pytest.raises(sqlite3.OperationalError):
        homecare_store.connect(path, broken)
    with closing(homecare_store.connect(path, before)) as db:
        assert (_state(db), contract.schema_dump(db)) == (rows, shape)

    with closing(homecare_store.connect(tmp_path / "fresh.db", REGISTRY.modules)) as db:
        fresh = contract.schema_dump(db)
    for _attempt in ("upgrade", "reconnect"):
        with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
            assert (_state(db), contract.schema_dump(db)) == (rows, fresh)
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("DELETE FROM external_visits WHERE external_id=?", (call["external_id"],))
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE external_visits SET kind=''")
