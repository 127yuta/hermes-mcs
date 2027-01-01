"""週・月の必要回と訪問の窓（#700 PR 1）— 完全合成、一時台帳。"""
import homecare_catalog
import pharmacy_visit_windows as windows

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    for pid in (1, 2, 3):
        db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at)"
                   " VALUES(?, '患者', '000', 0, 0)", (pid,))
    # 患者1: 1/4開始14日分 → 終了1/17
    db.execute("INSERT INTO pharmacy_prescriptions(prescription_id, patient_id, issued_on, created_at, updated_at)"
               " VALUES(1, 1, '2026-01-04', 0, 0)")
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, days)"
               " VALUES(1, 1, '薬A', 14)")
    # 患者2: 日数なし（確定待ち）
    db.execute("INSERT INTO pharmacy_prescriptions(prescription_id, patient_id, issued_on, created_at, updated_at)"
               " VALUES(2, 2, '2026-01-04', 0, 0)")
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, days)"
               " VALUES(2, 1, '薬B', NULL)")
    db.commit()


def test_spec_example_window(db):
    """1/4開始14日分→1/17終了→目標1/14・限度1/15。"""
    _setup(db)
    found = windows.windows_for(db, 1, today="2026-01-05")
    assert found["medication_end"] == "2026-01-17"
    assert found["target"] == "2026-01-14" and found["limit"] == "2026-01-15"
    assert found["status"] == "proposal"
    assert "自動確定しません" in found["note"]


def test_frequency_unknown_and_earliest_interval(db):
    _setup(db)
    found = windows.windows_for(db, 2, today="2026-01-05")
    assert found["status"] == "frequency_unknown", "確定待ちは窓を出さない"
    # 前の訪問から6日: 1/10に実施済み → 最早1/16。限度1/15を超える → overdue
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(1, 1, 1, 'pharmacy.home_visit', '2026-01-10', 'done', 0, 0)")
    db.commit()
    found = windows.windows_for(db, 1, today="2026-01-11")
    assert found["earliest"] == "2026-01-16" and found["status"] == "overdue", "間隔と限度が両立しないときは隠さない"
    # 予定済みがあれば planned
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(2, 1, 1, 'pharmacy.home_visit', '2026-01-16', 'planned', 0, 0)")
    db.commit()
    assert windows.windows_for(db, 1, today="2026-01-11")["status"] == "planned"


def test_deterministic_order_and_no_writes(db):
    _setup(db)
    before = db.execute("SELECT count(*) FROM visits").fetchone()[0]
    first = windows.required(db, REGISTRY, today="2026-01-05", period_end="2026-01-31")
    second = windows.required(db, REGISTRY, today="2026-01-05", period_end="2026-01-31")
    assert [i["key"] for i in first["items"]] == [i["key"] for i in second["items"]], "生成順を変えても再現"
    assert len(first["frequency_unknown"]) == 1, "頻度不明は別一覧"
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == before, "読取りは予定を作らない"
    assert "6日" in first["note"]
