"""単一建物の人数の見える化（#577）— 完全合成、一時台帳。"""
import homecare_building_counts as counts
import homecare_catalog
import homecare_records as records

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _patient(db, name):
    if db.execute("SELECT 1 FROM staff WHERE staff_id=1").fetchone() is None:
        records.create(db, "staff", {"name": "職員", "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                       registry=REGISTRY)
    return records.create(db, "patient", {"name": name, "phone": "000"}, actor=1, registry=REGISTRY)["patient_id"]


def _facility(db, name="合成施設"):
    cursor = db.execute("INSERT INTO facilities(name, created_at, updated_at) VALUES(?, 0, 0)", (name,))
    return cursor.lastrowid


def _residency(db, patient_id, facility_id, started="2026-01-01", ended=None):
    db.execute("INSERT INTO patient_residencies(patient_id, facility_id, started_on, ended_on) VALUES(?,?,?,?)",
               (patient_id, facility_id, started, ended))


def _visit(db, patient_id, day, kind="pharmacy.home_visit", status="planned"):
    db.execute("INSERT INTO visits(patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(?, 1, ?, ?, ?, 0, 0)", (patient_id, kind, day, status))


def test_counts_split_planned_and_done_without_duplicates(db):
    facility = _facility(db)
    one, two = _patient(db, "患者A"), _patient(db, "患者B")
    home = _patient(db, "個人宅の人")
    _residency(db, one, facility)
    _residency(db, two, facility)
    _visit(db, one, "2026-06-03", status="done")
    _visit(db, one, "2026-06-10", status="done")  # 同じ患者の2回目 — 重複して数えない
    _visit(db, two, "2026-06-20")
    _visit(db, home, "2026-06-05")  # 個人宅は対象外
    _visit(db, two, "2026-06-21", kind="pharmacy.delivery")  # 配薬のみは数えない
    _visit(db, two, "2026-06-22", status="cancelled")  # 取消は除く
    found = counts.building_counts(db, REGISTRY, "2026-06")
    assert len(found["items"]) == 1
    item = found["items"][0]
    assert item["residents"] == 2 and item["done"] == 1 and item["planned"] == 1
    assert item["tier"] == "2〜9人" and item["to_next_tier"] == 8
    assert "断定しません" in found["note"]


def test_tiers_and_boundary_distance(db):
    facility = _facility(db)
    for i in range(9):
        pid = _patient(db, f"患者{i}")
        _residency(db, pid, facility)
        _visit(db, pid, "2026-06-05", status="done")
    item = counts.building_counts(db, REGISTRY, "2026-06")["items"][0]
    assert item["tier"] == "2〜9人" and item["to_next_tier"] == 1, "あと1人で10人以上の区分"
    tenth = _patient(db, "患者10")
    _residency(db, tenth, facility)
    _visit(db, tenth, "2026-06-05", status="done")
    item = counts.building_counts(db, REGISTRY, "2026-06")["items"][0]
    assert item["tier"] == "10人以上" and item["to_next_tier"] == 0


def test_mid_month_changes_and_previous_month(db):
    facility = _facility(db)
    pid = _patient(db, "患者A")
    _residency(db, pid, facility, started="2026-06-15")
    _visit(db, pid, "2026-06-20")
    leaver = _patient(db, "退去する人")
    _residency(db, leaver, facility, started="2026-01-01", ended="2026-06-10")
    _visit(db, leaver, "2026-05-20", status="done")
    found = counts.building_counts(db, REGISTRY, "2026-06")
    kinds = {change["kind"] for change in found["mid_month_changes"]}
    assert "入居" in kinds and "退去" in kinds, "月の途中の入退去を添える"
    assert found["previous"].get(facility) == 1, "前月は退去した人の1件"


def test_no_module_declaration_counts_nothing(db):
    class Empty:
        modules = []

    found = counts.building_counts(db, Empty(), "2026-06")
    assert found["items"] == [] and found["kinds"] == [], "宣言がなければ何も数えない"
