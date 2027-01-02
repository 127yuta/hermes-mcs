"""患者のいま: 直近の有効値・前回値・要確認・予定の採用規則（完全合成）。"""
import pytest

from local_chat_vocabulary import STATE_ITEMS
import chat_revision_receipts
import patient_context_projection as projection
import patient_state_items as states
import patient_state_now
from test_patient_state_items import DRUG, PAIN, T0, _fact

HOUR = 3600
FRESH = {"publication": "published", "new_input": False, "analysis": "complete", "next_generation": {"state": "open"}}
BED = "本日、安静時の腰痛はNRS "


def _at(fact, seconds):
    """The same fact posted later on the same JST day."""
    return {**fact, "posted_at_ts": fact["posted_at_ts"] + seconds,
            "temporal": {**fact["temporal"], "posted_at_ts": fact["posted_at_ts"] + seconds}}


def _pain(mid, text, score, *, day=0, hours=8, details=PAIN):
    return _at(_fact(mid, "symptoms", text, day=day, details=(*details, ("value", score))), hours * HOUR)


def _now(*facts, lost=(), losses=(), bodies=None, fresh=None, **options):
    bodies = bodies or {fact["message_id"]: fact["evidence"] for fact in facts}
    assessed = states.assess(list(facts), bodies=bodies, invalidated=lost, dependency_losses=losses)
    assessed.update(bodies=bodies, sources={fact["id"]: {"message_id": fact["message_id"]} for fact in facts})
    return patient_state_now.build_now(assessed, **{
        "freshness": {**FRESH, **(fresh or {})}, "unanalysed": 0, "outdated": False,
        "clinical_at": T0 + 30 * 86400, "item_labels": STATE_ITEMS, **options})


def _reasons(now):
    return [(entry["reason"], entry["refs"]) for entry in now["attention"]]


def test_a_newer_observation_is_current_and_the_one_before_is_comparable():
    now = _now(_pain(1, BED + "6。", "6"), _pain(2, "本日10時30分、安静時の腰痛はNRS 3。", "3", day=1, hours=10))
    row, = now["rows"]
    assert row["current"] == {"text": "3", "observed_at": "2026-10-16T10:30:00+09:00", "precision": "minute", "refs": ["fact-2"]}
    assert row["previous"] == {"text": "6", "observed_at": "2026-10-15", "precision": "day", "refs": ["fact-1"]}
    assert (row["comparison"], row["label"], row["item"]) == ("comparable", "腰痛（安静時・NRS）", "pain")
    assert now["status"] == "ok" and now["attention"] == now["pending"] == []
    assert set(now["sources"]) == {"fact-1", "fact-2"}


def test_a_past_observation_that_arrives_late_does_not_change_the_current_value():
    now = _now(_pain(1, "本日10時30分、安静時の腰痛はNRS 3。", "3", hours=9), _pain(2, "昨日21時、安静時の腰痛はNRS 6。", "6", hours=11))
    row, = now["rows"]
    assert row["current"]["refs"] == ["fact-1"] and row["previous"]["observed_at"] == "2026-10-14T21:00:00+09:00"


def test_words_of_two_times_that_cannot_be_told_apart_are_never_current():
    now = _now(_fact(1, "nutrition", "本日は全量、先週は半量。"))
    assert now["rows"] == [] and _reasons(now) == [("time_unknown", ["fact-1"])]


def test_yes_and_no_about_the_same_dose_are_both_shown_and_neither_is_current():
    now = _now(_at(_fact(1, "medications", "本日8時、合成薬Aを服用しました。", details=DRUG), 9 * HOUR),
               _at(_fact(2, "medications", "本日8時、合成薬Aを服用していません。", details=DRUG), 10 * HOUR))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


def _use(mid, text, *, day=0, hours=10, details=DRUG):
    return _at(_fact(mid, "medications", text, day=day, details=details), hours * HOUR)


TOOK = "本日8時、合成薬Aを服用しました。"


@pytest.mark.parametrize("used,unused", [
    (TOOK, "本日8時30分、合成薬Aは飲んでいません。"),
    (TOOK, "本日9時、合成薬Aを飲み忘れました。"),
    (TOOK, "本日12時、合成薬Aは飲んでいません。"),                            # noon may be when it was noticed
    ("本日朝、合成薬Aを服用しました。", "本日12時、昼の訪問時に合成薬Aは飲んでいません。"),   # a visit's time is no dose
    ("本日朝8時、合成薬Aを服用しました。", "本日昼12時、合成薬Aは飲んでいません。"),         # a part of the time, no dose
    ("本日朝8時、合成薬Aを服用しました。", "本日昼12:00、合成薬Aは飲んでいません。"),
    ("本日朝、8時に合成薬Aを服用しました。", "本日昼、12時に合成薬Aは飲んでいません。"),
    ("本日8時、朝の合成薬Aを服用しました。", "本日12時、合成薬Aは飲んでいません。"),        # only one names its dose
    ("本日8時、朝の合成薬Aを服用しました。", "本日8時30分、朝食後の合成薬Aは飲んでいません。"),
    ("本日8時、頓服の合成薬Aを服用しました。", "本日8時30分、頓服の合成薬Aは服用していません。"),
    ("本日8時、頓服の合成薬Aを服用しました。", "本日12時、頓服の合成薬Aは服用していません。"),    # the time of a denial is no dose
    ("本日8時、頓服の合成薬Aを服用しました。", "本日13時、頓服の合成薬Aは飲んでいません。"),
    ("本日8時、頓服の合成薬Aを服用しました。", "本日13時、頓服の合成薬Aを飲み忘れました。"),
    ("本日10時50分、頓服の合成薬Aを服用しました。", "本日11時、頓服の合成薬Aは服用していません。"),
    ("本日15時50分、頓服の合成薬Aを服用しました。", "本日16時、頓服の合成薬Aは服用していません。")])
@pytest.mark.parametrize("hours", [(14, 15), (15, 14)])   # every written time is before both posts
def test_yes_and_no_of_one_day_are_not_ordered_by_the_clock_unless_they_are_two_doses(used, unused, hours):
    now = _now(_use(1, used, hours=hours[0]), _use(2, unused, hours=hours[1]))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


@pytest.mark.parametrize("used,unused", [
    ("本日8時、朝の合成薬Aを服用しました。", "本日12時、昼の合成薬Aは服用していません。"),
    ("本日8時、朝食後に合成薬Aを服用しました。", "本日12時、昼食後の合成薬Aは服用していません。"),
    ("本日8時、朝の頓服の合成薬Aを服用しました。", "本日12時、昼の頓服の合成薬Aは服用していません。")])
def test_two_named_doses_of_one_day_are_two_observations(used, unused):
    now = _now(_use(1, used), _use(2, unused, hours=11))
    assert _current(now) == [(("使用なし", "10-15T12:00"), "使用あり")] and now["attention"] == []


