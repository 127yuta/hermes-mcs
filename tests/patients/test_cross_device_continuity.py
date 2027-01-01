"""#2077 役割と端末をまたいだ連続性の検証。合成の表示だけを使う。"""
import cross_device_continuity as cc


def test_lead_is_current_changes_next():
    assert cc.lead_structure() == ["current", "changes_since_last", "next_actions"]


def test_draft_confirmed_unconfirmed_are_distinct():
    assert cc.distinguish_draft_and_confirmed({"confirmed": True}) == "confirmed"
    assert cc.distinguish_draft_and_confirmed({"value": "x"}) == "draft"
    assert cc.distinguish_draft_and_confirmed({"value": None}) == "unconfirmed"  # 未確認を「なし」にしない


def test_other_device_restores_saved_only():
    entries = [{"saved": True, "id": "a"}, {"saved": False, "id": "b"}]
    out = cc.restore_on_other_device(entries, unsaved_present=True)
    assert len(out["restored"]) == 1 and out["unsaved_present"] is True  # 未保存を識別


def test_context_change_clears_old_view():
    assert cc.clear_on_context_change(2, "pharmacy", 1, "pharmacy") is True  # 患者が変わる
    assert cc.clear_on_context_change(1, "nursing", 1, "pharmacy") is True   # 権限が変わる
    assert cc.clear_on_context_change(1, "pharmacy", 1, "pharmacy") is False


def test_visit_judgments_never_mix():
    assert cc.never_mix_visits({"visit_id": "v1"}, {"visit_id": "v2"}) is False
    assert cc.never_mix_visits({"visit_id": "v1"}, {"visit_id": "v1"}) is True


def test_state_words_do_not_regress():
    assert cc.state_word_of({"candidate": True, "saved": True, "confirmed": True}) == "confirmed"
    assert cc.state_word_of({"provided": True, "confirmed": True}) == "provided"
    assert cc.state_word_of({}) is None
