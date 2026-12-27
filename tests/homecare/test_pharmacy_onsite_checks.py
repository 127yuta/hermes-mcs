"""訪問前の方法指定と回答を、署名済みの担当薬剤師本人と対象範囲に限る。"""
from contextlib import contextmanager
import sqlite3
import time
from unittest.mock import patch
from uuid import uuid4

import homecare_api
import homecare_carryovers
import homecare_records as records
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
import pharmacy_onsite_sources as sources


def _setup(db, count=1):
    staff, patient = kit.staff_and_patient(db)
    values = dict(staff_id=staff, patient_id=patient, planned_minutes=15, kind="pharmacy.home_visit", start_time="12:00")
    first = homecare_visits.create(db, kit.REGISTRY, {**values, "visit_date": "2026-12-01"}, actor=staff)
    here = homecare_visits.create(db, kit.REGISTRY, {**values, "visit_date": "2026-12-02"}, actor=staff)
    for i in range(count):
        homecare_carryovers.add(db, first["visit_id"], {"body": f"家族と確認 {i}",
                                "expected_visit_version": first["version"]}, actor=staff)
    return dict(patient=patient, visit=here["visit_id"], actor=staff, version=here["version"], scope="all")


def _context(params):
    return dict(registry=kit.REGISTRY, allowed=None,
                actor_context=dict(auth_method="session", staff_id=params["actor"]))


def _read(db, params):
    return homecare_api.read(db, "pharmacy/onsite-checks", params, **_context(params))


def _body(params, row, **values):
    return dict(patient=params["patient"], visit=params["visit"], actor=params["actor"], scope=params["scope"],
                expected_visit_version=params["version"], expected_version=row["version"], key=row["key"],
                revision=row["revision"], values=values, request_key=f"{int(time.time()*1000)}-{uuid4()}")


def _write(db, params, body):
    return homecare_api.write(db, "pharmacy/onsite.save", body, **_context(params))


@contextmanager
def _reject(*errors):
    try:
        yield
    except errors:
        return
    raise AssertionError("この操作は拒否されます")


def test_method_versions_replay_and_staff(db):
    params = _setup(db, 2)
    first, second = _read(db, params)["items"]
    assert first["key"] != second["key"] and first["methods"] == ["undecided"]
    for methods in (["present"], ["self", "undecided"], [], ["unknown"]):
        with _reject(records.InvalidFields):
            _write(db, params, _body(params, first, action="plan", methods=methods, reason=""))
    body = _body(params, first, action="plan", methods=["self", "present"], reason="家族同席で確認")
    saved = _write(db, params, body)
    assert _write(db, params, body)["record"] == saved["record"]
    current, other = _read(db, params)["items"]
    assert current["methods"] == ["self", "present"] and other == second
    assert db.execute("SELECT COUNT(*) FROM pharmacy_onsite_checks").fetchone()[0] == 1
    with _reject(Conflict):
        _write(db, params, _body(params, first, action="plan", methods=["remote"]))
    with _reject(ValueError):
        _read(db, {**params, "patient": kit.patient(db, params["actor"])["patient_id"]})
    with _reject(ValueError):
        _read(db, {**params, "actor": kit.staff(db, params["actor"])["staff_id"]})
    db.execute("UPDATE visits SET version=version+1,visit_date='2026-12-03' WHERE visit_id=?", (params["visit"],))
    with _reject(Conflict):
        _write(db, params, body)
    assert _read(db, {**params, "version": params["version"] + 1})["items"][0]["methods"] == ["undecided"]


def test_separate_places_and_missing_source(db):
    params = _setup(db, 0)
    assert _read(db, params)["items"] == []
    common = dict(witnessed=False, visit_cancelled=False, visit_date="2026-12-01", starts_on="", ends_on="",
                  timing="prn", place_kind="other", targets=[], observation_id=1, version=1, note="予備袋",
                  observed_at="2026-12-01", actor_name="合成 薬剤師", visit_id=1, stale=False, source="family", result="unclear")
    rows = [dict(common, place=place) for place in ("寝室", "居間", "寝室")]
    with patch.object(sources.pharmacy_home_observations, "history", return_value=rows), patch.object(
            sources.pharmacy_outcomes, "read", side_effect=sqlite3.OperationalError()):
        result = _read(db, params)
        assert "outcome" in result["missing"] and len(result["items"]) == 2
        with _reject(records.InvalidFields):
            _write(db, params, _body(params, result["items"][0], action="plan", methods=["remote"]))


def test_linked_duplicates_do_not_merge_different_uses(db):
    params = _setup(db)
    source = _read(db, params)["items"][0]
    base = dict(stale=False, replaced_by=None, carryover_id=int(source["id"]), inquiry_id=5, version=1,
                prescription_id=2, position=1, kind="use", use_id=None, review_on="2026-12-02",
                drug_name="合成薬", evidence="合成の根拠")
    page = dict(items=[dict(history=[dict(base, outcome_id=i) for i in (1, 2)])], more=False)
    with patch.object(sources.pharmacy_outcomes, "read", return_value=page):
        rows = _read(db, params)["items"]
        assert len(rows) == 2 and {row["scope"]["use_id"] for row in rows} == {1, 2}
