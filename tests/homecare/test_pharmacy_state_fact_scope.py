"""#1591。確認した薬と同じ投稿にある別の薬を、訂正後も区別する。"""
from types import SimpleNamespace
from unittest import TestCase

import pytest

import homecare_api
import homecare_links
import homecare_testkit as kit
import homecare_visits
import pharmacy_onsite_sources as onsite
from state_review_testkit import REGISTRY, World, conditions, home_case, home_save, life_change, observation


def _drug(name, revision=1):
    row = observation(1, text="合成薬" + name, item="medication", revision=revision)
    row["source"]["fact_id"] = name
    return row


def _confirmed(db, names):
    world = World(db)
    world.posts = [_drug(name) for name in names]
    a = next(row for row in world.read()["items"] if row["source"]["fact_id"] == "A")
    world.write(a, "confirm", "direct", conditions("2026-01-03", "持参", target="合成薬A", role="carry",
                                                 scene="daycare", scale="", unit="", denominator=""))
    life_change(world, "closed")
    assert len(world.read()["reviews"]) == 1
    assert "single_fact" not in str(world.read(history="medication"))
    return world


def test_the_only_confirmation_is_not_the_only_drug_in_a_post(db):
    world = _confirmed(db, "AB")
    world.posts = [_drug("B", 2)]
    for data in (world.read(), world.read(archive="1")):
        row, = data["items"]
        assert not row["confirmation"] and not row["needs_review"] and not data["reviews"]
        assert "合成薬A" not in str(data)
    world.posts = [_drug("A", 3)]
    assert world.read()["reviews"][0]["status"] == "stale"


def test_a_single_revised_fact_retains_the_reason_only(db):
    world = _confirmed(db, "A")
    world.posts = [_drug("訂正", 2)]
    data = world.read()
    row, = data["items"]
    assert not row["confirmation"] and row["needs_review"]
    assert data["reviews"][0]["rows"] == [row["key"]]
    assert "合成薬A" not in str(data)


def _resolve_drug_pair(db, names, *, physical=False):
    world = World(db)
    world.posts = [_drug(name) for name in names]
    if physical:
        home_save(world, home_case(world))
    else:
        world.posts.append(observation(2, text="別の資料の合成薬A", item="medication"))
    for row in world.read()["items"]:
        if "witness" in row or row["source"]["fact_id"] == "B":
            continue
        value = "あり" if row["source"]["fact_id"] == "A" else "なし"
        world.write(row, "confirm", "direct", conditions("2026-01-03T08:00", value, target="合成薬A",
                                                         scale="", unit="", denominator=""))
    data = world.read()
    keys = {r["key"] for r in data["items"] if r["source"]["fact_id"] != "B"}
    pair, = [p for p in data["pairs"] if set(p["rows"]) == keys]
    if not physical:
        assert pair["pending"] and pair["relation"] == "conflict"
    world.write(pair, "resolve", "corrected", {}, "合成の整理")
    history = world.read(history="medication")["history"]
    assert any(e["kind"] == "resolve" for e in history) and "single_rows" not in str(history)
    return world


@pytest.mark.parametrize("physical", [False, True])
def test_resolution_does_not_reopen_on_an_unrelated_surviving_drug(db, physical):
    world = _resolve_drug_pair(db, "AB", physical=physical)
    other = world.posts[2:]
    world.posts = [_drug("B", 2), *other]
    for result in (world.read(), world.read(archive="1")):
        assert not any(p["pending"] for p in result["pairs"])
        remaining, = [r for r in result["items"] if r.get("counterpart_missing")]
        assert remaining["source"]["kind"] == ("observation" if physical else "post")
        assert remaining["source"]["fact_id"] != "B" and "合成の整理" not in str(result)
    world.state = "partial"
    assert not any(r.get("counterpart_missing") for r in world.read()["items"])
    world.state = "ok"
    world.posts = [_drug("A", 3), *other]
    revised = world.read()
    reopened, = [p for p in revised["pairs"] if p["pending"]]
    assert "再確認" in reopened["reason"] and "resolution" not in reopened
    assert not any(r.get("counterpart_missing") for r in revised["items"])


def test_resolution_tracks_a_changed_fact_only_when_both_editions_are_unambiguous(db):
    world = _resolve_drug_pair(db, "A")
    world.posts[0] = _drug("訂正", 2)
    revised, = world.read()["pairs"]
    assert revised["pending"] and "再確認" in revised["reason"] and "resolution" not in revised
    world.posts.append(_drug("B", 2))
    assert not any(p["pending"] for p in world.read()["pairs"])


def _reopened_a(world):
    data = world.read()
    assert not any(r.get("counterpart_missing") for r in data["items"])
    a, b = (next(r for r in data["items"] if r["source"]["fact_id"] == name) for name in "AB")
    assert a["needs_review"] and not a["confirmation"]
    assert not b["needs_review"] and not b["confirmation"]
    pair, = [p for p in data["pairs"] if p["pending"]]
    assert a["key"] in pair["rows"] and b["key"] not in pair["rows"]
    assert "再確認" in pair["reason"] and "resolution" not in pair
    return a


