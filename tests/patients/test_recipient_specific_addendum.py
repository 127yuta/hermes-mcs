"""#2091 宛先限定の追記の検証。合成の宛先だけを使う。"""
import recipient_specific_addendum as ra


def test_addendum_opens_only_from_a_selected_recipient_row():
    assert ra.addendum_entry({}, selected=True)["available"] is True
    assert ra.addendum_entry({}, selected=True)["optional"] is True  # 任意
    out = ra.addendum_entry({}, selected=False)
    assert out["available"] is False and out["extra_operations"] == 0  # 共通文だけは追加操作0


def test_recipients_bind_by_full_identity_not_the_word_physician():
    row = {"relation": "主治医", "organization": "院X", "contact": "c1", "purpose": "report"}
    assert ra.recipient_identity(row) is not None
    assert ra.recipient_identity({"relation": "医師"}) is None  # 文字だけでは結ばない
    assert ra.recipient_identity({**row, "contact": None}) is None


def test_binding_requires_versions():
    doc = {"patient_id": 1, "visit_id": "v1", "record_version": "r1", "basis_version": "b1"}
    assert ra.version_binding(doc) is not None
    assert ra.version_binding({**doc, "basis_version": None}) is None  # 版なし0


def test_limited_facts_never_enter_common_and_no_auto_move():
    assert ra.limited_facts_never_in_common({"recipient_limited": True, "in_common": True}) is True
    assert ra.limited_facts_never_in_common({"recipient_limited": True, "in_common": False}) is False
    assert ra.auto_move_on_unselect() is False
    assert ra.pharmacist_signature_by_ai() is False


def test_no_overwrite_of_existing_or_transferring_and_retry_only_failed():
    assert ra.overwrite_allowed({"exists": True}) is False
    assert ra.overwrite_allowed({"correcting": True}) is False
    assert ra.overwrite_allowed({"transferring": True}) is False
    assert ra.overwrite_allowed({}) is True
    out = ra.retry_only_failed([{"recipient": "医師X", "succeeded": True},
                                {"recipient": "ケアマネY", "succeeded": False}], "b2")
    assert out["keep"] == ["医師X"] and out["retry"] == [{"recipient": "ケアマネY", "basis": "b2"}]
    assert ra.stages_are_independent() == ["create", "review_full", "confirm", "output", "provide", "recontact"]
