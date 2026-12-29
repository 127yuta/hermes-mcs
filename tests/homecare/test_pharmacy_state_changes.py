"""#1592 S6。取得不能を変化なしや0に換算せず、条件と基準を毎回照合する。"""
from contextlib import contextmanager

import pytest

import homecare_absences
import homecare_api
import homecare_records
import homecare_team
import pharmacy_brief_digest
from state_review_testkit import REGISTRY, World, observation


def _selected(db, values=("8", "8", "3"), **scope):
    world = World(db)
    world.posts = [observation(i, f"2026-01-0{i}", text="合成の観察" + value)
                   for i, value in enumerate(values, 1)]
    for i, value in enumerate(values, 1):
        world.confirm(i, f"2026-01-0{i}T08:00", value, **scope)
    data = world.read()
    group, = data["baselines"]
    versions = {r["key"]: r["version"] for r in data["items"]}
    refs = [dict(key=k, version=versions[k]) for k in group["candidates"][:2]]
    world.write(group, "baseline", "selected", dict(starts_on="2026-01-01", ends_on="", observations=refs), "合成の基準")
    return world


def test_same_conditions_range_and_unavailable(db):
    w = _selected(db, ("7", "8", "3"))
    before = db.total_changes
    changed, = w.read()["changes"]
    assert db.total_changes == before
    assert changed["comparison"] == "changed" and changed["delta"] == "-4割"
    w.confirm(3, "2026-01-03T08:00", "7.5")
    assert w.read()["changes"][0]["comparison"] == "same"
    w.state = "partial"
    row, = w.read()["changes"]
    assert row["comparison"] == "unconfirmed" and row["delta"] is None
    w.available = False
    assert not w.read()["changes"]


@pytest.mark.parametrize("different", [{"denominator": "半量"}, {"scene": "waking"}, {"method": "family"},
                                        {"informant": "家族"}, {"unit": "g"}, {"scale": "別の尺度"}])
def test_different_conditions_no_subtraction(db, different):
    world = _selected(db)
    changed, = world.read()["changes"]
    assert changed["comparison"] == "changed" and changed["delta"] == "-5割"
    world.confirm(3, "2026-01-03T08:00", "3", **different)
    current, = world.read()["changes"]
    assert current["comparison"] == "not_comparable" and current["delta"] is None
    assert current["key"] != changed["key"]


def test_no_observation_is_not_zero_withdrawal_clears_the_difference(db):
    w = _selected(db, ("1", "1"), target="頓用", unit="回", scale="使用回数", denominator="当日")
    assert w.read()["changes"][0]["comparison"] == "unconfirmed"
    w.posts.append(observation(3, text="使用0回"))
    w.confirm(3, "2026-01-03T08:00", "0", target="頓用", unit="回", scale="使用回数", denominator="当日")
    assert w.read()["changes"][0]["delta"] == "-1回"
    w.write(w.read()["baselines"][0], "baseline", "withdrawn", {}, "撤回")
    current, = w.read()["changes"]
    assert current["comparison"] == "no_baseline" and current["delta"] is None


def test_quotes_keep_words_readmission_closes_basis(db):
    w = _selected(db, ("眠い", "眠い", "昼は起きていた"), unit="", scale="", denominator="")
    change, = w.read()["changes"]
    assert change["comparison"] == "changed" and change["delta"] is None
    homecare_absences.create(db, dict(patient_id=w.patient, kind="hospital", started_on="2026-01-05"), actor=w.actor)
    current, = w.read()["changes"]
    assert current["comparison"] == "not_comparable" and "入院" in current["reason"]


