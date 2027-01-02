"""1投稿に複数の時点・薬・対象者・同文があるときの、既存の状態行の動作を固定する（完全合成）。"""
import pytest

import patient_context_projection as context_projection
import patient_state_items as states

T0 = 1_792_000_000   # 2026-10-15 02:46 JST
DRUG_A, DRUG_B = (("drug_name", "合成薬A"),), (("drug_name", "合成薬B"),)
PAIN = (("symptom", "腰痛"),)


def _facts(body, *rows, mid=1, seconds=0):
    """One fact for each (id, category, text, details) in its order of appearance in one post."""
    found, start = [], 0
    for key, category, text, details in rows:
        start = body.index(text, start)
        fact = {"id": key, "project_id": 1, "message_id": mid, "content_hash": "0" * 64, "source": "chat",
                "category": category, "text": text, "quote": text, "evidence": text,
                "evidence_span": [start, start + len(text)], "subject": "unspecified", "reported_subject": None,
                "details": [{"key": name, "value": value} for name, value in details], "posted_at_ts": T0 + seconds}
        found.append(context_projection.with_temporal(fact, body))
        start += len(text)
    return found


def _states(facts, body):
    return [(row["fact_id"], row["subject"], row["state"], row["observed_day"])
            for row in states.project_items(facts, bodies={1: body})["rows"]]


def test_two_times_in_one_post_are_two_rows_of_the_same_day():
    first, second = "本日8時、合成薬Aを1錠服用しました。", "本日12時、合成薬Aを1錠服用しました。"
    facts = _facts(first + second, ("eight", "medications", first, DRUG_A), ("noon", "medications", second, DRUG_A))
    assert _states(facts, first + second) == [("eight", "patient", "latest", "2026-10-15"),
                                              ("noon", "patient", "latest", "2026-10-15")]


def test_a_denial_of_one_drug_does_not_change_the_other_drug_of_the_post():
    used, unused = "本日、合成薬Aを1錠服用しました。", "本日、合成薬Bは服用していません。"
    facts = _facts(used + unused, ("a", "medications", used, DRUG_A), ("b", "medications", unused, DRUG_B))
    assert _states(facts, used + unused) == [("a", "patient", "latest", "2026-10-15"),
                                             ("b", "patient", "latest", "2026-10-15")]


def test_another_persons_symptom_never_becomes_the_patients_state():
    own, other = "本日、本人は腰痛なし。", "本日、長女は腰痛あり。"
    facts = _facts(own + other, ("own", "symptoms", own, PAIN), ("other", "symptoms", other, PAIN))
    rows = {row["fact_id"]: row for row in states.project_items(facts, bodies={1: own + other})["rows"]}
    assert (rows["own"]["subject"], rows["own"]["state"]) == ("patient", "latest")
    assert rows["other"]["subject"] != "patient"


def test_the_same_sentence_twice_in_one_post_is_shown_once():
    text = "本日、合成薬Aを1錠服用しました。"
    body = text + "\n" + text
    facts = _facts(body, ("first", "medications", text, DRUG_A), ("second", "medications", text, DRUG_A))
    assert _states(facts, body) == [("first", "patient", "latest", "2026-10-15")]


@pytest.mark.parametrize("days,expected", [(0, {"conflicting"}), (1, {"history", "latest"})])
def test_different_scores_conflict_within_a_day_and_replace_across_days(days, expected):
    old, new = "本日7時30分、安静時の腰痛はNRS 6。", "本日10時30分、安静時の腰痛はNRS 3。"
    facts = [*_facts(old, ("old", "symptoms", old, (*PAIN, ("value", "6")))),
             *_facts(new, ("new", "symptoms", new, (*PAIN, ("value", "3"))), mid=2, seconds=days * 86400 + 60)]
    assert {row["state"] for row in states.project_items(facts)["rows"]} == expected
