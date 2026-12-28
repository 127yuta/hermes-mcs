"""#1591 F4。生活の例外は発生元と対象を限定し、一括の確認や予定の自動実施はしない。"""
import pytest

import homecare_store
import homecare_testkit
import homecare_visits
from state_review_testkit import World, life_change, observation


def _world(db):
    world = World(db)
    world.posts = [observation(1, text="合成の通所先へ薬を持参", item="medication"), observation(2)]
    world.confirm(1, "2026-01-03", "持参", scene="daycare", role="carry", target="合成薬A", scale="", unit="", denominator="")
    world.confirm(2, "2026-01-03", "3")
    return world


@pytest.mark.parametrize("cancel_first", [False, True])
def test_different_roles_and_reasons_are_independent(db, cancel_first):
    world = _world(db)
    change = life_change(world, "change")
    closure = life_change(world, "closed")
    data = world.read()
    assert len(data["reviews"]) == 2 and {row["item"] for row in data["reviews"]} == {"medication"}
    assert all(not row.get("recheck") for row in data["items"] if row["item"] == "nutrition")
    selected = next(row for row in data["reviews"] if row["premise"]["exception_id"] == change["exception_id"])
    if cancel_first:
        life_change(world, "closed", status="cancelled", existing=closure)
        assert world.read()["reviews"] == [selected]
    world.actor = homecare_testkit.staff(db, world.actor, "合成の交代職員", ("pharmacy.pharmacist",))["staff_id"]
    world.write(selected, "review", "rechecked", {}, "合成の分担を確認")
    assert world.read(history="medication")["history"][0]["actor"] == world.actor
    if not cancel_first:
        remaining, = world.read()["reviews"]
        assert remaining["premise"]["exception_id"] == closure["exception_id"]
        assert next(r for r in world.read()["items"] if r["item"] == "medication")["recheck"]
        life_change(world, "closed", status="cancelled", existing=closure)
    assert not world.read()["reviews"]
    with pytest.raises(homecare_store.Conflict):
        world.write(selected, "review", "rechecked", {}, "再送")
    world.posts[0] = observation(1, text="訂正後の合成薬", revision=2, item="medication")
    current = next(row for row in world.read()["items"] if row["item"] == "medication")
    assert current["needs_review"] and not current["confirmation"]
    assert not world.read(history="medication")["history"]


def test_planned_even_when_overdue_is_not_an_observed_event(db, monkeypatch):
    world = _world(db)
    planned = life_change(world, "closed", status="planned")
    for today, expected in (("2026-01-03", "future"), ("2026-01-04", "planned"), ("2026-01-05", "planned")):
        monkeypatch.setattr(homecare_visits, "site_today", lambda: today)
        data = world.read()
        check, = data["reviews"]
        assert check["status"] == expected
        assert any(row.get("recheck") for row in data["items"]) == (expected != "future")
        with pytest.raises(homecare_store.Conflict):
            world.write(check, "review", "rechecked", {}, "実施の推定は不可")
    life_change(world, "closed", existing=planned, status="cancelled")
    assert not world.read()["reviews"]


def test_recheck_never_uses_another_drug_from_the_same_post_or_page(db):
    from state_review_testkit import conditions

    world = World(db)
    world.posts = [observation(1, text="合成薬" + drug, item="medication") for drug in ("A", "B")]
    for source, label in zip(world.posts, ("a", "b"), strict=True):
        source["source"]["fact_id"] = label
    first = next(r for r in world.read()["items"] if r["source"]["fact_id"] == "a")
    world.write(first, "confirm", "direct", conditions(first["observed_day"], "持参", target="合成薬A",
                                                      role="carry", scene="daycare"))
    life_change(world, "closed")
    for edition in (1, 2):
        if edition == 2:
            for post in world.posts:
                post["source"].update(revision=edition, source_version="合成の改版")
            world.posts.reverse()
        data = world.read()
        a, b = sorted(data["items"], key=lambda r: r["text"])
        assert a["needs_review"] is (edition == 2)
        assert not b["needs_review"] and not b.get("recheck") and b["confirmation"] is None
        check, = data["reviews"]
        assert check["rows"] == [a["key"]]
        assert check["status"] == ("due" if edition == 1 else "stale")


@pytest.mark.parametrize("end,expected", [("00:00", False), ("07:00", True), ("06:00", False)])
def test_overnight_absence_overlaps_next_day_until_exclusive_end(db, end, expected):
    world = _world(db)
    world.confirm(1, "2026-01-03T06:00", "持参", scene="daycare", role="carry", target="合成薬A",
                  starts_on="2026-01-03", ends_on="2026-01-03")
    life_change(world, "absent", day="2026-01-02", starts_at="2026-01-02T21:00", ends_at="2026-01-03T" + end)
    assert [r["item"] for r in world.read()["reviews"]] == (["medication"] if expected else [])
