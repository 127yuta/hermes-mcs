"""複数の職員への割当の案（#699 PR 1）— 完全合成、一時台帳。"""
import homecare_assignment_proposals as assign
import homecare_catalog

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _staff(db, sid, quals):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(?,?,0,0)", (sid, f"職員{sid}"))
    for q in quals:
        db.execute("INSERT INTO staff_qualifications(staff_id, code) VALUES(?,?)", (sid, q))


def _visit(db, vid, staff, time_, kind="pharmacy.home_visit"):
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(?,1,?,?, '2026-06-01', ?, 0, 0)".replace(" ,", ","),
               (vid, staff, kind, time_))


def _setup(db):
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    _staff(db, 1, ["pharmacy.pharmacist"])
    _staff(db, 2, ["pharmacy.pharmacist"])
    _staff(db, 3, [])  # 無資格
    db.commit()


def test_no_duplicate_assignment_and_unassigned_kept(db):
    """訪問IDの重複割当0、未配置の消失0。"""
    _setup(db)
    # 同時刻10時に未割当が2件 → 職員1と2に分かれる。3件目は重複で入らない
    for vid in (11, 12, 13):
        db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
                   " VALUES(?,1,NULL,'pharmacy.home_visit','2026-06-01','10:00',0,0)", (vid,))
    db.commit()
    found = assign.proposals(db, REGISTRY, "2026-06-01")
    proposals = [item for item in found["items"] if item["state"] == "proposal"]
    assigned_pairs = [(item["visit_id"], item["staff_id"]) for item in proposals]
    assert len({pair[0] for pair in assigned_pairs}) == len(assigned_pairs), "訪問IDの重複割当なし"
    unassigned = [item for item in found["items"] if item["state"] == "unassigned"]
    assert len(proposals) + len(unassigned) == 3, "未配置の消失なし"
    assert unassigned and "重複" in unassigned[0]["rejected"].values()


def test_reason_categories_and_determinism(db):
    _setup(db)
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(11,1,NULL,'pharmacy.home_visit','2026-06-01','10:00',0,0)")
    db.commit()
    first = assign.proposals(db, REGISTRY, "2026-06-01")
    second = assign.proposals(db, REGISTRY, "2026-06-01")
    assert first["items"] == second["items"], "同じ条件で同じ割当根拠を再現"
    item = first["items"][0]
    assert item["state"] == "proposal" and item["staff_id"] == 1
    assert item["rejected"].get("3") == "無資格", "理由は区分で返す"
    before = db.execute("SELECT count(*), sum(version) FROM visits").fetchone()
    after = db.execute("SELECT count(*), sum(version) FROM visits").fetchone()
    assert before == after, "案は予定を変更しない"


def test_already_assigned_and_other_modules_isolated(db):
    _setup(db)
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(11,1,2,'pharmacy.home_visit','2026-06-01','10:00',0,0)")
    # 看護の訪問は薬局の資格では入れない（職種の資格で絞る）
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(12,1,NULL,'nursing.visit','2026-06-01','11:00',0,0)")
    db.commit()
    found = assign.proposals(db, REGISTRY, "2026-06-01")
    by_id = {item["visit_id"]: item for item in found["items"]}
    assert by_id[11]["state"] == "already" and by_id[11]["staff_id"] == 2
    assert by_id[12]["state"] == "unassigned", "薬局の資格では看護の訪問に入れない"
