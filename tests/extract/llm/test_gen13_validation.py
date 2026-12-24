"""Fully synthetic claims fixing what the generation-13 validator lets stand as confirmed.

Each row is one written form: the body, the term a model names in it, the quote (None: the
whole body), what the model claims beyond the usual answer, and what is left of the claim.
A key missing from the result was removed as unconfirmed.
"""
import copy

import pytest

import extract_validation
from extract_evidence_checks import DROP_COUNTERS, LOSS_COUNTERS

_TERM = {"symptoms": "text", "meds": "name", "requests": "action"}
_USUAL = {"symptoms": {"negated": False, "status": "ongoing", "subject": "patient"},
          "meds": {"status": "current", "subject": "patient", "negated": False, "action": "none"},
          "requests": {"to": None, "from": None, "kind": "request"}}
_READ = {"symptoms": ("negated", "status", "subject", "unverified"),
         "meds": ("status", "subject", "negated", "action", "unverified"),
         "requests": ("to", "from", "kind", "action", "unverified")}
STANDS = {"negated": False, "status": "ongoing", "subject": "patient"}
IN_USE = {"status": "current", "subject": "patient", "negated": False, "action": "none"}

# Forms generation 13 reads differently from generation 12.
CHANGED_SYMPTOMS = [
    ("another resident's", "別の入居者に嘔吐が続いています。", "嘔吐", None, {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    ("a counted group's", "利用者2名に下痢が出ています。", "下痢", None, {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    ("of the ones who have it", "下痢の方が2名出ています。", "下痢", None, {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    ("the writer's own", "私自身が今朝から喉の痛みがあります。", "痛み", None, {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    ("the writer's side", "当方も咳が出ています。", "咳", None, {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    ("a relayed self", "奥様より、ご自身が不眠で疲れているとの相談がありました。", "不眠", "ご自身が不眠で疲れている", {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    ("before discharge", "退院前は食欲不振がありました。", "食欲不振", None, {},
     {"negated": False, "subject": "patient", "unverified": True}),
    ("years ago", "3年前に腰痛がありました。", "腰痛", None, {},
     {"negated": False, "subject": "patient", "unverified": True}),
    ("a sentence-final question", "夜間の咳は続いていますか。", "咳", None, {},
     {"negated": False, "subject": "patient", "unverified": True}),
    ("a risk", "ふらつきが出るおそれがあります。", "ふらつき", None, {},
     {"negated": False, "subject": "patient", "unverified": True}),
    ("what care guards against", "脱水に注意してください。", "脱水", None, {},
     {"negated": False, "subject": "patient", "unverified": True}),
    ("what care prevents", "褥瘡の予防を続けています。", "褥瘡", None, {},
     {"negated": False, "subject": "patient", "unverified": True}),
    ("present, where a listed neighbour shares the denial", "発熱や咳はなく、食事も摂れています。", "発熱",
     "発熱や咳はなく", {}, {"status": "ongoing", "subject": "patient", "unverified": True}),
    ("present, where a report noun is denied", "痛みの訴えはありません。", "痛み", None, {},
     {"status": "ongoing", "subject": "patient", "unverified": True}),
    ("present, where a bare list is denied", "咳、痰、呼吸困難いずれも認めず。", "痰", None, {},
     {**STANDS, "unverified": True}),
    ("present, where a mark denies it", "血尿（－）。", "血尿", None, {}, {**STANDS, "unverified": True}),
    ("present, where a field denies it", "副反応：なし。", "副反応", None, {}, {**STANDS, "unverified": True}),
    ("present, where a field denies a function", "排便：なし。", "排便", None, {}, {**STANDS, "unverified": True}),
    # A function that should be there: the label's own なし is the finding, so a denial of it has no words.
    ("denied, where an absent function is the finding", "食欲なし。", "食欲なし", None, {"negated": True},
     {**STANDS, "negated": True, "unverified": True}),
    ("denied, where an absent intake is the finding", "水分摂取なし。", "水分摂取なし", None, {"negated": True},
     {**STANDS, "negated": True, "unverified": True}),
    ("denied, where only a recovery is denied", "痛みは改善せず、続いています。", "痛み", None, {"negated": True},
     {"negated": True, "status": "ongoing", "subject": "patient", "unverified": True}),
    ("denied, where the denial is another phrase's", "咳が強まり会話もできません。", "咳", None, {"negated": True},
     {"negated": True, "status": "ongoing", "subject": "patient", "unverified": True}),
    ("denied, where the finding is affirmed", "両下肢にむくみを認めます。", "むくみ", None, {"negated": True},
     {"status": "ongoing", "subject": "patient", "unverified": True}),
    ("below a signature field", "担当看護師：合成看護師A\n咳が続いています。", "咳", "咳が続いています", {}, STANDS),
]

# Neighbours of those forms: both generations read them the same way.
KEPT_SYMPTOMS = [
    ("since before discharge", "退院前から咳が続いています。", "咳", None, {}, STANDS),
    ("since years ago", "3年前から腰痛があります。", "腰痛", None, {}, STANDS),
    ("after the turn of a past clause", "退院前は食欲不振がありましたが、咳が続いています。", "咳", None, {}, STANDS),
    ("after a concession on a past clause", "退院前は眠れていたものの、不眠が続いています。", "不眠", None, {}, STANDS),
    ("a reason, not a question", "咳が出ていますから、受診を勧めました。", "咳", None, {}, STANDS),
    ("an absent function is the finding", "食欲がなく、水分も摂れていません。", "食欲がなく", "食欲がなく", {}, STANDS),
    ("an absent function named as the finding", "食欲なし。", "食欲なし", None, {}, STANDS),
    ("a denial the label carries", "発熱なし。", "発熱なし", None, {"negated": True}, {**STANDS, "negated": True}),
    ("a denial mark the label carries", "発熱（－）。", "発熱（－）", None, {"negated": True},
     {**STANDS, "negated": True}),
    # The tail of another word is no function: 軟便なし and 副反応なし deny a finding.
    ("a denied finding that ends in 便", "軟便なし。", "軟便なし", None, {"negated": True}, {**STANDS, "negated": True}),
    ("a denied finding that ends in 反応", "副反応なし。", "副反応なし", None, {"negated": True},
     {**STANDS, "negated": True}),
    ("an absent response named as the finding", "呼名反応なし。", "呼名反応なし", None, {}, STANDS),
    ("the denial a bare list shares", "咳、痰、呼吸困難いずれも認めず。", "咳", None, {"negated": True},
     {**STANDS, "negated": True}),
    ("present, where only a recovery is denied", "痛みは改善せず、続いています。", "痛み", None, {}, STANDS),
    ("present, where the denial is another phrase's", "咳が強まり会話もできません。", "咳", None, {}, STANDS),
    ("the writer who visited", "当方が訪問した際、咳が出ていました。", "咳", None, {}, STANDS),
    ("the patient named in a relayed clause", "奥様より、本人が不眠で疲れているとの相談がありました。", "不眠",
     "本人が不眠で疲れている", {}, STANDS),
    ("a label the body words differently", "夜間に咳き込んでいます。", "咳嗽", None, {}, STANDS),
]

CHANGED_MEDS = [
    ("a relative's own", "合成薬Aは奥様のものです。", "合成薬A", None, {},
     {"status": "current", "negated": False, "action": "none", "unverified": True}),
    ("the writer's own", "私自身も合成薬Aを内服しています。", "合成薬A", None, {},
     {"status": "current", "negated": False, "action": "none", "unverified": True}),
    ("years ago", "数年前に合成薬Aを飲んでいた時期があるそうです。", "合成薬A", None, {},
     {"subject": "patient", "negated": False, "action": "none", "unverified": True}),
    ("a use history", "合成薬Aの服用歴あり。", "合成薬A", None, {},
     {"subject": "patient", "negated": False, "action": "none", "unverified": True}),
    ("weighed, not given", "合成薬Aの開始を検討しています。", "合成薬A", None, {},
     {"subject": "patient", "negated": False, "action": "none", "unverified": True}),
    ("wanted", "合成薬Aを希望されています。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("refused", "合成薬Aは内服拒否が続いています。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("an allergy", "合成薬Aはアレルギーがあります。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("in use, where the use is denied", "合成薬Aは飲めていません。", "合成薬A", None, {},
     {"status": "current", "subject": "patient", "action": "none", "unverified": True}),
    ("in use, where it was stopped", "合成薬Aを中止しました。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("in use, where a note stops it", "合成薬A中止。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("a note's usage word places the name", "合成薬A朝食後。", "合成薬A", None, {}, IN_USE),
    ("a list mark is no part of the name", "①合成薬A内服中。", "合成薬A", None, {}, IN_USE),
]

KEPT_MEDS = [
    ("in use", "合成薬Aを内服しています。", "合成薬A", None, {}, IN_USE),
    ("in use, after the turn of a past use", "退院前は合成薬Bを使っていましたが、合成薬Aを内服しています。", "合成薬A",
     "合成薬Aを内服しています", {}, IN_USE),
    ("stopped", "合成薬Aを中止しました。", "合成薬A", None, {"action": "stop"}, {**IN_USE, "action": "stop"}),
    ("stopped, in the passive", "合成薬Aは中止となりました。", "合成薬A", None, {"action": "stop"},
     {**IN_USE, "action": "stop"}),
    ("not stopped", "合成薬Aは中止せず継続しています。", "合成薬A", None, {}, IN_USE),
    ("denied, where the use is denied", "合成薬Aは飲めていません。", "合成薬A", None, {"negated": True},
     {**IN_USE, "negated": True}),
    ("set by the writer", "当方が合成薬Aをセットしました。", "合成薬A", None, {}, IN_USE),
    ("a note's use word", "合成薬A内服中。", "合成薬A", None, {}, IN_USE),
    ("a note's stop", "合成薬A中止。", "合成薬A", None, {"action": "stop"}, {**IN_USE, "action": "stop"}),
    # A name only the note reading places needs its use, completed stop or plan in the words bound to it.
    ("a note that does not stop", "合成薬A中止しません。", "合成薬A", None, {"action": "stop"},
     {**IN_USE, "action": "stop", "unverified": True}),
    ("a note that weighs a stop", "合成薬A中止を検討。", "合成薬A", None, {"action": "stop"},
     {**IN_USE, "action": "stop", "unverified": True}),
    ("a note of a refusal", "合成薬A内服拒否。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("a note that weighs a start", "合成薬A開始検討。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("a note word that runs on", "合成薬A内服薬。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("a longer name", "合成薬Aプラス内服中。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
    ("a word that says nothing of use", "合成薬Aあり。", "合成薬A", None, {}, {**IN_USE, "unverified": True}),
]

ASKED = {"to": None, "kind": "request", "action": "残薬の確認"}

CHANGED_REQUESTS = [
    ("a question-form request", "残薬の確認をお願いできますか？", "残薬の確認", None, {}, ASKED),
    ("an address line", "薬剤師さんへ: 残薬の確認をお願いします。", "残薬の確認", "残薬の確認をお願いします",
     {"to": "薬剤師"}, {**ASKED, "to": "薬剤師"}),
    ("an address line that ends its sentence", "薬剤師さんへ。残薬の確認をお願いできますか？", "残薬の確認",
     "残薬の確認をお願いできますか？", {"to": "薬剤師"}, {**ASKED, "to": "薬剤師"}),
    ("a sender line", "薬剤師より: 残薬の確認をお願いします。", "残薬の確認", "残薬の確認をお願いします",
     {"from": "薬剤師"}, {**ASKED, "from": "薬剤師"}),
    ("a sender line that ends its sentence", "看護師より。残薬の確認をお願いします。", "残薬の確認",
     "残薬の確認をお願いします", {"from": "看護師"}, {**ASKED, "from": "看護師"}),
    ("a sender and an address", "看護師より薬剤師さんへ: 残薬の確認をお願いします。", "残薬の確認",
     "残薬の確認をお願いします", {"to": "薬剤師", "from": "看護師"}, {**ASKED, "to": "薬剤師", "from": "看護師"}),
    ("a sender the model calls unknown", "残薬の確認をお願いします。", "残薬の確認", None, {"from": "不明"}, ASKED),
    ("a request claimed as the writer's plan", "残薬の確認をお願いします。", "残薬の確認", None, {"kind": "self_plan"},
     {**ASKED, "kind": "self_plan", "unverified": True}),
]

KEPT_REQUESTS = [
    ("a request", "残薬の確認をお願いします。", "残薬の確認", None, {}, ASKED),
    ("an addressee inside the quote", "薬剤師さんへ、残薬の確認をお願いします。", "残薬の確認", None, {"to": "薬剤師"},
     {**ASKED, "to": "薬剤師"}),
    ("a plan the writer states", "明日こちらから薬を確認します。", "薬を確認", None, {"kind": "self_plan"},
     {"to": None, "kind": "self_plan", "action": "薬を確認"}),
    ("a conditional question-form request", "残薬があれば確認をお願いできますか？", "確認", None, {},
     {"to": None, "kind": "request", "action": "確認", "unverified": True}),
    # An addressee the model names is removed unless the quote or its address line names that addressee.
    ("a speaker label", "薬剤師：残薬の確認をお願いします。", "残薬の確認", "残薬の確認をお願いします", {"to": "薬剤師"},
     {**ASKED, "unverified": True}),
    ("a sender line read as the addressee", "薬剤師より: 残薬の確認をお願いします。", "残薬の確認",
     "残薬の確認をお願いします", {"to": "薬剤師"}, {**ASKED, "unverified": True}),
    ("an address line naming someone else", "看護師さんへ。残薬の確認をお願いします。", "残薬の確認",
     "残薬の確認をお願いします", {"to": "薬剤師"}, {**ASKED, "unverified": True}),
    ("an address line with a sentence between", "薬剤師さんへ。昨日はありがとうございました。残薬の確認をお願いします。",
     "残薬の確認", "残薬の確認をお願いします", {"to": "薬剤師"}, {**ASKED, "unverified": True}),
    ("a sender line with a sentence between", "看護師より。昨日はありがとうございました。残薬の確認をお願いします。",
     "残薬の確認", "残薬の確認をお願いします", {"from": "看護師"}, {**ASKED, "unverified": True}),
    ("a sender the body does not name", "残薬の確認をお願いします。", "残薬の確認", None, {"from": "看護師"},
     {**ASKED, "unverified": True}),
]

ROWS = [(field, *row) for field, rows in (
    ("symptoms", CHANGED_SYMPTOMS + KEPT_SYMPTOMS), ("meds", CHANGED_MEDS + KEPT_MEDS),
    ("requests", CHANGED_REQUESTS + KEPT_REQUESTS)) for row in rows]


def _content(document):
    return {key: value for key, value in document.items() if key not in DROP_COUNTERS}


@pytest.mark.parametrize(("field", "body", "term", "quote", "claimed", "left"), [row[:1] + row[2:] for row in ROWS],
                         ids=[f"{row[0]}: {row[1]}" for row in ROWS])
def test_what_is_left_of_a_claim(field, body, term, quote, claimed, left):
    claim = {**_USUAL[field], _TERM[field]: term, "evidence": quote or body, **claimed}
    validated = extract_validation.validate({field: [copy.deepcopy(claim)]}, body)
    (item,) = validated[field]
    assert {key: item[key] for key in _READ[field] if key in item} == left
    # A result that lost no item or evidence reads back the same, and reading it again removes nothing.
    if not any(validated.get(counter) for counter in LOSS_COUNTERS):
        again = extract_validation.validate(copy.deepcopy(_content(validated)), body)
        assert _content(again) == _content(validated)
        assert not any(again.get(counter) for counter in DROP_COUNTERS)
