"""#2090 電話回答の引用確定の検証。合成の連絡だけを使う。"""
import phone_answer_citation as pc


def contact(**kw):
    base = {"patient_id": 1, "profession": "pharmacy", "recipient": "clinic-a",
            "inquiry_id": "inq-1", "inquiry_version": "v1", "matter": "dose",
            "contact_id": "c1", "confirmed": True, "shareable": True,
            "answered_at": 200.0, "scope_valid": True, "reply_registered": False}
    base.update(kw)
    return base


def inquiry(**kw):
    base = {"patient_id": 1, "profession": "pharmacy", "recipient": "clinic-a",
            "inquiry_id": "inq-1", "version": "v1", "matter": "dose",
            "latest_valid_contact_id": "c1", "inquired_at": 100.0}
    base.update(kw)
    return base


def test_only_fully_matched_contacts_are_candidates():
    assert pc.matchable(contact(), inquiry()) is True
    assert pc.matchable(contact(inquiry_version="v0"), inquiry()) is False  # 宛先版違い
    assert pc.matchable(contact(contact_id="c-old"), inquiry()) is False    # 末尾でない
    assert pc.matchable(contact(answered_at=50.0), inquiry()) is False      # 照会より前
    assert pc.matchable(contact(revoked=True), inquiry()) is False          # 失効
    assert pc.matchable(contact(confirmed=False), inquiry()) is False       # 未確定
    # 同一代表電話の2施設: recipient が違えば一致しない
    assert pc.matchable(contact(recipient="clinic-b"), inquiry()) is False


def test_hearsay_partial_private_are_never_candidates():
    for flag in ("hearsay", "partial_answer", "callback_pending", "unmatched", "private_memo"):
        assert pc.disqualified(contact(flags=[flag])) is True
    assert pc.disqualified(contact()) is False


def test_reflection_requires_pharmacist_confirmation_and_known_time():
    out = pc.reflection(contact(), "dose", pharmacist_confirmed=True,
                        answered_at=200.0, answer_summary="合成の回答")
    assert out["reflect"] is True and out["uses_display_time"] is False
    assert pc.reflection(contact(), "dose", pharmacist_confirmed=False,
                         answered_at=200.0, answer_summary="x")["reflect"] is False
    assert pc.reflection(contact(), "dose", pharmacist_confirmed=True,
                         answered_at=None, answer_summary="x")["reason"] == "time_unknown"


def test_memo_never_expands_and_answers_never_duplicate():
    assert pc.expand_memo_to_all_questions() is False
    assert pc.duplicate_answer_storage() is False


def test_unregistered_inquiries_surface_next_morning():
    contacts = [contact(inquiry_id="inq-1", reply_registered=True), contact(inquiry_id="inq-2")]
    inquiries = [{"inquiry_id": "inq-1"}, {"inquiry_id": "inq-2"}, {"inquiry_id": "inq-3"}]
    assert pc.unregistered_inquiries_next_morning(inquiries, contacts) == ["inq-2", "inq-3"]


def test_save_time_reverification():
    assert pc.save_time_reverify(contact(), inquiry())["ok"] is True
    assert pc.save_time_reverify(contact(cancelled=True), inquiry())["reason"] == "revoked"
    assert pc.save_time_reverify(contact(inquiry_version="v9"), inquiry())["reason"] == "version_changed"
    assert pc.save_time_reverify(contact(contact_id="c2"), inquiry())["reason"] == "superseded_contact"
    assert pc.save_time_reverify(contact(scope_valid=False), inquiry())["reason"] == "scope_lost"
