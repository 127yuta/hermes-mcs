"""#1194 手書き返信の投稿の規則（完全合成）。"""
import pytest

import homecare_reply_post as rp


def test_visibility_requires_all_permits():
    assert rp.posting_visible(admin_enabled=True, individual_permit=True) is True
    assert rp.posting_visible(admin_enabled=True, individual_permit=False) is False
    assert rp.posting_visible(admin_enabled=False, individual_permit=True) is False
    assert rp.posting_visible(admin_enabled=True, individual_permit=True,
                              feature_switch=False) is False  # 既定は無効
    assert rp.stamps_permit_is_not_enough(stamps_permit=True, post_permit=False) is False


def test_machine_text_cannot_be_approved():
    with pytest.raises(ValueError):
        rp.approval_of(body={"text": "案", "machine_generated": True}, room_ref="r1",
                       parent_post="p1", body_version=1, parent_version=2)
    ok = rp.approval_of(body={"text": "承知しました"}, room_ref="r1",
                        parent_post="p1", body_version=1, parent_version=2)
    assert ok["hash"]


def _approval():
    return rp.approval_of(body={"text": "承知しました"}, room_ref="r1",
                          parent_post="p1", body_version=1, parent_version=2)


def test_approval_invalid_after_edits():
    a = _approval()
    assert rp.still_valid(a, body_version=2, parent_version=2, room_ref="r1")["valid"] is False
    assert rp.still_valid(a, body_version=1, parent_version=3, room_ref="r1")["valid"] is False
    assert rp.still_valid(a, body_version=1, parent_version=2, room_ref="r2")["valid"] is False
    assert rp.still_valid(a, body_version=1, parent_version=2, room_ref="r1")["valid"] is True


def test_unlinked_or_archived_room_never_sent():
    a = _approval()
    out = rp.still_valid(a, body_version=1, parent_version=2, room_ref="r1", room_linked=False)
    assert out["valid"] is False and out["reason"] == "room_unavailable"
    out = rp.still_valid(a, body_version=1, parent_version=2, room_ref="r1", room_archived=True)
    assert out["valid"] is False


def test_double_submit_one_post():
    dup = rp.dedupe_receipt({"approval_hash": "h1", "receipt_id": "r1"},
                            {"approval_hash": "h1", "receipt_id": "r2"})
    assert dup["duplicate"] is True and dup["use"] == "r1"
    assert rp.dedupe_receipt({"approval_hash": "h1", "receipt_id": "r1"},
                             {"approval_hash": "h9", "receipt_id": "r2"})["duplicate"] is False


def test_unknown_outcome_no_auto_resend():
    out = rp.unknown_outcome()
    assert out["auto_resend"] is False and "確かめ" in out["message"]


def test_no_auto_transfer_from_internal_or_ai():
    for source in ("internal_memo", "ai_suggestion", "reference_draft"):
        assert rp.transfer_guard(source)["allowed"] is False
    assert rp.transfer_guard("human_typed")["allowed"] is True
    assert rp.scope_label(internal=True) == rp.SCOPE_INTERNAL
    assert rp.scope_label(internal=False) == rp.SCOPE_EXTERNAL
