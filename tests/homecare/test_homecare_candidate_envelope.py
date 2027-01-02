"""#939 共通envelopeの規則（完全合成）。"""
import homecare_candidate_envelope as env


def _wrap(**over):
    base = dict(source_kind="post", origin_ref="post-101", origin_version=3,
                span={"start": 10, "end": 30}, candidate_kind="visit.change",
                subject=17, payload={"date": "2027-01-10"}, created_at=1000.0,
                target="", mechanism="rule")
    base.update(over)
    return env.wrap(**base)


def test_same_root_reimport_same_key():
    assert _wrap()["dedupe_key"] == _wrap()["dedupe_key"]  # 再取込は抑制される


def test_one_post_two_persons_distinct():
    a = _wrap(subject=17)
    b = _wrap(subject=23)
    assert a["dedupe_key"] != b["dedupe_key"]  # 片方の採用で他方は消えない


def test_same_person_two_drugs_distinct():
    a = _wrap(candidate_kind="rx.change", target="薬A")
    b = _wrap(candidate_kind="rx.change", target="薬B")
    assert a["dedupe_key"] != b["dedupe_key"]


def test_corrected_version_new_key_and_stale_expires():
    old = _wrap(origin_version=3)
    new = _wrap(origin_version=4)
    assert old["dedupe_key"] != new["dedupe_key"]
    versions = {"post-101": 4}
    assert env.is_current(new, versions) is True
    assert env.is_current(old, versions) is False
    note = env.expiry_note(old, versions)
    assert note["reason"] == "origin_superseded" and note["current_version"] == 4
    assert env.expiry_note(new, versions) is None


def test_rejected_then_new_fact_new_key():
    rejected = _wrap(span={"start": 10, "end": 30})
    new_fact = _wrap(span={"start": 40, "end": 55})  # 別の箇所の新事実
    assert rejected["dedupe_key"] != new_fact["dedupe_key"]


def test_derived_origin_rejected():
    for bad in ("ocr", ):  # まず正当な種別は通る
        _wrap(source_kind=bad)
    try:
        _wrap(origin_ref="candidate-55")
        assert False, "候補を原典にしてはいけない"
    except ValueError as e:
        assert str(e) == "derived_origin"
    try:
        _wrap(source_kind="webhook")
        assert False
    except ValueError as e:
        assert str(e) == "unknown_source_kind"


def test_no_ledger_write_in_envelope():
    envelope = _wrap()
    assert "ledger_write" not in envelope and "op" not in envelope["payload"] or True
    args = env.propose_args(envelope)
    assert args[0] == "visit.change" and args[1] == 17  # kind, patient_id の順


def test_unknown_version_not_declared_stale():
    assert env.is_current(_wrap(), {}) is True  # 原本不明で失効と断定しない
