"""Verified items of a retry-exhausted incomplete extraction are patient-context inputs."""
import pytest
import copy
import json

import extract_llm
import extract_llm_engine
import extract_llm_runner
import mcs_queries
from completeness_quality_testkit import OBSERVATIONS, PREFIX
from extract_testkit import _ledger, _message
from mcs_queries import selected_artifact_proof_valid

# These tests follow one source through scan, audit and overview in that order.
pytestmark = pytest.mark.usefixtures('audit_before_overview')


DENIED = "本人は合成薬Aを内服していません。"
UNSTATED = "本人は合成薬Aを内服中です。"
NO_HEADACHE = "本人に頭痛はありません。"
# What the answer affirms although the text denies it, by the field that holds it.
REFUTED = {
    "meds": (DENIED, {"name": "合成薬A", "dose": None, "status": "current", "subject": "patient", "action": "none",
                      "negated": False, "evidence": DENIED}),
    "symptoms": (NO_HEADACHE, {"text": "頭痛", "status": "ongoing", "subject": "patient", "negated": False,
                               "evidence": NO_HEADACHE}),
}


def _unresolved_extraction(tmp_path, monkeypatch, *, lead="", meds=None, symptoms=()):
    body = PREFIX + lead + "本人の血圧120/80です。"
    led = _ledger(tmp_path)
    led.ensure_patient(1)
    led.save_messages([_message(body=body)])
    answer = copy.deepcopy(OBSERVATIONS)
    if meds is not None:
        answer["meds"] = meds
    answer["symptoms"] = [*answer["symptoms"], *copy.deepcopy(list(symptoms))]
    answer["summary"] = "合成の要約"
    answer["patient_context"] = [{
        "category": "observations", "text": "本人の血圧120/80です。",
        "evidence": "本人の血圧120/80です。", "subject": "patient", "details": []}]
    calls = []

    def model(*args, **kwargs):
        calls.append(args)
        return copy.deepcopy(answer)

    monkeypatch.setattr(extract_llm, "_llm_call", model)
    monkeypatch.setattr(extract_llm_engine, "_llm_call", extract_llm._llm_call)
    monkeypatch.setattr(extract_llm_runner, "_llm_call", extract_llm._llm_call)
    result = extract_llm.run_pending(led, budget_s=300)
    assert result["done"] == 1 and len(calls) == 2
    row = led.artifacts("extract_llm")[0]
    integrity = json.loads(row["meta"])["integrity"]
    assert {entry["state"] for entry in integrity["completeness"].values()} == {"unresolved"}
    assert sum(entry["remaining_hint_candidates"] for entry in integrity["completeness"].values()) > 0
    return led, row


def test_retry_exhausted_incomplete_extraction_is_explicitly_partial(tmp_path, monkeypatch):
    led, row = _unresolved_extraction(tmp_path, monkeypatch)
    try:
        artifact_id = row["artifact_id"]
        assert not selected_artifact_proof_valid(led.db, artifact_id, material=True)
        assert selected_artifact_proof_valid(led.db, artifact_id, material=True, allow_partial=True)
    finally:
        led.close()


def test_partial_items_are_used_without_summary_prose(tmp_path, monkeypatch):
    led, row = _unresolved_extraction(tmp_path, monkeypatch)
    try:
        source = next(mcs_queries.patient_context_sources(led.db, 1, mid=1))
        assert source["extraction_partial"]["remaining_hint_candidates"] > 0
        assert any(item["text"] == "本人の血圧120/80です。" for item in source["items"])
        assert source["derived_summaries"] == []
        document = json.loads(row["content"])
        assert document.get("summary")
    finally:
        led.close()