def test_the_part_of_the_day_before_an_amount_still_names_the_dose():
    now = _now(_amount(1, "本日8時、合成薬Aを朝1錠服用しました。", "1錠"), _amount(2, "本日12時、合成薬Aを昼2錠服用しました。", "2錠", hours=13))
    (current, previous), = _rows_of(now, "実際の服用量")
    assert (current["text"], previous["text"], now["attention"]) == ("2錠", "1錠", [])


def test_a_late_hour_written_with_its_part_of_the_day_is_no_dose():
    now = _now(_use(1, "本日朝8時、合成薬Aを服用しました。"), _use(2, "本日夜20時、合成薬Aは飲んでいません。", hours=20))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


@pytest.mark.parametrize("first,second,apart", [
    ("10時50分", "11時", False), ("15時50分", "16時", False), ("10時", "13時30分", False), ("8時", "12時", True), ("8時", "14時", True)])
def test_times_taken_as_needed_are_two_doses_only_hours_apart(first, second, apart):
    now = _now(_amount(1, f"本日{first}、頓服の合成薬Aを1錠服用しました。", "1錠", hours=14),
               _amount(2, f"本日{second}、頓服の合成薬Aを2錠服用しました。", "2錠", hours=15))
    assert [(current["text"], previous["text"]) for current, previous in _rows_of(now, "実際の服用量")] == ([("2錠", "1錠")] if apart else [])
    (use, before), = _rows_of(now, "使用")
    assert (use["text"], before is not None) == ("使用あり", apart) and (_reasons(now) == []) is apart


@pytest.mark.parametrize("retold", [
    "本日13時、家族より。今朝は頓服の合成薬Aを{}服用しました。", "本日13時、家族より。今朝頓服の合成薬Aを{}服用しました。",
    "本日13時、朝の頓服の合成薬Aを{}服用しました。"])
def test_a_dose_taken_as_needed_that_is_told_again_later_is_not_another_dose(retold):
    first = "本日8時、頓服の合成薬Aを{}服用しました。"
    now = _now(_amount(1, first.format("1錠"), "1錠", hours=14), _amount(2, retold.format("2錠"), "2錠", hours=15))
    assert _rows_of(now, "実際の服用量") == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]
    now = _now(_use(1, first.format(""), hours=14), _use(2, retold.format(""), hours=15))
    assert _rows_of(now, "使用") == [({"text": "使用あり", "observed_at": "2026-10-15", "precision": "day", "refs": ["fact-1", "fact-2"]}, None)]
    assert now["attention"] == []


def test_a_disputed_dose_is_neither_the_previous_value_nor_forgotten_later():
    morning = _use(1, "本日8時、朝の合成薬Aを服用しました。"), _use(2, "本日8時30分、朝の合成薬Aは服用していません。")
    for later in (_use(3, "本日12時、昼の合成薬Aを服用しました。", hours=11), _use(3, TOOK, day=1)):
        now = _now(*morning, later)
        row, = now["rows"]
        assert (row["current"]["refs"], row["previous"]) == (["fact-3"], None)
        assert _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


def test_an_amount_beside_one_report_does_not_hide_the_dispute():
    now = _now(_use(1, TOOK, details=(*DRUG, ("unit", "錠"))), _use(2, "本日8時30分、合成薬Aは飲んでいません。"))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


def _amount(mid, text, value, *, key="actual_dose", more=(), **when):
    return _use(mid, text, details=(*DRUG, (key, value), *more), **when)


def _rows_of(now, axis):
    return [(row["current"], row["previous"]) for row in now["rows"] if row["label"].startswith(f"合成薬Aの{axis}")]


ONE = "本日8時、合成薬Aを1錠服用"


@pytest.mark.parametrize("end", ["。", "しました。"])
@pytest.mark.parametrize("first,second,other", [
    (ONE, "本日8時30分、合成薬Aを2錠服用", "2錠"),
    (ONE, "本日13時、合成薬Aを2錠服用", "2錠"),                       # only the clock tells them apart
    (ONE, "本日、合成薬Aを2錠服用", "2錠"),                           # one without a clock time
    ("本日8時、朝の合成薬Aを1錠服用", "本日13時、合成薬Aを2錠服用", "2錠"),   # only one names its dose
    ("本日8時、頓服の合成薬Aを1錠服用", "本日8時30分、頓服の合成薬Aを2錠服用", "2錠")])
@pytest.mark.parametrize("more", [(), (("unit", "錠"),)])
def test_two_amounts_of_what_may_be_one_dose_are_not_ordered_by_the_clock(first, second, other, end, more):
    now = _now(_amount(1, first + end, "1錠", more=more), _amount(2, second + end, other, hours=14))
    assert _rows_of(now, "実際の服用量") == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]
    assert all(previous is None for _, previous in _rows_of(now, "使用"))


@pytest.mark.parametrize("key,name,one,other", [
    ("residual_quantity", "残薬", "5錠", "8錠"), ("missed_doses", "飲み忘れ", "1回", "2回")])
def test_other_amounts_of_a_drug_follow_the_same_rule(key, name, one, other):
    first = _amount(1, f"本日8時、合成薬Aの{name}は{one}。", one, key=key)
    now = _now(first, _amount(2, f"本日8時30分、合成薬Aの{name}は{other}。", other, key=key))
    assert _rows_of(now, name) == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]
    now = _now(first, _amount(2, f"本日8時30分、合成薬Aの{name}は{one}。", one, key=key))
    (current, previous), = _rows_of(now, name)
    assert (current["text"], current["refs"], previous) == (one, ["fact-1", "fact-2"], None) and now["attention"] == []


def test_how_often_it_is_taken_is_not_ordered_by_the_clock():
    now = _now(_amount(1, "本日8時、合成薬Aを1日2回服用しました。", "1日2回", key="actual_frequency"),
               _amount(2, "本日8時30分、合成薬Aを1日3回服用しました。", "1日3回", key="actual_frequency"))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


def test_every_report_of_a_disputed_amount_is_listed_and_stays_so_the_next_day():
    day = [_amount(1, ONE + "。", "1錠"), _amount(2, "本日8時30分、合成薬Aを2錠服用。", "2錠"), _amount(3, "本日9時、合成薬Aを1錠服用。", "1錠")]
    now = _now(*day, _amount(4, ONE + "。", "1錠", day=1))
    (current, previous), = _rows_of(now, "実際の服用量")
    assert (current["refs"], previous) == (["fact-4"], None) and _reasons(now) == [("conflicting", ["fact-1", "fact-2", "fact-3"])]


@pytest.mark.parametrize("text,value,more", [
    ("本日8時30分、合成薬Aを1錠服用。", "1錠", ()), ("本日8時30分、合成薬Aを１錠服用しました。", "１錠", ()),
    ("本日8時30分、合成薬Aを1錠服用。", "1", (("unit", "錠"),))])
def test_the_same_amount_reported_twice_is_one_dose_at_no_certain_time(text, value, more):
    now = _now(_amount(1, ONE + "しました。", "1錠"), _amount(2, text, value, more=more))
    for axis, said in (("実際の服用量", "1錠"), ("使用", "使用あり")):
        assert _rows_of(now, axis) == [({"text": said, "observed_at": "2026-10-15", "precision": "day", "refs": ["fact-1", "fact-2"]}, None)]
    assert now["attention"] == []


