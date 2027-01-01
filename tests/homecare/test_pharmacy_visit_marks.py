"""訪問歴の印と絞り込みの境界を合成の台帳で確認する。"""
import pytest

import homecare_api
import homecare_store
import homecare_visits as visits
from test_visit_purpose import world as world


def test_visit_marks_and_filter(world):
    db, registry, actor, values = world
    patient = values["patient_id"]

    def read(route="visits-missing-marks", **params):
        return homecare_api.read(db, "pharmacy/" + route, {"patient": patient, **params}, registry=registry)["items"]

    def create(kind="pharmacy.home_visit", status="done"):
        return visits.create(db, registry, dict(values, kind=kind, status=status), actor=actor)["visit_id"]

    create("pharmacy.delivery")
    create("pharmacy.task.shortage")
    create(status="planned")
    visit = create()
    assert [row["visit_id"] for row in read()] == [visit]
    assert read()[0]["marks"] == {"record": "none", "report": "none", "provided": "none"}
    record = db.execute("INSERT INTO pharmacy_visit_records(visit_id,patient_id,created_at,updated_at) VALUES(?,?,1,1)",
                        (visit, patient)).lastrowid
    assert read()[0]["marks"]["record"] == "draft"
    db.execute("UPDATE pharmacy_visit_records SET status='confirmed' WHERE record_id=?", (record,))
    report = db.execute("INSERT INTO pharmacy_reports(record_id,patient_id,recipient_kind,snapshot_json,created_by,"
                        "created_at,updated_at) VALUES(?,?,'physician','{}',?,1,1)", (record, patient, actor)).lastrowid
    assert read()[0]["marks"]["report"] == "draft"
    db.execute("UPDATE pharmacy_reports SET status='confirmed' WHERE report_id=?", (report,))
    assert read()[0]["marks"] == {"record": "confirmed", "report": "confirmed", "provided": "none"}
    db.execute("UPDATE pharmacy_reports SET provided_method='hand',provided_on='2026-12-21' WHERE report_id=?", (report,))
    assert read()[0]["marks"]["provided"] == "date_check"
    homecare_store.audit(db, actor, "report.confirm", report, {"status": "draft"}, {"status": "confirmed"})
    assert not read()
    assert read("visit-marks", visits=str(visit))[str(visit)]["provided"] == "recorded"
    with pytest.raises(ValueError, match="bad_request"):
        read("visit-marks", visits=",".join([str(visit)] * 51))
    with pytest.raises(ValueError, match="not_found"):
        read("visit-marks", visits=str(visit + 999))
