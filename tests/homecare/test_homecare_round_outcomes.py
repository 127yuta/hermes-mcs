"""巡回の中の1人ずつの記録（#570）— 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import homecare_records as records
import homecare_round_outcomes as outcomes

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    records.create(db, "staff", {"name": "職員", "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                   registry=REGISTRY)
    for pid in (1, 2, 3, 4):
        db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at)"
                   " VALUES(?, '患者', '000', 0, 0)", (pid,))
    db.execute("INSERT INTO facilities(facility_id, name, created_at, updated_at) VALUES(1, '施設', 0, 0)")
    db.execute("INSERT INTO visit_rounds(round_id, facility_id, staff_id, round_date, created_at, updated_at)"
               " VALUES(1, 1, 1, '2026-06-01', 0, 0)")
    for vid, pid in ((11, 1), (12, 2), (13, 3), (14, 4)):
        db.execute("INSERT INTO visits(visit_id, patient_id, kind, visit_date, round_id, created_at, updated_at)"
                   " VALUES(?, ?, 'pharmacy.home_visit', '2026-06-01', 1, 0, 0)", (vid, pid))
    db.execute("INSERT INTO visits(visit_id, patient_id, kind, visit_date, created_at, updated_at)"
               " VALUES(99, 1, 'pharmacy.home_visit', '2026-06-01', 0, 0)")
    db.commit()


def test_four_states_of_acceptance_example(db):
    """確認済み1人・不在1人・要フォロー1人・未記録1人。"""
    _setup(db)
    outcomes.record(db, 11, "confirmed", actor=1)
    outcomes.record(db, 12, "absent", actor=1)
    outcomes.record(db, 13, "followup", actor=1)
    view = outcomes.of_round(db, 1)
    labels = {item["patient_id"]: item["outcome_label"] for item in view["items"]}
    assert labels[1] == "確認した・変化なし" and labels[2] == "不在" and labels[3] == "要フォロー"
    assert labels[4] == "未記録" and view["unrecorded"] == 1, "未記録は暗黙に完了しない"
    status = db.execute("SELECT status FROM visits WHERE visit_id=12").fetchone()["status"]
    assert status == "planned", "不在を記録しても訪問の状態は変わらない（取消は別の明示操作）"


def test_progress_stays_on_same_child_visit(db):
    """不在の後で会えた場合は同じ子訪問に経過を残し、不在の履歴を消さない。"""
    _setup(db)
    outcomes.record(db, 12, "absent", actor=1)
    outcomes.record(db, 12, "confirmed", actor=1, note="戻って会えた")
    trail = outcomes.trail(db, 12)
    assert [e["outcome"] for e in trail["entries"]] == ["absent", "confirmed"], "両方残る"
    view = outcomes.of_round(db, 1)
    item = next(i for i in view["items"] if i["visit_id"] == 12)
    assert item["outcome"] == "confirmed" and item["entries"] == 2
    with pytest.raises(Exception):
        db.execute("DELETE FROM round_outcomes")


def test_outside_round_rejected(db):
    _setup(db)
    with pytest.raises(Exception):
        outcomes.record(db, 99, "confirmed", actor=1), "巡回の子訪問以外には記録しない"
    with pytest.raises(Exception):
        outcomes.record(db, 11, "bogus", actor=1)
