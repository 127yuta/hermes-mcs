"""Fully synthetic claims fixing what the generation-13 validator lets stand as confirmed.

Each row is one written form: the body, the term a model names in it, the quote (None: the
whole body), what the model claims beyond the usual answer, and what is left of the claim.
A key missing from the result was removed as unconfirmed.
"""
import copy

import pytest

import clinical_scope
import extract_med_grounding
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
    ("after a family interview", "母と面談したところ、咳が続いているそうです。", "咳", None, {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    ("the history of a treatment", "春先に咳が出て、薬を使った経過があります。", "咳", None, {},
     {"negated": False, "subject": "patient", "unverified": True}),
    ("owner vocative", "奥様、咳が続いているとのことです。", "咳", None, {},
     {"negated": False, "status": "ongoing", "unverified": True}),
    *[("staff: " + text, text, "発熱", quote, {}, {"negated": False, "status": "ongoing", "unverified": True})
      for text, quote in [
          ("担当看護師：合成看護師Aは発熱で休みです。", None),
          ("担当看護師：合成看護師A 発熱のため欠勤。", None),
          ("担当看護師：発熱のため欠勤です。", None),
          ("担当看護師：合成看護師A\n担当者は発熱しています。", "担当者は発熱しています"),
          ("合成看護師Aは発熱で休みです。", None)]],
    *[("denial inside " + term, term + "。", term, None, {}, {**STANDS, "unverified": True})
      for term in ("軟便なし", "副反応なし", "睡眠障害なし")],
    ("absent function as negated", "排便なし。", "排便なし", None, {"negated": True},
     {**STANDS, "negated": True, "unverified": True}),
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
    ("present before a proposed treatment", "咳があるので薬の追加を検討しています。", "咳", None, {}, STANDS),
    ("short quote before a plan", "咳が出ているので薬の追加を検討しています。", "咳", "咳が出ている", {}, STANDS),
    ("denied before a proposed stop", "咳がないので薬の中止を検討しています。", "咳", None,
     {"negated": True}, {**STANDS, "negated": True}),
    ("occurring again today", "本日も食事中にむせることがあります。", "むせ", None, {}, STANDS),
    ("intermittent report", "食事中にむせることがあります。", "むせ", None, {}, STANDS),
    ("intermittent before a follow-up", "時々むせることがあるが、食事量は変わりません。", "むせ", "時々むせることがある", {}, STANDS),
    ("occurring with a follow-up", "本日も食事中にむせることがありますが、食事量は変わりません。",
     "むせ", None, {}, STANDS),
    ("interview naming the patient", "母と面談したところ、本人に咳が出ています。", "咳", None, {}, STANDS),
    ("after the treatment history", "春先は薬を使った経過がありますが、咳が続いています。", "咳", None, {}, STANDS),
    *[("denied finding: " + term, term + "。", term, None, {"negated": True}, {**STANDS, "negated": True})
      for term in ("黒い便なし", "赤い尿なし", "血の混じった便なし", "水様の便なし", "硬い便なし",
                   "アレルギーの反応なし", "皮膚の反応なし", "異常な反応なし", "痛みの表情なし", "不穏な体動なし")],
    *[("denied: " + text, text, "発熱", None, {"negated": True}, {**STANDS, "negated": True})
      for text in ("発熱：無", "発熱：−", "発熱は、ありません。", "発熱、のどの痛み、だるさはありません。")],
    *[("still current: " + text, text, term, None, {}, STANDS) for text, term in [
        ("昔から腰痛があります。", "腰痛"), ("若い頃から腰痛があります。", "腰痛"),
        ("当時から咳が続いています。", "咳"), ("この頃は腰痛が続いています。", "腰痛"),
        ("日頃は便秘があります。", "便秘"), ("3年前に転倒し、腰痛が続いています。", "腰痛"),
        ("退院前に比べ腰痛が増えています。", "腰痛"), ("入院前日に発熱があります。", "発熱"),
        ("治療歴あり、咳が続いています。", "咳"), ("咳が続いているので受診できますか。", "咳"),
        ("痛みがあり転倒リスクが高い状態です。", "痛み"), ("他の方に迷惑がかかるほど咳が出ています。", "咳"),
        ("利用者1人で歩き咳が出ています。", "咳")]],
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
    *[("no established use: " + text, text, "合成薬A", None, {}, {**IN_USE, "unverified": True}) for text in (
        "合成薬A内服中との情報は誤り。", "合成薬A内服中でしたが、中止しました。", "合成薬A朝食後→中止。",
        "合成薬A朝食後は本日で中止。", "合成薬A朝食後は止めました。", "合成薬A朝食後は休止中。",
        "合成薬A内服後に発疹あり中止。", "合成薬A開始前。", "合成薬A開始は見合わせ。",
        "合成薬A処方をお願いします。", "合成薬A頓服の希望。", "合成薬A朝食後（奥様）",
        "別の入居者 合成薬A朝食後。", "父①合成薬A内服中。", "合成薬A頓用で妻が使用。",
        "合成薬Aを希望します。", "合成薬Aの内服は希望されていません。", "合成薬Aの内服をお願いします。",
        "合成薬Aは頓用として希望しています。", "合成薬Aはアレルギーのため投与不可。")],
    *[("another owner: " + text, text, "合成薬A", None, {},
       {"status": "current", "negated": False, "action": "none", "unverified": True})
      for text in ("奥様 合成薬A朝食後。", "奥様 合成薬Aを内服中。", "担当看護師：合成看護師Aは合成薬Aを内服しています。")],
    *[("no affirmative predicate: " + text, text, "合成薬A", quote, {},
       {"status": "current", "subject": "patient", "action": "none", "unverified": True})
      for text, quote in [
          ("合成薬A内服中ではありません。", None), ("合成薬Aは内服中ではありません。", None),
          ("合成薬Aを内服できません。", None), ("合成薬Aは朝食後、合成薬Bを内服中。", None),
          ("合成薬Aは朝食後、弟が服用中。", None), ("合成薬Aは朝食後、中止しました。", None),
          ("合成薬Aは朝食後、夕食後に内服中。", "合成薬Aは朝食後")]],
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
    ("today's plan is not use", "合成薬Aの導入を本日検討しています。", "合成薬A", None, {},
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
    ("current use before another proposal", "合成薬Aを内服しているので合成薬Bの追加を検討しています。",
     "合成薬A", None, {}, IN_USE),
    ("a schedule before another proposal", "合成薬Aは今も毎朝内服しているので合成薬Bを検討しています。",
     "合成薬A", None, {}, IN_USE),
    ("still taken after a proposed stop", "合成薬Aの中止を検討していましたが現在は朝夕に飲んでいます。",
     "合成薬A", None, {}, IN_USE),
    *[("recipient or ongoing use: " + text, text, "合成薬A", None, {}, IN_USE) for text in (
        "看護師Aが本人に合成薬Aを投与しました。", "看護師が本人に合成薬Aを投与しました。",
        "妻が本人に合成薬Aを投与しました。", "合成薬Aを朝食後に内服しています。吸入は使用していません。",
        "数年前に合成薬Aを開始して現在も内服しています。", "数年前に合成薬Aを開始して、現在も内服しています。",
        "数年前に合成薬Aを開始して現在も毎朝内服しています。", "数年前に合成薬Aを開始して現在も朝夕に飲んでいます。")],
    *[("ongoing: " + text, text, "合成薬A", None, {}, IN_USE) for text in (
        "合成薬Aは中止していません。", "合成薬Aは中止されていません。", "合成薬Aは中止後に再開し内服中。",
        "合成薬Aは拒否なく内服されています。", "合成薬Aはアレルギーなく内服しています。",
        "合成薬Aは朝食後、夕食後に内服中。", "合成薬Aの内服を拒否していたが今朝から再開しました。")],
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
    ("two competing addresses in the quote", "薬剤師さんへ：看護師さんへ残薬の確認をお願いします。", "残薬の確認",
     None, {"to": "薬剤師"}, {**ASKED, "unverified": True}),
    ("an explicit contact after the addressee", "薬剤師さんへ：看護師さんへ連絡をお願いします。", "連絡",
     None, {"to": "薬剤師"}, {"to": "薬剤師", "kind": "request", "action": "連絡"}),
    *[("conflicting recipient " + mark, "薬剤師さんへ" + mark + "看護師さんへ残薬の確認をお願いします。", "残薬の確認",
       "看護師さんへ残薬の確認をお願いします", {"to": "薬剤師"}, {**ASKED, "unverified": True}) for mark in (": ", "、")],
    ("date as sender", "明日から: 残薬の確認をお願いします。", "残薬の確認", "残薬の確認をお願いします",
     {"from": "明日"}, {**ASKED, "unverified": True}),
    *[("question: " + end, "看護師さんへ質問です。残薬の確認は" + end, "残薬の確認", "残薬の確認は" + end,
       {"to": "看護師", "kind": "question"}, {**ASKED, "to": "看護師", "kind": "question"})
      for end in ("可能ですか。", "できますか。", "可能でしょうか？")],
    ("conditional permission", "発熱があれば残薬の確認は可能ですか。", "残薬の確認", None,
     {"kind": "question"}, {**ASKED, "kind": "question", "unverified": True}),
    ("visit worker", "看護師は次回訪問時に残薬の確認をお願いします。", "残薬の確認", None,
     {"to": "看護師"}, {**ASKED, "to": "看護師"}),
    ("other visit worker", "薬剤師は次回訪問時に残薬の確認をお願いします。", "残薬の確認", None,
     {"to": "看護師"}, {**ASKED, "unverified": True}),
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


@pytest.mark.parametrize(("report", "verified"), [
    ("咳があるので薬の追加を検討しています。", True),
    ("咳がみられるため訪問の方向で調整しています。", True),
    ("咳が続いており受診を検討中です。", True),
    ("咳は昨日から続いているため受診を検討中です。", True),
    ("咳が続いていて訪問を検討しています。", True),
    ("咳は現在も出ているため受診を検討中です。", True),
    ("咳があり訪問を検討中です。", True),
    ("咳がありますので明日の訪問を予定しています。", True),
    ("咳が本日も強く出ていますので受診を予定しています。", True),
    ("咳は現在も頻繁にみられるため訪問を検討中です。", True),
    ("咳がやや強く続いており受診を検討しています。", True),
    ("咳が強く出た場合のみ受診を予定しています。", False),
    ("咳が本日も強く出ているかを確認する予定です。", False),
    ("咳が本日も強く出ているかもしれないので受診を予定しています。", False),
    ("妻は咳が本日も強く出ていますので受診を予定しています。", False),
    ("昨日は咳があるので薬の追加を検討していました。", False),
    ("母に咳があるので薬の追加を検討しています。", False),
    ("咳があれば薬の追加を検討しています。", False),
    ("咳が続いているのであれば受診を検討します。", False),
    ("咳の有無を確認する方向で調整中です。", False),
    ("咳があるかを確認する予定です。", False),
    ("咳があるのではないかと確認を検討しています。", False),
    ("咳があることを確認するため往診を検討しています。", False),
    ("咳を予防するため薬の追加を検討しています。", False),
])
def test_plan_does_not_change_the_finding_that_prompted_it(report, verified):
    _assert_current_symptom(report, "咳", verified)


def _assert_current_symptom(report, term, verified):
    import extract_quality

    drops = {}
    raw = dict(STANDS, text=term, evidence=report)
    result = extract_validation.validate({"symptoms": [raw]}, report, drops)
    finding, = result["symptoms"]
    assert (not finding.get("unverified")) is verified
    if verified:
        assert finding["status"] == "ongoing" and finding["evidence"] == report
        assert not any(result.get(counter) for counter in DROP_COUNTERS)
        assert not extract_quality.repair_drops(drops)


@pytest.mark.parametrize("report,verified", [
    ("食事中にむせることがあります。", True),
    ("ときどきむせることがある", True),
    ("食事中にむせることがありますが、食事量は変わりません。", True),
    ("注意事項：食事中にむせることがあります。", False),
    ("注意事項：\n食事中にむせることがあります。", False),
    ("【注意事項】\r\n・食事中にむせることがあります。", False),
    ("注意事項：\n観察記録：本日も食事中にむせることがあります。", True),
    ("注意事項：\n水分に注意。食事中にむせることがあります。", True),
    ("注意事項：\n水分に注意。\n食事中にむせることがあります。", True),
    ("今後むせることがあります。", False),
    ("食事中にむせることがあるので注意。", False),
    ("食事中にむせることがありますか。", False),
    ("むせることがあるかもしれません。", False),
    ("むせることがある場合は連絡してください。", False),
    ("母は食事中にむせることがあります。", False),
    ("以前は食事中にむせることがあると話していました。", False),
])
def test_intermittent_symptom_must_be_a_patient_report(report, verified):
    for term in ("むせ", "むせる"):
        _assert_current_symptom(report, term, verified)


def test_current_symptom_and_proposed_drug_stand_together_without_a_repair():
    import extract_quality

    body = "咳があるので合成薬Aの追加を検討しています。"
    raw = {"symptoms": [dict(STANDS, text="咳", evidence=body)],
           "meds": [dict(IN_USE, name="合成薬A", status="planned", action="start", evidence=body)]}
    drops = {}
    result = extract_validation.validate(raw, body, drops)
    for field, expected in (("symptoms", "ongoing"), ("meds", "planned")):
        item, = result[field]
        assert item["status"] == expected and not item.get("unverified")
        assert item["evidence"] == body
    assert not any(result.get(counter) for counter in DROP_COUNTERS)
    assert not extract_quality.repair_drops(drops)


@pytest.mark.parametrize(("prefix", "condition", "verified"), [
    ("排尿がない場合は、", "排尿", False),
    ("排尿がない場合は、", "ない場合", False),
    ("排尿がない場合は、", "場合", False),
    ("排尿がない場合は、", "排尿がない場合", True),
    ("排尿がない場合、", None, False),
    ("排尿がない場合、", "排尿がない場合", True),
    ("排尿がない場合以外は、", "排尿がない場合", False),
    ("排尿がない場合以外は、", "排尿がない場合以外", True),
    ("排尿がない場合に限り、", "排尿がない場合", False),
    ("熱が下がらなければ、", "熱が下がらなければ", True),
    ("熱が下がらなければ、", "熱", False),
    ("薬剤師さんへ：体温が38.0℃以上のときは、", "0℃以上のとき", False),
    ("薬剤師さんへ：体温が38.0℃以上のときは、", "体温が38.0℃以上のとき", True),
    ("薬剤師さんへ：体温が38.0℃以上のときは、", "38.0℃以上のとき", True),
    ("念のため、もし体温が３８．５℃以上なら、", "３８．５℃以上なら", True),
    ("体温が３８．５℃以上なら、", "８．５℃以上なら", False),
    ("体温が38.5℃以上なら、", "5℃以上なら", False),
    ("体温が38.5℃以上なら、", "℃以上なら", False),
    ("体温が38.5℃以上なら、", "以上なら", False),
    ("SpO₂が90%以下なら、", "90%以下なら", True),
    ("発熱がなく、血圧が160以上なら、", "160以上なら", False),
    ("血圧が160以上、かつ体温が38度以上なら、", "38度以上なら", False),
    ("水分量が1,000mL未満のときは、", "000mL未満のとき", False),
    ("水分量が1,000mL未満のときは、", "水分量が1,000mL未満のとき", True),
    ("発熱したら、息苦しい場合は、", "発熱したら", False),
    ("念のため、発熱したら", "発熱したら", True),
    ("念の為，もし発熱したら", "発熱したら", True),
    ("看護師へ、念のため、発熱したら", "発熱したら", True),
    ("看護師へ、本人が発熱したら", "発熱したら", True),
    ("本人がもし発熱したら", "発熱したら", True),
    ("別の患者が発熱したら", "発熱したら", False),
    ("母が発熱したら", "発熱したら", False),
    ("本人の体温が38.5℃以上なら", "8.5℃以上なら", False),
    ("明日までに本人が発熱したら", "発熱したら", False),
    ("念のため、発熱がなく、血圧が160を超えたら", "血圧が160を超えたら", False),
    ("体温が38度以上、念のため、咳が出たら", "咳が出たら", False),
    ("念のため、体温が38度以上、かつ咳が出たら", "咳が出たら", False),
    ("発熱時は医師へ相談しました。", None, True),
    ("次回訪問時に、", None, True),
    ("本日10時、", None, True),
])
def test_request_condition_must_cover_the_original_qualifier_without_another_model_call(prefix, condition, verified):
    import extract_quality
    action = "看護師へ連絡をお願いします。"
    body = prefix + action
    for quote in ({body, body[prefix.index(condition):]} if condition else {action}):
        raw = dict(kind="request", action="連絡", evidence=quote, condition=condition)
        drops = {}
        result = extract_validation.validate({"requests": [raw]}, body, drops)
        item, = result["requests"]
        assert item["action"] == "連絡" and item.get("condition") == condition
        assert (not item.get("unverified")) is verified
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body) == result


@pytest.mark.parametrize(("prefix", "action", "kind", "recipient", "condition", "verified"), [
    ("医師へ質問です。", "合成薬は今週も継続でよろしい", "question", "医師", None, True),
    ("医師へ質問です。", "合成薬は今週も継続でよろしい", "request", "医師", None, False),
    ("医師へ質問です。", "合成薬は今週も継続でよろしい", "question", "看護師", None, False),
    ("薬剤師へ：発熱したら、", "医師に提案", "request", "薬剤師", "発熱したら", True),
    ("薬剤師へ：発熱したら、", "医師に提案", "request", "医師", "発熱したら", False),
    ("薬剤師へ：発熱したら、", "母に提案", "request", "薬剤師", "発熱したら", False),
    ("介護士へ：咳が続く場合、", "訪問看護へ電話で知らせ", "request", "介護士", "咳が続く場合", True),
    ("介護士へ：咳が続く場合、", "訪問看護へ電話で知らせて", "request", "介護士", "咳が続く場合", True),
    ("介護士へ：咳が続く場合、", "訪問看護へ電話で知らせ", "request", "訪問看護", "咳が続く場合", False),
    ("介護士へ：咳が続く場合、", "訪問看護へ電話で知らせ", "request", "介護士", None, False),
    ("医師へ：記録を確認してください。看護師へ：", "状況を報告", "request", "看護師", None, True),
    ("医師へ：記録を確認してください。看護師へ：", "状況を報告", "request", "医師", None, False),
])
def test_the_address_belongs_to_the_request_not_the_contact_inside_it(
        prefix, action, kind, recipient, condition, verified):
    if action.endswith("よろしい"):
        tail = "でしょうか。"
    elif action.endswith(("知らせ", "知らせて")):
        tail = "ください。" if action.endswith("て") else "てください。"
    else:
        tail = "してください。"
    body = prefix + action + tail
    for quote in {body, body.split("。")[-2]}:
        raw = dict(action=action, evidence=quote, condition=condition, kind=kind, to=recipient)
        result = extract_validation.validate({"requests": [raw]}, body)
        item, = result["requests"]
        assert (not item.get("unverified")) is verified
        if verified:
            assert (item["to"], item["action"], item.get("condition")) == (recipient, action, condition)
            assert extract_validation.validate(copy.deepcopy(result), body) == result


@pytest.mark.parametrize("link", ["かつ", "または", "もしくは", "かつ、"])
@pytest.mark.parametrize("address", ["", "医師へ、"])
def test_a_partial_condition_cannot_skip_a_comparison_before_a_comma(link, address):
    whole = "体温が38度以上、" + link + "咳が出たら"
    question = "入浴は可能ですか。"
    body = address + whole + question
    for cond in (whole, link + "咳が出たら", "咳が出たら"):
        for evidence in (body, cond + question):
            raw = dict(kind="question", action="入浴", evidence=evidence, condition=cond)
            result = extract_validation.validate({"requests": [raw]}, body)
            item, = result["requests"]
            assert item["condition"] == cond
            assert (not item.get("unverified")) is (cond == whole)
            assert extract_validation.validate(copy.deepcopy(result), body) == result


@pytest.mark.parametrize(("prefix", "own", "action", "independent"), [
    ("念のため、", "発熱したら", "訪問", True),
    ("本人が", "発熱したら", "医師に連絡", True),
    ("もしご本人に", "発熱があれば", "医師に連絡", True),
    ("本人に", "電話があったら", "医師に連絡", False),
    ("利用者様に", "荷物が届いたら", "看護師に報告", False),
    ("本人に", "咳止めが届いたら", "看護師に報告", False),
    ("本人の", "家族が来たら", "医師に連絡", False),
    ("患者さんに", "咳が出たら", "医師に連絡", True),
    ("念のため、利用者様が", "発熱したら", "訪問", True),
    ("患者さんの体温が", "38.5℃以上なら", "医師に連絡", True),
    ("本人が発熱せず、", "咳が出たら", "訪問", False),
    ("発熱がなく、本人が", "咳をしたら", "訪問", False),
    ("発熱の場合は医師へ連絡し、", "平常の場合", "血圧を測定", True),
    ("発熱したら医師に連絡し、", "発熱がなければ", "経過を記録", True),
    ("発熱がなければ看護師に報告し、", "発熱があれば", "医師に連絡", True),
    ("咳がある場合は医師に相談し、", "咳がない場合", "経過を記録", True),
    ("発熱したら医師に連絡し、", "発熱が続いたら", "再度連絡", False),
    ("発熱したら検温を実施し、", "発熱がなければ", "経過を記録", False),
    ("発熱したら検温を実施して、", "息苦しい場合", "医師に連絡", True),
    ("発熱したら体温を測定し、", "咳が出たら", "医師に連絡", True),
    ("発熱したら検温を実施して、", "38度以上なら", "医師に連絡", False),
    ("発熱したら体温を測定し、", "体温が38℃以上なら", "医師に連絡", False),
    ("息苦しい場合はSpO2を測定して、", "９０％未満なら", "医師に連絡", False),
    ("発熱したら検温を実施して、", "その結果が高ければ", "医師に連絡", False),
    ("発熱したら検温を実施して、", "高熱の場合", "医師に連絡", False),
    ("発熱したら体温を確認し、", "38度以上なら", "医師に連絡", False),
    ("発熱したら検温を実施して、", "発熱が続いたら", "医師に連絡", False),
    ("発熱したら検温を実施して、", "異常があれば", "訪問", False),
    ("発熱したら検温を実施して、", "平常の場合", "訪問", False),
    ("発熱したら医師に連絡し、", "返事がなければ", "家族に報告", False),
    ("発熱がなく、", "血圧が160を超えたら", "訪問", False),
    ("発熱したら、", "息苦しい場合", "訪問", False),
    ("体温が38度以上、かつ", "咳が出たら", "訪問", False),
])
def test_a_second_condition_needs_a_separate_action_to_stand_alone(prefix, own, action, independent):
    import extract_quality
    tail = ("は" if own.endswith("場合") else "") + action + "してください。"
    body = prefix + own + tail
    for quote in (body, own + tail):
        claim = dict(kind="request", action=action, evidence=quote, condition=own)
        drops = {}
        result = extract_validation.validate({"requests": [claim]}, body, drops)
        item, = result["requests"]
        assert (not item.get("unverified")) is independent
        assert item["condition"] == own
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body) == result
    if not independent:
        claim.update(evidence=body, condition=prefix + own)
        drops = {}
        result = extract_validation.validate({"requests": [claim]}, body, drops)
        item, = result["requests"]
        assert not item.get("unverified")
        assert item["condition"] == prefix + own
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body) == result


