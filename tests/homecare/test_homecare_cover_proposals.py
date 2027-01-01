"""急な欠勤の振り直しの案（#701）— 完全合成、一時台帳。"""
import homecare_catalog
import homecare_cover_proposals as cover

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _staff(db, sid, name, quals):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(?,?,0,0)", (sid, name))
    for q in quals:
        db.execute("INSERT INTO staff_qualifications(staff_id, code) VALUES(?,?)", (sid, q))


def _setup(db):
    _staff(db, 1, "欠勤者", ["pharmacy.pharmacist"])
    _staff(db, 2, "代行A", ["pharmacy.pharmacist"])
    _staff(db, 3, "無資格", [])
    _staff(db, 4, "満員", ["pharmacy.pharmacist"])
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    # 欠勤者の予定: 10時（代行できる）、11時（満員と重なるが代行Aは空き→担当のみ）、時刻なし
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(11, 1, 1, 'pharmacy.home_visit', '2026-06-01', '10:00', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(12, 1, 1, 'pharmacy.home_visit', '2026-06-01', '11:00', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, created_at, updated_at)"
               " VALUES(13, 1, 1, 'pharmacy.home_visit', '2026-06-01', 0, 0)")
    # 代行Aは10時に予定あり → 10時の訪問には入れない。満員は10時も11時も予定あり
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(21, 1, 2, 'pharmacy.home_visit', '2026-06-01', '10:00', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(22, 1, 4, 'pharmacy.home_visit', '2026-06-01', '10:00', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(23, 1, 4, 'pharmacy.home_visit', '2026-06-01', '11:00', 0, 0)")
    # 実施済みは保護
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, status, created_at, updated_at)"
               " VALUES(14, 1, 1, 'pharmacy.home_visit', '2026-06-01', '09:00', 'done', 0, 0)")
    # 同行だけの訪問（主担当は代行A）
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(15, 1, 2, 'pharmacy.home_visit', '2026-06-01', '14:00', 0, 0)")
    db.execute("INSERT INTO visit_staff(visit_id, staff_id, role) VALUES(15, 1, 'companion')")
    db.commit()


def test_three_classes_and_protection(db):
    _setup(db)
    found = cover.proposals(db, 1, "2026-06-01")
    by_id = {item["visit_id"]: item for item in found["items"]}
    assert 14 not in by_id, "実施済みは対象外"
    # 11は10時: 代行Aは10時に予定あり・無資格は除外 → 時刻の相談が要る
    assert by_id[11]["class"] == "time_consult"
    # 12は11時: 代行Aは空き → 担当だけ変更できる
    assert by_id[12]["class"] == "staff_only" and by_id[12]["candidates"] == [2]
    assert 3 not in by_id[12]["candidates"], "無資格は候補にしない"
    # 13は時刻なし: 時刻が決まっていないので担当だけで入れる
    assert by_id[13]["class"] == "staff_only"
    # 同行だけの訪問は主担当の維持として別に出す
    assert [row["visit_id"] for row in found["companion_only"]] == [15]
    assert found["counts"]["staff_only"] + found["counts"]["time_consult"] + found["counts"]["unassigned"] == found["total"]
    # 資格のある代わりがいない職員の予定は「代わりが見つからない」
    _staff(db, 5, "専門", ["pharmacy.x_unique"])
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, start_time, created_at, updated_at)"
               " VALUES(31, 1, 5, 'pharmacy.home_visit', '2026-06-01', '10:00', 0, 0)")
    db.commit()
    other = cover.proposals(db, 5, "2026-06-01")
    assert other["items"][0]["class"] == "unassigned"


def test_proposal_changes_nothing(db):
    _setup(db)
    before = db.execute("SELECT count(*), sum(version) FROM visits").fetchone()
    cover.proposals(db, 1, "2026-06-01")
    after = db.execute("SELECT count(*), sum(version) FROM visits").fetchone()
    assert before == after, "提案は元の予定を変えない"
    assert "主担当を維持" in cover.proposals(db, 1, "2026-06-01")["note"]
