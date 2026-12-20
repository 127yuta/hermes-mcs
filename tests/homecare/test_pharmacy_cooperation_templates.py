"""Synthetic round trips for cooperative-pharmacy replies and monthly statements."""
from contextlib import closing

import homecare_catalog
import homecare_records
import homecare_store
import pharmacy_cooperation as cooperation
import pharmacy_cooperation_import as importing
import pharmacy_cooperation_templates as templates

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _patient(db):
    actor = homecare_records.create(db, "staff", {"name": "合成 担当", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    patient = homecare_records.create(db, "patient", {"name": "合成 患者", "kana": "ゴウセイ カンジャ",
                                                     "phone": "000-0000-0000"}, actor=actor, registry=REGISTRY)
    return actor, patient["patient_id"]


def test_availability_requires_an_actual_answer(tmp_path):
    with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as db:
        actor, patient = _patient(db)
        blank = templates.render(db, "availability", patient_id=patient)
        assert importing.parse_message(blank)["accepted"] is None
        for status, expected in (("requested", None), ("accepted", True), ("reported", True), ("settled", True),
                                 ("declined", False), ("cancelled", None)):
            case = cooperation.create_case(db, {"patient_id": patient, "status": status, "visitor_name": "合成 訪問者",
                                                "planned_visit_at": "1月29日 10時"}, actor=actor)
            reply = templates.render(db, "availability", patient_id=patient, case_id=case["case_id"])
            parsed = importing.parse_message(reply)
            if status == "cancelled":
                assert "取り消されました" in reply and "合成 訪問者" not in reply
                assert parsed is None
            else:
                assert parsed["event_kind"] == "availability" and parsed["accepted"] is expected
                if status == "requested":
                    for choice, accepted in (("対応できます", True), ("対応できません", False)):
                        selected = reply.replace("対応できます／対応できません", choice)
                        assert importing.parse_message(selected)["accepted"] is accepted


def test_settlement_uses_only_valid_visit_dates_and_management_numbers(tmp_path):
    with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as db:
        actor, patient = _patient(db)
        cooperation.save_profile(db, {"patient_id": patient, "management_no": "A001"}, actor=actor)
        dates = ("1月29日 10時 合成 訪問者", "2028-01-30T10:00", "2028年2月29日 9時", "2027/12/31",
                 "2027-02-29", "2月31日", "", "合成 訪問者と相談")
        for visited in dates:
            cooperation.create_case(db, {"patient_id": patient, "status": "reported", "planned_visit_at": visited,
                                         "requested_at": "2028-01-28", "reported_at": "2028-01-31T11:00:00+09:00",
                                         "settlement_month": "2028-02", "base_amount": 1000}, actor=actor)
        document = templates.render(db, "settlement", month="2028-02")
        parsed = importing.parse_message(document)
        assert parsed["month_number"] == 2 and parsed["case_count"] == len(dates)
        for day in ("1月29日", "1月30日", "2月29日", "2027年12月31日"):
            assert document.count(f"{day} 管理番号A001") == 1
        assert document.count("＿月＿日 管理番号A001") == 4
        assert "合成" not in document and " 2月31日" not in document


def test_refused_or_cancelled_requests_stay_in_history_but_not_in_settlement(tmp_path):
    with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as db:
        actor, patient = _patient(db)
        fields = {"patient_id": patient, "settlement_month": "2028-02", "base_amount": 1000, "rate_percent": 100,
                  "transport_amount": 100, "planned_visit_at": "2月3日", "service_category": "emergency_1",
                  "time_band": "night", "physician_requested": True, "physician_name": "合成"}
        for status in ("reported", "settled", "cancelled"):
            cooperation.create_case(db, {**fields, "status": status}, actor=actor)
        cooperation.create_case(db, {**fields, "status": "declined", "service_category": "nonbillable",
                                     "nonbillable_reason": "合成の理由", "time_band": "none"}, actor=actor)
        paid = cooperation.create_case(db, {**fields, "status": "settled"}, actor=actor)
        cooperation.update_case(db, paid["case_id"], {"status": "cancelled"}, expected_version=paid["version"], actor=actor)

        month = cooperation.settlement_rows(db, "2028-02")
        assert month["case_count"] == 2 and month["unconfirmed"] == 1 and month["nonbillable_count"] == 0
        assert month["base_total"] == 2000 and month["transport_total"] == 200 and month["settlement_total"] == 2200
        assert {row["status"] for row in month["items"]} == {"reported", "settled"}
        confirmation = importing.parse_message(templates.render(db, "settlement", month="2028-02"))
        assert confirmation["case_count"] == 2 and confirmation["nonbillable_count"] == 0
        report = cooperation.performance_report(db, "2028-02", months=1)
        assert report["request_count"] == 5 and report["declined_count"] == 1 and report["accepted_count"] == 2
        assert report["category_counts"]["emergency_1"] == {"count": 2, "amount": 2200}
        assert report["time_band_counts"]["night"] == 2 and report["nonbillable_count"] == 0
        assert report["transport_total"] == 200 and report["settlement_total"] == 2200
        history = cooperation.list_cases(db, patient_id=patient, month="2028-02")
        assert len(history) == 5
        cancelled = next(row for row in history if row["case_id"] == paid["case_id"])
        assert cancelled["status"] == "cancelled" and cancelled["settlement_status"] == "paid"
        assert cancelled["settlement_amount"] == 1100
