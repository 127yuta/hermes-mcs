"""#928 S3。同じ範囲と時点だけを比較し、話者や投稿順で一方を採用しない。"""
import pytest

import pharmacy_state_comparisons as comparison
from state_review_testkit import World, conditions, observation


def _checked(mid, value, **kw):
    return dict(observation(mid), key=str(mid), needs_review=False,
                confirmation=dict(conditions("2026-01-03T08:00", value, **kw), method="direct"))


@pytest.mark.parametrize("change,expected", [
    ({"place": "施設"}, "other_scope"), ({"target": "合成薬A 20mg"}, "other_scope"),
    ({"scene": "lunch"}, "other_scope"), ({"unit": "錠"}, "other_scope"),
    ({"observed_at": "2026-01-04T08:00"}, "other_time"), ({"observed_at": "2026-01-03T09:00"}, "other_time"),
    ({"observed_at": ""}, "unknown"), ({"place": "不明"}, "unknown"),
    ({"value": "未観察"}, "unknown"), ({"value": "なし"}, "conflict"),
])
def test_pair_direction_is_irrelevant(change, expected):
    first = _checked(1, "あり", target="合成薬A 10mg")
    second = _checked(2, "なし", target="合成薬A 10mg")
    second["confirmation"].update(change)
    if change.get("observed_at") == "":
        second["observed_day"] = None
    assert comparison.classify(first, second) == comparison.classify(second, first) == expected


def test_same_day_disagreement_survives_later_observations_and_quotes():
    a, b, c = (_checked(i, v) for i, v in enumerate(("8", "3", "6"), 1))
    b["confirmation"].update(method="family", informant="家族")
    c["confirmation"]["observed_at"] = "2026-01-04T08:00"
    quote = dict(a, key="4", source_kind="quoted")
    pairs = comparison.comparisons([a, b, c, quote])
    assert pairs == comparison.comparisons([quote, c, b, a])
    assert {pair["relation"] for pair in pairs} >= {"conflict", "other_time", "quoted"}
    assert pairs[0]["rows"] == ["1", "2"]


def test_both_citations_are_revalidated_on_open(db):
    world = World(db)
    world.posts += [observation(2, text="合成の朝食は8割")]
    world.confirm(1, "2026-01-03T08:00", "3", "family", informant="家族")
    world.confirm(2, "2026-01-03T08:00", "8")
    pair, = world.read()["pairs"]
    assert pair["relation"] == "conflict"
    assert {world.read(detail=key)["original"]["body_text"] for key in pair["rows"]} == {r["text"] for r in world.posts}
    world.posts.pop()
    assert not world.read()["pairs"]
