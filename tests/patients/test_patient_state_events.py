"""状態の報告を観察1回ごとに分ける変換: 時点・条件・値を引用から決め、決まらない属性は空のまま返す（完全合成）。"""
import pytest

import patient_state_items as states
from patient_state_events import normalize_occurrences, sites
from test_patient_state_occurrences import DRUG_A, PAIN, _facts

NOON = 40_000   # the posts of this file are written at 13:53 JST


def _read(*posts):
    """Occurrences of (body, rows) posts, numbered from 1."""
    facts, bodies = [], {}
    for mid, (body, *rows) in enumerate(posts, 1):
        facts += _facts(body, *rows, mid=mid, seconds=NOON + mid * 60)
        bodies[mid] = body
    return normalize_occurrences(states.assess(facts, bodies=bodies)["reports"], bodies=bodies)


def _one(category, text, details=()):
    return _read((text, ("one", category, text, details)))


def test_the_same_dose_at_two_written_times_of_one_post_is_two_events():
    first, second = "本日8時、合成薬Aを1錠服用しました。", "本日12時、合成薬Aを1錠服用しました。"
    found = _read((first + second, ("eight", "medications", first, DRUG_A), ("noon", "medications", second, DRUG_A)))
    assert [(row["axis"], row["value"], row["at"], row["precision"]) for row in found] == [
        ("use", "使用あり", "2026-10-15T08:00:00+09:00", "minute"), ("use", "使用あり", "2026-10-15T12:00:00+09:00", "minute")]
    assert len({row["event_id"] for row in found}) == 2 and len({row["series"] for row in found}) == 1


def test_one_quote_that_names_two_times_is_split_without_lending_its_verb():
    found = _one("medications", "本日8時に合成薬Aを1錠、12時に1錠服用しました。", (*DRUG_A, ("actual_dose", "1錠")))
    doses = [row for row in found if row["axis"] == "actual_dose"]
    assert [row["at"][11:16] for row in doses] == ["08:00", "12:00"] and {row["value"] for row in doses} == {"1錠"}


def test_a_quoting_reply_adds_evidence_and_no_event():
    said = "本日8時、合成薬Aを1錠服用しました。"
    reply = f"「{said}」とのこと、承知しました。"
    found = _read((said, ("said", "medications", said, DRUG_A)), (reply, ("r1", "medications", said, DRUG_A)),
                  (reply, ("r2", "medications", said, DRUG_A)))
    assert [row["repeats"] for row in found] == [None, "said", "said"]
    assert len({row["event_id"] for row in found}) == 1


def test_the_same_sentence_twice_without_a_time_is_not_proof_of_two_events():
    text = "本日、合成薬Aを1錠服用しました。"
    found = _read((text + "\n" + text, ("a", "medications", text, DRUG_A), ("b", "medications", text, DRUG_A)))
    assert len(found) == 2 and len({row["event_id"] for row in found}) == 1
    assert len({row["evidence_id"] for row in found}) == 2 and all("clock" in row["missing"] for row in found)


@pytest.mark.parametrize("text", ["朝食は全量。", "本日は全量、先週は半量。"])
def test_an_unknown_day_stays_empty(text):
    for row in _one("nutrition", text):
        assert (row["at"], row["precision"], row["basis"]) == (None, "unknown", None) and "day" in row["missing"]


@pytest.mark.parametrize("when,clock", [
    ("本日10時30分", "10:30"), ("本日午前3時", "03:00"), ("本日１２：１５", "12:15"),
    ("本日3時", None), ("本日夜8時", None), ("本日10時頃", None), ("本日10時以降", None), ("本日25時", None)])
def test_only_an_exact_time_is_read_as_one(when, clock):
    row, = _one("symptoms", f"{when}、安静時の腰痛はNRS 3。", PAIN)
    assert row["at"] == (f"2026-10-15T{clock}:00+09:00" if clock else "2026-10-15")
    assert ("clock" in row["missing"]) is (clock is None)


def test_a_time_after_the_post_is_not_an_observation():
    row, = _one("symptoms", "本日21時、安静時の腰痛はNRS 3。", PAIN)
    assert row["state"] == "unconfirmed" and row["assertion"] == "unconfirmed"


@pytest.mark.parametrize("category,text,details,expected", [
    ("symptoms", "本日、安静時NRS 2、体動時NRS 5の腰痛あり。", PAIN, [("condition", "安静時", "2"), ("condition", "体動時", "5")]),
    ("nutrition", "本日、朝食は全量、昼食は半量。", (), [("meal", "朝食", "全量"), ("meal", "昼食", "半量")]),
    ("nutrition", "本日、朝食は主食全量、副食半量。", (), [("component", "主食", "全量"), ("component", "副食", "半量")]),
    ("living", "本日、昼寝は2時間、夜間は6時間の睡眠。", (), [("sleep", "昼寝", "2時間"), ("sleep", "夜間", "6時間")]),
])
def test_values_under_different_conditions_are_different_series(category, text, details, expected):
    found = _one(category, text, details)
    assert [(kind, row["conditions"][kind], row["value"]) for row, (kind, *_) in zip(found, expected, strict=True)] == expected
    assert len({row["series"] for row in found}) == 2


