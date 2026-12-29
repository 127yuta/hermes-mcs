"""X16 の合成症例を手入力・手帳照合・前回Doと、別接続からの正式訂正で確かめる。"""
from contextlib import closing
from copy import deepcopy

import pytest

import homecare_document_delivery as delivery
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect
import homecare_visits
import pharmacy_api
import pharmacy_instruction_diff as diff
import pharmacy_instruction_store as instruction_store
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products as products
from techo_testkit import encode
from test_pharmacy_dispensing import checks, step
from test_pharmacy_instructions_x13_x17 import _inst, _narcotic_pca_value, _qty
import test_pharmacy_q20_e2e as q20
from test_pharmacy_read_register import key
import test_pharmacy_rx_complex_cases as x01
from test_pharmacy_visit_report import TODAY, VISIT_DAY, drafted, world as world

q20_world = q20.world


def _complex_instructions(name):
    """X01 の複合例にだけ別紙で照会した内容を足す。手帳の補足からは作らない。"""
    case = x01.CASES[name]
    manual = case["manual"]
    expected = x01.TABLE["profiles"][case["profile"]]["expected"]
    first = [{"scope": "line", "number": 1}]
    if name == "crush_mix_pack":
        fourth = [{"scope": "line", "number": 4}]
        return [
            _inst("processing", first, {"method": "crush", "confirmation": {"status": "unconfirmed"}}),
            _inst("powder_liquid_mix", [{"scope": "mix", "number": 1}], {
                "dosage_form": "powder",
                "components": [{"line_no": pos, "product_quantity": _qty(*expected[pos - 1][3:5], meaning="day")}
                               for pos in manual["mixes"][0][1]]}),
            _inst("packing", fourth, {"method": "separate", "reason": "timing"}, timings=["morning"]),
            _inst("packing", fourth, {"method": "excluded", "exclusion_reason": "light"}, timings=["evening"]),
        ]
    if name == "two_sites":
        return [
            _inst("topical_mix", [{"scope": "mix", "number": mix}], {
                "site": {"location": site, "frequency": "1日1回"},
                "components": [{"line_no": pos, "quantity": _qty(*expected[pos - 1][3:5])} for pos in positions]})
            for mix, ((_, positions, _), site) in enumerate(zip(manual["mixes"], manual["sites"], strict=True), 1)
        ]
    if name == "continuous_rescue":
        return [
            _inst("narcotic_pca", first, {**_narcotic_pca_value(confirmed=False), "route": "continuous_iv"}),
            _inst("schedule", [{"scope": "line", "number": 3}],
                  {"pattern": "prn_conditional", "condition": "合成条件Aの時"}),
        ]
    return []


def _previous(rx):
    values = {field: rx[field] for field in ("patient_id", "institution", "lines", "prep_groups", "mixes")}
    values.update(copied_from=rx["prescription_id"], issued_on="2026-12-24")
    if rx.get("instructions"):
        source = {"kind": "prescription", "id": rx["prescription_id"], "version": rx["version"]}
        values["instructions"] = []
        for item in rx["instructions"]:
            # 前回の適用時刻・流量・PCA 条件を今回の指示とみなさない。
            if item["kind"] == "narcotic_pca":
                item = _inst(item["kind"], item["targets"], status="unknown")
            values["instructions"].append({**item, "origin": source})
    return {"values": values, "expected_source_version": rx["version"],
            "expected_previous_key": f"source:{rx['source_id']}", "expected_patient_version": 1}


def _hold_book(w, case, monkeypatch):
    db, pid = w["db"], w["patient"]
    status, payload = q20._binary_post_scan(w, [encode(x01._rows(case, "book"))], monkeypatch)
    assert status == 200 and payload["reason"] == "complete"
    draft, = payload["drafts"]
    x01._assert_draft(case, "book", draft)
    assert not draft["record"].get("instruction_drafts") and not draft["record"].get("instructions")
    assert q20._write(w, "prescription.scan-start", {
        "patient_id": pid, "scan_id": payload["scan_id"], "read_ids": [draft["read_id"]]})["ok"]
    hold = {"patient_id": pid, "expected_patient_version": 1, "read_id": draft["read_id"], "action": "hold"}
    shown = q20._write(w, "prescription.reconcile-preview", hold)
    assert q20._counts(db) == {"prescriptions": 1, "orders": 1, "sources": 0, "mappings": 0, "stats": 0}
    held = q20._write(w, "prescription.reconcile", {
        **hold, "expected_digest": shown["digest"], "request_key": key()})["record"]
    assert held["state"] == "pending"
    assert q20._counts(db) == {"prescriptions": 1, "orders": 1, "sources": 1, "mappings": 0, "stats": 0}
    return held


