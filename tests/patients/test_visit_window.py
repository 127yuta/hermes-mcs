"""#2061 訪問可能期間の再計算の検証。合成の日付だけを使う。"""
import visit_window as vw

D = 10 * vw.SECONDS_PER_DAY


def test_window_uses_target_d3_and_limit_d2():
    out = vw.window(D, earliest=None)
    assert out["target"] == D - 3 * vw.SECONDS_PER_DAY
    assert out["limit"] == D - 2 * vw.SECONDS_PER_DAY
    assert vw.window(None, earliest=None) is None  # 未確認の終了日は期間を出さない


def test_non_working_days_back_off_to_prior_visitable_day():
    holiday = D - 3 * vw.SECONDS_PER_DAY
    out = vw.window(D, earliest=None, non_working=(holiday,))
    assert out["target"] == holiday - vw.SECONDS_PER_DAY  # 直前の訪問可能日へ


def test_actual_vs_forecast_difference_is_confirmation_pending():
    assert vw.receipt_uncertainty(1.0, 2.0) == "uncertain"
    assert vw.receipt_uncertainty(1.0, 1.0) == "settled"
    assert vw.receipt_uncertainty(None, 2.0) == "uncertain"


def test_only_unconfirmed_plans_recompute_and_confirmed_show_diff_only():
    plans = [{"id": "p1", "input_id": "x", "confirmed": False},
             {"id": "p2", "input_id": "x", "confirmed": True},
             {"id": "p3", "input_id": "y", "confirmed": False}]
    out = vw.recompute(["x"], plans)
    assert out["recompute"] == ["p1"]  # 影響する未確定だけ
    assert out["confirmed"] == [{"id": "p2", "diff_only": True, "reason": "input_changed"}]


def test_known_and_unknown_end_dates_coexist():
    out = vw.coexist_known_and_unknown([{"end_date": 1.0}, {"end_date": None}])
    assert len(out["known"]) == 1 and len(out["unknown"]) == 1
    assert vw.expected_is_not_end() is True
