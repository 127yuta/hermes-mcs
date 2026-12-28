"""R09。合成印刷と同じ原本をQ20の写真受付から登録し、訂正・再照合後の履歴と件数を確かめる。"""
from contextlib import closing
from copy import deepcopy
import socket
import urllib.request

import pytest

from homecare_document_contract import ContractError
from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_read_session as session
import pharmacy_records_reports as reports
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line
from scripts.development import check_pharmacy_qr as qr
from test_pharmacy_dispensing import checks, step
import test_pharmacy_q20_e2e as q20
from test_pharmacy_read_register import key
from test_pharmacy_read_session import setting
from test_pharmacy_visit_report import RECORD

world = q20.world
_PAIRS = [{"source_position": 1, "prescription_position": 1}]
# 処方・調剤資料・調剤作業の総数。読取コード数、原指示の版数、処方の版数とは別。
_COUNTS = {"scan": (0, 0, 0), "hold": (0, 1, 0), "paper": (1, 0, 1), "linked": (1, 1, 1),
           "corrected": (1, 1, 1), "relinked": (1, 1, 1)}
# 原指示、2欄を訂正した処方、手帳の調剤結果。生成用レコードや読取結果から作らない。
_ORIGINAL = origin.Line("合成先発錠５ｍｇ", "690000011", "2", 14)
_CORRECTED = origin.Line("合成先発錠５ｍｇ", "690000011", "3", 10)
_DISPENSED = origin.Line("合成後発錠５ｍｇ", "690000012", "2", 10)


@pytest.fixture(autouse=True)
def no_external_calls(monkeypatch):
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(1)
        raise AssertionError("外部通信を試みた")

    for module, name in ((urllib.request, "urlopen"), (urllib.request.OpenerDirector, "open"),
                         (socket, "create_connection"), (socket.socket, "connect"), (socket.socket, "connect_ex"),
                         (socket.socket, "sendto")):
        monkeypatch.setattr(module, name, refuse)
    yield
    assert len(attempts) == 0


def _assert_counts(w, stage):
    db = w["db"]
    prescriptions, sources, orders = _COUNTS[stage]
    assert q20._counts(db) == {"prescriptions": prescriptions, "sources": sources, "orders": orders,
                               "mappings": 0, "stats": 0}
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.prescription.create'").fetchone()[0] == prescriptions
    for table in ("pharmacy_prescriptions", "pharmacy_dispensing_sources", "pharmacy_dispensing_orders"):
        assert db.execute(f"SELECT count(*) FROM {table} WHERE patient_id<>?", (w["patient"],)).fetchone()[0] == 0


def _photo(w, monkeypatch, *payloads, draft_count=None):
    status, result = q20._binary_post_scan(w, payloads, monkeypatch)
    assert status == 200 and result["reason"] == "complete" and result["patient"] == "match"
    assert len(result["drafts"]) == (len(payloads) if draft_count is None else draft_count)
    assert q20._write(w, "prescription.scan-start", {
        "patient_id": w["patient"], "scan_id": result["scan_id"],
        "read_ids": [d["read_id"] for d in result["drafts"]]})["ok"]
    return {d["source_kind"]: d for d in result["drafts"]}


def _paper_body(w, draft):
    record = draft["record"]
    assert record["issued_on"] == "2026-12-17" and draft["dispensed_on"] is None
    values = {k: deepcopy(record[k]) for k in ("issued_on", "institution", "department", "prescriber", "lines")}
    values["patient_id"] = w["patient"]
    return {"values": values, "expected_patient_version": 1,
            "read": {"id": draft["read_id"], "row_ids": list(range(1, len(values["lines"]) + 1)), "excluded": []}}


def _reconcile(w, **fields):
    request = {"patient_id": w["patient"], "expected_patient_version": 1, **fields}
    preview = q20._write(w, "prescription.reconcile-preview", request)
    return q20._write(w, "prescription.reconcile",
                      {**request, "request_key": key(), "expected_digest": preview["digest"]})["record"]