def test_amounts_of_two_named_doses_are_ordered():
    now = _now(_amount(1, "本日8時、朝食後の合成薬Aを1錠服用。", "1錠"), _amount(2, "本日12時、昼食後の合成薬Aを2錠服用。", "2錠", hours=13))
    (current, previous), = _rows_of(now, "実際の服用量")
    assert (current["text"], previous["text"], now["attention"]) == ("2錠", "1錠", [])


def test_amounts_taken_as_needed_are_ordered_only_where_both_uses_are_stated():
    """「2錠服用。」 does not say that it was taken, so its day is not told apart and stays to be checked."""
    def now(end):
        return _now(_amount(1, "本日8時、頓服の合成薬Aを1錠服用しました。", "1錠"),
                    _amount(2, "本日14時、頓服の合成薬Aを2錠服用" + end, "2錠", hours=14))

    (current, previous), = _rows_of(now("しました。"), "実際の服用量")
    assert (current["text"], previous["text"], now("しました。")["attention"]) == ("2錠", "1錠", [])
    assert now("。")["rows"] == [] and _reasons(now("。")) == [("conflicting", ["fact-1", "fact-2"])]


def test_an_amount_of_a_day_and_one_of_a_dose_are_never_compared():
    for first in ("本日8時、合成薬Aを1日3錠服用。", "本日8時、合成薬Aを3錠服用。"):   # the second does not say which it is
        now = _now(_amount(1, first, "3錠"), _amount(2, "本日8時30分、合成薬Aを1回1錠服用。", "1錠"))
        assert now["attention"] == [] and all(previous is None for _, previous in _rows_of(now, "実際の服用量"))
    now = _now(_amount(1, "本日8時、朝の合成薬Aを1日3錠服用。", "3錠"), _amount(2, "本日12時、昼の合成薬Aを1日4錠服用。", "4錠", hours=13))
    assert _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]   # a day's amount is not of one named dose


@pytest.mark.parametrize("end", ["。", "しました。"])
def test_an_amount_is_not_current_where_the_use_itself_is_disputed(end):
    now = _now(_amount(1, ONE + end, "1錠"), _use(2, "本日8時30分、合成薬Aは飲んでいません。"))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


@pytest.mark.parametrize("later", [_use(3, "本日、朝の薬を服用しました。", day=1, details=()), _use(3, TOOK, day=1)])
def test_a_disagreement_stays_to_be_checked_whatever_is_recorded_later(later):
    now = _now(_use(1, TOOK), _use(2, "本日8時、合成薬Aを服用していません。"), later)
    assert ("conflicting", ["fact-1", "fact-2"]) in [(reason, refs[:2]) for reason, refs in _reasons(now)]


@pytest.mark.parametrize("text,details,closed", [(TOOK, DRUG, True), ("本日、朝の薬を服用しました。", (), False),
                                                 ("本日8時、合成薬Bを服用しました。", (("drug_name", "合成薬B"),), False)])
def test_only_a_later_record_of_the_same_name_closes_an_undated_one(text, details, closed):
    now = _now(_use(1, "先週、合成薬Aを服用しました。"), _use(2, text, day=1, details=details))
    assert (("time_unknown", ["fact-1"]) in _reasons(now)) is not closed


KNEE = (("symptom", "膝痛"),)


@pytest.mark.parametrize("where,closed", [("右膝", True), ("左膝", False), ("膝", False), ("右肩", False)])
def test_an_undated_pain_is_closed_only_by_the_same_place_and_side(where, closed):
    later = _ache(2, f"本日、安静時の{where}の痛みはNRS 3。", day=1, details=KNEE if "膝" in where else ACHE)
    now = _now(_fact(1, "symptoms", "先週、右膝の痛みあり。", details=KNEE), later)
    assert (("time_unknown", ["fact-1"]) in _reasons(now)) is not closed
    now = _now(later, lost=[_fact(1, "symptoms", "本日、右膝の痛みあり。", details=KNEE)])
    assert (("invalidated", []) in _reasons(now)) is not closed


@pytest.mark.parametrize("category,undated,later", [
    ("nutrition", "先週、朝食は半量。", "本日、朝食は全量。"), ("excretion", "先週、排便1回。", "本日、排便1回。"),
    ("living", "先週、夜間の睡眠は5時間。", "本日、夜間の睡眠は6時間。"), ("adl", "先週、歩行は見守りでした。", "本日、歩行は自立。")])
def test_an_undated_record_that_names_nothing_is_closed_by_the_same_measure_of_a_later_day(category, undated, later):
    assert _now(_fact(1, category, undated), _fact(2, category, later, day=1))["attention"] == []
    assert _reasons(_now(_fact(1, category, undated))) == [("time_unknown", ["fact-1"])]


@pytest.mark.parametrize("category,undated,later", [
    ("incidents", "先週、自宅で転倒した。", "本日、歩行は杖で自立。"), ("excretion", "先週、血便あり。", "本日、排便1回。"),
    ("nutrition", "先週、食事中にむせ込みあり。", "本日、朝食は全量。"), ("living", "先週、夜間に眠れず。", "本日、夜間の睡眠は6時間。"),
    ("preferences", "先週、本人は自宅療養を希望。", "本日、本人は入浴を希望。"),
    ("incidents", "先週、転倒した。", "本日、ふらつきあり。"),                     # neither gives a value
    ("nutrition", "先週は半量。", "本日、朝食は全量。"),                         # which meal it was is not written
    ("nutrition", "先週、朝食は半量。", "本日、昼食は全量。"),
    ("excretion", "先週、排便1回、血便あり。", "本日、排便1回。"),                # the amount is the same, the event is not
    ("excretion", "先週、排便1回に血が混じる。", "本日、排便1回。"),
    ("adl", "先週、歩行中に転倒し介助。", "本日、歩行は自立。")])
def test_an_event_or_another_measure_of_an_undated_record_stays_to_be_checked(category, undated, later):
    later = _fact(2, "adl" if category == "incidents" else category, later, day=1)
    now = _now(_fact(1, category, undated), later)
    assert ("time_unknown", ["fact-1"]) in _reasons(now) and now["rows"][0]["current"]["refs"] == ["fact-2"]


def test_a_lost_event_is_not_closed_by_another_measure():
    later = _fact(2, "excretion", "本日、排便1回。", day=1)
    assert _reasons(_now(later, lost=[_fact(1, "excretion", "本日、血便あり。")])) == [("invalidated", [])]
    assert _now(later, lost=[_fact(1, "excretion", "本日、排便2回。")])["attention"] == []


def test_two_thousand_reports_of_one_dose_are_one_observation():
    row, = _now(*(_use(mid, TOOK) for mid in range(1, 2001)))["rows"]
    assert len(row["current"]["refs"]) == 2000 and row["previous"] is None


ACHE = (("symptom", "疼痛"),)   # a name that says nothing of the place


def _ache(mid, text, *, day=0, details=ACHE):
    return _pain(mid, text, text.split("NRS ")[1][0], day=day, details=details)


