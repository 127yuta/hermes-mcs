"""同じ患者の2宛先を作成・点検・出力・提供・元記録の訂正まで追う（#1415 6・7）。"""
from dataclasses import replace

import pytest

import homecare_api
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_document_review as review
import homecare_store
import pharmacy_checklist as checklist
import pharmacy_checklist_rows as proposals
import pharmacy_report_review as report_review
import pharmacy_report_shorten as shorten
import pharmacy_visit_report_set as report_set
from homecare_document_context import ContextError
from homecare_store import Conflict
from test_pharmacy_visit_report import REGISTRY, TODAY, VISIT_DAY, corrected_guidance
from test_pharmacy_visit_report_set import both, document_of, prepare, states, succeed, transfer, world as world


def _entry(world, doc):
    checked = review.read(world.db, REGISTRY, doc["document_id"], doc["confirmed_version"])
    assert not checked["issues"]
    return {"id": doc["document_id"], "confirmed_version": doc["confirmed_version"],
            "expected_version": doc["version"], "expected_digest": doc["digest"], "expected_check": checked["digest"]}


def _bundle(world, entries):
    return homecare_api.write(world.db, "document.output-bundle", {"actor": world.pharmacist, "documents": entries},
                              registry=REGISTRY, allowed=None)["records"]


def _status(world):
    rows = homecare_api.read(world.db, "pharmacy/report-status", {"from": VISIT_DAY, "to": VISIT_DAY},
                             registry=REGISTRY)["items"]
    assert len(rows) == 2 and all(row["patient_id"] == world.pid for row in rows)
    return {row["recipient_kind"]: row for row in rows}


def _correction(world, doc):
    with homecare_store.transaction(world.db):
        return lifecycle.start_correction_tx(world.db, REGISTRY, doc["document_id"], "合成の訂正",
                                             expected_version=doc["version"], actor=world.pharmacist, today=TODAY)


def test_retry_then_stop_a_rule_and_change_one_report_before_output(world, monkeypatch):
    monkeypatch.setattr(report_set.visits, "site_today", lambda: TODAY)
    monkeypatch.setattr(report_review.pharmacy_drug_search, "config", lambda: {})
    world.coverage()
    visit = world.visit()
    full = "合成の説明。用紙を整理。"
    record = world.record(visit, guidance=full)
    begin = report_set.pipeline.begin

    def refuse_once(*args, **kwargs):
        monkeypatch.setattr(report_set.pipeline, "begin", begin)
        raise ContextError("evidence_missing")

    monkeypatch.setattr(report_set.pipeline, "begin", refuse_once)
    failed = prepare(world, record)
    assert states(failed) == {"physician": "failed", "caremanager": "created"}
    again = prepare(world, record)
    assert states(again) == {"physician": "regenerated", "caremanager": "kept"}
    doctor, manager = [world.get({"document_id": document_of(again, key)}) for key in ("physician", "caremanager")]
    assert manager["document_id"] == document_of(failed, "caremanager")
    assert doctor["visit_id"] == manager["visit_id"] == visit["visit_id"]
    assert doctor["values"]["guidance"] == manager["values"]["guidance"] == full
    world.save(manager, {"guidance_excerpt": "合成の説明。"})
    short = world.generate(manager)
    assert short["values"]["guidance"] == "合成の説明。"
    for item in ("consultation", "points"):
        assert short["values"][item] == manager["values"][item] == doctor["values"][item]
    assert world.get(doctor)["values"]["guidance"] == full

    row = replace(next(r for r in proposals.ROWS if r.code == "K2"), effective_from="2026-01-01")
    monkeypatch.setattr(proposals, "ROWS", (row,))
    key = dict(code=row.code, edition=row.edition, row_digest=checklist.digest(row))
    auth = dict(actor=world.pharmacist, staff_id=world.pharmacist, registry=REGISTRY)
    saved = checklist.decide(world.db, dict(key, state="approved", expected_decision_id=0,
                                            effective_from=row.effective_from), **auth)
    draft = review.read(world.db, REGISTRY, short["document_id"])
    assert not draft.get("checklist_rows") and any("確定後" in note for note in draft["notices"])
    doctor = world.confirm(doctor)
    needs_answer = review.read(world.db, REGISTRY, doctor["document_id"], 1)
    assert any(issue["row"] == "K2" for issue in needs_answer["issues"])
    with pytest.raises(ValueError, match="check_required"):
        review.receipt(needs_answer, needs_answer["digest"], None)
    manager = world.confirm(short)
    before = [_entry(world, doc) for doc in (doctor, manager)]
    checklist.decide(world.db, dict(key, state="stopped", expected_decision_id=saved["decision_id"]), **auth)
    with pytest.raises(Conflict, match="version_conflict"):
        _bundle(world, before)
    assert world.db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 0
    checked = [_entry(world, doc) for doc in (doctor, manager)]
    manager = world.confirm(_correction(world, manager))
    with pytest.raises(Conflict, match="version_conflict") as stale:
        _bundle(world, checked)
    assert stale.value.batch_index == 2
    assert world.db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 0
    assert len(_bundle(world, [_entry(world, doc) for doc in (doctor, manager)])) == 2
    for _ in range(2):
        with homecare_store.transaction(world.db):
            delivery.provide_tx(world.db, REGISTRY, doctor["document_id"], 1, {"method": "hand", "provided_on": TODAY},
                                expected_version=doctor["version"], actor=world.clerk)
    assert world.db.execute("SELECT count(*) FROM document_provisions").fetchone()[0] == 1
    for step in ("provided", "corrected"):
        if step == "corrected":
            corrected_guidance(world, record, full + "合成の追記。")
        status = _status(world)
        assert status["physician"]["provided_on"] == TODAY and not status["caremanager"]["provided_on"]
        assert status["caremanager"]["confirmed_version"] == 2
    correcting = _correction(world, manager)
    assert world.generate(correcting)["values"]["guidance"] == full + "合成の追記。"
    assert world.db.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 3


