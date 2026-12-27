"""曜日別の分担・個別日を、基本情報や外部の予定から独立して扱う。"""
import time
import uuid

import pytest

import homecare_api
import homecare_keypersons as contacts
import homecare_links
from homecare_store import Conflict
import homecare_testkit as kit


def _case(db):
    actor, patient = kit.staff_and_patient(db)
    for name in ("合成 一郎", "合成 二郎"):
        contacts.create(db, patient, {"name": name, "relation": "家族", "phone": "111"}, actor=actor)
    people = _read(db, patient)["supporters"]
    rule = dict(patient_id=patient, starts_on="2026-12-21", ends_on="2026-12-31", weekdays=list(range(5)), scene="breakfast",
                role="prepare", time_band="irregular", place="合成居間", source="家族が確認", **people[1])
    return actor, patient, people, rule


def _read(db, patient, day="2026-12-21", allowed=None):
    return homecare_api.read(db, "pharmacy/life-support", {"patient": str(patient), "day": day},
                             registry=kit.REGISTRY, allowed=allowed)


def _body(db, actor, values, previous=None, *, key="rule_id"):
    state = _read(db, values["patient_id"])
    return dict(actor=actor, request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", values=values,
                revision=state["revision"], supersedes=previous and previous[key],
                expected_version=previous["version"] if previous else 0)


def _save(db, body, op="life-rule.save", allowed=None):
    return homecare_api.write(db, "pharmacy/" + op, body, registry=kit.REGISTRY, allowed=allowed,
                              actor_context={"staff_id": body["actor"], "resident": True, "auth_method": "session"})["record"]


def test_life_two_helpers_weekend_one_day_and_previous_assignment(db):
    actor, pid, people, rule = _case(db)
    request = _body(db, actor, rule)
    first = _save(db, request)
    assert _save(db, request) == first
    _save(db, _body(db, actor, {**rule, **people[2], "role": "check"}))
    _save(db, _body(db, actor, {**rule, "role": "carry", "scene": "lunch", "time_band": "noon"}))
    assert not _read(db, pid, "2026-12-20")["items"] and not _read(db, pid, "2026-12-26")["items"]
    assert len(_read(db, pid, "2026-12-31")["items"]) == 3
    weekend = dict(rule, weekdays=[5, 6], role="none", supporter_kind="none", supporter_id=None, supporter="")
    _save(db, _body(db, actor, weekend))
    one = dict(weekend, weekdays=[], role="unknown", supporter_kind="unknown", starts_on="2026-12-26", ends_on="2026-12-26")
    _save(db, _body(db, actor, one))
    assert [r["role"] for r in _read(db, pid, "2026-12-26")["items"]] == ["unknown", "none"]
    assert len(_read(db, pid, "2026-12-27")["items"]) == 1
    close = {"patient_id": pid, "ends_on": "2026-12-22"}
    _save(db, _body(db, actor, close, first))
    assert len(_read(db, pid, "2026-12-23")["items"]) == 2
    assert len(_read(db, pid, "2026-12-22")["items"]) == 3
    assert not db.execute("SELECT 1 FROM patient_profiles").fetchone()
    assert not db.execute("SELECT 1 FROM external_visits").fetchone()


def test_life_invalid_and_concurrent(db):
    actor, pid, _, rule = _case(db)
    homecare_links.link(db, pid, 10, actor=actor)
    for invalid in (dict(weekdays=[0, 0]), dict(weekdays=[True]), dict(ends_on="2026-12-20"), dict(supporter="別の人"),
                    dict(time_band="clock"), dict(at_time="12:00"), dict(role="none"), dict(source="")):
        with pytest.raises(ValueError):
            _save(db, _body(db, actor, {**rule, **invalid}))
    with pytest.raises(ValueError, match="project_not_allowed"):
        _save(db, _body(db, actor, rule), allowed={12})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, pid, allowed={12})
    later = _body(db, actor, {**rule, "role": "assist"})
    _save(db, _body(db, actor, rule))
    with pytest.raises(Conflict):
        _save(db, later)
    with pytest.raises(Conflict):
        _save(db, _body(db, actor, rule))


def test_hearing_permission_is_rechecked_without_copying_original(db):
    from test_pharmacy_hearings import post, scene, select, sources

    actor, pid, visit = scene(db)
    memo, = sources(db, pid, visit)["sources"]
    fact, = post(db, actor, pid, visit, facts=[select(memo, 0, 7)])
    values = dict(patient_id=pid, starts_on="2026-12-21", weekdays=[0], scene="breakfast", time_band="unknown",
                  place="居間", role="check", supporter_kind="unknown", fact_id=fact, fact_version=1)
    _save(db, _body(db, actor, values))
    assert _read(db, pid)["items"][0]["fact"]["quote"] == memo["body"][:7]
    post(db, actor, pid, visit, op="withdraw", id=fact, expected_version=1, reason="合成の撤回")
    rule, = _read(db, pid)["items"]
    assert rule["stale"] and not rule["fact"] and not rule["source"]
    with pytest.raises(Conflict):
        _save(db, _body(db, actor, {**values, "role": "prepare"}))
