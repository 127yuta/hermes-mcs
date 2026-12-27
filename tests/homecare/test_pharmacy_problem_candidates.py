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


def _bound_posts(w):
    reads = []

    def read(patient, pairs=None, *, full=False):
        reads.append(pairs)
        assert pairs is None or 0 < len(pairs) <= 25
        data = w._posts(patient, pairs, full=full)
        if len(data["posts"]) > 25:
            data.update(posts=data["posts"][:25], state="partial")
        return data

    w.reader.patient_posts = read
    return reads


def test_held_fact_survives_25_new_posts_without_widening_or_displacing_the_last_candidate(db):
    w = Candidates(db)
    reads = _bound_posts(w)
    other = observation(1, text="同じ投稿の別の観察")
    other["source"]["fact_id"] = "second"
    w.posts.append(other)
    target, sibling = w.query()["items"]
    w.choose(target, "hold")
    w.posts[:0] = [observation(i) for i in range(2, 27)]
    reads.clear()
    before = db.total_changes
    page = w.query()
    assert reads == [None, [(11, 1)]] and db.total_changes == before
    assert page["more"] and len(page["items"]) == 25
    held, = [r for r in page["items"] if r["held"]]
    assert held["key"] == target["key"] and sibling["key"] not in {r["key"] for r in page["items"]}
    tail = w.query(offset="25")
    assert not tail["more"] and [r["source"]["source_id"] for r in tail["items"]] == [26]
    assert w.query(key=held["key"])["source"]["source_id"] == 1
    assert not w.query(problem=w.create("別の課題"))["more"]
    w.choose(held, "adopt")
    assert w.timeline()[0]["situation"] == target["excerpt"]
    reads.clear()
    assert not w.query()["more"] and reads == [None]


def test_held_page_hides_unavailable_revised_and_expired_facts(db):
    w = Candidates(db)
    _bound_posts(w)
    w.posts[0]["text"] = "保留した合成原文"
    target, = w.query()["items"]
    w.choose(target, "hold")
    w.posts[:0] = [observation(i) for i in range(2, 27)]
    held = w.query()["items"][0]
    w.available = False
    assert not w.query()["items"]
    w.available = True
    for replacement in (observation(1, revision=3, text=target["excerpt"]), observation(1, text="別の観察")):
        replacement["source"]["fact_id"] = "new-observation"
        w.posts[-1] = replacement
        page = w.query()
        assert not page["more"] and not any(r["held"] for r in page["items"])
        assert target["excerpt"] not in str(page)
        with pytest.raises(ValueError, match="version_conflict"):
            w.query(key=held["key"])
        with pytest.raises(ValueError, match="version_conflict"):
            w.choose(held, "adopt")
    w.posts.pop()
    assert not w.query()["more"]


def test_more_than_one_page_of_held_posts_is_rechecked_in_bounded_groups(db):
    w = Candidates(db)
    reads = _bound_posts(w)
    for i in range(1, 27):
        if i > 1:
            w.posts.insert(0, observation(i))
        w.choose(next(r for r in w.query()["items"] if r["source"]["source_id"] == i), "hold")
    w.posts[:0] = [observation(i) for i in range(27, 52)]
    reads.clear()
    page = w.query()
    assert [len(batch) if batch else 0 for batch in reads] == [0, 25, 1]
    rest = w.query(offset=25)
    assert page["more"] and rest["more"]
    assert {r["source"]["source_id"] for r in page["items"] + rest["items"] if r["held"]} == set(range(1, 27))
    last = w.query(offset=50)
    assert not last["more"] and len(last["items"]) == 1
