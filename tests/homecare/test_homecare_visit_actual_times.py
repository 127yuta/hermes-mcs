"""訪問の実際の開始・終了時刻（core 0049）: migration・検証・実施済みでなくなるときの消去・帳票と集計 — 完全合成。"""
import csv
import dataclasses
import datetime
import io
import json

import pytest

import homecare_api
import homecare_catalog
import homecare_monthly as monthly
import homecare_outputs as outputs
import homecare_records as records
import homecare_store
import homecare_visit_batches as visit_batches
import homecare_visits as visits
from homecare_testkit import old_row

REGISTRY = homecare_catalog.registry(["pharmacy"])
KIND = "pharmacy.home_visit"
DAY = "2026-06-16"
ACTUAL = ("actual_start_time", "actual_end_time", "actual_end_next_day")
MIGRATION = "0049_visit_actual_times.sql"


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _staff(db, actor=None, name="合成 薬剤師"):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]},
                          actor=actor, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 花子"):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000"}, actor=actor,
                          registry=REGISTRY)["patient_id"]


def _world(db):
    actor = _staff(db)
    return actor, _patient(db, actor)


def _visit(db, actor, patient, *, day=DAY, status="planned", **values):
    return visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": KIND, "visit_date": day,
                                        "start_time": "10:00", "status": status, **values}, actor=actor)


def _write(db, op, body, actor):
    return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=None, mcs_patients=list)


def _actual(row):
    return tuple(row[field] for field in ACTUAL)


def _count(db):
    return db.execute("SELECT count(*) FROM visits").fetchone()[0]


def _schema_besides_visits(connection):
    return [tuple(row) for row in connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name<>'visits' ORDER BY type,name")]


# migration: 追加だけ。既存の行は変わらず、3欄は NULL で読める。

def test_the_migration_only_adds_three_null_columns_and_keeps_existing_rows(tmp_path):
    core, *others = REGISTRY.modules
    entries = homecare_store._compiled_migrations(core.migrations)
    (number,) = [entry[0] for entry in entries if entry[1] == MIGRATION]
    assert number == 49
    folder = tmp_path / "core-48"
    folder.mkdir()
    for _number, name, sql, _digest in entries[:number - 1]:
        (folder / name).write_text(sql)
    path = tmp_path / "homecare.db"
    old = homecare_store.connect(path, [dataclasses.replace(core, migrations=folder), *others])
    columns = [row["name"] for row in old.execute("PRAGMA table_info(visits)")]
    assert not set(ACTUAL) & set(columns)
    actor, patient = _staff(old), old_row(old, "patients", name="合成 花子", phone="000")
    old.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,start_time,status,note,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (patient, actor, KIND, DAY, "09:30", "done", "合成", 1.0, 1.0))
    old.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,start_time,status,note,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (patient, None, KIND, DAY, None, "planned", "", 2.0, 2.0))
    old.commit()
    before = [tuple(row) for row in old.execute(f"SELECT {','.join(columns)} FROM visits ORDER BY visit_id")]
    schema = _schema_besides_visits(old)
    old.close()

    # Compare only the schema change under test. Later migrations add their own tables.
    _, name, sql, _ = entries[number - 1]
    (folder / name).write_text(sql)
    migrated = homecare_store.connect(path, [dataclasses.replace(core, migrations=folder), *others])
    try:
        assert [tuple(row) for row in migrated.execute(
            f"SELECT {','.join(columns)} FROM visits ORDER BY visit_id")] == before
        assert [tuple(row) for row in migrated.execute(
            f"SELECT {','.join(ACTUAL)} FROM visits ORDER BY visit_id")] == [(None, None, None)] * 2
        assert migrated.execute("SELECT 1 FROM schema_migrations WHERE module='core' AND number=49 AND name=?",
                                (MIGRATION,)).fetchone() is not None
        added = [row["name"] for row in migrated.execute("PRAGMA table_info(visits)")]
        assert added == [*columns, *ACTUAL]
        assert _schema_besides_visits(migrated) == schema  # no other table, index or trigger changed
    finally:
        migrated.close()


# 保存と読取り

