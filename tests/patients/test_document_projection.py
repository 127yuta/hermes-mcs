"""#2068 文書への投影の検証。合成の事実だけを使う。"""
import document_projection as dp


def fact(i, kind="observation", confirmed=True):
    return {"id": f"f{i}", "kind": kind, "confirmed": confirmed, "value": "合成"}


def test_only_confirmed_values_are_reused_as_references():
    facts = [fact(1), fact(2, confirmed=False)]
    out = dp.project(facts, "drug_history")
    assert len(out) == 1 and out[0]["reference_only"] is True  # 本文コピーでなく参照
    assert dp.project(facts, "bogus") is None


def test_unanswered_facts_are_never_projected():
    facts = [fact(1, kind="unanswered")]
    assert dp.project(facts, "inquiry_draft") == []


def test_disclosure_requires_purpose_permission():
    assert dp.disclosure_allowed(fact(1), "care_plan", purpose_permitted=True) is True
    assert dp.disclosure_allowed(fact(1), "care_plan", purpose_permitted=False) is False


def test_no_completed_text_copy_and_no_new_treatment_inference():
    assert dp.copy_completed_text() is False
    assert dp.infer_new_treatment() is False


def test_post_transcription_changes_go_to_existing_review():
    out = dp.post_transcription_changes({"id": "c1"})
    assert out["route"] == "existing_review_queue"


def test_kinds_are_distinct_and_kindless_is_not_observation():
    assert dp.kind_of(fact(1, kind="pharmacist_assessment")) == "pharmacist_assessment"
    assert dp.kind_of({"id": "x"}) is None  # 不明を観察扱いにしない