def _register(w, body, *, new_book=False):
    preview = q20._write(w, "prescription.preview", body)
    assert preview["header"]["issued_on_basis"] == "rx_51"
    assert preview["three_layer"]["workflow"]["projected_counts"] == {
        "prescriptions": 1, "orders": 1, "dispensing_documents": int(new_book)}
    _assert_counts(w, "hold" if "read_source_id" in body.get("dispensing_link", {}) else "scan")
    request = {**body, "expected_digest": preview["digest"], "request_key": key()}
    # 別接続が保存した直後に応答を失ったとき、元の接続で再送しても1受付だけ。
    with closing(kit.connect(w["path"])) as other:
        saved = q20._write(w, "prescription.create", request, db=other)
    before = w["db"].total_changes
    replay = q20._write(w, "prescription.create", request)
    assert replay["record"]["prescription_id"] == saved["record"]["prescription_id"]
    assert w["db"].total_changes == before
    _assert_counts(w, "linked" if "dispensing_link" in body else "paper")
    return saved


def _detail(w, rid):
    with closing(kit.connect(w["path"])) as db:
        item, = q20._read(w, "prescriptions", {"patient": str(w["patient"]), "id": str(rid)}, db=db)["items"]
    assert item["patient_id"] == w["patient"] and item["prescription_id"] == rid
    assert item["issued_on_basis"] == "rx_51" and item["dispensed_on"] is None
    return item


def _assert_layers(view, corrected):
    layers = view["layers"]
    for name, expected in (("paper_origin", _ORIGINAL), ("registered", _CORRECTED if corrected else _ORIGINAL),
                           ("dispensed", _DISPENSED)):
        header = layers[name]["header"]
        row, = layers[name]["lines"]
        assert (header["institution"], header["department"]) == ("合成医療法人 合成病院", "内科")
        assert (row["position"], row["seq"], row["usage"]) == (1, 1, "１日２回朝夕食後　服用")
        assert origin.Line(row["drug_name"], row["drug_code"], row["amount"], row["days"], row["unit"], row["rp_no"]) == expected
        if name == "dispensed":
            assert header["dispensed_on"] == "2026-12-18" and row["quantity_unit"] == "日分"
        else:
            assert header["issued_on"] == "2026-12-17" and header["prescriber"] == "合成 医師"
            assert row["per_day"] == 2 and row["change_restrictions"] == ["strength_prohibited"]
            assert row["origin_key"] == "1:1" and row["supplements"][0]["text"] == "含量規格変更不可"


def _ready_and_report(w):
    db, actor, clerk = w["db"], w["actor"], w["clerk"]
    auditor = kit.staff(db, actor, "合成 監査", ("pharmacy.pharmacist",))["staff_id"]
    order, = pharmacy_api.read(db, "dispensing.board", {})["items"]
    audit = step(db, clerk, order)
    checked = step(db, auditor, audit, checks=checks(clerk))
    ready = step(db, clerk, step(db, clerk, checked))
    assert ready["ready"]
    visit = homecare_visits.create(db, kit.REGISTRY, {
        "patient_id": w["patient"], "staff_id": actor, "kind": "pharmacy.home_visit",
        "visit_date": "2026-12-18", "start_time": "10:00", "status": "done"}, actor=actor)
    with transaction(db):
        rec = reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": w["patient"], **RECORD}, actor=clerk)
        rec = reports.confirm_tx(db, kit.REGISTRY, rec["record_id"], expected_version=rec["version"], actor=actor)
        report = reports.draft_report_tx(db, kit.REGISTRY, rec["record_id"], "physician", recipient="合成診療所", actor=actor)
        report = reports.confirm_report_tx(db, kit.REGISTRY, report["report_id"], expected_version=report["version"], actor=actor)
        reports.record_provided_tx(db, report["report_id"], {"provided_method": "hand", "provided_on": "2026-12-19"},
                                   expected_version=report["version"], actor=clerk)
    return ready, reports.reports_of_patient(db, w["patient"])