def test_actual_times_round_trip_on_a_done_visit_including_an_end_on_the_next_day(db):
    actor, patient = _world(db)
    same_day = _visit(db, actor, patient, status="done", actual_start_time="10:05", actual_end_time="10:40")
    assert _actual(same_day) == ("10:05", "10:40", 0)
    overnight = _visit(db, actor, patient, status="done", actual_start_time="23:40", actual_end_time="00:25",
                       actual_end_next_day=True)
    assert _actual(visits.visit(db, overnight["visit_id"])) == ("23:40", "00:25", 1)
    assert overnight["start_time"] == "10:00" and overnight["visit_date"] == DAY  # the plan stays as it was
    started_only = _visit(db, actor, patient, status="done", actual_start_time="13:00", actual_end_next_day=False)
    assert _actual(started_only) == ("13:00", None, None)
    listed = {row["visit_id"]: _actual(row) for row in visits.for_patient(db, patient)}
    assert listed[overnight["visit_id"]] == ("23:40", "00:25", 1)
    untimed = _visit(db, actor, patient, status="done")
    assert _actual(untimed) == (None, None, None)  # not recorded; never filled from the plan


def test_recent_visits_and_the_sheet_cutoff_use_the_actual_start_when_recorded(db):
    actor, patient = _world(db)
    for planned, actual in (("15:00", "09:00"), ("09:00", "13:00"), ("10:00", None), (None, None)):
        _visit(db, actor, patient, status="done", start_time=planned, actual_start_time=actual)
    recent = visits.done(db, patient, limit=4)
    assert [row["start_time"] for row in recent] == ["09:00", "10:00", "15:00", None]
    midnight = datetime.datetime.fromisoformat(DAY).replace(tzinfo=visits.SITE_TIME)
    assert [visits.started_at(row) for row in recent] == [
        int(midnight.timestamp()) + hour * 3600 for hour in (13, 10, 9, 0)]
    assert visits.done(db, patient, limit=1) == recent[:1]


def test_actual_times_go_through_the_versioned_update_and_its_audit(db):
    actor, patient = _world(db)
    made = _visit(db, actor, patient, status="done")
    updated = _write(db, "visit.update", {"id": made["visit_id"], "expected_version": made["version"],
                                          "values": {"actual_start_time": "10:10", "actual_end_time": "10:50"}},
                     actor)["record"]
    assert _actual(updated) == ("10:10", "10:50", 0) and updated["version"] == made["version"] + 1
    audit = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='visit.update' "
                       "ORDER BY event_id DESC").fetchone()
    assert json.loads(audit["before_json"])["actual_start_time"] is None
    assert json.loads(audit["after_json"])["actual_end_time"] == "10:50"
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        visits.update(db, REGISTRY, made["visit_id"], {"actual_end_time": "11:00"},
                      expected_version=made["version"], actor=actor)
    assert _actual(visits.visit(db, made["visit_id"])) == ("10:10", "10:50", 0)
    # An edit that leaves the actual times out keeps them; clearing the end clears its next-day mark.
    overnight = visits.update(db, REGISTRY, made["visit_id"],
                              {"actual_start_time": "23:50", "actual_end_time": "00:10", "actual_end_next_day": 1},
                              expected_version=updated["version"], actor=actor)
    noted = visits.update(db, REGISTRY, made["visit_id"], {"note": "合成メモ"},
                          expected_version=overnight["version"], actor=actor)
    assert _actual(noted) == ("23:50", "00:10", 1)
    cleared = visits.update(db, REGISTRY, made["visit_id"], {"actual_end_time": ""},
                            expected_version=noted["version"], actor=actor)
    assert _actual(cleared) == ("23:50", None, None)


