"""往診同行の予定を往診の予定から1操作で作る — 完全合成。"""
import pytest

import homecare_catalog
import homecare_external_visits as external
import homecare_records
import homecare_store

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def test_accompany_creates_joint_visit(world):
    import pharmacy_api
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, {"patient_id": pid, "kind": "house_call", "rule": "weekly", "weekday": 3,
                                      "start_date": "2026-01-08", "start_time": "14:00"}, actor=actor)
    result = pharmacy_api.write(db, "external-visit.accompany",
                              {"id": row["external_id"], "date": "2026-01-08", "staff_id": actor},
                              actor=actor, registry=REGISTRY)
    visit = result["record"]
    assert visit["kind"] == "pharmacy.physician_joint"
    assert visit["visit_date"] == "2026-01-08" and visit["start_time"] == "14:00"
    # 翌週の回にも作れる
    result = pharmacy_api.write(db, "external-visit.accompany",
                              {"id": row["external_id"], "date": "2026-01-15", "staff_id": actor},
                              actor=actor, registry=REGISTRY)
    assert result["record"]["visit_date"] == "2026-01-15"
    # 規則に乗らない日は断る
    with pytest.raises(ValueError):
        pharmacy_api.write(db, "external-visit.accompany",
                         {"id": row["external_id"], "date": "2026-01-16", "staff_id": actor},
                         actor=actor, registry=REGISTRY)


def test_accompany_only_adds_the_reviewed_visit_on_a_day_in_the_rule(world):
    import pharmacy_api
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, {"patient_id": pid, "kind": "house_call", "rule": "weekly", "weekday": 3,
                                      "start_date": "2026-01-07", "start_time": "14:00"}, actor=actor)
    day = "2026-01-08"
    review = external.preview(db, row, pid, day=day)
    request = {"id": row["external_id"], "patient": pid, "date": day, "staff_id": actor,
               "expected_version": row["version"], "expected_day": review["days"][0]}

    def add(**changes):
        return pharmacy_api.write(db, "external-visit.accompany", {**request, **changes}, actor=actor, registry=REGISTRY)

    for invalid in ["2026-01-07", "2026-02-29", None]:
        with pytest.raises(homecare_records.InvalidFields, match="invalid_fields"):
            add(date=invalid)
    with pytest.raises(ValueError, match="not_found"):
        add(patient=pid + 1)
    assert add()["record"]["visit_date"] == day
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        add()
    second = external.preview(db, row, pid, day=day)["days"][0]
    assert second["existing"] == 1
    with homecare_store.transaction(db):
        external.update_tx(db, row["external_id"], {"start_time": "14:30"}, expected_version=row["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        add(expected_day=second)
    assert db.execute("SELECT start_time FROM visits").fetchall()[0][0] == "14:00"
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 1
