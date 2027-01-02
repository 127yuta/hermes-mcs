"""患者の状態の投影: 時点・話者・状態を根拠だけから決め、古い記録を現在の状態に混ぜない（完全合成）。"""
from contextlib import closing
from itertools import product
import json

import pytest

import notify_views
import patient_brief
import patient_context_plan as context_plan
import patient_context_projection as context_projection
import patient_context_refresh as refresh
import patient_context_view as views
import patient_state_items as states
from local_chat_vocabulary import ITEM_STATES, STATE_ITEMS, STATE_SOURCES
from semantic_testkit import _message
from test_read_model import _artifact, _db, _hash_of

T0 = 1_792_000_000   # 2026-10-15 JST
DAY = 86400
DRUG = (("drug_name", "合成薬A"),)
DRUG_B = (("drug_name", "合成薬B"),)
PAIN = (("symptom", "腰痛"),)
STANDING = {"latest", "ongoing", "ended"}   # the words that state what is known now


def _fact(mid, category, text, *, day=0, reported="patient", details=(), body=None):
    body = body or text
    start = body.index(text)
    fact = {"id": f"fact-{mid}", "project_id": 1, "message_id": mid, "content_hash": "0" * 64, "source": "chat",
            "category": category, "text": text, "quote": text, "evidence": text,
            "evidence_span": [start, start + len(text)], "subject": "unspecified", "reported_subject": reported,
            "details": [{"key": key, "value": value} for key, value in details], "posted_at_ts": T0 + day * DAY}
    return context_projection.with_temporal(fact, body)


def _rows(*facts, **options):
    return states.project_items(list(facts), **options)["rows"]


def _by_post(rows):
    return {row["message_id"]: row for row in rows}


@pytest.mark.parametrize("quoted", [
    "長女より、先週の記録では食事は半量だったとのこと。",
    "本日、長女より先週の記録では食事は半量と報告あり。",
    "先週の記録を本日引用: 食事は半量。",
    # The day it was passed on comes after the time it is about.
    "先週の記録では食事は半量だったと本日長女より連絡あり。",
    "先週の看護記録では食事は半量だったとのこと、本日長女より電話あり。",
    "先週の記録では食事は半量だったと昨日長女より連絡あり。",
])
def test_a_family_quote_of_last_week_never_becomes_the_latest_state(quoted):
    rows = _by_post(_rows(_fact(1, "nutrition", quoted), _fact(2, "nutrition", "本日、食事は全量摂取。"),
                          professions={1: "家族", 2: "看護師"}))
    assert (rows[2]["state"], rows[2]["observed_day"], rows[2]["profession"]) == ("latest", "2026-10-15", "看護師")
    assert (rows[1]["state"], rows[1]["observed_day"], rows[1]["observed_text"]) == (
        "time_unknown", None, None if "本日" in quoted else "先週")   # which day is meant is not guessed
    assert rows[1]["source_kind"] == "quoted" and rows[1]["profession"] == "家族"
    assert rows[1]["recorded_at"] == T0   # when it was recorded stays apart from when it was observed


@pytest.mark.parametrize("told", [
    "長女より、先週は半量だったと本日電話あり。",
    "先週は半量だったと本日の訪問時に長女より聞く。",
    "先週は半量だったと長女が本日話された。",
    "先週は半量だったと本日聴取。",
    "本日電話あり。先週は半量だったとのこと。",
])
def test_the_day_of_a_phone_call_is_not_the_day_it_describes(told):
    rows = _by_post(_rows(_fact(1, "nutrition", told, reported="family"), _fact(2, "nutrition", "本日、食事は全量摂取。")))
    assert (rows[1]["state"], rows[1]["observed_day"], rows[1]["observed_text"]) == ("time_unknown", None, None)
    assert rows[1]["source_kind"] == "hearsay"
    assert (rows[2]["state"], rows[2]["observed_day"]) == ("latest", "2026-10-15")


def test_the_words_after_a_short_evidence_still_say_when_it_was_told():
    body = "先週は食事は半量だったと本日長女より連絡あり。"
    row, = _rows(_fact(1, "nutrition", "食事は半量だった", body=body), bodies={1: body})
    assert (row["state"], row["observed_day"], row["observed_text"]) == ("time_unknown", None, None)


@pytest.mark.parametrize("category,text", [
    ("excretion", "本日、排便が3日ないと報告あり。"),
    ("excretion", "本日、2日ぶりに排便ありと報告。"),
    ("excretion", "本日、2日の便秘と記録に記載。"),
    ("medication_management", "本日、残薬は5日分と記録。"),
    ("medication_management", "本日、薬は14日分処方と報告あり。"),
    ("nutrition", "本日、食事は1/2量摂取と記載あり。"),
    ("nutrition", "本日、昼食は3/4摂取との記録。"),
    ("nutrition", "本日も食事は全量で前回同様。"),
    ("nutrition", "本日、食事は前回と同じく全量。"),
    ("nutrition", "本日の食事は前回通り全量。"),
    ("nutrition", "本日、先週と変わらず食事は全量。"),
    ("nutrition", "本日、前回訪問時より食事量は増加。"),
    ("nutrition", "本日、前回訪問時と同様に全量摂取。"),
    ("nutrition", "本日の食事量は前回訪問時と変わらない。"),
    ("nutrition", "本日、前回訪問時と比べ食事量は増加。"),
    ("nutrition", "本日午前、2時間ほどかけて食事を半量摂取。"),
    ("medication_management", "本日、薬は1日3回食前に服用。"),
    ("medication_management", "本日、薬は毎食前に服用。"),
    ("medication_management", "本日、薬は朝食前に服用。"),
    ("medication_management", "本日、薬は就寝前に服用。"),
])
def test_an_amount_a_duration_or_a_comparison_is_not_an_earlier_time(category, text):
    today = _fact(2, category, text)
    for bodies in ({2: text}, {}):   # an attachment has no post body
        row, = _rows(today, bodies=bodies)
        assert (row["state"], row["observed_day"], row["observed_text"]) == ("latest", "2026-10-15", None)
        assert row["source_kind"] != "quoted"
    # Beside a record of three days ago it keeps its day, and the older one is not the last report.
    rows = _by_post(_rows(_fact(1, category, "本日、変わりなし。", day=-3), today))
    assert rows[2]["observed_day"] == "2026-10-15" and rows[2]["state"] != "time_unknown"
    assert rows[1]["state"] != "latest"