@pytest.mark.parametrize("details", [ACHE, ()])
@pytest.mark.parametrize("one,other,label", [
    ("腰の痛み", "肩の痛み", "肩"), ("腰痛", "頭痛", "頭"), ("左膝の痛み", "右膝の痛み", "膝・安静時・右")])
def test_pain_of_another_place_is_never_the_value_before(one, other, label, details):
    now = _now(_ache(1, f"本日、安静時の{one}はNRS 6。", details=details), _ache(2, f"本日、安静時の{other}はNRS 2。", day=1, details=details))
    rows = {row["current"] and row["current"]["text"]: row for row in now["rows"]}
    assert len(now["rows"]) == 2 and rows["2"]["previous"] is None and label in rows["2"]["label"]
    assert (rows[None]["previous"]["text"], rows[None]["comparison"]) == ("6", "no_current")


@pytest.mark.parametrize("where,missing", [
    ("", "site"), ("腰と膝の", "site"), ("頭痛なし、", "site"), ("右第3趾の", "site"), ("創部の", "site"), ("膝の", "side")])
def test_a_pain_whose_exact_place_is_not_read_has_no_value_before_it(where, missing):
    now = _now(*(_ache(day + 1, f"本日、安静時の{where}痛みはNRS {score}。", day=day) for day, score in ((0, 6), (1, 2))))
    row, = now["rows"]
    assert (row["current"]["text"], row["previous"], row["comparison"]) == ("2", None, "not_comparable") and missing in row["missing"]


@pytest.mark.parametrize("one,other,missing", [
    ("頭はしっかりされている。", "頭ははっきりしている。", "site"), ("右手で食事摂取。", "右手で杖を使用。", "site"),
    ("右手で杖を使用し、", "右手で杖を使用し、", "site"), ("右手で杖を使用し", "右手で杖を使用し", "site"),
    ("頭痛薬を内服。", "頭痛薬を内服。", "site"), ("頭痛はなく、", "頭痛はなく、", "site"),
    ("右手で食事摂取、膝の", "右手で食事摂取、膝の", "side")])   # the side of the hand is not that of the knee
def test_a_place_named_for_something_else_is_not_where_the_pain_is(one, other, missing):
    row, = _now(_ache(1, f"本日、{one}安静時の痛みはNRS 6。"), _ache(2, f"本日、{other}安静時の痛みはNRS 3。", day=1))["rows"]
    assert (row["current"]["text"], row["previous"], row["comparison"]) == ("3", None, "not_comparable") and missing in row["missing"]
    assert not any(word in row["label"] for word in ("頭", "手", "右"))


@pytest.mark.parametrize("where,label", [
    ("腰に鈍痛あり、安静時NRS {}。", "腰"), ("腰は安静時NRS {}。", "腰"), ("痛みは腰、安静時NRS {}。", "腰"), ("腰、安静時の痛みはNRS {}。", "腰"),
    ("右膝の強い痛み、安静時NRS {}。", "右"), ("右手で食事摂取。安静時の腰の痛みはNRS {}。", "腰"), ("疼痛（右膝）安静時NRS {}。", "右")])
def test_a_place_tied_to_the_pain_still_reaches_its_value(where, label):
    row, = _now(*(_ache(day + 1, "本日、" + where.format(score), day=day) for day, score in ((0, 6), (1, 3))))["rows"]
    assert (row["previous"]["text"], row["comparison"]) == ("6", "comparable") and label in row["label"]


def test_one_place_written_in_other_words_stays_one_series():
    now = _now(_ache(1, "本日、安静時の痛みはNRS 6。", details=(*ACHE, ("body_site", "腰部"))), _ache(2, "本日、安静時の腰の痛みはNRS 2。", day=1))
    row, = now["rows"]
    assert (row["previous"]["text"], row["comparison"], row["label"]) == ("6", "comparable", "疼痛（腰・安静時・NRS）")


LOW_BACK, BACK_ACHE = (("symptom", "腰部痛"),), (*ACHE, ("body_site", "腰"))


@pytest.mark.parametrize("text,details", [
    ("本日、安静時の腰部痛はNRS 3。", LOW_BACK), ("本日、安静時の痛みはNRS 3。", BACK_ACHE), ("本日、安静時の腰の痛みはNRS 3。", ())])
def test_the_pain_of_one_place_is_one_series_whatever_it_is_called(text, details):
    older = _pain(1, BED + "6。", "6")
    row, = _now(older, _ache(2, text, day=1, details=details))["rows"]
    assert (row["current"]["text"], row["previous"]["text"], row["comparison"]) == ("3", "6", "comparable")
    now = _now(older, _at(_ache(2, text, details=details), HOUR))   # which is the later one is not written
    assert now["rows"] == [] and {ref for _, refs in _reasons(now) for ref in refs} == {"fact-1", "fact-2"}


@pytest.mark.parametrize("text", ["先週、腰部痛あり。", "腰部痛の記載は誤りでした。"])
def test_an_open_record_under_another_name_takes_back_the_current_pain(text):
    now = _now(_pain(1, BED + "6。", "6"), _fact(2, "symptoms", text, day=1, details=LOW_BACK))
    assert all(row["current"] is None for row in now["rows"]) and any(refs == ["fact-2"] for _, refs in _reasons(now))


@pytest.mark.parametrize("one,other", [
    (("腰痛", "腰痛"), ("腰背部痛", "腰背部痛")), (("右膝痛", "右膝の痛み"), ("左膝痛", "左膝の痛み")), (("右膝痛", "右膝の痛み"), ("膝関節痛", "右膝の痛み")),
    (("疼痛", "右下肢の痛み"), ("しびれ", "右下肢のしびれと痛み"))])
def test_pains_that_are_not_surely_the_same_stay_two_rows(one, other):
    now = _now(*(_ache(day + 1, f"本日、安静時の{words}はNRS {score}。", day=day, details=(("symptom", name),))
                 for day, (score, (name, words)) in enumerate(((6, one), (3, other)))))
    assert len(now["rows"]) == 2 and all(row["previous"] is None for row in now["rows"])


@pytest.mark.parametrize("named", [True, False, None])   # by its own words, as 「疼痛」, or not at all
@pytest.mark.parametrize("one,other", [
    ("胸の痛み", "肋骨の痛み"), ("右ふくらはぎの痛み", "右すねの痛み"), ("腰痛", "腰椎の痛み"), ("頭痛", "こめかみの痛み"), ("首の痛み", "頸椎の痛み"),
    ("頭の痛み", "後頭部の痛み"), ("腰痛", "腰椎圧迫骨折の痛み"), ("腰の痛み", "腰の圧迫骨折の痛み")])
def test_a_part_of_a_place_is_another_pain_than_the_place(one, other, named):
    now = _now(*(_ache(day + 1, f"本日、安静時の{words}はNRS {score}。", day=day,
                       details=(("symptom", words),) if named else () if named is None else ACHE)
                 for day, (score, words) in enumerate(((6, one), (3, other)))))
    assert len(now["rows"]) == 2 and all(row["previous"] is None or row["current"] is None for row in now["rows"])


