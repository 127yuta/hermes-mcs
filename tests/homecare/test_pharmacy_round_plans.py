"""介入回の確認予定を使用行の記録と区別して一度だけ表示する。"""
import pharmacy_outcomes
from round_testkit import Rounds


def test_round_plan_reaches_previsit_and_worklist_once_without_editing_uses(db):
    w = Rounds(db)
    ident = w.proposal()
    a = w.outcome(ident)
    b = w.outcome(ident, 1, observed_at="2026-12-10T11:00")
    original = w.record(ident, [a, b], review_on="2026-12-11")
    before = db.total_changes
    assert w.review(as_of="2026-12-12")["counts"]["overdue"] == 1
    proposal, = w.read("outcomes", planned="previsit", filter="pending")["items"]
    assert proposal["inquiry_id"] == ident
    assert [(event["review_on"], event["round_review_on"]) for event in proposal["history"]] == [("", "2026-12-11")] * 2
    assert not w.read("outcomes", filter="undated")["count"]
    due, = w.read("change-worklist", actor=w.actor, date="2026-12-12")["items"]
    assert (due["kind"], due["id"], due["due"]) == ("assessment", a["outcome_id"], "2026-12-11")
    assert not pharmacy_outcomes.pending_reviews(db, set())
    assert db.total_changes == before
    changed = w.record(ident, [a, b], old=original, effective_on="2026-12-12", review_on="2026-12-15")
    assert [r["review_on"] for r in pharmacy_outcomes.pending_reviews(db, {w.patient})] == ["2026-12-15"]
    assessed = w.evaluate(ident, b, 2, day="2026-12-13")
    assert not w.read("outcomes", planned="previsit")["count"]
    assert not pharmacy_outcomes.pending_reviews(db, {w.patient})
    reopened = w.record(ident, [a, b], old=changed, effective_on="2026-12-14", review_on="2026-12-16",
                        excluded_assessments=[assessed["outcome_id"]])
    assert [r["review_on"] for r in pharmacy_outcomes.pending_reviews(db, {w.patient})] == ["2026-12-16"]
    w.record(ident, [a, b], old=reopened, effective_on="2026-12-15", review_on="2026-12-16",
             closed_on="2026-12-15", closure="finished", excluded_assessments=[assessed["outcome_id"]])
    assert not pharmacy_outcomes.pending_reviews(db, {w.patient})
    assert not w.read("outcomes", planned="previsit")["items"]


def test_one_due_item_preserves_the_use_date_and_the_round_date(db):
    w = Rounds(db)
    ident = w.proposal()
    use = w.outcome(ident, review_on="2026-12-16")
    row = w.record(ident, [use], review_on="2026-12-11")
    event, = w.read("outcomes", planned="previsit")["items"][0]["history"]
    assert (event["review_on"], event["round_review_on"]) == ("2026-12-16", "2026-12-11")
    assert [r["review_on"] for r in pharmacy_outcomes.pending_reviews(db, {w.patient})] == ["2026-12-11"]
    w.record(ident, [use], old=row, state="cancelled")
    assert [r["review_on"] for r in pharmacy_outcomes.pending_reviews(db, {w.patient})] == ["2026-12-16"]


def test_round_exclusion_keeps_improvement_on_the_use_and_reopens_only_the_round(db):
    w = Rounds(db)
    ident = w.proposal()
    use = w.outcome(ident)
    original = w.record(ident, [use], review_on="2026-12-11")
    assessment = w.evaluate(ident, use, 1)
    assert not w.read("outcomes", filter="pending")["items"]
    changed = w.record(ident, [use], old=original, effective_on="2026-12-11", review_on="2026-12-12",
                       excluded_assessments=[assessment["outcome_id"]])
    before = db.total_changes
    for options in ({}, {"planned": "previsit"}):
        proposal, = w.read("outcomes", filter="pending", **options)["items"]
        taken, observation = proposal["history"]
        assert (taken["review_on"], taken["round_review_on"]) == ("", "2026-12-12")
        assert (observation["use_id"], observation["result"]) == (use["outcome_id"], "better")
        assert not observation.get("round_review_on")
    reminder, = pharmacy_outcomes.pending_reviews(db, {w.patient})
    assert (reminder["outcome_id"], reminder["review_on"]) == (use["outcome_id"], "2026-12-12")
    assert db.total_changes == before
    w.record(ident, [use], old=changed, effective_on="2026-12-12", review_on="2026-12-12", excluded_assessments=[])
    assert not w.read("outcomes", filter="pending")["items"]