@pytest.mark.parametrize("category,text", [
    ("medication_management", "本日、前回処方分の残薬が5錠。"),
    ("nutrition", "本日の食事は1/2。"),
    ("nutrition", "本日、食事は全量。10日の報告書を参照。"),
    ("nutrition", "本日、食事は前回の記録と比べ増加。"),
    ("nutrition", "本日の食事は前回の半分。"),
    ("excretion", "本日、前回の排便から3日空いている。"),
    ("medication_management", "本日、前回の残薬と合わせて管理している。"),
    ("nutrition", "先週は半量だったが本日電話で確認すると全量とのこと。"),
    ("nutrition", "先週は半量、本日確認したところ全量。"),
    ("nutrition", "先週は半量だったが本日は全量と報告あり。"),
    ("nutrition", "本日は全量摂取、先週は半量。"),
    ("nutrition", "本日は全量だが先週は半量。"),
    ("nutrition", "本日昼食8割摂取、前回は5割。"),
    ("nutrition", "本日、長女より食事は全量、先週は半量と報告あり。"),
    ("nutrition", "本日、訪問看護師より食事は全量と連絡あり。先週は半量。"),
    ("nutrition", "現在は全量摂取、先週は半量だった。"),
    ("nutrition", "本日、食欲あり。先週は食欲なし。"),
    ("nutrition", "本日確認したところ全量摂取、前回は半量。"),
    ("excretion", "本日は下痢なし（先週は3回）。"),
    ("excretion", "本日排便あり、前回排便から3日ぶり。"),
    ("excretion", "本日、排便あり。前回は3日前。"),
    ("excretion", "本日、排便あり（前回は10/12）。"),
])
def test_a_report_that_names_today_and_an_earlier_time_is_shown_as_written_without_a_day(category, text):
    for bodies in ({2: text}, {}):
        rows = _by_post(_rows(_fact(1, category, "本日、変わりなし。", day=-3), _fact(2, category, text), bodies=bodies))
        assert (rows[2]["state"], rows[2]["observed_day"], rows[2]["text"]) == ("time_unknown", None, text)
        assert rows[1]["state"] == "unconfirmed"   # the older record is not the last report either


@pytest.mark.parametrize("text", [
    "本日訪問。先週は半量だった。",
    "本日の訪問時に確認、先週は半量だった。",
    "本日、先週は半量だったと話あり。",
    "本日、長女より先週は半量だったと報告あり。",
    "本日、長女より食事は先週半量だったと報告あり。",
    "本日、訪問看護師より電話あり。先週は半量だったとのこと。",
    "本日長女と面談し、先週は半量だったと伺った。",
    "本日、本人は先週転倒したと話す。",
    "本日残薬を確認したところ、先週は飲み忘れあり。",
    "本日、長女より前回受診から3日後に転倒したと報告あり。",
    "本日、嫁より、前回受診後に下痢があったと報告あり。",
    "本日、長女より先週ヘルパーと同行受診したと報告あり。",
    # A clause that holds no known observation never makes it today's, whatever it says.
    "本日は雨。先週は半量だった。",
    "本日、ケアマネと自宅を訪問。先週は半量だった。",
    "本日、佐藤さんが先週は半量だったと話された。",
    "本日、本人は不在、先週は半量だったと長女より。",
    "本日、合成薬Aを7錠お渡し。先週は半量だった。",
    "本日、下痢について相談あり。先週は食事が摂れなかった。",
    "本日、服薬指導を実施。先週は飲み忘れあり。",
])
def test_a_visit_or_an_errand_today_does_not_make_last_week_today(text):
    for bodies in ({2: text}, {}):
        rows = _by_post(_rows(_fact(1, "nutrition", "本日、食事は半量。", day=-3), _fact(2, "nutrition", text), bodies=bodies))
        assert (rows[2]["state"], rows[2]["observed_day"]) == ("time_unknown", None)
        assert rows[2]["observed_text"] is None and rows[1]["state"] == "unconfirmed"


@pytest.mark.parametrize("text", [
    "本日、合成薬Aを中止しました（前回受診で指示）。",
    "本日、合成薬Aを中止しました。前回受診で指示。",
    "本日も合成薬Aを服用中、前回訪問時から変更なし。",
    "本日、合成薬Aを服用しています（前回は飲み忘れ）。",
    "本日、合成薬Bを中止、合成薬Aは先週中止。",
    "本日、前回の受診で合成薬Aを中止したと報告あり。",
])
def test_an_undecided_medication_report_leaves_the_older_one_unconfirmed(text):
    rows = _by_post(_rows(_fact(1, "medications", "本日、合成薬Aを服用しています。", day=-3, details=DRUG),
                          _fact(2, "medications", text, details=DRUG)))
    assert (rows[2]["state"], rows[2]["observed_day"], rows[2]["text"]) == ("time_unknown", None, text)
    assert rows[1]["state"] == "unconfirmed"