@pytest.mark.parametrize("limit", ["38度以上なら", "38度以上で", "３８℃以上は", "38度を超えると", "38度以上の場合は"])
@pytest.mark.parametrize("action", ["連絡", "医師に連絡"])
@pytest.mark.parametrize("step", ["体温を確認して、", "体温を測定し、"])
def test_a_second_condition_keeps_both_the_measurement_trigger_and_the_result(limit, action, step):
    import extract_quality
    before = "発熱したら"
    whole = before + step + limit
    tail = "医師に連絡してください。"
    body = whole + tail
    for condition in (before, limit, whole):
        drops = {}
        raw = dict(kind="request", action=action, condition=condition, evidence=body)
        result = extract_validation.validate({"requests": [raw]}, body, drops)
        item, = result["requests"]
        assert item["action"] == action and item["condition"] == condition
        assert (not item.get("unverified")) is (condition == whole)
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body) == result
    # The model cannot supply text it left out of its own evidence.
    raw.update(condition=whole, evidence=limit + tail)
    item, = extract_validation.validate({"requests": [raw]}, body)["requests"]
    assert item.get("unverified") and not item.get("condition")


@pytest.mark.parametrize("separator", ["、\n", "、\r\n  ", "\n", "，\n"])
def test_a_second_condition_across_a_continued_action_is_not_a_separate_request(separator):
    import extract_quality
    prefix = "発熱したら検温を実施して"
    limit = "38度以上なら"
    full = prefix + separator + limit
    joined = prefix + separator.strip() + limit
    tail = "医師に連絡してください。"
    body = full + tail
    for value, quote, verified in [(limit, body, False), (limit, limit + tail, False),
                                   (full, body, True), (joined, body, True)]:
        raw = dict(kind="request", action="医師に連絡", evidence=quote, condition=value)
        drops = {}
        result = extract_validation.validate({"requests": [raw]}, body, drops)
        item, = result["requests"]
        assert (not item.get("unverified")) is verified
        assert item["condition"] == (joined if verified else limit) and item["evidence"] == quote
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body) == result


