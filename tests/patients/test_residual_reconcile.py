"""#2058 実測残薬と理論残薬の照合の検証。合成の数量だけを使う。"""
import residual_reconcile as rr


def row(drug="薬A", measured=10, theoretical=14, confirmed=True, rnd="r1", **kw):
    base = {"prescriber": "院X", "drug": drug, "spec": "5mg", "unit": "錠",
            "usage_time": "朝", "storage": "室内", "measurement_round": rnd,
            "measured": measured, "theoretical": theoretical, "confirmed": confirmed,
            "allocated": 2, "collected": 3}
    base.update(kw)
    return base


def test_gap_is_measured_minus_theoretical_with_axes_separate():
    out = rr.reconcile([row()])
    assert out[0]["gap"] == -4
    assert out[0]["allocated"] == 2 and out[0]["collected"] == 3  # 充当・回収は別軸


def test_incomplete_rows_are_incomparable_not_zero():
    missing = row()
    del missing["storage"]
    assert rr.normalize_row(missing) is None
    noqty = row(measured=None)
    assert rr.reconcile([missing, noqty]) == []  # 未取得を0にしない


def test_explanations_are_candidates_with_basis_only():
    out = rr.explanation_candidates(row(), {"missed_dose": "合成の根拠", "interruption": ""})
    assert [c["candidate"] for c in out] == ["missed_dose"]  # 根拠のない候補は出さない
    assert out[0]["basis"] == "合成の根拠"
    assert rr.explanation_candidates(row(), {}) == []


def test_review_options_stay_candidates():
    cands = rr.review_candidates()
    assert "unit_packaging" in cands and "supporter" in cands
    assert rr.no_auto_support_selection() is True


def test_supply_calculation_receives_confirmed_measured_only_once():
    rows = [row(), row(), row(drug="薬B", confirmed=False)]
    out = rr.supply_input(rows)
    assert len(out) == 1  # 同じ行の重複0・未確認は渡さない
    assert out[0]["quantity"] == 10  # 調整済みの再加算なし、実測そのもの
    theory_only = row(measured=None, theoretical=14)
    assert rr.supply_input([theory_only]) == []  # 理論値は渡さない
