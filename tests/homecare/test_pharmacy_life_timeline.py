"""選択日の服用時点に時刻・量・担当を補完しない。"""
import pytest

import homecare_api
import homecare_testkit as kit
import pharmacy_prescriptions as rx
from rx_testkit import line
from test_pharmacy_life import _body, _case, _save

DAY = "2026-12-21"


def _daily(db, patient, day=DAY, allowed=None):
    return homecare_api.read(db, "pharmacy/life-timeline", dict(patient=patient, day=day),
                             registry=kit.REGISTRY, allowed=allowed)


def _prescribe(db, actor, patient, **values):
    return rx.create(db, dict(patient_id=patient, issued_on=DAY, lines=[line("合成錠", **values)]), actor=actor)


def test_daily_order_preserves_versions_and_uncertain_courses(db):
    actor, patient, _, rule = _case(db)
    _save(db, _body(db, actor, rule))
    _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["noon"], usage="昼食後")
    _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["morning"], drug_code="690000002", amount="2")
    _prescribe(db, actor, patient, days=7)
    _prescribe(db, actor, patient, form="2", times=4)
    _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["noon"], per_day=1, interval_days=2)
    _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["morning", "evening"], per_day=2,
               amount="3", portions=["1", "2"])
    before = db.total_changes
    rows = _daily(db, patient)["items"]
    assert db.total_changes == before
    assert rows[0]["scene"] == "lunch" and not rows[0]["rules"] and rows[0]["unconfirmed"]
    assert rows[1]["unconfirmed"] and not rows[1]["rules"][0]["supporter"]
    assert rows[0]["drug_key"] != rows[1]["drug_key"] and rows[1]["dosage"]["amount"] == "2"
    assert [r["reason"] for r in rows[2:]] == ["開始日不明", "頓用", "隔日・間隔指定", "不均等量"]
    assert not any(not r["reason"] for r in _daily(db, patient, "2026-12-28")["items"])
    with pytest.raises(ValueError):
        _daily(db, patient, "2026-02-30")


def test_closed_lunch_duty_is_not_assigned_and_overnight_cancellation_clears_both_dates(db):
    actor, patient, _, rule = _case(db)
    saved = _save(db, _body(db, actor, dict(rule, scene="lunch", time_band="noon", role="carry")))
    _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["noon"], usage="昼食後")
    change = dict(patient_id=patient, rule_id=saved["rule_id"], rule_version=1, day=DAY, kind="closed",
                  reason="合成休業", status="confirmed", starts_at=DAY + "T23:00", ends_at="2026-12-22T01:00")
    event = _save(db, _body(db, actor, change), "life-exception.save")
    row, = _daily(db, patient)["items"]
    assert row["unconfirmed"] and not row["rules"][0]["supporter"]
    assert _daily(db, patient, "2026-12-22")["exceptions"][0]["exception_id"] == event["exception_id"]
    _save(db, _body(db, actor, dict(change, status="cancelled"), event, key="exception_id"), "life-exception.save")
    assert not _daily(db, patient)["items"][0]["unconfirmed"] and not _daily(db, patient, "2026-12-22")["exceptions"]