@pytest.mark.parametrize("values, fields", [
    ({"actual_start_time": "9:05"}, ["actual_start_time"]),
    ({"actual_start_time": "24:00"}, ["actual_start_time"]),
    ({"actual_start_time": 900}, ["actual_start_time"]),
    ({"actual_start_time": "10:00", "actual_end_time": "1100"}, ["actual_end_time"]),
    ({"actual_end_time": "11:00"}, ["actual_end_time"]),  # an end without its start
    ({"actual_start_time": "10:00", "actual_end_time": "10:00"}, ["actual_end_time"]),
    ({"actual_start_time": "10:40", "actual_end_time": "10:04"}, ["actual_end_time"]),  # no next-day mark
    ({"actual_start_time": "23:40", "actual_end_time": "23:50", "actual_end_next_day": 1}, ["actual_end_time"]),
    ({"actual_start_time": "23:40", "actual_end_time": "23:40", "actual_end_next_day": True}, ["actual_end_time"]),
    ({"actual_start_time": "23:40", "actual_end_next_day": 1}, ["actual_end_next_day"]),  # a mark without an end
    ({"actual_start_time": "23:40", "actual_end_time": "00:20", "actual_end_next_day": "1"}, ["actual_end_next_day"]),
    ({"actual_start_time": "23:40", "actual_end_time": "00:20", "actual_end_next_day": 2}, ["actual_end_next_day"]),
])
def test_malformed_or_inconsistent_actual_times_are_refused_without_writing(db, values, fields):
    actor, patient = _world(db)
    with pytest.raises(records.InvalidFields) as raised:
        _visit(db, actor, patient, status="done", **values)
    assert raised.value.fields == fields
    assert homecare_api.error_body(raised.value) == {"error": "invalid_fields", "fields": fields}
    assert _count(db) == 0
    made = _visit(db, actor, patient, status="done")
    with pytest.raises(records.InvalidFields) as raised:
        visits.update(db, REGISTRY, made["visit_id"], values, expected_version=made["version"], actor=actor)
    assert raised.value.fields == fields
    assert visits.visit(db, made["visit_id"])["version"] == made["version"]


# 保存済みの値と併せた検証: 送らなかった欄は保存済みの値で確かめる

@pytest.mark.parametrize("stored, values", [
    (("10:00", "11:00", None), {"actual_start_time": "11:30"}),
    (("23:50", "00:10", 1), {"actual_end_next_day": 0}),
    (("23:50", "00:10", 1), {"actual_end_next_day": None}),
    (("23:50", "00:10", 1), {"actual_end_time": "23:55"}),
    (("10:00", "11:00", None), {"actual_start_time": ""}),
    (("10:00", "11:00", None), {"actual_end_next_day": 1}),
])
def test_a_partial_edit_is_checked_against_the_stored_actual_times(db, stored, values):
    actor, patient = _world(db)
    start, end, next_day = stored
    made = _visit(db, actor, patient, status="done", actual_start_time=start, actual_end_time=end,
                  actual_end_next_day=next_day)
    with pytest.raises(records.InvalidFields) as raised:
        visits.update(db, REGISTRY, made["visit_id"], values, expected_version=made["version"], actor=actor)
    assert raised.value.fields == ["actual_end_time"]
    current = visits.visit(db, made["visit_id"])
    assert current["version"] == made["version"] and _actual(current) == _actual(made)


def test_a_planned_visit_can_be_marked_done_with_its_actual_times_in_one_edit(db):
    actor, patient = _world(db)
    planned = _visit(db, actor, patient)
    done = visits.update(db, REGISTRY, planned["visit_id"],
                         {"status": "done", "actual_start_time": "23:40", "actual_end_time": "00:25",
                          "actual_end_next_day": 1}, expected_version=planned["version"], actor=actor)
    assert done["status"] == "done" and _actual(done) == ("23:40", "00:25", 1)


# 実施済みでなくなるとき

@pytest.mark.parametrize("status", ["planned", "cancelled"])
def test_a_visit_that_is_no_longer_done_loses_its_actual_times_and_the_audit_keeps_them(db, status):
    actor, patient = _world(db)
    made = _visit(db, actor, patient, status="done", actual_start_time="23:40", actual_end_time="00:25",
                  actual_end_next_day=1)
    undone = visits.update(db, REGISTRY, made["visit_id"], {"status": status}, expected_version=made["version"],
                           actor=actor)
    assert undone["status"] == status and _actual(undone) == (None, None, None)
    assert _actual(db.execute("SELECT * FROM visits WHERE visit_id=?", (made["visit_id"],)).fetchone()) == (
        None, None, None)
    audit = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='visit.update' AND entity_id=? "
                       "ORDER BY event_id DESC", (made["visit_id"],)).fetchone()
    assert _actual(json.loads(audit["before_json"])) == ("23:40", "00:25", 1)
    assert _actual(json.loads(audit["after_json"])) == (None, None, None)


