"""#927 V1/V2。直近の確定記録と指導・配薬の起点、先行表示だけの取得範囲を確認する。"""
from datetime import date, timedelta
import sqlite3

import pytest

import homecare_api
import homecare_links
import homecare_store
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api
import pharmacy_expected
import pharmacy_prescriptions as prescriptions
import pharmacy_previsit as previsit
import pharmacy_records_reports as records
from rx_testkit import line


def _record(db, actor, patient, start, actual, *, day="2026-01-10", status="confirmed", kind="pharmacy.home_visit"):
    visit = kit.old_row(db, "visits", patient_id=patient, staff_id=actor, kind=kind, visit_date=day,
                        status="done", start_time=start, actual_start_time=actual)
    return kit.old_row(db, "pharmacy_visit_records", patient_id=patient, visit_id=visit, status=status,
                       patient_specific="合成の留意点", guidance="合成の指導")


def test_actual_start_reverses_planned_order_and_delivery_does_not_move_guidance(db):
    actor, patient = kit.staff_and_patient(db)
    last = _record(db, actor, patient, "09:00", "14:30")
    first = _record(db, actor, patient, "11:00", "09:30")
    assert [r["record_id"] for r in records.of_patient(db, patient)] == [last, first]
    source, = previsit.sheet(db, patient)["carryover"]["evidence"]
    assert (source["record_id"], source["start_time"], source["actual_start_time"]) == (last, "09:00", "14:30")
    delivery = _record(db, actor, patient, "15:00", "16:00", kind="pharmacy.delivery")
    latest = visits.done(db, patient, limit=1)[0]
    assert latest["kind"] == "pharmacy.delivery"
    assert previsit.sheet(db, patient)["carryover"]["evidence"][0]["record_id"] == delivery
    module = next(m for m in kit.REGISTRY.modules if m.name == "pharmacy")
    assert pharmacy_api.guidance_visit(db, patient, module)["record_id"] == last
    assert pharmacy_api.guidance_visit(db, patient, module, before=("2026-01-10", "14:30"))["record_id"] == first


def _primary(db, patient):
    return homecare_api.read(db, "pharmacy/previsit-sheet", {"patient": patient, "part": "primary"},
                             registry=kit.REGISTRY)["sheet"]


def test_primary_reads_only_selected_record_body_and_never_computes_forecast(db, monkeypatch):
    actor, patient = kit.staff_and_patient(db)
    monkeypatch.setattr(pharmacy_expected, "expected_next", lambda *_: pytest.fail("見込みは別の要求"))
    original = db.row_factory
    seen = []

    def count(cursor, values):
        row = sqlite3.Row(cursor, values)
        if "record_id" in row.keys() and "patient_specific" in row.keys():
            seen.append(row["record_id"])
        return row

    previous = 0
    for size in (0, 1, 100, 1000):
        with homecare_store.transaction(db):
            for i in range(previous, size):
                latest = _record(db, actor, patient, "09:00", "10:00", day=str(date(2021, 1, 1) + timedelta(days=i)))
        previous = size
        seen.clear()
        db.row_factory = count
        try:
            sheet = _primary(db, patient)
            assert seen == ([latest] if size else [])
            seen.clear()
            pages = homecare_api.read(db, "patient", {"patient": str(patient), "register": "1"},
                                      registry=kit.REGISTRY)["register"]
            assert "pharmacy/visit-records" not in pages
            assert pages["pharmacy/previsit-sheet"]["data"]["sheet"] == sheet
        finally:
            db.row_factory = original
        assert "expected_next" not in sheet
        assert seen == ([latest] if size else [])
        assert sheet["carryover"]["state"] == ("ok" if size else "none")
        history = homecare_api.read(db, "pharmacy/visit-records", {"patient_id": str(patient)},
                                    registry=kit.REGISTRY)["records"]
        assert len(history) == size
        if size:
            assert history[0]["record_id"] == latest


def test_primary_checks_the_selected_record_and_full_read_still_detects_old_corruption(db):
    actor, patient = kit.staff_and_patient(db)
    old = _record(db, actor, patient, "09:00", None, day="2026-01-09", status="draft")
    chosen = _record(db, actor, patient, "10:00", "11:00")
    for ident in (old, chosen):
        db.execute("UPDATE pharmacy_visit_records SET contact_team=CAST(X'FF' AS TEXT) WHERE record_id=?", (ident,))
        if ident == old:
            assert _primary(db, patient)["carryover"]["evidence"][0]["record_id"] == chosen
            with pytest.raises(sqlite3.OperationalError):
                previsit.sheet(db, patient)
        else:
            with pytest.raises(sqlite3.OperationalError):
                _primary(db, patient)


