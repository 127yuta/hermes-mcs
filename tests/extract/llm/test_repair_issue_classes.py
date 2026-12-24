"""Repair asks only for what a re-ask can fix: an unconfirmed attribute stays unverified without
a repair, a quote the body holds twice asks for a unique quote (fully synthetic)."""
import copy
import json
import re

import pytest

import attachment_extraction
import extract_llm
import extract_llm_runner
import extract_llm_prompts
import extract_quality
import extract_validation
import mcs_queries
import mcs_util
from extract_testkit import _message
from test_extraction_review import db
from test_llm_research_p4_call_breakdown import _fake_backend

__all__ = ["db"]

SUSPECTED = "合成花子さんは昨夜から発熱の疑いがあります。"
SUSPECTED_DOC = {"symptoms": [{"text": "発熱", "subject": "patient", "status": "new", "negated": False,
                               "evidence": "発熱の疑いがあります"}], "summary": "発熱の疑い"}


_MED = {"name": "合成薬A", "status": "current", "subject": "patient", "negated": False}
ADDRESSEE = "明日の訪問時に血圧を測ってください。"
ADDRESSEE_DOC = {"symptoms": [], "requests": [{"to": "看護師", "action": "血圧を測って", "kind": "request",
                                               "evidence": "明日の訪問時に血圧を測ってください"}],
                 "summary": "血圧測定の依頼"}
TAKING = "本人は合成薬Aを内服中です。"
TAKING_DOC = {"symptoms": [], "meds": [{**_MED, "dose": "10mg", "evidence": "合成薬Aを内服中です"}]}
STARTED = "本人は合成薬Aを開始しました。"
STARTED_DOC = {"symptoms": [], "meds": [{**_MED, "action": "start", "dose": "10mg", "evidence": "合成薬Aを開始しました"}]}


def _validate(doc, body):
    drops = {}
    out = extract_validation.validate(doc, body, drops)
    return out, drops


def _examples(text):
    for block in re.split(r"(?m)^(?=例\d+:\n)", text)[1:]:
        name = block.split(":", 1)[0]
        body = block.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        yield name, body, json.loads(block.split("\nJSON:", 1)[1])


@pytest.mark.parametrize("examples", ["_PROMPT_EXAMPLES", "_GEN12_PROMPT_EXAMPLES"])
def test_every_prompt_example_quote_locates_once(examples):
    for name, body, doc in _examples(getattr(extract_llm_prompts, examples)):
        out, drops = _validate(doc, body)
        assert out is not None, name
        assert not drops.get("ev") and not drops.get("ev_ambiguous"), (name, drops)


def test_every_current_prompt_example_validates_with_zero_drops():
    for name, body, doc in _examples(extract_llm_prompts._PROMPT_EXAMPLES):
        out, drops = _validate(doc, body)
        assert out is not None and drops == {}, (name, drops)
        assert not extract_quality.repair_drops(drops), (name, drops)


@pytest.mark.parametrize("body,doc,attrs,details", [
    # a paraphrased action and a recipient the quote does not name: the recipient is a detail
    ("看護師さんへ、明日の訪問時に血圧を測ってください。",
     {"requests": [{"to": "看護師", "action": "血圧測定の依頼", "kind": "request",
                    "evidence": "明日の訪問時に血圧を測ってください"}]},
     ["血圧測定の依頼", "看護師"], 1),
    # a sentence led by the patient's name, and a suspicion
    (SUSPECTED, SUSPECTED_DOC, ["patient", "False"], 0),
    # the reporter is not the symptom's owner
    ("看護師が発熱を確認しました。",
     {"symptoms": [{"text": "発熱", "negated": False, "status": "new", "subject": "patient",
                    "evidence": "看護師が発熱を確認しました"}]},
     ["patient"], 0),
    # a conditional as-needed instruction is neither current nor confirmed prn: prn is a detail
    ("発熱時は合成薬Aを内服してください。",
     {"symptoms": [], "meds": [{"name": "合成薬A", "status": "current", "subject": "patient", "negated": False,
                                "prn": True, "evidence": "発熱時は合成薬Aを内服してください"}]},
     ["current", "True"], 1),
    # a question states no status
    ("便秘は続いていますか？",
     {"symptoms": [{"text": "便秘", "negated": False, "status": "ongoing", "subject": "patient",
                    "evidence": "便秘は続いていますか"}]},
     ["ongoing"], 0),
])
def test_attribute_only_mismatch_is_attr_not_a_quote_failure(body, doc, attrs, details):
    out, drops = _validate(doc, body)
    assert drops == {"attr": attrs}
    # every removed value is counted once; the item keeps its quote, unverified
    assert out["_evidence_dropped"] == len(attrs) - details and out.get("_details_dropped", 0) == details
    item = (out.get("requests") or out.get("meds") or out.get("symptoms"))[0]
    assert item["evidence"] in body and item["unverified"] is True
    assert not extract_quality.repair_drops(drops)
    assert extract_quality.repair_issues(drops, out) == []


