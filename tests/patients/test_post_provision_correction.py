"""#2086 提供後の訂正の検証。合成の提供だけを使う。"""
import post_provision_correction as pc


def test_only_recipients_who_used_the_corrected_basis():
    provisions = [
        {"recipient": "医師X", "basis_ids": ["b1", "b2"]},
        {"recipient": "ケアマネY", "basis_ids": ["b3"]},
    ]
    out = pc.affected_recipients({"basis_ids": ["b1"]}, provisions)
    assert out == ["医師X"]  # 医師だけに使った根拠なら医師だけ
    out = pc.affected_recipients({"basis_ids": ["b1", "b3"]}, provisions)
    assert out == ["ケアマネY", "医師X"]  # 共通なら両者


def test_unknown_provision_inquires_first_and_unprovided_redrafts():
    assert pc.provision_unknown_first({"provided": None}) == "inquire_first"
    assert pc.provision_unknown_first({"provided": False}) == "redraft_review"
    assert pc.provision_unknown_first({"provided": True}) == "recheck"


def test_withdrawal_shows_reason_only_within_scope():
    out = pc.withdrawal_view(True, "合成の理由", "職員A")
    assert out == {"reason": "合成の理由", "assignee": "職員A"}
    out = pc.withdrawal_view(False, "合成の理由", "職員A")
    assert out["reason"] is None  # 権限外に理由を出さない


def test_records_are_separate():
    item = {"recontact_needed": True, "answered": True}
    out = pc.separate_records(item)
    assert out["recontact_needed"] is True and out["implemented"] is False
    assert out["answered"] is True and out["unresolved"] is False


def test_unilateral_actions_are_forbidden():
    for action in ("cancel", "reprint", "resend", "forward_to_new_assignee"):
        assert pc.forbidden_action_allowed(action, False) is False  # 勝手な操作0
        assert pc.forbidden_action_allowed(action, True) is True   # 明示指示なら可
