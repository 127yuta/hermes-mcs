"""#2088 比較済み処方の結合の検証。合成の受取・処方だけを使う。"""
import prescription_link_offer as pl


def receipt(**kw):
    base = {"receipt_id": "r1", "version": "v1", "patient_id": 1,
            "original_identity": "orig-1", "division": "main"}
    base.update(kw)
    return base


def rx(**kw):
    base = {"prescription_id": "p1", "version": "v1", "patient_id": 1,
            "dispensed_date": "2027-01-01", "prescriber": "院X"}
    base.update(kw)
    return base


def test_offer_only_from_receipt_comparison():
    assert pl.offer_available("receipt_comparison") is True
    assert pl.offer_available("history") is False  # 履歴の再選択からは出さない
    assert pl.offer_available("receipt_list") is False
    assert pl.auto_select({"date_match": True, "name_match": True}) is None  # 自動選択0


def test_confirm_payload_carries_both_versions():
    out = pl.confirm_payload(receipt(), rx())
    assert out["receipt_version"] == "v1" and out["prescription_version"] == "v1"
    assert out["patient_id"] == 1 and out["original_identity"] == "orig-1"


def test_save_writes_only_when_both_versions_match():
    r, p = receipt(), rx()
    ok = pl.save_reverify(r, p, receipt_version_now="v1", prescription_version_now="v1")
    assert ok["write"] is True
    bad = pl.save_reverify(r, p, receipt_version_now="v2", prescription_version_now="v1")
    assert bad["write"] is False and bad["reason"] == "receipt_version_changed"  # 版不一致の書込0
    prior = pl.save_reverify(r, p, receipt_version_now="v1", prescription_version_now="v1",
                             prior_link_exists=True)
    assert prior["reason"] == "prior_link"  # 先行登録は差分へ、新規処方に切り替えない
    wrong = pl.save_reverify(receipt(patient_id=2), p, receipt_version_now="v1",
                             prescription_version_now="v1")
    assert wrong["reason"] == "wrong_patient"  # 誤紐付け0
    assert pl.save_reverify(receipt(cancelled=True), p, receipt_version_now="v1",
                            prescription_version_now="v1")["reason"] == "cancelled"


def test_unsaved_input_never_discarded_and_no_rebind_after_loss():
    assert pl.discard_unsaved_input() is False
    linked = pl.after_response_loss(receipt(linked_prescription_id="p1"))
    assert linked["action"] == "already_linked" and linked["rebind"] is False
    unlinked = pl.after_response_loss(receipt())
    assert unlinked["rebind"] is False  # 取り込まれた別処方に結び直さない


def test_duplicate_receipts_are_guarded():
    assert pl.duplicate_receipt_guard({"receipt_id": "r1"}) is True  # 二重受付0
    assert pl.duplicate_receipt_guard(None) is False