@pytest.mark.parametrize("category,details,text,cue", [
    ("symptoms", PAIN, "腰痛は、先週消失", "先週"),
    ("symptoms", PAIN, "3日前に腰痛は消失しました。", "3日前"),
    ("symptoms", PAIN, "10/5に腰痛は消失。", "10/5"),
    ("symptoms", PAIN, "先週から続いていた腰痛は本日消失。", None),
    ("medications", DRUG_B, "合成薬Bは、先週中止", "先週"),
    ("medications", DRUG_B, "本日、合成薬Aを服用中、合成薬Bは、先週中止", None),
    ("nutrition", (), "本日は食欲良好。先週は転倒あり", None),
])
def test_an_end_or_another_topic_of_last_week_is_never_stated_as_now(category, details, text, cue):
    row, = _rows(_fact(1, category, text, details=details))
    assert (row["state"], row["observed_day"], row["observed_text"]) == ("time_unknown", None, cue)


# One reading for every word order and every way of passing the words on.
EARLIER = ("先週", "前回", "先日", "以前", "3日前", "半月前", "10日程前", "1年以上前", "10/5")
TOLD = ("本日長女より電話あり", "本日の訪問時に聴取", "本日、佐藤さんが話された", "本日共有", "昨日長女より連絡あり", "")
ORDERS = ("{e}は{fact}だったと{t}。", "{e}は{fact}、{t}。", "{e}は{fact}とのこと、{t}。", "{t}、{e}{fact}。", "{t}。{e}は{fact}。",
          "{name}{link}、{e}{said}、{t}。", "{fact}（{e}）{t}。", "{fact}と{t}、{e}のこと。", "本日は変わりなし、{e}は{fact}、{t}。")


@pytest.mark.parametrize("category,details,parts,today", [
    ("nutrition", (), ("食事", "は", "半量"), "本日、食事は全量摂取。"),
    ("symptoms", PAIN, ("腰痛", "は", "消失"), "本日、腰痛あり。"),
    ("symptoms", PAIN, ("腰痛", "が", "続いている"), "本日、腰痛なし。"),
    ("medications", DRUG, ("合成薬A", "を", "中止"), "本日、合成薬Aを服用しています。"),
    ("medications", DRUG, ("合成薬A", "を", "服用中"), "本日、合成薬Aを中止しました。"),
])
def test_no_word_order_or_telling_turns_an_earlier_time_into_now(category, details, parts, today):
    name, link, said = parts
    for order, earlier, told in product(ORDERS, EARLIER, TOLD):
        text = order.format(e=earlier, t=told, fact="".join(parts), name=name, link=link, said=said)
        for reported, hour in (("patient", 0), ("family", 0.1)):   # 0.1 day: posted after the direct record
            quoted = _fact(1, category, text, day=hour, reported=reported, details=details)
            rows = _by_post(_rows(quoted, _fact(2, category, today, day=0.05, details=details)))
            assert rows[1]["state"] not in STANDING, text
            assert rows[2]["state"] in STANDING, text   # the direct record of the same day stands
            rows = _by_post(_rows(_fact(3, category, today, day=-3, details=details), quoted))
            assert rows[3]["state"] == "unconfirmed", text


def test_an_undecided_record_about_the_family_does_not_doubt_the_patients_own_state():
    own = _fact(1, "nutrition", "本日、本人は食事を全量摂取。")
    rows = _by_post(_rows(own, _fact(2, "nutrition", "母は先週から食欲がないとのこと。", day=1, reported="family")))
    assert (rows[1]["subject"], rows[2]["subject"]) == ("patient", "family")
    assert rows[1]["state"] == "latest" and rows[2]["state"] not in STANDING
    # The readings disagree about whose record it is, so it may still be the patient's.
    rows = _by_post(_rows(own, _fact(2, "nutrition", "母は先週から食欲がないとのこと。", day=1, reported="patient")))
    assert (rows[1]["state"], rows[2]["subject"]) == ("unconfirmed", "unknown")


@pytest.mark.parametrize("ago", [
    "半月前", "半年前", "10日程前", "1年以上前", "1ヶ月半前", "2か月位前", "何日か前", "数時間前", "数十年も前", "2 週間ほど前",
    "3日程度前", "10日ばかり前", "3日まえ", "2週間ほどまえ",
    "だいぶ前", "しばらく前", "かなり前", "ずいぶん前", "少し前", "少しまえ"])
def test_every_way_of_writing_how_long_ago_is_an_earlier_time(ago):
    earlier = _fact(1, "symptoms", f"{ago}に腰痛あり。", details=PAIN)
    row, = _rows(earlier)
    assert (row["state"], row["observed_day"], row["observed_text"]) == ("time_unknown", None, ago)
    # It never takes the place of a direct observation, posted the same day or before it.
    for day, state in ((0, "latest"), (-2, "unconfirmed")):
        rows = _by_post(_rows(earlier, _fact(2, "symptoms", "本日、腰痛なし。", day=day, details=PAIN)))
        assert (rows[1]["state"], rows[2]["state"]) == ("time_unknown", state)


