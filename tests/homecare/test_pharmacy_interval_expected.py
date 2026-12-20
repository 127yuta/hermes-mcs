"""間隔指定のある処方は、服用終了日が入力されるまで連続服用とみなさない。"""
from contextlib import closing

import pytest

import drug_catalog
import homecare_facilities as facilities
import homecare_records as records
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
import pharmacy_drug_search
import pharmacy_expected as expected
import pharmacy_holiday_prep as prep
import pharmacy_prescriptions as rx
import pharmacy_previsit as previsit
import pharmacy_supply as supply
from rx_testkit import historical, line


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})
    monkeypatch.setattr(pharmacy_api.copying, "generic_resolver", lambda: None)
    with closing(connect(tmp_path / "interval.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def _values(pid, *rows, day="2026-12-01", institution="合成医院"):
    return {"patient_id": pid, "issued_on": day, "institution": institution, "lines": list(rows),
            "prep_groups": [], "mixes": []}


@pytest.mark.parametrize("details", [
    {"interval_days": 2},
    {"supplements": [{"kind": "3", "text": "奇数日"}]},
    {"interval_days": 1, "supplements": [{"kind": "3", "text": "奇数日"}]},
])
def test_no_inferred_end_in_preview_previsit_or_office_lists(desk, details):
    db, actor, pid = desk
    values = _values(pid, line(days=3, started_on="2026-12-01", **details))
    preview = pharmacy_api.write(db, "prescription.preview", {"values": values}, actor=actor, registry=REGISTRY)
    assert preview["expected_next"] is None
    record = rx.create(db, values, actor=actor)
    rx.confirm_periods(db, record["prescription_id"], expected_version=1, actor=actor, registry=REGISTRY)
    assert expected.expected_next(db, pid) is None
    assert expected.expected_with_width(db, pid) is None
    assert previsit.sheet(db, pid)["expected_next"] is None
    for listing in (prep.overdue(db, "2026-12-05"), prep.due_during(db, "2026-12-04", "2026-12-10")):
        assert listing["patients"] == []
        assert [row["patient_id"] for row in listing["uncomputable"]] == [pid]


def test_existing_conflicting_intervals_never_produce_an_estimate():
    existing = line(days=3, started_on="2026-12-01", ended_on=None, interval_days=1,
                    supplements=[{"kind": "3", "text": "隔日"}])
    assert expected.expected_after([existing], "2026-12-01") is None


def test_explicit_end_and_mixed_courses_keep_their_own_evidence(desk):
    db, actor, pid = desk
    rows = [line("合成短期", 1, days=2, interval_days=1),
            line("合成隔日", 2, days=1, interval_days=2, supplements=[{"kind": "3", "text": "隔日"}]),
            line("合成週単位", 3, days=90, interval_days=7),
            line("合成終了日あり", 4, days=3, interval_days=2, ended_on="2026-12-05"),
            line("合成頓服", 5, form="2", times=3, interval_days=2)]
    record = rx.create(db, _values(pid, *rows), actor=actor)
    assert expected.expected_after(record["lines"], record["issued_on"]) == "2026-12-06"
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-12-06"
    assert reading["first_runout"]["date"] == "2026-12-03"
    assert reading["first_runout"]["drug_name"] == "合成短期"
    assert reading["first_runout"]["derivation"] == "issue_day_substituted"
    basis = reading["basis"]
    assert basis["derivation"] == "entered_end" and basis["period_confirmed"] is False
    assert basis["interval_without_end"] == 2 and basis["counted_without_days"] == 0
    assert reading["by_source"][0]["basis"] == basis
    assert prep.overdue(db, "2026-12-05")["patients"] == []
    assert prep.overdue(db, "2026-12-07")["patients"][0]["days_past"] == 1


def test_old_unclassified_interval_at_a_facility_is_not_a_calendar_duration(desk):
    db, actor, pid = desk
    facility = facilities.create_facility(db, {"name": "合成施設", "kind_code": "other", "kind": "合成区分",
                                               "address": "合成市1"}, actor=actor)
    facilities.start_residency(db, {"patient_id": pid, "facility_id": facility["facility_id"],
                                    "started_on": "2026-11-01", "room_label": "合成室"}, actor=actor)
    historical(db, _values(pid, {"drug_name": "合成週単位", "days": 3, "interval_days": 7}), actor=actor)
    other = patient(db, actor, name="合成別人")["patient_id"]
    rx.create(db, _values(other, line(days=3)), actor=actor)
    assert expected.expected_with_width_many(db, [pid, other])[pid] is None
    listing = prep.overdue(db, "2026-12-05")
    assert [row["patient_id"] for row in listing["patients"]] == [other]
    assert [row["patient_id"] for row in listing["uncomputable"]] == [pid]


def test_interval_without_end_excludes_only_its_own_pair_from_trends(desk):
    db, actor, pid = desk
    for day, interval in (("01", 1), ("04", 2), ("11", 1), ("14", 1)):
        rx.create(db, _values(pid, line(days=3, interval_days=interval), day="2026-12-" + day), actor=actor)
    stats = expected.variance(db, pid)
    assert stats["pairs"] == 2 and stats["median_gap"] == 0
    assert expected.expected_with_width(db, pid)["adjusted"] == "2026-12-17"


def test_uncomputable_source_cannot_borrow_a_period_for_its_correction(desk):
    db, actor, pid = desk
    basis = rx.create(db, _values(pid, line(days=3, interval_days=2, ended_on="2026-12-05")), actor=actor)
    rid = basis["prescription_id"]
    other = rx.create(db, _values(pid, line(days=5), institution="合成別院"), actor=actor)
    correction = {"patient_id": pid, "kind": "next", "adjusted_on": "2026-12-08",
                  "reason": "合成補正", "basis_prescription_id": rid}
    supply.adjust(db, correction, actor=actor, registry=REGISTRY)
    assert expected.expected_with_width(db, pid)["expected"] == "2026-12-08"
    rx.update(db, rid, {"lines": [line(days=3, interval_days=2)], "prep_groups": [], "mixes": []},
              actor=actor, expected_version=1)
    result = expected.expected_with_width(db, pid)
    assert result["expected"] == "2026-12-06" and "human_adjustment" not in result
    assert result["basis"]["prescription_id"] == other["prescription_id"]
    assert result["basis"]["interval_without_end"] == 1
    assert [item["institution"] for item in result["by_source"]] == ["合成別院"]
    assert len(supply.uncancelled(db, [pid])[pid]) == 1
    with pytest.raises(records.InvalidFields) as error:
        supply.adjust(db, dict(correction, kind="runout"), actor=actor, registry=REGISTRY)
    assert error.value.fields == ["basis_prescription_id"]