def test_actual_times_sent_for_a_visit_that_is_not_done_are_refused(db):
    actor, patient = _world(db)
    with pytest.raises(records.InvalidFields) as raised:
        _visit(db, actor, patient, actual_start_time="10:00", actual_end_time="10:30")
    assert raised.value.fields == ["actual_end_time", "actual_start_time"]
    assert _count(db) == 0
    planned = _visit(db, actor, patient)
    with pytest.raises(records.InvalidFields) as raised:
        visits.update(db, REGISTRY, planned["visit_id"], {"actual_end_next_day": True},
                      expected_version=planned["version"], actor=actor)
    assert raised.value.fields == ["actual_end_next_day"]
    done = _visit(db, actor, patient, status="done", actual_start_time="10:00")
    with pytest.raises(records.InvalidFields) as raised:
        visits.update(db, REGISTRY, done["visit_id"], {"status": "cancelled", "actual_start_time": "10:00"},
                      expected_version=done["version"], actor=actor)
    assert raised.value.fields == ["actual_start_time"]
    assert _actual(visits.visit(db, done["visit_id"])) == ("10:00", None, None)
    # Zero and false are a value for a time (only the next-day mark reads them as unset), so they are refused too.
    for value in (0, False):
        with pytest.raises(records.InvalidFields) as raised:
            visits.update(db, REGISTRY, planned["visit_id"], {"actual_start_time": value, "actual_end_time": value},
                          expected_version=planned["version"], actor=actor)
        assert raised.value.fields == ["actual_end_time", "actual_start_time"]
    assert visits.visit(db, planned["visit_id"])["version"] == planned["version"]
    # Empty values echoed back by a form are not times: they pass and the visit stays without actual times.
    echoed = visits.update(db, REGISTRY, planned["visit_id"],
                           {"note": "合成", "actual_start_time": "", "actual_end_time": None, "actual_end_next_day": False},
                           expected_version=planned["version"], actor=actor)
    assert _actual(echoed) == (None, None, None)


# 巡回の一括実施・取消と、一括変更の取消は従来どおり通る

def _round(db, actor, count=2, name="見本ホーム"):
    facility = _write(db, "facility.create", {"values": {"name": name}}, actor)["record"]["facility_id"]
    unit = _write(db, "facility-unit.create", {"values": {"facility_id": facility, "name": "北棟"}},
                  actor)["record"]["unit_id"]
    for n in range(1, count + 1):
        patient = _patient(db, actor, f"合成 {name}の入居{n}")
        _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility, "unit_id": unit,
                                                  "started_on": "2026-01-01", "round_order": n}}, actor)
    return _write(db, "round.create", {"values": {"facility_id": facility, "unit_id": unit, "round_date": DAY,
                                                  "kind": KIND, "staff_id": actor, "start_time": "10:00"}},
                  actor)["record"]


def test_completing_a_round_leaves_the_actual_times_for_each_visit_to_fill_in_later(db):
    actor = _staff(db)
    made = _round(db, actor)
    done = _write(db, "round.complete", {"id": made["round_id"], "expected_version": made["version"]}, actor)["record"]
    assert done["status"] == "done"
    children = [dict(row) for row in db.execute("SELECT * FROM visits WHERE round_id=? ORDER BY visit_id",
                                                (made["round_id"],))]
    assert [row["status"] for row in children] == ["done", "done"]
    assert [_actual(row) for row in children] == [(None, None, None)] * 2
    first = children[0]
    filled = visits.update(db, REGISTRY, first["visit_id"], {"actual_start_time": "10:02", "actual_end_time": "10:20"},
                           expected_version=first["version"], actor=actor)
    assert _actual(filled) == ("10:02", "10:20", 0) and filled["round_id"] == made["round_id"]