@pytest.mark.parametrize("category,key,mine,other,standing,undecided", [
    ("medications", "drug_name", "合成薬A", "合成薬B", "本日、合成薬Aを服用しています。", "合成薬Bは、先週中止"),
    ("symptoms", "symptom", "腰痛", "頭痛", "本日、腰痛あり。", "頭痛は、先週消失"),
])
def test_an_undecided_record_lowers_only_the_name_it_may_be_about(category, key, mine, other, standing, undecided):
    old = _fact(1, category, standing, day=-3, details=((key, mine),))
    rows = _by_post(_rows(old, _fact(2, category, undecided, details=((key, other),))))
    assert rows[1]["state"] == "latest" and rows[2]["state"] == "time_unknown"
    # One that names nothing may be about any name.
    item = "medication_management" if category == "medications" else "course"
    rows = _by_post(_rows(old, _fact(2, item, "痛みと薬は先週までとのこと。")))
    assert rows[1]["state"] == "unconfirmed"


@pytest.mark.parametrize("category,key,text,states_by_name", [
    ("symptoms", "symptom", "本日、頭痛あり、腰痛が続いている。", {"頭痛": "latest", "腰痛": "ongoing"}),
    ("symptoms", "symptom", "本日、頭痛は消失、腰痛が続いている。", {"腰痛": "ongoing"}),
    ("medications", "drug_name", "本日、合成薬Aを服用中、合成薬Bを中止しました。", {"合成薬A": "unconfirmed", "合成薬B": "ended"}),
])
def test_the_state_of_one_name_is_not_given_to_another(category, key, text, states_by_name):
    for name, state in states_by_name.items():
        row, = _rows(_fact(1, category, text, details=((key, name),)))
        assert row["state"] == state, name


def test_an_observation_day_after_the_post_is_never_the_last_report():
    wish = _fact(1, "preferences", "2026-10-20 家族は支援に不安がある。", reported="family")
    undated_post = context_projection.with_temporal(
        {**_fact(2, "preferences", "2026-10-10 本人は自宅療養を希望。"), "posted_at_ts": None}, "2026-10-10 本人は自宅療養を希望。")
    rows = _by_post(_rows(wish, undated_post, _fact(3, "symptoms", "本日、腰痛あり。", details=PAIN)))
    # One odd record neither becomes the last report nor takes the other states away.
    assert (rows[1]["item"], rows[1]["state"]) == ("family_wish", "unconfirmed")
    assert rows[2]["state"] == "unconfirmed" and rows[3]["state"] == "latest"


def test_a_newer_dated_record_that_settles_nothing_still_ends_the_older_last_report():
    old = _fact(1, "medications", "本日、合成薬Aを服用しています。", day=-3, details=DRUG)
    rows = _by_post(_rows(old, _fact(2, "medications", "本日、合成薬Aを中止しました（医師の指示）。", details=DRUG)))
    assert rows[1]["state"] == rows[2]["state"] == "unconfirmed"
    rows = _by_post(_rows(_fact(1, "nutrition", "本日、食事は半量。", day=-3), _fact(2, "nutrition", "昨日の食事は全量。")))
    assert rows[1]["state"] == rows[2]["state"] == "history"


def test_a_corrected_record_with_an_aside_is_still_found_by_its_own_words():
    text = "本日、合成薬Aを中止しました（前回受診で指示）。"
    result = states.project_items([_fact(1, "medications", text, day=-1, details=DRUG),
                                   _fact(2, "medications", f"投稿#1の「{text}」を撤回しました。", details=DRUG)])
    assert result["replaced"] == 1 and [row["message_id"] for row in result["rows"]] == [2]


@pytest.mark.parametrize("text,cue", [
    ("10/5付の報告では食事は半量。", "10/5付"),
    ("3/4の記録では食事は半量。", "3/4"),
    ("5日の訪問看護の記録に食事は半量とあり。", "5日"),
    ("以前の記録では食事は半量だった。", "以前"),
])
def test_the_written_day_of_a_cited_record_is_still_an_earlier_time(text, cue):
    row, = _rows(_fact(1, "nutrition", text))
    assert (row["state"], row["observed_day"], row["observed_text"]) == ("time_unknown", None, cue)
    assert row["source_kind"] == "quoted"


def test_the_record_a_quote_comes_from_is_read_from_its_own_sentence():
    body = "看護師の5日の記録では食事半量。"
    quoted, today = _fact(1, "nutrition", "食事半量", body=body), _fact(2, "nutrition", "本日、食事は全量。")
    rows = _by_post(_rows(quoted, today, bodies={1: body, 2: "本日、食事は全量。"}))
    assert (rows[1]["state"], rows[1]["observed_text"]) == ("time_unknown", "5日")
    assert rows[2]["state"] == "latest"


@pytest.mark.parametrize("text,state", [
    ("先週から食事は半量が続いている。", "ongoing"),
    ("しばらく前から食事は半量が続いている。", "ongoing"),
    ("前回より食事量は増え、本日は全量。", "latest"),
    ("2026年10月10日の記録では食事は半量。", "history"),
])
def test_a_continuation_a_comparison_and_a_written_date_keep_their_own_time(text, state):
    row, = _rows(_fact(1, "nutrition", text))
    assert row["state"] == state and row["observed_text"] is None
    assert row["observed_day"] == ("2026-10-10" if state == "history" else "2026-10-15")


def test_s01_a_corrected_record_is_not_shown_as_the_current_state():
    old = _fact(1, "nutrition", "本日、食事は半量。", day=-1)
    named = states.project_items([old, _fact(2, "nutrition", "投稿#1の「本日、食事は半量。」を訂正しました。")])
    assert [row["message_id"] for row in named["rows"]] == [2] and named["replaced"] == 1
    # Without a named target neither text is chosen: the older one only stops being the last report.
    for text in ("昨日は全量と訂正します。", "昨日は全量。"):
        rows = _by_post(_rows(old, _fact(2, "nutrition", text)))
        assert {rows[1]["state"], rows[2]["state"]} == {"unconfirmed"}
        assert rows[1]["observed_day"] == rows[2]["observed_day"] == "2026-10-14"


