"""実施回の四区分、実施者と基準日、集計対象外の境界。"""
import pytest

import homecare_testkit as kit
from round_testkit import Rounds


def test_denominator_is_rounds_not_drugs_goals_or_followups(db):
    w = Rounds(db)
    assert not w.review()["total"]
    w.four()
    before = db.total_changes
    data = w.review()
    assert data["total"] == 4
    assert all(data["counts"][key] == 1 for key in ("assessed", "difficult", "closed", "pending", "overdue", "partial"))
    assert data["counts"]["after_period"] == 2
    assert w.review(as_of="2026-12-10")["counts"]["assessed"] == 0
    assert w.review(as_of="2026-12-22")["counts"]["upcoming"] == 1
    assert db.total_changes == before


def test_joint_performers_and_input_proxy_do_not_leak_other_counts(db):
    w = Rounds(db)
    other = kit.staff(db, w.actor, codes=("pharmacy.pharmacist",))["staff_id"]
    i = w.proposal()
    use = w.outcome(i)
    stale = w.materials(i)
    original = w.record(i, [use], performers=[w.actor, other])
    with pytest.raises(ValueError, match="version_conflict"):
        w.record(i, [use], supplied=stale)
    with pytest.raises(ValueError, match="version_conflict"):
        w.record(i, [use])
    assert w.review(who=other)["total"] == w.review()["total"] == 1
    changed = w.record(i, [use], old=original, effective_on="2026-12-12", performers=[other])
    assert not w.review()["total"] and w.review(as_of="2026-12-11")["total"] == 1
    with pytest.raises(ValueError, match="auth_required"):
        w.review(actor=other)
    w.record(i, [use], old=changed, effective_on="2026-12-15", performers=[other], state="cancelled")
    assert w.review(who=other)["counts"]["cancelled"] == 1
    w.allowed = set()
    assert not w.review(who=other)["counts"]["cancelled"]


def test_period_end_and_assessment_withdrawal(db):
    w = Rounds(db)
    ident = w.proposal()
    use = w.outcome(ident, observed_at="2026-11-30T23:55")
    old = w.record(ident, [use], effective_on="2026-11-30")
    event = w.evaluate(ident, use, 1, day="2026-12-01")
    span = {"from": "2026-11-01", "to": "2026-11-30"}
    assert w.review(**span, as_of="2026-11-30")["counts"]["unknown"] == 1
    assert w.review(**span, as_of="2026-12-01")["counts"]["after_period"] == 1
    closed = w.record(ident, [use], old=old, effective_on="2026-12-02", closed_on="2026-12-02", closure="transfer")
    assert w.review(**span)["counts"]["closed_after"] == 1
    w.record(ident, [use], old=closed, effective_on="2026-12-03", excluded_assessments=[event["outcome_id"]])
    assert w.review(**span)["counts"]["pending"] == 1
    assert w.review(**span, as_of="2026-12-02")["counts"]["assessed"] == 1


def test_outside_and_replaced_original(db):
    w = Rounds(db)
    for kind in ("unused", "proposal"):
        w.record(w.proposal(), [], state=kind)
    ident = w.proposal()
    w.record(ident, [w.outcome(ident, observed_at="", precision="unknown")])
    result = w.review()
    assert result["total"] == 0 and all(result["counts"][k] == 1 for k in ("undated", "unused", "proposal"))
    assert not any(k in result for k in ("ratio", "percent"))