def _children(db, made):
    return [dict(row) for row in db.execute("SELECT * FROM visits WHERE round_id=? ORDER BY visit_id",
                                            (made["round_id"],))]


def _complete(db, made, actor, actuals, op="round.complete"):
    return _write(db, op, {"id": made["round_id"], "expected_version": made["version"], "actuals": actuals}, actor)


def _refused_untouched(db, made, actor, actuals, *, op="round.complete"):
    """Send ``actuals``, expect a field refusal that leaves the round, its visits and the audit as they were."""
    def state():
        return (_children(db, made), tuple(db.execute("SELECT * FROM visit_rounds WHERE round_id=?",
                                                      (made["round_id"],)).fetchone()),
                db.execute("SELECT count(*) FROM audit_events").fetchone()[0])

    before = state()
    with pytest.raises(records.InvalidFields) as raised:
        _complete(db, made, actor, actuals, op)
    assert state() == before
    return raised.value.fields


def test_completing_a_round_records_the_actual_times_given_for_some_residents(db):
    actor = _staff(db)
    made = _round(db, actor, count=4)
    ids = [row["visit_id"] for row in _children(db, made)]
    done = _complete(db, made, actor, [
        {"visit_id": ids[2], "actual_start_time": "23:40", "actual_end_time": "00:25", "actual_end_next_day": 1},
        {"visit_id": ids[0], "actual_start_time": "10:02", "actual_end_time": "10:20", "actual_end_next_day": 0},
        {"visit_id": ids[3], "actual_start_time": "10:40", "actual_end_time": None, "actual_end_next_day": None},
    ])["record"]
    assert done["status"] == "done"
    children = _children(db, made)
    assert [row["status"] for row in children] == ["done"] * 4
    assert [_actual(row) for row in children] == [
        ("10:02", "10:20", 0), (None, None, None), ("23:40", "00:25", 1), ("10:40", None, None)]
    assert {(row["start_time"], row["visit_date"]) for row in children} == {("10:00", DAY)}  # the plan stays


@pytest.mark.parametrize("actuals", [None, []])
def test_a_round_completed_without_actual_times_records_none(db, actuals):
    actor = _staff(db)
    made = _round(db, actor)
    assert _complete(db, made, actor, actuals)["record"]["status"] == "done"
    assert [(row["status"], _actual(row)) for row in _children(db, made)] == [("done", (None, None, None))] * 2


@pytest.mark.parametrize("wrong, field", [
    ({"actual_end_time": "10:20"}, "actual_end_time"),  # an end without its start
    ({"actual_start_time": "23:40", "actual_end_time": "00:25"}, "actual_end_time"),  # no next-day mark
    ({"actual_start_time": "00:10", "actual_end_time": "00:25", "actual_end_next_day": 1}, "actual_end_time"),
    ({"actual_start_time": "25:00"}, "actual_start_time"),
    ({"actual_start_time": "10:00", "actual_end_next_day": 1}, "actual_end_next_day"),
])
def test_one_wrong_actual_time_refuses_the_whole_round_and_names_the_resident(db, wrong, field):
    actor = _staff(db)
    made = _round(db, actor)
    first, second = _children(db, made)
    fields = _refused_untouched(db, made, actor, [
        {"visit_id": first["visit_id"], "actual_start_time": "10:02", "actual_end_time": "10:20"},
        {"visit_id": second["visit_id"], **wrong}])
    assert fields == [field, f"patient:{second['patient_id']}"]


def test_every_resident_with_a_wrong_actual_time_is_named_at_once(db):
    actor = _staff(db)
    made = _round(db, actor)
    children = _children(db, made)
    fields = _refused_untouched(db, made, actor, [
        {"visit_id": row["visit_id"], "actual_end_time": "10:20"} for row in children])
    assert fields == sorted(["actual_end_time", *(f"patient:{row['patient_id']}" for row in children)])


