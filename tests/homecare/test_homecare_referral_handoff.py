"""相談から初回訪問への引継ぎ（#1950）— 完全合成、一時台帳。"""
import pytest

import homecare_api
import homecare_catalog
import homecare_records as records
import homecare_referrals as referrals
import homecare_store

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _write(db, op, body, actor):
    return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=None, mcs_patients=list)


def _staff(db, name="合成 薬剤師"):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                          registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 花子", **extra):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000", **extra}, actor=actor,
                          registry=REGISTRY)["patient_id"]


def _started(db, actor, patient, **values):
    made = _write(db, "referral.create", {"values": {"name": "合成 依頼者", "referral_date": "2026-06-01",
                                                     **values}}, actor)["record"]
    return _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "started",
                                              "on_date": "2026-06-10", "expected_version": made["version"],
                                              "patient_id": patient}, actor)["record"]


def test_confirmed_conditions_carry_provenance(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    started = _started(db, actor, patient, source_org="見本病院", preferred_timeframe="午前",
                       preferred_frequency="週2回", discharge_on="2026-06-09")
    hand = referrals.handoff(db, started["referral_id"])
    assert hand["patient_id"] == patient
    assert hand["items"]["preferred_timeframe"]["value"] == "午前"
    assert hand["items"]["preferred_timeframe"]["source"] == "referral"
    assert hand["items"]["preferred_timeframe"]["referral_date"] == "2026-06-01", "出典と時点つき"
    assert hand["items"]["source_org"]["value"] == "見本病院"
    assert "contact_condition" not in hand["items"], "確認できていない項目は作らない"


def test_handoff_only_after_start_and_never_for_declined(db):
    actor = _staff(db)
    made = _write(db, "referral.create", {"values": {"name": "合成 依頼者", "referral_date": "2026-06-01"}}, actor)["record"]
    with pytest.raises(homecare_store.Conflict, match="referral_not_started"):
        referrals.handoff(db, made["referral_id"])
    declined = _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "declined",
                                                  "on_date": "2026-06-02", "expected_version": made["version"],
                                                  "decline_reason": "other"}, actor)["record"]
    with pytest.raises(homecare_store.Conflict, match="referral_not_started"):
        referrals.handoff(db, declined["referral_id"])


def test_contradictions_surface_and_nothing_overwrites(db):
    actor = _staff(db)
    patient = _patient(db, actor, contact_note="平日の午後に電話")
    started = _started(db, actor, patient, contact_condition="午前に連絡")
    hand = referrals.handoff(db, started["referral_id"])
    clash = [one for one in hand["contradictions"] if one["field"] == "contact_condition"]
    assert clash, "患者側に別の値があれば並べる"
    assert clash[0]["referral_value"] == "午前に連絡" and clash[0]["patient_value"] == "平日の午後に電話"
    row = db.execute("SELECT contact_note FROM patients WHERE patient_id=?", (patient,)).fetchone()
    assert row["contact_note"] == "平日の午後に電話", "患者の記録は引継ぎの参照で変わらない"


def test_correction_is_the_only_rewrite_path(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    started = _started(db, actor, patient, discharge_on="2026-06-09", preferred_timeframe="午前")
    # 退院日だけ訂正 — 再入力は変更項目だけ
    edited = _write(db, "referral.update", {"id": started["referral_id"], "expected_version": started["version"],
                                            "values": {"discharge_on": "2026-06-20"}}, actor)["record"]
    assert edited["discharge_on"] == "2026-06-20"
    assert edited["preferred_timeframe"] == "午前", "訂正していない項目はそのまま"
    hand = referrals.handoff(db, started["referral_id"])
    assert hand["items"]["discharge_on"]["value"] == "2026-06-20"
