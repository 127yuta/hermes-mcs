"""地図なしのルート表（#648）— 完全合成、一時台帳。"""
import homecare_catalog
import homecare_route_table as route_table

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _visit(db, vid, pid, staff, time_, status="planned", astart=None, aend=None):
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, status,"
               " actual_start_time, actual_end_time, created_at, updated_at)"
               " VALUES(?,?,?,?,'2026-06-01',?,?,?,?,0,0)",
               (vid, pid, staff, 'pharmacy.home_visit', time_, status, astart, aend))


def _setup(db):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員A', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    _visit(db, 11, 1, 1, "10:00", "done", "10:05", "10:35")
    _visit(db, 12, 1, 1, "11:00", "done")  # 実施したが時刻は未記録
    _visit(db, 13, 1, 1, None)  # 時刻なし
    _visit(db, 14, 1, None, "12:00")  # 未割当
    db.commit()


def test_three_sections_and_order(db):
    _setup(db)
    found = route_table.day(db, "2026-06-01")
    assert [row["visit_id"] for row in found["timed"]] == [11, 12]
    assert [row["visit_id"] for row in found["untimed"]] == [13], "時刻のない訪問は別の段"
    assert [row["visit_id"] for row in found["unassigned"]] == [14], "未割当は別の段"
    row11 = found["timed"][0]
    assert row11["actual_start_time"] == "10:05" and row11["time_recorded"]


def test_unrecorded_is_not_estimated(db):
    _setup(db)
    found = route_table.day(db, "2026-06-01")
    row12 = next(row for row in found["timed"] if row["visit_id"] == 12)
    assert row12["actual_start_time"] is None and not row12["time_recorded"]
    assert found["done_without_times"] == 1, "実施済みで時刻のない件数を分ける"
    assert "推定しません" in found["note"]
    # 職員で絞ると他の職員の予定は出ない。未割当は職員の絞り込みでは出さない扱いを確かめる
    by_staff = route_table.day(db, "2026-06-01", staff_id=1)
    assert all(row["visit_id"] != 14 for row in by_staff["timed"] + by_staff["untimed"])