def test_the_pain_of_a_fracture_called_only_a_pain_is_not_the_low_back_pain():
    now = _now(_pain(1, BED + "6。", "6"), _ache(2, "本日、安静時の腰椎圧迫骨折の痛みはNRS 3。", day=1))
    assert len(now["rows"]) == 2 and all(row["previous"] is None for row in now["rows"])
    now = _now(_fact(1, "symptoms", "先週、肋骨の痛みあり。", details=ACHE), _ache(2, "本日、安静時の胸の痛みはNRS 3。", day=1))
    assert ("time_unknown", ["fact-1"]) in _reasons(now)


@pytest.mark.parametrize("name", ["合成薬Ａ", "合成薬 A", "合成薬a"])
def test_a_drug_written_in_another_width_or_case_is_the_same_drug(name):
    details = (("drug_name", name),)
    now = _now(_use(1, TOOK), _use(2, f"本日8時30分、{name}は飲んでいません。", details=details))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]
    row, = _now(_use(1, TOOK), _use(2, f"本日8時、{name}は飲んでいません。", day=1, details=details))["rows"]
    assert (row["current"]["text"], row["previous"]["text"]) == ("使用なし", "使用あり")
    row, = _now(_use(1, TOOK), _use(2, f"{name}は飲んでいません。", day=1, details=details))["rows"]   # its day is not written
    assert row["current"] is None


def test_another_strength_or_drug_is_never_joined():
    for name in ("合成薬A錠5mg", "合成薬B"):
        now = _now(_use(1, TOOK), _use(2, f"本日8時30分、{name}は飲んでいません。", details=(("drug_name", name),)))
        assert len(now["rows"]) == 2 and all(row["previous"] is None for row in now["rows"])


def test_a_symptom_named_after_another_place_is_not_compared():
    row, = _now(*(_pain(day + 1, f"本日、安静時の左膝の痛みはNRS {score}。", score, day=day) for day, score in ((0, "6"), (1, "2"))))["rows"]
    assert row["previous"] is None and "site" in row["missing"]   # the name says 腰痛


NRS = "安静時の腰痛はNRS "
SEVEN, TEN = f"本日7時30分、{NRS}6/10。", f"本日10時30分、{NRS}3/10。"


def _current(now):
    return [(row["current"] and (row["current"]["text"], row["current"]["observed_at"][5:16]), row["previous"] and row["previous"]["text"])
            for row in now["rows"]]


def test_two_clock_times_of_one_day_are_two_observations_in_that_order():
    """The accepted example: 07:30 6/10, 10:30 3/10, and yesterday's 8/10 that arrives at 11:44."""
    now = _now(_pain(1, SEVEN, "6/10"), _pain(2, TEN, "3/10", hours=9), _pain(3, f"昨日21時、{NRS}8/10。", "8/10", hours=10))
    row, = now["rows"]
    assert row["current"] == {"text": "3/10", "observed_at": "2026-10-15T10:30:00+09:00", "precision": "minute", "refs": ["fact-2"]}
    assert (row["previous"]["text"], row["previous"]["observed_at"]) == ("6/10", "2026-10-15T07:30:00+09:00")
    assert row["comparison"] == "comparable" and now["attention"] == []


def test_the_order_of_posting_does_not_decide_between_two_clock_times():
    assert _current(_now(_pain(1, TEN, "3/10"), _pain(2, SEVEN, "6/10", hours=9))) == [(("3/10", "10-15T10:30"), "6/10")]
    late = _pain(2, f"昨日7時30分、{NRS}6/10。", "6/10", day=1)
    assert _current(_now(_pain(1, TEN, "3/10"), late)) == [(("3/10", "10-15T10:30"), "6/10")]


@pytest.mark.parametrize("other,score", [
    (f"本日、{NRS}6/10。", "6/10"),                        # a clock time on one side only
    (f"本日10時30分、{NRS}6/10。", "6/10"),                # one time, two values
    ("本日7時30分、体動時の腰痛はNRS 6/10。", "6/10"),      # another condition
    ("本日7時30分、腰痛はNRS 6/10。", "6/10"),              # the condition is not stated
    ("本日7時30分、安静時の左の腰痛はNRS 6/10。", "6/10"),  # another side
    ("本日7時30分、安静時の腰痛はVAS 60mm。", "60mm"),      # another scale
    (f"本日7時頃、{NRS}6/10。", "6/10"),                   # not an exact time
    (f"本日7時から10時まで、{NRS}6/10。", "6/10"),          # a span
    (f"本日23時50分、{NRS}6/10。", "6/10"),                # after it was posted
])
def test_a_day_whose_times_do_not_all_order_the_values_stays_to_be_checked(other, score):
    now = _now(_pain(1, other, score), _pain(2, TEN, "3/10", hours=9))
    assert all(row["current"] is None for row in now["rows"]) and ("conflicting", ["fact-1", "fact-2"]) in _reasons(now)


def test_an_ordered_day_still_passes_the_later_checks():
    pair = _pain(1, SEVEN, "6/10"), _pain(2, TEN, "3/10", hours=9)
    wrong = _fact(3, "symptoms", "腰痛の記載は誤りでした。", day=1, details=PAIN)
    assert all(row["current"] is None for row in _now(*pair, wrong)["rows"])
    assert all(row["current"] is None for row in _now(*pair, lost=[_pain(4, f"本日、{NRS}9/10。", "9/10", day=1)])["rows"])
    third = _pain(5, f"本日10時30分、{NRS}5/10。", "5/10", hours=10)
    assert all(row["current"] is None for row in _now(*pair, third)["rows"])


def test_an_ordered_day_stays_ordered_when_a_later_day_arrives():
    now = _now(_pain(1, f"本日7時30分、{NRS}6。", "6"), _pain(2, f"本日10時30分、{NRS}3。", "3", hours=9), _pain(3, f"本日9時30分、{NRS}5。", "5", day=1))
    assert _current(now) == [(("5", "10-16T09:30"), "3")] and now["attention"] == []
    assert now["rows"][0]["comparison"] == "comparable"


@pytest.mark.parametrize("text", ["腰痛はNRS 2ですか？", "本日、安静時の腰痛はNRS 2ですか？", "本日、安静時の腰痛はNRS 2でしょうか。", "本日、安静時の腰痛はNRS 2？"])
@pytest.mark.parametrize("day", [0, 1])
def test_a_question_that_gives_an_amount_is_no_observation(text, day):
    now = _now(_pain(1, SEVEN, "6/10"), _pain(2, TEN, "3/10", hours=9), _pain(3, text, "2", day=day, hours=10))
    assert _current(now) == [(("3/10", "10-15T10:30"), "6/10")] and [refs for _, refs in _reasons(now)] == [["fact-3"]]


@pytest.mark.parametrize("text", ["本日、安静時の腰痛はNRS 2、様子見でよいですか？", "本日、安静時の腰痛はNRS 2ですが受診は必要ですか？"])
def test_a_question_about_something_else_still_leaves_its_amount_to_be_checked(text):
    now = _now(_pain(1, SEVEN, "6/10"), _pain(2, TEN, "3/10", hours=9), _pain(3, text, "2", hours=10))
    assert now["rows"] == [] and {ref for _, refs in _reasons(now) for ref in refs} == {"fact-1", "fact-2", "fact-3"}


