"""#2070 返信参考案の検証。合成の質問だけを使う。"""
import reply_draft_reference as rr


def test_display_combines_question_confirmed_facts_and_missing():
    facts = [{"confirmed": True, "id": "f1"}, {"confirmed": False, "id": "f2"}]
    out = rr.reference_display("合成の質問", facts, ["不足1"])
    assert len(out["confirmed_facts"]) == 1  # 確認済みだけ
    assert out["missing"] == ["不足1"] and out["internal_only"] is True


def test_confirmation_candidates_exclude_the_actual_assignee():
    out = rr.confirmation_candidates(["投稿者A", "参加者B", "担当C"], "担当C")
    assert out["candidates"] == ["投稿者A", "参加者B"]  # 実担当は別
    assert out["assignee"] == "担当C"


def test_no_auto_transcription_send_or_approval_proxy():
    assert rr.auto_transcribe_to_send_field() is False
    assert rr.direct_send_or_approval_proxy() is False
    assert rr.draft_as_send_api_input() is False


def test_human_posting_requirements_are_kept():
    req = rr.human_posting_requirements()
    assert all(req.values()) is True


def test_drafts_stay_internal():
    assert rr.internal_only({"internal_only": True}) is True
    assert rr.internal_only({"internal_only": False}) is False
