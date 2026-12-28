"""紙の訂正と版付きの追加指示を、調剤・訪問・報告の実際の読取経路で確認する。"""
from copy import deepcopy
import hashlib
import json

import pytest

import homecare_document_delivery as delivery
import homecare_links
from homecare_store import Conflict, transaction
import homecare_visits
import pharmacy_api
import pharmacy_dispensing as dispensing
import pharmacy_jahis_rx
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as reports
from rx_testkit import line
from test_pharmacy_dispensing import checks, create, step
from test_pharmacy_jahis_rx import HEAD, RP, raw
from test_pharmacy_visit_report import REGISTRY, TODAY, VISIT_DAY, drafted, world as world


def _save(w, before=None, **values):
    db, actor = w.db, w.pharmacist
    if before is None:
        data = {"patient_id": w.pid, "institution": "合成診療所", "prescription_kind": "regular",
                "issued_on": VISIT_DAY, "lines": [line(days=7)], **values}
        preview = prescriptions.draft(db, data)
        return prescriptions.create(db, data, actor=actor, expected_digest=preview["digest"])
    key, version = before["prescription_id"], before["version"]
    preview = prescriptions.draft(db, values, prescription_id=key, expected_version=version)
    return prescriptions.update(db, key, values, expected_version=version, actor=actor,
                                expected_digest=preview["digest"])


def _processing(w, method="crush", *, confirmed=False):
    confirmation = {"status": "unconfirmed"}
    if confirmed:
        confirmation = {"status": "confirmed", "evidence_version": "合成資料1", "evidence_date": VISIT_DAY,
                        "confirmed_by": w.pharmacist}
    return {"kind": "processing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": [{"scope": "line", "number": 1}],
            "value": {"method": method, "confirmation": confirmation, "note": "合成の内部メモ"}}


def test_paper_only_corrections_recheck_the_original_set_and_keep_its_audit(world):
    w, db = world, world.db
    parsed = pharmacy_jahis_rx.parse_rx(raw([
        *HEAD, "52,5081224", "63,3,1", "101,1,1,,42", "102,1,14,42", RP[1],
        "201,1,1,1,2,690000011,合成先発錠５ｍｇ,2,1,錠", "281,1,1,1,3,後発品変更不可,",
    ]))
    original = _save(w, issued_on="2026-12-17", paper_origin=paper.extract_paper_origin(parsed),
                     lines=[line("合成先発錠５ｍｇ", amount="2", days=14, drug_code="690000011",
                                 usage="１日２回朝夕食後　服用", code="1012040400000000")])
    key = original["prescription_id"]
    with transaction(db):
        entered = dispensing.from_registration_tx(db, original, w.clerk)
    assert not entered["changed"] and entered["content_digest"] is None
    audit = step(db, w.clerk, entered)
    stapling = step(db, w.pharmacist, audit, checks=checks(w.clerk))
    ready = step(db, w.clerk, step(db, w.clerk, stapling))
    assert ready["ready"] and ready["content_digest"] == dispensing.content_digest(original)
    current = original
    for case in ("expiry", "restriction", "restore", "split", "restore", "quantity"):
        revised = deepcopy(original["paper_origin"])
        if case == "expiry":
            revised["expires_on"] = "2026-12-25"
        elif case == "restriction":
            revised["lines"][0]["change_restrictions"] = ["strength_prohibited"]
        elif case == "split":
            revised["split"]["current"] = 2
        elif case == "quantity":
            revised["lines"][0]["split_current"] = 10
        current = _save(w, current, paper_origin=revised)
        changed = case not in ("expiry", "restore")
        assert current["lines"] == original["lines"]
        detail = pharmacy_api.read(db, "dispensing.order", {"id": ready["order_id"]})["record"]
        board = pharmacy_api.read(db, "dispensing.board", {"status": "open"})["items"]
        assert detail["changed"] is changed and detail["ready"] is (not changed)
        assert [row["order_id"] for row in board] == ([ready["order_id"]] if changed else [])
        assert detail["content_digest"] == ready["content_digest"] and detail["events"] == ready["events"]
        bulk = {"prescription_id": key, "prescription_digest": ready["content_digest"],
                "content_version": ready["content_version"], "current_version": current["version"]}
        dispensing.attach_content_changes(db, [bulk], "prescription_id", "content_version")
        assert bulk["content_changed"] is changed
    assert paper.original_paper_origin(db, key) == original["paper_origin"]
    with pytest.raises(Conflict, match="version_conflict"):
        step(db, w.pharmacist, detail, "restart", expected_digest=ready["content_digest"])
    restarted = step(db, w.pharmacist, detail, "restart", expected_digest=detail["current_digest"])
    assert not restarted["stale"] and restarted["step"] == "input"
    assert restarted["events"][:-1] == ready["events"]


