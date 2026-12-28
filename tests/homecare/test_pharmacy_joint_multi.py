"""#1345: 医師との同時訪問・複数名での訪問の確認項目と確認記録 — 完全合成。"""
from __future__ import annotations

import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_visits as visits
import pharmacy_api
import pharmacy_requirements as requirements

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    pharmacist = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                actor=None, registry=REGISTRY)["staff_id"]
    companion = records.create(db, "staff", {"name": "合成 同行事務", "qualifications": ["core.clerk"]},
                               actor=pharmacist, registry=REGISTRY)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 患者", "phone": "0", "address": "合成市1-1"},
                         actor=pharmacist, registry=REGISTRY)["patient_id"]
    return db, pharmacist, companion, pid


def _visit(db, actor, pid, day, kind, *, status="done", companion_ids=()):
    row = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "visit_date": day, "kind": kind}, actor=actor)
    if companion_ids:
        for cid in companion_ids:
            db.execute("INSERT INTO visit_staff(visit_id,staff_id,role) VALUES(?,?,?)", (row["visit_id"], cid, "同行"))
    if status == "done":
        visits.update(db, REGISTRY, row["visit_id"], {"status": "done"}, expected_version=row["version"], actor=actor)
    return row["visit_id"]


def test_physician_joint_six_month_detection_and_expiry(world):
    db, actor, _, pid = world
    _visit(db, actor, pid, "2026-01-15", "pharmacy.physician_joint")
    # 5か月後（6か月以内）: 検出される
    _visit(db, actor, pid, "2026-06-20", "pharmacy.physician_joint")
    within = requirements.check(db, REGISTRY, pid, "2026-06")
    jm = within["joint_multi_checks"]
    assert len(jm) == 1 and jm[0]["check_kind"] == "physician_joint"
    assert jm[0]["within_6_months"] is True
    assert jm[0]["previous_joint_date"] == "2026-01-15"
    assert "joint_within_6_months" in [f["code"] for f in jm[0]["findings"]]

    # 6か月超過（2026-06-20 の 6か月後は 2026-12-20）: 2026-12-21 は非検出
    _visit(db, actor, pid, "2026-12-21", "pharmacy.physician_joint")
    after = requirements.check(db, REGISTRY, pid, "2026-12")
    jm_after = after["joint_multi_checks"]
    assert len(jm_after) == 1
    assert jm_after[0]["within_6_months"] is False
    assert "joint_within_6_months" not in [f["code"] for f in jm_after[0]["findings"]]


def test_same_day_incompatible_and_confirmation_clears_missing_items(world):
    db, actor, _, pid = world
    vid = _visit(db, actor, pid, "2026-07-10", "pharmacy.physician_joint")
    _visit(db, actor, pid, "2026-07-10", "pharmacy.emergency_joint")

    before = requirements.check(db, REGISTRY, pid, "2026-07")
    entry = before["joint_multi_checks"][0]
    codes = {f["code"] for f in entry["findings"]}
    assert {"joint_same_day_incompatible", "joint_consent_missing", "joint_zaisokan_missing", "joint_source_missing"} <= codes

    # 人確認記録を登録（同意日・在総管確認日・医師訪問日の出所 external_visit）
    saved = pharmacy_api.write(db, "joint-multi.confirm", {
        "visit_id": vid,
        "expected_version": 0,
        "values": {
            "confirmation_kind": "physician_joint",
            "consent_on": "2026-07-08",
            "consent_recipient": "本人",
            "zaisokan_confirmed_on": "2026-07-09",
            "physician_name": "合成 医師",
            "physician_visit_source": "external_visit",
            "physician_visit_ref": "往診予定 2026-07-10",
            "note": "医療機関へ確認済み",
        },
    }, actor=actor, registry=REGISTRY)["record"]
    assert saved["version"] == 1 and saved["physician_visit_source"] == "external_visit"

    # バージョン競合は Conflict
    with pytest.raises(homecare_store.Conflict):
        pharmacy_api.write(db, "joint-multi.confirm", {
            "visit_id": vid, "expected_version": 0,
            "values": {"confirmation_kind": "physician_joint", "consent_on": "2026-07-08"},
        }, actor=actor, registry=REGISTRY)

    after = requirements.check(db, REGISTRY, pid, "2026-07")
    after_codes = {f["code"] for f in after["joint_multi_checks"][0]["findings"]}
    assert "joint_consent_missing" not in after_codes
    assert "joint_zaisokan_missing" not in after_codes
    assert "joint_source_missing" not in after_codes
    # 同日の別訪問事実は残る（算定断定はしない）
    assert "joint_same_day_incompatible" in after_codes


def test_multi_staff_kind_and_companion_attribute_checks(world):
    db, actor, companion, pid = world
    # 1) pharmacy.multi_staff で同行職員未登録 + 同日に transition_initial
    v1 = _visit(db, actor, pid, "2026-08-05", "pharmacy.multi_staff")
    _visit(db, actor, pid, "2026-08-05", "pharmacy.transition_initial")
    # 2) 定期訪問に同行職員（visit_staff）を付けた属性ベース
    v2 = _visit(db, actor, pid, "2026-08-12", "pharmacy.home_visit", companion_ids=(companion,))

    res = requirements.check(db, REGISTRY, pid, "2026-08")
    by_visit = {e["visit_id"]: e for e in res["joint_multi_checks"]}
    assert set(by_visit) == {v1, v2}
    c1 = {f["code"] for f in by_visit[v1]["findings"]}
    assert {"multi_companion_missing", "multi_same_day_incompatible", "multi_necessity_missing", "multi_consent_missing"} <= c1
    c2 = {f["code"] for f in by_visit[v2]["findings"]}
    assert "multi_companion_missing" not in c2
    assert {"multi_necessity_missing", "multi_consent_missing"} <= c2
    assert by_visit[v2]["companions"][0]["staff_id"] == companion

    # 処方医必要性確認・理由・同意を登録すると不足項目が消える
    pharmacy_api.write(db, "joint-multi.confirm", {
        "visit_id": v2,
        "expected_version": 0,
        "values": {
            "confirmation_kind": "multi_staff",
            "consent_on": "2026-08-10",
            "necessity_confirmed_on": "2026-08-10",
            "necessity_source": "処方箋備考欄",
            "necessity_reason": "単独での指導確保が困難なため",
        },
    }, actor=actor, registry=REGISTRY)
    res_after = requirements.check(db, REGISTRY, pid, "2026-08")
    by_visit_after = {e["visit_id"]: e for e in res_after["joint_multi_checks"]}
    assert by_visit_after[v2]["findings"] == []

    # 読取りルートでも確認記録が返る
    listed = pharmacy_api.read(db, "joint-multi-confirmations", {"patient": str(pid)}, registry=REGISTRY)
    assert len(listed["items"]) == 1 and listed["items"][0]["visit_id"] == v2
