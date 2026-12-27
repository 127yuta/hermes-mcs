"""#927 V1/V2。直近の確定記録と指導・配薬の起点、先行表示だけの取得範囲を確認する。"""
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api
import pharmacy_previsit as previsit
import pharmacy_records_reports as records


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
