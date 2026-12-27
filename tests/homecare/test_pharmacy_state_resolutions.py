"""#928 S4。両方の根拠とその版にだけ整理を適用し、現認の範囲を広げない。"""
import pytest

from homecare_store import Conflict
import homecare_testkit as kit
from state_review_testkit import World, home_case, home_save, observation


def test_evening_slot_is_independent_and_edit_reopens_only_its_pair(db):
    world = World(db)
    values = home_case(world)
    home_save(world, values)
    home_save(world, values, timing="evening", source="family")
    first, = world.read()["pairs"]
    assert first["relation"] == "other_scope"
    world.write(first, "resolve", "different_scope", {}, "家族は夕、現認は朝")
    actor = world.actor
    world.actor = kit.staff(db, actor, "交代職員", ("pharmacy.pharmacist",))["staff_id"]
    with pytest.raises(Conflict):
        world.write(first, "resolve", "unresolved", {}, "同時の保存")
    world.actor = actor
    evening = home_save(world, values, timing="evening", result="empty")
    data = world.read()
    old = next(row for row in data["pairs"] if row["key"] == first["key"])
    assert old["resolution"]["decision"] == "different_scope" and old["resolution"]["actor"] == actor and not old["pending"]
    conflict, = [p for p in data["pairs"] if p["pending"]]
    assert conflict["relation"] == "conflict"
    for key in conflict["rows"]:
        assert "夕" in world.read(detail=key)["original"]["body_text"]
    world.write(conflict, "resolve", "corrected", {}, "合成で再確認")
    changed = home_save(world, values, previous=evening, timing="evening", result="set")
    reopened, = [p for p in world.read()["pairs"] if p["pending"]]
    assert reopened["key"] != conflict["key"] and "resolution" not in reopened
    assert "再確認" in reopened["reason"]
    home_save(world, values, previous=changed, cancel=True)
    assert all(p["key"] not in (conflict["key"], reopened["key"]) for p in world.read()["pairs"])
    assert sum(bool(r.get("counterpart_cancelled")) for r in world.read()["items"]) == 1
    assert not db.execute("SELECT 1 FROM visit_carryovers").fetchone()


def test_confirmation_version_and_source_access_are_rechecked(db):
    w = World(db)
    w.posts.append(observation(2, text="合成の朝食8割"))
    for mid in (1, 2):
        w.confirm(mid, "2026-01-03T08:00", "3" if mid == 1 else "8")
    pair, = w.read()["pairs"]
    w.write(pair, "resolve", "unresolved", {}, "両者に確認中")
    current, = w.read()["pairs"]
    assert current["pending"] and current["version"] == 2
    w.write(current, "resolve", "different_time", {}, "時刻を照合")
    assert not w.read()["pairs"][0]["pending"]
    w.confirm(1, "2026-01-03T08:00", "8")
    revised, = w.read()["pairs"]
    assert revised["pending"] and revised["key"] != pair["key"]
    with pytest.raises(Conflict):
        w.write(current, "resolve", "corrected", {}, "古い画面")
    visible = w.read()
    key = next(row["key"] for row in visible["items"] if row["source"]["message_id"] == 1)
    assert w.read(detail=key)["view_key"] == visible["view_key"]
    w.posts.pop()
    assert w.read(detail=key)["view_key"] != visible["view_key"]
    assert not w.read()["pairs"]
    assert all(event["kind"] != "resolve" for event in w.read(history="nutrition")["history"])
