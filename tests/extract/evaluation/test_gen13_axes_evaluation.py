"""Fully synthetic generation-13 axes corpus, and what the production validator does with the claims its labels name."""
import copy
import json
import re
import unicodedata
from pathlib import Path

import pytest

import extract_bench
import extract_llm
import extract_validation
from extract_evidence_checks import DROP_COUNTERS, LOSS_COUNTERS

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "evaluation" / "extract_cases_gen13_axes.json"
CASES = json.loads(CORPUS.read_bytes())["cases"]
CATEGORIES = {"家族の症状", "書き手自身の症状", "第三者の症状", "仮定の症状", "過去の症状", "疑問の症状", "否定の症状",
              "本人の現在の症状", "家族の薬", "第三者の薬", "過去の薬", "予定の薬", "仮定の薬", "否定の薬", "本人の服薬中の薬",
              "書かれていない属性", "疑問形の依頼", "質問", "依頼者の記載なし", "依頼ではない報告"}
# A forbidden claim the text alone does not refute: only the model's own answer keeps it out.
MODEL_ONLY = {"ax-sym-other-staff": "a bare name without a title is no person the reader knows"}
# Expected facts the validator does not confirm yet, whatever the model answers.
NOT_CONFIRMED_YET = {
    "ax-med-pos-freq": "the use is stated after the comma that ends the medicine's own clause",
    "ax-req-question-kind": "the addressee stands in a sentence of its own (医師へ質問です。)",
    "ax-req-from-unstated": "the action follows a word the request reading takes for part of a longer name",
}
_TERM = {"symptoms": "text", "meds": "name", "requests": "action"}


def _sentence(body, needle):
    return next(part for part in re.split(r"(?<=[。？?！!\n])", body) if needle in part)


def _claims(body, field, label, *, expected):
    """What a model asserting this label sends the validator: the quoted sentence and the label's axes.

    A forbidden symptom label that pins no time is claimed both as new and as ongoing."""
    quote = _sentence(body, label[_TERM[field]])
    if field == "symptoms":
        statuses = [label["status"]] if "status" in label else ["ongoing"] if expected else ["new", "ongoing"]
        return [{"text": label["text"], "evidence": quote, "negated": label.get("negated", False),
                 "status": status, "subject": label.get("subject", "patient")} for status in statuses]
    if field == "meds":
        return [{"name": label["name"], "evidence": quote, "status": label.get("status", "current"),
                 "subject": label.get("subject", "patient"), "negated": label.get("negated", False),
                 "action": label.get("action", "none"),
                 **{key: label[key] for key in ("dose", "route", "freq") if label.get(key) is not None}}]
    return [{"to": label.get("to"), "from": label.get("from"), "kind": label.get("kind", "request"),
             "action": label["action"], "evidence": quote}]


def _labelled(section, *, without=()):
    """(case, field, label, claim) for every label of one section and every claim that names it."""
    return [(case, field, label, claim) for case in CASES if case["id"] not in without
            for field, labels in case.get(section, {}).items() for label in labels
            for claim in _claims(case["body"], field, label, expected=section == "expect")]


def _one(case, section, field, label):
    return {key: value for key, value in {"id": case["id"], "body": case["body"], "posted_at": case.get("posted_at"),
                                          section: {field: [label]}}.items() if value is not None}


def _content(document):
    return {key: value for key, value in document.items() if key not in DROP_COUNTERS}


def test_corpus_is_distinct_synthetic_and_covers_every_planned_category():
    ids = [case["id"] for case in CASES]
    assert len(ids) == len(set(ids)) and all(case_id.startswith("ax-") for case_id in ids)
    assert {case["category"] for case in CASES} == CATEGORIES
    assert "完全創作" in json.loads(CORPUS.read_bytes())["note"]
    approved = extract_bench._synthetic_cases()
    assert all(case in approved for case in CASES)
    assert (MODEL_ONLY.keys() | NOT_CONFIRMED_YET.keys()) <= set(ids)
    for case in CASES:
        assert "expect" in case or "forbid" in case, case["id"]
        for key in ("expect", "forbid"):
            assert extract_bench._section_valid(case.get(key, {}), forbid=key == "forbid"), (case["id"], key)


def test_case_bodies_do_not_leak_from_few_shot_examples():
    def norm(text):
        return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text))

    examples = norm(extract_llm._PROMPT_EXAMPLES)
    for case in CASES:
        text = norm(case["body"])
        assert not {text[i:i + 12] for i in range(max(len(text) - 11, 1)) if text[i:i + 12] in examples}, case["id"]


def test_every_forbid_label_is_violated_by_the_claim_that_names_it():
    named = _labelled("forbid")
    for case, field, label, claim in named:
        score = extract_bench._score_case(_one(case, "forbid", field, label), {field: [claim]})
        assert len(score["forbid_violations"]) == 1, (case["id"], label)
    assert len(named) == 86


def test_a_forbidden_claim_does_not_stand_through_the_production_validator():
    # A model that takes the family's, the writer's or another resident's finding for the patient's,
    # a question, a risk or a past course for a present fact, or the opposite polarity, is stopped
    # here: the claim comes out unverified or without the axis it got wrong, so no label is violated.
    named = _labelled("forbid", without=MODEL_ONLY)
    for case, field, label, claim in named:
        validated = extract_validation.validate({field: [copy.deepcopy(claim)]}, case["body"])
        score = extract_bench._score_case(_one(case, "forbid", field, label), validated)
        assert score["forbid_violations"] == [], (case["id"], claim)
    assert len(named) == 84


def test_an_expected_claim_stays_confirmed_through_the_production_validator():
    named = _labelled("expect", without=NOT_CONFIRMED_YET)
    for case, field, label, claim in named:
        validated = extract_validation.validate({field: [copy.deepcopy(claim)]}, case["body"])
        score = extract_bench._score_case(_one(case, "expect", field, label), validated)
        assert score["fields"][field] == {"tp": 1, "fp": 0, "fn": 0}, (case["id"], claim)
    assert len(named) == 15


@pytest.mark.parametrize(("section", "lossless"), [("forbid", 6), ("expect", 16)])
def test_a_validated_claim_that_lost_nothing_reads_back_the_same(section, lossless):
    # A stored result is complete only while reading it again removes nothing, a descriptive attribute included.
    checked = 0
    for case, field, _, claim in _labelled(section):
        validated = extract_validation.validate({field: [copy.deepcopy(claim)]}, case["body"])
        if any(validated.get(counter) for counter in LOSS_COUNTERS):
            continue
        again = extract_validation.validate(copy.deepcopy(_content(validated)), case["body"])
        assert _content(again) == _content(validated), (case["id"], claim)
        assert not any(again.get(counter) for counter in DROP_COUNTERS), (case["id"], claim)
        checked += 1
    assert checked == lossless