def _event(db, actor, patient, order, **extra):
    import time
    import uuid

    values = dict(patient_id=patient, prescription_id=order["prescription_id"], prescription_version=1, position=1,
                  day=DAY, timing="noon", kind="carry", source="合成の通所先から確認", cancelled=False)
    return dict(actor=actor, values=values | extra, revision=_daily(db, patient)["revision"],
                request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", expected_version=0)


def _use(db, actor, patient, order):
    import pharmacy_api

    def post(op, **body):
        return pharmacy_api.write(db, op, body, actor=actor, staff_id=actor, registry=kit.REGISTRY)["record"]

    rid = order["prescription_id"]
    proposal = post("inquiry.save", values=dict(patient_id=patient, prescription_id=rid, kind="proposal",
                    category="other", target_drug="合成錠", content="合成の提案", rationale="合成の根拠",
                    to_whom="合成医", channel="phone"))
    ident = proposal["inquiry_id"]
    post("inquiry.send", id=ident, expected_version=1, sent_at=DAY + "T07:00")

    def append(version, *, supersedes=None, **changes):
        defaults = dict(kind="use", result="used", source_kind="direct", observed_at=DAY + "T12:55",
                        precision="minute", informant="本人", evidence="合成の使用確認", prescription_id=rid, position=1)
        return post("outcome.record", id=ident, patient=patient, inquiry_version=2, target_version=1,
                    reflection_version=None, expected_version=version, supersedes=supersedes,
                    values=defaults | changes)["outcome_id"]
    return append


def test_carry_assist_and_use_are_separate_even_after_retry_and_correction(db, monkeypatch):
    import homecare_visits
    from homecare_store import Conflict

    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-27")
    actor, patient, _, rule = _case(db)
    saved = _save(db, _body(db, actor, dict(rule, scene="lunch", time_band="noon", role="carry")))
    rx1 = _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["noon"], usage="昼食後")
    prn = _prescribe(db, actor, patient, form="2", times=4)

    def prepare(**changes):
        return _event(db, actor, patient, rx1, **changes)

    def record(body):
        return _save(db, body, "life-event.save")

    assignment = dict(rule_id=saved["rule_id"], rule_version=1)
    request = prepare(**assignment)
    concurrent = prepare()
    carry = record(request)
    assert carry == record(request)
    with pytest.raises(Conflict):
        record(concurrent)
    record(prepare(kind="assist"))
    assert not _daily(db, patient)["items"][0]["uses"]
    take = _use(db, actor, patient, rx1)
    ident = take(0)
    take(1, source_kind="quote", informant="家族", use_id=ident)
    take(2, source_kind="reported", informant="合成の介助者")
    as_needed = _use(db, actor, patient, prn)
    as_needed(0)
    as_needed(1, observed_at=DAY + "T23:55")
    link = dict(kind="use", outcome_id=ident, outcome_version=1)
    with pytest.raises(Conflict):
        record(prepare(**link, timing="morning"))
    with pytest.raises(Conflict):
        record(prepare(**link, prescription_version=2))
    assert not _daily(db, patient)["items"][0]["uses"]
    record(prepare(**link))
    with pytest.raises(Conflict):
        record(prepare(**link))
    data = _daily(db, patient)
    assert [len(i["uses"]) for i in data["items"]] == [1, 2]
    assert len(data["items"][0]["reports"]) == len(data["unmatched"]) == 1
    take(3, supersedes=ident, reason="合成の時刻訂正", observed_at="2026-12-22T00:05")
    data = _daily(db, patient)
    assert not data["items"][0]["uses"] and len(data["unmatched"]) == 3
    assert _daily(db, patient, "2026-12-22")["unmatched"][0]["record"]["observed_at"].endswith("00:05")
    record(dict(prepare(**assignment, cancelled=True), supersedes=carry["event_id"], expected_version=1))
    assert [e["kind"] for e in _daily(db, patient)["items"][0]["events"]] == ["assist"]
    rx.update(db, rx1["prescription_id"], {"prescriber": "合成 医師乙"}, expected_version=1, actor=actor)
    changed = _daily(db, patient)
    assert not changed["items"][0]["events"]
    assert {u["record"]["kind"] for u in changed["unmatched"] if u["kind"] == "event"} == {"assist", "use"}


