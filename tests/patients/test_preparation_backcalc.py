"""#2062 準備期限の逆算の検証。合成の時刻だけを使う。"""
import preparation_backcalc as pb


def test_backcalculation_subtracts_durations_in_order():
    out = pb.backcalculate(1000.0, {"dispensing": 100.0, "audit": 50.0})
    assert out["dispensing"] == 900.0 and out["audit"] == 850.0
    assert pb.backcalculate(None, {}) is None


def test_unknown_duration_produces_no_deadline_not_a_guess():
    out = pb.backcalculate(1000.0, {"ordering": None})
    assert out["ordering"] is None  # 不明は既知にしない


def test_late_steps_are_separate_and_unknown_is_not_late():
    deadlines = {"ordering": 50.0, "dispensing": 500.0, "audit": None}
    out = pb.feasibility(deadlines, now=100.0)
    assert out["late"] == ["ordering"]  # 期限切れだけ
    assert "audit" in out["ok"]  # 不明を間に合わないと断定しない


def test_unlinked_ordering_is_unknown_not_out_of_stock():
    assert pb.stock_unknown_is_not_out_of_stock(False) == "unknown"
    assert pb.stock_unknown_is_not_out_of_stock(True) == "linked"


def test_replacement_returns_to_existing_pipeline_with_audit_flag():
    out = pb.prescription_replacement({"id": "i1", "audited": True})
    assert out["return_to"] == "existing_pipeline" and out["audit_needed"] is True
    assert pb.prescription_replacement({"id": "i1", "audited": False})["audit_needed"] is False


def test_shortage_reasons_are_readable_and_unconfirmed_listed():
    assert pb.preparation_shortage_readable({"ordering": None, "audit": 1.0}) == ["ordering"]
    rows = [{"condition": "在庫", "confirmed": False}, {"condition": "納期", "confirmed": True}]
    assert pb.unconfirmed_conditions(rows) == ["在庫"]  # 未確認だけ