@pytest.mark.parametrize("body,doc,state", [
    # an addressee the source never names
    (ADDRESSEE, ADDRESSEE_DOC, "hint_gaps_resolved"),
    # a dose the source never states, beside no change of the medicine
    (TAKING, TAKING_DOC, "hint_gaps_resolved"),
    # the same dose beside a stated start
    (STARTED, STARTED_DOC, "unresolved"),
])
def test_descriptive_attribute_alone_is_a_detail_and_not_a_loss_of_the_result(body, doc, state):
    out, drops = _validate(copy.deepcopy(doc), body)
    assert set(drops) == {"attr"} and out["_details_dropped"] == 1
    assert "_evidence_dropped" not in out and "_items_dropped" not in out
    item = (out.get("requests") or out.get("meds"))[0]
    assert item["unverified"] is True
    hints = extract_llm._rule_hints({"body_text": body, "posted_at": None})
    # No count holds the result. The open case is the hint gate's own question: the removed dose
    # left the medicine unverified, and an unverified medicine covers no change the source states.
    assert extract_llm_prompts._hint_coverage(out, hints, body) == {
        "state": state, "remaining_hint_candidates": int(state == "unresolved")}
    # Comparing candidates still sees the removal, and reading the result again removes nothing.
    assert extract_quality.drop_total(out) == 1
    assert extract_validation.validate(copy.deepcopy(out), body) == {
        key: value for key, value in out.items() if key != "_details_dropped"}


def test_detail_beside_a_loss_leaves_the_result_unresolved():
    body = "母は合成薬Aを開始しました。"
    out, _ = _validate({"symptoms": [], "meds": [{**_MED, "action": "start", "dose": "10mg",
                                                  "evidence": "母は合成薬Aを開始しました"}]}, body)
    assert (out["_evidence_dropped"], out["_details_dropped"]) == (1, 1)
    hints = extract_llm._rule_hints({"body_text": body, "posted_at": None})
    assert extract_llm_prompts._hint_coverage(out, hints, body) == {"state": "unresolved", "remaining_hint_candidates": 0}


def test_details_are_carried_through_pieces_and_merged_chunks():
    whole = TAKING + "ほかに変わりはありません。"
    out = extract_validation.validate_piece(copy.deepcopy(TAKING_DOC), TAKING, whole)
    assert (out["_items_dropped"], out["_evidence_dropped"], out["_details_dropped"]) == (0, 0, 1)
    clean = extract_validation.validate_piece({"symptoms": []}, TAKING, whole)
    assert "_details_dropped" not in clean  # a piece that removed nothing keeps its stored shape
    merged = extract_validation.merge([out, {**clean, "_details_dropped": 2}])
    assert merged["_details_dropped"] == 3 and not merged.get("_evidence_dropped")


def test_stored_page_that_lost_only_a_detail_is_current_and_reproduces():
    out, _ = _validate(copy.deepcopy(TAKING_DOC), TAKING)
    quality = {"completeness_chunks": 1,
               "completeness": {"0": {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}}}
    assert attachment_extraction.validated(out, TAKING, quality)
    assert not attachment_extraction.validated({**out, "_evidence_dropped": 1}, TAKING, quality)
    # A stored page that still carries the dose does not reproduce: the read removes it.
    stale = copy.deepcopy(out)
    stale["meds"][0].update(dose="10mg")
    del stale["meds"][0]["unverified"]
    assert not attachment_extraction.validated(stale, TAKING, quality)


def test_value_the_source_states_otherwise_still_asks_for_a_repair():
    body = "本人の解熱剤は使用せず、経過観察としました。"
    out, drops = _validate({"symptoms": [], "meds": [{"name": "解熱剤", "action": "none", "status": "current",
                                                      "subject": "patient", "negated": False, "evidence": body}]}, body)
    assert drops == {"conflict": ["negated=False"]}
    assert out["_evidence_dropped"] == 1 and "negated" not in out["meds"][0]
    assert extract_quality.repair_drops(drops)
    (issue,) = extract_quality.repair_issues(drops, out)
    assert "negated=False" in issue and "矛盾" in issue and "一致しません" not in issue


def test_duplicate_quote_is_ambiguous_and_asks_for_a_unique_quote():
    body = "夕方に発熱あり。本日の訪問では発熱あり。"
    out, drops = _validate({"symptoms": [{"text": "発熱", "subject": "patient", "status": "new",
                                          "negated": False, "evidence": "発熱あり"}]}, body)
    assert drops == {"ev_ambiguous": ["発熱あり"]}
    assert out["_evidence_dropped"] == 1 and "evidence" not in out["symptoms"][0]
    assert extract_quality.repair_drops(drops)
    (issue,) = extract_quality.repair_issues(drops, out)
    assert "発熱あり" in issue and "複数箇所" in issue and "一意" in issue


