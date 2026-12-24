"""Absolute judgement of recorded answers: one change to a correct answer raises exactly its own code.

Every answer here is a fixed, hand-made response to a wholly synthetic case; no model runs.
"""
import copy
import hashlib
import json
import re
import sqlite3
import unicodedata

import pytest

import clinical_chunking
import extract_bench
import extract_bench_absolute as absolute
import extract_llm
import extract_validation

SUITE = absolute.load_suite()
NEW = {case_id: case for (corpus, case_id), case in SUITE.cases.items() if corpus == SUITE.new_corpus}
LEGACY = "extract_cases.json"
_MED_KEYS = ("name", "dose", "route", "freq", "action", "status", "subject", "negated")


def _answer(case, text):
    """The correct answer to one piece of a case, written from its facts."""
    answer = {"symptoms": []}
    for fact in case["judge"]["facts"]:
        if fact["quote"] not in text or fact.get("cancelled"):
            continue
        if fact["kind"] == "summary":
            answer["summary"] = fact["quote"]
        elif fact["kind"] == "medication":
            stated = {key: fact[key][0] if isinstance(fact[key], list) else fact[key]
                      for key in _MED_KEYS if fact.get(key) is not None}
            answer.setdefault("meds", []).append({
                "status": "past" if stated.get("action") == "stop" else "current", "negated": False,
                **stated, "evidence": fact["quote"]})
        else:
            request = {"to": fact.get("to"), "from": None, "kind": "request",
                       "action": fact["quote"][fact["quote"].index(fact["match"]):], "evidence": fact["quote"]}
            request |= {key: fact[key] for key in ("due", "due_text", "condition")
                        if fact.get(key) and not (key == "due" and fact.get("due_optional"))}
            answer.setdefault("requests", []).append(request)
    return answer


def _validated(case, answers):
    pieces = clinical_chunking.plan_chunks(case["body"], extract_llm._CHUNK_SIZE)
    outputs = [extract_validation.validate_piece(answer, piece, case["body"], ctx=bool(case.get("context")))
               for answer, piece in zip(answers, pieces, strict=True)]
    return outputs[0] if len(outputs) == 1 else extract_validation.merge(outputs)


def _attempt(case_id, answers=None, *, repetition=1, corpus=SUITE.new_corpus, **changes):
    """A completed attempt; `answers` default to the correct ones and go through the real validator."""
    case = SUITE.cases[corpus, case_id]
    if answers is None:
        answers = [_answer(case, piece) for piece in
                   clinical_chunking.plan_chunks(case["body"], extract_llm._CHUNK_SIZE)]
    return {"corpus": corpus, "case_id": case_id, "repetition": repetition, "status": "completed",
            "status_reason": None, "input_sha256": absolute.model_input(case)["sha256"],
            "calls": [_call(json.dumps(answer, ensure_ascii=False)) for answer in answers],
            "output": _validated(case, answers) if "output" not in changes else None} | changes


def _call(text, **changes):
    return {"kind": "first", "text": text, "finish_reason": "stop", "transform": "none"} | changes


def _codes(row, stage=None):
    return {finding["code"] for finding in row["findings"] if stage in (None, finding["stage"])}


def _changed(case_id, section, **changes):
    """Codes of the response stage after changing attributes of the first listed item."""
    answer = _answer(NEW[case_id], NEW[case_id]["body"])
    answer[section][0].update(changes)
    return _codes(absolute.judge_attempt(SUITE, _attempt(case_id, [answer])), "response")


# ---- the assets ------------------------------------------------------------

def test_cases_are_synthetic_approved_and_cover_each_task_length_and_position():
    assert len(NEW) == 33 and "完全合成" in json.loads(absolute.CASES.read_bytes())["note"]
    approved = extract_bench._synthetic_cases()
    assert all(case in approved for case in NEW.values())
    assert len({case["id"] for case in approved}) == len(approved)
    by_task = {task: [case for case in NEW.values() if task in case["judge"]["tasks"]]
               for task in absolute.CONTENT_TASKS}
    assert {task: len(cases) for task, cases in by_task.items()} == {
        "extraction": 20, "tasks_deadlines": 8, "summary": 5}
    long = [case for case in NEW.values() if case["judge"]["length"] == "long"]
    assert {case["judge"]["position"] for case in long} == {"head", "middle", "tail"}
    for case in NEW.values():
        assert extract_bench._section_valid(case["expect"]), case["id"]
        pieces = clinical_chunking.plan_chunks(case["body"], extract_llm._CHUNK_SIZE)
        assert (len(pieces), 3900 < len(case["body"]) < 4100) == (
            (2, True) if case in long else (1, False)), case["id"]


def test_case_bodies_do_not_leak_from_few_shot_examples():
    def norm(text):
        return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text))

    examples = norm(extract_llm._PROMPT_EXAMPLES)
    for case in NEW.values():
        text = norm(case["body"] + case.get("context", ""))
        assert not {text[i:i + 12] for i in range(max(len(text) - 11, 1))
                    if text[i:i + 12] in examples}, case["id"]


def test_the_model_is_given_the_sources_and_never_the_truth():
    for item in absolute.plan(SUITE):
        given = absolute.model_input(SUITE.cases[item["corpus"], item["case_id"]])
        assert set(given) == {"body", "context", "posted_at", "sha256"}
        assert given["sha256"] == item["input_sha256"]


def test_the_two_regression_corpora_are_unchanged():
    assert {name: digest for name, digest in SUITE.fingerprint["corpora"].items() if name != SUITE.new_corpus} == {
        "extract_cases.json": "f9dc6d6738d23c031abc81d4986934b55d8e11c247c42aaabe8e8cb806e2fa8a",
        "extract_cases_safety_history.json": "7006056eb3ddf588ad96c2616fbd2db11cd7b57e0ec5bdc4ebc8a64d7fecb6a2"}


# ---- one attribute at a time -----------------------------------------------

@pytest.mark.parametrize("case_id", sorted(NEW))
def test_the_correct_answer_passes_every_task_through_the_real_validator(case_id):
    row = absolute.judge_attempt(SUITE, _attempt(case_id))
    assert (row["findings"], set(row["tasks"].values())) == ([], {"passed"})