def _confirm_again(world, row):
    world.write(row, "confirm", "direct", conditions("2026-01-03T08:00", "あり", target="合成薬A",
                                                     scale="", unit="", denominator=""))


@pytest.mark.parametrize("names", ["AB", "BA"])
@pytest.mark.parametrize("physical", [False, True])
def test_newer_resolution_cannot_turn_a_sibling_into_the_old_counterpart(db, names, physical):
    world = _resolve_drug_pair(db, "A", physical=physical)
    visit = homecare_visits.create(db, REGISTRY, dict(patient_id=world.patient, staff_id=world.actor,
                                   kind="pharmacy.home_visit", visit_date="2026-12-24"), actor=world.actor)
    ctx = SimpleNamespace(allowed=world.allowed, care_events=world.reader)
    other = world.posts[1:]
    world.posts = [_drug(name, 2) for name in names] + other
    _confirm_again(world, _reopened_a(world))
    pair, = [p for p in world.read()["pairs"] if p["pending"]]
    world.write(pair, "resolve", "corrected", {}, "合成の再整理")
    assert not any(p["pending"] for p in world.read()["pairs"])

    world.posts = [_drug("B", 3), *other]
    before = db.total_changes
    for data in (world.read(), world.read(archive="1")):
        assert not any(p["pending"] for p in data["pairs"])
        remaining, = [r for r in data["items"] if r.get("counterpart_missing")]
        assert remaining["source"]["fact_id"] != "B" and "合成の再整理" not in str(data)
    questions, missing, support = onsite.material(db, world.patient, visit, ctx)
    assert not missing and not support["conflicts"]
    assert not any(q.get("support_kind") == "conflicts" for q in questions.values())

    world.posts = [_drug(name, 4) for name in reversed(names)] + other
    _reopened_a(world)
    questions, missing, support = onsite.material(db, world.patient, visit, ctx)
    assert not missing and len(support["conflicts"]) == 1
    assert sum(q.get("support_kind") == "conflicts" for q in questions.values()) == 1
    assert db.total_changes == before
    world.allowed.clear()
    with TestCase().assertRaisesRegex(ValueError, "project_not_allowed"):
        world.read()


def test_confirmation_alone_blocks_fallback_across_a_multi_fact_edition(db):
    world = _resolve_drug_pair(db, "A")
    other = world.posts[1]
    world.posts = [_drug("A", 2), _drug("B", 2), other]
    _confirm_again(world, _reopened_a(world))
    world.posts = [_drug("B", 3), other]
    assert not any(p["pending"] for p in world.read()["pairs"])


def test_resolution_alone_blocks_inheriting_a_confirmation_but_not_an_explicit_new_check(db):
    world = _resolve_drug_pair(db, "A")
    other = world.posts[1]

    def same_name(revision):
        return dict(_drug("B", revision), text="合成薬A", profession="介護職")

    world.posts = [_drug("A", 2), same_name(2), other]
    pair, = [p for p in world.read()["pairs"] if p["pending"]]
    world.write(pair, "resolve", "unresolved", {}, "合成の未解決")
    unresolved, = [p for p in world.read()["pairs"] if p["pending"]]
    assert unresolved["resolution"]["decision"] == "unresolved"
    world.posts = [same_name(3), other]

    def current():
        data = world.read()
        assert not any(p["pending"] for p in data["pairs"])
        assert "合成の未解決" not in str(data)
        return next(r for r in data["items"] if r["source"]["fact_id"] == "B")

    b = current()
    assert not b["needs_review"] and not b["confirmation"]
    world.write(b, "confirm", "direct", conditions("2026-01-03T08:00", "あり", target="合成薬A", scene="dinner",
                                                   scale="", unit="", denominator=""))
    assert current()["confirmation"]["scene"] == "dinner"
    world.posts[0] = same_name(4)
    b = current()
    assert b["needs_review"] and not b["confirmation"]


def test_relinked_room_and_a_different_signed_in_actor_cannot_recover_a_prior_resolution(db):
    world = _resolve_drug_pair(db, "A")
    world.posts[:1] = [_drug("A", 2), _drug("B", 2)]
    _reopened_a(world)
    actor = kit.staff(db, world.actor, name="合成の別担当", codes=("pharmacy.pharmacist",))["staff_id"]
    with TestCase().assertRaisesRegex(ValueError, "actor_required"):
        homecare_api.read(db, "pharmacy/state-review", {"patient": world.patient, "actor": world.actor},
                          registry=REGISTRY, allowed=world.allowed, care_events=world.reader,
                          actor_context={"auth_method": "session", "staff_id": actor})
    homecare_links.unlink(db, world.patient, 11, actor=world.actor)
    world.patient = kit.patient(db, world.actor)["patient_id"]
    homecare_links.link(db, world.patient, 11, actor=actor)
    data = world.read()
    assert not any(p["pending"] or "resolution" in p for p in data["pairs"])
    assert not any(r["needs_review"] or r["confirmation"] or r.get("counterpart_missing") for r in data["items"])
    assert not world.read(history="medication")["history"]