@pytest.mark.parametrize("separator", ["。\n", "、\n\n", "、\n別の依頼です。\n"])
def test_a_second_condition_does_not_inherit_another_request_across_a_break(separator):
    tail = "38度以上なら医師に連絡してください。"
    body = "発熱したら検温を実施して" + separator + tail
    for evidence in (body, tail):
        raw = dict(kind="request", action="医師に連絡", evidence=evidence, condition="38度以上なら")
        item, = extract_validation.validate({"requests": [raw]}, body)["requests"]
        assert item["condition"] == "38度以上なら" and not item.get("unverified")


@pytest.mark.parametrize("recipient", ["看護師", "医師"])
def test_a_visit_request_addresses_the_professional_making_the_visit(recipient):
    body = "看護師は明日の訪問で医師に連絡してください。"
    for quote in (body, "医師に連絡してください", "連絡してください"):
        claim = dict(kind="request", action="連絡", evidence=quote, to=recipient)
        result = extract_validation.validate({"requests": [claim]}, body)
        item, = result["requests"]
        assert (not item.get("unverified")) is (recipient == "看護師")
        assert item["to"] == (recipient if recipient == "看護師" else None)
        assert not any(result.get(key) for key in LOSS_COUNTERS)


@pytest.mark.parametrize(("header", "claims", "verified"), [
    ("薬剤師さんへ", {"to": "薬剤師"}, True),
    ("看護師より", {"from": "看護師"}, True),
    ("看護師より\r\n薬剤師さんへ", {"to": "薬剤師", "from": "看護師"}, True),
    ("薬剤師さんへ\n", {"to": "薬剤師"}, False),
    ("薬剤師さんへ\n前件は完了しました。", {"to": "薬剤師"}, False),
    ("看護師より\n前件は完了しました。", {"from": "看護師"}, False),
    ("薬剤師さんへ\n看護師さんへ", {"to": "薬剤師"}, False),
    ("明日から", {"from": "明日"}, False),
])
def test_only_an_adjacent_address_or_sender_line_belongs_to_the_request(header, claims, verified):
    action = "残薬の確認をお願いします。"
    body = header + "\n" + action
    for evidence in (body, action):
        raw = dict(kind="request", action="残薬の確認", evidence=evidence, **claims)
        item, = extract_validation.validate({"requests": [raw]}, body)["requests"]
        assert (not item.get("unverified")) is verified
        assert all(item.get(key) == (value if verified else None) for key, value in claims.items())


