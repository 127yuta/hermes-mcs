"""#2075 介入実績の確認の検証。合成のイベントだけを使う。"""
import intervention_outcomes as io


def ev(stage, period="2027-01", outcome="adopted"):
    return {"stage": stage, "period": period, "outcome": outcome}


def test_stages_have_separate_denominators_with_pending_and_unknown_split():
    events = [ev("proposal"), ev("proposal", outcome="pending"), ev("proposal", outcome=None)]
    out = io.stage_counts(events, "proposal", "2027-01")
    assert out["denominator"] == 3 and out["numerator"] == 1
    assert out["excluded"] == 1 and out["unknown"] == 1  # 保留と結果未取得を分離


def test_reflection_and_implementation_rates_are_separate():
    events = [ev("proposal"), ev("proposal"), ev("reflection"), ev("implementation")]
    out = io.rates(events, "2027-01")
    assert out["reflection_rate"] == (1, 2)  # 反映/提案
    assert out["implementation_rate"] == (1, 1)  # 実施/反映。混同しない


def test_counts_are_never_confused():
    assert io.proposal_count_is_not_implementation() is True
    assert io.summary_count_is_not_intervention() is True


def test_small_numbers_are_protected():
    assert io.small_numbers_protected(3) is True
    assert io.small_numbers_protected(10) is False


def test_research_use_is_never_auto_permitted():
    assert io.research_use_auto_permitted() is False
