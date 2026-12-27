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