def test_same_day_missing_actual_time_and_correction_keep_the_visit_and_record_versions(db):
    actor, patient = kit.staff_and_patient(db)
    _record(db, actor, patient, None, None)
    chosen = _record(db, actor, patient, "11:00", "14:30")
    before, = _primary(db, patient)["carryover"]["evidence"]
    assert before["order_uncertain"] and before["staff_id"] == actor
    with homecare_store.transaction(db):
        records.correct_tx(db, chosen, {"patient_specific": "合成の訂正"}, reason="合成の照合",
                           expected_version=before["version"], actor=actor)
    carry = _primary(db, patient)["carryover"]
    after, = carry["evidence"]
    assert after["version"] == before["version"] + 1 and after["visit_version"] == before["visit_version"]
    assert carry["items"][0]["text"] == "合成の訂正"


def test_selected_visit_limits_only_the_prior_record_not_the_complete_patient_sheet(db):
    """持ち越しは開始前、処方比較は訪問日まで。訪問指定のない患者全体の表示は現在を保つ。"""
    actor, patient = kit.staff_and_patient(db)
    old = _record(db, actor, patient, "14:00", "08:15")
    _record(db, actor, patient, "08:00", "10:00")
    selected = _record(db, actor, patient, "15:00", "10:00")
    late = _record(db, actor, patient, "09:00", "14:30")
    later_rx = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-01-11", "institution": "合成医院",
                                         "prescription_kind": "regular", "lines": [line(days=14)]}, actor=actor)
    key = db.execute("SELECT visit_id FROM pharmacy_visit_records WHERE record_id=?", (selected,)).fetchone()[0]
    query = {"patient": patient, "part": "primary", "visit": str(key), "visit_version": "1"}

    def load(**options):
        return homecare_api.read(db, "pharmacy/previsit-sheet", query | options, registry=kit.REGISTRY)["sheet"]

    sheet = load()
    assert sheet["comparison_visit"] == {"visit_id": key, "version": 1, "visit_date": "2026-01-10",
                                          "start_time": "15:00", "actual_start_time": "10:00"}
    assert sheet["carryover"]["evidence"][0]["record_id"] == old
    assert sheet["prescription_diff"]["state"] == "none_before_visit"
    assert sheet["prescription_diff"]["evidence"] == []
    assert sheet["current_comparison_basis"] == {name: later_rx[name] for name in ("prescription_id", "version")}
    assert load(part="prescription_diff") == {
        name: sheet[name] for name in ("patient_id", "comparison_visit", "prescription_diff", "current_comparison_basis")
    }
    assert _primary(db, patient)["carryover"]["evidence"][0]["record_id"] == late
    complete = previsit.sheet(db, patient)
    assert complete["carryover"]["evidence"][0]["record_id"] == late
    assert complete["prescription_diff"]["evidence"][0]["prescription_id"] == later_rx["prescription_id"]
    other = kit.patient(db, actor)["patient_id"]
    with pytest.raises(ValueError, match="not_found"):
        load(patient=other)
    homecare_links.link(db, patient, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    outside = kit.old_row(db, "visits", patient_id=other, staff_id=actor, kind="pharmacy.home_visit",
                          visit_date="2026-01-10", status="done")
    for part in ("primary", "prescription_diff"):
        for ref in (outside, outside + 1):
            with pytest.raises(ValueError, match="project_not_allowed"):
                homecare_api.read(db, "pharmacy/previsit-sheet", query | {"part": part, "visit": ref},
                                  registry=kit.REGISTRY, allowed={11})
        for missing in ("visit_version", "visit"):
            with pytest.raises(ValueError, match="bad_request"):
                load(part=part, **{missing: None})
    with pytest.raises(ValueError, match="bad_request"):
        load(part=None)
    db.execute("UPDATE visits SET version=version+1,actual_start_time=NULL,start_time=NULL WHERE visit_id=?", (key,))
    with pytest.raises(homecare_store.Conflict):
        load()
    assert load(visit_version=2)["carryover"]["state"] == "none"
    db.execute("UPDATE visits SET visit_date='2026-01-11',version=version+1 WHERE visit_id=?", (key,))
    with pytest.raises(homecare_store.Conflict):
        load(part="prescription_diff", visit_version=2)
    corrected = load(part="prescription_diff", visit_version=3)
    assert corrected["comparison_visit"]["visit_date"] == "2026-01-11"
    assert corrected["prescription_diff"] == complete["prescription_diff"]
    db.execute("UPDATE visits SET status='cancelled',version=version+1 WHERE visit_id=?", (key,))
    with pytest.raises(ValueError, match="not_found"):
        load(visit_version=4)