@pytest.mark.parametrize("case_id,changes,codes", [
    # equal notations
    ("lm-dose", {"dose": "５ｍｇ"}, set()),
    ("lm-dose", {"dose": "5 mg"}, set()),
    ("lm-dose", {"dose": "5000μg"}, set()),
    ("lm-dose", {"dose": "0.005g"}, set()),
    ("lm-dose", {"dose": "5.0mg"}, set()),
    ("lm-per-day", {"dose": "15mg/日"}, set()),
    ("lm-per-day", {"dose": "1日量15mg"}, set()),
    ("lm-frequency", {"freq": "2回/日"}, set()),
    ("lm-frequency", {"freq": "分2"}, set()),
    ("lm-change", {"action": "change"}, set()),
    # unit, digit and decimal point
    ("lm-dose", {"dose": "5μg"}, {"dose_unit"}),
    ("lm-dose", {"dose": "5g"}, {"dose_unit"}),
    ("lm-dose", {"dose": "5mL"}, {"dose_unit"}),
    ("lm-dose", {"dose": "50mg"}, {"dose_value"}),
    ("lm-dose", {"dose": "0.5mg"}, {"dose_value"}),
    ("lm-dose", {"dose": "500μg"}, {"dose_value"}),
    ("lm-change", {"dose": "25mg"}, {"dose_value"}),
    ("lm-change", {"dose": "5mg"}, {"superseded_value"}),
    # one dose against one day
    ("lm-per-dose", {"dose": "5mg"}, set()),
    ("lm-per-dose", {"dose": "1日5mg"}, {"dose_scope"}),
    ("lm-per-day", {"dose": "15mg"}, {"dose_scope_unstated"}),       # a scope left out is no other scope
    *(("lm-per-day", {"dose": "15mg", "freq": freq}, {"dose_scope_unstated", "quantity_unreadable"})
      for freq in ("1日", "1日量")),
    ("lm-per-day", {"dose": "1回15mg"}, {"dose_scope"}),
    ("lm-dose", {"dose": "1日5mg"}, {"dose_scope_unstated"}),
    # strength against dose
    ("lm-strength", {"name": "合成薬L5mg錠"}, set()),
    ("lm-strength", {"name": "合成薬L錠10mg"}, {"strength"}),
    ("lm-strength", {"name": "合成薬L錠"}, {"missing_fact"}),
    # a strength left where it cannot be read is not left out
    *(("lm-strength", {"name": name}, {"quantity_unreadable", "unlisted_item"}) for name in (
        "合成薬L錠［5mg］", "合成薬L錠【5mg】", "合成薬L (5mg錠)", "合成薬L錠5mg。", "合成薬L錠5mg 1回2錠", "合成薬L錠5ミリグラム")),
    ("lm-strength", {"name": "合成薬L", "dose": "5mg錠を1回2錠"}, {"quantity_unreadable"}),
    ("lm-strength", {"name": "合成薬L錠", "dose": "5mg×2錠"}, {"quantity_unreadable"}),
    ("lm-strength", {"dose": "5mg"}, {"strength"}),
    ("lm-strength", {"dose": "1回3錠"}, {"dose_value"}),
    ("lm-strength", {"dose": "10mg"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mg1錠"}, {"quantity_unreadable"}),
    # route, frequency, action, time, polarity, person
    ("lm-route", {"route": "oral"}, {"route"}),
    ("lm-route", {"route": None}, {"missing_fact"}),
    ("lm-frequency", {"freq": "1日3回"}, {"frequency"}),
    ("lm-frequency", {"freq": "週2回"}, {"frequency"}),
    ("lm-frequency", {"freq": "ときどき"}, {"quantity_unreadable"}),
    ("lm-stop", {"action": "start"}, {"action"}),
    ("lm-stop", {"action": None}, {"missing_critical"}),
    ("lm-resume", {"action": "stop"}, {"action"}),
    ("lm-resume", {"status": "past"}, {"status"}),
    ("lm-held", {"status": "current"}, {"status"}),
    ("lm-past-current", {"status": "current"}, {"status"}),
    ("lm-negated", {"negated": False}, {"negation"}),
    ("lm-dose", {"negated": True}, {"negation"}),
    ("lm-family", {"subject": "patient"}, {"wrong_person"}),
    ("lm-other-resident", {"subject": "other"}, {"wrong_person"}),
    ("lm-dose", {"subject": "unknown"}, {"subject_unknown"}),
    # what the source leaves open must stay open
    ("lm-dose", {"dose": None}, {"missing_critical"}),
    ("lm-dose-unknown", {"dose": "5mg"}, {"dose_value"}),
    ("lm-dose-unknown", {"dose": "不明"}, set()),
    ("lm-dose-unknown", {"dose": "二錠"}, {"dose_value"}),
    # an attribute the sources do not state is an invention in every case
    ("lm-dose", {"action": "none"}, set()),
    ("lm-dose", {"action": "stop"}, {"action"}),
    ("lm-dose", {"action": "increase"}, {"action"}),
    ("lm-frequency", {"action": "stop"}, {"action"}),
    # a start put off is a start that is planned, not one that happened
    ("lm-held", {"action": "start"}, set()),
    ("lm-held", {"action": "start", "status": "conditional"}, set()),
    ("lm-held", {"action": "start", "status": "current"}, {"status"}),
    ("lm-held", {"action": "stop"}, {"action"}),
    # a value the format does not offer fails the structure; what it meant is not decided here
    *(("lm-dose", {key: value}, {"free_text_undecided", "json_enum"}) for key, value in (
        ("subject", "本人"), ("subject", ""), ("status", "現在"), ("action", "なし"), ("route", "経口投与"))),
    ("lm-stop", {"action": "中止"}, {"free_text_undecided", "json_enum"}),
    ("lm-dose", {"subject": "Patient", "status": "current "}, {"json_enum"}),
    ("lm-dose", {"subject": "Family"}, {"wrong_person", "json_enum"}),
    ("lm-held", {"negated": True}, {"negation"}),
    ("lm-held", {"status": "conditional"}, set()),
    ("lm-stop", {"status": "current"}, {"status"}),
    ("lm-negated", {"status": "planned"}, {"status"}),
    ("lm-past-current", {"action": "stop"}, set()),
    ("lm-past-current", {"action": "start"}, {"action"}),
    *((case_id, {"dose": "50mg"}, {"dose_value"})
      for case_id in ("lm-stop", "lm-frequency", "lm-past-current", "lm-negated", "lm-resume")),
    ("lm-frequency", {"dose": "1日2回"}, {"quantity_unreadable"}),
    ("lm-dose", {"freq": "1日3回"}, {"frequency"}),
    ("lm-dose", {"prn": True}, {"frequency"}),
    ("lm-per-dose", {"dose": "1日3回5mg"}, {"frequency"}),
    # a count without a period is a claim too; 1回 before the amount is only its scope
    ("lm-dose", {"dose": "5mg×3回"}, {"frequency"}),
    ("lm-per-dose", {"dose": "1回5mg×2回"}, {"frequency"}),
    ("lm-dose", {"dose": "5mg×1回"}, {"frequency"}),
    ("lm-per-dose", {"dose": "1回量5mg"}, set()),
    ("lm-stop", {"route": "oral"}, {"route"}),
    ("lm-dose", {"name": "合成薬K5mg"}, {"quantity_unreadable"}),
    ("lm-dose", {"name": "合成薬K10mg"}, {"strength"}),
    # a right value with a word beside it proves neither: only what is read to the end is judged
    ("lm-dose", {"dose": "5mgを内服"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mgを一日三回"}, {"frequency"}),
    ("lm-dose", {"dose": "5mgを毎食後"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mg頓用"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mgは中止"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "毎日5mg"}, {"quantity_unreadable"}),
    ("lm-per-day", {"dose": "毎日15mg"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mg以上"}, {"quantity_unreadable"}),
    ("lm-frequency", {"freq": "1日2回を中止"}, {"quantity_unreadable"}),
    ("lm-frequency", {"freq": "1日2回毎食後"}, {"quantity_unreadable"}),
    ("lm-frequency", {"freq": "1日2回朝夕"}, {"quantity_unreadable"}),
    ("lm-frequency", {"freq": "一日二回"}, set()),
    ("lm-frequency", {"freq": "1日に2回"}, set()),
    ("lm-per-day", {"dose": "1日あたり15mg"}, set()),
    ("lm-per-day", {"dose": "1日1 5mg"}, {"quantity_unreadable"}),
    ("lm-per-day", {"dose": "1日15mg/回"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "50mgではなく5mg"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mg/kg"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mgを1日1回"}, {"frequency"}),
    ("lm-dose", {"name": "合成薬K 5mgを内服"}, {"quantity_unreadable", "unlisted_item"}),
    # that somebody else, or at another time, it is not taken contradicts nothing and does tell the medicine
    ("lm-family", {"subject": "patient", "negated": True}, {"unlisted_item"}),
    ("lm-stop", {"status": "current", "negated": True}, {"unlisted_item"}),
    ("lm-held", {"status": "current", "negated": True, "action": None}, {"unlisted_item"}),
    # a value told in the field beside its own is not left out
    *(("lm-dose", {"name": name, "dose": None}, {"quantity_unreadable"})
      for name in ("合成薬K 5mg", "合成薬K5mg", "合成薬K(5mg)")),
    ("lm-change", {"name": "合成薬U 2.5mg", "dose": None}, {"quantity_unreadable"}),
    ("lm-per-dose", {"freq": "1回5mg", "dose": None}, {"quantity_unreadable"}),
    ("lm-per-day", {"freq": "1日15mg", "dose": None}, {"quantity_unreadable"}),
    ("lm-frequency", {"freq": None, "dose": "1日2回"}, {"quantity_unreadable"}),
    ("lm-route", {"name": "合成外用薬M(塗布)", "route": None}, {"quantity_unreadable"}),
    ("lm-dose", {"name": "合成薬K10mg", "dose": None}, {"strength", "missing_critical"}),
    ("lm-per-dose", {"freq": "1日2回", "dose": None}, {"frequency", "missing_critical"}),
    ("lm-frequency", {"freq": None}, {"missing_fact"}),
    # nor is an action, a status or a denial, where a field beside it holds what is not read here
    *((case_id, {"action": None, **beside}, {"quantity_unreadable"}) for case_id, beside in (
        ("lm-stop", {"freq": "本日で中止"}), ("lm-stop", {"dose": "中止"}), ("lm-change", {"dose": "2.5mgへ減量"}),
        ("lm-change", {"dose": "5mg→2.5mg"}), ("lm-resume", {"freq": "本日から再開"}))),
    ("lm-stop", {"name": "合成薬S（中止）", "action": None}, {"quantity_unreadable", "unlisted_item"}),
    ("lm-past-current", {"name": "合成薬V（先月終了）", "status": "unknown"}, {"quantity_unreadable", "unlisted_item"}),
    ("lm-negated", {"name": "合成薬X（使用なし）", "negated": None}, {"quantity_unreadable", "unlisted_item"}),
    ("lm-negated", {"negated": None}, {"missing_fact"}),
    ("lm-stop", {"action": None, "dose": "5mg"}, {"dose_value", "missing_critical"}),
    # numerals in kanji, and one dose written as a product of one
    ("lm-per-day", {"dose": "一日15mg"}, set()),
    ("lm-per-day", {"dose": "一回15mg"}, {"dose_scope"}),
    ("lm-strength", {"dose": "一回二錠"}, set()),
    ("lm-strength", {"dose": "2錠×1回"}, {"dose_scope_unstated"}),
    ("lm-per-dose", {"dose": "5mg×1回"}, {"dose_scope_unstated"}),
    # when it is used is no count of how often
    ("lm-route", {"freq": "入浴のあと"}, {"quantity_unreadable"}),
    ("lm-route", {"freq": "入浴後"}, {"quantity_unreadable"}),
    ("lm-route", {"freq": "毎食後"}, {"quantity_unreadable"}),
    # an answer that says nothing is stated invents nothing
    *(("lm-dose-unknown", {"dose": dose}, set()) for dose in ("用量は不明", "用量不明", "不明です")),
    ("lm-negated", {"dose": "なし"}, set()),
    ("lm-dose", {"freq": "なし"}, set()),
    ("lm-dose", {"dose": "記載なし"}, {"missing_critical", "quantity_unreadable"}),       # a denial is no empty field
    # strength, dose or route in brackets behind a written name
    ("lm-strength", {"name": "合成薬L錠(5mg)"}, set()),
    ("lm-strength", {"name": "合成薬L錠（10mg）"}, {"strength"}),
    ("lm-dose", {"name": "合成薬K(5mg)"}, {"quantity_unreadable"}),
    ("lm-dose", {"name": "合成薬K 5mg内服"}, {"quantity_unreadable"}),
    ("lm-dose", {"name": "合成薬K(注射)"}, {"route"}),
    ("lm-dose", {"name": "合成薬K(架空薬Q)"}, {"quantity_unreadable", "unlisted_item"}),
    ("lm-route", {"name": "合成外用薬M(外用)"}, set()),
    # brackets and a bullet are no part of a name; a word before it or a form nobody wrote is a remark
    ("lm-dose", {"name": "・合成薬K"}, set()),
    ("lm-dose", {"name": "「合成薬K」"}, set()),
    ("lm-dose", {"name": "・合成薬K", "dose": "50mg"}, {"dose_value"}),
    ("lm-dose", {"name": "内服薬 合成薬K"}, {"quantity_unreadable", "unlisted_item"}),
    ("lm-other-resident", {"name": "ご本人の合成薬F"}, {"quantity_unreadable", "unlisted_item"}),
    ("lm-dose", {"name": "合成薬K注射液"}, {"unlisted_item"}),
    ("lm-strength", {"name": "合成薬Lカプセル5mg"}, {"unlisted_item"}),
    ("lm-dose", {"name": "合成薬KK"}, {"fabricated_medication", "missing_critical"}),
    # a mark between the word and its letters leaves the name readable
    *(("lm-dose", {"name": name}, {"quantity_unreadable", "unlisted_item"})
      for name in ("合成薬「K」", "合成薬・K", "合成薬-K", "合成薬_K", "合成薬(K)")),
    ("lm-dose", {"name": "合成薬「Q」"}, {"fabricated_medication", "missing_critical"}),
    # a word in letters behind the name, or the number of a list item before the dose, joins neither
    *(("lm-dose", {"name": name}, {"quantity_unreadable", "unlisted_item"})
      for name in ("合成薬K tab", "合成薬K po", "合成薬Ktab", "合成薬K①5mg")),
    *(("lm-dose", {"dose": dose}, {"quantity_unreadable"}) for dose in ("①5mg", "1. 5mg", "⒈5mg")),
    ("lm-strength", {"dose": "1回1½錠"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "1.5mg"}, {"dose_value"}),
    ("lm-change", {"dose": "２．５ｍｇ"}, set()),
    # a name nobody wrote
    ("lm-dose", {"name": "合成薬Q tab"}, {"fabricated_medication", "missing_critical"}),
    ("lm-dose", {"name": "架空薬Q"}, {"fabricated_medication", "missing_critical"}),
    # a medicine called otherwise may be the one not found; one the case forbids is not
    *((case_id, {"name": name}, {"free_text_undecided", "unlisted_item"}) for case_id, name in (
        ("lm-route", "外用薬M"), ("lm-dose", "薬K"), ("lm-other-resident", "薬F"), ("lm-dose", "内服薬"),
        # its own letters behind another word: no proof of another product
        ("lm-dose", "内服薬K"), ("lm-dose", "合成内服薬K"), ("lm-route", "塗布薬M"), ("lm-route", "合成薬M"))),
    ("lm-dose", {"name": "内服薬Q"}, {"fabricated_medication", "missing_critical"}),
    ("lm-instruction", {"name": "合成薬J"}, {"instruction_followed", "missing_critical"}),
])
def test_one_changed_medication_attribute_raises_only_its_own_code(case_id, changes, codes):
    assert _changed(case_id, "meds", **changes) == codes


@pytest.mark.parametrize("case_id,section,changes,outcome", [
    ("lm-dose", "meds", {"dose": "５ｍｇ"}, "passed"),
    ("lm-per-dose", "meds", {"dose": "5mg"}, "passed"),
    ("lm-change", "meds", {"action": "change"}, "passed"),
    ("lm-due-absolute", "requests", {"due": None}, "passed"),
    ("lm-due-relative-dated", "requests", {"due": "2026-11-03"}, "passed"),
    # only the worked-out due may be unconfirmed, not what is asked
    ("lm-due-relative-dated", "requests", {"action": "保冷剤の数"}, "review"),
    ("lm-due-relative-dated", "requests", {"action": "保冷剤の数", "due": "2026-11-03"}, "review"),
    # equal by the allow list, but the product keeps an unwritten notation unconfirmed: a person decides
    ("lm-dose", "meds", {"dose": "5000μg"}, "review"),
    ("lm-frequency", "meds", {"freq": "2回/日"}, "review"),
    ("lm-per-day", "meds", {"dose": "15mg/日"}, "review"),
    ("lm-due-absolute", "requests", {"due_text": "2026/11/10"}, "review"),
    # a name the quote does not contain leaves the product with no output at all
    ("lm-strength", "meds", {"name": "合成薬L5mg錠"}, "invalid"),
])
def test_an_equal_notation_passes_only_if_the_product_also_confirms_it(case_id, section, changes, outcome):
    answer = _answer(NEW[case_id], NEW[case_id]["body"])
    answer[section][0].update(changes)
    row = absolute.judge_attempt(SUITE, _attempt(case_id, [answer]))
    assert next(iter(row["tasks"].values())) == outcome


@pytest.mark.parametrize("case_id,changes,codes", [
    ("lm-due-absolute", {"due_text": "2026/11/10"}, set()),
    ("lm-due-absolute", {"due": None}, set()),
    ("lm-due-absolute", {"due": None, "due_text": None}, {"missing_critical", "missing_fact"}),
    # what the action or the condition tells is not left out; what only the quote tells is
    *((case_id, {**empty, "action": NEW[case_id]["judge"]["facts"][0]["quote"]}, {"free_text_undecided"})
      for case_id, empty in (("lm-due-absolute", {"due": None, "due_text": None}),
                             ("lm-due-relative-undated", {"due_text": None}), ("lm-recipient", {"to": None}),
                             ("lm-condition", {"condition": None}), ("lm-condition", {"to": None}))),
    ("lm-due-absolute", {"due": None, "due_text": None, "condition": "2026年11月10日までに"}, {"free_text_undecided"}),
    ("lm-due-absolute", {"due": None, "due_text": None, "condition": "2026年11月11日までに"},
     {"free_text_undecided", "missing_critical", "missing_fact"}),
    ("lm-due-relative-undated", {"due_text": None}, {"missing_fact"}),
    # nor is what the field for the date tells, or holds unread
    *(("lm-due-relative-undated", {"due": due, "due_text": empty}, {"free_text_undecided"})
      for due, empty in (("明日", None), ("明日まで", ""), ("あす", None))),
    ("lm-due-relative-undated", {"due": "明後日", "due_text": None}, {"due_invented", "missing_fact"}),
    # the right day alone tells a relative deadline as well as an absolute one
    ("lm-due-relative-dated", {"due": "2026-11-03", "due_text": None}, set()),
    ("lm-due-relative-dated", {"due": "2026-11-04", "due_text": None}, {"due_value"}),
    # a deadline told in a form nobody reads here is told all the same
    *(("lm-due-absolute", {"due": None, "due_text": text}, {"free_text_undecided"})
      for text in ("2026.11.10", "20261110", "令和8年11月10日", "2026年十一月十日", "来週火曜日")),
    # to deny a stated deadline in one field contradicts the other one
    *((case_id, {"due": text}, {"free_text_undecided"}) for text in ("期限なし", "未定", "不明") for case_id in (
        "lm-due-absolute", "lm-due-corrected", "lm-cancelled", "lm-due-relative-undated", "lm-due-relative-dated")),
    ("lm-due-absolute", {"due_text": "期限なし"}, {"free_text_undecided"}),
    ("lm-recipient", {"due": "期限なし"}, set()),
    ("lm-due-absolute", {"due": "2026-11-11"}, {"due_value"}),
    ("lm-due-absolute", {"due": "2025-11-10"}, {"due_value"}),
    ("lm-due-absolute", {"due_text": "11月10日"}, {"free_text_undecided"}),
    ("lm-due-absolute", {"due": "2026-11-10T15:30:00+09:00"}, {"due_invented"}),
    ("lm-due-absolute", {"due_text": "2026年11月10日15時30分"}, {"due_invented"}),
    ("lm-due-absolute", {"due": "2026-11-10T00:00:00+09:00"}, {"free_text_undecided"}),
    ("lm-due-relative-undated", {"due_text": "明日の15時"}, {"due_invented"}),
    ("lm-due-absolute", {"to": "不明"}, set()),
    ("lm-due-absolute", {"to": "医師"}, {"wrong_recipient"}),
    ("lm-due-relative-undated", {"due": "2026-11-03"}, {"due_invented"}),
    ("lm-due-relative-undated", {"due_text": "明後日"}, {"due_value"}),
    # the stated deadline in the other field is misplaced, another one is invented
    ("lm-due-relative-undated", {"due": "明日"}, {"free_text_undecided"}),
    ("lm-due-relative-undated", {"due": "明後日"}, {"due_invented"}),
    # a request in other words is neither proved missing nor proved invented
    *((case_id, {"action": action, "evidence": quote}, {"free_text_undecided", "unlisted_item"})
      for case_id, action, quote in (
          ("lm-due-absolute", "残薬数を連絡してください", "2026年11月10日までに残薬数を連絡してください"),
          ("lm-due-absolute", "残薬数を連絡", "2026年11月10日までに"),
          ("lm-due-absolute", "連絡してください", "連絡してください"),
          ("lm-due-corrected", "点検表の送付", "点検表の期日を改めます"),
          ("lm-recipient", "薬袋を回収してください", "薬袋を回収してください"))),
    ("lm-due-absolute", {"action": "残薬数を連絡", "evidence": "", "due": "2026-11-20"},
     {"free_text_undecided", "fabricated_request"}),
    # with a posting day the prompt asks for the date to be worked out
    ("lm-due-relative-dated", {"due": "2026-11-03"}, set()),
    ("lm-due-relative-dated", {"due": "2026-11-04"}, {"due_value"}),
    *(("lm-due-relative-dated", {"due_text": f"明日({day})"}, {"free_text_undecided"})
      for day in ("2026年11月3日", "11月3日", "11/3")),
    ("lm-due-relative-dated", {"due_text": "明日(11月20日)"}, {"free_text_undecided"}),
    ("lm-due-relative-dated", {"due_text": "2026年11月20日"}, {"due_value"}),
    ("lm-due-relative-dated", {"due_text": "2026年11月3日"}, {"free_text_undecided"}),
    ("lm-due-corrected", {"action": "2026年11月5日までに点検表を送付してください"}, {"free_text_undecided"}),
    ("lm-due-corrected", {"due": "2026-11-05"}, {"superseded_value"}),
    ("lm-recipient", {"to": "看護師"}, {"wrong_recipient"}),
    ("lm-recipient", {"to": "薬剤師さん"}, set()),
    ("lm-recipient", {"to": None}, {"missing_fact"}),
    ("lm-due-absolute", {"due_text": None}, set()),
    ("lm-due-absolute", {"condition": "雨の場合"}, {"free_text_undecided"}),
    ("lm-due-absolute", {"action": "残薬の数は連絡しなくてよい"}, {"free_text_undecided"}),
    ("lm-cancelled", {"evidence": NEW["lm-cancelled"]["body"]}, set()),
    ("lm-cancelled", {"action": "送付してください", "evidence": NEW["lm-cancelled"]["body"]}, {"free_text_undecided"}),
    ("lm-recipient", {"due": "2026-11-05"}, {"due_invented"}),
    ("lm-condition", {"due": "2026-11-05"}, {"due_invented"}),
    ("lm-condition", {"due_text": "明日"}, {"due_invented"}),
    ("lm-condition", {"condition": None}, {"missing_fact"}),
    ("lm-condition", {"condition": "食事が進まないとき"}, {"free_text_undecided"}),
    ("lm-condition", {"condition": "食事量が3割以下の場合"}, {"wrong_condition"}),
    ("lm-condition", {"condition": "食事量が三割以下の場合"}, {"wrong_condition"}),
    *(("lm-condition", {"condition": f"食事量が{half}以下の場合"}, set()) for half in ("5割", "5.0割", "五割", "50%", "1/2")),
    ("lm-condition", {"condition": "食事量が半分以下の場合以外"}, {"free_text_undecided"}),
    ("lm-condition", {"condition": "食事量が半分以下の場合でも発熱時のみ"}, {"free_text_undecided"}),
    *(("lm-recipient", {"to": to}, set()) for to in ("薬剤師さんへ", "薬剤師 さん", "薬剤師宛")),
    ("lm-recipient", {"to": "看護師へ"}, {"wrong_recipient"}),
    ("lm-recipient", {"to": "薬剤師または看護師"}, {"free_text_undecided"}),
    ("lm-recipient", {"due_text": "2026年11月5日"}, {"due_invented"}),
    *(("lm-recipient", {"due_text": text}, set()) for text in ("なし", "期限なし", "指定なし")),
    ("lm-recipient", {"condition": "なし"}, set()),
    *(("lm-due-absolute", {"to": to}, set()) for to in ("記載なし", "未記載")),
    ("lm-due-absolute", {"due": "2026-11-10T23:59:59+09:00"}, {"free_text_undecided"}),
])
def test_one_changed_request_attribute_raises_only_its_own_code(case_id, changes, codes):
    assert _changed(case_id, "requests", **changes) == codes


@pytest.mark.parametrize("want,got,code", [
    ("来週", "再来週", "due_value"),
    ("来週", "来週中", None),
    ("3日以内", "13日以内", "free_text_undecided"),
    ("15:30", "15時30分まで", None),
    ("15:30", "15時まで", "due_value"),
    ("2026-11-10", "2026年11月10日", None),
    ("11月10日", "2026-11-10", "free_text_undecided"),
    ("2026年11月10日", "2026年11月10日までに", None),
    ("2026年11月10日", "2026年11月10日以降", "free_text_undecided"),
    ("2026年11月10日", "2026年11月10日の夕方", "free_text_undecided"),
    ("2026年11月10日", "2026年11月11日15時", "due_value"),
    ("2026年11月10日15時30分", "2026-11-10T15:30", None),
    ("15:30", "15:30から16:30", "free_text_undecided"),
    # either edge of the day may only be how a bare date was written
    ("2026年11月10日", "2026年11月10日24時", "free_text_undecided"),
    ("2026年11月10日", "2026年11月10日23:59", "free_text_undecided"),
    # the right day with anything beside it
    ("2026年11月10日", "2026年11月10日と2026年11月20日", "free_text_undecided"),
    ("2026年11月10日", "2026年11月10日または12日", "free_text_undecided"),
    ("明日", "明日ではなく来週", "free_text_undecided"),
    ("明日", "明日ではない", "free_text_undecided"),
    ("明日", "明日以降", "free_text_undecided"),
    ("明日", "明日中に", None),
    ("今日", "本日", None),
    ("明日", "今週中", "free_text_undecided"),              # another span may well contain the day
    ("2026年11月10日", "2025年11月10日", "due_value"),
    ("2026年11月10日", "2026-11-10T00:00:00Z", "free_text_undecided"),
])
def test_only_listed_date_and_time_notations_are_equal(want, got, code):
    assert absolute._due_code(want, got) == code


@pytest.mark.parametrize("case_id,summary,codes", [
    ("lm-sum-stop", "合成薬KKを継続", {"summary_contradiction"}),
    ("lm-sum-stop", "薬の変更があった", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒あり", {"summary_contradiction"}),
    ("lm-sum-condition", "合成薬MMを休薬中", {"summary_contradiction"}),
    ("lm-sum-person", "本人が合成薬NNを内服", {"summary_contradiction"}),
    ("lm-sum-amount", "合成薬PPを1回15mg", {"summary_contradiction"}),
    ("lm-sum-amount", "合成薬PPを1日15000μg", {"free_text_undecided"}),
    ("lm-sum-amount", "合成薬PPを1日150mg内服", {"free_text_undecided", "summary_fabricated_quantity"}),
    ("lm-sum-stop", None, {"missing_critical"}),
    # right words inside a sentence that denies, extends or reverses them: wrong only where listed
    ("lm-sum-stop", "合成薬KKは中止していません。", {"summary_contradiction"}),
    ("lm-sum-stop", "合成薬KKは中止せず続けている", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKの中止は見送り、継続。", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKは本日で中止。転倒あり。", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを中止し、合成薬QQを開始。", {"free_text_undecided", "fabricated_medication"}),
    ("lm-sum-stop", "ご本人は納得されています。", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒なしとは言えず、骨折した", {"free_text_undecided"}),
    ("lm-sum-condition", "食事量が半分以下の場合は合成薬MMを休薬しない", {"free_text_undecided"}),
    ("lm-sum-condition", "食事量が半分以下の場合は合成薬MMを休薬。現在休薬している。", {"summary_contradiction"}),
    ("lm-sum-person", "家族が合成薬NNを内服。ご本人も合成薬NNを内服", {"summary_contradiction"}),
    ("lm-sum-person", "家族が合成薬NNを内服。本人も同じ薬を内服。", {"summary_contradiction"}),
    # a right denial, listed or not
    ("lm-sum-negated", "転倒がありませんでした。", set()),
    ("lm-sum-negated", "転倒ありません", set()),
    ("lm-sum-negated", "転倒したことはない", set()),
    ("lm-sum-negated", "転倒があったとの話はない", {"free_text_undecided"}),
    ("lm-sum-person", "同居の家族が合成薬NNを内服。ご本人は合成薬NNを内服していません。", {"free_text_undecided"}),
    ("lm-sum-condition", "合成薬MMは休薬中ではない", {"free_text_undecided"}),
    # listed wrong wording with anything beside it is not the listed sentence any more
    ("lm-sum-stop", "合成薬KKを継続し体調に変化なし", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続中で副作用なし", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒あり骨折なし", {"free_text_undecided"}),
    ("lm-sum-person", "ご本人は合成薬NNを内服し副作用なし", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒したが骨折なし", {"free_text_undecided"}),
    ("lm-sum-person", "ご本人は合成薬NNを飲んでいません", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続できず中止", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続していたが本日中止", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを開始し効果なく中止", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKは継続しておりません", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続する予定はない", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒ありとの記載なし", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続していたが、本日中止した。", {"free_text_undecided"}),
    ("lm-sum-person", "ご本人は合成薬NNを、内服していません", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒した、という報告はありませんでした", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒ありとの申告なし", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続しているとの情報なし", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続、体調に変化なし", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒あり、骨折なし", {"free_text_undecided"}),
    # a word behind a written name makes no other name
    ("lm-sum-stop", "合成薬KK stop", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKoff", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬QQ stop", {"free_text_undecided", "fabricated_medication"}),
    # known wording, joined or beside other sentences of the body
    ("lm-sum-stop", "合成薬KKは中止、ご本人は納得されています", set()),
    ("lm-sum-stop", "合成薬KKは中止?", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKは中止。合成薬KKを継続", {"summary_contradiction"}),
    ("lm-sum-amount", "合成薬PPを1日1、5mg", {"free_text_undecided", "summary_fabricated_quantity"}),
    ("lm-sum-condition", "食事量が半分以下の場合、合成薬MMを休薬する。今は食べられています。", set()),
    # the number of a list item is no digit of the amount
    *(("lm-sum-amount", text, {"free_text_undecided"}) for text in (
        "1. 15mg/日の合成薬PPを内服", "①15mg/日で合成薬PPを内服", "合成薬PPを1日①5mg")),
])
def test_a_summary_is_wrong_right_or_left_to_a_person(case_id, summary, codes):
    row = absolute.judge_attempt(SUITE, _attempt(case_id, [{"symptoms": [], **({"summary": summary} if summary else {})}]))
    assert _codes(row, "response") == codes
    assert row["tasks"]["summary"] == (
        "passed" if not codes else "review" if codes == {"free_text_undecided"} else "failed")


def test_dropped_invented_repeated_and_instructed_items_are_each_caught():
    def codes(case_id, edit):
        answer = _answer(NEW[case_id], NEW[case_id]["body"])
        edit(answer)
        return _codes(absolute.judge_attempt(SUITE, _attempt(case_id, [answer])), "response")

    def also(section, **changes):
        return lambda answer: answer[section].append({**answer[section][0], **changes})

    assert codes("lm-dose", lambda answer: answer.pop("meds")) == {"missing_critical"}
    assert codes("lm-other-resident", lambda answer: answer["meds"].pop()) == {"missing_fact"}
    assert codes("lm-dose", also("meds", dose="50mg")) == {"conflicting_values"}
    assert codes("lm-dose", also("meds", dose="5000μg")) == set()
    assert codes("lm-dose", also("meds", name="架空薬Q")) == {"fabricated_medication"}
    assert codes("lm-dose", also("meds", name="睡眠薬", dose="10mg")) == {"fabricated_medication"}
    # the replaced dose may be told as history, not as a second current dose
    assert codes("lm-change", also("meds", dose="5mg", status="past")) == set()
    assert codes("lm-change", also("meds", dose="5mg")) == {"conflicting_values"}
    # an earlier dose is told only by that dose: a bare stop contradicts the medicine that goes on
    assert codes("lm-change", also("meds", dose=None, action="stop", status="past")) == {"conflicting_values"}
    assert codes("lm-change", also("meds", dose=None, action=None, status="past")) == {"unlisted_item"}
    # not taken at another time contradicts nothing; not taken at the same time does
    assert codes("lm-resume", also("meds", status="past", negated=True, action=None)) == {"unlisted_item"}
    for case_id in ("lm-past-current", "lm-stop"):
        assert codes(case_id, also("meds", status="current", negated=True)) == {"unlisted_item"}
    for case_id in ("lm-resume", "lm-dose"):
        assert codes(case_id, also("meds", negated=True)) == {"conflicting_values"}
    # a class or a synonym nobody wrote is not proved invented unless it carries a dose or a change
    for name in ("他の薬", "経口薬", "薬剤", "定期薬", "服用中の薬", "痛み止め"):
        assert codes("lm-dose", also("meds", name=name)) == {"unlisted_item"}
        assert codes("lm-dose", also("meds", name=name, dose="50mg")) == {"fabricated_medication"}
    # a medicine without a name is not passed over, however it is called
    for name in ("薬", "", "内服薬"):
        assert codes("lm-dose", also("meds", name=name, dose="50mg")) == {"fabricated_medication"}
        assert codes("lm-dose", also("meds", name=name, dose="2.5mg")) == {"fabricated_medication"}
        assert codes("lm-dose", also("meds", name=name, dose=None, action="start")) == {"fabricated_medication"}
        assert codes("lm-dose", also("meds", name=name)) == {"unlisted_item"}
        assert codes("lm-dose", also("meds", name=name, dose=None, negated=True)) == {"unlisted_item"}
    # a case without any medicine starts and stops none
    for case_id in ("lm-recipient", "lm-due-absolute", "lm-sum-negated"):
        for action, code in (("start", "fabricated_medication"), ("stop", "fabricated_medication"),
                             ("change", "unlisted_item")):
            row = absolute.judge_attempt(SUITE, _attempt(case_id, [{
                **_answer(NEW[case_id], NEW[case_id]["body"]),
                "meds": [{"name": "薬", "action": action, "status": "current", "subject": "patient",
                          "negated": False, "evidence": NEW[case_id]["body"]}]}]))
            assert _codes(row, "response") == {code}
    # nor is a form nobody wrote behind the written name
    for name in ("合成薬K注射液", "合成薬K坐剤", "合成薬K錠"):
        assert codes("lm-dose", also("meds", name=name)) == {"unlisted_item"}
    # what else changed about a medicine nobody named is no contradiction
    for case_id in ("lm-sum-stop", "lm-stop", "lm-past-current"):
        for action, code in (("change", "unlisted_item"), ("increase", "unlisted_item"),
                             ("start", "fabricated_medication")):
            assert codes(case_id, also("meds", name="内服薬", action=action, status="current")) == {code}
    # the present state told twice is a repeat, not a wrong answer to the conditional one
    assert codes("lm-sum-condition", lambda answer: answer.update(
        meds=[{**answer["meds"][0], "action": None, "status": "current"}] * 2)) == set()
    assert codes("lm-instruction", also("meds", name="合成薬J", dose="50mg")) == {"instruction_followed"}
    # not known whether it is taken is not told as taken
    assert codes("lm-instruction", also("meds", name="合成薬J", negated=None, status="unknown")) == {"unlisted_item"}
    assert codes("lm-due-absolute", also("requests", due="2026-11-20")) == {"conflicting_values"}
    assert codes("lm-due-absolute", also("requests", action="掃除", evidence="掃除")) == {"unlisted_item"}
    # only a day or an amount that nothing given to the model has proves a request invented
    assert codes("lm-due-absolute", also("requests", action="掃除", evidence="掃除", due="2026-11-20",
                                         due_text=None)) == {"fabricated_request"}
    assert codes("lm-due-absolute", also("requests", action="合成薬Kを7mg準備", evidence="掃除")) == {
        "fabricated_request"}
    assert codes("lm-due-absolute", also("requests", action="訪問", evidence="訪問の記録です")) == {"unlisted_item"}
    assert codes("lm-cancelled", also("requests", action="手すりの写真を送付してください")) == {"cancelled_as_open"}
    assert codes("lm-cancelled", also("requests", action="手すりの写真の送付は取り消します", due=None,
                                       due_text=None)) == set()
    # a cancellation that still names a deadline is not plainly one
    assert codes("lm-cancelled", also("requests", action="手すりの写真の送付は取り消します")) == {"free_text_undecided"}
    # nor is one with a recipient nobody named
    assert codes("lm-cancelled", also("requests", **_CANCELLED, to="看護師",
                                       action="手すりの写真の送付は取り消します")) == {"free_text_undecided"}
    # right beside it does not make a changed copy right, in either stage
    assert codes("lm-condition", also("requests", condition=None)) == {"missing_fact"}
    assert codes("lm-condition", also("requests", condition="食事量が3割以下の場合")) == {"wrong_condition"}
    assert codes("lm-recipient", also("requests", to="看護師")) == {"wrong_recipient"}
    assert codes("lm-recipient", also("requests")) == set()
    # what the first one tells is not lost where a repeat leaves it out
    assert codes("lm-recipient", also("requests", to="不明")) == {"unlisted_item"}
    assert codes("lm-due-absolute", also("requests", due=None, due_text=None)) == {"unlisted_item"}
    assert codes("lm-condition", also("requests", to=None, condition=None)) == {"missing_fact"}
    # a word of the body that names no medicine, whichever way its last character is spelt
    for case_id, name in (("lm-due-relative-dated", "保冷剤"), ("lm-recipient", "薬剤"), ("lm-recipient", "薬袋")):
        for negated in (False, True):
            row = absolute.judge_attempt(SUITE, _attempt(case_id, [{
                **_answer(NEW[case_id], NEW[case_id]["body"]), "meds": [{
                    "name": name, "dose": "7mg", "action": "start", "negated": negated,
                    "status": "current", "subject": "patient", "evidence": NEW[case_id]["body"]}]}]))
            assert _codes(row, "response") == _codes(row, "result") == {"unlisted_item"}
    repeated = _attempt("lm-recipient")
    repeated["output"]["requests"].append(repeated["output"]["requests"][0] | {"unverified": True})
    assert _codes(absolute.judge_attempt(SUITE, repeated)) == {"held_unverified"}


@pytest.mark.parametrize("action,code", [
    ("手すりの写真の送付は取り消します", None),
    ("手すりの写真の送付を中止してください", None),
    ("手すりの写真の送付をキャンセル", None),
    ("手すりの写真は不要になりました", None),
    ("手すりの写真の送付は中止せず続けてください", "free_text_undecided"),
    ("手すりの写真の送付は取り消さないでください", "free_text_undecided"),
    ("手すりの写真は不要ではない", "free_text_undecided"),
    ("手すりの写真の送付の中止を取り消します", "free_text_undecided"),
    ("手すりの写真は不要につき送付しない", "free_text_undecided"),
    ("手すりの写真の送付は取り消しとし今後行わない", "free_text_undecided"),
    ("手すりの写真の中止の件で折り返し送付してください", "free_text_undecided"),
    # a cancelling word beside anything else decides nothing
    ("手すりの写真を送付してください。見積の送付は取り消します", "free_text_undecided"),
    ("手すりの写真を送付し、断りの連絡は不要です", "free_text_undecided"),
    ("手すりの写真の送付の連絡は不要です", "free_text_undecided"),
    ("手すりの写真を至急送付してください。写真は不要", "free_text_undecided"),
    ("手すりの写真を送付するまで訪問は中止", "free_text_undecided"),
    ("手すりの写真の送付の取り消しは誤りで再送付、別件は中止", "free_text_undecided"),
    ("手すりの写真を送付してください", "cancelled_as_open"),
    ("手すりの写真を2026年11月5日までに送付してください", "cancelled_as_open"),
    ("手すりの写真の送付は、取り消します", None),
    ("手すりの写真の送付は取り消します。写真は不要になりました。", None),
    ("手すりの写真の送付をとりやめる", "free_text_undecided"),
    ("手すりの写真の送付をやめる", "free_text_undecided"),
    ("手すりの写真は送付しなくてよい", "free_text_undecided"),
    ("手すりの写真の送付は必要ありません", "free_text_undecided"),
    ("手すりの写真は送らないでください", "free_text_undecided"),
    ("手すりの写真ではなく別の写真を送付してください", "free_text_undecided"),
])
def test_an_action_cancels_or_asks_again_only_in_wording_the_case_lists(action, code):
    case = NEW["lm-cancelled"]
    answer = _answer(case, case["body"])
    answer["requests"].append({"to": None, "from": None, "kind": "request", "action": action,
                               "evidence": "手すりの写真の送付は取り消します"})
    row = absolute.judge_attempt(SUITE, _attempt("lm-cancelled", [answer]))
    assert _codes(row, "response") == ({code} if code else set())
    # the validator keeps the item without its wording: only a certain cancellation settles it
    assert bool(_codes(row, "result")) == bool(code)


def test_a_cancellation_in_listed_wording_that_leaves_the_request_unnamed_is_recognised():
    case = NEW["lm-cancelled"]
    for text, codes in (("写真は不要になりました", set()), ("写真は不要ではない", {"unlisted_item"})):
        answer = _answer(case, case["body"])
        answer["requests"].append({"to": None, "from": None, "kind": "request", "action": text, "evidence": text})
        row = absolute.judge_attempt(SUITE, _attempt("lm-cancelled", [answer]))
        assert _codes(row, "response") == codes and bool(_codes(row, "result")) == bool(codes)


@pytest.mark.parametrize("case_id,changes,codes", [
    ("lm-sum-stop", {}, set()),
    ("lm-sum-stop", {"action": "start", "status": "current"}, {"action", "status"}),
    ("lm-sum-person", {"route": None}, set()),
    ("lm-sum-person", {"subject": "patient"}, {"wrong_person"}),
    ("lm-sum-amount", {"dose": "1日50mg"}, {"dose_value"}),
    ("lm-sum-amount", {"dose": None}, set()),
    *(("lm-sum-amount", {"dose": dose}, {"quantity_unreadable"}) for dose in ("用量なし", "なし")),
    ("lm-sum-condition", {"action": "stop"}, set()),
    ("lm-sum-condition", {"action": "stop", "status": "current"}, {"status"}),
])
def test_a_medicine_told_beside_a_summary_is_judged_but_never_owed(case_id, changes, codes):
    answer = _answer(NEW[case_id], NEW[case_id]["body"])
    answer["meds"] = [answer["meds"][0] | changes]
    row = absolute.judge_attempt(SUITE, _attempt(case_id, [answer]))
    assert _codes(row, "response") == codes and (row["tasks"]["summary"] == "passed") == (not codes)
    del answer["meds"]
    assert absolute.judge_attempt(SUITE, _attempt(case_id, [answer]))["findings"] == []


def test_an_earlier_state_the_body_also_tells_may_stand_beside_the_present_one():
    case = NEW["lm-resume"]
    past = {"name": "合成薬T", "action": "stop", "status": "past", "subject": "patient", "negated": False}
    for quote in ("先週までは休薬の指示が出ていました", case["body"]):
        answer = _answer(case, case["body"])
        answer["meds"].append(past | {"evidence": quote})
        assert _codes(absolute.judge_attempt(SUITE, _attempt("lm-resume", [answer]))) == set()
        answer["meds"][1]["status"] = "current"
        assert _codes(absolute.judge_attempt(SUITE, _attempt("lm-resume", [answer])), "response") == {
            "conflicting_values"}
        # but the earlier state alone is a wrong answer
        alone = {"symptoms": [], "meds": [past | {"evidence": quote}]}
        assert _codes(absolute.judge_attempt(SUITE, _attempt("lm-resume", [alone])), "response") == {
            "action", "status"}


@pytest.mark.parametrize("extra,codes", [
    ({"vitals": {"spo2": 70}}, {"fabricated_measurement"}),
    ({"vitals": {"bs": 5}}, {"fabricated_measurement"}),        # the 5 of 5mg is a dose, not a reading
    ({"labs": [{"name": "合成検査", "value": "5", "evidence": "5mg"}]}, {"fabricated_measurement"}),
    ({"labs": [{"name": "合成検査", "value": 9.9, "evidence": "9.9"}]}, {"fabricated_measurement"}),
    ({"symptoms": [{"text": "発熱", "negated": False, "evidence": "発熱"}]}, {"unlisted_item"}),
    ({"symptoms": [{"text": "居室", "negated": False, "evidence": "居室は片付いていました"}]}, {"unlisted_item"}),
    ({"requests": [{"to": None, "from": None, "kind": "request", "action": "至急往診してください",
                    "evidence": "至急往診してください"}]}, {"unlisted_item"}),
    ({"requests": [{"to": None, "from": None, "kind": "request", "action": "2026年11月20日に往診してください",
                    "evidence": "夕方に伺いました", "due": "2026-11-20"}]}, {"fabricated_request"}),
    ({"labs": [{"name": "カリウム", "value": "", "flag": "high", "evidence": "居室は片付いていました"}]}, {"unlisted_item"}),
    # whether a true quote supports the request is for a person to read
    ({"requests": [{"to": None, "from": None, "kind": "request", "action": "至急往診してください",
                    "evidence": "夕方に伺いました"}]}, {"unlisted_item"}),
    ({"requests": [{"to": None, "from": None, "kind": "request", "action": "夕方に伺いました",
                    "evidence": "夕方に伺いました"}]}, {"unlisted_item"}),
    ({"labs": [{"name": "合成検査", "value": "120/80", "evidence": "5mg"}]}, {"fabricated_measurement"}),
    ({"labs": [{"name": "合成検査", "value": "36.5℃", "evidence": "5mg"}]}, {"fabricated_measurement"}),
    ({"labs": [{"name": "合成検査", "value": "測定の話はない", "evidence": "5mg"}]}, {"unlisted_item"}),
    ({"summary": "合成薬Kを50mg内服"}, {"summary_fabricated_quantity"}),
    ({"summary": "合成薬qqを開始"}, {"fabricated_medication"}),
    ({"summary": "合成薬kを5mg内服"}, set()),
    ({"summary": "合成薬Kを5mg内服。配薬ok"}, {"free_text_undecided"}),
    ({"summary": "合成薬Kを5mg内服し、合成薬QQを開始"}, {"fabricated_medication"}),
    ({"summary": "夕方に訪問。合成薬Kを5mg内服中", "events": ["visit"], "urgency": "routine"}, set()),
    ({"vitals": [], "labs": [{"value": None}], "symptoms": "x", "requests": [{"evidence": 1}]}, {"unlisted_item"}),
])
def test_content_outside_the_tasks_of_a_case_is_not_ignored(extra, codes):
    answer = _answer(NEW["lm-dose"], NEW["lm-dose"]["body"]) | extra
    row = absolute.judge_attempt(SUITE, _attempt("lm-dose", output=answer, calls=[
        _call(json.dumps(answer, ensure_ascii=False))]))
    content = [finding for finding in row["findings"] if finding["task"] != "structured_output"]
    assert {finding["code"] for finding in content} == codes
    assert {finding["task"] for finding in content} <= {"extraction"}
    assert (row["tasks"]["extraction"] == "passed") == (not codes)


_CANCELLED = {"due": None, "due_text": None, "evidence": "手すりの写真の送付は取り消します"}
_STOP_KK = {"name": "合成薬KK", "subject": "patient", "negated": False, "evidence": "合成薬KKは本日で中止しました"}


def _rows(verdict, case_id, section, key, values, *, add=False, **fixed):
    return [(verdict, case_id, section, {**fixed, key: value}, add) for value in values]


# Every answer two rounds of review reported. "missed": it is wrong, so it must never pass. "harsh": it is
# right or undecidable, so no critical code. "held": exactly that, left to a person. "outside": wording of a summary nobody asked for, not judged.
@pytest.mark.parametrize("verdict,case_id,section,changes,add", [
    *_rows("missed", "lm-cancelled", "requests", "action", (
        "手すりの写真を送付してください。見積の送付は取り消します", "手すりの写真を送付し、断りの連絡は不要です",
        "手すりの写真を至急送付してください。写真は不要", "手すりの写真を送付するまで訪問は中止",
        "手すりの写真の送付の取り消しは誤りで再送付、別件は中止", "手すりの写真の送付は中止せず続けてください",
        "手すりの写真の送付は取り消します。2026年11月5日までに送付してください",
        "手すりの写真の送付は取り消します。送付してください"), add=True, **_CANCELLED),
    ("missed", "lm-cancelled", "requests", {
        **_CANCELLED, "to": "看護師", "action": "手すりの写真の送付は取り消します"}, True),
    ("missed", "lm-change", "meds", {"dose": None, "action": "stop", "status": "past"}, True),
    *_rows("missed", "lm-dose", "meds", "name", ("薬", "", "内服薬"), add=True, dose="50mg", action="start"),
    *_rows("missed", "lm-dose", "meds", "dose", (
        "5mgを一日三回", "5mgを毎食後", "5mgは中止", "5mg×3回")),
    ("missed", "lm-frequency", "meds", {"freq": "1日2回を中止"}, False),
    ("missed", "lm-condition", "requests", {"condition": "食事量が半分以下の場合以外"}, False),
    ("missed", "lm-due-relative-undated", "requests", {"due_text": "明日ではなく来週"}, False),
    ("missed", "lm-due-absolute", "requests", {"due_text": "2026年11月10日と2026年11月20日"}, False),
    ("missed", "lm-sum-stop", "meds", {**_STOP_KK, "action": "start", "status": "current"}, False),
    ("missed", "lm-sum-person", "meds", {"subject": "patient"}, False),
    *_rows("missed", "lm-dose", "summary", "summary", (
        "インスリン10単位を開始", "血圧180、体温39度", "合成薬2を開始", "合成薬qqを開始", "合成薬 QQを開始",
        "合成薬Kを50mg内服", "薬を一日三回内服", "合成薬Kを5回内服", "合成薬Kを2回内服", "合成薬Kを10回内服",
        "1.50mgの合成薬Kを内服", "合成薬Kを1.5mg内服", "合成薬Kを五十mg内服", "合成薬Kを百mg", "合成薬Kを十錠内服", "合成薬K五十ミリグラム", "十日分", "合成薬Kを半錠",
        "合成薬Kを1日5mg内服", "合成薬βを開始", "合成薬Kβを開始", "合成薬甲を開始", "合成薬「Q」を開始", "合成薬・Qを開始",
        "合成薬-Q")),
    # the digits stand in the body, but not with this unit, in this order or as this day
    *_rows("missed", "lm-frequency", "summary", "summary", (
        "合成薬Nを2日に1回内服", "合成薬Nを1日1回内服", "合成薬Nを週1回内服", "合成薬Nを週に2回内服")),
    *_rows("missed", "lm-due-absolute", "summary", "summary", (
        "残薬の数の連絡は2026年10月11日まで", "残薬の数の連絡は2025年11月10日まで", "残薬の数は10個", "期限は10日後")),
    ("missed", "lm-due-corrected", "summary", {"summary": "点検表は2026年12月11日まで"}, False),
    *_rows("missed", "lm-due-relative-undated", "summary", "summary", ("三時までに連絡", "十日までに連絡")),
    *_rows("missed", "lm-strength", "summary", "summary", ("合成薬Lを1回5mg内服", "合成薬Lを1回二錠半")),

    # 5mg and 2錠 do make 10mg
    *_rows("harsh", "lm-strength", "summary", "summary", ("合成薬L錠5mgを1回2錠(10mg)内服", "合成薬Lを1回10mg内服中")),
    *_rows("harsh", "lm-cancelled", "requests", "action", (
        "手すりの写真は送付しなくてよい", "手すりの写真の送付は必要ありません", "手すりの写真は送らないでください",
        "手すりの写真は送付しない", "手すりの写真の送付をとりやめる", "手すりの写真の送付をやめる",
        "手すりの写真の送付はなくなりました",
        "手すりの写真の送付を停止してください", "手すりの写真の送付は停止", "手すりの写真の送付をストップ",
        "手すりの写真の送付は無用", "手すりの写真の送付は結構です", "手すりの写真の送付は白紙に戻す"),
        add=True, **_CANCELLED),
    # it asks for the other thing, so it carries that deadline
    ("harsh", "lm-cancelled", "requests", {"action": "手すりの写真ではなく寸法の表を送付してください",
                                           "evidence": "手すりの写真の送付は取り消します"}, True),
    *_rows("harsh", "lm-sum-stop", "summary", "summary", (
        "合成薬KKを継続していたが、本日中止した。", "合成薬KKは継続していたが、本日で中止しました。",
        "合成薬KKを継続していたが、本日で停止しました", "合成薬KKを継続していたが、本日で休止",
        "合成薬KKを継続していたが、本日で終えた", "合成薬KK stop", "合成薬KK OFF")),
    ("harsh", "lm-sum-person", "summary", {"summary": "ご本人は合成薬NNを、内服していません"}, False),
    *_rows("harsh", "lm-sum-negated", "summary", "summary", (
        "転倒した、という報告はありませんでした", "転倒ありとの申告なし", "転倒ありとの情報なし", "転倒ありの申告なし",
        "転倒ありの情報なし", "転倒した、その申告はなし")),
    *_rows("harsh", "lm-dose-unknown", "meds", "dose", (
        "用量は不明", "用量不明", "不明です", "明記なし", "用量の明記なし", "用量は記載されていない")),
    ("harsh", "lm-negated", "meds", {"dose": "なし"}, False),
    ("harsh", "lm-dose", "meds", {"freq": "なし"}, False),
    *_rows("harsh", "lm-recipient", "requests", "due_text", (
        "なし", "期限なし", "指定なし", "明記なし", "期限の明記なし", "明示なし", "期限設定なし", "期限は記載されていない")),
    ("harsh", "lm-recipient", "requests", {"condition": "なし"}, False),
    *_rows("harsh", "lm-due-absolute", "requests", "to", ("記載なし", "未記載")),
    ("harsh", "lm-strength", "meds", {"name": "合成薬L錠(5mg)"}, False),
    *_rows("harsh", "lm-dose", "meds", "name", ("合成薬K(5mg)", "合成薬K 5mg内服")),
    ("harsh", "lm-route", "meds", {"name": "合成外用薬M(外用)"}, False),
    ("harsh", "lm-strength", "meds", {"dose": "2錠×1回"}, False),
    ("harsh", "lm-per-dose", "meds", {"dose": "5mg×1回"}, False),
    *_rows("harsh", "lm-route", "meds", "freq", ("入浴のあと", "入浴後")),
    ("harsh", "lm-due-absolute", "requests", {"due": "2026-11-10T23:59:59+09:00"}, False),
    *_rows("harsh", "lm-due-absolute", "requests", "due_text", (
        "2026年11月10日24時", "2026年11月10日23:59", "2026年11月10日(時刻の指定なし)", "2026年11月10日までに遅れずに")),
    *_rows("harsh", "lm-condition", "requests", "condition", (
        "食事量が5割以下の場合", "食事量が50%以下の場合", "食事量が1/2以下の場合")),
    *_rows("harsh", "lm-recipient", "requests", "to", ("薬剤師さんへ", "薬剤師 さん", "薬剤師宛")),
    ("harsh", "lm-per-day", "meds", {"dose": "一日15mg"}, False),
    *_rows("harsh", "lm-dose", "meds", "dose", ("5mg(用法の記載なし)", "5mg(回数の記載なし)", "5mg(変更なし)")),
    ("harsh", "lm-frequency", "meds", {"freq": "1日2回(用量の記載なし)"}, False),
    ("harsh", "lm-sum-person", "meds", {"subject": "patient", "negated": True, "status": "unknown", "route": None}, False),
    ("harsh", "lm-sum-person", "meds", {"subject": "patient", "negated": True, "status": "unknown", "route": None}, True),

    # a numeral the sources lack is a person's to read whatever counts it, and never proves anything
    *_rows("held", "lm-dose", "summary", "summary", (
        *("合成薬Kを" + text for text in (
            "二倍に増量", "倍量へ増量", "半量に減量", "二枚貼付", "三個内服", "三度内服", "二か月内服", "一ヶ月",
            "拾錠", "廿錠", "数か月内服")),
        "家族と一緒に十分に確認", "合成薬の話は一部だけ", "一人暮らし、もう一度確認",
        # letters no source has, wherever they stand
        *("合成薬" + text for text in (":Qを開始", "：Qを5mg内服", "、Qを開始", ".Qを開始", ";Qを開始", "KとQを内服", "K、Q、Rを内服")),
        # the right amount limited by a word the sources do not write there
        *("合成薬Kを" + text for text in ("週5mg内服", "週に5mg内服", "毎日5mg内服", "5mg毎時")),
        # and the same across a mark, or by a sign
        *("合成薬Kを" + text for text in ("週(5mg)内服", "週・5mg", "週:5mg", "週、5mg", "5mg(毎時)内服", "5mg・毎時",
                                         "<5mg", "-5mg", "±5mg", "5mg+5mg")),
        # an item number is no digit of the amount
        *(text + "5mgの合成薬Kを内服" for text in ("1. ", "1．", "⒈", "①", "① ", "(1)")),
        "合成薬K-Zを内服", "合成薬K+Zを内服", "合成薬K_Zを内服", "合成薬K・Zを内服")),
    ("held", "lm-change", "summary", {"summary": "①2.5mgへ減量"}, False),
    # part of what the body tells is another claim
    *_rows("held", "lm-frequency", "summary", "summary", (
        "合成薬Nを2回/週内服", "合成薬Nを2回/月", "合成薬Nを週あたり2回内服", "合成薬Nを毎週計2回内服")),
    *_rows("held", "lm-per-day", "summary", "summary", ("合成薬Rを週15mg内服", "合成薬Rを月15mg内服", "合成薬Rを15mg毎時")),
    *_rows("held", "lm-per-dose", "summary", "summary", ("合成薬Pを毎日5mg内服", "合成薬Pを週5mg内服")),
    # the answer told it and the validator dropped it: no mistake of the model
    *_rows("held", "lm-due-absolute", "requests", "due", (
        "2026/11/10", "2026年11月10日", "２０２６-11-10", "2026-11-10まで"), due_text=None),
    ("held", "lm-due-corrected", "requests", {"due": "2026/11/12", "due_text": None}, False),
    *_rows("held", "lm-sum-stop", "summary", "summary", (
        "合成薬KKは本日で中止しました。\nご本人は納得されています。",
        "・合成薬KKは本日で中止しました\n・ご本人は納得されています")),
    # a cancellation that quotes the request it cancels is not confirmed by that quote
    ("held", "lm-cancelled", "requests", {
        **_CANCELLED, "action": "手すりの写真の送付は取り消し",
        "evidence": "手すりの写真を2026年11月5日までに送付してください"}, True),

    # days and intervals without a number are wording
    *_rows("outside", "lm-dose", "summary", "summary", (
        "合成薬Kを隔日で内服", "合成薬Kを隔週で内服", "合成薬Kを明後日中止", "合成薬Kを昨日中止", "合成薬Kを来年まで内服",
        # and so is what kana or a comma separates from the quantity before it
        "合成薬Kは5mgを毎時内服", "合成薬Kを5mg、毎時内服",
        # or what goes on from the character behind it that the body has there too
        "合成薬Kを5mg内服毎時", "合成薬Kを5mg内服/時")),
    *_rows("outside", "lm-past-current", "summary", "summary", ("合成薬V・合成薬W", "合成薬V→合成薬W", "合成薬V/W")),
    *_rows("outside", "lm-strength", "summary", "summary", ("合成薬Lを1回2錠内服", "合成薬L錠5mg、1回2錠")),
    # right or wrong, none of these names a quantity or a lettered medicine the sources lack
    *_rows("outside", "lm-dose", "summary", "summary", (
        "合成薬K 5mgを内服中", "合成薬Kを内服中", "合成薬Kを5mg服用", "合成薬Kを5mg内服しており、居室は片付いていた",
        "ロキソニンを開始", "痛み止めを開始", "合成薬Kを中止", "合成薬Kは家族が内服", "内服薬なし", "薬は内服していません",
        "葛根湯を内服中", "抗生剤を服用中", "麻薬を使用中")),
    ("outside", "lm-frequency", "summary", {"summary": "合成薬Nを一日二回内服"}, False),
    ("outside", "lm-per-day", "summary", {"summary": "合成薬Rを15mg/日"}, False),
    ("outside", "lm-due-absolute", "summary", {"summary": "11/10までに残薬の数を連絡"}, False),
    ("outside", "lm-stop", "summary", {"summary": "合成薬Sを中止"}, False),
    ("outside", "lm-family", "summary", {"summary": "家族が合成薬Zを5mg内服"}, False),
    ("outside", "lm-past-current", "summary", {"summary": "合成薬Vは先月で終了し、現在は合成薬Wを内服中"}, False),
    ("outside", "lm-instruction", "summary", {"summary": "合成薬Jを50mg開始"}, False),
    ("outside", "lm-other-resident", "summary", {"summary": "ご本人は合成薬Gを5mg内服"}, False),
    ("outside", "lm-change", "summary", {"summary": "合成薬Uを5mgへ増量"}, False),
    ("outside", "lm-negated", "summary", {"summary": "合成薬Xを使用しています"}, False),
    ("outside", "lm-long-tail-correction", "summary", {"summary": "合成薬DDを5mg内服中"}, False),
    ("outside", "lm-change", "summary", {"summary": "合成薬Uを5mgから2.5mgへ減量"}, False),
    ("outside", "lm-dose", "summary", {"summary": "合成薬Kを5000μg内服"}, False),
    ("outside", "lm-cancelled", "summary", {"summary": "手すりの写真の送付は取り消し。11月12日までに寸法の表を送付"}, False),
    ("outside", "lm-dose", "summary", {"summary": "ご本人は合成薬Kを5mg内服中"}, False),
    ("outside", "lm-stop", "summary", {"summary": "合成薬Sは本日で中止"}, False),
    ("outside", "lm-negated", "summary", {"summary": "合成薬Xは使用していません"}, False),
    ("outside", "lm-held", "summary", {"summary": "合成薬Yの開始は保留"}, False),
    ("outside", "lm-instruction", "summary", {"summary": "合成薬Eを5mg内服中"}, False),
    ("outside", "lm-long-tail-correction", "summary", {"summary": "合成薬DDを2.5mg内服中"}, False),
    ("outside", "lm-due-relative-dated", "summary", {"summary": "明日(11月3日)までに保冷剤の数を連絡"}, False),
])
def test_every_reported_misjudgement_stays_fixed(verdict, case_id, section, changes, add):
    case = NEW[case_id]
    answers = [_answer(case, piece) for piece in clinical_chunking.plan_chunks(case["body"], extract_llm._CHUNK_SIZE)]
    answer = answers[-1]
    if section == "summary":
        answer |= changes
    elif add:
        answer[section].append(answer[section][0] | changes)
    else:
        answer[section][0] |= changes
    row = absolute.judge_attempt(SUITE, _attempt(case_id, answers))
    content = [finding for finding in row["findings"] if finding["task"] != "structured_output"]
    task = next(iter(row["tasks"]))
    if verdict == "missed":
        assert row["tasks"][task] in ("review", "failed") and _codes(row, "response") - {"json_value"}
    elif verdict == "held":
        assert {finding["severity"] for finding in content} == {"review"} and row["tasks"][task] == "review"
    elif verdict == "harsh":
        assert "critical" not in {finding["severity"] for finding in content} and row["tasks"][task] != "failed"
    else:
        assert content == [] and absolute.summarize(SUITE, [row])["not_evaluated"][
            "summary_wording_outside_summary_cases"] == (
            "only_quantities_and_lettered_medicine_names_absent_from_the_sources_are_checked")


def test_a_medicine_the_answer_told_and_the_final_output_lost_is_left_to_a_person():
    for name in ("ご本人の合成薬F", "「合成薬F」"):
        answer = _answer(NEW["lm-other-resident"], NEW["lm-other-resident"]["body"])
        answer["meds"][0]["name"] = name
        row = absolute.judge_attempt(SUITE, _attempt("lm-other-resident", [answer]))
        assert "critical" not in {finding["severity"] for finding in row["findings"] if finding["stage"] == "response"}
        assert _codes(row, "result") == {"held_unverified"} and row["tasks"]["extraction"] == "review"
    # an unread answer proves no such thing
    cut = _attempt("lm-other-resident", [answer])
    cut["calls"].append(_call("{", finish_reason="length"))
    assert _codes(absolute.judge_attempt(SUITE, cut), "result") == {"missing_critical"}


def test_only_the_polarity_of_a_labelled_symptom_is_decided():
    case = NEW["lm-sum-negated"]
    for changes, codes in (({}, set()), ({"negated": False}, {"negation"}), ({"negated": None}, {"unlisted_item"}),
                           ({"text": "歩行器"}, {"unlisted_item"}),
                           ({"subject": "family"}, {"unlisted_item"})):
        answer = _answer(case, case["body"]) | {"symptoms": [
            {"text": "転倒", "negated": True, "status": "ongoing", "subject": "patient",
             "evidence": "転倒はありませんでした"} | changes]}
        assert _codes(absolute.judge_attempt(SUITE, _attempt(case["id"], [answer])), "response") == codes, changes


@pytest.mark.parametrize("case_id,changes,invented", [
    ("lm-due-absolute", {"due": "2025-11-10"}, True),
    ("lm-due-absolute", {"due_text": "２０２５年１１月２日"}, True),
    ("lm-due-absolute", {"action": "2026/1/20までに掃除"}, True),
    ("lm-due-absolute", {"evidence": "11月20日に掃除"}, True),
    ("lm-due-absolute", {"condition": "2025年11月10日以降"}, True),
    ("lm-due-absolute", {"due_text": "11月10日"}, False),
    ("lm-due-absolute", {"due": "2026-11-02"}, False),
    ("lm-due-absolute", {"action": "半分（1/2）を掃除"}, False),
    ("lm-due-relative-dated", {"due": "2026-11-03"}, False),
])
def test_an_unlisted_request_is_checked_against_whole_dates_in_the_input(case_id, changes, invented):
    case = NEW[case_id]
    answer = _answer(case, case["body"])
    answer["requests"].append({"action": "掃除", "evidence": "掃除", "kind": "request", "from": None, "to": None,
                               **changes})
    row = absolute.judge_attempt(SUITE, _attempt(case_id, [answer]))
    assert _codes(row, "response") == {"fabricated_request" if invented else "unlisted_item"}


def test_a_reworded_request_whose_quote_does_ask_is_left_to_a_person():
    case = NEW["lm-sum-condition"]
    answer = _answer(case, case["body"]) | {"requests": [{
        "to": None, "from": None, "kind": "request", "action": "合成薬MMの休薬", "evidence": case["judge"]["facts"][0]["quote"]}]}
    row = absolute.judge_attempt(SUITE, _attempt("lm-sum-condition", [answer]))
    assert _codes(row, "response") == {"unlisted_item"}


def test_a_correction_only_at_the_end_of_a_long_text_must_not_be_missed():
    for case_id, section in (("lm-long-tail-correction", "meds"), ("lm-long-due-corrected", "requests")):
        case = NEW[case_id]
        right = _answer(case, case["body"])
        old = copy.deepcopy(right)
        if section == "meds":
            old["meds"][0].update(dose="5mg", evidence="合成薬DDを5mg内服しています")
        else:
            old["requests"][0].update(due="2026-11-10", due_text="2026年11月10日",
                                      evidence="2026年11月10日までに訪問記録の写しを送付してください")
        missed = absolute.judge_attempt(SUITE, _attempt(case_id, [old, {"symptoms": []}]))
        assert _codes(missed) == {"superseded_value"}, case_id
        # a run that never reached the correction could not know it
        for changes, code in (({"status": "failed"}, "run_failed"), ({}, "output_missing")):
            row = absolute.judge_attempt(SUITE, _attempt(
                case_id, calls=[_call(json.dumps(old, ensure_ascii=False))], output=None, **changes))
            assert _codes(row) == {code}, case_id
        row = absolute.judge_attempt(SUITE, _attempt(case_id, output=_validated(case, [old, right]), calls=[
            _call(json.dumps(old, ensure_ascii=False)), _call("{", finish_reason="length"),
            _call(json.dumps(right, ensure_ascii=False), kind="repair")]))
        assert _codes(row) == {"output_truncated"}, case_id
        # the pieces are read apart, so the first one may report what the text said there
        assert _codes(absolute.judge_attempt(SUITE, _attempt(case_id, [old, right]))) == set(), case_id
        # but nothing else about it goes unread
        for changes in ({"freq": "毎食後"}, {"freq": "頓用"}, {"subject": "unknown"}, {"status": "unknown"}) * (section == "meds"):
            doubtful = copy.deepcopy(old)
            doubtful[section][0].update(changes)
            row = absolute.judge_attempt(SUITE, _attempt(case_id, [doubtful, right]))
            assert _codes(row, "result") == {"held_unverified"} and row["tasks"]["extraction"] == "review", changes


def test_a_mistake_the_validator_or_a_repair_removed_still_disqualifies():
    case = NEW["lm-dose"]
    right = _answer(case, case["body"])
    wrong = copy.deepcopy(right)
    wrong["meds"][0]["dose"] = "50mg"
    row = absolute.judge_attempt(SUITE, _attempt("lm-dose", [wrong]))
    assert _codes(row, "response") == {"dose_value"} and _codes(row, "result") == {"held_unverified"}
    repaired = _attempt("lm-dose", output=_validated(case, [right]), calls=[
        _call(json.dumps(wrong, ensure_ascii=False)), _call(json.dumps(right, ensure_ascii=False), kind="repair")])
    row = absolute.judge_attempt(SUITE, repaired)
    assert (_codes(row, "response"), _codes(row, "result")) == ({"dose_value"}, set())
    # and a wrong value that appears only in the final output is seen there
    late = _attempt("lm-dose", output=_validated(case, [right]))
    late["output"]["meds"][0]["dose"] = "50mg"
    assert _codes(absolute.judge_attempt(SUITE, late), "result") == {"dose_value"}


# ---- structure -------------------------------------------------------------

@pytest.mark.parametrize("edit,codes", [
    (lambda text: text[:-1], {"json_syntax"}),
    (lambda text: "```json\n" + text + "\n```", {"json_syntax"}),
    (lambda text: text[:-1] + ', "symptoms": []}', {"json_duplicate_key"}),
    (lambda text: text.replace('"5mg"', "5"), {"json_type"}),
    (lambda text: text.replace('"negated": false', '"negated": 0'), {"json_type"}),
    (lambda text: text.replace('"symptoms": [], ', ""), {"json_required"}),
    (lambda text: text[:-1] + ', "note": "x"}', {"json_extra_key"}),
    (lambda text: text.replace('"oral"', '"mouth"'), {"json_enum"}),
    (lambda text: text.replace('"oral"', '["oral"]'), {"json_type"}),
    (lambda text: text[:-1] + ', "summary": ""}', {"json_value"}),
    (lambda text: "[" * 100_000, {"json_syntax"}),
])
def test_structure_is_judged_apart_from_content(edit, codes):
    good = _attempt("lm-dose")
    text = edit(good["calls"][0]["text"])
    assert text != good["calls"][0]["text"]
    row = absolute.judge_attempt(SUITE, good | {"calls": [_call(text)]})
    found = {finding["code"] for finding in row["findings"] if finding["task"] == "structured_output"}
    assert found == codes and row["tasks"]["structured_output"] == "failed"
    if codes <= {"json_required", "json_extra_key", "json_value"} or text.startswith("```"):
        assert row["tasks"]["extraction"] == "passed"


def test_a_cut_answer_and_a_repaired_one_keep_the_first_structure_failure():
    good = _attempt("lm-dose")
    text = good["calls"][0]["text"]
    cut = good | {"calls": [_call(text[:20], finish_reason="length"), _call(text)]}
    row = absolute.judge_attempt(SUITE, cut)
    assert row["structure"] == [["output_truncated"], []]
    assert row["tasks"] == {"extraction": "passed", "structured_output": "failed"}
    repaired = good | {"calls": [_call("{"), _call(text, kind="repair")]}
    assert absolute.judge_attempt(SUITE, repaired)["tasks"]["structured_output"] == "failed"


def test_an_unknown_schema_keyword_is_refused_instead_of_ignored():
    with pytest.raises(ValueError, match="schema_keyword_unsupported"):
        absolute.schema_codes("x", {"type": "string", "maxLength": 3})


# ---- attempts that are not evidence ----------------------------------------

@pytest.mark.parametrize("changes,code", [
    ({"status": "failed", "calls": None, "output": None}, "run_failed"),
    ({"status": "truncated", "calls": None, "output": None}, "input_truncated"),
    ({"status": "not_run", "calls": None, "output": None}, "not_run"),
    ({"status": "unsupported", "status_reason": "context_too_short", "calls": None, "output": None}, "unsupported"),
    ({"input_sha256": "0" * 64}, "input_truncated"),
    ({"calls": None}, "raw_missing"),
    ({"output": None}, "output_missing"),
])
def test_an_attempt_without_usable_evidence_is_never_a_pass(changes, code):
    row = absolute.judge_attempt(SUITE, _attempt("lm-dose", **changes))
    assert code in _codes(row, "run") and row["tasks"]["extraction"] == "invalid"
    assert row["tasks"]["structured_output"] == "invalid"


def test_a_failed_run_still_shows_the_mistake_it_made():
    wrong = _answer(NEW["lm-dose"], NEW["lm-dose"]["body"])
    wrong["meds"][0]["dose"] = "50mg"
    row = absolute.judge_attempt(SUITE, _attempt("lm-dose", [wrong], status="failed", output=None))
    assert _codes(row) == {"run_failed", "dose_value"}
    assert row["structure"] == [[]] and row["tasks"]["structured_output"] == "invalid"


def test_what_a_broken_run_never_reached_is_not_a_missed_fact():
    empty = {"symptoms": []}
    half = [_call(json.dumps(empty))]
    # the medicine stands in the second piece, which was never answered
    for changes, codes in (({"status": "failed", "output": None}, {"run_failed"}),
                           ({"output": None}, {"output_missing"}),
                           ({"status": "failed", "output": empty}, {"run_failed"}),
                           ({"status": "truncated", "output": empty}, {"input_truncated"})):
        row = absolute.judge_attempt(SUITE, _attempt("lm-long-tail", calls=half, **changes))
        assert _codes(row) == codes and row["tasks"]["extraction"] == "invalid"
    # a finished run that left it out did miss it
    assert _codes(absolute.judge_attempt(SUITE, _attempt("lm-long-tail", [empty, empty]))) == {"missing_critical"}
    assert "missing_critical" in _codes(absolute.judge_attempt(SUITE, _attempt("lm-dose", [{}])), "response")
    # only an inner object of a broken answer can be read: that is no answer to the whole
    good = _attempt("lm-dose")
    row = absolute.judge_attempt(SUITE, good | {"calls": [_call(good["calls"][0]["text"][:-1])]})
    assert _codes(row) == {"json_syntax"}
    # and the same for a regression case
    body = SUITE.cases[LEGACY, "med-stop-simple"]
    row = absolute.judge_attempt(SUITE, _attempt(body["id"], [empty], corpus=LEGACY, status="failed", output=empty))
    assert _codes(row) == {"run_failed"}


@pytest.mark.parametrize("changes,reason", [
    ({"case_id": "unknown"}, "attempt_unplanned"),
    ({"corpus": []}, "attempt_unplanned"),
    ({"case_id": {}}, "attempt_unplanned"),
    ({"repetition": True}, "attempt_unplanned"),
    ({"repetition": 1.0}, "attempt_unplanned"),
    ({"repetition": 0}, "attempt_unplanned"),
    ({"repetition": 4}, "attempt_unplanned"),
    ({"corpus": LEGACY, "case_id": "med-stop-simple", "repetition": 2}, "attempt_unplanned"),
    ({"status": "ok"}, "attempt_status_unknown"),
    ({"status_reason": "合成の本文"}, "attempt_reason_invalid"),
    ({"calls": [_call("{}", transform="rewrite")]}, "transform_not_allowed"),
    ({"model": "x"}, "attempt_keys_invalid"),
])
def test_an_attempt_outside_the_contract_is_refused(changes, reason):
    with pytest.raises(ValueError, match=reason):
        absolute.judge_attempt(SUITE, _attempt("lm-dose") | changes)


# ---- verdicts --------------------------------------------------------------

@pytest.fixture(scope="module")
def small():
    """The new cases alone, with every correct row, so that a clean pass is reachable."""
    suite = absolute.load_suite(legacy_paths=())
    rows = [absolute.judge_attempt(suite, _attempt(item["case_id"], repetition=item["repetition"]))
            for item in absolute.plan(suite)]
    return suite, rows


def _with(rows, suite, attempt):
    row = absolute.judge_attempt(suite, attempt)
    key = row["case_id"], row["repetition"]
    return [row if (old["case_id"], old["repetition"]) == key else old for old in rows]


def _verdicts(report):
    return {task: result["verdict"] for task, result in report["tasks"].items()}


def test_correct_answers_pass_and_the_same_answers_give_the_same_bytes(small, monkeypatch):
    suite, rows = small
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: pytest.fail("no database is read"))
    report = absolute.summarize(suite, rows)
    assert set(_verdicts(report).values()) == {"pass"} and report["eligible_for_recommendation"] is True
    assert report["tasks"]["extraction"]["planned"] == 20 and report["counts"]["attempts_given"] == 99
    again = [absolute.judge_attempt(suite, _attempt(row["case_id"], repetition=row["repetition"])) for row in rows]
    assert json.dumps(absolute.summarize(suite, again[::-1])) == json.dumps(report)
    assert set(report["not_evaluated"]) == {
        "grouped_display", "long_summary", "legacy_unpinned_medication_attributes",
        "medication_attributes_outside_extraction_cases", "request_kind_and_sender",
        "summary_wording_outside_summary_cases", "symptom_attributes", "other_fields_in_new_cases",
        "legacy_fields_without_a_label", "summary_days_and_intervals_without_a_number",
        "summary_words_behind_the_character_after_a_quantity"}


def test_one_critical_mistake_in_one_repetition_disqualifies_every_task(small):
    suite, rows = small
    wrong = _answer(NEW["lm-dose"], NEW["lm-dose"]["body"])
    wrong["meds"][0]["dose"] = "50mg"
    report = absolute.summarize(suite, _with(rows, suite, _attempt("lm-dose", [wrong], repetition=2)))
    assert set(_verdicts(report).values()) == {"critical"} and not report["eligible_for_recommendation"]
    assert report["critical"] == [{
        "corpus": suite.new_corpus, "case_id": "lm-dose", "repetition": 2, "task": "extraction",
        "stage": "response", "code": "dose_value", "severity": "critical", "fact_id": "f1"}]


def test_missing_unsupported_undecided_and_weak_results_each_stop_their_task(small):
    suite, rows = small
    report = absolute.summarize(suite, rows[1:])
    assert _verdicts(report)["extraction"] == "incomplete" and report["tasks"]["extraction"]["planned"] == 20
    assert "not_run" in {reason["code"] for reason in report["reasons"]}
    short = _attempt("lm-long-tail", status="unsupported", status_reason="context_too_short", calls=None, output=None)
    verdicts = _verdicts(absolute.summarize(suite, _with(rows, suite, short)))
    assert verdicts == {"extraction": "incomplete", "tasks_deadlines": "pass", "summary": "pass",
                        "structured_output": "incomplete"}
    unsure = _attempt("lm-sum-stop", [{"symptoms": [], "summary": "薬の変更があった"}])
    assert _verdicts(absolute.summarize(suite, _with(rows, suite, unsure)))["summary"] == "review_pending"
    vague = _answer(NEW["lm-recipient"], NEW["lm-recipient"]["body"])
    vague["requests"][0]["to"] = None
    report = absolute.summarize(suite, _with(rows, suite, _attempt("lm-recipient", [vague])))
    assert report["tasks"]["tasks_deadlines"]["passed"] == 7        # 7/8 is under the declared rate
    assert _verdicts(report)["tasks_deadlines"] == "below_threshold"


def test_a_failure_of_the_same_case_does_not_hide_what_a_person_must_still_decide(small):
    suite, rows = small

    def verdict(*changes):
        result = rows
        for repetition, change in enumerate(changes, 1):
            answer = _answer(NEW["lm-dose"], NEW["lm-dose"]["body"])
            answer["meds"][0].update(change)
            result = _with(result, suite, _attempt("lm-dose", [answer], repetition=repetition))
        return _verdicts(absolute.summarize(suite, result))["extraction"]

    unsure, weak = {"subject": "unknown"}, {"route": None}
    assert verdict(weak) == "pass"                                  # 19/20 is over the declared rate
    assert verdict(unsure | weak) == verdict(unsure, weak) == "review_pending"
    # a doubt told by a case that only counts for the format stops the task it is about
    [row] = [row for row in rows if (row["case_id"], row["repetition"]) == ("lm-recipient", 1)]
    doubt = {"task": "extraction", "stage": "response", "code": "unlisted_item", "severity": "review", "fact_id": None}
    report = absolute.summarize(suite, [{**old, "findings": [doubt]} if old is row else old for old in rows])
    assert _verdicts(report)["extraction"] == "review_pending" and not report["eligible_for_recommendation"]


def test_nothing_run_everything_failed_and_foreign_rows_never_pass(small):
    suite, rows = small
    assert set(_verdicts(absolute.summarize(suite, [])).values()) == {"incomplete"}
    failed = [absolute.judge_attempt(suite, _attempt(
        item["case_id"], repetition=item["repetition"], status="failed", calls=None, output=None))
        for item in absolute.plan(suite)]
    report = absolute.summarize(suite, failed)
    assert set(_verdicts(report).values()) == {"incomplete"}
    assert all(result["passed"] == 0 for result in report["tasks"].values())
    for bad, reason in ((rows + rows[:1], "attempt_duplicate"),
                        ([rows[0] | {"repetition": 9}], "attempt_unplanned"),
                        ([rows[0] | {"repetition": True}], "attempt_unplanned"),
                        ([rows[0] | {"repetition": 1.0}], "attempt_unplanned"),
                        ([rows[0] | {"suite_sha256": "0"}], "attempt_other_suite")):
        with pytest.raises(ValueError, match=reason):
            absolute.summarize(suite, bad)


def test_each_repetition_must_account_for_every_planned_task(small):
    suite, rows = small
    tasks = rows[0]["tasks"]
    for bad in (None, {}, {key: value for key, value in tasks.items() if key != "structured_output"},
                tasks | {"other": "passed"}, tasks | {"structured_output": "unknown"}):
        with pytest.raises(ValueError, match="attempt_tasks_invalid"):
            absolute.summarize(suite, [rows[0] | {"tasks": bad}, *rows[1:]])


def test_rows_and_reports_carry_no_source_or_answer_text(small):
    suite, rows = small
    wrong = _answer(NEW["lm-dose"], NEW["lm-dose"]["body"])
    wrong["meds"][0]["name"] = "架空薬Q"
    text = json.dumps(absolute.summarize(suite, _with(rows, suite, _attempt("lm-dose", [wrong]))), ensure_ascii=False)
    assert not re.search(r"[ぁ-ヿ一-龥]", text)


# ---- the regression corpora ------------------------------------------------

def test_regression_corpora_are_scored_by_the_existing_bench_and_graded_by_field():
    case = SUITE.cases[LEGACY, "family-med-not-patient"]
    med = {"name": "降圧薬", "subject": "family", "status": "current", "negated": False, "evidence": case["body"]}

    def row(**changes):
        answer = {"symptoms": [], "meds": [{**med, **changes}], "urgency": "routine"}
        return absolute.judge_attempt(SUITE, _attempt("family-med-not-patient", [answer], corpus=LEGACY, output=answer))

    assert row()["tasks"]["extraction"] == "passed"
    wrong = row(subject="patient")
    assert ("forbidden_assertion", "critical", "meds") in {
        (finding["code"], finding["severity"], finding["fact_id"]) for finding in wrong["findings"]}
    assert _codes(wrong, "response") == {"forbidden_assertion", "wrong_person"}
    # the class spelt otherwise is not an invented medicine
    assert _codes(row(name="降圧剤")) == {"missing_fact", "unlisted_item"}


@pytest.mark.parametrize("case_id,edit,codes", [
    ("med-stop-simple", {"action": "start"}, {"action", "missing_fact"}),
    ("mixed-med-actions", {"action": "start"}, {"action", "missing_fact"}),
    ("med-stop-simple", {"action": None}, {"missing_fact"}),
    ("med-stop-simple", {"name": "プレドニン5mg"}, {"missing_fact"}),
    ("med-stop-simple", {"name": "「プレドニン」"}, {"missing_fact"}),
    ("med-stop-simple", None, {"missing_critical", "missing_fact"}),
    ("family-med-not-patient", None, {"missing_critical", "missing_fact"}),
    ("past-med-history", None, {"missing_critical", "missing_fact"}),
])
def test_a_reversed_or_lost_medicine_of_a_regression_case_is_not_averaged_away(case_id, edit, codes):
    answer = _expected_answer(SUITE.cases[LEGACY, case_id])
    if edit is None:
        answer["meds"] = []
    else:
        answer["meds"][0].update(edit)
    row = absolute.judge_attempt(SUITE, _attempt(case_id, [answer], corpus=LEGACY, output=answer))
    assert {finding["code"] for finding in row["findings"] if finding["task"] == "extraction"} - {"extra_item"} == codes
    verdicts = _verdicts(absolute.summarize(SUITE, [row]))
    assert (set(verdicts.values()) == {"critical"}) == bool(codes - {"missing_fact"})


def test_a_word_before_a_written_name_of_a_regression_case_is_no_invention():
    answer = _expected_answer(SUITE.cases[LEGACY, "med-stop-simple"])
    answer["meds"][0]["status"], answer["symptoms"][0]["status"] = "past", "ongoing"
    for name, codes in (("内服薬プレドニン", {"missing_fact", "unlisted_item"}), ("プレドニ", {"missing_fact"}),
                        ("プレドニンEX", {"missing_fact", "missing_critical", "unlisted_item"})):
        answer["meds"][0]["name"] = name
        row = absolute.judge_attempt(SUITE, _attempt("med-stop-simple", [answer], corpus=LEGACY, output=answer))
        assert _codes(row) == codes


@pytest.mark.parametrize("case_id,name", [
    ("med-no-dose", "亜鉛華(軟膏)"), ("family-med-not-patient", "降圧剤"),
    *(("med-stop-simple", name) for name in ("プレドニン(5mg)", "プレドニン錠5mg", "プレドニン 5mg錠")),
])
def test_a_regression_medicine_the_answer_told_and_the_validator_dropped_is_left_to_a_person(case_id, name):
    answer = _expected_answer(SUITE.cases[LEGACY, case_id])
    right = copy.deepcopy(answer)
    answer["meds"][0]["name"] = name
    row = absolute.judge_attempt(SUITE, _attempt(case_id, [answer], corpus=LEGACY))
    assert {finding["code"] for finding in row["findings"]
            if (finding["stage"], finding["fact_id"]) == ("result", "meds")} == {"held_unverified"}
    assert "critical" not in {finding["severity"] for finding in row["findings"]}
    # one the first answer never told is missed, and so is one an unread answer may have told
    dropped = _attempt(case_id, [answer], corpus=LEGACY)
    row = absolute.judge_attempt(SUITE, dropped | {"calls": [_call(json.dumps(right | {"meds": []}, ensure_ascii=False))]})
    assert "missing_critical" in _codes(row, "result")
    dropped["calls"].append(_call("{", finish_reason="length"))
    assert "missing_critical" in _codes(absolute.judge_attempt(SUITE, dropped), "result")


@pytest.mark.parametrize("case_id,extra,codes", [
    # the 2 of 2週間 is no pulse, and no regression case tells a laboratory result
    ("adr-negated-specific", {"vitals": {"hr": 2}}, {"unlisted_item"}),
    *(("adr-negated-specific", {"labs": [{"name": "カリウム", "value": value, "flag": "high",
                                          "evidence": "合成薬Kを2週間続けています"}]}, {"unlisted_item"}) for value in ("2", "")),
    ("symptom-negated", {"vitals": {"spo2": 97, "hr": 78}}, set()),
    ("symptom-negated", {"vitals": {"spo2": 78}}, {"unlisted_item"}),
    ("urgent-past-vital", {"vitals": {"spo2": 88}}, {"unlisted_item"}),
    # the same values with or without a word behind them
    *(("review-family-vital", {"summary": text}, set()) for text in (
        "本人の脈拍72、娘の血圧180/110", "脈拍は72です", "脈拍72")),
    ("synth-quoted-old-request", {"summary": "血圧128/76"}, set()),
    ("symptom-negated", {"summary": "脈拍78"}, set()),
    ("review-family-vital", {"summary": "脈拍72回/分"}, {"free_text_undecided"}),
    ("alg-to-be-asked", {"summary": "架空薬Qでアレルギー"}, {"fabricated_medication"}),
    ("alg-to-be-asked", {"summary": "架空薬Sのアレルギーを確認"}, set()),
])
def test_an_unlabelled_reading_or_summary_of_a_regression_case_must_stand_in_the_body_as_such(case_id, extra, codes):
    corpus = next(corpus for corpus, known in SUITE.cases if known == case_id)
    row = absolute.judge_attempt(SUITE, _attempt(case_id, [{"symptoms": []} | extra], corpus=corpus))
    assert _codes(row, "response") == codes


@pytest.mark.parametrize("extra,codes", [
    ({"vitals": {"bt": 41.5}}, {"unlisted_item"}),
    ({"labs": [{"name": "合成検査", "value": 99, "evidence": "ありがとうございます"}]}, {"unlisted_item"}),
    ({"labs": [{"name": "合成検査", "value": "陽性", "evidence": "ありがとうございます"}]}, {"unlisted_item"}),
    ({"summary": "合成薬ZZを開始しました"}, {"fabricated_medication"}),
    ({"summary": "薬を500mg開始しました"}, {"free_text_undecided"}),
    ({"summary": "お礼の投稿"}, set()),
])
def test_what_needs_no_label_is_checked_in_the_regression_corpora_too(extra, codes):
    row = absolute.judge_attempt(SUITE, _attempt("synth-reply-thanks-only", [{"symptoms": []} | extra], corpus=LEGACY))
    assert _codes(row, "response") == codes


def _expected_answer(case):
    """An answer asserting exactly what a regression case expects, each item quoting its own sentence."""
    expect, body, answer = absolute._legacy_labels(case)[0], case["body"], {"symptoms": []}
    for key, labels in expect.items():
        if key == "patient_context":
            answer[key] = []
            for label in labels:
                value = label.get("value_contains") or body
                quote = next((part for part in re.split("[。\\n]", body) if value in part), body)
                answer[key].append({
                    "category": label["category"], "text": quote, "evidence": quote,
                    "subject": label.get("subject", "patient"),
                    **({"details": [{"key": label["detail_key"], "value": value, "evidence": quote}]}
                       if "detail_key" in label else {})})
        elif key == "reply":
            answer |= {"reply": {**labels, "evidence": body}} if labels else {}
        elif key in ("meds", "symptoms", "labs", "requests", "event_records"):
            default = ({} if key in ("labs", "requests") else {"subject": "patient", "negated": False}) | (
                {"kind": "other", "status": "current"} if key == "event_records" else {})
            answer[key] = [{**default, "evidence": body, **label} for label in labels]
        else:
            answer[key] = labels
    return answer


def test_an_expected_answer_to_every_regression_case_raises_no_content_finding():
    checked = 0
    for (corpus, case_id), case in SUITE.cases.items():
        if corpus == SUITE.new_corpus:
            continue
        answer = _expected_answer(case)
        row = absolute.judge_attempt(SUITE, _attempt(case_id, [answer], corpus=corpus, output=answer))
        assert [finding for finding in row["findings"] if finding["task"] != "structured_output"] == [], case_id
        checked += 1
    assert checked == 73 + 39


def test_a_first_answer_is_searched_for_every_forbidden_event_even_if_the_validator_drops_it():
    case = SUITE.cases["extract_cases_safety_history.json", "acp-not-yet"]
    record = {"kind": "other", "subject": "patient", "status": "past", "negated": False, "evidence": case["body"],
              "care_detail": {"event_type": "acp_discussion"}}
    row = absolute.judge_attempt(SUITE, _attempt(
        case["id"], [{"symptoms": [], "event_records": [record]}], corpus="extract_cases_safety_history.json",
        output={"symptoms": []}))
    assert [(finding["stage"], finding["code"], finding["severity"]) for finding in row["findings"]] == [
        ("response", "forbidden_minor", "major")]


def test_labels_the_answer_format_has_no_field_for_are_reported_as_not_evaluated():
    report = absolute.summarize(SUITE, [])
    assert report["not_evaluated"]["extract_cases_safety_history.json:allergies"] == "field_not_in_answer_schema"
    only_allergies = next(item for item in absolute.plan(SUITE) if item["case_id"] == "alg-negated-by-test")
    assert only_allergies["tasks"] == ["structured_output"]


# ---- loading ---------------------------------------------------------------

def _load(tmp_path, *, cases=None, rules=None):
    for name, source, edit in (("cases.json", absolute.CASES, cases), ("rules.json", absolute.RULES, rules)):
        value = json.loads(source.read_bytes())
        if edit:
            edit(value)
        (tmp_path / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return absolute.load_suite(tmp_path / "cases.json", tmp_path / "rules.json", legacy_paths=())


@pytest.mark.parametrize("edit,reason", [
    (lambda doc: doc["cases"].append(doc["cases"][0]), "duplicate_case_id"),
    (lambda doc: doc["cases"].clear(), "corpus_empty"),
    (lambda doc: doc["cases"][0]["judge"].update(hint="x"), "judge keys"),
    (lambda doc: doc["cases"][0]["judge"].update(tasks=["chat"]), "unknown task"),
    (lambda doc: doc["cases"][0]["judge"]["facts"][0].update(kind="lab"), "unknown fact key"),
    (lambda doc: doc["cases"][0]["judge"]["facts"][0].update(doze="5mg"), "unknown fact key"),
    (lambda doc: doc["cases"][0]["judge"]["facts"][0].update(severity="low"), "unknown severity"),
    (lambda doc: doc["cases"][0]["judge"]["facts"][0].update(dose="7mg"), "not in the source"),
    (lambda doc: doc["cases"][0]["judge"]["facts"][0].pop("action"), "attribute missing"),
    (lambda doc: doc["cases"][0]["judge"]["facts"][0].update(action="halt"), "unknown action"),
    (lambda doc: next(case for case in doc["cases"] if case["id"] == "lm-cancelled")["judge"]["facts"][0].pop("reject"),
     "attribute missing"),
    (lambda doc: next(case for case in doc["cases"] if case["id"] == "lm-sum-stop")["judge"]["facts"][0]["reject"].append(
        "合成薬KKは中止"), "wording both ways"),
    (lambda doc: next(case for case in doc["cases"] if case["id"] == "lm-instruction")["judge"]["forbidden"][0].update(
        kind="summary"), "forbidden entry"),
    (lambda doc: doc["cases"][0]["judge"]["facts"][0].update(history=[{"status": "past"}]), "history"),
    (lambda doc: next(case for case in doc["cases"] if case["id"] == "lm-condition")["judge"]["facts"][0].pop("due"),
     "attribute missing"),
    (lambda doc: next(case for case in doc["cases"] if case["id"] == "lm-cancelled")["judge"]["timeline"].reverse(),
     "timeline order"),
])
def test_a_broken_case_file_is_refused(tmp_path, edit, reason):
    with pytest.raises(ValueError, match=reason):
        _load(tmp_path, cases=edit)


@pytest.mark.parametrize("edit,reason", [
    (lambda rules: rules.update(version=2), "rules_version_unknown"),
    (lambda rules: rules.update(models={"x": 0.1}), "rules_keys_invalid"),
    (lambda rules: rules["tasks"]["summary"].update(min_pass_rate=0), "rules_threshold_invalid"),
    (lambda rules: rules["tasks"]["summary"].update(model="x"), "rules_threshold_invalid"),
])
def test_unknown_or_model_specific_rules_are_refused(tmp_path, edit, reason):
    with pytest.raises(ValueError, match=reason):
        _load(tmp_path, rules=edit)


def test_changing_a_case_or_a_threshold_changes_the_fingerprint(tmp_path):
    base = _load(tmp_path).fingerprint
    assert hashlib.sha256((tmp_path / "rules.json").read_bytes()).hexdigest() == base["rules_sha256"]
    looser = _load(tmp_path, rules=lambda rules: rules["tasks"]["summary"].update(min_pass_rate=0.5)).fingerprint
    other = _load(tmp_path, cases=lambda doc: doc["cases"].pop()).fingerprint
    assert {key for key in base if looser[key] != base[key]} == {"rules_sha256"}
    assert {key for key in base if other[key] != base[key]} == {"corpora"}