def test_absent_quote_stays_a_missing_quote():
    out, drops = _validate({"symptoms": [{"text": "咳", "subject": "patient", "status": "new",
                                          "negated": False, "evidence": "咳が続いています"}]}, "夕方に発熱あり。")
    assert drops == {"ev": ["咳が続いています"]}
    (issue,) = extract_quality.repair_issues(drops, out)
    assert "一致しません" in issue and "複数箇所" not in issue


def test_missing_medication_subject_asks_only_for_schema_values():
    import extract_schema
    enum_values = extract_schema.SCHEMA["schema"]["properties"]["meds"]["items"]["properties"]["subject"]["enum"]
    out, drops = _validate({"symptoms": [], "meds": [{"name": "合成薬A", "status": "current", "negated": False,
                                                      "evidence": "合成薬Aを内服中"}]}, "合成薬Aを内服中。")
    reasons = [reason for reason in drops.get("reasons", []) if "subject" in reason]
    assert reasons and all("/".join(enum_values) in reason for reason in reasons)


def test_unknown_conditional_and_null_negated_stay_unverified_without_drops():
    med_body = "発熱時は合成薬Aを内服してください。"
    out, drops = _validate(
        {"symptoms": [], "meds": [{"name": "合成薬A", "status": "conditional", "subject": "unknown",
                                   "negated": None, "evidence": med_body}]}, med_body)
    assert drops == {} and out is not None
    assert out["meds"][0]["status"] == "conditional" and out["meds"][0]["subject"] == "unknown"
    assert out["meds"][0]["negated"] is None and out["meds"][0]["unverified"] is True

    sym_body = "合成花子さんは昨夜から発熱の疑いがあります。"
    out2, drops2 = _validate(
        {"symptoms": [{"text": "発熱", "subject": "unknown", "status": "unknown",
                       "negated": None, "evidence": "発熱の疑いがあります"}]}, sym_body)
    assert drops2 == {} and out2 is not None
    assert out2["symptoms"][0]["negated"] is None and out2["symptoms"][0]["unverified"] is True


def test_dash_and_width_normalization_work_in_validator_and_patient_context():
    import patient_context

    body = "体温37〜38度、合成薬Ａ５ｍｇを使用。"
    out, drops = _validate({
        "symptoms": [{"text": "発熱", "subject": "patient", "status": "new", "negated": False,
                      "evidence": "体温37~38度"}],
        "patient_context": [{"category": "observations", "text": "体温37~38度",
                             "evidence": "体温37~38度", "subject": "patient"}],
    }, body)
    assert out is not None and not drops.get("ev") and not drops.get("items")
    assert out["symptoms"][0]["evidence"] == "体温37〜38度"
    assert out["patient_context"][0]["evidence"] == "体温37〜38度"
    assert out["patient_context"][0]["text"] == "体温37〜38度"

    other_body = "娘の薬は５錠です。"
    other_items = patient_context.context_items({
        "patient_context": [{
            "category": "medication_management",
            "text": "娘の薬は5錠です。",
            "evidence": "娘の薬は5錠です。",
            "subject": "patient",
            "details": [{"key": "actual_dose", "value": "5錠", "evidence": "娘の薬は5錠です。"}],
        }]
    }, other_body)
    assert len(other_items) == 1
    assert other_items[0]["text"] == other_body
    assert other_items[0]["details"] == []

    past_body = "先月まで合成Ａが薬を管理していました。"
    past_items = patient_context.context_items({
        "patient_context": [{
            "category": "medication_management",
            "text": "合成Aが薬を管理",
            "evidence": past_body,
            "subject": "patient",
            "details": [{"key": "medication_manager", "value": "合成A", "evidence": past_body}],
        }]
    }, past_body)
    assert len(past_items) == 1
    assert past_items[0]["text"] == "合成Ａが薬を管理"
    assert past_items[0]["details"] == [{"key": "medication_manager", "value": "合成Ａ", "evidence": past_body}]
    assert patient_context.noncurrent_detail(
        past_body, past_body, past_items[0]["details"][0]["value"],
        key="medication_manager", subject="patient",
    ) is True


