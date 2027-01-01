"""依頼の記録と月ごとの数字（#669）— 完全合成、一時台帳。"""
import pytest

import homecare_api
import homecare_catalog
import homecare_records as records
import homecare_referrals as referrals
import homecare_store
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _write(db, op, body, actor):
    return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=None, mcs_patients=list)


def _staff(db, name="合成 薬剤師"):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                          registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 花子", **extra):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000", **extra}, actor=actor,
                          registry=REGISTRY)["patient_id"]


def test_inquiry_course_consultation_to_start(db):
    actor = _staff(db)
    made = _write(db, "referral.create", {"values": {"name": "合成 依頼者", "source_org": "見本病院",
                                                     "referral_date": "2026-06-01"}}, actor)["record"]
    assert made["stage"] == "consultation"
    assert db.execute("SELECT count(*) FROM patients").fetchone()[0] == 0, "相談中は患者を作らない"
    moved = _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "preparation",
                                               "on_date": "2026-06-03", "expected_version": made["version"]}, actor)["record"]
    assert moved["stage"] == "preparation"
    patient = _patient(db, actor, name="合成 依頼者")
    started = _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "started",
                                                 "on_date": "2026-06-10", "expected_version": moved["version"],
                                                 "patient_id": patient}, actor)["record"]
    assert started["stage"] == "started" and started["patient_id"] == patient
    course = referrals.history(db, made["referral_id"])
    assert [row["stage"] for row in course] == ["consultation", "preparation", "started"]
    assert [row["on_date"] for row in course] == ["2026-06-01", "2026-06-03", "2026-06-10"]


def test_stages_are_final_and_never_reopen(db):
    actor = _staff(db)
    made = _write(db, "referral.create", {"values": {"name": "合成 一郎", "referral_date": "2026-06-01"}}, actor)["record"]
    declined = _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "declined",
                                                  "on_date": "2026-06-02", "expected_version": made["version"],
                                                  "decline_reason": "capacity"}, actor)["record"]
    assert declined["stage"] == "declined"
    with pytest.raises(homecare_store.Conflict, match="referral_stage_final"):
        _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "preparation",
                                           "on_date": "2026-06-05", "expected_version": declined["version"]}, actor)
    # 再依頼は別の回（新しい行）— 元の見送りは残る
    again = _write(db, "referral.create", {"values": {"name": "合成 一郎", "referral_date": "2026-07-01"}}, actor)["record"]
    assert again["referral_id"] != made["referral_id"]
    matches = referrals.match_declined(db, "合成 一郎")
    assert [row["referral_id"] for row in matches] == [made["referral_id"]], "照合の候補は見送りだけ"


def test_start_needs_explicit_patient_and_never_rebinds(db):
    actor = _staff(db)
    made = _write(db, "referral.create", {"values": {"name": "合成 二郎", "referral_date": "2026-06-01"}}, actor)["record"]
    with pytest.raises(records.InvalidFields):
        _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "started",
                                           "on_date": "2026-06-10", "expected_version": made["version"]}, actor)
    patient = _patient(db, actor, name="合成 二郎")
    started = _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "started",
                                                 "on_date": "2026-06-10", "expected_version": made["version"],
                                                 "patient_id": patient}, actor)["record"]
    other = _patient(db, actor, name="合成 二郎")
    with pytest.raises(homecare_store.Conflict, match="referral_stage_final"):
        _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "started",
                                           "on_date": "2026-06-11", "expected_version": started["version"],
                                           "patient_id": other}, actor)
    assert db.execute("SELECT patient_id FROM referrals WHERE referral_id=?", (made["referral_id"],)).fetchone()[0] == patient


def test_declined_never_enters_patient_counts(db):
    actor = _staff(db)
    made = _write(db, "referral.create", {"values": {"name": "合成 見送り", "referral_date": "2026-06-01"}}, actor)["record"]
    _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "declined",
                                       "on_date": "2026-06-02", "expected_version": made["version"],
                                       "decline_reason": "out_of_scope"}, actor)
    stats = referrals.monthly(db, "2026-06", "2026-06")
    month = stats["months"][0]
    assert month["new_patients"] == 0 and month["active_patients"] == 0, "見送りは患者の数に入らない"
    assert month["referrals_received"] == 1, "依頼の件数には数える"


def test_monthly_numbers_from_current_ledger(db):
    actor = _staff(db)
    started = _patient(db, actor, name="合成 既存", care_started_on="2026-06-05")
    _patient(db, actor, name="合成 終了", care_started_on="2026-05-01", care_ended_on="2026-06-20")
    visits.create(db, REGISTRY, {"patient_id": started, "staff_id": actor, "kind": "pharmacy.home_visit",
                                 "visit_date": "2026-06-15", "start_time": "10:00", "status": "done"}, actor=actor)
    made = _write(db, "referral.create", {"values": {"name": "合成 次期", "source_org": "見本医院",
                                                     "referral_date": "2026-06-01"}}, actor)["record"]
    _write(db, "referral.transition", {"id": made["referral_id"], "to_stage": "started",
                                       "on_date": "2026-06-11", "expected_version": made["version"],
                                       "patient_id": started}, actor)
    stats = referrals.monthly(db, "2026-06", "2026-06")
    month = stats["months"][0]
    assert month["new_patients"] == 1, "6月開始は1人"
    assert month["ended_patients"] == 1
    assert month["active_patients"] == 2, "月末に活動中は既存と終了の2人（終了日は20日）"
    assert month["visits_done"] == 1 and month["visits_home"] == 1 and month["visits_facility"] == 0
    assert month["referrals_by_source"] == {"見本医院": 1}
    assert month["started"] == 1 and month["days_to_start"]["median"] == 10, "依頼から開始まで10日"
    assert stats["basis"] == "台帳の今の記録から数えた数"
    assert stats["missing_source"] == 1, "依頼に結ばれない既存患者は未入力として別に数える"


def test_update_edits_mutable_fields_only(db):
    actor = _staff(db)
    made = _write(db, "referral.create", {"values": {"name": "合成 三郎", "referral_date": "2026-06-01"}}, actor)["record"]
    edited = _write(db, "referral.update", {"id": made["referral_id"], "expected_version": made["version"],
                                            "values": {"source_org": "見本クリニック", "note": "合成のメモ"}}, actor)["record"]
    assert edited["source_org"] == "見本クリニック" and edited["note"] == "合成のメモ"
    with pytest.raises(records.InvalidFields):
        _write(db, "referral.update", {"id": made["referral_id"], "expected_version": edited["version"],
                                       "values": {"stage": "started"}}, actor)