@pytest.mark.parametrize("arrival", ["paper", "book", "together", "reverse"])
def test_r09_correct_after_set_and_report_then_reconcile_again(world, monkeypatch, arrival):
    w, db = world, world["db"]
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-20")
    (paper, _), (book, _) = qr.r09_scenario("correction_and_book")["symbols"]
    if arrival == "paper":
        body = _paper_body(w, _photo(w, monkeypatch, paper)["rx"])
    elif arrival == "book":
        draft = _photo(w, monkeypatch, book)["techo"]
        _assert_counts(w, "scan")
        held = _reconcile(w, action="hold", read_id=draft["read_id"])
        assert held["state"] == "pending"
        _assert_counts(w, "hold")
        body = _paper_body(w, _photo(w, monkeypatch, paper)["rx"])
        body["dispensing_link"] = {"read_source_id": held["read_source_id"], "expected_version": 1, "pairs": _PAIRS}
    else:
        both = _photo(w, monkeypatch, *((paper, book) if arrival == "together" else (book, paper)))
        body = _paper_body(w, both["rx"])
        body["dispensing_link"] = {"read_id": both["techo"]["read_id"], "pairs": _PAIRS}
    saved = _register(w, body, new_book=arrival in ("together", "reverse"))
    rx = saved["record"]
    rid = rx["prescription_id"]
    if arrival == "paper":
        draft = _photo(w, monkeypatch, book)["techo"]
        source = _reconcile(w, action="link", read_id=draft["read_id"], prescription_id=rid,
                            prescription_version=1, pairs=_PAIRS)
    else:
        source = saved["dispensing_source"]
    assert source["state"] == "linked" and source["prescription_id"] == rid
    _assert_counts(w, "linked")
    _assert_layers(_detail(w, rid)["three_layer"], corrected=False)
    ready, frozen = _ready_and_report(w)
    assert len(frozen) == 1 and frozen[0]["provided_on"] == "2026-12-19"
    changed = deepcopy(body["values"]["lines"])
    changed[0]["days"] = 10
    changed[0]["dosage"]["amount"] = "3"
    edit = {"id": rid, "expected_version": 1, "values": {
        "lines": changed, "prep_groups": [], "mixes": [], "paper_origin": rx["paper_origin"]}}
    preview = q20._write(w, "prescription.preview", edit)
    assert preview["three_layer"]["recheck_dispensing"]
    revised = q20._write(w, "prescription.update", {**edit, "expected_digest": preview["digest"]})["record"]
    assert revised["version"] == 2 and revised["paper_origin"] == rx["paper_origin"]
    current = pharmacy_api.read(db, "dispensing.order", {"id": ready["order_id"]})["record"]
    assert current["stale"] and not current["ready"] and current["events"] == ready["events"]
    assert reports.reports_of_patient(db, w["patient"]) == frozen
    sid = source["read_source_id"]
    stale = q20._read(w, "dispensing-sources", {"patient": str(w["patient"]), "id": str(sid)})["record"]
    assert stale["state"] == "stale" and stale["versions"][0]["reason"] == "prescription_changed"
    assert stale["versions"][1]["prescription_version"] == 1
    _assert_counts(w, "corrected")
    fields = {"action": "link", "read_source_id": sid, "expected_version": stale["version"],
              "prescription_id": rid, "prescription_version": 2, "pairs": _PAIRS}
    before = db.total_changes
    for denied, reason in (({**w, "actor": w["clerk"]}, "pharmacist_required"),
                           ({**w, "allowed": {12}}, "project_not_allowed")):
        with pytest.raises(ValueError, match=reason):
            _reconcile(denied, **fields)
    assert db.total_changes == before
    relinked = _reconcile(w, **fields)
    assert relinked["state"] == "linked" and relinked["prescription_version"] == 2
    view = _detail(w, rid)["three_layer"]
    _assert_layers(view, corrected=True)
    link, = view["dispensing_sources"]
    assert link["pairs"] == _PAIRS and link["read_source_id"] == sid and link["prescription_version"] == 2
    assert set(view["comparisons"]["registered_vs_dispensed"]["rows"][0]["changed_fields"]) == {"brand", "daily"}
    _assert_counts(w, "relinked")


