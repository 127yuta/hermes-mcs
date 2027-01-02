"""#677 予定変更の知らせの下書きの規則（完全合成）。"""
import homecare_schedule_notice as sn


def test_diff_is_against_notified_not_last_edit():
    # 10時で連絡済→内部案11時→確定13時: 相手向けは10→13
    notified = {"time_slot": "10:00", "day": "2027-01-10"}
    current = {"time_slot": "13:00", "day": "2027-01-10"}
    diff = sn.diff_against_notified(notified, current)
    assert diff["before"] == "10:00" and diff["after"] == "13:00"


def test_resolved_diff_makes_no_new_draft():
    # 10時→11時案→10時確定で新規案内0
    notified = {"time_slot": "10:00", "day": "2027-01-10"}
    current = {"time_slot": "10:00", "day": "2027-01-10"}
    assert sn.should_draft(notified, current)["draft"] is False


def test_unknown_basis_not_guessed():
    out = sn.should_draft({"basis_unknown": True}, {"time_slot": "13:00", "day": "2027-01-10"})
    assert out["draft"] is False and out["reason"] == "basis_unknown"


def test_draft_body_has_only_allowed_facts():
    diff = {"changed": True, "before": "10:00", "after": "13:00", "day": "2027-01-10"}
    body = sn.draft_body(diff, office_name="合成薬局")
    assert "10:00" in body["text"] and "13:00" in body["text"] and "合成薬局" in body["text"]
    assert "薬局" in body["text"]  # 事業所名は許可
    assert "病名" not in body["text"] and "mg" not in body["text"]
    assert sn.wording_is_clean(body["text"]) is True  # 薬局の名前は許される


def test_wording_check_bans_clinical_terms():
    assert sn.wording_is_clean("1月10日 10:00から13:00 まちそい訪問") is True
    assert sn.wording_is_clean("残薬を回収します") is False
    assert sn.wording_is_clean("備考: 鍵は玄関") is False


def test_obsolete_marked_but_protected_kept():
    priors = [
        {"id": 1, "state": "unsent"},
        {"id": 2, "state": "unsent", "hand_edited": True},
        {"id": 3, "state": "unsent", "result_unknown": True},
        {"id": 4, "state": "unsent", "alternate_channel": True},
    ]
    out = sn.supersede_prior(priors, diff_resolved=True)
    assert [p["id"] for p in out["obsolete"]] == [1]  # 素の未送信だけが不要の明示
    assert {p["id"] for p in out["kept"]} == {2, 3, 4}  # 一括破棄0


def test_approval_invalidated_on_version_change():
    draft = {"schedule_version": 3}
    assert sn.approval_invalidated(draft, 4) is True
    assert sn.approval_invalidated(draft, 3) is False


def test_group_room_never_lists_residents():
    out = sn.group_room_text("facility_group", ["山田", "佐藤"])
    assert out["allowed"] is False
    assert sn.group_room_text("facility_group", [])["allowed"] is True
    assert sn.group_room_text("patient_room", ["山田"])["allowed"] is True


def test_unlinked_patient_gets_phone_or_paper():
    assert sn.fallback_channel(has_room=False)["channel"] == "phone_or_paper"
    assert sn.fallback_channel(has_room=True) is None
