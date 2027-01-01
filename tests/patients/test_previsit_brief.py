"""#2064 訪問前のまとめの検証。合成の項目だけを使う。"""
import previsit_brief as pb

DAY = 86400


def item(i, at, **kw):
    base = {"id": f"i{i}", "at": at, "section": "changes"}
    base.update(kw)
    return base


def test_periods_are_separate_and_out_of_period_unresolved_kept():
    items = [item(1, 9.5 * DAY), item(2, 8.0 * DAY), item(3, 1.0 * DAY, unresolved=True)]
    out = pb.brief(items, guidance_at=9.0 * DAY, visit_at=10.0 * DAY)
    assert [x["id"] for x in out["since_last_guidance"]] == ["i1"]
    assert [x["id"] for x in out["recent_7days"]] == ["i2"]  # 直近7日
    assert [x["id"] for x in out["out_of_period"]] == ["i3"]  # 期間外の未解決も落とさない


def test_delivery_only_visits_do_not_erase_guidance_inquiries():
    inquiries = [{"id": "q1"}]
    out = pb.delivery_only_visit_keeps_guidance_inquiries("delivery_only", inquiries)
    assert out == inquiries  # 配薬だけの訪問でも相談は残る


def test_assignee_and_proxy_scopes_differ():
    proxy = pb.scope_for_role("proxy")
    mine = pb.scope_for_role("assignee")
    assert proxy["include_handoff_notes"] is True and mine["include_handoff_notes"] is False
    assert pb.scope_for_role("stranger") is None  # 無関係な役割は開けない


def test_participant_changes_stay_confirmation_candidates():
    assert pb.participant_change_is_confirmation_candidate() is True
    assert pb.keep_guidance_and_visit_separate() is True