def _link_book(w, case, rx, held):
    pairs = [{"source_position": n, "prescription_position": n} for n in range(1, len(rx["lines"]) + 1)]
    if "unresolved" in x01.TABLE["profiles"][case["profile"]]:
        pairs[:1] = [{"source_position": 1, "unmatched_reason": "unlisted"},
                     {"prescription_position": 1, "unmatched_reason": "missing"}]
    link = {"patient_id": w["patient"], "expected_patient_version": 1, "action": "link",
            "read_source_id": held["read_source_id"], "expected_version": held["version"],
            "prescription_id": rx["prescription_id"], "prescription_version": rx["version"], "pairs": pairs}
    review = q20._write(w, "prescription.reconcile-preview", link)
    if rx.get("instructions"):
        comparison = review["instruction_comparison"]
        assert comparison["status"] == "uncomparable"
        assert comparison["summary"]["prescribed_only"] == len(rx["instructions"])
    saved = q20._write(w, "prescription.reconcile", {
        **link, "expected_digest": review["digest"], "request_key": key()})["record"]
    assert saved["state"] == "linked" and saved["prescription_id"] == rx["prescription_id"]
    assert q20._counts(w["db"]) == {"prescriptions": 1, "orders": 1, "sources": 1, "mappings": 0, "stats": 0}
    return pairs


@pytest.mark.parametrize("name", x01.CASES)
def test_x16_manual_book_and_previous_do(q20_world, monkeypatch, name):
    """同じ患者で手入力→手帳の保留・照合→前回Do。調剤資料は元の処方だけに結ぶ。"""
    w, case = q20_world, x01.CASES[name]
    db, pid = w["db"], w["patient"]
    monkeypatch.setattr(products, "_lookup", x01._lookup)
    values = x01._manual(case, pid)
    extra = _complex_instructions(name)
    if extra:
        values["instructions"] = extra
    preview = q20._write(w, "prescription.preview", {"values": values})
    rx = q20._write(w, "prescription.create", {
        "values": values, "expected_digest": preview["digest"], "request_key": key()})["record"]
    assert rx["entry_method"] == "manual" and rx.get("instructions", []) == extra
    x01._assert_review(case, rx)
    original, = pharmacy_api.read(db, "dispensing.board", {})["items"]
    held = _hold_book(w, case, monkeypatch)
    pairs = _link_book(w, case, rx, held)
    assert prescriptions.prescription(db, rx["prescription_id"]) == rx
    assert pharmacy_api.read(db, "dispensing.board", {})["items"] == [original]

    previous = _previous(rx)
    if extra:
        missing = deepcopy(previous)
        del missing["values"]["instructions"]
        with pytest.raises(ValueError, match="stale_client"):
            q20._write(w, "prescription.preview", missing)
    check = q20._write(w, "prescription.preview", previous)
    x01._assert_review(case, check)
    request = {**previous, "expected_digest": check["digest"], "request_key": key()}
    copied = q20._write(w, "prescription.create", request)["record"]
    assert copied["entry_method"] == "copy" and copied["copied_from"] == rx["prescription_id"]
    assert copied.get("instructions", []) == previous["values"].get("instructions", [])
    x01._assert_review(case, copied)
    with closing(connect(w["path"])) as other:
        assert q20._write(w, "prescription.create", request, db=other)["record"] == copied
    assert q20._counts(db) == {"prescriptions": 2, "orders": 2, "sources": 1, "mappings": 0, "stats": 0}
    history = q20._read(w, "dispensing-sources", {"patient": str(pid), "id": str(held["read_source_id"])})["record"]
    linked, pending = history["versions"]
    assert pending["state"] == "pending" and linked["state"] == "linked"
    assert linked["prescription_id"] == rx["prescription_id"] and linked["prescription_version"] == 1
    assert sorted(linked["pairs"], key=lambda p: p.get("source_position", 0)) == sorted(
        pairs, key=lambda p: p.get("source_position", 0))
    order, = [row for row in pharmacy_api.read(db, "dispensing.board", {})["items"]
              if row["prescription_id"] == copied["prescription_id"]]
    if name in ("crush_mix_pack", "continuous_rescue"):
        kind = "processing" if name == "crush_mix_pack" else "narcotic_pca"
        assert order["blocked_reasons"] == original["blocked_reasons"] == [
            {"kind": kind, "reason": f"{kind}_unconfirmed", "targets": [{"scope": "line", "number": 1}]}]
        with pytest.raises(Conflict, match="unconfirmed_instruction"):
            step(db, w["clerk"], order)
    assert [tuple(row) for row in db.execute(
        "SELECT step,action FROM pharmacy_dispensing_events ORDER BY order_id")] == [("input", "done")] * 2
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.prescription.create'").fetchone()[0] == 2
    for table in ("visits", "pharmacy_residual_items", "pharmacy_supply_observations",
                  "pharmacy_visit_records", "pharmacy_reports"):
        assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), table