def test_side_unit_and_dose_basis_separate_the_series():
    def series(category, text, details):
        return {row["series"] for row in _one(category, text, details) if row["axis"] != "use"}

    right, left = (series("symptoms", f"本日、{side}の腰痛はNRS 3。", PAIN) for side in "右左")
    nrs, vas = (series("symptoms", f"本日、腰痛は{scale}。", PAIN) for scale in ("NRS 3", "VAS 3mm"))
    daily = series("medications", "本日、合成薬Aを1日3錠服用しました。", (*DRUG_A, ("actual_dose", "3錠")))
    single = series("medications", "本日、合成薬Aを1回3錠服用しました。", (*DRUG_A, ("actual_dose", "3錠")))
    assert right.isdisjoint(left) and nrs.isdisjoint(vas) and daily.isdisjoint(single)


@pytest.mark.parametrize("category,text", [
    ("nutrition", "本日、水分は1日1500mlまで。"), ("nutrition", "本日、朝食は全量摂取できず。"),
    ("symptoms", "本日、腰痛はNRS 6→3。"), ("adl", "本日、歩行は介助なし。")])
def test_a_limit_a_denied_amount_or_a_change_is_not_read_as_the_value(category, text):
    for row in _one(category, text, PAIN if category == "symptoms" else ()):
        assert row["value"] in (None, "あり")


@pytest.mark.parametrize("text,value", [
    ("本日11時までの飲水は400 mL。", "400 mL"), ("本日11:00までの飲水は400mL。", "400mL"), ("本日、水分は400 mLまで。", None)])
def test_the_end_of_a_span_is_not_a_limit_of_the_amount(text, value):
    row, = _one("nutrition", text)
    assert row["value"] == value and row["precision"] == "day"


def test_an_order_an_actual_use_and_a_nonuse_are_different_assertions():
    plan, = _one("medications", "明日8時に合成薬Aを服用予定です。", DRUG_A)
    used, = _one("medications", "本日8時、合成薬Aを服用しました。", DRUG_A)
    unused, = _one("medications", "本日8時、合成薬Aを服用していません。", DRUG_A)
    asked, = _one("medications", "合成薬Aを飲むよう伝えてください。", DRUG_A)
    assert [row["assertion"] for row in (plan, used, unused, asked)] == ["plan", "observed", "denied", "unconfirmed"]


def test_the_series_key_carries_no_word_of_the_record():
    row, = _one("medications", "本日8時、合成薬Aを服用しました。", DRUG_A)
    assert len(row["series"]) == 64 and "合成薬A" not in row["series"]
    assert row["names"] == ["合成薬A"]


@pytest.mark.parametrize("text,place", [
    ("手首の痛み", {"手首"}), ("腰背部痛", {"腰背部"}), ("肩甲骨の痛み", {"肩甲部"}), ("足の指", {"趾"}), ("みぞおち", {"心窩部"}), ("腰部", {"腰"}),
    ("手術後の痛み", set()), ("2回目の痛み", set()), ("点眼", set()), ("経口", set()), ("足りない", set()), ("関節痛", set()), ("鎮痛薬", set())])
def test_a_place_is_read_only_from_a_word_of_the_body(text, place):
    assert sites(text) == place


@pytest.mark.parametrize("category,text,clock", [
    ("symptoms", "本日8時に内服、その後安静時の腰痛はNRS 3。", None),
    ("symptoms", "本日8時、合成薬Aを服用し、その後安静時の腰痛はNRS 3。", None),
    ("symptoms", "本日8時に使用後の安静時の腰痛はNRS 3。", None),
    ("symptoms", "本日8時に入浴、その後安静時の腰痛はNRS 3。", None),
    ("symptoms", "本日8時に入浴、腰痛あり。", None),
    ("excretion", "本日8時に浣腸、排便1回。", None),
    ("nutrition", "本日8時に朝食は全量、昼食は半量。", None),
    ("symptoms", "本日8時に内服、10時に安静時の腰痛はNRS 3。", "10:00"),
    ("symptoms", "本日10時、安静時の腰痛はNRS 3のため内服。", "10:00"),
    ("symptoms", "本日10時に腰痛の訴え、安静時NRS 3。", "10:00"),
    ("nutrition", "本日10時、水分は300 mL。", "10:00"),
    ("nutrition", "本日10時に間食を摂取。", "10:00"),
    ("excretion", "本日10時に排便、量は200 mL。", "10:00"),
    ("medications", "本日8時に合成薬Aを内服しました。", "08:00")])
def test_the_time_of_another_event_is_not_when_the_value_was_observed(category, text, clock):
    row = _one(category, text, {"symptoms": PAIN, "medications": DRUG_A}.get(category, ()))[-1]
    assert row["at"] == (f"2026-10-15T{clock}:00+09:00" if clock else "2026-10-15") and ("clock" in row["missing"]) is (clock is None)
