"""合成の訪問で申し送りの追記、競合、患者と日付の境界を確かめる。"""
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

import homecare_api
import homecare_carryovers as carryovers
import homecare_contact_topics as topics
import homecare_modules
import homecare_records
import homecare_store
import homecare_visits as visits
import pharmacy_outcomes
from test_visit_purpose import world as world


def test_upgrade_preserves_mark_history_and_reopens_only_uncertain_order(tmp_path):
    registry = homecare_modules.Registry([])
    folder = tmp_path / "before-actual-order"
    folder.mkdir()
    for number, name, sql in homecare_store.migrations(homecare_modules.CORE.migrations):
        if number <= 83:
            (folder / name).write_text(sql, encoding="utf-8")
    local = tmp_path / "homecare.db"
    with closing(homecare_store.connect(local, [replace(homecare_modules.CORE, migrations=folder)])) as db:
        actor = homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=registry)["staff_id"]
        pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "000-0000-0000"},
                                     actor=actor, registry=registry)["patient_id"]
        values = dict(patient_id=pid, staff_id=actor, visit_date="2026-12-20", kind="core.other")
        source = visits.create(db, registry, dict(values, status="done", actual_start_time="09:00",
                              actual_end_time="10:00"), actor=actor)["visit_id"]
        same = visits.create(db, registry, dict(values, start_time="13:00"), actor=actor)["visit_id"]
        later = visits.create(db, registry, dict(values, visit_date="2026-12-21"), actor=actor)["visit_id"]
        for target, action in [(same, "checked"), (same, "carried"), (later, "checked"), (None, "withdrawn")]:
            key = carryovers.add(db, source, {"body": "合成の確認"}, actor=actor)["carryover_id"]
            db.execute("INSERT INTO visit_carryover_marks(carryover_id,visit_id,action,actor,at) VALUES(?,?,?,?,1)",
                       (key, target, action, actor))

    with closing(homecare_store.connect(local, registry.modules)) as db:
        items = carryovers.for_patient(db, pid, target_id=same)
        assert [i["state"] for i in items] == ["open", "open", "checked", "withdrawn"]
        assert [i["marks"][0]["action"] for i in items] == ["checked", "carried", "checked", "withdrawn"]
        assert [i["marks"][0]["recheck"] for i in items] == ["legacy_order", "legacy_order", None, None]
        assert all(i["version"] == 2 and not i["carried"] for i in items)
        page = [{"visit_id": source}]
        carryovers.attach(db, pid, page)
        keys = ("carryover_id", "version", "carried", "state", "recheck")
        assert [tuple(v[k] for k in keys) for v in page[0]["carryovers"]] == [tuple(i[k] for k in keys) for i in items]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_carryover_remains_until_checked(world):
    db, registry, actor, values = world

    def write(op, **body):
        return homecare_api.write(db, "visit_carryover." + op, dict(body, actor=actor), registry=registry, allowed=None)

    def items():
        return homecare_api.read(db, "visit-carryovers", {"patient": values["patient_id"]}, registry=registry)["items"]

    source, later, last = [visits.create(db, registry, dict(values, visit_date=f"2026-12-{day}"),
                                        actor=actor)["visit_id"] for day in (20, 21, 22)]
    request = dict(visit=source, body="合成の申し送り", request_key="synthetic-carryover-key")
    first = write("add", **request)
    assert write("add", **request) == first
    assert len(items()) == 1
    key = first["carryover"]["carryover_id"]
    other = homecare_records.create(db, "patient", {"name": "合成 次郎", "phone": "000-0000-0001"},
                                    actor=actor, registry=registry)["patient_id"]
    another = visits.create(db, registry, dict(values, patient_id=other, visit_date="2026-12-23"), actor=actor)
    for refused in (source, another["visit_id"]):
        with pytest.raises(homecare_records.InvalidFields):
            write("mark", carryover=key, visit=refused, action="checked")
    for version, visit in enumerate((later, last), 1):
        write("mark", carryover=key, visit=visit, action="carried", expected_version=version)
        with pytest.raises(homecare_store.Conflict):
            write("mark", carryover=key, visit=later, action="carried", expected_version=version + 1)
        assert items()[0]["state"] == "open" and items()[0]["carried"] == version
    with pytest.raises(homecare_store.Conflict):
        write("mark", carryover=key, visit=last, action="checked", expected_version=2)
    write("mark", carryover=key, visit=last, action="checked")
    assert items()[0]["state"] == "checked"
    with pytest.raises(homecare_store.Conflict):
        write("mark", carryover=key, visit=last, action="carried")
    for table in ("visit_carryovers", "visit_carryover_marks"):
        for sql in (f"DELETE FROM {table}", f"UPDATE {table} SET actor=actor"):
            with pytest.raises(sqlite3.IntegrityError, match="append_only"):
                db.execute(sql)


