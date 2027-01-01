"""#2063 週間提案の制約の検証。合成の予定だけを使う。"""
import weekly_proposal_constraints as wc


def test_required_constraints_block_with_reasons():
    visits = [{"id": "v1"}, {"id": "v2"}]
    constraints = {"v2": {"qualification": False, "deadline": True}}
    out = wc.evaluate_required(visits, constraints)
    assert [v["id"] for v in out["viable"]] == ["v1"]
    assert out["blocked"] == [{"id": "v2", "reasons": ["qualification"]}]


def test_candidate_order_is_preserved():
    candidates = [{"id": "c"}, {"id": "a"}, {"id": "b"}]
    out = wc.preserve_order(candidates, ["a", "b", "c"])
    assert [c["id"] for c in out] == ["a", "b", "c"]


def test_emergency_and_new_consultation_are_separate():
    assert wc.insertion_kind({"emergency": True}) == "emergency"
    assert wc.insertion_kind({}) == "new_consultation"


def test_only_affected_unimplemented_plans_replan():
    plans = [{"id": "p1", "implemented": True}, {"id": "p2"}, {"id": "p3"}]
    out = wc.repropose_after_disruption(plans, {"affected_plan_ids": ["p2", "p1"],
                                                "unplaced_reasons": {"p2": "移動不可"},
                                                "recontact": ["p2"]})
    assert out["replan"] == ["p2"]  # 影響する未実施分のみ
    assert "p1" in out["untouched"] and "p3" in out["untouched"]  # 残りの予定だけ
    assert out["recontact"] == ["p2"]


def test_only_confirmed_constraints_are_passed():
    state = {"reevaluation_deadline": 100.0, "absence": {"confirmed": False, "start": 1, "end": 2},
             "wish_confirmed": True, "wish": "午前", "clinical_text": "本文"}
    out = wc.constraints_input(state)
    assert "reevaluation_deadline" in out and "wish" in out
    assert "absence" not in out  # 未確認の不在は渡さない
    assert "clinical_text" not in out  # 臨床本文は渡さない
    assert wc.no_clinical_text_in_routing() is True


def test_pre_commit_reverification():
    assert wc.pre_commit_reverify("v1", "v1", True)["ok"] is True
    assert wc.pre_commit_reverify("v2", "v1", True)["reason"] == "version_changed"
    assert wc.pre_commit_reverify("v1", "v1", False)["reason"] == "scope_lost"