def test_brief_same_snapshot_and_exact_rooms(db, monkeypatch):
    w = _selected(db)

    @contextmanager
    def reader(projects):
        assert projects == [11]
        yield [{"project_id": 11, "patient_name": "合成", "project_type": 1, "karte_id": None}], (
            lambda channel, **params: {"snapshot": {"generation_id": "g"}, "sections": []})

    def read(scope="all"):
        params = dict(patient=w.patient, project=11, compare="visit", scope=scope, actor=w.actor)
        data = homecare_api.read(db, "sheet-brief", params,
                                 registry=REGISTRY, allowed=w.allowed, sheet_reader=reader, care_events=w.reader)["data"]
        return data["state_comparison"]

    result = read()
    assert result["changes"][0]["delta"] == "-5割" and len(result["items"]) == 3
    with pytest.raises(ValueError, match="bad_scope"):
        read("mine")
    assignment = homecare_team.assign(db, REGISTRY, w.patient, w.actor, "pharmacy.primary_pharmacist",
                                      expected_assignments=[], actor=w.actor)
    with monkeypatch.context() as limited:
        limited.setattr(pharmacy_brief_digest, "supplement", lambda *_: pytest.fail("full scope digest requested"))
        assert read("mine") == result
        assert read(f"person:{w.patient}") == result
        homecare_team.end(db, REGISTRY, assignment, actor=w.actor)
        with pytest.raises(ValueError, match="bad_scope"):
            read("mine")
    w.snapshot = {"generation_id": "other"}
    assert read() == {"patient_id": w.patient, "status": "unavailable"}


def test_first_page_keeps_old_conflict_and_archive_reaches_last_observation(db):
    w = World(db)
    w.posts = [observation(1, "2026-01-01"), observation(2, "2026-01-01")]
    w.confirm(1, "2026-01-01T08:00", "3")
    w.confirm(2, "2026-01-01T08:00", "8")
    w.posts.extend(observation(i) for i in range(3, 1001))
    first = w.read()
    whole = w.read(archive="1")
    assert len(first["items"]) == 22 and first["total"] == whole["total"] == 1000
    assert first["items"][0] == whole["items"][0]
    assert whole["items"][-1]["source"]["message_id"] in {1, 2}
    assert {row["source"]["message_id"] for row in whole["items"]} == set(range(1, 1001))
    assert [p for p in first["pairs"] if p["pending"]] == [p for p in whole["pairs"] if p["pending"]]
    assert len([p for p in first["pairs"] if p["pending"]]) == 1
    with pytest.raises(ValueError):
        w.read(archive="0")


def test_same_day_without_a_time_cannot_be_used_as_an_earlier_measurement(db):
    w = World(db)
    w.posts.append(observation(2, text="合成の朝食8割"))
    w.confirm(1, "2026-01-03", "3", "self")
    w.confirm(2, "2026-01-03T08:00", "8", "self")
    group, = w.read()["baselines"]
    refs = [dict(key=key, version=2) for key in group["candidates"]]
    values = dict(starts_on="2026-01-01", ends_on="", observations=refs)
    with pytest.raises(homecare_records.InvalidFields):
        w.write(group, "baseline", "selected", values, "時点が同じ可能性あり")
    w.write(group, "baseline", "reported", dict(values, observations=refs[:1]), "本人の申告")
    current, = w.read()["changes"]
    assert current["comparison"] == "unconfirmed" and current["delta"] is None


def test_confirming_an_undated_report_does_not_restore_an_older_same_value(db):
    world = _selected(db, ("8", "8", "8"))
    assert world.read()["changes"][0]["comparison"] == "same"
    world.posts.append(observation(4, None))
    assert world.read()["changes"][0]["comparison"] == "unconfirmed"
    world.confirm(4, "", "3")
    data = world.read()
    change, = data["changes"]
    assert change["comparison"] == "unconfirmed" and "観察日" in change["reason"]
    assert not change["day"] and change["current"] is None and change["delta"] is None
    assert change["undated"] == [r["key"] for r in data["items"] if not r["observed_day"]]
    world.confirm(4, "2026-01-04", "3")
    dated, = world.read()["changes"]
    assert dated["delta"] == "-5割" and "undated" not in dated