def test_same_day_earlier_done_visit_only(world):
    db, registry, actor, values = world

    def create(**extra):
        return visits.create(db, registry, dict(values, **extra), actor=actor)["visit_id"]

    def write(op, **body):
        return homecare_api.write(db, "visit_carryover." + op, dict(body, actor=actor), registry=registry, allowed=None)

    patient = values["patient_id"]
    later = create(start_time="13:00")
    source = create(status="done", start_time="15:00", actual_start_time="09:00", actual_end_time="10:00")
    key = write("add", visit=source, body="合成の午前の依頼")["carryover"]["carryover_id"]

    def read(target):
        item, = homecare_api.read(db, "visit-carryovers", {"patient": patient, "target": target},
                                 registry=registry)["items"]
        return item

    decision = dict(carryover=key, visit=later, expected_version=1, expected_source_version=1, expected_visit_version=1)
    assert read(source)["order"] == "exclude"
    assert read(later)["order"] == "unknown"
    for refused in (source, later, create(), create(start_time="08:59"), create(start_time="09:00"),
                    create(start_time="09:30"), create(status="done", start_time="16:00"),
                    create(status="done", actual_start_time="10:00"), create(status="done", actual_start_time="09:59"),
                    create(status="done", actual_start_time="08:00", actual_end_time="08:30")):
        with pytest.raises(homecare_records.InvalidFields):
            write("mark", action="checked", **{**decision, "visit": refused})
    with pytest.raises(homecare_store.Conflict):
        write("mark", carryover=key, visit=later, action="checked", expected_source_version=2)
    assert read(later)["marks"] == []
    visits.update(db, registry, later, dict(status="done", actual_start_time="13:00", actual_end_time="14:00"),
                  expected_version=1, actor=actor)
    item = read(later)
    assert (item["order"], item["target_version"], item["version"]) == ("earlier", 2, 1)
    with pytest.raises(homecare_store.Conflict):
        write("mark", **decision, action="checked")
    decision["expected_visit_version"] = 2
    for field in ("expected_source_version", "expected_visit_version", "expected_version"):
        partial = {k: v for k, v in decision.items() if k != field}
        for extra in ({}, {field: None}, {field: True}, {field: 7}):
            with pytest.raises(homecare_store.Conflict):
                write("mark", **partial, **extra, action="carried")
    write("mark", **decision, action="carried")
    item = read(later)
    assert (item["state"], item["carried"], item["from_visit_status"], item["from_actual_start_time"]) == (
        "open", 1, "done", "09:00")
    decision["expected_version"] = 2
    with pytest.raises(homecare_store.Conflict):
        write("mark", **decision, action="carried")
    write("mark", **decision, action="checked")
    with pytest.raises(homecare_store.Conflict):
        write("mark", **decision, action="checked")
    item = read(later)
    assert item["state"] == "checked"
    assert [(m["source_version"], m["visit_version"]) for m in item["marks"]] == [(1, 2), (1, 2)]
    assert not pharmacy_outcomes._open_plans(db, patient) and not topics._carryovers(db, patient)
    visits.update(db, registry, later, {"note": "別の補足"}, expected_version=2, actor=actor)
    assert read(later)["state"] == "checked"
    for version, start in ((3, "10:00"), (4, "13:00")):
        visits.update(db, registry, later, {"actual_start_time": start}, expected_version=version, actor=actor)
        row = read(later)
        assert row["order"] == ("unknown" if start == "10:00" else "earlier")
        assert row["state"] == "open" and row["recheck"] and row["version"] == 3
        assert [m["recheck"] for m in row["marks"]] == ["corrected", "corrected"]
    page = [{"visit_id": source}]
    carryovers.attach(db, patient, page)
    attached, = page[0]["carryovers"]
    assert attached["recheck"] and attached["state"] == "open" and attached["version"] == 3
    assert topics._carryovers(db, patient)[key]["source_version"] == "1:-" + str(item["marks"][-1]["mark_id"])
    assert [plan["carryover_id"] for plan in pharmacy_outcomes._open_plans(db, patient)] == [key]
    write("mark", carryover=key, visit=later, expected_version=3, expected_source_version=1,
          expected_visit_version=5, action="checked")
    assert read(later)["state"] == "checked" and not read(later)["recheck"]
    visits.update(db, registry, source, {"actual_end_time": "11:00"}, expected_version=1, actor=actor)
    assert read(later)["recheck"]
    write("mark", carryover=key, action="withdrawn", expected_source_version=2, expected_version=4)
    assert read(later)["state"] == "withdrawn"
    for sql in ("DELETE FROM visit_carryover_rechecks", "UPDATE visit_carryover_rechecks SET reason=reason"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(sql)


@pytest.mark.parametrize(("start", "ready"), [("00:30", False), ("01:00", False), ("01:01", True)])
def test_carryover_uses_the_actual_end_day_at_midnight(world, start, ready):
    db, registry, actor, values = world
    source = visits.create(db, registry, dict(values, status="done", actual_start_time="23:00",
                           actual_end_time="01:00", actual_end_next_day=True), actor=actor)
    target = visits.create(db, registry, dict(values, status="done", visit_date="2026-12-21",
                           actual_start_time=start), actor=actor)
    item = carryovers.add(db, source["visit_id"], {"body": "合成の夜間の確認"}, actor=actor)
    row, = carryovers.for_patient(db, values["patient_id"], target_id=target["visit_id"])
    assert row["order"] == ("earlier" if ready else "unknown")
    body = dict(action="checked", expected_source_version=1, expected_visit_version=1, expected_version=1)
    if ready:
        result = carryovers.mark(db, item["carryover_id"], target["visit_id"], body, actor=actor)
        assert result["action"] == "checked"
    else:
        with pytest.raises(homecare_records.InvalidFields):
            carryovers.mark(db, item["carryover_id"], target["visit_id"], body, actor=actor)
        assert not db.execute("SELECT 1 FROM visit_carryover_marks").fetchone()
