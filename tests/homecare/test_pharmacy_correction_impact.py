"""#437 訂正の影響の決め方（完全合成）。"""
import pharmacy_correction_impact as ci

DONE_ALL = {s: "done" for s in ci.STEP_ORDER}


def test_correction_after_done_reconfirms_only_affected():
    out = ci.impact(DONE_ALL, ["lines_changed"])
    assert out["reconfirm"] == list(ci.STEP_ORDER)  # 行の変化は全工程に及ぶ
    out = ci.impact(DONE_ALL, ["packaging_changed"])
    assert "input" in out["untouched"] and "input" not in out["reconfirm"]
    assert out["resume_at"] == "packaging"  # 影響するいちばん早い工程へ戻る


def test_pending_steps_are_not_invalidated():
    states = {"input": "done", "packaging": "in_progress", "audit": "pending",
              "stapling": "pending", "set": "pending"}
    out = ci.impact(states, ["lines_changed"])
    assert out["invalidated"] == ["input"]  # 終えた工程だけ無効化
    assert "audit" not in out["invalidated"]


def test_patient_meta_only_does_not_touch_steps():
    out = ci.impact(DONE_ALL, ["patient_meta_only"])
    assert out["reconfirm"] == [] and out["invalidated"] == []
    assert len(out["untouched"]) == 5  # 無関係な工程は再確認させない


def test_audit_invalid_after_correction_and_without_full_results():
    assert ci.audit_valid(DONE_ALL, ["lines_changed"], [1, 1, 1, 1, 1]) is False
    assert ci.audit_valid(DONE_ALL, [], [1, 1, None, 1, 1]) is False  # 5項目そろわない
    assert ci.audit_valid(DONE_ALL, [], [1, 1, 1, 1, 1]) is True
    states = dict(DONE_ALL, audit="in_progress")
    assert ci.audit_valid(states, [], [1, 1, 1, 1, 1]) is False


def test_unrelated_prescription_not_reconfirmed():
    out = ci.impact(DONE_ALL, [])
    assert out["reconfirm"] == []  # 差分の無い別紙は対象にしない


def test_removal_is_not_rework():
    assert ci.removal_kind(after_set=True) == "removal"
    assert ci.removal_kind(after_set=False) == "rework"
