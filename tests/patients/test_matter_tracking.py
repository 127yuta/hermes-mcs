"""#2055 用件の照合と残件の引継ぎの検証。"""
import matter_tracking as mt


def matter():
    return mt.new_matter("q1", ["dose", "timing", "stock"], recipient="clinic-a",
                         version="v1", source="post-100")


def answer(question, **kw):
    return {"matter_id": "q1", "recipient": "clinic-a", "version": "v1",
            "question": question, "text": "合成の回答", "by": "doctor-1", "at": 1000.0, **kw}


def test_one_of_three_questions_answered_leaves_the_other_two():
    m = mt.apply_answer(matter(), answer("dose"))
    assert mt.unresolved_questions(m) == ["stock", "timing"]
    assert mt.matter_state(m) == "unresolved"
    mt.apply_answer(m, answer("timing"))
    mt.apply_answer(m, answer("stock"))
    assert mt.matter_state(m) == "resolved"


def test_mismatched_target_party_or_version_never_completes_unrelated_questions():
    m = matter()
    for bad in (answer("dose", matter_id="q2"), answer("dose", recipient="clinic-b"),
                answer("dose", version="v2"), answer("invented-question")):
        matched = mt.match_answer(m, bad)
        assert not matched["match"] or matched["resolution"] not in ("candidate",)
        assert mt.unresolved_questions(m) == ["dose", "stock", "timing"]  # 変化なし


def test_a_duplicate_answer_is_neither_recounted_nor_reasked():
    m = mt.apply_answer(matter(), answer("dose"))
    matched = mt.match_answer(m, answer("dose", at=2000.0))
    assert matched["resolution"] == "duplicate"
    assert m["questions"]["dose"]["state"] == "answered"
    assert len(m["questions"]["dose"]["history"]) == 1  # 二重返信に数えない


def test_acknowledgement_is_not_a_formal_answer():
    m = mt.apply_answer(matter(), answer("dose", kind="acknowledgement", text="了解しました"))
    assert m["questions"]["dose"]["state"] == "acknowledged"
    assert "dose" in mt.unresolved_questions(m)  # 受領だけでは残件から消えない


def test_correcting_a_confirmed_answer_reopens_only_that_question():
    m = matter()
    for q in ("dose", "timing"):
        mt.apply_answer(m, answer(q))
    mt.correct_answer(m, "dose")
    assert m["questions"]["dose"]["state"] == "reopened"
    assert m["questions"]["timing"]["state"] == "answered"  # 無関係な再開0
    assert mt.unresolved_questions(m) == ["dose", "stock"]  # stock は未回答のまま


def test_proxy_input_is_distinguished_from_the_assignee():
    m = mt.apply_answer(matter(), answer("dose", by="staff-9", proxy_for="doctor-1"))
    assert m["proxy"] == "staff-9"
    assert m["questions"]["dose"]["history"][0]["proxy_for"] == "doctor-1"


def test_handover_keeps_unassigned_and_undated_remains_and_never_moves_automatically():
    m = mt.apply_answer(matter(), answer("dose"))
    handed = mt.handover_filter([m])
    assert len(handed) == 1
    assert handed[0]["questions"] == ["stock", "timing"]
    assert handed[0]["source"] == "post-100"  # 原文は再入力なしで渡す
    assert handed[0]["assignee"] is None  # 未割当のまま。自動移管しない
    # 解決済みは渡さない
    done = matter()
    for q in ("dose", "timing", "stock"):
        mt.apply_answer(done, answer(q))
    assert mt.handover_filter([done]) == []