def test_a_correction_that_names_its_target_leaves_other_records_alone():
    drug = (("drug_name", "合成薬B"),)
    rows = _by_post(_rows(
        _fact(1, "medications", "本人は合成薬Aを服用しています。", day=-2, details=DRUG),
        _fact(2, "medications", "本人は合成薬Bを服用しています。", day=-1, details=drug),
        _fact(3, "medications", "投稿#1の「本人は合成薬Aを服用しています。」を撤回しました。", details=DRUG)))
    assert 1 not in rows and rows[2]["state"] == "latest"


def test_s02_the_patients_wish_and_the_familys_worry_are_separate_items():
    rows = _rows(_fact(1, "preferences", "本日、本人は自宅療養を希望。"),
                 _fact(2, "preferences", "本日、家族は支援に不安がある。", reported="family"))
    assert [(row["item"], row["subject"], row["state"]) for row in rows] == [
        ("patient_wish", "patient", "latest"), ("family_wish", "family", "latest")]
    # A disagreement about whose wish it is stays undecided.
    row, = _rows(_fact(3, "preferences", "本日、家族は支援に不安がある。", reported="patient"))
    assert (row["item"], row["subject"]) == ("unknown_wish", "unknown")


@pytest.mark.parametrize("category,text,body,reported,item,subject", [
    ("preferences", "本日、自宅療養を希望。", None, "unspecified", "unknown_wish", "unknown"),
    ("preferences", "本日、自宅療養を希望。", None, None, "unknown_wish", "unknown"),
    ("preferences", "本日、自宅療養を希望。", None, "patient", "patient_wish", "patient"),
    ("preferences", "本日、本人は自宅療養を希望。", None, "unspecified", "patient_wish", "patient"),
    ("preferences", "本日、ご本人より自宅療養の希望あり。", None, None, "patient_wish", "patient"),
    ("preferences", "自宅療養を希望", "本人は自宅療養を希望。", "unspecified", "patient_wish", "patient"),
    ("preferences", "自宅療養を希望", "本人と面談。自宅療養を希望。", "unspecified", "unknown_wish", "unknown"),
    ("preferences", "本日、家族は支援に不安がある。", None, "unspecified", "family_wish", "family"),
    ("nutrition", "本日、食事は全量。", None, "unspecified", "nutrition", "patient"),
])
def test_a_wish_is_the_patients_only_where_the_reading_or_the_words_say_so(category, text, body, reported, item, subject):
    row, = _rows(_fact(1, category, text, reported=reported, body=body), bodies={1: body or text})
    assert (row["item"], row["subject"]) == (item, subject)


def test_s03_a_plan_or_a_denial_never_becomes_an_actual_dose():
    plan = _fact(1, "medications", "明日から合成薬Aを開始予定。", details=DRUG)
    denied = _fact(2, "medications", "本日、本人は合成薬Aを服用していない。", day=1, details=DRUG)
    taken = _fact(3, "medications", "本日、合成薬Aを服用しています。", day=2, details=DRUG)
    ended = _fact(4, "medications", "本日、合成薬Aを中止しました。", day=3, details=DRUG)
    assert [row["state"] for row in _rows(plan)] == ["plan"]
    step = _by_post(_rows(plan, denied))
    assert step[1]["state"] == "plan" and step[2]["state"] not in ("ongoing", "ended")
    step = _by_post(_rows(plan, denied, taken))
    assert step[3]["state"] == "latest" and step[2]["state"] != "latest"
    step = _by_post(_rows(plan, denied, taken, ended))
    assert (step[1]["state"], step[3]["state"], step[4]["state"]) == ("plan", "history", "ended")


@pytest.mark.parametrize("text,state,observed_from", [
    ("昨日から腰痛が続いている。", "ongoing", "2026-10-14"),
    ("昨日より腰痛が続いている。", "ongoing", "2026-10-14"),
    ("先週から腰痛が続いている。", "ongoing", None),   # no day is written
    ("一昨日から腰痛が続いている。", "ongoing", None),   # never read as 「昨日」
    ("一昨日より腰痛が持続中。", "ongoing", None),
    ("一昨日から続く腰痛。", "ongoing", None),
    ("腰痛は続いていません。", "latest", None),
    ("本日、腰痛は消失しました。", "ended", None),
])
def test_continuing_and_ended_come_from_the_words(text, state, observed_from):
    row, = _rows(_fact(1, "symptoms", text, details=(("symptom", "腰痛"),)))
    assert (row["item"], row["state"], row["observed_from"]) == ("pain", state, observed_from)


@pytest.mark.parametrize("text", [
    "前回の「一昨日から腰痛が続いている」は誤りです。",
    "投稿#1の「腰痛なし」を訂正。一昨日から腰痛が続いている。",
    "前回の「腰痛なし」は誤り。一昨日から腰痛が続いている。",
    "前回の「一昨日は腰痛あり」は誤りです。",
    "前回の「一昨日の夜から腰痛が続いている」は誤りです。",
])
def test_a_correction_never_reads_the_day_before_yesterday_as_yesterday(text):
    row, = _rows(_fact(1, "symptoms", text, details=PAIN))
    assert "2026-10-14" not in (row["observed_from"], row["observed_day"])


def test_a_correction_that_names_two_days_gets_neither():
    row, = _rows(_fact(1, "symptoms", "前回の「本日、一昨日は腰痛あり」は誤りです。", details=PAIN))
    assert (row["state"], row["observed_day"]) == ("time_unknown", None)


