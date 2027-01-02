"""#674 宛先の確かめと送出可否の規則（完全合成）。"""
import homecare_notice_recipients as nr

OK = {"verified": True, "consent_valid": True, "stop_requested": False,
      "membership_confirmed": True, "visit_cancelled": False, "patient_matches": True}


def test_sendable_requires_all_conditions():
    assert nr.destination_sendable(OK)["sendable"] is True
    for key in ("verified", "consent_valid", "membership_confirmed"):
        broken = dict(OK, **{key: False})
        out = nr.destination_sendable(broken)
        assert out["sendable"] is False and out["message"]  # 理由を示す


def test_stop_and_cancel_and_wrong_patient_block():
    assert nr.destination_sendable(dict(OK, stop_requested=True))["reason"] == "stop_requested"
    assert nr.destination_sendable(dict(OK, visit_cancelled=True))["reason"] == "cancelled"
    # 同室の別患者
    assert nr.destination_sendable(dict(OK, patient_matches=False))["reason"] == "wrong_patient"


def test_accepted_is_not_notified_and_channels_separate():
    log = []
    nr.record_contact(log, channel="mcs", kind="accepted", at=1.0, actor="s1")
    assert nr.is_notified(log, channel="mcs") is False  # 受付だけでは連絡済みにしない
    nr.record_contact(log, channel="phone", kind="phone_done", at=2.0, actor="s1")
    # 電話済みをMCS送信済みと表示しない
    assert nr.is_notified(log, channel="mcs") is False
    assert nr.is_notified(log, channel="phone") is False  # phone_doneはhandedではない
    nr.record_contact(log, channel="mcs", kind="handed", at=3.0, actor="s1")
    assert nr.is_notified(log, channel="mcs") is True


def test_renotification_after_schedule_change():
    entries = [{"schedule_version": 3, "kind": "handed"}]
    out = nr.renotification_needed(entries, current_version=4)
    assert out["needed"] is True and "人が決めます" in out["note"]
    assert nr.renotification_needed(entries, current_version=3)["needed"] is False


def test_double_submit_reuses_receipt():
    existing = {"approval": "abc", "receipt_id": "r1"}
    out = nr.double_submit_guard(existing, {"approval": "abc", "receipt_id": "r2"})
    assert out["duplicate"] is True and out["use"] == "r1"  # 旧承認による二重投稿0
    assert nr.double_submit_guard(existing, {"approval": "xyz", "receipt_id": "r2"})["duplicate"] is False