def test_recipient_change_before_generation_does_not_transfer_a_suggestion(world):
    original = {"guidance": "合成の説明。用紙を整理。", "consultation": "合成。合成。", "points": "次回に確認。別紙あり。"}
    record = world.record(world.visit(), **original)
    recipients = both(world)
    made = prepare(world, record, recipients)
    did = document_of(made, "caremanager")
    job = report_set.pipeline.begin(world.db, REGISTRY, did, actor=world.pharmacist, today=TODAY)

    def ask(data):
        assert data == original
        answer = shorten.accept(data, {"guidance": [1], "consultation": [1], "points": [77]})
        assert answer["dropped"] == {"points": "invalid_selection"}
        return answer

    proposed = report_set.pipeline.complete(world.db, REGISTRY, job, actor=world.pharmacist, today=TODAY,
                                            allowed=None, suggest=True, ask=ask)
    assert proposed["candidates"] == {"guidance_excerpt": "合成の説明。"}
    assert proposed["held"]["consultation_excerpt"]["reason"] == "ambiguous_source"
    doc = proposed["document"]
    assert all(doc["values"][item] == text for item, text in original.items())
    version = doc["version"]
    succeed(world, world.manager)
    with pytest.raises(ContextError, match="unlinked_recipient"):
        prepare(world, record, recipients)
    assert world.get(doc)["version"] == version
    doctor, successor = both(world)
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    previous = next(r["document"] for r in shown["recipients"] if r["relation"] == "caremanager")
    assert states(prepare(world, record, [doctor, transfer(successor, previous)])) == {
        "physician": "kept", "caremanager": "regenerated"}
    with pytest.raises(Conflict, match="version_conflict"), homecare_store.transaction(world.db):
        report_set.documents.save_draft_tx(world.db, REGISTRY, did, proposed["candidates"], actor=world.pharmacist,
                                           expected_version=version)
    for _ in range(2):
        regenerated = world.generate(doc)
        assert all(regenerated["values"][item] == text for item, text in original.items())