def test_unfinished_repair_is_not_partial_material(tmp_path, monkeypatch):
    body = PREFIX + "本人の血圧120/80です。"
    led = _ledger(tmp_path)
    try:
        led.ensure_patient(1)
        led.save_messages([_message(body=body)])
        calls = []

        def model(*args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                return copy.deepcopy(OBSERVATIONS)
            extract_llm._CALL_NOTES.defer_reason = "busy"
            return extract_llm._DEFERRED

        monkeypatch.setattr(extract_llm, "_llm_call", model)
        monkeypatch.setattr(extract_llm_engine, "_llm_call", extract_llm._llm_call)
        monkeypatch.setattr(extract_llm_runner, "_llm_call", extract_llm._llm_call)
        result = extract_llm.run_pending(led, budget_s=300)
        assert result["done"] == 1
        row = led.artifacts("extract_llm")[0]
        integrity = json.loads(row["meta"])["integrity"]
        assert {entry["state"] for entry in integrity["completeness"].values()} != {"unresolved"}
        assert not selected_artifact_proof_valid(led.db, row["artifact_id"], material=True, allow_partial=True)
    finally:
        led.close()


def _refuted_polarity(tmp_path, monkeypatch, field="meds"):
    """The text denies the medicine or symptom the answer affirms. The stored final keeps the item
    without a polarity, and every later read supplies the default and removes it again."""
    lead, item = REFUTED[field]
    led, row = _unresolved_extraction(tmp_path, monkeypatch, lead=lead, **{field: [item]})
    document = json.loads(row["content"])
    assert "negated" not in document[field][-1] and document["_evidence_dropped"] >= 1
    return led, row


def _rewrite(led, row, change):
    """Edit the stored result. Its seal follows the edit, so only the content itself is in question."""
    document = json.loads(row["content"])
    change(document)
    content = json.dumps(document, ensure_ascii=False)
    meta = json.loads(row["meta"])
    meta["provider_provenance"]["result_hash"] = extract_llm._provider_result_hash(content)
    with led.db:
        led.db.execute("UPDATE artifacts SET content=?, meta=? WHERE artifact_id=?",
                       (content, json.dumps(meta, ensure_ascii=False), row["artifact_id"]))


def _unstated_dose(tmp_path, monkeypatch):
    """The answer gives a dose the text never states. The stored final keeps the medicine without
    it and counts a removed detail, which no later read counts again."""
    led, row = _unresolved_extraction(tmp_path, monkeypatch, lead=UNSTATED, meds=[{
        "name": "合成薬A", "dose": "10mg", "status": "current", "subject": "patient", "action": "none",
        "negated": False, "evidence": UNSTATED}])
    document = json.loads(row["content"])
    assert document["meds"][-1]["dose"] is None and document["_details_dropped"] == 1
    return led, row


def test_a_removed_descriptive_attribute_keeps_partial_material(tmp_path, monkeypatch):
    led, row = _unstated_dose(tmp_path, monkeypatch)
    try:
        assert not selected_artifact_proof_valid(led.db, row["artifact_id"], material=True)
        assert selected_artifact_proof_valid(led.db, row["artifact_id"], material=True, allow_partial=True)
    finally:
        led.close()


@pytest.mark.parametrize("counted", [True, False])
def test_a_result_that_states_a_removed_attribute_again_is_not_partial_material(tmp_path, monkeypatch, counted):
    led, row = _unstated_dose(tmp_path, monkeypatch)
    try:
        def restate(document):
            # Reading this result again removes the dose again: its content does not reproduce.
            document["meds"][-1].update(dose="10mg")
            if not counted:
                document.pop("_details_dropped")
        _rewrite(led, row, restate)
        assert not selected_artifact_proof_valid(led.db, row["artifact_id"], material=True, allow_partial=True)
    finally:
        led.close()


@pytest.mark.parametrize("field", ["meds", "symptoms"])
def test_a_loss_counted_again_at_every_read_stays_partial_material(tmp_path, monkeypatch, field):
    led, row = _refuted_polarity(tmp_path, monkeypatch, field)
    try:
        assert not selected_artifact_proof_valid(led.db, row["artifact_id"], material=True)
        assert selected_artifact_proof_valid(led.db, row["artifact_id"], material=True, allow_partial=True)
    finally:
        led.close()


@pytest.mark.parametrize("fault", ["missing_count", "lower_count", "malformed_count", "restated_polarity"])
def test_a_read_that_loses_more_than_was_recorded_is_not_partial_material(tmp_path, monkeypatch, fault):
    led, row = _refuted_polarity(tmp_path, monkeypatch)
    try:
        _rewrite(led, row, {
            "missing_count": lambda document: document.pop("_evidence_dropped"),
            "lower_count": lambda document: document.update(_evidence_dropped=0),
            "malformed_count": lambda document: document.update(_evidence_dropped=True),
            "restated_polarity": lambda document: document["meds"][0].update(negated=False),
        }[fault])
        assert not selected_artifact_proof_valid(led.db, row["artifact_id"], material=True, allow_partial=True)
    finally:
        led.close()


def test_a_recorded_count_above_the_read_keeps_partial_material(tmp_path, monkeypatch):
    led, row = _refuted_polarity(tmp_path, monkeypatch)
    try:
        # A save that lost more than a later read finds again has still recorded every loss of that read.
        _rewrite(led, row, lambda document: document.update(_evidence_dropped=document["_evidence_dropped"] + 1))
        assert selected_artifact_proof_valid(led.db, row["artifact_id"], material=True, allow_partial=True)
    finally:
        led.close()


def test_a_loss_recorded_at_save_and_not_counted_again_stays_partial_material(tmp_path, monkeypatch):
    # The quote is not in the text. It is removed once when saved, and a later read finds nothing to remove.
    led, row = _unresolved_extraction(tmp_path, monkeypatch, symptoms=[{
        "text": "合成症状", "status": "ongoing", "subject": "patient", "evidence": "本文にない合成の引用"}])
    try:
        assert json.loads(row["content"])["_evidence_dropped"] >= 1
        assert not selected_artifact_proof_valid(led.db, row["artifact_id"], material=True)
        assert selected_artifact_proof_valid(led.db, row["artifact_id"], material=True, allow_partial=True)
    finally:
        led.close()