def test_actual_times_are_taken_only_for_the_planned_visits_of_the_round_once_each(db):
    actor = _staff(db)
    made = _round(db, actor)
    other = _round(db, actor, name="見本ホーム別館")
    first, second = _children(db, made)
    outside = _children(db, other)[0]["visit_id"]
    alone = _visit(db, actor, _patient(db, actor))["visit_id"]
    visits.update(db, REGISTRY, second["visit_id"], {"status": "cancelled"}, expected_version=second["version"],
                  actor=actor)
    good = {"visit_id": first["visit_id"], "actual_start_time": "10:02"}
    for actuals in ([good, {**good, "visit_id": outside}], [{**good, "visit_id": alone}], [{**good, "visit_id": 9999}],
                    [good, good], [{**good, "visit_id": second["visit_id"]}], [{"actual_start_time": "10:02"}],
                    [{**good, "visit_id": str(first["visit_id"])}], [{**good, "status": "planned"}], [None], good, "10:02"):
        assert _refused_untouched(db, made, actor, actuals) == ["actuals"]
    assert _complete(db, made, actor, [good])["record"]["status"] == "done"
    assert [(row["status"], _actual(row)) for row in _children(db, made)] == [
        ("done", ("10:02", None, None)), ("cancelled", (None, None, None))]


@pytest.mark.parametrize("filled", [False, True])
def test_cancelling_a_round_takes_no_actual_times(db, filled):
    actor = _staff(db)
    made = _round(db, actor)
    actuals = [{"visit_id": row["visit_id"], "actual_start_time": "10:02"} for row in _children(db, made)] if filled else []
    assert _refused_untouched(db, made, actor, actuals, op="round.cancel") == ["actuals"]


def test_actual_times_do_not_bypass_the_review_of_the_round(db):
    actor = _staff(db)
    made = _round(db, actor)
    first = _children(db, made)[0]
    actuals = [{"visit_id": first["visit_id"], "actual_start_time": "10:02"}]
    for stale in ({"expected_version": made["version"] + 1}, {"expected_digest": "0" * 64}):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            _write(db, "round.complete", {"id": made["round_id"], "expected_version": made["version"],
                                          "actuals": actuals, **stale}, actor)
    assert [row["status"] for row in _children(db, made)] == ["planned", "planned"]


def test_cancelling_a_round_and_reverting_a_batch_still_go_through(db):
    actor = _staff(db)
    made = _round(db, actor)
    cancelled = _write(db, "round.cancel", {"id": made["round_id"], "expected_version": made["version"]},
                       actor)["record"]
    assert cancelled["status"] == "cancelled"
    assert [tuple(row) for row in db.execute(
        "SELECT status,actual_start_time,actual_end_time,actual_end_next_day FROM visits WHERE round_id=?",
        (made["round_id"],))] == [("cancelled", None, None, None)] * 2

    patient = _patient(db, actor, "合成 一郎")
    planned = _visit(db, actor, patient)
    applied = visit_batches.apply(db, REGISTRY, "core.reassign", [
        {"op": "update", "visit_id": planned["visit_id"], "expected_version": planned["version"],
         "values": {"start_time": "11:00"}}], actor=actor)
    assert applied["visits"][0]["start_time"] == "11:00"
    reverted = visit_batches.revert(db, REGISTRY, applied["batch"]["batch_id"], actor=actor)
    assert [row["start_time"] for row in reverted["reverted"]] == ["10:00"]
    assert _actual(visits.visit(db, planned["visit_id"])) == (None, None, None)


