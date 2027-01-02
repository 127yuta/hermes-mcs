"""患者のいま: 直近の有効値・前回値・要確認・予定の採用規則（完全合成）。"""
import pytest

from local_chat_vocabulary import STATE_ITEMS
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


def _pain(mid, text, score, *, day=0, hours=8):
    return _at(_fact(mid, "symptoms", text, day=day, details=(*PAIN, ("value", score))), hours * HOUR)


def _now(*facts, lost=(), bodies=None, fresh=None, **options):
    bodies = bodies or {fact["message_id"]: fact["evidence"] for fact in facts}
    assessed = states.assess(list(facts), bodies=bodies, invalidated=lost)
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


def test_a_settled_conflict_of_the_projection_is_not_lifted_by_different_times():
    now = _now(_pain(1, "本日7時30分、安静時の腰痛はNRS 6。", "6"), _pain(2, "本日10時30分、安静時の腰痛はNRS 3。", "3", hours=9))
    assert now["rows"] == [] and _reasons(now) == [("conflicting", ["fact-1", "fact-2"])]


@pytest.mark.parametrize("text", ["合成薬Aは飲んでいませんか？", "合成薬Aを飲むよう伝えてください。", "合成薬Aを飲みたい。"])
@pytest.mark.parametrize("day", [0, 1])
def test_a_question_a_request_or_a_wish_never_changes_the_recorded_use(text, day):
    used = _at(_fact(1, "medications", "本日8時、合成薬Aを服用しました。", details=DRUG), 9 * HOUR)
    row, = _now(used, _at(_fact(2, "medications", text, day=day, details=DRUG), 10 * HOUR))["rows"]
    kept = row["current"] if day == 0 else row["previous"]   # the next day's state is open, the past use is not
    assert (kept["text"], kept["observed_at"], kept["refs"]) == ("使用あり", "2026-10-15T08:00:00+09:00", ["fact-1"])
    assert day == 0 or row["current"] is None and row["comparison"] == "no_current"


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
