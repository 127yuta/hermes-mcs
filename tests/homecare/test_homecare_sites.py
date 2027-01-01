"""拠点（店舗）の台帳（#657）— 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import homecare_sites as sites

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員A', 0, 0)")
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(2, '職員B', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者A', '000', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(2, '患者B', '000', 0, 0)")
    db.commit()


def test_empty_ledger_behaves_as_before(db):
    _setup(db)
    found = sites.listed(db)
    assert found["items"] == [] and "事業所全体" in found["note"]
    assert sites.patient_filter(db, None) is None, "拠点がなければ絞らない"


def test_two_sites_filtering_matches_whole(db):
    """合成の2拠点で、拠点ごとの絞り込みと全体の表示が一致する。"""
    _setup(db)
    a = sites.create(db, {"name": "本店"}, actor=1)["site_id"]
    b = sites.create(db, {"name": "支店"}, actor=1)["site_id"]
    sites.assign_patient(db, 1, a, actor=1)
    sites.assign_patient(db, 2, b, actor=1)
    sites.assign_staff(db, 1, a, actor=1)
    sites.assign_staff(db, 1, b, actor=1)  # 複数所属
    db.commit()
    assert sites.patient_filter(db, a) == {1} and sites.patient_filter(db, b) == {2}
    union = sites.patient_filter(db, a) | sites.patient_filter(db, b)
    assert union == {1, 2}, "拠点ごとの和が全体と一致"
    found = sites.listed(db)
    counts = {item["site_id"]: (item["staff"], item["patients"]) for item in found["items"]}
    assert counts[a] == (1, 1) and counts[b] == (1, 1)


def test_retire_keeps_assignments_and_reassign(db):
    _setup(db)
    a = sites.create(db, {"name": "本店"}, actor=1)["site_id"]
    sites.assign_patient(db, 1, a, actor=1)
    sites.retire(db, a, actor=1)
    assert sites.listed(db)["items"] == [], "廃止は一覧から外れる"
    assert sites.listed(db, include_retired=True)["items"], "行は消えない"
    assert sites.patient_filter(db, a) == {1}, "所属は残る（過去の読み替えを変えない）"
    b = sites.create(db, {"name": "支店"}, actor=1)["site_id"]
    sites.assign_patient(db, 1, b, actor=1)
    assert sites.patient_filter(db, a) == set() and sites.patient_filter(db, b) == {1}, "担当拠点は1つ"
    sites.assign_patient(db, 1, None, actor=1)
    assert sites.patient_filter(db, b) == set(), "空に戻すと事業所全体"
    with pytest.raises(ValueError):
        sites.retire(db, 9999, actor=1)
    with pytest.raises(Exception):
        sites.create(db, {"name": ""}, actor=1)
