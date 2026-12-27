"""#1591・#1592。比較の順序、療養期間、訂正後の見直しと閲覧範囲を患者別APIで照合する。"""
import json

import pytest

import homecare_links
import homecare_store
import homecare_testkit
from mcs_util import payload_hash
import pharmacy_api
from state_review_testkit import REGISTRY, World, life_change, observation


def _reported(world):
    group, = world.read()["baselines"]
    world.write(group, "baseline", "reported", dict(starts_on="2026-01-01", ends_on="",
                observations=[dict(key=group["candidates"][0], version=2)]), "合成の普段")


def _medication(db):
    world = World(db)
    world.posts = [observation(1, item="medication", text="合成の持参")]
    world.confirm(1, "2026-01-03", "持参", method="self", scene="daycare", role="carry",
                  target="合成薬", scale="", unit="", denominator="")
    return world


def test_a_day_only_report_cannot_be_sorted_before_the_clock_time_on_that_day(db):
    world = World(db)
    world.posts = [observation(1, "2026-01-01"), observation(2), observation(3)]
    world.confirm(1, "2026-01-01", "8", "self")
    world.confirm(2, "2026-01-03", "3", "self")
    world.confirm(3, "2026-01-03T08:00", "8", "self")
    _reported(world)
    for _ in range(2):
        change, = world.read()["changes"]
        assert change["comparison"] == "unconfirmed" and change["current"] is change["delta"] is None
        assert "順番" in change["reason"]
        world.posts.reverse()
    world.confirm(2, "2026-01-03T07:00", "3", "self")
    assert world.read()["changes"][0]["comparison"] == "same"
    world.confirm(2, "2026-01-03T09:00", "3", "self")
    assert world.read()["changes"][0]["delta"] == "-5割"


def _schedule(world, previous=None, **values):
    return pharmacy_api.write(world.db, "discharge.save", {
        "values": dict(patient_id=world.patient, hospital="合成病院", **values),
        "root": previous and previous["root_id"], "expected_version": previous["version"] if previous else 0},
        actor=world.actor, registry=REGISTRY, allowed=world.allowed)["record"]


@pytest.mark.parametrize(("field", "kind"), [("discharged_on", "discharge"), ("readmitted_on", "readmission")])
def test_only_actual_dates_in_the_latest_header_end_the_period_and_require_review(db, field, kind):
    world = _medication(db)
    _reported(world)
    planned = _schedule(world, planned_on="2026-01-04")
    assert not world.read()["reviews"] and world.read()["baselines"][0]["active"]
    actual = _schedule(world, planned, **{field: "2026-01-04"})
    result = world.read()
    check, = result["reviews"]
    assert check["premise"] == dict(transition_id=actual["root_id"], version=2, kind=kind, day="2026-01-04")
    assert not result["baselines"][0]["active"]
    world.write(check, "review", "rechecked", {}, "合成の状況を確認")
    result = world.read()
    assert not result["reviews"] and not result["baselines"][0]["active"]
    assert ("退院" if kind == "discharge" else "再入院") in result["baselines"][0]["reason"]
    _schedule(world, actual, cancelled_on="2026-01-04")
    assert not world.read()["reviews"] and world.read()["baselines"][0]["active"]
    with pytest.raises(homecare_store.Conflict):
        world.write(check, "review", "rechecked", {}, "旧版の再送")


def test_revised_quote_keeps_both_open_reasons_but_no_old_confirmation(db):
    world = _medication(db)
    change = life_change(world, "change")
    closed = life_change(world, "closed")
    before = world.read()["reviews"]
    assert len(before) == 2
    world.posts = [observation(1, text="合成の訂正後", item="medication", revision=2)]
    after = world.read()
    item, = after["items"]
    assert item["confirmation"] is None and item["needs_review"] and item["recheck"]
    assert {r["premise"]["kind"] for r in after["reviews"]} == {"change", "closed"}
    assert all(r["status"] == "stale" and r["rows"] == [item["key"]] for r in after["reviews"])
    assert "合成薬" not in json.dumps(after, ensure_ascii=False)
    for check in [*before, *after["reviews"]]:
        with pytest.raises(homecare_store.Conflict):
            world.write(check, "review", "rechecked", {}, "元記録は未確認")
    life_change(world, "closed", existing=closed, status="cancelled")
    remaining, = world.read()["reviews"]
    assert remaining["premise"]["exception_id"] == change["exception_id"]
    world.confirm(1, "2026-01-03", "持参", scene="daycare", role="carry", target="合成薬")
    current, = world.read()["reviews"]
    assert current["status"] == "due" and current["key"] != remaining["key"]
    world.write(current, "review", "rechecked", {}, "訂正後の分担を確認")
    assert not world.read()["reviews"]


def _two_rooms(db):
    world = _medication(db)
    other = homecare_testkit.patient(db, world.actor)["patient_id"]
    homecare_links.link(db, other, 12, actor=world.actor)
    homecare_links.unlink(db, other, 12, actor=world.actor)

    def scoped(*args, **kwargs):
        result = world._read(*args, **kwargs)
        if 12 in world.allowed:
            result["rooms"][12] = world.fresh.copy()
        else:
            result["items"] = [row for row in result["items"] if row["source"]["row_key"] == 11]
        return result

    world.reader.patient_read = scoped
    world.allowed.add(12)
    return world