@pytest.mark.parametrize("axis,left,right,reason", [
    ("dose", _qty("1", "mg", meaning="single"), _qty("1", "μg", meaning="single"), "different_unit"),
    ("dose", _qty("1", "mg", meaning="single"), _qty("1", "mg", meaning="day"), "different_meaning"),
    ("dose", _qty("1", "mg", meaning="single"), _qty("1", "mg", "ingredient", "single"), "different_basis"),
    ("dispensed_units", {"count": 2, "unit": "本", "per_unit": _qty("1", "mL", meaning="container")},
     {"count": 2, "unit": "本", "total_quantity": _qty("1", "mL", meaning="total")}, "not_recorded"),
    ("route", "subcutaneous", "intravenous", "value_mismatch"),
])
def test_x16_injection_changes_one_axis(axis, left, right, reason):
    """数字が同じでも、経路・単位・量の意味が違う注射指示を一致にしない。"""
    value = {"technique": "single", "route": "subcutaneous", axis: left}
    first = _inst("injection", [{"scope": "line", "number": 1}], value)
    second = {**first, "value": {**value, axis: right}}
    same = diff.compare_instructions([first], [first])
    changed = diff.compare_instructions([first], [second])
    assert same["status"] == "same" and same["digest"] != changed["digest"]
    item, = changed["items"]
    assert changed["status"] == ("different" if axis == "route" else "uncomparable")
    assert item["changed_axes"] + item["uncomparable_axes"] == [axis]
    assert item["axes"][axis]["reason"] == reason


def test_x16_volume_never_supplies_a_rate_and_omitted_does_not_mean_none():
    target = [{"scope": "line", "number": 1}]
    infusion = {"route": "continuous_iv", "applied_at": "2026-12-20T09:00", "total_volume": _qty("1", "mL")}
    volume = _inst("continuous_infusion", target, infusion)
    rate = _inst("continuous_infusion", target, {
        **infusion, "rate": {"amount": "1", "numerator_unit": "mL", "time_unit": "hour"}})
    comparison = diff.compare_instructions([volume], [rate])
    assert comparison["status"] == "uncomparable"
    item, = comparison["items"]
    assert item["uncomparable_axes"] == ["rate"] and item["axes"]["total_volume"]["status"] == "same"
    omitted = _inst("narcotic_pca", target, status="omitted")
    none = _inst("narcotic_pca", target, status="none")
    status = diff.compare_instructions([omitted], [none])
    assert status["status"] == "uncomparable" and status["items"][0]["reason"] == "status_mismatch"