def test_elapsed_days_never_end_a_state_and_same_day_reports_stay_side_by_side():
    symptom = (("symptom", "腰痛"),)
    old = _fact(1, "symptoms", "腰痛は続いています。", day=-300, details=symptom)
    assert [row["state"] for row in _rows(old)] == ["ongoing"]
    rows = _rows(_fact(1, "symptoms", "本日、腰痛あり。", details=symptom),
                 _fact(2, "symptoms", "本日、腰痛なし。", details=symptom))
    assert [row["state"] for row in rows] == ["conflicting"] * 2


def test_a_lost_dependency_keeps_an_older_record_out_of_the_current_state():
    fact = _fact(1, "medications", "本日、合成薬Aを服用しています。", details=DRUG)
    loss = {"entity": context_projection.dependency_entity(fact), "axis": "use_state", "day": "2026-10-16",
            "origin": {"message_id": 9, "source_key": 9, "revision": 1, "binding": "a" * 64}}
    assert _rows(fact)[0]["state"] == "latest"
    assert _rows(fact, dependency_losses=[loss])[0]["state"] == "unconfirmed"


def test_every_key_has_a_word_and_one_record_can_answer_two_items():
    assert set(STATE_ITEMS) == set(states.ITEMS) and set(ITEM_STATES) == set(states.STATES)
    rows = _rows(_fact(1, "adl", "本日、歩行は見守りで可能。"))
    assert [row["item"] for row in rows] == ["mobility", "assistance"]
    said, = _rows(_fact(1, "symptoms", "本日、本人より「腰が痛い」と訴えあり。", details=(("symptom", "腰が痛い"),)))
    assert said["source_kind"] == "patient_said" and set(STATE_SOURCES) >= {"direct", "hearsay", "quoted"}


# ---------- the care-board panel ----------

def _posted(day):
    return f"2026-10-{day:02d}T09:00:00+09:00"


@pytest.fixture
def ledger_db(tmp_path):
    with closing(_db(tmp_path, ())) as db:
        db.save_messages([_message(1, body="食事: 長女より、先週の記録では食事は半量だったとのこと。", posted_at=_posted(15)),
                          _message(2, body="食事: 本日、食事は全量摂取。", posted_at=_posted(15))], project_id=1)
        yield db


def _publish(db, monkeypatch, inference=None, *, category="nutrition", details=()):
    """Publish one fact per post as the context refresh would, and return them."""
    facts = []
    for mid in (1, 2):
        source = dict(db.db.execute("SELECT * FROM messages WHERE message_id=?", (mid,)).fetchone())
        source.update(source="chat", items=[], extraction_ready=True)
        body = source["body_text"]
        items = [{"category": category, "text": body, "evidence": body, "subject": "patient", "details": list(details)}]
        _artifact(db, "extract_v1", mid, {"patient_context": items}, {"hash": _hash_of(db, mid)})
        facts += [context_projection.with_temporal(fact, body) for fact in context_plan.source_facts(
            source, items, workday_id="2026-10-15", discovery="new_report", found_at=T0)]
    assert len(facts) == 2
    context = {"as_of": T0, "facts": facts, "summary": [], "coverage": {"analyzed": 2}}
    monkeypatch.setattr(refresh, "context_view_read", lambda *a, **k: (context, inference or {"complete": True}))
    return facts


def _panel(db, **options):
    return patient_brief.section(db.db, 1, "states", cfg={}, now=T0, **options)


def test_the_panel_keeps_each_field_and_opens_the_original(ledger_db, monkeypatch):
    _publish(ledger_db, monkeypatch)
    panel = _panel(ledger_db)
    assert panel["title"].endswith("患者の状態")
    latest, quoted = panel["states"]
    assert (latest["message_id"], latest["state_label"]) == (2, "最終報告")
    assert (quoted["message_id"], quoted["state_label"]) == (1, "時点不明")
    assert "観察 10/15" in latest["source"] and "観察 先週（日付不明）" in quoted["source"]
    assert "記録 10/15" in quoted["source"] and "過去の記録の引用" in quoted["source"]
    assert [set(item) for item in panel["items"]] == [set(patient_brief.ITEM_KEYS)] * 2
    assert any("記載が見つからない項目" in line and "睡眠" in line for line in panel["head"])


def test_a_plain_symptom_is_not_headed_as_a_side_effect(tmp_path, monkeypatch):
    with closing(_db(tmp_path, ())) as db:
        db.save_messages([_message(1, body="本日、腰痛あり。", posted_at=_posted(14)),
                          _message(2, body="本日も腰痛あり。", posted_at=_posted(15))], project_id=1)
        facts = _publish(db, monkeypatch, category="course",
                         details=[{"key": "symptom", "value": "腰痛", "evidence": "腰痛"}])
        assert all(detail["value"] in fact["evidence"] for fact in facts for detail in fact["details"])
        panel = _panel(db)
    assert [row["attributes"] for row in panel["states"]] == [["症状 腰痛"]] * 2


def test_an_edited_or_deleted_post_leaves_the_panel_without_disclosing_its_count(ledger_db, monkeypatch):
    _publish(ledger_db, monkeypatch)
    ev = views.evidence(ledger_db.db, 1, cfg={})
    ledger_db.db.execute("UPDATE messages SET content_hash='edited' WHERE message_id=2")
    ledger_db.db.commit()
    panel = _panel(ledger_db, evidence=ev)
    assert [row["message_id"] for row in panel["states"]] == [1]
    assert any("編集・削除された投稿の記録は除いています" in note for note in panel["notes"])
    assert not any("編集・削除" in note and "件" in note for note in panel["notes"])
    assert "未確認" in panel["empty"] and panel["freshness"]["analysis"] == "invalidated"
    assert not any("点検済み" in note or "患者コンテキストの反映時点" in note for note in panel["notes"])
    with pytest.raises(ValueError, match="patient_context_read_changed"):
        _panel(ledger_db, evidence={**ev, "snapshot": {"generation_id": "another"}})
    ledger_db.db.execute("UPDATE messages SET body_state='deleted' WHERE message_id=1")
    ledger_db.db.commit()
    assert _panel(ledger_db, evidence=ev)["states"] == []


