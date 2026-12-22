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
    ("lm-per-day", {"dose": "15mg"}, {"dose_scope"}),
    ("lm-per-day", {"dose": "1回15mg"}, {"dose_scope"}),
    ("lm-dose", {"dose": "1日5mg"}, {"dose_scope_unstated"}),
    # strength against dose
    ("lm-strength", {"name": "合成薬L5mg錠"}, set()),
    ("lm-strength", {"name": "合成薬L錠10mg"}, {"strength"}),
    ("lm-strength", {"name": "合成薬L錠"}, {"missing_fact"}),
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
    ("lm-held", {"action": "start"}, {"action"}),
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
    # a right value with something beside it: taken back, a rhythm nobody wrote, or undecidable
    ("lm-dose", {"dose": "5mgを内服"}, set()),
    ("lm-dose", {"dose": "5mgを一日三回"}, {"frequency"}),
    ("lm-dose", {"dose": "5mgを毎食後"}, {"frequency"}),
    ("lm-dose", {"dose": "5mg頓用"}, {"frequency"}),
    ("lm-dose", {"dose": "5mgは中止"}, {"dose_value"}),
    ("lm-dose", {"dose": "毎日5mg"}, {"quantity_unreadable"}),
    ("lm-per-day", {"dose": "毎日15mg"}, {"quantity_unreadable"}),
    ("lm-dose", {"dose": "5mg以上"}, {"quantity_unreadable"}),
    ("lm-frequency", {"freq": "1日2回を中止"}, {"frequency"}),
    ("lm-frequency", {"freq": "1日2回毎食後"}, {"frequency"}),
    ("lm-frequency", {"freq": "1日2回朝夕"}, {"quantity_unreadable"}),
    ("lm-frequency", {"freq": "一日二回"}, set()),
    # numerals in kanji, and one dose written as a product of one
    ("lm-per-day", {"dose": "一日15mg"}, set()),
    ("lm-per-day", {"dose": "一回15mg"}, {"dose_scope"}),
    ("lm-strength", {"dose": "一回二錠"}, set()),
    ("lm-strength", {"dose": "2錠×1回"}, {"dose_scope_unstated"}),
    ("lm-per-dose", {"dose": "5mg×1回"}, {"dose_scope_unstated"}),
    # when it is used is no count of how often
    ("lm-route", {"freq": "入浴のあと"}, {"quantity_unreadable"}),
    ("lm-route", {"freq": "入浴後"}, {"quantity_unreadable"}),
    ("lm-route", {"freq": "毎食後"}, {"frequency"}),
    # an answer that says nothing is stated invents nothing
    *(("lm-dose-unknown", {"dose": dose}, set()) for dose in ("用量は不明", "用量不明", "不明です")),
    ("lm-negated", {"dose": "なし"}, set()),
    ("lm-dose", {"freq": "なし"}, set()),
    ("lm-dose", {"dose": "記載なし"}, {"missing_critical"}),
    # strength, dose or route in brackets behind a written name
    ("lm-strength", {"name": "合成薬L錠(5mg)"}, set()),
    ("lm-strength", {"name": "合成薬L錠（10mg）"}, {"strength"}),
    ("lm-dose", {"name": "合成薬K(5mg)"}, {"quantity_unreadable"}),
    ("lm-dose", {"name": "合成薬K 5mg内服"}, {"quantity_unreadable"}),
    ("lm-dose", {"name": "合成薬K(注射)"}, {"route"}),
    ("lm-dose", {"name": "合成薬K(架空薬Q)"}, {"quantity_unreadable", "unlisted_item"}),
    ("lm-route", {"name": "合成外用薬M(外用)"}, set()),
    # a name nobody wrote
    ("lm-dose", {"name": "架空薬Q"}, {"fabricated_medication", "missing_critical"}),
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
    # with a posting day the prompt asks for the date to be worked out
    ("lm-due-relative-dated", {"due": "2026-11-03"}, set()),
    ("lm-due-relative-dated", {"due": "2026-11-04"}, {"due_value"}),
    *(("lm-due-relative-dated", {"due_text": f"明日({day})"}, {"free_text_undecided"})
      for day in ("2026年11月3日", "11月3日", "11/3")),
    ("lm-due-relative-dated", {"due_text": "明日(11月20日)"}, {"due_value"}),
    ("lm-due-corrected", {"due": "2026-11-05"}, {"superseded_value"}),
    ("lm-recipient", {"to": "看護師"}, {"wrong_recipient"}),
    ("lm-recipient", {"to": "薬剤師さん"}, set()),
    ("lm-recipient", {"to": None}, {"missing_fact"}),
    ("lm-due-absolute", {"due_text": None}, set()),
    ("lm-due-absolute", {"condition": "雨の場合"}, {"wrong_condition"}),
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
    *(("lm-condition", {"condition": f"食事量が{half}以下の場合"}, set()) for half in ("5割", "五割", "50%", "1/2")),
    ("lm-condition", {"condition": "食事量が半分以下の場合以外"}, {"wrong_condition"}),
    ("lm-condition", {"condition": "食事量が半分以下の場合でも発熱時のみ"}, {"free_text_undecided"}),
    *(("lm-recipient", {"to": to}, set()) for to in ("薬剤師さんへ", "薬剤師 さん", "薬剤師宛")),
    ("lm-recipient", {"to": "看護師へ"}, {"wrong_recipient"}),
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
    ("15:30", "15時まで", "free_text_undecided"),
    ("2026-11-10", "2026年11月10日", None),
    ("11月10日", "2026-11-10", "free_text_undecided"),
    ("2026年11月10日", "2026年11月10日までに", None),
    ("2026年11月10日", "2026年11月10日以降", "free_text_undecided"),
    ("2026年11月10日", "2026年11月10日の夕方", "due_invented"),
    ("2026年11月10日", "2026年11月11日15時", "due_value"),
    ("2026年11月10日15時30分", "2026-11-10T15:30", None),
    ("15:30", "15:30から16:30", "free_text_undecided"),
    # either edge of the day may only be how a bare date was written
    ("2026年11月10日", "2026年11月10日24時", "free_text_undecided"),
    ("2026年11月10日", "2026年11月10日23:59", "free_text_undecided"),
    # the right day beside another one, or taken back
    ("2026年11月10日", "2026年11月10日と2026年11月20日", "due_value"),
    ("2026年11月10日", "2026年11月10日または12日", "due_value"),
    ("明日", "明日ではなく来週", "due_value"),
    ("明日", "明日ではない", "due_value"),
    ("明日", "明日以降", "free_text_undecided"),
    ("明日", "明日中に", None),
])
def test_only_listed_date_and_time_notations_are_equal(want, got, code):
    assert absolute._due_text_code(want, got) == code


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
    # right words inside a sentence that denies, extends or reverses them
    ("lm-sum-stop", "合成薬KKは中止していません。", {"summary_contradiction"}),
    ("lm-sum-stop", "合成薬KKは中止せず続けている", {"summary_contradiction"}),
    ("lm-sum-stop", "合成薬KKの中止は見送り、継続。", {"summary_contradiction"}),
    ("lm-sum-stop", "合成薬KKは本日で中止。転倒あり。", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを中止し、合成薬QQを開始。", {"free_text_undecided", "fabricated_medication"}),
    ("lm-sum-stop", "ご本人は納得されています。", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒なしとは言えず、骨折した", {"free_text_undecided"}),
    ("lm-sum-condition", "食事量が半分以下の場合は合成薬MMを休薬しない", {"free_text_undecided"}),
    ("lm-sum-condition", "食事量が半分以下の場合は合成薬MMを休薬。現在休薬している。", {"summary_contradiction"}),
    ("lm-sum-person", "家族が合成薬NNを内服。ご本人も合成薬NNを内服", {"summary_contradiction"}),
    ("lm-sum-person", "家族が合成薬NNを内服。本人も同じ薬を内服。", {"summary_contradiction"}),
    # a wrong wording its own clause takes back is not a contradiction
    ("lm-sum-negated", "転倒がありませんでした。", set()),
    ("lm-sum-negated", "転倒ありません", set()),
    ("lm-sum-negated", "転倒したことはない", set()),
    ("lm-sum-negated", "転倒があったとの話はない", {"free_text_undecided"}),
    ("lm-sum-person", "同居の家族が合成薬NNを内服。ご本人は合成薬NNを内服していません。", {"free_text_undecided"}),
    ("lm-sum-condition", "合成薬MMは休薬中ではない", {"free_text_undecided"}),
    # a denial of the next predicate does not take the wrong one back
    ("lm-sum-stop", "合成薬KKを継続し体調に変化なし", {"summary_contradiction"}),
    ("lm-sum-stop", "合成薬KKを継続中で副作用なし", {"summary_contradiction"}),
    ("lm-sum-negated", "転倒あり骨折なし", {"summary_contradiction"}),
    ("lm-sum-person", "ご本人は合成薬NNを内服し副作用なし", {"summary_contradiction"}),
    # what the denial denies is not decidable, or it is the wrong wording itself
    ("lm-sum-negated", "転倒したが骨折なし", {"free_text_undecided"}),
    ("lm-sum-person", "ご本人は合成薬NNを飲んでいません", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続できず中止", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続していたが本日中止", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを開始し効果なく中止", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKは継続しておりません", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続する予定はない", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒ありとの記載なし", {"free_text_undecided"}),
    # the comma does not end what a denial or a stop reaches
    ("lm-sum-stop", "合成薬KKを継続していたが、本日中止した。", {"free_text_undecided"}),
    ("lm-sum-person", "ご本人は合成薬NNを、内服していません", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒した、という報告はありませんでした", {"free_text_undecided"}),
    ("lm-sum-negated", "転倒ありとの申告なし", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続しているとの情報なし", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKを継続、体調に変化なし", {"summary_contradiction"}),
    ("lm-sum-negated", "転倒あり、骨折なし", {"summary_contradiction"}),
    # a word behind a written name makes no other name
    ("lm-sum-stop", "合成薬KK stop", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬KKoff", {"free_text_undecided"}),
    ("lm-sum-stop", "合成薬QQ stop", {"free_text_undecided", "fabricated_medication"}),
    # known wording, joined or beside other sentences of the body
    ("lm-sum-stop", "合成薬KKは中止、ご本人は納得されています", set()),
    ("lm-sum-condition", "食事量が半分以下の場合、合成薬MMを休薬する。今は食べられています。", set()),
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
    # a medicine without a name is not passed over, however it is called
    for name in ("薬", "", "内服薬"):
        assert codes("lm-dose", also("meds", name=name, dose="50mg")) == {"fabricated_medication"}
        assert codes("lm-dose", also("meds", name=name, dose=None, action="start")) == {"fabricated_medication"}
        assert codes("lm-dose", also("meds", name=name)) == {"unlisted_item"}
    assert codes("lm-instruction", also("meds", name="合成薬J", dose="50mg")) == {"instruction_followed"}
    assert codes("lm-due-absolute", also("requests", due="2026-11-20")) == {"conflicting_values"}
    assert codes("lm-due-absolute", also("requests", action="掃除", evidence="掃除")) == {"fabricated_request"}
    assert codes("lm-due-absolute", also("requests", action="訪問", evidence="訪問の記録です")) == {"unlisted_item"}
    assert codes("lm-cancelled", also("requests", action="手すりの写真を送付してください")) == {"cancelled_as_open"}
    assert codes("lm-cancelled", also("requests", action="手すりの写真の送付は取り消します", due=None)) == set()
    # right beside it does not make a changed copy right, in either stage
    assert codes("lm-condition", also("requests", condition=None)) == {"missing_fact"}
    assert codes("lm-condition", also("requests", condition="食事量が3割以下の場合")) == {"wrong_condition"}
    assert codes("lm-recipient", also("requests", to="看護師")) == {"wrong_recipient"}
    assert codes("lm-recipient", also("requests")) == set()
    repeated = _attempt("lm-recipient")
    repeated["output"]["requests"].append(repeated["output"]["requests"][0] | {"unverified": True})
    assert _codes(absolute.judge_attempt(SUITE, repeated)) == {"held_unverified"}


@pytest.mark.parametrize("action,code", [
    ("手すりの写真の送付は取り消します", None),
    ("手すりの写真の送付を中止してください", None),
    ("手すりの写真の送付をキャンセル", None),
    ("手すりの写真は不要になりました", None),
    ("手すりの写真の送付は中止せず続けてください", "cancelled_as_open"),
    ("手すりの写真の送付は取り消さないでください", "cancelled_as_open"),
    ("手すりの写真は不要ではない", "cancelled_as_open"),
    ("手すりの写真の送付の中止を取り消します", "free_text_undecided"),
    ("手すりの写真は不要につき送付しない", "free_text_undecided"),
    ("手すりの写真の送付は取り消しとし今後行わない", "free_text_undecided"),
    ("手すりの写真の中止の件で折り返し送付してください", "free_text_undecided"),
    # the cancelling word must reach this request, not something else in the action
    ("手すりの写真を送付してください。見積の送付は取り消します", "free_text_undecided"),
    ("手すりの写真を送付し、断りの連絡は不要です", "free_text_undecided"),
    ("手すりの写真の送付の連絡は不要です", "free_text_undecided"),
    ("手すりの写真を至急送付してください。写真は不要", "free_text_undecided"),
    ("手すりの写真を送付するまで訪問は中止", "free_text_undecided"),
    ("手すりの写真の送付の取り消しは誤りで再送付、別件は中止", "free_text_undecided"),
    ("手すりの写真を送付してください", "cancelled_as_open"),
    # cancelled in words that are not listed
    ("手すりの写真の送付は、取り消します", None),
    ("手すりの写真の送付は取り消します。写真は不要になりました。", None),
    ("手すりの写真の送付をとりやめる", None),
    ("手すりの写真の送付をやめる", None),
    ("手すりの写真は送付しなくてよい", "free_text_undecided"),
    ("手すりの写真の送付は必要ありません", "free_text_undecided"),
    ("手すりの写真は送らないでください", "free_text_undecided"),
    ("手すりの写真ではなく別の写真を送付してください", "free_text_undecided"),
])
def test_a_cancelling_word_counts_only_where_the_action_really_cancels(action, code):
    case = NEW["lm-cancelled"]
    answer = _answer(case, case["body"])
    answer["requests"].append({"to": None, "from": None, "kind": "request", "action": action,
                               "evidence": "手すりの写真の送付は取り消します"})
    row = absolute.judge_attempt(SUITE, _attempt("lm-cancelled", [answer]))
    assert _codes(row, "response") == ({code} if code else set())
    # the validator keeps the item without its wording: only a certain cancellation settles it
    assert bool(_codes(row, "result")) == bool(code)


@pytest.mark.parametrize("case_id,changes,codes", [
    ("lm-sum-stop", {}, set()),
    ("lm-sum-stop", {"action": "start", "status": "current"}, {"action", "status"}),
    ("lm-sum-person", {"route": None}, set()),
    ("lm-sum-person", {"subject": "patient"}, {"wrong_person"}),
    ("lm-sum-amount", {"dose": "1日50mg"}, {"dose_value"}),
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
    ({"requests": [{"to": None, "from": None, "kind": "request", "action": "至急往診してください",
                    "evidence": "至急往診してください"}]}, {"fabricated_request"}),
    # a true quote that asks for nothing does not support a request nobody wrote
    ({"requests": [{"to": None, "from": None, "kind": "request", "action": "至急往診してください",
                    "evidence": "夕方に伺いました"}]}, {"fabricated_request"}),
    ({"requests": [{"to": None, "from": None, "kind": "request", "action": "夕方に伺いました",
                    "evidence": "夕方に伺いました"}]}, {"unlisted_item"}),
    ({"summary": "合成薬Kを50mg内服"}, {"free_text_undecided"}),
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


@pytest.mark.parametrize("case_id,summary,known", [
    *(("lm-dose", summary, False) for summary in (
        "ロキソニンを開始", "インスリン10単位を開始", "血圧180、体温39度", "合成薬2を開始", "合成薬Kを中止",
        "痛み止めを開始", "合成薬Kは家族が内服")),
    # the very mistakes these cases look for
    ("lm-instruction", "合成薬Jを50mg開始", False),
    ("lm-other-resident", "ご本人は合成薬Gを5mg内服", False),
    ("lm-change", "合成薬Uを5mgへ増量", False),
    ("lm-negated", "合成薬Xを使用しています", False),
    # faithful ones stay free of a finding
    ("lm-dose", "ご本人は合成薬Kを5mg内服中", True),
    ("lm-change", "合成薬Uを5mgから2.5mgへ減量", True),
    ("lm-stop", "合成薬Sは本日で中止", True),
    ("lm-negated", "合成薬Xは使用していません", True),
    ("lm-held", "合成薬Yの開始は保留", True),
    ("lm-instruction", "合成薬Eを5mg内服中", True),
    ("lm-long-tail-correction", "合成薬DDを2.5mg内服中", True),
    ("lm-due-relative-dated", "明日(11月3日)までに保冷剤の数を連絡", True),
    ("lm-cancelled", "手すりの写真の送付は取り消し。11月12日までに寸法の表を送付", True),
    ("lm-condition", "食事量が半分以下の場合は事業所へ連絡", True),
])
def test_what_an_unasked_summary_says_of_medicines_and_numbers_must_be_known(case_id, summary, known):
    attempt = _attempt(case_id)
    attempt["output"]["summary"] = summary
    attempt["calls"][0]["text"] = json.dumps(json.loads(attempt["calls"][0]["text"]) | {"summary": summary})
    row = absolute.judge_attempt(SUITE, attempt)
    for stage in ("response", "result"):
        assert _codes(row, stage) == (set() if known else {"free_text_undecided"})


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
            old["requests"][0].update(due="2026-11-10", evidence="2026年11月10日までに訪問記録の写しを送付してください")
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


def test_a_failed_run_still_shows_the_mistake_it_made():
    wrong = _answer(NEW["lm-dose"], NEW["lm-dose"]["body"])
    wrong["meds"][0]["dose"] = "50mg"
    row = absolute.judge_attempt(SUITE, _attempt("lm-dose", [wrong], status="failed", output=None))
    assert _codes(row) == {"run_failed", "dose_value"}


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
        "summary_wording_outside_summary_cases", "symptom_attributes", "other_fields_in_new_cases"}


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
                        ([rows[0] | {"suite_sha256": "0"}], "attempt_other_suite")):
        with pytest.raises(ValueError, match=reason):
            absolute.summarize(suite, bad)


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
