"""依頼元ごとの面と挨拶の記録（#723）— 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import homecare_partners as partners
import homecare_records as records
import homecare_store

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    records.create(db, "staff", {"name": "職員", "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                   registry=REGISTRY)
    db.execute("INSERT INTO organizations(organization_id, name, kind, created_at, updated_at)"
               " VALUES(1, '見本病院', 'medical', 0, 0)")
    db.execute("INSERT INTO organization_contacts(contact_id, organization_id, name, created_at, updated_at)"
               " VALUES(1, 1, '担当者', 0, 0)")
    db.commit()


def test_record_and_append_only(db):
    _setup(db)
    made = partners.record(db, 1, {"kind": "greeting", "on_date": "2026-06-01", "contact_id": 1,
                                   "note": "初回の挨拶"}, actor=1)
    assert made["partner_visit_id"]
    with pytest.raises(Exception):
        db.execute("DELETE FROM partner_visits")
    with pytest.raises(Exception):
        db.execute("UPDATE partner_visits SET note='x'")
    with pytest.raises(Exception):  # 他の事業所の担当者は結べない
        partners.record(db, 1, {"kind": "greeting", "on_date": "2026-06-01", "contact_id": 99}, actor=1)
    with pytest.raises(Exception):
        partners.record(db, 1, {"kind": "bogus", "on_date": "2026-06-01"}, actor=1)


def test_reversal_keeps_both_rows(db):
    _setup(db)
    made = partners.record(db, 1, {"kind": "study", "on_date": "2026-06-01", "note": "勉強会"}, actor=1)
    partners.reverse(db, made["partner_visit_id"], actor=1)
    count = db.execute("SELECT count(*) FROM partner_visits").fetchone()[0]
    assert count == 2, "打ち消しも追記で残る"
    active = partners._active_rows(db, 1)
    assert active == [], "打ち消した行は読取りに出ない"
    with pytest.raises(homecare_store.Conflict):
        partners.reverse(db, made["partner_visit_id"], actor=1)


def test_overview_joins_referrals_by_name_honestly(db):
    _setup(db)
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者A', '000', 0, 0)")
    cols = [row[1] for row in db.execute("PRAGMA table_info(patient_organizations)")]
    if "relation" in cols:
        db.execute("INSERT INTO patient_organizations(patient_id, organization_id, relation, started_on, created_at, updated_at) VALUES(1, 1, 'other', '2026-01-01', 0, 0)")
    else:
        db.execute("INSERT INTO patient_organizations(patient_id, organization_id) VALUES(1, 1)")
    db.execute("INSERT INTO referrals(name, referral_date, source_org, created_at, updated_at)"
               " VALUES('依頼者', '2026-06-01', '見本病院', 0, 0)")
    partners.record(db, 1, {"kind": "phone", "on_date": "2026-06-05"}, actor=1)
    db.commit()
    found = partners.overview(db, 1, today="2026-06-10")
    assert found["last_referral_date"] == "2026-06-01" and found["last_visit_date"] == "2026-06-05"
    assert len(found["referrals"]) == 1
    assert "名前の一致" in found["source_note"], "名の一致は人が確かめる"
    assert found["partner_visits"][0]["kind_label"] == "電話"


def test_listed_has_no_scores(db):
    _setup(db)
    db.execute("INSERT INTO organizations(organization_id, name, kind, created_at, updated_at)"
               " VALUES(2, '別の医院', 'medical', 0, 0)")
    partners.record(db, 1, {"kind": "greeting", "on_date": "2026-06-01"}, actor=1)
    db.commit()
    found = partners.listed(db, today="2026-06-10")
    assert len(found["items"]) == 2
    assert "断定しません" in found["note"]
    assert all("score" not in item and "rank" not in item for item in found["items"])
