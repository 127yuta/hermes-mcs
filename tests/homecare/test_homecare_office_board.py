"""事業所の状況ボード（#550）— 完全合成、一時台帳。"""
import homecare_catalog
import homecare_office_board as board

REGISTRY = homecare_catalog.registry(["pharmacy"])


def test_counts_without_staff_breakdown(db):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    for vid, status, staff in ((11, "done", 1), (12, "planned", 1), (13, "cancelled", 1), (14, "planned", None)):
        db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
                   " VALUES(?,1,?,'pharmacy.home_visit','2026-06-01',?,0,0)", (vid, staff, status))
    db.execute("INSERT INTO patient_absences(patient_id, kind, started_on, created_at, updated_at)"
               " VALUES(1, 'hospital', '2026-06-01', 0, 0)")
    db.commit()
    found = board.board(db, "2026-06-01")
    assert found["visits"] == {"planned": 2, "done": 1, "cancelled": 1}
    assert found["unassigned"] == 1 and found["absent_patients"] == 1
    assert "職員ごとの数字は出しません" in found["note"]
    assert "by_staff" not in found and "rate" not in found and "score" not in found
