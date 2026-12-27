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


def test_life_exception_is_scoped_to_role_day_and_revision(db):
    import homecare_external_visits as external
    from homecare_store import transaction

    actor, pid, people, rule = _case(db)
    with transaction(db):
        plan = external.create_tx(db, kit.REGISTRY, dict(patient_id=pid, kind="daycare", rule="weekly", weekday=0,
                                  start_date="2026-12-01", start_time="09:00", end_time="16:00"), actor=actor)
    normal = dict(rule, scene="lunch", role="carry", weekdays=[], external_id=plan["external_id"], external_version=1)
    saved = _save(db, _body(db, actor, normal))
    _save(db, _body(db, actor, {**rule, **people[2]}))
    change = dict(patient_id=pid, rule_id=saved["rule_id"], rule_version=1, day="2026-12-21", kind="closed",
                  status="planned", reason="合成休業", starts_at="2026-12-21T23:00", ends_at="2026-12-22T01:00")

    def apply(values, previous=None):
        return _save(db, _body(db, actor, values, previous, key="exception_id"), "life-exception.save")

    with pytest.raises(ValueError):
        apply(dict(change, day="2026-12-22", starts_at="", ends_at=""))
    with pytest.raises(ValueError):
        apply(dict(change, ends_at="2026-12-21T21:00"))
    planned = apply(change)
    assert all(not r["unconfirmed"] for r in _read(db, pid)["items"])
    actual = apply(dict(change, status="confirmed"), planned)
    morning, lunch = _read(db, pid)["items"]
    assert not morning["unconfirmed"] and lunch["unconfirmed"] and not lunch["supporter"]
    assert _read(db, pid, "2026-12-22")["exceptions"][0]["exception_id"] == actual["exception_id"]
    assert not _read(db, pid, "2026-12-23")["exceptions"]
    assert not _read(db, pid, "2026-12-28")["items"][-1]["unconfirmed"]
    conflict = apply(dict(change, status="confirmed", kind="away", reason="合成外泊"))
    assert _read(db, pid)["items"][-1]["conflict"]
    cancel = dict(change, status="cancelled", reason="合成の変更を取消")
    apply(cancel, conflict)
    apply(cancel, actual)
    assert not _read(db, pid)["items"][-1]["unconfirmed"]
    assert external.get(db, plan["external_id"]) == plan
    assert not db.execute("SELECT * FROM visits").fetchall()
    last = apply(change)
    late = _body(db, actor, cancel, last, key="exception_id")
    _save(db, _body(db, actor, {"patient_id": pid, "ends_on": "2026-12-22"}, saved))
    with pytest.raises(Conflict):
        _save(db, late, "life-exception.save")
    assert _read(db, pid)["exceptions"][0]["stale"]
    apply(cancel, last)
    assert not _read(db, pid)["exceptions"]


def test_life_closed_period_keeps_only_its_own_day_and_assignment(db):
    import homecare_external_visits as external
    from homecare_store import transaction

    actor, pid, people, rule = _case(db)
    with transaction(db):
        plan = external.create_tx(db, kit.REGISTRY, dict(patient_id=pid, kind="daycare", rule="weekly", weekday=0,
                                  start_date="2026-12-01", start_time="09:00", end_time="16:00"), actor=actor)
    normal = dict(rule, scene="lunch", role="carry", weekdays=[], external_id=plan["external_id"], external_version=1)
    saved = _save(db, _body(db, actor, normal))
    closed = dict(patient_id=pid, rule_id=saved["rule_id"], rule_version=1, day="2026-12-21", kind="closed",
                  status="confirmed", reason="合成休業")
    change = _save(db, _body(db, actor, closed), "life-exception.save")
    for end in ("2026-12-30", "2026-12-28"):
        saved = _save(db, _body(db, actor, {"patient_id": pid, "ends_on": end}, saved))
        monday, = _read(db, pid)["items"]
        assert monday["changed"] and monday["unconfirmed"] and not monday["supporter"]
        assert monday["exceptions"][0]["exception_id"] == change["exception_id"]
        assert _read(db, pid, "2026-12-28")["items"][0]["supporter"] == normal["supporter"]
    with transaction(db):
        external.update_tx(db, kit.REGISTRY, plan["external_id"], {"weekday": 1}, expected_version=1, actor=actor)
    assert not _read(db, pid, "2026-12-22")["items"]
    old_day = _read(db, pid, "2026-12-28")
    current, = old_day["items"]
    assert current["stale"] and current["unconfirmed"] and not current["exceptions"]
    assert (current["supporter"], current["supporter_id"], current["supporter_kind"]) == ("", None, "unknown")
    recorded = next(r for r in old_day["rules"] if r["rule_id"] == saved["rule_id"])
    assert recorded["supporter"] == normal["supporter"] and recorded["external_version"] == 1
    assert _read(db, pid)["items"][0]["unconfirmed"]
    # Changing the assignment itself must not carry the old closure onto the new helper.
    assigned = dict(normal, **people[2], external_id=None, external_version=None, weekdays=[0])
    _save(db, _body(db, actor, assigned, saved))
    replacement, = _read(db, pid)["items"]
    assert not replacement["exceptions"] and replacement["supporter"] == people[2]["supporter"]
    undo = _body(db, actor, dict(closed, status="cancelled"), change, key="exception_id")
    _save(db, undo, "life-exception.save")
    assert not _read(db, pid)["exceptions"]