def test_board_compares_each_orders_working_edition_including_removed_instructions(world):
    w, db = world, world.db
    rx = _save(w, instructions=[_processing(w, confirmed=True)])
    legacy = [rx[key] for key in ("issued_on", "prescription_kind", "institution", "department",
                                  "prescriber", "lines", "prep_groups", "mixes", "instructions")]
    assert dispensing.content_digest(rx) == hashlib.sha256(
        json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    started = step(db, w.clerk, create(db, w.clerk, rx))
    assert not started["instruction_summary"]["items"]
    revised = _save(w, rx, instructions=[_processing(w, "divide", confirmed=True)])
    other = step(db, w.clerk, create(db, w.clerk, revised, kind="partial"))
    board = pharmacy_api.read(db, "dispensing.board", {})["items"]
    rows = {row["order_id"]: row for row in board}
    assert rows[started["order_id"]]["instruction_summary"]["items"][0]["changed_axes"] == ["method"]
    assert rows[other["order_id"]]["instruction_summary"]["items"] == []
    removed = _save(w, revised, instructions=[])
    for order in dispensing.for_prescription(db, removed):
        assert order["changed"] and not order["blocked_reasons"]
        item, = order["instruction_summary"]["items"]
        assert item["reason"] == "prescribed_only" and item["targets"] == rx["instructions"][0]["targets"]


def test_scoped_visit_and_reports_show_only_review_context_without_rewriting_a_confirmed_paper(world):
    w, db = world, world.db
    homecare_links.link(db, w.pid, 11, actor=w.pharmacist)
    done = w.visit()
    record = w.record(done)
    planned = w.visit("2026-12-11", "planned")
    with transaction(db):
        report = reports.draft_report_tx(db, REGISTRY, record["record_id"], "physician",
                                         recipient="合成診療所", actor=w.pharmacist)
        report = reports.confirm_report_tx(db, REGISTRY, report["report_id"], expected_version=report["version"],
                                           actor=w.pharmacist)
    selected = {"id": report["report_id"], "patient_id": w.pid, "version": report["version"]}
    day = {"from": VISIT_DAY, "to": VISIT_DAY}
    params = {"patient": w.pid, "visit": planned["visit_id"]}

    def read(route, query, allowed=11):
        return pharmacy_api.read(db, route, query, registry=REGISTRY, allowed={allowed})

    saved = read("report-document", selected)["document"]
    assert "instruction_summary" not in saved and "instruction_summary" not in read("visit-run", params)
    w.rx("2026-12-08", institution="別の合成医院")
    current = _save(w, instructions=[_processing(w)])
    future = _save(w, issued_on="2026-12-12")
    assert current["prescription_id"] != future["prescription_id"]
    visit = read("visit-run", params)["instruction_summary"]
    row, = read("report-status", day)["items"]
    summary = row["instruction_summary"]
    live = read("report-document", selected)["document"]
    context = live.pop("instruction_summary")
    assert live == saved
    assert "instruction_summary" not in read("report-document", {"id": report["report_id"]})["document"]
    assert "report" not in visit and "visit_sheet" not in summary
    for projection, part in ((visit, "visit_sheet"), (summary, "report")):
        assert projection["prescription_id"] == current["prescription_id"]
        assert projection["prescription_version"] == 1 and projection["previous_prescription_id"] is None
        assert projection[part] == context[part]
        item, = projection[part]["items"]
        assert item["unconfirmed"] and item["targets"] == [{"scope": "line", "number": 1}]
        assert "合成の内部メモ" not in json.dumps(projection, ensure_ascii=False)
    assert read("report-status", day, 12)["items"] == []
    with pytest.raises(ValueError, match="project_not_allowed"):
        read("visit-run", params, 12)
    prescriptions.void(db, current["prescription_id"], "entry_error", "合成の取消", expected_version=1, actor=w.pharmacist)
    assert "instruction_summary" not in read("visit-run", params)
    assert "instruction_summary" not in read("report-status", day)["items"][0]
    assert read("report-document", selected)["document"] == saved


def test_same_source_changes_are_staff_context_only_after_provision(world, monkeypatch):
    w, db = world, world.db
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    visit, _, draft = drafted(w)
    document = w.confirm(draft)
    key = document["document_id"]
    with transaction(db):
        delivery.provide_tx(db, REGISTRY, key, 1, {"method": "hand", "provided_on": TODAY},
                            expected_version=document["version"], actor=w.clerk)

    def status(**params):
        row, = pharmacy_api.read(db, "report-status", {"from": VISIT_DAY, "to": VISIT_DAY, **params},
                                 registry=REGISTRY)["items"]
        return row

    def frozen():
        return tuple(db.execute("SELECT values_json,binding_json,header_json,digest FROM document_versions "
                                "WHERE document_id=? AND confirmed_version=1", (key,)).fetchone())

    saved, provided = frozen(), status()
    assert provided["state"] == "provided" and "instruction_summary" not in provided
    before = _save(w, issued_on="2026-12-07", instructions=[_processing(w, confirmed=True)])
    w.rx("2026-12-08", institution="別の合成医院")
    current = _save(w, instructions=[_processing(w, "divide", confirmed=True)])
    after = status()
    context = after.pop("instruction_summary")
    assert context["prescription_id"] == current["prescription_id"]
    assert context["previous_prescription_id"] == before["prescription_id"]
    assert context["previous_prescription_version"] == before["version"]
    item, = context["report"]["items"]
    assert item["changed_axes"] == ["method"] and not item["unconfirmed"]
    assert after == provided and frozen() == saved
    assert "instruction_summary" not in status(patient_id=w.pid, visit_id=visit["visit_id"])
