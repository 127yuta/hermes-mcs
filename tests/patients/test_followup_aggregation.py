"""#2059 担当別の集約の検証。合成の行だけを使う。"""
import followup_aggregation as fa


def row(i, assignee="職員A", scope="pharmacy", **kw):
    base = {"id": f"i{i}", "assignee": assignee, "scope": scope, "deadline": 100.0,
            "reason": "合成の理由", "updated_at": 50.0, "next_action": "確認",
            "stage": "seen"}
    base.update(kw)
    return base


def test_buckets_group_by_assignee_with_counts_matching_rows():
    items = [row(1, unanswered=True), row(2, state_change=True),
             row(3, assignee=None, unanswered=True)]  # 未割当
    out = fa.aggregate(items, viewer_scope="pharmacy")
    assert out["by_assignee"]["職員A"]["count"] == 2
    assert len(out["by_assignee"]["職員A"]["rows"]) == 2  # 件数と明細の母数一致
    assert None in out["by_assignee"]  # 未割当も権限内で確認可能


def test_unknown_deadline_is_never_dropped():
    items = [row(1, deadline=None, unanswered=True)]
    out = fa.aggregate(items, viewer_scope="pharmacy")
    assert out["by_assignee"]["職員A"]["rows"][0]["deadline"] is None  # 期限不明を無視しない


def test_out_of_scope_rows_never_appear_even_in_counts():
    items = [row(1, scope="nursing", unanswered=True)]
    out = fa.aggregate(items, viewer_scope="pharmacy")
    assert out["by_assignee"] == {}  # 権限外の件数漏れ0


def test_fetch_failure_is_distinct_from_valid_zero():
    items = [row(1, fetch_failed=True)]
    out = fa.aggregate(items, viewer_scope="pharmacy")
    assert out["fetch_missing"] is True and out["by_assignee"] == {}
    empty = fa.aggregate([], viewer_scope="pharmacy")
    assert empty["fetch_missing"] is False  # 有効な0件


def test_urgent_is_not_delayed_and_click_is_not_completion():
    assert fa.urgent_not_delayed(row(1, explicit_urgent=True)) is True
    assert fa.urgent_not_delayed(row(1)) is False
    assert fa.click_is_not_completion("seen", clicked=True) == "seen"  # 段階は進まない


def test_restore_point_returns_filter_row_scroll():
    view = {"filter": "未回答", "row": "i3", "scroll": 240}
    assert fa.restore_point(view) == view
    assert fa.no_severity_inference() is True