def _trial_products(codes):
    extra = {"690000010": {"name": "合成点眼液", "unit": "mL", "form_code": "6", "generic_name": "", "generic": False},
             "690000015": {"name": "合成軟膏Ｂ", "unit": "g", "form_code": "6", "generic_name": "", "generic": False}}
    return {**origin.lookup(codes), **{k: v for k, v in extra.items() if k in codes}}


def _no_automatic_records(db):
    for table in ("pharmacy_inquiries", "pharmacy_residual_checks", "pharmacy_residual_items", "pharmacy_visit_records"):
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("scenario", ["paper_quantities", "conflicting_portions"])
def test_r09_each_split_amount_and_target_survives_registration(world, monkeypatch, scenario):
    w = world
    monkeypatch.setattr(products, "_lookup", _trial_products)
    (paper, _), = qr.r09_scenario(scenario)["symbols"]
    draft = _photo(w, monkeypatch, paper)["rx"]
    body = _paper_body(w, draft)
    rows = body["values"]["lines"]
    assert len(rows) == 7
    for row, usage in zip(rows[2:5], ("合成外用", "合成外用", "合成点眼"), strict=True):
        assert not row["direction"]["code"]
        row["direction"].update(code="0X0XXXXXXXXX0000", edition="20251101")
        row["usage"] = usage
    conflict = scenario == "conflicting_portions"
    if conflict:
        assert any(c["kind"] == "portions" and c["line"] == 1 and c["reason"] == "sum_mismatch" for c in draft["checks"])
        assert not rows[0]["dosage"]["amount"] and not rows[0]["dosage"]["portions"]
        rows[0]["dosage"]["amount"] = "2"
        with pytest.raises(InvalidFields) as blocked:
            q20._write(w, "prescription.preview", body)
        assert blocked.value.fields == ["lines.1.dosage.portions"]
        _assert_counts(w, "scan")
        rows[0]["dosage"]["portions"] = ["1.5", "0.5"]  # 原本を再確認して補う。読取時点の矛盾は原指示に残す。
    saved = _register(w, body)["record"]
    item = _detail(w, saved["prescription_id"])
    paper = item["paper_origin"]
    assert paper["split"] == {"current": 1, "total": 3} and paper["expires_on"] == "2026-12-20"
    assert paper["residual_instruction"] == "reduce_inform"
    assert paper["lines"][0]["portions"] == (["1.5", "1.5"] if conflict else ["1.5", "0.5"])
    assert (paper["lines"][1]["single"], paper["lines"][4]["conversion"]) == ("1/2", "250")
    assert [(r["rp_no"], r["seq"], r["amount"], r["unit"], r["split_current"], r["split_total"])
            for r in paper["lines"]] == [
        (1, 1, "2", "錠", 14, 42), (1, 2, "1", "錠", 14, 42), (2, 1, "10", "g", 2, 6),
        (3, 1, "20", "g", 1, 3), (4, 1, "3", "容器", 1, 3), (5, 1, "2", "錠", 14, 42), (6, 1, "1", "錠", 14, 42)]
    expected = [
        _ORIGINAL, origin.Line("合成薬B錠５ｍｇ", "690000002", "1", 14),
        origin.Line("合成軟膏", "690000013", "20", None, "g", 2),
        origin.Line("合成軟膏Ｂ", "690000015", "20", None, "g", 3),
        origin.Line("合成点眼液", "690000010", "3", None, "容器", 4),
        origin.Line("合成薬A錠５ｍｇ", "690000001", "2", 14, "錠", 5),
        origin.Line("合成薬A錠５ｍｇ", "690000001", "1", 14, "錠", 6)]
    displayed = item["three_layer"]["layers"]["registered"]["lines"]
    assert [r["origin_key"] for r in displayed] == ["1:1", "1:2", "2:1", "3:1", "4:1", "5:1", "6:1"]
    for lines in (item["lines"], displayed):
        assert [origin.Line(r["drug_name"], r["drug_code"], r.get("dosage", r)["amount"], r["days"],
                            r.get("dosage", r)["unit"], r["rp_no"]) for r in lines] == expected
        assert [r["per_day"] for r in lines] == [2, 2, None, None, None, 1, 1]
        assert [r["usage"] for r in lines[-2:]] == ["１日１回朝食後　服用", "１日１回夕食後　服用"]
        doses = [r.get("dosage", r) for r in lines]
        assert doses[0]["portions"] == ["1.5", "0.5"] and doses[1]["single"] == "1/2"
        assert (doses[4]["conversion"], doses[4]["standard_unit"]) == ("250", "mL")
    assert [r["change_restrictions"] for r in displayed] == [["generic_prohibited"], [], [], [], [], [], []]
    _no_automatic_records(w["db"])