@pytest.mark.parametrize(("following", "denied"), [
    ("吸入は使用していません。", False),
    ("妻は内服していません。", False),
    ("現在は飲めていません。", True),
    ("本人は今朝から全く服用できていません。", True),
    ("同薬は服用できていません。", True),
    ("現在は、服用できていません。", True),
    ("\n現在は、服用できていません。", True),
    ("現在は、同薬は、服用できていません。", True),
    ("同剤は現在，服用していません。", True),
    ("この薬は, 飲めていません。", True),
    ("現在は、妻は服用できていません。", False),
    ("現在は、合成薬Bを服用できていません。", False),
    ("服用していないのは合成薬Bです。", False),
    ("飲めていないのは母です。", False),
    ("飲めていないのは今日だけです。", True),
])
def test_a_denial_must_belong_to_the_same_medication(following, denied):
    body = "合成薬Aを朝食後に内服しています。" + following
    raw = dict(IN_USE, name="合成薬A", evidence=body)
    result = extract_validation.validate({"meds": [raw]}, body)
    item, = result["meds"]
    assert ("negated" not in item) is denied
    assert bool(item.get("unverified")) is denied
    assert result.get("_evidence_dropped", 0) == int(denied)


@pytest.mark.parametrize(("prefix", "when", "confirmed"), [
    ("明日、", "明日", True), ("明日の午前中、", "明日の午前中", True),
    ("看護師へ、明日、", "明日", True), ("明日、念のため、", "明日", True),
    ("２０２６年１２月２５日、", "2026年12月25日", True),
    ("本日10時までに、", "本日10時までに", True),
    ("明日までに", "明日までに", False), ("明日", "明日", False),
    ("明日10時までに", "明日10時までに", False), ("明日までに　", "明日までに", False),
    ("明日の午前中に", "明日の午前中に", False),
    ("明日、", None, False), ("明日、", "今日", False), ("明日の午前中、", "明日", False),
    ("2月31日、", "2月31日", False), ("解熱せず、", "解熱せず", False),
    ("血圧が160を超え、", "血圧が160を超え", False),
    ("明日、血圧が160を超え、", "明日", False),
    ("明日、血圧が160を超え、", "明日、血圧が160を超え", False),
])
def test_request_condition_excludes_only_a_separately_grounded_schedule(prefix, when, confirmed):
    import extract_quality

    tail = "発熱したら医師に連絡してください。"
    body = prefix + tail
    for evidence in (body, tail):
        raw = dict(kind="request", action="医師に連絡", condition="発熱したら", evidence=evidence, due_text=when)
        drops = {}
        result = extract_validation.validate({"requests": [raw]}, body, drops)
        item, = result["requests"]
        assert (not item.get("unverified")) is (confirmed and evidence == body)
        if confirmed and evidence == body:
            assert item["condition"] == "発熱したら" and item["due_text"] == when
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body) == result