def test_an_unfinished_analysis_never_reads_as_no_record(ledger_db, monkeypatch):
    _publish(ledger_db, monkeypatch, {"complete": False, "status": "scan_pending", "sources": {"pending": 1}})
    panel = _panel(ledger_db)
    assert any("記載の有無が未確認の項目" in line for line in panel["head"])
    assert "未確認" in panel["empty"] and any("未解析 1件" in note for note in panel["notes"])


def test_without_a_published_reading_the_source_records_are_listed(ledger_db, monkeypatch):
    _publish(ledger_db, monkeypatch)
    monkeypatch.setattr(refresh, "context_view_read", lambda *a, **k: (None, {"complete": False, "status": "off"}))
    panel = _panel(ledger_db)
    assert {row["message_id"] for row in panel["states"]} == {1, 2}
    assert all(row["state"] is None and row["state_label"] is None for row in panel["states"])
    assert "観察 日付不明" not in panel["states"][0]["source"]   # not read is not an unknown date
    assert panel["head"][0].startswith("状態のまとめを表示できない")


def test_a_reading_that_cannot_be_projected_falls_back_to_the_source_records(ledger_db, monkeypatch):
    _publish(ledger_db, monkeypatch)
    ev = views.evidence(ledger_db.db, 1, cfg={})
    broken = {**ev, "context_facts": [{k: v for k, v in fact.items() if k != "id"} for fact in ev["context_facts"]]}
    panel = _panel(ledger_db, evidence=broken)
    assert {row["message_id"] for row in panel["states"]} == {1, 2}
    assert all(row["state"] is None for row in panel["states"])
    assert panel["head"][0].startswith("状態のまとめを表示できない")


def test_the_section_is_for_the_care_board_only(ledger_db):
    assert not set(patient_brief.BOARD_SECTIONS) & set(notify_views.CONTEXT_SECTIONS)
    for options in ({"role": "nope"}, {"page": -1}, {"page": True}):
        with pytest.raises(ValueError):
            _panel(ledger_db, **options)
    before = json.dumps([tuple(row) for row in ledger_db.db.execute("SELECT * FROM artifacts")], default=str)
    _panel(ledger_db)
    assert json.dumps([tuple(row) for row in ledger_db.db.execute("SELECT * FROM artifacts")], default=str) == before


def test_invalidated_nutrition_does_not_restore_the_previous_value_or_hide_pain():
    earlier = _fact(1, "nutrition", "本日、食事は半量。")
    pain = _fact(2, "symptoms", "本日、腰痛なし。", details=PAIN)
    withdrawn = _fact(3, "nutrition", "本日、食事は全量。")
    rows = _by_post(_rows(earlier, pain, invalidated=[withdrawn]))
    assert set(rows) == {1, 2}
    assert rows[1]["state"] == "unconfirmed" and rows[2]["state"] == "latest"
    assert "全量" not in str(rows)
    partial = {**withdrawn, "extraction_partial": {"incomplete": 1}}
    assert _rows(partial)[0]["state"] == "unconfirmed"
    later = {**_fact(4, "nutrition", "本日、食事は全量。", day=1), "extraction_partial": {"incomplete": 1}}
    rows = _by_post(_rows(earlier, pain, later))
    assert {mid: row["state"] for mid, row in rows.items()} == {1: "unconfirmed", 2: "latest", 4: "unconfirmed"}


def test_fallback_does_not_reveal_an_edited_or_relinked_post(ledger_db, monkeypatch):
    _publish(ledger_db, monkeypatch)
    ev = views.evidence(ledger_db.db, 1, cfg={})
    assert all(row["source_revision"] >= 1 for row in _panel(ledger_db, evidence=ev)["states"])
    ledger_db.db.execute("UPDATE messages SET body_state='deleted' WHERE message_id=2")
    panel = _panel(ledger_db, evidence={**ev, "as_of": None})
    assert {row["message_id"] for row in panel["states"]} == {1}
    assert "全量" not in str(panel)
    other = {**ev, "context_facts": [{**f, "project_id": 2} for f in ev["context_facts"]]}
    assert not _panel(ledger_db, evidence=other)["states"]


def test_zero_pain_and_units_survive_a_change_of_day():
    first = _fact(1, "observations", "本日、痛みはNRS 0点。", day=-1, details=(("value", "0"), ("unit", "点")))
    second = _fact(2, "observations", "本日、痛みはVAS 3mm。", details=(("value", "3"), ("unit", "mm")))
    rows = _by_post(_rows(first, second))
    assert [(rows[mid]["observed_day"], rows[mid]["values"]) for mid in (1, 2)] == [
        ("2026-10-14", [{"key": "value", "value": "0", "unit": "点"}]),
        ("2026-10-15", [{"key": "value", "value": "3", "unit": "mm"}])]


