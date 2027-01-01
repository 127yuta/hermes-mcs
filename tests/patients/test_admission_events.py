"""#2060 入退院の出来事と影響の検証。合成の出来事だけを使う。"""
import admission_events as ae


def test_mention_schedule_actual_are_separate_stages():
    assert ae.classify({"kind": "admission"}) == "mentioned"  # 日付なしの言及
    assert ae.classify({"kind": "admission", "scheduled_at": 100.0}) == "scheduled"
    assert ae.classify({"kind": "admission", "scheduled_at": 100.0, "actual_at": 110.0}) == "actual"
    assert ae.classify({"kind": "bogus"}) is None


def test_unconfirmed_stages_are_impact_preview_only():
    out = ae.impact_preview([{"kind": "admission", "scheduled_at": 1.0}, {"kind": "discharge"}])
    assert len(out) == 2 and all(x["preview_only"] for x in out)
    # 試算だけで休薬や取消は起きない


def test_post_confirmation_actions_only_for_actual_events():
    assert ae.post_confirmation_actions({"kind": "admission", "scheduled_at": 1.0}) == []
    actions = ae.post_confirmation_actions({"kind": "admission", "actual_at": 1.0})
    assert "suspension_period" in actions and "residual_recheck" in actions
    discharge = ae.post_confirmation_actions({"kind": "discharge", "actual_at": 1.0})
    assert "discharge_prescription_reconcile" in discharge


def test_no_blanket_suspension_and_death_stays_review_only():
    assert ae.blanket_suspension() is False
    assert ae.death_is_review_only({"kind": "death"}) is True
    assert ae.death_is_review_only({"kind": "admission"}) is False


def test_retraction_never_revives_old_versions():
    assert ae.revive_on_retraction({"kind": "admission"}) == []  # 自動復活0


def test_unrelated_plans_are_kept():
    plans = [{"id": "p1"}, {"id": "p2"}, {"id": "p3"}]
    out = ae.unchanged_plans_survive(plans, {"kind": "admission", "affected_plan_ids": ["p2"]})
    assert [p["id"] for p in out] == ["p1", "p3"]  # 無関係な予定は維持


def test_corrections_require_source_link():
    assert ae.correction_link({"source_id": "s1", "source_version": "v1"}) == ("s1", "v1")
    assert ae.correction_link({"source_id": "s1"}) is None  # 版のない訂正は受理しない