@pytest.mark.parametrize(("condition", "when", "verified"), [
    ("明日、発熱したら", "明日", True), ("明日までに発熱したら", None, True),
    ("明日までに発熱したら", "明日までに", False),
])
def test_request_condition_preserves_the_date_of_the_trigger(condition, when, verified):
    body = condition + "医師に連絡してください。"
    raw = dict(kind="request", action="医師に連絡", condition=condition, evidence=body, due_text=when)
    item, = extract_validation.validate({"requests": [raw]}, body)["requests"]
    assert (not item.get("unverified")) is verified
    assert item["condition"] == condition
    assert item.get("due_text") == (when if verified else None)


@pytest.mark.parametrize(("when", "date", "verified"), [
    (None, None, True), ("2026年12月25日までに", None, False),
    (None, "2026-12-25", False), ("2026年12月26日までに", "2026-12-26", True),
])
def test_request_condition_dates_must_not_become_action_deadlines(when, date, verified):
    import extract_quality

    condition = "2026年12月25日までに発熱したら"
    body = condition + "、2026年12月26日までに医師に連絡してください。"
    raw = dict(kind="request", action="医師に連絡", condition=condition, evidence=body, due_text=when, due=date)
    drops = {}
    result = extract_validation.validate({"requests": [raw]}, body, drops)
    item, = result["requests"]
    assert (not item.get("unverified")) is verified
    assert item["condition"] == condition
    assert item.get("due") == (date if verified else None)
    assert item.get("due_text") == (when if verified else None)
    assert not extract_quality.repair_drops(drops)
    assert extract_validation.validate(copy.deepcopy(result), body) == result


