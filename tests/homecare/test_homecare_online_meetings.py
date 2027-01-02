"""オンラインの面談（#675）— 完全合成、一時台帳。再移行も確かめる。"""
import homecare_online_meetings as om


def test_record_list_cancel_not_a_visit(db):
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    mid = om.record(db, 1, "2026-06-01", start_time="10:00", end_time="10:30", link="https://example.invalid/m")
    assert len(om.of_day(db, "2026-06-01")) == 1
    om.cancel(db, mid)
    assert om.of_day(db, "2026-06-01") == []
    # 行は残る（取消の印）
    assert db.execute("SELECT cancelled FROM online_meetings WHERE meeting_id=?", (mid,)).fetchone()[0] == 1


def test_overlap_is_proposal_not_block(db):
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, start_time, created_at, updated_at)"
               " VALUES(11, 1, 1, 'pharmacy.home_visit', '2026-06-01', 'planned', '10:00', 0, 0)")
    mid = om.record(db, 1, "2026-06-01", start_time="10:00")
    found = om.overlaps(db, "2026-06-01")
    assert len(found) == 1 and found[0]["meeting_id"] == mid
    assert "自動では変更しません" in found[0]["note"]


def test_no_mixing_in_visit_counts(db):
    om.record(db, 1, "2026-06-01")
    proof = om.verify_no_visit_mixing(db, "2026-06-01")
    assert proof["online_meetings"] == 1 and proof["visits"] == 0
    assert "訪問ではありません" in proof["note"]


def test_api_record_and_cancel_use_registered_write_routes(db):
    import homecare_api
    import homecare_catalog

    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    registry = homecare_catalog.registry(["pharmacy"])
    made = homecare_api.write(db, "online-meeting.record",
                              {"patient_id": 1, "day": "2026-06-01", "start_time": "10:00", "actor": 1},
                              registry=registry, allowed=None)
    assert made["meeting_id"]
    created = db.execute("SELECT created_at FROM online_meetings WHERE meeting_id=?",
                         (made["meeting_id"],)).fetchone()[0]
    assert created > 0
    out = homecare_api.write(db, "online-meeting.cancel", {"meeting_id": made["meeting_id"], "actor": 1},
                             registry=registry, allowed=None)
    assert out["cancelled"] is True
    assert om.of_day(db, "2026-06-01") == []
