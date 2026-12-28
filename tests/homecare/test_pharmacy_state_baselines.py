"""#1592 S5。基準は条件のそろった観察を薬剤師が選んだ期間だけに適用する。"""
import pytest

import homecare_absences
import homecare_records
import homecare_store
import pharmacy_state_baselines
from state_review_testkit import World, life_change, observation


def baseline_world(db):
    world = World(db)
    world.posts = [observation(i, f"2026-01-0{i}", text=f"合成の朝食は{8 if i < 3 else 3}割") for i in (1, 2, 3)]
    for i in (1, 2, 3):
        world.confirm(i, f"2026-01-0{i}T08:00", "8" if i < 3 else "3")
    return world


def choice(world):
    data = world.read()
    group, = data["baselines"]
    index = {row["key"]: row["version"] for row in data["items"]}
    refs = [dict(key=k, version=index[k]) for k in group["candidates"][:2]]
    return group, dict(starts_on="2026-01-01", ends_on="", observations=refs)


def test_choose_correct_and_withdraw_a_period_without_rewriting_the_original(db):
    world = baseline_world(db)
    group, values = choice(world)
    assert group["active"] is None
    for refs in (values["observations"][:1], values["observations"][:1] * 3):
        with pytest.raises(homecare_records.InvalidFields):
            world.write(group, "baseline", "selected", dict(values, observations=refs), "重複")
    world.write(group, "baseline", "selected", values, "合成の選択")
    with pytest.raises(homecare_store.Conflict):
        world.write(group, "baseline", "selected", values, "再送")
    selected, = world.read()["baselines"]
    assert selected["active"]["scope"]["basis"] == {"low": "8", "high": "8", "unit": "割"}
    world.write(selected, "baseline", "withdrawn", {}, "基準の撤回")
    assert not world.read()["baselines"][0]["active"]
    events = [event for event in world.read(history="nutrition")["history"] if event["kind"] == "baseline"]
    assert [e["decision"] for e in events] == ["withdrawn", "selected"]


@pytest.mark.parametrize("different", [{"denominator": "半量"}, {"scene": "waking"}, {"condition": "日中"},
                                        {"informant": "家族"}, {"scale": "別尺度"}])
def test_changed_observation_invalidates_its_use_only(db, different):
    world = baseline_world(db)
    group, values = choice(world)
    world.write(group, "baseline", "selected", values, "合成の選択")
    world.confirm(3, "2026-01-03T08:00", "3", **different)
    assert world.read()["baselines"][0]["active"]
    world.confirm(1, "2026-01-01T08:00", "8", **different)
    adjusted, current = choice(world)
    assert not adjusted["active"]
    with pytest.raises(homecare_store.Conflict):
        world.write(adjusted, "baseline", "selected", values, "古い版")
    with pytest.raises(homecare_records.InvalidFields):
        world.write(adjusted, "baseline", "selected", current, "条件違い")


def test_hospital_readmission_and_only_relevant_supporter_changes_end_a_basis(db):
    world = baseline_world(db)
    group, values = choice(world)
    world.write(group, "baseline", "selected", values, "合成の選択")
    row = world.read()["items"][0]
    change = dict(kind="change", day="2026-01-04", status="confirmed", scene="breakfast", role="assist")
    assert pharmacy_state_baselines.boundary(row, [change], "2026-01-01", "2026-01-10")
    for other in (dict(change, role="remind"), dict(change, status="planned"), dict(change, scene="dinner")):
        assert not pharmacy_state_baselines.boundary(row, [other], "2026-01-01", "2026-01-10")
    homecare_absences.create(db, dict(patient_id=world.patient, kind="hospital", started_on="2026-01-05",
                                     ended_on="2026-01-06"), actor=world.actor)
    ended = world.read()["baselines"][0]
    assert not ended["active"] and "入院" in ended["reason"]


def test_reported_usual_is_an_explicit_choice_and_a_quote_is_not_an_observation(db):
    world = World(db)
    world.posts += [observation(2, None, "合成の引用", source_kind="quoted")]
    world.confirm(1, "2026-01-03", "3", "self")
    world.confirm(2, "", "3", "family")
    group, values = choice(world)
    assert len(group["candidates"]) == 1
    world.write(group, "baseline", "reported", values, "本人が普段と説明した内容")
    assert world.read()["baselines"][0]["active"]["decision"] == "reported"


def test_continuous_report_must_fit_the_entire_care_period(db):
    world = World(db)
    world.posts = [dict(observation(1, "2026-12-05"), observed_from="2026-12-01", state="ongoing"),
                   observation(2, "2026-12-06")]
    world.confirm(1, "2026-12-05", "3", "self")
    world.confirm(2, "2026-12-06", "3", "self")
    life_change(world, "discharge", day="2026-12-03")
    group, = world.read()["baselines"]
    refs = [dict(key=k, version=2) for k in group["candidates"]]
    values = dict(starts_on="2026-12-04", ends_on="", observations=refs)
    for decision, subset in (("reported", refs[:1]), ("selected", refs)):
        with pytest.raises(homecare_records.InvalidFields):
            world.write(group, "baseline", decision, dict(values, observations=subset), "合成の選択")
    world.write(group, "baseline", "reported", dict(values, observations=refs[1:]), "退院後の本人申告")
    assert world.read()["baselines"][0]["active"]


@pytest.mark.parametrize("start,end", [("2026-01-02", "2026-01-03"), ("2026-01-01", "2026-01-02"), ("", "")])
def test_selection_requires_matching_observation_periods(db, start, end):
    world = baseline_world(db)
    world.confirm(1, "2026-01-01T08:00", "8", starts_on="2026-01-01", ends_on="2026-01-03")
    world.confirm(2, "2026-01-02T08:00", "8", starts_on=start, ends_on=end)
    group, values = choice(world)
    with pytest.raises(homecare_records.InvalidFields):
        world.write(group, "baseline", "selected", values, "対象期間が異なる")