@pytest.mark.parametrize("first", ["合成薬A朝食後", "合成薬Aを内服しています", "合成薬Aを朝夕に飲んでいます"])
@pytest.mark.parametrize(("following", "denied"), [
    ("同薬は服用できていません。", True), ("同剤は、使用していません。", True),
    ("同薬を服用していません。", True), ("合成薬Aは、現在は服用できていません。", True),
    ("合成薬Aは服用できていません。", True), ("合成薬Ａは服用できていません。", True),
    ("現在は、服用していないのは合成薬Aです。", True),
    ("同薬は、服用できていませんか？", False), ("同薬は服用できていない場合に連絡してください。", False),
    ("同薬は、服用していないのは別の入居者です。", False),
    ("同薬は妻が服用していません。", False), ("合成薬ABは服用できていません。", False),
    ("本日、合成薬Aは昨日は服用していないと判明しました。", False),
    ("合成薬Aは本日、昨日は服用していないと判明しました。", False),
    ("合成薬Bは服用できていません。", False), ("合成薬Bは毎朝内服。同薬は服用できていません。", False),
    ("別の報告です。同薬は服用できていません。", False),
])
def test_a_denial_can_correct_a_short_quote_but_only_for_an_explicit_same_drug(first, following, denied):
    import extract_quality
    from medication_queries import med_is_patient_current

    body = first + "。" + following
    for quote in (first, first + "。"):
        drops = {}
        raw = dict(IN_USE, name="合成薬A", evidence=quote)
        result = extract_validation.validate({"meds": [raw]}, body, drops)
        item, = result["meds"]
        assert med_is_patient_current(item) is not denied
        assert item["evidence"] == quote
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body)["meds"] == [item]


@pytest.mark.parametrize(("continuation", "in_use"), [
    ("同薬は昨日は服用できていませんでした。", True),
    ("同薬は昨日から服用できていません。", False),
    ("同薬は本日、昨日は服用していないことが分かりました。", True),
    ("今朝、同薬は昨日は服用していないと確認しました。", True),
    ("本日、本人は昨日は服用していないと判明しました。", True),
    ("同薬は本日、昨日から服用できていないと判明しました。", False),
    ("同薬は昨日から本日まで服用していません。", False),
    ("同薬は昨日も今日も服用していません。", False),
    ("同薬は昨日も、今朝も服用していません。", False),
    ("同薬は今日も、昨日も服用していません。", False),
    ("同薬は今日と昨日、服用していません。", False),
    ("同薬は本日・昨日は服用していません。", False),
    ("同薬は本日、昨日とも服用していません。", False),
    ("同薬は本日、昨日ともに服用していません。", False),
    ("同薬は昨日、本日共に服用していません。", False),
    ("同薬は本日と昨日の両日とも服用していません。", False),
    ("同薬は本日、昨日いずれも服用していません。", False),
    ("同薬は本日、昨日どちらも服用していませんか？", True),
    ("同薬は本日、昨日とも服用していないのは妻です。", True),
    ("同薬は本日、昨日とも服用していなければ連絡してください。", True),
    ("昨日も合成薬Aを今日も服用していません。", False),
    ("同薬は昨日と今日、服用していません。", False),
    ("同薬は昨日も今日も服用していませんか？", True),
    ("同薬は昨日も今日も服用していないのは妻です。", True),
    ("同薬は内服していませんでしたが、今日は飲んでいます。", True),
    ("同薬は内服していないと思っていましたが、現在は毎朝内服中です。", True),
    ("同薬は内服していませんでしたが、今日は妻が飲んでいます。", False),
    ("同薬は内服していませんでしたが、今日は合成薬Bを飲んでいます。", False),
    ("同薬は飲んでいませんよね？", True),
    ("同薬は飲んでいません。どうすればよいですか？", False),
])
def test_a_denial_has_its_own_time_and_subject(continuation, in_use):
    import extract_quality
    from medication_queries import med_is_patient_current

    first = "合成薬Aを本日内服しています"
    body = first + "。" + continuation
    for quote in (first, body):
        drops = {}
        raw = dict(IN_USE, name="合成薬A", evidence=quote)
        result = extract_validation.validate({"meds": [raw]}, body, drops)
        item, = result["meds"]
        assert med_is_patient_current(item) is in_use
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body)["meds"] == [item]


