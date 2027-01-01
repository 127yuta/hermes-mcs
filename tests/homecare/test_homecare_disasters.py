"""災害のときに確かめる患者の一覧（#666）— 完全合成。"""
import pytest

import homecare_catalog
import homecare_disasters
import homecare_records as records
import homecare_store
from homecare_fields import InvalidFields

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _patient(db, name, **kw):
    return records.create(db, "patient", {"name": name, "phone": "000", **kw}, actor=1,
                          registry=REGISTRY)["patient_id"]


def _staff(db, name="職員"):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                          registry=REGISTRY)["staff_id"]


def _disaster(db, **kw):
    return homecare_disasters.create(db, {"name": "合成地震", "kind": "drill",
                                          "started_on": "2026-06-01", **kw}, actor=1)


def test_roster_distinguishes_statuses_and_never_calls_unconfirmed_a_result(db):
    staff = _staff(db)
    pid1 = _patient(db, "患者A", address="合成町1")
    pid2 = _patient(db, "患者B", address="合成町2")
    _patient(db, "患者C", address="別町")
    disaster = _disaster(db)
    homecare_disasters.record(db, disaster["disaster_id"], pid1, "reached", reason="電話で確認", actor=staff)
    homecare_disasters.record(db, disaster["disaster_id"], pid2, "unreachable", reason="電話がつながらない", actor=staff)
    found = homecare_disasters.roster(db, disaster["disaster_id"])
    by_id = {item["patient_id"]: item for item in found["items"]}
    assert by_id[pid1]["status"] == "reached"
    assert by_id[pid2]["status"] == "unreachable"
    pid3 = [item for item in found["items"] if item["status"] == "unconfirmed"][0]["patient_id"]
    assert by_id[pid3]["status_label"] == "未確認"
    assert "安否の結果ではありません" in found["unconfirmed_note"]
    assert found["counts"]["unconfirmed"] == 1 and found["total"] == 3


def test_hospitalized_and_location_unknown_kept_with_notes(db):
    _staff(db)
    pid = _patient(db, "患者A", address="")
    db.execute("INSERT INTO patient_absences(patient_id, kind, started_on, created_at, updated_at)"
               " VALUES(?, 'hospital', '2026-05-01', 0, 0)", (pid,))
    disaster = _disaster(db)
    found = homecare_disasters.roster(db, disaster["disaster_id"])
    item = [row for row in found["items"] if row["patient_id"] == pid][0]
    assert "入院中" in item["annotations"] and "位置不明" in item["annotations"], "消さず注記する"


def test_ended_patients_excluded_and_events_append_only(db):
    staff = _staff(db)
    pid = _patient(db, "患者A", address="合成町")
    _patient(db, "終了した人", status="ended")
    disaster = _disaster(db)
    found = homecare_disasters.roster(db, disaster["disaster_id"])
    assert all(item["name"] != "終了した人" for item in found["items"])
    homecare_disasters.record(db, disaster["disaster_id"], pid, "unreachable", reason="1回目", actor=staff)
    homecare_disasters.record(db, disaster["disaster_id"], pid, "reached", reason="2回目で連絡", actor=staff)
    history = homecare_disasters.history(db, disaster["disaster_id"], pid)
    assert len(history) == 2, "経過は追記で残る"
    current = homecare_disasters.roster(db, disaster["disaster_id"])
    assert [i for i in current["items"] if i["patient_id"] == pid][0]["status"] == "reached", "最新が今の状態"
    count = db.execute("SELECT count(*) FROM disaster_check_events").fetchone()[0]
    assert count == 2
    with pytest.raises(Exception):
        db.execute("DELETE FROM disaster_check_events")


def test_district_and_tag_filters(db):
    _staff(db)
    pid1 = _patient(db, "患者A", address="東町1")
    _patient(db, "患者B", address="西町1")
    tag = db.execute("SELECT tag_id FROM tags WHERE category='safety' LIMIT 1").fetchone()
    disaster = _disaster(db)
    east = homecare_disasters.roster(db, disaster["disaster_id"], district="東町")
    assert {item["patient_id"] for item in east["items"]} == {pid1}
    if tag:
        db.execute("INSERT INTO patient_tags(patient_id, tag_id, added_by, added_at) VALUES(?,?,1,0)",
                   (pid1, tag["tag_id"]))
        filtered = homecare_disasters.roster(db, disaster["disaster_id"], tag_ids=[tag["tag_id"]])
        assert {item["patient_id"] for item in filtered["items"]} == {pid1}
        assert filtered["items"][0]["safety"] is True


def test_validation_and_end(db):
    staff = _staff(db)
    pid = _patient(db, "患者A")
    disaster = _disaster(db)
    with pytest.raises(InvalidFields):
        homecare_disasters.record(db, disaster["disaster_id"], pid, "reached", reason="", actor=staff)
    with pytest.raises(InvalidFields):
        homecare_disasters.record(db, disaster["disaster_id"], pid, "dead", reason="x", actor=staff)
    with pytest.raises(ValueError):
        homecare_disasters.record(db, disaster["disaster_id"], 9999, "reached", reason="x", actor=staff)
    with pytest.raises(homecare_store.Conflict):
        homecare_disasters.end(db, disaster["disaster_id"], ended_on="2026-06-02", expected_version=99, actor=staff)
    homecare_disasters.end(db, disaster["disaster_id"], ended_on="2026-06-02",
                           expected_version=disaster["version"], actor=staff)
    with pytest.raises(homecare_store.Conflict):
        homecare_disasters.record(db, disaster["disaster_id"], pid, "visited", reason="x", actor=staff)


def test_counts_match_items_per_disaster(db):
    staff = _staff(db)
    pid = _patient(db, "患者A")
    first, second = _disaster(db), homecare_disasters.create(
        db, {"name": "別の訓練", "kind": "actual", "started_on": "2026-07-01"}, actor=1)
    homecare_disasters.record(db, first["disaster_id"], pid, "visited", reason="行った", actor=staff)
    one = homecare_disasters.roster(db, first["disaster_id"])
    two = homecare_disasters.roster(db, second["disaster_id"])
    assert one["counts"]["visited"] == 1 and two["counts"]["visited"] == 0, "災害ごとに結果が分かれる"
    assert sum(one["counts"].values()) == one["total"], "件数と結果が一致"
