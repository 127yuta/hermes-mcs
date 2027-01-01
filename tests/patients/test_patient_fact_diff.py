"""#2054 差分処理と候補の束ねの検証。合成の事実だけを使う。"""
import patient_fact_diff as pfd


def fact(src="m1", ver="v1", subject="patient", event="medication", use="record"):
    return {"source_id": src, "source_version": ver, "subject": subject, "event": event, "use": use}


def keyed(f, fp="a" * 16):
    return {"key": pfd.idempotency_key(f), "fact": f, "fingerprint": fp}


def test_idempotency_keys_are_stable_per_source_subject_event_use():
    k1 = pfd.idempotency_key(fact())
    k2 = pfd.idempotency_key(fact())
    assert k1 == k2  # 同じ投稿の再推論で増えない
    assert pfd.idempotency_key(fact(ver="v2")) != k1  # 原典の版は鍵に入る
    assert pfd.idempotency_key(fact(subject="family")) != k1
    assert pfd.idempotency_key(None) is None
    assert pfd.idempotency_key({"source_id": "m1"}) is None


def test_diff_separates_added_changed_and_cancelled():
    a, b, c = keyed(fact("m1")), keyed(fact("m2")), keyed(fact("m3"))
    b_new = {**keyed(fact("m2")), "fingerprint": "b" * 16}
    out = pfd.diff_facts([a, b], [b_new, c])
    assert [r["fact"]["source_id"] for r in out["added"]] == ["m3"]
    assert [r["fact"]["source_id"] for r in out["changed"]] == ["m2"]
    assert [r["fact"]["source_id"] for r in out["cancelled"]] == ["m1"]
    # 再実行で増加しない: 同じ入力は空の差分
    stable = pfd.diff_facts([a, b], [a, b])
    assert not stable["added"] and not stable["changed"] and not stable["cancelled"]


def test_overlapping_signals_merge_only_when_sender_subject_evidence_all_verify():
    one = {"sender": "nurse-1", "subject": "patient", "evidence": "m100", "text": "食事半分"}
    two = {"sender": "nurse-1", "subject": "patient", "evidence": "m100", "text": "食事を半分"}
    assert pfd.mergeable(one, two)
    out = pfd.merge_signals([one, two])
    assert out["merged"] == 1 and out["independent"] == 1
    # 根拠が違えば独立の依頼として残す
    other = {"sender": "nurse-1", "subject": "patient", "evidence": "m200", "text": "食事半分"}
    out = pfd.merge_signals([one, other])
    assert out["merged"] == 0 and out["independent"] == 2


def test_speech_acts_are_never_nonadherence_facts():
    assert pfd.speech_act("服用しないといけません") == "obligation"
    assert pfd.speech_act("服用しないでください") == "request"
    assert pfd.speech_act("服用したくない") == "wish"
    for text in ("服用しないといけません", "服用しないでください", "服用したくない"):
        assert pfd.is_adherence_fact(text) is False


def test_ambiguous_facts_hold_and_do_not_bind():
    assert pfd.hold_or_bind({"time_known": False, "subject_known": True, "event_known": True,
                             "source_complete": True}) == ("hold", "ambiguous_time")
    assert pfd.hold_or_bind({"polarity_conflicting": True, "source_complete": True})[0] == "hold"
    assert pfd.hold_or_bind(None)[0] == "hold"
    bound, reason = pfd.hold_or_bind({"time_known": True, "subject_known": True, "event_known": True,
                                      "polarity_conflicting": False, "source_complete": True})
    assert (bound, reason) == ("bind", None)
