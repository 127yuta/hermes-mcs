"""介入の適用日と追跡終了日を評価日時から区別する。"""
import pytest

from round_testkit import Rounds


def test_backdated_split_cannot_reuse_a_use_before_it_is_released(db):
    w = Rounds(db)
    ident = w.proposal()
    a = w.outcome(ident)
    b = w.outcome(ident, 1, observed_at="2026-12-10T11:00")
    both = w.record(ident, [a, b])
    w.evaluate(ident, a, 2)
    w.record(ident, [b], old=both, effective_on="2026-12-14")
    for day in ("2026-12-10", "2026-12-13"):
        with pytest.raises(ValueError, match="version_conflict"):
            w.record(ident, [a], effective_on=day)
    w.record(ident, [a], effective_on="2026-12-14")
    old = w.review(as_of="2026-12-12")
    assert old["total"] == old["counts"]["assessed"] == 1
    split = w.review(as_of="2026-12-14")
    assert split["total"] == 2 and split["counts"]["assessed"] == split["counts"]["pending"] == 1


def test_existing_duplicate_not_counted_twice_or_returned_by_detail(db):
    w = Rounds(db)
    ident = w.proposal()
    use = w.outcome(ident)
    original = w.record(ident, [use])
    w.evaluate(ident, use, 1)
    # Reproduce an earlier writer that accepted a second claim. The log stays append-only.
    fields = [k for k in original if k != "round_id"]
    columns = ",".join(fields)
    second = db.execute(f"INSERT INTO pharmacy_intervention_rounds({columns}) SELECT {columns} "
                        "FROM pharmacy_intervention_rounds WHERE round_id=?", (original["round_id"],)).lastrowid
    data = w.review()
    assert data["total"] == data["counts"]["assessed"] == data["counts"]["stale"] == 1
    with pytest.raises(ValueError, match="version_conflict"):
        w.review(revision=data["revision"], patient=w.patient, detail=second)


def test_closure_requires_an_assessment_by_the_end_of_that_day(db):
    w = Rounds(db)
    ident = w.proposal()
    use = w.outcome(ident)
    w.record(ident, [use], effective_on="2026-12-11", closed_on="2026-12-11", closure="hospital")
    w.evaluate(ident, use, 1, day="2026-12-12")
    assert w.review(as_of="2026-12-11")["counts"]["closed"] == 1
    counts = w.review(as_of="2026-12-12")["counts"]
    assert counts["assessed"] == 1 and counts["closed_after"] == 0
    w.evaluate(ident, use, 2, day="2026-12-11", result="uncertain")
    assert w.review(as_of="2026-12-11")["counts"]["closed_after"] == 1
    assert w.review(as_of="2026-12-12")["counts"]["closed_after"] == 1