def test_r09_no_partial_acceptance_then_reread_one_copy(world, monkeypatch):
    w = world
    valid, unknown = [p for p, _ in qr.r09_scenario("mixed_versions")["symbols"]]
    _, (ticket, _) = qr.r09_scenario("unsupported_10_82")["symbols"]
    (paper, _), (book, _) = qr.r09_scenario("correction_and_book")["symbols"]
    assert b"62,2" in valid and b"62,2" in unknown
    for payloads, reason in (((valid, unknown), "unsupported_version"), ((ticket,), "malformed"),
                             ((paper, book.replace(b"S300101", b"S300102")), "patient_mismatch")):
        status, result = q20._binary_post_scan(w, payloads, monkeypatch)
        assert status == 200 and result["reason"] == reason and not result["drafts"]
        _assert_counts(w, "scan")
    copies = [p for p, _ in qr.r09_scenario("duplicate_paper")["symbols"]]
    assert copies == [valid, valid]
    draft = _photo(w, monkeypatch, *copies, draft_count=1)["rx"]
    assert any(c["kind"] == "residual" and c["instruction"] == "reduce_inform" for c in draft["checks"])
    rx = _register(w, _paper_body(w, draft))["record"]
    assert _detail(w, rx["prescription_id"])["paper_origin"]["residual_instruction"] == "reduce_inform"
    _no_automatic_records(w["db"])


def test_r09_missing_head_discard_disable_and_enter_from_paper(world, monkeypatch):
    w = world
    (paper, _), (book, _) = qr.r09_scenario("correction_and_book")["symbols"]
    symbols = origin.joined(paper)
    request = {"patient_id": w["patient"], "symbols": [symbols[1]], "unreadable": 0}
    waiting = q20._write(w, "prescription.scan", request)
    assert waiting["needs_head"] and not waiting["drafts"]
    assert q20._write(w, "prescription.scan-discard", {"scan_id": waiting["scan_id"]})["ok"]
    setting(w["db"], w["actor"], session.SETTING_ENABLED, False)
    for payload in (paper, book):
        with pytest.raises(ContractError, match="scan_unavailable"):
            q20._write(w, "prescription.scan", {**request, "symbols": [(payload, None)]})
    _assert_counts(w, "scan")
    row = line("合成先発錠５ｍｇ", drug_code="690000011", amount="2", days=14, per_day=2, usage=origin.USAGE,
               code="1012040400000000")
    body = {"expected_patient_version": 1, "values": {"patient_id": w["patient"], "issued_on": "2026-12-17",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師", "lines": [row]}}
    preview = q20._write(w, "prescription.preview", body)
    rx = q20._write(w, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})["record"]
    assert rx["issued_on_basis"] == rx["entry_method"] == "manual" and not rx.get("paper_origin")
    assert rx["issued_on"] == "2026-12-17" and rx["lines"][0]["dosage"]["amount"] == "2"
    _assert_counts(w, "paper")
    setting(w["db"], w["actor"], session.SETTING_ENABLED, True)
    assert _photo(w, monkeypatch, paper)["rx"]["matches"]
    _assert_counts(w, "paper")