@pytest.mark.parametrize("stage", ["registered", "before_start", "audited", "ready", "provided"])
def test_x16_second_connection_corrects_only_the_selected_site(world, tmp_path, monkeypatch, stage):
    """同じ薬を含む二部位の片方だけを訂正する。作業中の版と提供済みの報告を置き換えない。"""
    w, db = world, world.db
    monkeypatch.setattr(products, "_lookup", x01._lookup)
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    values = x01._manual(x01.CASES["two_sites"], w.pid)
    values.update(issued_on=VISIT_DAY, prescription_kind="regular", instructions=_complex_instructions("two_sites"))
    preview = prescriptions.draft(db, values)
    rx = pharmacy_api.write(db, "prescription.create", {"values": values, "expected_digest": preview["digest"]},
                            actor=w.clerk, registry=REGISTRY)["record"]
    request = _previous(rx)
    request["expected_digest"] = prescriptions.draft(db, request["values"], expected_source_version=1,
                                                    expected_previous_key=request["expected_previous_key"])["digest"]
    order, = pharmacy_api.read(db, "dispensing.board", {})["items"]
    if stage in ("audited", "ready", "provided"):
        order = step(db, w.pharmacist, step(db, w.clerk, order), checks=checks(w.clerk))
        assert order["step"] == "stapling"
    if stage in ("ready", "provided"):
        order = step(db, w.clerk, step(db, w.clerk, order))
        assert order["ready"]
    if stage == "provided":
        _, _, draft = drafted(w)
        doc = w.confirm(draft)
        with transaction(db):
            delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "hand", "provided_on": TODAY},
                                expected_version=doc["version"], actor=w.clerk)
        frozen = db.execute("SELECT * FROM document_versions WHERE document_id=?", (doc["document_id"],)).fetchall()
        assert len(frozen) == 1

    revised = deepcopy(rx["instructions"])
    revised[1]["value"]["site"]["frequency"] = "1日2回"
    change = {"instructions": revised}
    target = rx["prescription_id"]
    with closing(connect(tmp_path / "homecare.db")) as other:
        checked = prescriptions.draft(other, change, prescription_id=target, expected_version=1)
        updated = prescriptions.update(other, target, change, actor=w.pharmacist, expected_version=1,
                                       expected_digest=checked["digest"])
    assert updated["version"] == 2 and updated["instructions"] == revised
    assert updated["lines"] == rx["lines"] and updated["mixes"] == rx["mixes"]
    old = {"prescription_id": target, "patient_id": w.pid, "version": 1, "instruction_version": 1}
    instruction_store.attach(db, "prescription", [old])
    assert old["instructions"] == rx["instructions"]
    with pytest.raises(Conflict, match="version_conflict"):
        pharmacy_api.write(db, "prescription.create", request, actor=w.clerk, registry=REGISTRY)
    current = pharmacy_api.read(db, "dispensing.order", {"id": order["order_id"]})["record"]
    assert current["current_version"] == 2 and current["current_digest"] != order["current_digest"]
    if stage == "registered":
        assert current["content_version"] is None and not current["stale"]
        assert step(db, w.clerk, current, expected_digest=current["current_digest"])["content_version"] == 2
    else:
        with pytest.raises(Conflict, match="version_conflict"):
            step(db, w.clerk, order, expected_digest=order["current_digest"])
        assert pharmacy_api.read(db, "dispensing.order", {"id": order["order_id"]})["record"] == current
    if stage in ("audited", "ready", "provided"):
        assert current["content_version"] == 1 and current["stale"] and current["events"] == order["events"]
        assert not current["ready"]
        changed, = current["instruction_summary"]["items"]
        assert changed["targets"] == [{"scope": "mix", "number": 2}] and changed["changed_axes"] == ["site"]
    if stage == "provided":
        assert db.execute("SELECT * FROM document_versions WHERE document_id=?", (doc["document_id"],)).fetchall() == frozen
        status, = pharmacy_api.read(db, "report-status", {"from": VISIT_DAY, "to": VISIT_DAY}, registry=REGISTRY)["items"]
        assert status["state"] == "provided"
    assert q20._counts(db) == {"prescriptions": 1, "orders": 1, "sources": 0, "mappings": 0, "stats": 0}
