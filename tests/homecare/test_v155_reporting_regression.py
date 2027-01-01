"""v1.5.5 の整備前に固定する訪問報告書・旧新様式の境界。"""
import pytest

import homecare_api
import homecare_document_pipeline as pipeline
import homecare_store
import pharmacy_records_reports as records_reports
import pharmacy_visit_report as visit_report
from homecare_document_context import ContextError
from homecare_store import Conflict
from test_pharmacy_visit_report import RECORD, REGISTRY, TODAY, VISIT_DAY, drafted
from test_pharmacy_visit_report_set import both, count, done_record, prepare, request_for, states, world as world, write


def test_old_form_stays_readable_and_the_switch_controls_only_new_preparation(world):
    setting = "pharmacy.report.document_form"
    prepare_op = "pharmacy/visit-report.prepare"
    world.setting(setting, False)
    record = done_record(world)
    request = request_for(world, record)

    with pytest.raises(Conflict, match="report_form_disabled"):
        write(world, prepare_op, request)
    assert count(world) == 0

    old = write(world, "pharmacy/report.draft", {"record_id": record["record_id"], "recipient_kind": "physician"})
    world.setting(setting, True)
    with pytest.raises(Conflict, match="report_form_replaced"):
        write(world, "pharmacy/report.draft", {"record_id": record["record_id"], "recipient_kind": "physician"})

    report_id = old["report_id"]
    paper = homecare_api.read(world.db, "pharmacy/report-document", {"id": str(report_id)}, registry=REGISTRY)["document"]
    confirmed = write(world, "pharmacy/report.confirm", {"id": report_id, "expected_version": old["version"],
                                                        "expected_digest": paper["digest"]})
    provided = write(world, "pharmacy/report.provided", {"id": report_id, "expected_version": confirmed["version"],
                                                         "values": {"provided_on": TODAY, "provided_method": "fax"}})
    assert provided["provided_on"] == TODAY
    summary, = homecare_api.read(world.db, "pharmacy/reports", {"patient_id": str(world.pid), "summary": "1"},
                                 registry=REGISTRY)["reports"]
    assert (summary["report_id"], summary["status"], summary["provided_on"], summary["provided_method"]) == (
        report_id, "confirmed", TODAY, "fax")
    prior = homecare_api.read(world.db, "pharmacy/report-document",
                              {"id": str(report_id), "patient_id": str(world.pid), "version": str(summary["version"])},
                              registry=REGISTRY)["document"]
    assert prior["visit"]["visit_id"] == record["visit_id"] and prior["html"]

    blocked = write(world, prepare_op, request)
    assert blocked["old_reports"] == [{"report_id": report_id, "recipient_kind": "physician", "status": "confirmed"}]
    assert blocked["results"] == []
    assert count(world) == 0
    request["seen_old_reports"] = [report_id]
    made = write(world, prepare_op, request)
    assert states(made) == {"physician": "created", "caremanager": "created"}

    world.setting(setting, False)
    with pytest.raises(Conflict, match="report_form_disabled"):
        write(world, prepare_op, request)
    document_id = made["results"][0]["document_id"]
    shown = homecare_api.read(world.db, "document", {"id": str(document_id)}, registry=REGISTRY)["record"]
    assert write(world, "document.confirm", {"id": document_id, "expected_version": shown["version"],
                                             "expected_digest": shown["digest"]})["status"] == "confirmed"


def test_a_recipient_without_a_current_link_opens_no_report_document(world):
    record = done_record(world)
    recipients = [both(world)[0], {"organization_id": world.manager, "contact_id": None, "relation": "caremanager"}]

    with pytest.raises(ContextError, match="unlinked_recipient"):
        prepare(world, record, recipients)

    assert count(world) == 0


def test_cancelled_and_same_day_visits_do_not_become_report_evidence(world):
    cancelled = world.visit(VISIT_DAY, status="cancelled")
    world.record(cancelled)
    with pytest.raises(Conflict, match="visit_not_done"):
        world.generate(world.open(cancelled))

    first = world.visit("2026-12-11", start_time="09:00")
    world.record(first)
    second = world.visit("2026-12-11", start_time="11:00")
    world.record(second)

    assert visit_report.visit_prescriptions(world.db, world.pid, "2026-12-11") == {
        "state": "none", "previous_visit_on": None, "prescription_ids": []}


def test_a_held_excerpt_is_not_used_until_adopted_and_a_record_correction_restores_the_full_text(world):
    original, held = "合成の見出し\n合成の説明。用紙を整理。", "合成の説明。"
    _, record, document = drafted(world, "caremanager", guidance=original)
    job = pipeline.begin(world.db, REGISTRY, document["document_id"], actor=world.pharmacist, today=TODAY)
    result = pipeline.complete(
        world.db, REGISTRY, job, actor=world.pharmacist, allowed=None, suggest=True, today=TODAY,
        ask=lambda data: visit_report.shorten.accept(data, {"guidance": [2], "consultation": [], "points": []}))

    assert result["held"] == {"guidance_excerpt": {"value": held, "reason": "unmarked_line"}}
    assert result["held_sources"] == {"guidance_excerpt": original}
    assert result["document"]["values"]["guidance"] == original

    world.save(document, {"guidance_excerpt": held})
    assert world.generate(document)["values"]["guidance"] == held

    corrected = "家族の話\n合成の説明。用紙を整理。"
    with homecare_store.transaction(world.db):
        records_reports.correct_tx(world.db, record["record_id"], {**RECORD, "guidance": corrected},
                                   reason="合成の理由", expected_version=record["version"], actor=world.pharmacist)
    assert world.generate(document)["values"]["guidance"] == corrected
