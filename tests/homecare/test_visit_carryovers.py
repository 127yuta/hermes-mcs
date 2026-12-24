"""合成の訪問で申し送りの追記、競合、患者と日付の境界を確かめる。"""
import sqlite3

import pytest

import homecare_api
import homecare_records
import homecare_store
import homecare_visits as visits
from test_visit_purpose import world as world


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