def test_two_hundred_ordered_days_cite_only_the_last_two_values():
    now = _now(*(_pain(day * 4 + n + 1, f"本日{7 + n}時、{NRS}{(day + n) % 9 + 1}。", str((day + n) % 9 + 1), day=day)
                 for day in range(200) for n in range(4)))
    row, = now["rows"]
    assert (row["current"]["refs"], row["previous"]["refs"]) == (["fact-800"], ["fact-799"])
    assert now["attention"] == [] and set(now["sources"]) == {"fact-799", "fact-800"}


def test_the_time_of_a_dose_does_not_order_the_pain_after_it():
    now = _now(_pain(1, f"本日10時、{NRS}6。", "6"), _pain(2, f"本日8時に内服、その後{NRS}3。", "3", hours=9))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


def _withdrawal(fact):
    """A signed withdrawal of this one record, as the projection reads it."""
    return [{"entity": projection.dependency_entity(fact), "axis": axis, "day": "2026-10-15",
             "origin": {"kind": chat_revision_receipts.KIND, "target_assertion": projection.dependency_assertion(fact)},
             "target_origin": {"message_id": fact["message_id"], "content_hash": fact["content_hash"]}}
            for axis in projection.dependency_axes(fact)]


@pytest.mark.parametrize("gone", [0, 1])
def test_a_time_whose_source_was_withdrawn_is_neither_current_nor_previous(gone):
    pair = _pain(1, SEVEN, "6/10"), _pain(2, TEN, "3/10", hours=9)
    now = _now(*pair, losses=_withdrawal(pair[gone]))
    text = ("6/10", "3/10")[gone]
    assert all(text not in (row[key] or {}).get("text", "") for row in now["rows"] for key in ("current", "previous"))
    assert ("source_withdrawn", [f"fact-{gone + 1}"]) in _reasons(now)


def test_a_withdrawn_record_that_was_read_in_part_is_named_withdrawn():
    fact = {**_amount(1, ONE + "しました。", "1錠"), "extraction_partial": True}
    assert _reasons(_now(fact)) == [("partial_extraction", ["fact-1"])]
    assert _reasons(_now(fact, losses=_withdrawal(fact))) == [("source_withdrawn", ["fact-1"])]


def test_a_plan_is_shown_only_while_one_of_its_records_stands():
    text = "明日8時に合成薬Aを1錠服用予定です。"
    first, second = _amount(1, text, "1錠"), {**_amount(2, text, "1錠"), "content_hash": "1" * 64}
    assert [entry["refs"] for entry in _now(first, second)["plans"]] == [["fact-1", "fact-2"]]
    assert [entry["refs"] for entry in _now(first, second, losses=_withdrawal(first))["plans"]] == [["fact-2"]]
    assert _now(first, losses=_withdrawal(first))["plans"] == []


def test_a_withdrawn_correction_gives_no_value():
    old, fixed = _pain(1, SEVEN, "6/10"), _pain(2, "本日7時30分の安静時の腰痛の訂正、NRS 5/10です。", "5/10", hours=9)
    now = _now(old, fixed, losses=_withdrawal(fixed))
    assert "correction_refs" not in str(now) and ("source_withdrawn", ["fact-2"]) in _reasons(now)


def test_the_day_before_is_not_drawn_into_the_ordered_day():
    now = _now(_pain(1, f"本日、{NRS}8/10。", "8/10", day=-1), _pain(2, SEVEN, "6/10"), _pain(3, TEN, "3/10", hours=9))
    assert _current(now) == [(("3/10", "10-15T10:30"), "6/10")]


def test_unnamed_amounts_of_two_clock_times_are_ordered_but_not_compared_without_a_span():
    now = _now(_fluid(1, "本日8時、水分は200 mL。"), _fluid(2, "本日10時、水分は300 mL。"))
    assert _current(now) == [(("300 mL", "10-15T10:00"), "200 mL")] and now["rows"][0]["comparison"] == "not_comparable"


def test_the_same_dose_at_two_times_of_one_post_is_two_uses_and_a_quote_adds_none():
    first, second = "本日8時、合成薬Aを1錠服用しました。", "本日12時、合成薬Aを1錠服用しました。"
    body, reply = first + second, f"「{first}」とのこと、承知しました。"
    facts = [_at(_fact(mid, "medications", text, details=DRUG, body=source), 10 * HOUR + mid)
             for mid, text, source in ((1, first, body), (2, second, body), (3, first, reply), (4, first, reply))]
    facts[1]["message_id"] = 1
    row, = _now(*facts, bodies={1: body, 3: reply, 4: reply})["rows"]
    assert (row["current"]["observed_at"][11:16], row["current"]["refs"]) == ("12:00", ["fact-2"])
    assert (row["previous"]["observed_at"][11:16], row["previous"]["refs"]) == ("08:00", ["fact-1", "fact-3", "fact-4"])


@pytest.mark.parametrize("text", [
    "合成薬Aは飲んでいませんか？", "合成薬Aを飲むよう伝えてください。", "合成薬Aを飲みたい。", "合成薬Aは服用しましたか？",
    "合成薬Aを服用してください。", "合成薬Aを飲みたいとの希望あり。"])
@pytest.mark.parametrize("day", [0, 1, 5])
def test_a_question_a_request_or_a_wish_never_changes_the_recorded_use(text, day):
    used = _at(_fact(1, "medications", "本日8時、合成薬Aを服用しました。", details=DRUG), 9 * HOUR)
    now = _now(used, _at(_fact(2, "medications", text, day=day, details=DRUG), 10 * HOUR))
    row, = now["rows"]
    assert row["current"] == {"text": "使用あり", "observed_at": "2026-10-15T08:00:00+09:00", "precision": "minute", "refs": ["fact-1"]}
    assert row["previous"] is None and any("fact-2" in refs for _, refs in _reasons(now))


@pytest.mark.parametrize("text", [
    "合成薬Aは服用していません。", "合成薬Aを飲み忘れたので飲むよう伝えてください。", "合成薬Aを飲んでいないようですが良いですか？",
    "合成薬Aを飲みたいと言うが飲んでいない。", "合成薬Aを飲みたくない。", "合成薬Aを中止するよう伝えてください。"])
def test_words_that_may_deny_the_use_still_take_back_the_current_value(text):
    used = _at(_fact(1, "medications", "本日8時、合成薬Aを服用しました。", details=DRUG), 9 * HOUR)
    assert [row["current"] for row in _now(used, _fact(2, "medications", text, day=1, details=DRUG))["rows"]] == [None]


def test_a_short_quote_does_not_hide_the_denial_in_the_rest_of_its_sentence():
    used = _at(_fact(1, "medications", "本日8時、合成薬Aを服用しました。", details=DRUG), 9 * HOUR)
    body = "合成薬Aを飲みたいと言うが飲んでいない。"
    wish = _fact(2, "medications", "合成薬Aを飲みたい", day=1, details=DRUG, body=body)
    row, = _now(used, wish, bodies={1: used["evidence"], 2: body})["rows"]
    assert row["current"] is None