def test_place_collision_keeps_both_sources_but_does_not_choose_a_role(db, monkeypatch):
    from homecare_store import Conflict
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-27")
    actor, patient, people, rule = _case(db)
    lunch = dict(rule, scene="lunch", time_band="noon", role="carry", place="通所先")
    first = _save(db, _body(db, actor, lunch))
    _save(db, _body(db, actor, dict(lunch, **people[2], role="assist")))
    _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["noon"], usage="昼食後")
    row, = _daily(db, patient)["items"]
    assert len(row["rules"]) == 2 and not row["unconfirmed"]
    _save(db, _body(db, actor, dict(lunch, place="自宅")))
    data = _daily(db, patient)
    row, = data["items"]
    assert row["unconfirmed"] and not row["rules"] and "場所" in row["reason"]
    assert {r["place"] for r in data["rules"]} == {"通所先", "自宅"}
    with pytest.raises(Conflict):
        _save(db, _event(db, actor, patient, row, rule_id=first["rule_id"], rule_version=1), "life-event.save")


def test_explicit_reports_stay_with_previous_night_until_use_is_corrected(db, monkeypatch):
    import homecare_visits
    import pharmacy_outcomes

    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-27")
    actor, patient, _, _ = _case(db)
    order = _prescribe(db, actor, patient, form="2", times=4)
    take = _use(db, actor, patient, order)
    use = take(0, observed_at=DAY + "T23:55")
    days = ["2026-12-22", "2026-12-23"]
    reports = [take(n, source_kind="quote", informant="家族", use_id=use, observed_at=d + "T00:10")
               for n, d in enumerate(days, 1)]
    row, = _daily(db, patient)["items"]
    assert [r["outcome_id"] for r in row["uses"]] == [use]
    assert [(r["day"], r["outcome_id"]) for r in row["reports"]] == list(zip(days, reports, strict=True))
    for d in days:
        assert not _daily(db, patient, d)["unmatched"]
        assert pharmacy_outcomes.live_history(db, patient, d, d)[0]["use_id"] == use
    take(3, supersedes=use, reason="合成の訂正", observed_at=DAY + "T23:45")
    assert not _daily(db, patient)["items"][0]["reports"]
    for d in days:
        orphan, = _daily(db, patient, d)["unmatched"]
        assert not orphan["record"]["use_valid"] and orphan["record"]["use_id"] == use


def test_detached_carry_correction_preserves_original_target_and_history(db, monkeypatch):
    import homecare_links
    from homecare_store import Conflict
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-27")
    actor, patient, _, rule = _case(db)
    homecare_links.link(db, patient, 11, actor=actor)
    duty = _save(db, _body(db, actor, dict(rule, scene="lunch", time_band="noon", role="carry")))
    order = _prescribe(db, actor, patient, days=7, started_on=DAY, timings=["noon"], usage="昼食後")
    target = dict(rule_id=duty["rule_id"], rule_version=duty["version"])
    old = _save(db, _event(db, actor, patient, order, **target), "life-event.save")
    rx.update(db, order["prescription_id"], {"prescriber": "合成 乙"}, expected_version=1, actor=actor)

    def edit(prior, **changes):
        body = _event(db, actor, patient, order, **(target | changes))
        return dict(body, supersedes=prior["event_id"], expected_version=prior["version"])

    for change in (dict(prescription_version=2), dict(rule_id=None, rule_version=None), dict(timing="morning")):
        with pytest.raises(Conflict):
            _save(db, edit(old, **change), "life-event.save")
    correction = edit(old, source="合成の確認先を訂正")
    with pytest.raises(ValueError, match="project_not_allowed"):
        _save(db, correction, "life-event.save", allowed={12})
    late = edit(old, cancelled=True)
    revised = _save(db, correction, "life-event.save", allowed={11})
    assert revised == _save(db, correction, "life-event.save", allowed={11})
    with pytest.raises(Conflict):
        _save(db, late, "life-event.save")
    current, = _daily(db, patient)["unmatched"]
    assert current["record"]["source"] == correction["values"]["source"]
    _save(db, edit(revised, cancelled=True, source="合成の取消"), "life-event.save")
    result = _daily(db, patient)
    assert not result["unmatched"] and not result["items"][0]["events"]
    assert [(r["version"], r["prescription_version"], r["cancelled"]) for r in result["event_history"]] == [
        (3, 1, 1), (2, 1, 0), (1, 1, 0)]