def test_relinking_either_side_of_one_chart_retires_both_rooms_observations(db):
    world = World(db)
    db.execute("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,created_at) "
               "VALUES(11,80,'medical',1),(12,80,'patient',1)")
    world.allowed.add(12)

    def scoped(*args, **kwargs):
        result = world._read(*args, **kwargs)
        result["rooms"][12] = world.fresh
        return result

    world.reader.patient_read = scoped
    world.posts[0]["source"].update(project_id=12, row_key=12)
    world.confirm(1, "2026-01-03", "8", method="self")
    _reported(world)
    before = world.read()
    assert before["baselines"][0]["active"]
    assert len(world.read(history="nutrition")["history"]) == 2
    assert set(homecare_links.channel_history_heads(db, (12,))) == {12}
    homecare_links.unlink(db, world.patient, 12, actor=world.actor)
    homecare_links.link(db, world.patient, 11, actor=world.actor)
    current = world.read()
    assert current["items"][0]["key"] != before["items"][0]["key"]
    assert current["items"][0]["confirmation"] is None and not current["baselines"]
    assert not world.read(history="nutrition")["history"]
    with pytest.raises(homecare_store.Conflict):
        world.read(detail=before["items"][0]["key"])


@pytest.mark.parametrize("legacy", [False, True])
def test_ignoring_an_unused_room_preserves_only_visible_evidence(db, monkeypatch, legacy):
    world = _two_rooms(db)
    with monkeypatch.context() as old:
        if legacy:
            heads = homecare_links.room_history_heads(db, projects=world.allowed)
            old_key = payload_hash(["state-baseline", world.patient, sorted(heads.items()),
                                    "medication", "patient", "合成薬"])
            old.setattr("pharmacy_state_baselines.payload_hash", lambda data: old_key)
        _reported(world)
    initial, = world.read()["baselines"]
    world.allowed.remove(12)
    reduced, = world.read()["baselines"]
    assert reduced == initial and reduced["active"]
    assert world.read(history="medication")["history"][0]["subject_key"] == reduced["key"]
    world.write(reduced, "baseline", "withdrawn", {}, "同じ基準を撤回")
    world.allowed.add(12)
    assert world.read()["baselines"][0]["unset"]
    homecare_links.unlink(db, world.patient, 11, actor=world.actor)
    homecare_links.link(db, world.patient, 11, actor=world.actor)
    assert not world.read()["baselines"] and not world.read(history="medication")["history"]


def test_a_later_basis_from_an_inaccessible_room_never_replaces_a_visible_choice(db):
    world = _two_rooms(db)
    _reported(world)
    second = observation(2, "2026-01-04", item="medication", text="別室の合成例")
    second["source"].update(row_key=12, project_id=12)
    world.posts.append(second)
    world.confirm(2, "2026-01-04", "別の値", method="self", scene="daycare", role="carry",
                  target="合成薬", scale="", unit="", denominator="")
    group, = world.read()["baselines"]
    world.write(group, "baseline", "reported", dict(starts_on="2026-01-04", ends_on="",
                observations=[dict(key=group["candidates"][-1], version=2)]), "合成の別室を選択")
    world.allowed.remove(12)
    restricted, = world.read()["baselines"]
    assert restricted["unset"] and restricted["version"] == 1 and not restricted["active"]
    assert "別室" not in json.dumps(world.read(history="medication"), ensure_ascii=False)
    with pytest.raises(homecare_store.Conflict):
        world.write(group, "baseline", "withdrawn", {}, "以前の画面からの再送")
    _reported(world)
    assert world.read()["baselines"][0]["active"]["scope"]["basis"] == {"text": "持参"}


def test_brief_retains_the_visible_observation_after_its_comparison_post_disappears(db):
    from types import SimpleNamespace

    import pharmacy_state_review
    from state_review_testkit import home_case, home_save

    world = World(db)
    values = dict(home_case(world), observed_at="2026-12-23T18:00", timing="evening", result="empty")
    home_save(world, values)
    world.posts = [observation(3, "2026-12-23", "合成の投稿本文", item="medication")]
    world.confirm(3, values["observed_at"], "設置済み", "family", target="合成錠 1錠 合成用法", scene="dinner",
                  role="check", place=values["place"], informant="家族", condition="カレンダー",
                  starts_on=values["starts_on"], ends_on=values["ends_on"], scale="", unit="", denominator="")
    pair, = world.read()["pairs"]
    world.write(pair, "resolve", "corrected", {}, "合成の整理理由")
    world.posts.clear()
    ctx = SimpleNamespace(allowed=world.allowed, care_events=world.reader)
    brief = dict(snapshot=world.snapshot)
    pharmacy_state_review.supplement(db, ctx, world.patient, {"project_id": 11}, brief)
    remaining, = brief["state_comparison"]["items"]
    assert remaining["counterpart_missing"] and remaining["source"]["kind"] == "observation"
    assert "合成の投稿本文" not in str(brief) and "合成の整理理由" not in str(brief)
    homecare_links.unlink(db, world.patient, 11, actor=world.actor)
    homecare_links.link(db, world.patient, 11, actor=world.actor)
    pharmacy_state_review.supplement(db, ctx, world.patient, {"project_id": 11}, brief)
    assert not brief["state_comparison"]["items"]
