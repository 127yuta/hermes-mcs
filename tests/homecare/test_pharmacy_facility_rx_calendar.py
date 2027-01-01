"""施設の定期処方のカレンダー（#576）— 完全合成、一時台帳。"""
import homecare_catalog
import pharmacy_facility_rx_calendar as calendar

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _rx(db, rx_id, pid, issued, lines):
    db.execute("INSERT INTO pharmacy_prescriptions(prescription_id, patient_id, issued_on, created_at, updated_at)"
               " VALUES(?,?,?,0,0)", (rx_id, pid, issued))
    for pos, (started, days) in enumerate(lines, 1):
        db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, started_on, days)"
                   " VALUES(?,?,?,?,?)", (rx_id, pos, f"薬{pos}", started, days))


def _setup(db):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    db.execute("INSERT INTO facilities(facility_id, name, created_at, updated_at) VALUES(1, '施設', 0, 0)")
    for pid in (1, 2, 3, 4):
        db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at)"
                   " VALUES(?, '患者', '000', 0, 0)", (pid,))
        db.execute("INSERT INTO patient_residencies(patient_id, facility_id, started_on) VALUES(?,1,'2026-01-01')", (pid,))
    # 患者1: 6/1開始14日分 → 6/14に切れる（次の巡回6/15より前）
    _rx(db, 1, 1, "2026-05-20", [("2026-06-01", 14)])
    # 患者2: 6/1開始30日分 → 6/30まで持つ
    _rx(db, 2, 2, "2026-05-20", [("2026-06-01", 30)])
    # 患者3: 日数なし（期間不明）
    _rx(db, 3, 3, "2026-05-20", [(None, None)])
    # 患者4: 入院中
    _rx(db, 4, 4, "2026-05-20", [("2026-06-01", 5)])
    db.execute("INSERT INTO patient_absences(patient_id, kind, started_on, created_at, updated_at)"
               " VALUES(4, 'hospital', '2026-06-01', 0, 0)")
    db.execute("INSERT INTO visit_rounds(round_id, facility_id, staff_id, round_date, created_at, updated_at)"
               " VALUES(1, 1, 1, '2026-06-15', 0, 0)")
    db.commit()


def test_short_unknown_away_separated(db):
    _setup(db)
    found = calendar.calendar(db, 1, today="2026-06-02")
    assert found["next_round_date"] == "2026-06-15"
    assert found["short_before_next"] == 1, "次の往診までに足りない人は1人"
    short = next(item for item in found["items"] if item["patient_id"] == 1)
    assert short["medication_end"] == "2026-06-14" and short["short_before_next"]
    assert found["unknown_period"] == 1, "期間不明は計算に入れないが人数には出す"
    assert found["away"] == 1, "入院中は別に分ける"
    assert "0日にはしません" in found["note"] and "実績とはみなしません" in found["note"]


def test_multiple_drugs_count_once(db):
    _setup(db)
    # 患者2に早く切れる薬を足しても人数は1人のまま
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, started_on, days)"
               " VALUES(2, 2, '薬2', '2026-06-01', 3)")
    db.commit()
    found = calendar.calendar(db, 1, today="2026-06-02")
    persons = [item["patient_id"] for item in found["items"]]
    assert len(persons) == len(set(persons)), "同じ人の複数薬を人数に重ねない"
    entry = next(item for item in found["items"] if item["patient_id"] == 2)
    assert entry["medication_end"] == "2026-06-03", "いちばん早く切れる日"
