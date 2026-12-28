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
from test_pharmacy_dispensing import checks, create, step, write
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


def _legacy_digest(rx):
    fields = ["issued_on", "prescription_kind", "institution", "department", "prescriber", "lines", "prep_groups", "mixes"]
    if rx.get("instructions"):
        fields.append("instructions")
    content = [rx[key] for key in fields]
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.parametrize("legacy", [False, True])
def test_paper_only_corrections_recheck_the_original_set_and_keep_its_audit(world, monkeypatch, legacy):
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
    with monkeypatch.context() as previous:
        if legacy:
            previous.setattr(dispensing, "content_digest", _legacy_digest)
        audit = step(db, w.clerk, entered)
    started = pharmacy_api.read(db, "dispensing.order", {"id": audit["order_id"]})["record"]
    assert not started["changed"] and not started["stale"]
    assert started["current_digest"] == dispensing.content_digest(original)
    assert (started["content_digest"] != started["current_digest"]) is legacy
    stapling = step(db, w.pharmacist, audit, checks=checks(w.clerk))
    ready = step(db, w.clerk, step(db, w.clerk, stapling))
    assert ready["ready"] and ready["content_digest"] == started["content_digest"]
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
    assert restarted["content_digest"] == dispensing.content_digest(current)
    assert restarted["events"][:-1] == ready["events"]


def test_legacy_work_compares_each_order_to_its_own_paper_edition(world, monkeypatch):
    w, db = world, world.db
    original = _save(w, instructions=[_processing(w, confirmed=True)])
    no_paper = step(db, w.clerk, create(db, w.clerk, original))
    first = _save(w, original, paper_origin={"split": {"current": 1, "total": 3}})
    revised = _save(w, first, paper_origin={"split": {"current": 2, "total": 3}})
    working = _save(w, revised, note="合成の受付メモ")
    with monkeypatch.context() as previous:
        previous.setattr(dispensing, "content_digest", _legacy_digest)
        started = step(db, w.clerk, create(db, w.clerk, working, kind="partial"))
    assert started["content_digest"] == no_paper["content_digest"]
    assert started["content_version"] > revised["paper_origin"]["version"]
    expiry = _save(w, working, paper_origin={**revised["paper_origin"], "expires_on": "2026-12-25"})
    orders = dispensing.for_prescription(db, expiry)
    assert [row["changed"] for row in orders] == [True, False]
    bulk = [{"prescription_id": row["prescription_id"], "content_version": row["content_version"],
             "prescription_digest": row["content_digest"], "current_version": expiry["version"]} for row in orders]
    dispensing.attach_content_changes(db, bulk, "prescription_id", "content_version")
    assert [row["content_changed"] for row in bulk] == [True, False]
    restored = _save(w, expiry, paper_origin=first["paper_origin"])
    assert all(row["changed"] for row in dispensing.for_prescription(db, restored))
    amended = _save(w, restored, paper_origin=revised["paper_origin"], instructions=[])
    assert all(row["changed"] for row in dispensing.for_prescription(db, amended))


def test_cancelled_orders_read_each_sealed_instruction_edition_only_once(world):
    w, db = world, world.db
    rx = _save(w, instructions=[_processing(w, confirmed=True)], lines=[line(days=7, started_on=VISIT_DAY)])

    def measure(current):
        statements = []
        db.set_trace_callback(lambda sql: statements.append(" ".join(sql.split())))
        try:
            orders = dispensing.for_prescription(db, current)
        finally:
            db.set_trace_callback(None)
        assert all(row["status"] == "cancelled" for row in orders)
        reads = sum("FROM requested JOIN pharmacy_instruction_versions" in sql for sql in statements)
        return orders, len(statements), reads

    for index in range(5):
        started = step(db, w.clerk, create(db, w.clerk, rx))
        write(db, w.pharmacist, "cancel", id=started["order_id"], expected_version=started["version"], reason="合成の取消")
        rx = prescriptions.confirm_periods(db, rx["prescription_id"], expected_version=rx["version"],
                                           actor=w.pharmacist, registry=REGISTRY)
        if index == 0:
            _, single_count, reads = measure(rx)
            assert reads == 0
    orders, count, reads = measure(rx)
    assert len(orders) == 5 and count == single_count and reads == 0
    assert all(not row["instruction_summary"]["items"] for row in orders)
    revised = _save(w, rx, instructions=[_processing(w, "divide", confirmed=True)])
    orders, count, reads = measure(revised)
    assert len(orders) == 5 and count == single_count + 2 and reads == 1
    assert all(row["instruction_summary"]["items"][0]["changed_axes"] == ["method"] for row in orders)


def test_board_compares_each_orders_working_edition_including_removed_instructions(world):
    w, db = world, world.db
    rx = _save(w, instructions=[_processing(w, confirmed=True)])
    assert dispensing.content_digest(rx) == _legacy_digest(rx)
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


def test_missing_target_keeps_the_current_check_visible_only_to_the_staff_member(world):
    w, db = world, world.db
    homecare_links.link(db, w.pid, 11, actor=w.pharmacist)
    record = w.record(w.visit())
    visit = w.visit("2026-12-11", "planned")
    with transaction(db):
        report = reports.draft_report_tx(db, REGISTRY, record["record_id"], "physician",
                                         recipient="合成診療所", actor=w.pharmacist)
        report = reports.confirm_report_tx(db, REGISTRY, report["report_id"], expected_version=report["version"],
                                           actor=w.pharmacist)

    def read(route, params, allowed=11):
        return pharmacy_api.read(db, route, params, registry=REGISTRY, allowed={allowed})

    selected = {"id": report["report_id"], "patient_id": w.pid, "version": report["version"]}
    saved = read("report-document", selected)["document"]
    pack = {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": [{"scope": "line", "number": 1}], "value": {"method": "one_pack"}}
    _save(w, issued_on="2026-12-08", instructions=[pack])
    check = {**_processing(w), "targets": [{"scope": "line", "number": 2}]}
    current = _save(w, lines=[line(days=7), line("合成薬B", 2, days=7, drug_code="690000002")],
                    instructions=[pack, check])
    with transaction(db):
        db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                   (current["prescription_id"],))
    day = {"from": VISIT_DAY, "to": VISIT_DAY}
    run = read("visit-run", {"patient": w.pid, "visit": visit["visit_id"]})["instruction_summary"]
    row, = read("report-status", day)["items"]
    doc = read("report-document", selected)["document"]
    context = doc.pop("instruction_summary")
    assert doc == saved and row["instruction_summary"]["report"] == context["report"]
    assert run["visit_sheet"] == context["visit_sheet"] and context["report"]["has_unconfirmed"]
    for key in ("visit_sheet", "report"):
        items = context[key]["items"]
        assert [x["reason"] for x in items] == ["processing_unconfirmed", "missing_target"]
        assert all(not x["targets"] for x in items)
    assert "合成の内部メモ" not in str(context) and not context["has_changes"]
    assert read("report-status", day, 12)["items"] == []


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