def test_attribute_only_first_answer_is_saved_without_a_repair_call(db, monkeypatch):
    db.save_messages([_message(body=SUSPECTED)])
    reply = {"status": 200, "text": json.dumps(SUSPECTED_DOC, ensure_ascii=False), "finish_reason": "stop"}
    calls = _fake_backend(monkeypatch, lambda piece, prompt: reply)
    res = extract_llm.run_pending(db, limit=1, budget_s=200)
    assert res["done"] == 1 and len(calls) == 1 and "前回出力" not in calls[0]
    assert not res["llm_calls"]["repair_calls"]
    assert res["llm_calls"]["first_pass_accepted_chunks"] == 1
    assert res["llm_calls"]["repair_issues"]["attr"] == 2
    content = json.loads(db.db.execute("SELECT content FROM artifacts WHERE kind='extract_llm'").fetchone()[0])
    (symptom,) = content["symptoms"]
    assert symptom["evidence"] == "発熱の疑いがあります" and symptom["unverified"] is True


def test_first_answer_that_lost_only_an_addressee_is_saved_complete(db, monkeypatch):
    db.save_messages([_message(body=ADDRESSEE)])
    reply = {"status": 200, "text": json.dumps(ADDRESSEE_DOC, ensure_ascii=False), "finish_reason": "stop"}
    calls = _fake_backend(monkeypatch, lambda piece, prompt: reply)
    res = extract_llm.run_pending(db, limit=1, budget_s=200)
    assert res["done"] == 1 and len(calls) == 1
    artifact_id, content, meta = db.db.execute(
        "SELECT artifact_id, content, meta FROM artifacts WHERE kind='extract_llm'").fetchone()
    content, meta = json.loads(content), json.loads(meta)
    (request,) = content["requests"]
    assert content["_details_dropped"] == 1 and request["to"] is None and request["unverified"] is True
    assert meta["integrity"]["validation"] == {"items_dropped": 0, "evidence_dropped": 0}
    assert {entry["state"] for entry in meta["integrity"]["completeness"].values()} == {"hint_gaps_resolved"}
    # Every reader takes the result as complete: progress, the upgrade count and context material.
    source = dict(db.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone())

    def readers():
        return (extract_llm.progress_for_message(db.db, source, model=meta["actual_model"])["state"],
                extract_llm.upgrade_status(db.db, model=extract_llm.MODEL)["done_clean"],
                mcs_queries.selected_artifact_proof_valid(db.db, artifact_id, material=True))
    assert readers() == ("complete", 1, True)
    # It is complete only while reading it again removes nothing. An addressee written back into
    # the stored result is removed again at the next read, so that result is not complete.
    request["to"] = "看護師"
    edited = json.dumps(content, ensure_ascii=False)
    meta["provider_provenance"]["result_hash"] = extract_llm._provider_result_hash(edited)
    with db.db:
        db.db.execute("UPDATE artifacts SET content=?, meta=? WHERE artifact_id=?",
                      (edited, json.dumps(meta, ensure_ascii=False), artifact_id))
    assert readers() == ("attention", 0, False)


def test_batch_keeps_attribute_only_items_and_leaves_quote_failures_to_the_single_lane(monkeypatch):
    missing = {"symptoms": [{"text": "咳", "subject": "patient", "status": "new", "negated": False,
                             "evidence": "咳が続いています"}], "summary": "咳"}
    answer = {"items": [{"i": 0, **SUSPECTED_DOC}, {"i": 1, **missing}]}
    monkeypatch.setattr(extract_llm_runner, "_llm_call", lambda *args, **kwargs: answer)
    rows = [(index, {"body_text": body, "posted_at": "2032-06-01"}, None, {}, None, None, None)
            for index, body in enumerate((SUSPECTED, "夕方に発熱あり。"))]
    status, results, _meta = extract_llm_runner._run_batch_call(rows, ("local", "model"), 10**12, None)
    assert status == "ok" and set(results) == {0}
    assert _meta["repair_issues"]["attr"] == 2
    assert _meta["repair_issues"]["ev"] == 1
    (symptom,) = results[0]["symptoms"]
    assert symptom["evidence"] == "発熱の疑いがあります" and symptom["unverified"] is True
    assert results[0]["_evidence_dropped"] == 2


@pytest.mark.parametrize("body,quote,span", [
    ("体温37〜38度で推移", "37~38度", (2, 8)),
    ("血糖の変化は−2です", "-2です", (6, 10)),
    ("時間は10‐12時", "10-12時", (3, 9)),
])
def test_dash_folding_locates_wave_dash_and_minus_only_when_asked(body, quote, span):
    # Off by default: the stored results keep the quotes they had.
    assert mcs_util.locate_quote_span(body, quote) is None
    assert mcs_util.locate_quote_span(body, quote, dashes=True) == span
    assert not mcs_util.quote_ambiguous(body, quote, dashes=True)


def test_dash_folding_never_picks_one_of_two_places():
    body = "朝は37〜38度、夜も37〜38度"
    assert mcs_util.locate_quote_span(body, "37~38度", dashes=True) is None
    assert mcs_util.quote_ambiguous(body, "37~38度", dashes=True)
    assert not mcs_util.quote_ambiguous(body, "37~38度")
