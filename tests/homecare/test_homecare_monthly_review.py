"""施設ごとの月次の振り返り（#579）— 完全合成、一時台帳。"""
import homecare_catalog
import homecare_monthly_review as review

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    db.execute("INSERT INTO facilities(facility_id, name, created_at, updated_at) VALUES(1, '施設', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    db.execute("INSERT INTO patient_residencies(patient_id, facility_id, started_on) VALUES(1, 1, '2026-01-01')")
    for vid, status in ((11, "done"), (12, "done"), (13, "cancelled")):
        db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
                   " VALUES(?,1,1,'pharmacy.home_visit','2026-06-10',?,0,0)", (vid, status))
    # 別の月の訪問は数えない
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(14,1,1,'pharmacy.home_visit','2026-07-01','done',0,0)")
    db.commit()


def test_counts_without_scores(db):
    _setup(db)
    found = review.review(db, 1, "2026-06")
    assert found["visits"]["done"] == 2 and found["visits"]["cancelled"] == 1
    assert found["residents"] == 1
    assert "率・順位・評価は付けません" in found["note"]
    assert "台帳には無い" in found["note"], "返信までの時間は出せないと明記"
    assert "rate" not in found and "score" not in found
    other = review.review(db, 1, "2026-07")
    assert other["visits"]["done"] == 1, "月で分ける"