FLUID = "本日11時までの飲水は400 mL。"


def _fluid(mid, text, *, day=0, hours=9, **more):
    return _at(_fact(mid, "nutrition", text, day=day, **more), hours * HOUR + mid)


@pytest.mark.parametrize("text", [
    "本日11時までの飲水、同じ集計の訂正、300 mL。", "本日11時までの飲水の訂正、300 mLです。", "同じ集計の訂正、300 mL。",
    f"投稿#1の「{FLUID}」を訂正しました。300 mLです。"])
def test_an_explicit_correction_gives_the_current_value_and_is_marked(text):
    """The accepted example: 400 is neither added to 300 nor a value the patient had before."""
    now = _now(_fluid(1, FLUID), _fluid(2, text))
    row, = now["rows"]
    assert row["current"] == {"text": "300 mL", "observed_at": "2026-10-15", "precision": "day", "refs": ["fact-2"],
                              "corrected": True, "correction_refs": ["fact-1", "fact-2"]}
    assert row["previous"] is None and row["comparison"] == "no_previous" and now["attention"] == []
    assert set(now["sources"]) == {"fact-1", "fact-2"} and not any(amount in str(now) for amount in ("400 mL", "700 mL"))


def test_a_corrected_earlier_value_is_the_previous_one_and_keeps_its_own_time():
    fixed = _at(_fact(3, "symptoms", f"投稿#1の「{SEVEN}」を訂正しました。NRS 5/10です。", details=PAIN), 10 * HOUR)
    row, = _now(_pain(1, SEVEN, "6/10"), _pain(2, TEN, "3/10", hours=9), fixed)["rows"]
    assert (row["current"]["text"], "corrected" in row["current"]) == ("3/10", False)
    assert row["previous"] == {"text": "5/10", "observed_at": "2026-10-15T07:30:00+09:00", "precision": "minute",
                               "refs": ["fact-3"], "corrected": True, "correction_refs": ["fact-1", "fact-3"]}


@pytest.mark.parametrize("text", [
    "本日7時30分の安静時の腰痛の訂正、NRS 5/10です。", "訂正です。本日7時30分、安静時の腰痛はNRS 5/10。", "本日、安静時の腰痛の訂正、NRS 5/10。"])
def test_a_score_out_of_ten_is_corrected_without_being_read_as_a_date(text):
    row, = _now(_pain(1, SEVEN, "6/10"), _pain(2, text, "5/10", hours=9))["rows"]
    assert row["current"]["text"] == "5/10" and row["current"]["correction_refs"] == ["fact-1", "fact-2"]
    assert row["current"]["observed_at"] == "2026-10-15T07:30:00+09:00" and row["previous"] is None


def test_a_correction_posted_the_next_day_keeps_the_day_of_the_observation():
    row, = _now(_fluid(1, FLUID), _fluid(2, "昨日11時までの飲水の訂正、300 mL。", day=1))["rows"]
    assert (row["current"]["text"], row["current"]["observed_at"]) == ("300 mL", "2026-10-15")


@pytest.mark.parametrize("quoted", [False, True])
def test_of_ten_corrections_in_a_row_only_the_last_gives_the_value(quoted):
    """Each names the same span, or quotes the first record; a version that quotes cannot be quoted itself."""
    say = (lambda n: f"投稿#1の「{FLUID}」を訂正しました。{n} mLです。") if quoted else (lambda n: f"本日11時までの飲水の訂正、{n} mL。")
    now = _now(_fluid(1, FLUID), *(_fluid(mid, say(400 - mid * 10)) for mid in range(2, 12)))
    row, = now["rows"]
    assert (row["current"]["text"], row["current"]["refs"]) == ("290 mL", ["fact-11"])
    assert row["current"]["correction_refs"] == [f"fact-{mid}" for mid in range(1, 12)]
    assert row["previous"] is None and now["attention"] == []


@pytest.mark.parametrize("posts", [
    [(1, FLUID), (2, "本日15時までの飲水は700 mL。"), (3, "本日の飲水の訂正、300 mL。")],   # two it may be about
    [(1, FLUID), (3, "本日15時までの飲水の訂正、300 mL。")],                            # another span
    [(1, FLUID), (3, "昨日11時までの飲水の訂正、300 mL。")],                            # another day
    [(1, FLUID), (3, "本日11時までの飲水、訂正してください、300 mL。")],                  # asked for, not made
    [(1, FLUID), (3, "本日11時までの飲水の訂正、300 mLでしょうか。")],
    [(1, FLUID), (3, "本日11時までの飲水の訂正、300 mLか250 mL。")],
    [(1, FLUID), (3, "本日11時までの飲水の訂正。")],                                  # no value
    [(1, FLUID), (3, "本日11時までの飲水の訂正、300 cc。")],                            # another unit
    [(1, FLUID), (3, f"投稿#9の「{FLUID}」を訂正しました。300 mLです。")],                      # an unknown record
    [(1, FLUID), (3, f"投稿#1の「{FLUID}」を訂正しました。15時まで300 mLです。")],
    [(1, FLUID), (3, f"投稿#3の「{FLUID}」を訂正しました。300 mLです。")],                      # itself
    [(1, "飲水は400 mL。"), (3, "飲水の訂正、300 mL。")],                                # no day
])
def test_a_correction_that_is_not_settled_makes_neither_value_current(posts):
    now = _now(*(_fluid(mid, text) for mid, text in posts))
    assert all(row["current"] is None for row in now["rows"]) and now["attention"]
    assert "correction_refs" not in str(now)


def test_a_correction_never_reaches_another_patient_or_an_edited_record():
    other = {**_fluid(1, FLUID), "project_id": 2}
    now = _now(other, _fluid(2, f"投稿#1の「{FLUID}」を訂正しました。300 mLです。"))
    assert "correction_refs" not in str(now)
    now = _now(_fluid(1, FLUID), _fluid(3, "本日11時までの飲水の訂正、300 mL。"), lost=[_fluid(2, "本日11時までの飲水は500 mL。")])
    assert all(row["current"] is None for row in now["rows"]) and "correction_refs" not in str(now)


def test_an_open_or_withdrawn_later_version_does_not_leave_an_older_one_current():
    first, second = _fluid(1, FLUID), _fluid(2, "本日11時までの飲水の訂正、300 mL。")
    for text in ("本日11時までの飲水の記載は誤りでした。", "投稿#2の「本日11時までの飲水の訂正、300 mL。」を撤回します。"):
        assert all(row["current"] is None for row in _now(first, second, _fluid(3, text))["rows"])


def test_a_corrected_value_leaves_every_field_and_does_not_revive_an_older_one():
    old, wrong = _pain(1, BED + "8。", "8", day=-1), _pain(2, BED + "6。", "6")
    fixed = _at(_fact(3, "symptoms", f"投稿#2の「{BED}6。」を訂正しました。", day=1, details=PAIN), HOUR)
    now = _now(old, wrong, fixed)
    assert all(row["current"] is None for row in now["rows"])
    assert "fact-2" not in str(now) and ("correction", ["fact-3"]) in _reasons(now)


