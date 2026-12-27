"""課題・出所・版・対象を固定し、保留や別件からの自動関連付けを防ぐ。"""
from copy import deepcopy

import pytest

import homecare_testkit as kit
from problem_candidate_testkit import Candidates
from state_review_testkit import observation


def test_separate_scope_and_race(db):
    w = Candidates(db)
    fact = deepcopy(w.posts[0])
    fact["source"]["fact_id"] = "another-portion"
    fact["text"] = "合成の昼食は8割"
    w.posts += [fact, deepcopy(fact)]
    one, two = w.query()["items"]
    assert one["key"] != two["key"]
    w.choose(one, "hold")
    with pytest.raises(ValueError, match="version_conflict"):
        w.choose(one, "adopt", actor=kit.staff(db, w.actor, codes=("pharmacy.pharmacist",))["staff_id"])
    held = next(x for x in w.query()["items"] if x["held"])
    w.choose(held, "separate")
    assert [x["key"] for x in w.query()["items"]] == [two["key"]]
    assert not db.execute("SELECT 1 FROM pharmacy_problem_links").fetchone()
    linked = w.choose(two, "adopt")
    entry, = w.timeline()
    assert entry["situation"] == two["excerpt"] and one["excerpt"] not in entry["situation"]
    assert not w.query()["items"]
    other = w.create("合成の別課題")
    assert len(w.query(problem=other)["items"]) == 2
    w.choose(w.query(problem=other)["items"][0], "adopt", problem=other)
    assert db.execute("SELECT count(*) FROM pharmacy_problem_links").fetchone()[0] == 2
    w.save("problem.unlink", patient_id=w.patient, id=w.problem["problem_id"], expected_version=w.problem["version"],
           link_id=linked["link_id"], expected_link_version=1)
    w.problem["version"] += 1
    assert len(w.query()["items"]) == 1


def test_same_words_on_different_days_and_new_edition(db):
    w = Candidates(db)
    w.posts.append(observation(2, day="2026-01-04"))
    first, second = w.query()["items"]
    w.choose(first, "separate")
    assert [r["key"] for r in w.query()["items"]] == [second["key"]]
    w.posts[0] = observation(1, revision=2)
    assert len(w.query()["items"]) == 2
    w.available = False
    assert not w.query()["items"]
    with pytest.raises(ValueError, match="version_conflict"):
        w.choose(second, "adopt")
    w.save("problem.close", id=w.problem["problem_id"], patient_id=w.patient, expected_version=1, reason="合成の終了")
    w.problem["version"] += 1
    with pytest.raises(ValueError, match="bad_transition"):
        w.choose(second, "adopt")


def test_conflicting_observations_are_shown_without_deciding_them(db):
    w = Candidates(db)
    w.posts.append(observation(2, text="合成の朝食は8割"))
    w.confirm(1, "2026-01-03T08:00", "3")
    w.confirm(2, "2026-01-03T08:00", "8", method="family")
    before = db.total_changes
    rows = w.query()["items"]
    assert len(rows) == 2 and all(any("未整理" in r for r in row["reasons"]) for row in rows)
    assert db.total_changes == before

def test_older_post_keeps_its_specific_fact_even_when_the_observation_list_is_limited(db):
    w = Candidates(db)
    w.posts.extend(observation(i, day="2026-01-04") for i in range(2, 23))
    row = next(r for r in w.query()["items"] if r["source"]["source_id"] == 1)
    assert row["fact_key"]
    w.choose(row, "adopt")
    assert w.timeline()[0]["situation"] == row["excerpt"]
    w.posts[0] = observation(1, revision=2)
    entry, = w.timeline()
    assert entry["stale"] and "situation" not in entry