@pytest.mark.parametrize(("first", "action", "denial", "in_use"), [
    ("を内服しています", "none", "追加", True), ("を本日内服しています", "none", "開始", True),
    ("を朝夕に飲んでいます", "none", "再開", True), ("を内服しています", "none", "処方", True),
    ("を内服しています", "none", "服用", False), ("を内服しています", "none", "内服", False),
    ("を追加しました", "start", "追加", False), ("を開始しました", "start", "開始", False),
])
def test_a_denial_of_a_new_order_does_not_contradict_existing_use(first, action, denial, in_use):
    import extract_quality
    from medication_queries import med_is_patient_current

    first = "合成薬A" + first
    body = first + "。同薬は" + denial + "していません。"
    for quote in (first, body):
        drops = {}
        raw = dict(IN_USE, name="合成薬A", action=action, evidence=quote)
        result = extract_validation.validate({"meds": [raw]}, body, drops)
        item, = result["meds"]
        assert med_is_patient_current(item) is in_use
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body)["meds"] == [item]


@pytest.mark.parametrize("owner", ["合成薬Bを", "妻が"])
def test_a_medication_belongs_to_its_own_continuation_after_a_past_start(owner):
    from medication_queries import med_is_patient_current

    body = "数年前に合成薬Aを開始して現在も" + owner + "毎朝内服しています。"
    raw = dict(IN_USE, name="合成薬A", evidence=body)
    item, = extract_validation.validate({"meds": [raw]}, body)["meds"]
    assert not med_is_patient_current(item)


@pytest.mark.parametrize("first", ["合成薬Aを朝食後に内服しています。", "合成薬Aを内服しています。"])
@pytest.mark.parametrize(("second", "denied"), [
    ("現在は、服用できていません。", True),
    ("本人は、服用できていません。", True),
    ("同薬は、服用できていません。", True),
    ("服用していないのは合成薬Aです。", True),
    ("現在は、服用していないのは合成薬Ａです。", True),
    ("服用していないのは同薬です。", True),
    ("服用していないのは本人です。", True),
    ("服用していないのは合成薬ABです。", False),
    ("服用していないのは合成薬Bです。", False),
    ("現在は、服用していないのは合成薬Bです。", False),
    ("現在は、合成薬Bを服用していません。", False),
    ("現在は、服用していないのは別の患者です。", False),
    ("現在は、服用していないのは別の入居者です。", False),
    ("現在は、服用していないのは隣の部屋の利用者さんです。", False),
    ("現在は、服用していないのは同室者です。", False),
    ("現在は、服用していないのは入居者2名です。", False),
    ("現在は、服用していないのは看護師Aです。", False),
])
def test_a_denial_does_not_cross_a_named_medicine(first, second, denied):
    import extract_quality
    body = first + second
    claims = [dict(IN_USE, name="合成薬A", evidence=body)]
    if "合成薬B" in second:
        claims.append(dict(IN_USE, name="合成薬B", evidence=second, negated=True))
    drops = {}
    result = extract_validation.validate({"meds": claims}, body, drops)
    first_item = result["meds"][0]
    assert bool(first_item.get("unverified")) is denied
    assert ("negated" not in first_item) is denied
    assert not extract_quality.repair_drops(drops)
    assert extract_validation.validate(copy.deepcopy(result), body)["meds"][0] == first_item


@pytest.mark.parametrize(("predicate", "ending", "denied"), [
    ("服用できていません", "か？", False),
    ("服用できていません", "か。", False),
    ("服用できていません", "？", False),
    ("服用できていない", "場合のみ連絡してください。", False),
    ("服用できていない", "ときは電話してください。", False),
    ("服用できていない", "なら相談してください。", False),
    ("服用できていない", "のであれば連絡してください。", False),
    ("服用できていない", "ようでしたら連絡してください。", False),
    ("服用できていない", "状態でしょうか。", False),
    ("服用できていない", "のではないですか？", False),
    ("服用できていない", "とのことですか？", False),
    ("飲めていない", "か確認してください。", False),
    ("服用していない", "かもしれません。", False),
    ("服用していない", "のは本人ですか？", False),
    ("服用していない", "のは本人でしょうか。", False),
    ("服用していない", "のは本人なら連絡してください。", False),
    ("服用していない", "のは別の入居者です。", False),
    ("服用できていません", "。", True),
    ("服用できていません", "から連絡しました。", True),
    ("服用できていない", "状態です。", True),
    ("飲めていない", "との報告がありました。", True),
    ("飲めていない", "とのことです。", True),
    ("服用できていない", "ので、どうすればよいですか？", True),
    ("服用できていません", "。次回はいつですか？", True),
])
def test_a_denial_must_be_reported_even_when_the_quote_omits_the_ending(predicate, ending, denied):
    import extract_quality
    prefix = "合成薬Aを内服しています。同薬は、" + predicate
    body = prefix + ending
    for quote in (body, prefix):
        drops = {}
        raw = dict(IN_USE, name="合成薬A", evidence=quote)
        result = extract_validation.validate({"meds": [raw]}, body, drops)
        item, = result["meds"]
        assert bool(item.get("unverified")) is denied
        assert ("negated" not in item) is denied
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body)["meds"][0] == item


@pytest.mark.parametrize("ending", ["服用できていませんか？", "服用できていない場合のみ連絡してください。"])
def test_a_denial_cannot_establish_current_use_without_an_earlier_report(ending):
    body = "合成薬Aは、" + ending
    raw = dict(IN_USE, name="合成薬A", evidence=body)
    item, = extract_validation.validate({"meds": [raw]}, body)["meds"]
    assert item["unverified"]