def test_an_unresolved_correction_keeps_the_report_it_may_be_about_out_of_the_previous_value():
    now = _now(_pain(1, BED + "6。", "6"), _fact(2, "symptoms", "腰痛の記載は誤りでした。", day=1, details=PAIN))
    assert now["rows"] == [] and any(reason == "correction" for reason, _ in _reasons(now))


def test_ten_edits_leave_only_the_last_valid_version():
    """An edit replaces the post's facts, so the earlier versions reach the reading as lost ones."""
    versions = [_pain(1, f"{BED}{n}。", str(n)) for n in range(10)]
    for n, fact in enumerate(versions):
        fact["id"] = f"version-{n}"
    extracted = _now(versions[-1], lost=())
    assert extracted["rows"][0]["current"]["text"] == "9" and extracted["rows"][0]["previous"] is None
    waiting = _now(lost=versions[:-1], unanalysed=1)
    assert waiting["rows"] == [] and waiting["status"] == "partial"
    assert _reasons(waiting) == [("invalidated", [])] and waiting["pending"] == [{"reason": "awaiting_analysis", "count": 1}]
    assert "version-" not in str(waiting) and "NRS" not in str(waiting)


def test_a_lost_record_keeps_the_older_value_dated_and_not_current():
    now = _now(_fact(1, "nutrition", "本日、朝食は半量。"), lost=[_fact(2, "nutrition", "本日、朝食は全量。")])
    row, = now["rows"]
    assert row["current"] is None and row["previous"]["text"] == "半量" and "全量" not in str(now)
    assert _reasons(now) == [("invalidated", [])] and now["status"] == "partial"


def test_every_reason_is_listed_at_once():
    now = _now(_fact(1, "nutrition", "先週は半量。"), lost=[_fact(2, "excretion", "本日、排便1回。")], unanalysed=3,
               fresh={"publication": "unpublished", "analysis": "acquisition_incomplete", "next_generation": {"state": "paused"}})
    assert {reason for reason, _ in _reasons(now)} == {"time_unknown", "invalidated"}
    assert now["pending"] == [{"reason": "awaiting_publication", "count": None}, {"reason": "awaiting_analysis", "count": 3},
                              {"reason": "acquisition_incomplete", "count": None}, {"reason": "generation_paused", "count": None}]


@pytest.mark.parametrize("options", [{"outdated": True}, {"fresh": {"publication": "unpublished"}}])
def test_nothing_is_current_while_the_reading_is_out_of_date_or_unpublished(options):
    row, = _now(_pain(1, BED + "3。", "3"), **options)["rows"]
    assert row["current"] is None and row["previous"]["text"] == "3" and row["comparison"] == "no_current"


def test_without_a_published_reading_no_row_is_made():
    now = patient_state_now.build_now(None, freshness=FRESH, unanalysed=2, outdated=True, clinical_at=T0, item_labels=STATE_ITEMS)
    assert now["status"] == "unavailable" and now["rows"] == now["plans"] == []
    assert [entry["reason"] for entry in now["pending"]] == ["awaiting_publication", "awaiting_analysis"]


def test_unnamed_reports_the_projection_cannot_relate_stay_to_be_checked():
    now = _now(_fact(1, "nutrition", "本日、朝食は全量。"), _at(_fact(2, "nutrition", "本日、昼食は半量。"), HOUR))
    assert now["rows"] == [] and _reasons(now) == [("unconfirmed", ["fact-1", "fact-2"])]


def test_values_without_a_stated_condition_are_shown_but_not_compared():
    row, = _now(_pain(1, "本日、腰痛はNRS 6。", "6"), _pain(2, "本日、腰痛はNRS 3。", "3", day=1))["rows"]
    assert row["comparison"] == "not_comparable" and "condition" in row["missing"]


@pytest.mark.parametrize("facts", [
    [_use(1, "本日、朝の薬を服用しました。", details=())],
    [_fact(1, "preferences", "本日、本人は自宅療養を希望。")],
    [_fact(1, "nutrition", "本日、朝食は全量摂取できず。")],
    [_ache(1, "本日、安静時の腰の痛みはNRS 6。"), _fact(2, "symptoms", "本日、安静時の腰の痛みはNRS 6→3。", day=1, details=ACHE)],
    [_fact(1, "symptoms", "本日、安静時の腰の痛みはNRS 6→3。", details=ACHE), _ache(2, "本日、安静時の腰の痛みはNRS 2。", day=1)]])
def test_a_value_that_was_not_read_is_named_missing_and_never_compared(facts):
    rows = [row for row in _now(*facts)["rows"] if any(row[key] and row[key]["text"] is None for key in ("current", "previous"))]
    assert rows and all("value" in row["missing"] and row["comparison"] != "comparable" for row in rows)
    assert all(row[key]["refs"] for row in rows for key in ("current", "previous") if row[key])


def test_an_allergy_report_stays_when_a_symptom_has_gone():
    now = _now(_fact(1, "allergies", "本日、本人より合成薬Aのアレルギーがあると申告。"),
               _fact(2, "symptoms", "本日、腰痛は消失しました。", day=1, details=PAIN))
    assert ("allergy_report", ["fact-1"]) in _reasons(now)


def test_the_patients_and_the_familys_wishes_are_separate_rows_and_an_unnamed_one_is_nobodys():
    wish, family = _fact(1, "preferences", "本日、本人は自宅療養を希望。"), _fact(2, "preferences", "本日、長女は施設入所を希望。", reported="family")
    rows = _now(wish, family)["rows"]
    assert [(row["item"], row["current"]["refs"]) for row in rows] == [("patient_wish", ["fact-1"]), ("family_wish", ["fact-2"])]
    unnamed = _now(_fact(3, "preferences", "本日、自宅療養を希望。", reported=None))
    assert "patient_wish" not in {entry["item"] for entry in (*unnamed["rows"], *unnamed["attention"])}


def test_a_family_members_symptom_is_not_in_the_patients_now():
    now = _now(_fact(1, "symptoms", "本日、長女は腰痛あり。", details=PAIN, reported="family"))
    assert all(row["subject"] != "family" for row in now["rows"]) and all(row["current"] is None for row in now["rows"])


def test_a_plan_keeps_its_written_time_and_reaching_it_completes_nothing():
    plan = _fact(1, "followup", "明日14時に訪問予定です。")
    for clinical_at, passed in ((T0, False), (T0 + 5 * 86400, True)):
        entry, = _now(plan, clinical_at=clinical_at)["plans"]
        assert (entry["kind"], entry["at"], entry["passed"]) == ("visit", "2026-10-16T14:00:00+09:00", passed)


def test_more_reports_than_a_page_all_reach_the_counts():
    facts = [_fact(mid, "medications", "先週、合成薬Aを服用しました。", details=DRUG) for mid in range(1, 301)]
    entry, = _now(*facts)["attention"]
    assert len(entry["refs"]) == 300
