"""服薬時点の集中度（#578）— 完全合成、一時台帳。"""
import pharmacy_dose_timing as timing


def test_read_usage_rules():
    assert timing.read_usage("1日3回 毎食後") == frozenset({"morning", "noon", "evening"})
    assert timing.read_usage("1日2回 朝夕食後") == frozenset({"morning", "evening"})
    assert timing.read_usage("就寝前") == frozenset({"bedtime"})
    assert timing.read_usage("疼痛時") == frozenset({"prn"})
    assert timing.read_usage("食間") == frozenset({"between_meals"})
    assert timing.read_usage("週1回 起床時") == frozenset({"morning"})
    assert timing.read_usage("適宜") is None, "読めない行は推定しない"
    assert timing.read_usage("") is None
    assert timing.daily_frequency("1日1回 朝食後") == 1
    assert timing.daily_frequency("毎食後") == 3


def _setup(db):
    db.execute("INSERT INTO patients(name, phone, created_at, updated_at) VALUES('患者A', '000', 0, 0)")
    db.execute("INSERT INTO patients(name, phone, created_at, updated_at) VALUES('患者B', '000', 0, 0)")
    db.execute("INSERT INTO facilities(name, created_at, updated_at) VALUES('合成施設', 0, 0)")
    db.execute("INSERT INTO facility_units(facility_id, name, created_at, updated_at) VALUES(1, '東棟', 0, 0)")
    db.execute("INSERT INTO patient_residencies(patient_id, facility_id, unit_id, started_on) VALUES(1, 1, 1, '2026-01-01')")
    db.execute("INSERT INTO patient_residencies(patient_id, facility_id, unit_id, started_on) VALUES(2, 1, 1, '2026-01-01')")
    db.execute("INSERT INTO pharmacy_prescriptions(prescription_id, patient_id, issued_on, created_at, updated_at)"
               " VALUES(1, 1, '2026-06-01', 0, 0)")
    db.execute("INSERT INTO pharmacy_prescriptions(prescription_id, patient_id, issued_on, created_at, updated_at)"
               " VALUES(2, 2, '2026-06-01', 0, 0)")
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, usage, days)"
               " VALUES(1, 1, '薬甲', '1日1回 朝食後', 30)")
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, usage, days)"
               " VALUES(1, 2, '薬乙', '1日1回 夕食後', 30)")
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, usage, days)"
               " VALUES(2, 1, '薬丙', '1日3回 毎食後', 30)")
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, usage, days)"
               " VALUES(2, 2, '薬丁', '読めない用法', 30)")
    db.commit()


def test_concentration_counts_and_unreadable(db):
    _setup(db)
    found = timing.concentration(db, today="2026-06-10")
    unit = found["units"][0]
    assert unit["timepoints"]["morning"]["patients"] == 2, "毎食後は朝昼夕"
    assert unit["timepoints"]["noon"]["patients"] == 1
    assert unit["timepoints"]["evening"]["patients"] == 2
    assert unit["unreadable_patients"] == 1, "読めない行は患者ごとに数える"
    assert "推定で埋めていません" in found["note"]


def test_candidates_are_rule_based_and_marked(db):
    _setup(db)
    found = timing.concentration(db, today="2026-06-10")
    assert len(found["candidates"]) == 1
    candidate = found["candidates"][0]
    assert candidate["patient_id"] == 1, "朝夕だけで1日1回の薬が多い入居者"
    assert candidate["once_daily_lines"] == 2
    assert "薬学的な判断は含みません" in candidate["note"]


def test_expired_prescriptions_excluded(db):
    _setup(db)
    found = timing.concentration(db, today="2026-08-01")
    assert found["units"] == [], "カバーが終わった処方は対象にしない"
    assert found["candidates"] == []
