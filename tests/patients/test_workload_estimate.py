"""#2074 負荷の見積もりの検証。合成の作業だけを使う。"""
import workload_estimate as we


def item(i, kind="visit", day="d1", **kw):
    base = {"id": f"w{i}", "kind": kind, "day": day, "estimable": True}
    base.update(kw)
    return base


def test_states_are_separate_and_done_is_not_remaining():
    assert we.state_of(item(1, done=True)) == "done"
    assert we.state_of(item(2, estimable=False, assignee="a")) == "unestimable"
    assert we.state_of(item(3)) == "unassigned"
    assert we.state_of(item(4, assignee="a", confirmed=True)) == "confirmed"
    assert we.state_of(item(5, assignee="a")) == "candidate"


def test_daily_counts_fixed_at_prediction_time():
    items = [item(1, assignee="a", confirmed=True), item(2, kind="travel"),
             item(3, done=True), item(4, day="d2")]
    out = we.daily_estimate(items, "d1", fixed_at=100.0)
    assert out["counts"][("visit", "confirmed")] == 1
    assert out["counts"][("travel", "unassigned")] == 1
    assert ("visit", "done") not in out["counts"]  # 完了は残量に入れない
    assert out["fixed_at"] == 100.0  # 予測時点を固定


def test_actual_diff_is_per_work_kind():
    est = {("visit", "confirmed"): 3, ("travel", "candidate"): 2}
    out = we.actual_diff(est, {"visit": 2})
    assert out["visit"]["diff"] == -1 and out["travel"]["diff"] == -2


def test_pre_approval_is_counts_only_and_no_plan_changes():
    assert we.pre_approval_view()["counts_only"] is True
    assert we.workload_not_statutory_count() is True
    assert we.unapproved_estimate_never_changes_plans() is True
    assert we.duplicate_counting(["x"], "x") is True  # 重複集計の検出