@pytest.mark.parametrize("drop_from_before", [False, True])
def test_reverting_a_batch_restores_a_done_visit_with_its_actual_times(db, drop_from_before):
    actor, patient = _world(db)
    made = _visit(db, actor, patient, status="done", actual_start_time="23:40", actual_end_time="00:25",
                  actual_end_next_day=1)
    applied = visit_batches.apply(db, REGISTRY, "core.reassign", [
        {"op": "update", "visit_id": made["visit_id"], "expected_version": made["version"],
         "values": {"status": "cancelled"}}], actor=actor)
    assert _actual(applied["visits"][0]) == (None, None, None)
    batch_id = applied["batch"]["batch_id"]
    if drop_from_before:
        # A batch applied before this version kept no actual times in the visit's earlier values. The items are
        # append-only, so this synthetic ledger lifts the guard for the one rewrite and puts it back.
        (guard,) = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' "
                              "AND name='visit_batch_items_append_only_update'").fetchone()
        db.execute("DROP TRIGGER visit_batch_items_append_only_update")
        db.execute("UPDATE visit_batch_items SET before_json=json_remove(before_json,'$.actual_start_time',"
                   "'$.actual_end_time','$.actual_end_next_day') WHERE batch_id=?", (batch_id,))
        db.execute(guard)
        (kept,) = db.execute("SELECT before_json FROM visit_batch_items WHERE batch_id=?", (batch_id,)).fetchone()
        assert json.loads(kept)["status"] == "done" and not set(ACTUAL) & set(json.loads(kept))
    reverted = visit_batches.revert(db, REGISTRY, batch_id, actor=actor)
    assert reverted["skipped"] == []
    (row,) = reverted["reverted"]
    assert row["status"] == "done"
    expected = (None, None, None) if drop_from_before else ("23:40", "00:25", 1)
    assert _actual(row) == expected and _actual(visits.visit(db, made["visit_id"])) == expected


# 帳票と集計: 列は増えず、日付は開始日のまま

def test_the_daily_visit_output_keeps_its_columns(db):
    actor, patient = _world(db)
    _visit(db, actor, patient, status="done", actual_start_time="23:40", actual_end_time="00:25",
           actual_end_next_day=1)
    assert outputs.FIELDSETS == {
        "standard": ("時刻", "患者", "種類", "状態", "担当", "施設・部屋"),
        "address": ("時刻", "患者", "種類", "状態", "担当", "施設・部屋", "住所"),
        "contact": ("時刻", "患者", "種類", "状態", "担当", "施設・部屋", "電話", "優先連絡先", "優先連絡先の電話",
                    "キーパーソン"),
    }
    for fieldset, columns in outputs.FIELDSETS.items():
        printed = _write(db, "output", {"report": "daily-visits", "format": "print", "fieldset": fieldset,
                                        "scope": {"date": DAY}}, actor)
        assert printed["columns"] == list(columns)
        assert [len(row) for row in printed["rows"]] == [len(columns)]
        assert printed["rows"][0][0] == "10:00"  # the planned time, as before
        assert not {"23:40", "00:25"} & set(printed["rows"][0])
    data = _write(db, "output", {"report": "daily-visits", "format": "csv", "scope": {"date": DAY}}, actor).data
    header, row = csv.reader(io.StringIO(data.decode("utf-8-sig")))
    assert header == list(outputs.FIELDSETS["standard"])
    assert len(row) == len(header) and not {"23:40", "00:25"} & set(row)


def test_a_visit_ending_on_the_next_day_counts_once_on_its_start_day_week_and_month(db):
    actor, patient = _world(db)
    start = "2026-05-31"  # the last day of a month and of a week
    assert datetime.date.fromisoformat(start).weekday() == 6
    made = _visit(db, actor, patient, day=start, status="done", actual_start_time="23:40", actual_end_time="00:25",
                  actual_end_next_day=1)

    may = monthly.review(db, REGISTRY, "2026-05")
    (entry,) = may["patients"]
    assert (entry["planned"], entry["done"], entry["cancelled"]) == (0, 1, 0)
    assert [item["visit_id"] for item in entry["visits"]] == [made["visit_id"]]
    assert set(entry["visits"][0]) == {
        "visit_id", "date", "status", "kind", "staff", "staff_id", "start_time", "purposes", *ACTUAL}
    assert _actual(entry["visits"][0]) == ("23:40", "00:25", 1)
    assert entry["visits"][0]["date"] == start and entry["visits"][0]["start_time"] == "10:00"
    assert may["tallies"]["by_week"] == {"2026-05-25": 1}
    assert sum(may["tallies"]["by_staff"].values()) == 1
    assert may["ledger_split"]["home"] + may["ledger_split"]["facility"] == 1

    june = monthly.review(db, REGISTRY, "2026-06")
    assert june["patients"] == [] and june["tallies"]["by_week"] == {}

    week_of_start = {row["date"]: row["done"] for row in visits.week(db, "2026-05-25")}
    assert week_of_start["2026-05-31"] == 1 and sum(week_of_start.values()) == 1
    assert sum(row["done"] for row in visits.week(db, "2026-06-01")) == 0
    assert [row["visit_id"] for row in visits.for_day(db, start)] == [made["visit_id"]]
    assert visits.for_day(db, "2026-06-01") == []


