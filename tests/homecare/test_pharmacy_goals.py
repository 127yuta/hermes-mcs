"""確定計画の改変なしに本人の希望・課題・使用回を行き来する。"""
from types import SimpleNamespace

import pytest

import pharmacy_goals

from wish_testkit import GoalWorld


def test_two_goals_and_three_independent_reports(db):
    w = GoalWorld(db)
    use = w.outcome(w.proposal())
    first = w.goal(use)
    w.goal(use, goal="服用後に本人が記録する")
    w.report(first, 0, "pharmacist", "数値は改善")
    w.report(first, 1, "family", "負担は増加", respondent_name="合成家族甲")
    w.report(first, 2, "patient", "変わらない")
    with pytest.raises(ValueError, match="version_conflict"):
        w.report(first, 2, "patient", "変わらない")
    for anchor in (w.scope, {"revision": w.revision["revision_id"], "version": w.revision["version"]},
                   {"use": use["outcome_id"], "version": use["version"]}):
        pending, assessed = w.goals(**anchor)["items"]
        assert not pending["reports"]
        assert [r["respondent"] for r in assessed["reports"]] == ["pharmacist", "family", "patient"]
        assert all(r["actor"] == w.actor for r in assessed["reports"])


def test_original_plan_survives_withdrawal_and_loss_of_permission(db):
    w = GoalWorld(db)
    snapshot = db.execute("SELECT * FROM pharmacy_care_plan_revisions").fetchall()
    first = w.goal()
    second = w.goal(old=first, goal="自分で服用後に記録する")
    assert w.goals()["items"][-1]["replaced_by"] == second
    ctx = SimpleNamespace(**w._context(None))
    assert [r["goal_id"] for r in pharmacy_goals.history_for_impact(db, w.patient, ctx)] == [second]
    with pytest.raises(ValueError, match="version_conflict"):
        w.report(first, 0, "patient", "旧版には追記できない")
    w.wish(None, w.wish_id, response="withdrawn")
    assert not pharmacy_goals.history_for_impact(db, w.patient, ctx)
    rows = w.goals()["items"]
    assert all(r["unavailable"] and "goal" not in r and "wish" not in r for r in rows)
    with pytest.raises(ValueError, match="version_conflict"):
        w.goal()
    assert db.execute("SELECT * FROM pharmacy_care_plan_revisions").fetchall() == snapshot


def test_plan_accepts_only_a_direct_patient_statement_with_explicit_use(db):
    w = GoalWorld(db)
    indirect = w.wish(w.hear("本人が希望していた", name="合成家族乙", speaker="family", reported=True),
                      purposes=["plan"], sharing="internal")
    restricted = w.wish(w.hear("患者情報だけで利用"))
    for invalid in (dict(wish_id=indirect), dict(wish_id=restricted), dict(problem_version=9), dict(plan_version=8)):
        with pytest.raises(ValueError, match="version_conflict"):
            w.goal(**invalid)
    assert not w.goals()["items"]


def test_unknown_use_date_excluded_from_new_links_and_feedback(db, monkeypatch):
    w = GoalWorld(db)
    use = w.outcome(w.proposal(), precision="unknown", observed_at="")
    assert not w.goals(**w.scope, select="1")["uses"]
    with pytest.raises(ValueError, match="version_conflict"):
        w.goal(use)
    # Recreate a link written by the previous version, retaining the original undated use.
    with monkeypatch.context() as patch:
        patch.setattr(pharmacy_goals, "_dated_use", lambda row: True)
        legacy = w.goal(use)
    row, = w.goals()["items"]
    assert row["stale"] and row["use"]["observed_at"] == ""
    with pytest.raises(ValueError, match="version_conflict"):
        w.report(legacy, 0, "patient", "使用時点を特定できない")
    assert not w.goals()["items"][0]["reports"]