@pytest.mark.parametrize(("first", "in_use"), [
    ("合成薬Aの残薬は3錠です。", False),
    ("合成薬Aを持参しました。", False),
    ("合成薬Aの保管場所を確認しました。", False),
    ("合成薬Aは朝食後です。", False),
    ("合成薬Aは妻が服用しています。", False),
    ("合成薬Aの代わりに合成薬Bを内服しています。", False),
    ("合成薬Aを内服しています。", True),
    ("合成薬Aは毎朝内服中です。", True),
    ("合成薬Aを朝食後に内服しています。", True),
    ("合成薬Aを朝1錠服用している。", True),
    ("合成薬Aを朝食後に飲んでいます。", True),
    ("合成薬Aを朝夕に飲んでいます。", True),
    ("合成薬Aを朝・昼・夕に飲んでいます。", True),
    ("合成薬Aを朝夕に飲みたい。", False),
    ("合成薬Aの残薬です。", False),
    ("合成薬Aは服用を継続しています。", True),
    ("合成薬Aを1錠ずつ毎朝服用しています。", True),
    ("合成薬Aの残薬を服用しています。", True),
    ("合成薬Aを服用したい。", False),
])
@pytest.mark.parametrize(("predicate", "ending"), [
    ("服用できていません", "か？"), ("服用できていない", "場合は連絡してください。"),
])
def test_a_denial_in_a_question_needs_an_independent_report_of_use(first, in_use, predicate, ending):
    import extract_quality
    from medication_queries import med_is_patient_current

    prefix = first + "同薬は、" + predicate
    body = prefix + ending
    for quote in (body, prefix):
        drops = {}
        raw = dict(IN_USE, name="合成薬A", evidence=quote)
        result = extract_validation.validate({"meds": [raw]}, body, drops)
        item, = result["meds"]
        assert med_is_patient_current(item) is in_use
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body)["meds"] == [item]


@pytest.mark.parametrize("stock", [
    "の残薬は3錠です。", "の残数は3錠。", "は在庫が３錠あります。", "の残薬を確認しました。", "の残薬が3錠残っています。",
])
def test_a_denial_omitted_from_a_stock_only_quote_does_not_change_the_patient_context(stock):
    import extract_quality
    from medication_queries import med_is_patient_current

    record = "合成薬A" + stock
    detail = {"key": "drug_name", "value": "合成薬A", "evidence": record}
    details = [detail]
    if "3錠" in stock:
        details.append({"key": "residual_quantity", "value": "3錠", "evidence": record})
    context = dict(category="medication_management", text=record, evidence=record, subject="patient", details=details)
    for body in (record, record + "同薬は、服用できていませんか？"):
        drops = {}
        raw = dict(IN_USE, name="合成薬A", evidence=record)
        result = extract_validation.validate({"meds": [raw], "patient_context": [context]}, body, drops)
        item, = result["meds"]
        assert item["unverified"] and not med_is_patient_current(item)
        assert result["patient_context"][0]["details"] == details
        assert not extract_quality.repair_drops(drops)
        assert extract_validation.validate(copy.deepcopy(result), body)["meds"] == [item]


@pytest.mark.parametrize(("first", "attrs"), [
    ("本人は合成薬Aを1回1錠、1日2回服用しています。", {"dose": "1錠", "freq": "1日2回", "route": "oral"}),
    ("本人は合成薬Aを5mg頓服で、1日3回まで内服しています。", {"dose": "5mg", "freq": "1日3回まで", "prn": True}),
    ("合成薬Aは朝食後、夕食後に内服中。", {}),
    ("合成薬Aを朝夕に飲んでいます。", {}),
    ("数年前に合成薬Aを開始して、現在も内服しています。", {}),
    ("合成薬Aを内服中、残薬3錠。", {}),
])
@pytest.mark.parametrize(("following", "in_use"), [
    ("同薬は、服用できていません。", False),
    ("同薬は、服用できていませんか？", True),
    ("同薬は、服用できていない場合は相談してください。", True),
    ("合成薬Bは服用できていません。", True),
    ("現在は、服用していないのは妻です。", True),
])
def test_a_denial_checks_the_whole_report_across_a_dose_or_schedule(first, attrs, following, in_use):
    import extract_quality
    from medication_queries import med_is_patient_current

    body = first + following
    raw = dict(IN_USE, name="合成薬A", evidence=body, **attrs)
    drops = {}
    result = extract_validation.validate({"meds": [raw]}, body, drops)
    item, = result["meds"]
    assert med_is_patient_current(item) is in_use
    assert all(item.get(key) == value for key, value in attrs.items())
    assert not extract_quality.repair_drops(drops)
    assert extract_validation.validate(copy.deepcopy(result), body)["meds"] == [item]


def test_a_denial_can_follow_a_reference_without_widening_the_timing_evidence():
    body = "合成薬Aを朝食後に内服しています。同薬は、服用できていません。就寝前の記録です。"
    raw = dict(IN_USE, name="合成薬A", evidence=body, timing="就寝前")
    item, = extract_validation.validate({"meds": [raw]}, body)["meds"]
    assert item["unverified"] and "negated" not in item and "timing" not in item


@pytest.mark.parametrize("following", ["本人は、服用できていません。", "服用していないのは本人です。"])
def test_a_denial_by_the_patient_does_not_change_a_relatives_medication(following):
    body = "妻は合成薬Aを朝食後に内服しています。" + following
    raw = dict(IN_USE, name="合成薬A", evidence=body, subject="family")
    item, = extract_validation.validate({"meds": [raw]}, body)["meds"]
    assert item["subject"] == "family" and not item.get("unverified") and not item["negated"]


@pytest.mark.parametrize(("recipient", "subject"), [("本人", "patient"), ("母本人", "family"), ("別の患者", "other")])
def test_a_medication_belongs_to_its_explicit_recipient(recipient, subject):
    import extract_quality
    body = "看護師が" + recipient + "に合成薬Pを投与しました。"
    for claim in ("patient", "family", "other"):
        drops = {}
        raw = dict(IN_USE, name="合成薬P", evidence=body, subject=claim)
        result = extract_validation.validate({"meds": [raw]}, body, drops)
        item, = result["meds"]
        assert (not item.get("unverified")) is (claim == subject)
        assert item.get("subject") == (claim if claim == subject else None)
        assert extract_quality.repair_drops(drops) is (claim != subject)


def test_repeated_lists_with_an_unknown_ending_are_not_evidence():
    assert not clinical_scope.denial_bound("咳" + "、食欲" * 25 + "あり。", 0, 1)
    for piece in ("朝食後", "1錠", "内服"):
        assert not extract_med_grounding.note_use("合成薬A" + piece * 28 + "見合わせ。", 0, 4)