def test_state_history_is_scoped_to_an_item_and_traces_the_post_revision(ledger_db, monkeypatch):
    _publish(ledger_db, monkeypatch)
    overview = _panel(ledger_db, state_item="overview")
    assert all(row["history_count"] == 2 and "版）" in row["source"] for row in overview["states"])
    assert any("公開した資料の時点" in line for line in overview["notes"])
    history = _panel(ledger_db, state_item="nutrition")
    assert [row["message_id"] for row in history["states"]] == [2, 1]
    assert all(row["item"] == "nutrition" for row in history["states"])
    assert not _panel(ledger_db, state_item="pain")["states"]
    for key in ("", "missing"):
        with pytest.raises(ValueError, match="bad_arguments"):
            _panel(ledger_db, state_item=key)
    ev = views.evidence(ledger_db.db, 1, cfg={})
    with pytest.raises(ValueError, match="bad_arguments"):
        _panel(ledger_db, evidence={**ev, "project_id": 2})


@pytest.mark.parametrize("text", [
    "本日、安静時の腰痛はNRS 3/10。", "本日、腰痛NRS:３／１０です。", "2026年10月15日、腰痛はNRS 3/10。",
    "本日、腰痛は安静時NRS 3/10、体動時6/10。", "本日、腰痛はNRS 6/10から3/10に低下。", "本日、NRS 10/10の腰痛。",
    "本日、腰痛はＮＲＳ ３／１０。", "本日、腰痛は安静時３／１０，体動時６／１０．", "本日、腰痛はNRS 3/10で受診した。", "本日、腰痛は安静時3/10で自制内。"])
def test_a_score_out_of_ten_is_not_a_date(text):
    row, = _rows(_fact(1, "symptoms", text, details=PAIN), bodies={1: text})
    assert (row["state"], row["observed_day"], row["observed_text"]) == ("latest", "2026-10-15", None)


def test_a_scale_in_full_width_letters_is_still_a_pain_record():
    assert [row["item"] for row in _rows(_fact(1, "observations", "本日、ＮＲＳ ３／１０。"))] == ["pain"]


@pytest.mark.parametrize("text", [
    "3/10（水）、腰痛はNRS 3。", "3/10に受診、腰痛あり。", "本日、腰痛はNRS 3/10（水）5点。", "本日、腰痛は3/10から。",
    "本日、腰痛はNRS 3/10の測定で5。", "本日、腰痛はNRS 3/10 5点。", "3/10の腰痛はNRS 3/10。",
    "本日、腰痛は安静時3/10で受診した。", "腰痛は安静時3/10で受診した。", "腰痛は12/28 安静時3/10", "本日、腰痛は3/10。",
    "本日、腰痛はＮＲＳ ３／１０（水）５点。", "３／１０に受診、腰痛あり。"])
def test_a_written_day_next_to_a_scale_stays_a_date(text):
    row, = _rows(_fact(1, "symptoms", text, details=PAIN), bodies={1: text})
    assert (row["state"], row["observed_day"]) == ("time_unknown", None)


# ---------- panel.now, which is off until its screen is ready ----------

def test_the_panel_has_no_now_until_it_is_enabled(ledger_db, monkeypatch):
    import patient_state_now

    _publish(ledger_db, monkeypatch)
    assert patient_state_now.PATIENT_NOW_ENABLED is False
    monkeypatch.setattr(patient_state_now, "build_now", lambda *a, **k: pytest.fail("built while disabled"))
    assert "now" not in _panel(ledger_db) and "now" not in _panel(ledger_db, state_item="overview")


def test_an_enabled_panel_adds_now_and_changes_nothing_else(ledger_db, monkeypatch):
    import patient_state_now

    _publish(ledger_db, monkeypatch)
    before = _panel(ledger_db, state_item="overview")
    monkeypatch.setattr(patient_state_now, "PATIENT_NOW_ENABLED", True)
    panel = _panel(ledger_db, state_item="overview")
    now = panel.pop("now")
    assert panel == before
    # The first post cites last week, so only the second can be the last report.
    row, = now["rows"]
    source = now["sources"][row["current"]["refs"][0]]
    assert (row["current"]["text"], row["current"]["observed_at"], source["message_id"]) == ("全量", "2026-10-15", 2)
    assert source["revision"] >= 1 and "食事は" not in json.dumps(now, ensure_ascii=False)
    assert "now" not in _panel(ledger_db, state_item="nutrition")   # one item's history


def test_now_covers_records_beyond_the_page_and_drops_an_edited_post(ledger_db, monkeypatch):
    import patient_state_now

    monkeypatch.setattr(patient_state_now, "PATIENT_NOW_ENABLED", True)
    _publish(ledger_db, monkeypatch)
    ev = views.evidence(ledger_db.db, 1, cfg={})
    monkeypatch.setattr(notify_views, "CONTEXT_PAGE_SIZE", 1)
    panel = _panel(ledger_db, evidence=ev)
    assert len(panel["states"]) == 1 and any(entry["reason"] == "time_unknown" for entry in panel["now"]["attention"])
    ledger_db.db.execute("UPDATE messages SET content_hash='edited' WHERE message_id=2")
    ledger_db.db.commit()
    now = _panel(ledger_db, evidence=ev)["now"]
    assert all(row["current"] is None for row in now["rows"]) and "全量" not in json.dumps(now, ensure_ascii=False)
    assert any(entry["reason"] == "invalidated" for entry in now["attention"]) and now["status"] == "partial"


def test_a_room_outside_the_permitted_scope_has_no_now(ledger_db, monkeypatch):
    import patient_state_now

    monkeypatch.setattr(patient_state_now, "PATIENT_NOW_ENABLED", True)
    _publish(ledger_db, monkeypatch, {"complete": False, "status": "out_of_scope"})
    assert "now" not in _panel(ledger_db)