def test_actual_times_cannot_be_moved_to_another_patient_or_applied_to_an_aliased_visit_id(db):
    actor, patient = _world(db)
    other = _patient(db, actor, "合成 次郎")
    done = _visit(db, actor, patient, status="done", actual_start_time="23:40", actual_end_time="00:25",
                  actual_end_next_day=True)
    assert done["visit_id"] == 1
    with homecare_store.transaction(db):
        for target in (True, 1.0, "1", 2**63):
            with pytest.raises(records.InvalidFields) as error:
                visits.update_tx(db, REGISTRY, target, {"actual_end_time": "00:30"},
                                 expected_version=done["version"], actor=actor)
            assert error.value.fields == ["visit_id"]
        for change in ({"patient_id": other}, {"round_id": None}):
            with pytest.raises(records.InvalidFields, match="invalid_fields"):
                visits.update_tx(db, REGISTRY, done["visit_id"], change, expected_version=done["version"], actor=actor)
    assert visits.visit(db, done["visit_id"]) == done
    assert visits.for_patient(db, other) == []
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='visit.update'").fetchone()


def test_an_overnight_edit_after_batch_reversal_has_its_own_history_and_keeps_the_audit_private(db):
    actor, patient = _world(db)
    first = _visit(db, actor, patient, note="合成の備考")
    second = _visit(db, actor, patient)
    vid = first["visit_id"]
    applied = visit_batches.apply(db, REGISTRY, "core.reassign", [
        {"op": "update", "visit_id": vid, "expected_version": first["version"], "values": {"status": "cancelled"}}],
        actor=actor, request_key="synthetic-request", source={"detail": "合成の操作元"})
    batch_id = applied["batch"]["batch_id"]
    restored, = visit_batches.revert(db, REGISTRY, batch_id, actor=actor)["reverted"]
    reverted_id = visit_batches.list_batches(db, visit_id=vid, kind="core.revert")[0]["batch_id"]
    done = _write(db, "visit.update", {"id": vid, "expected_version": restored["version"],
                                       "values": {"status": "done", "actual_start_time": "23:40",
                                                  "actual_end_time": "00:25", "actual_end_next_day": True}}, actor)["record"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "visit.update", {"id": vid, "expected_version": restored["version"],
                                    "values": {"status": "cancelled"}}, actor)
    assert visits.visit(db, second["visit_id"]) == second
    assert _actual(visits.visit(db, vid)) == ("23:40", "00:25", 1)

    def history(route, **params):
        return homecare_api.read(db, f"history/{route}", params, registry=REGISTRY, mcs_patients=list)

    changes = history("visit", id=str(vid))["items"]
    assert changes == [row for row in history("patient", patient=str(patient))["items"] if row["entity_id"] == vid]
    assert [(row["version"], [b["batch_id"] for b in row.get("batches", [])]) for row in changes] == [
        (done["version"], []), (restored["version"], [reverted_id]), (applied["visits"][0]["version"], [batch_id]),
        (first["version"], [])]
    assert {"field": "終了は翌日", "before": None, "after": 1} in changes[0]["fields"]
    batch = history("batch", id=str(batch_id))
    reversal = next(row for row in batch["entries"] if row["kind"] == "visit_batch.revert")
    assert {"field": "reverted_items", "before": None, "after": [vid]} in reversal["fields"]
    snapshot = db.execute("SELECT before_json FROM audit_events WHERE kind='visit_batch.revert' AND entity_id=?",
                          (batch_id,)).fetchone()[0]
    for marker in ("合成の備考", "合成の操作元", "synthetic-request"):
        assert marker in snapshot
        assert marker not in str(batch)
