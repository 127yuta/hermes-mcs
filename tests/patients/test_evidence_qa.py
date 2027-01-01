"""#2071 証拠の読取と回答候補の検証。合成の証拠だけを使う。"""
import evidence_qa as eq
import pytest


def ev(patient=1, at=10.0, recorded=None, **kw):
    base = {"patient_id": patient, "at": at, "text": "合成の文", "author": "職員A",
            "prescription_version": "v1", "visit_link": "visit-1",
            "occurred_at": at, "recorded_at": recorded if recorded is not None else at}
    base.update(kw)
    return base


def fixed(scope_verified=True):
    return eq.fix_scope(1, (0.0, 100.0), scope={"verified": scope_verified, "generation": 1})


def test_scope_requires_patient_period_and_verified_scope():
    for bad in (dict(patient_id=0),):
        with pytest.raises(ValueError):
            eq.fix_scope(bad["patient_id"], (0, 1), scope={"verified": True, "generation": 1})
    with pytest.raises(ValueError):
        eq.fix_scope(1, (0, 1), scope={"verified": False, "generation": 1})
    with pytest.raises(ValueError):
        eq.fix_scope(1, (0,), scope={"verified": True, "generation": 1})


def test_cross_patient_and_unlinked_and_foreign_meds_are_excluded():
    f = fixed()
    assert eq.admissible(ev(), f) is True
    assert eq.admissible(ev(patient=2), f) is False  # 越境0
    assert eq.admissible(ev(subject_patient_id=2), f) is False  # 本人以外の薬
    assert eq.admissible(ev(unlinked_draft=True), f) is False   # 未紐付け文書
    assert eq.admissible(ev(at=200.0), f) is False  # 期間外


def test_sentences_carry_provenance_and_dedupe():
    out = eq.answer("since_when", [ev(), ev()])  # 同じ文の重複
    assert len(out["sentences"]) == 1
    s = out["sentences"][0]
    assert s["author"] == "職員A" and s["prescription_version"] == "v1" and s["visit_link"] == "visit-1"


def test_incomplete_search_is_explicit_and_causes_never_asserted():
    out = eq.answer("unresolved", [ev()], search_complete=False)
    assert "search_incomplete" in out["caveats"]
    assert eq.causality_assertion() is False  # 「眠気の原因」に断定なし


def test_knew_at_the_time_excludes_late_arrivals():
    evidences = [ev(at=10.0, recorded=10.0), ev(at=5.0, recorded=50.0)]  # 後着
    out = eq.knew_at_the_time(evidences, 20.0)
    assert len(out) == 1 and out[0]["recorded_at"] == 10.0
    course = eq.current_course(evidences)
    assert course[0]["occurred_at"] == 5.0  # 現在の経過では発生日順で後着も示す
    assert course[0]["recorded_at"] == 50.0  # 発生日と把握日を分ける


def test_questions_never_write():
    assert eq.writes_from_question() is False
    with pytest.raises(ValueError):
        eq.answer("bogus", [])
