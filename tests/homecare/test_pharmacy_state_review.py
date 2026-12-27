"""#1591 F3。取得・解析・再掲載・閲覧は、対象を指定して確認した事実を変えない。"""
import sqlite3

import pytest

import homecare_links
import homecare_records
import homecare_store
from state_review_testkit import World, conditions, observation


def test_confirmation_is_explicit_and_applies_only_to_its_occurrence(db):
    world = World(db)
    world.posts += [observation(2, None, "先月の記録を再掲", source_kind="quoted")]
    before = db.total_changes
    latest, earlier = world.read()["items"]
    assert latest["confirmation"] is earlier["confirmation"] is None
    assert earlier["observed_day"] is None and earlier["observed_text"] == "先月"
    assert world.read(detail=latest["key"])["original"]["body_text"] == latest["text"]
    assert db.total_changes == before
    values = conditions("2026-01-03T07:30", "3")
    result = world.write(latest, "confirm", "family", values)
    world.fresh["generated"] += 6000
    world.posts[0]["acquired_at"] += 3600
    before = db.total_changes
    latest_again, earlier = world.read()["items"]
    checked = latest_again["confirmation"]
    assert (checked["at"], checked["actor"], checked["method"]) == (result["created_at"], world.actor, "family")
    assert checked["observed_at"] == values["observed_at"] and earlier["confirmation"] is None
    assert db.total_changes == before
    with pytest.raises(homecare_store.Conflict):
        world.write(latest, "confirm", "family", values)
    world.posts[0] = observation(1, revision=2)
    changed = world.read()["items"][0]
    assert changed["confirmation"] is None and changed["needs_review"]
    assert not world.read(history="nutrition")["history"]
    with pytest.raises(homecare_store.Conflict):
        world.read(detail=latest["key"])
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.state.confirm'").fetchone()[0] == 1


def test_missing_ranges_and_stale_actor_do_not_create_confirmations(db):
    world = World(db)
    row, = world.read()["items"]
    for values in ({}, conditions("2026-01-03", "0", place=""), conditions("2026-01-04", "3"),
                   conditions("2026-01-03", "3", starts_on="2026-01-01")):
        with pytest.raises(homecare_records.InvalidFields):
            world.write(row, "confirm", "self", values)
    with pytest.raises(ValueError, match="actor_required"):
        world.write(row, "confirm", "self", conditions("2026-01-03", "3"), actor=world.actor + 1)
    world.confirm(1, "2026-01-03", "0")
    homecare_links.unlink(db, world.patient, 11, actor=world.actor)
    homecare_links.link(db, world.patient, 11, actor=world.actor)
    assert world.read()["items"][0]["confirmation"] is None
    world.available = False
    lost = world.read()
    assert lost["status"] == "unavailable" and not lost["items"] and "合成の朝食" not in str(lost)
    world.allowed = {12}
    with pytest.raises(ValueError, match="project_not_allowed"):
        world.read()
    for sql in ("UPDATE pharmacy_state_reviews SET actor=actor", "DELETE FROM pharmacy_state_reviews"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(sql)


def test_assignment_must_still_cover_each_page_and_each_write(db):
    import homecare_api
    import homecare_team
    from state_review_testkit import REGISTRY

    world = World(db)
    mine = dict(scope="mine", actor=world.actor)
    assignment = homecare_team.assign(db, REGISTRY, world.patient, world.actor, "pharmacy.primary_pharmacist",
                                      expected_assignments=[], actor=world.actor)
    row, = world.read(**mine)["items"]
    values = conditions(row["observed_day"], "3")
    world.write(row, "confirm", "self", values, scope="mine")
    current, = world.read(**mine)["items"]
    assert world.read(**mine, detail=current["key"])["original"]
    assert world.read(**mine, history=current["item"])["history"]
    with pytest.raises(ValueError, match="actor_required"):
        homecare_api.read(db, "pharmacy/state-review", dict(patient=world.patient, **mine), registry=REGISTRY,
                          actor_context=dict(auth_method="session", staff_id=world.actor + 1), care_events=world.reader)
    homecare_team.end(db, REGISTRY, assignment, actor=world.actor)
    before = db.total_changes
    for query in ({}, {"detail": current["key"]}, {"history": current["item"]}, {"archive": "1"}):
        with pytest.raises(ValueError, match="bad_scope"):
            world.read(**mine, **query)
    for kind in ("confirm", "review", "resolve", "baseline"):
        with pytest.raises(ValueError, match="bad_scope"):
            world.write(current, kind, "self", values, "合成の理由", scope="mine")
    assert db.total_changes == before
    assert world.read(scope="all")["items"][0]["confirmation"]["method"] == "self"
