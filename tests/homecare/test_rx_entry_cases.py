"""U01。合成の旧画面の到達記録と、原本から再現する正しい明細・書込数を別に検証する。"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from homecare_testkit import REGISTRY
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import encode, example, oral_rp
from test_pharmacy_jahis_rx import raw
from test_pharmacy_read_register import count, desk as desk, key, register, write
import test_pharmacy_rx_complex_cases as x01
from test_pharmacy_rx_origin_cases import counter as counter

ROOT = Path(__file__).resolve().parents[2]
SHEET = json.loads((ROOT / "evaluation/rx_entry_cases.json").read_text(encoding="utf-8"))
CASES = SHEET["cases"]
SOURCE = SHEET["source"]
COMPLEX = json.loads((origin.FIXTURES / "rx_complex_cases.json").read_text(encoding="utf-8"))
ORAL = SOURCE["oral"]
USAGE = "１日１回朝食後　服用"


def test_synthetic_observations_are_not_staff_trials():
    assert SHEET["synthetic"] and SHEET["version"] == 1
    assert ROOT / SOURCE["complex"] == origin.FIXTURES / "rx_complex_cases.json"
    assert SHEET["baseline_sha"] == "9c00b94cf2465625dfc7e087c1f5cdb55cda6765"
    conditions = SHEET["conditions"]
    assert conditions["field_trials"] is None and SHEET["prototype"]["source"] == "prototype"
    assert conditions["clock"] == "2026-12-20T10:15:00+09:00"
    assert set(CASES) == {"A", "B", "C", "D", "E7", "E14", "F", "G", "H", "I", "J"}
    assert set(SHEET["outcomes"]) == {"correct", "wrong", "interrupted", "failed", "unreachable", "not_run"}
    assert {"prior_patient", "history_failed", "history_empty", "long_strength", "read_only"} <= SHEET["states"].keys()
    assert {v[0] for v in conditions["viewport_css_px"]} == {
        320, 375, 389, 390, 699, 700, 720, 899, 900, 1024, 1199, 1200, 1440}
    for width, _, _, qr, main, manual, table in conditions["viewport_css_px"]:
        assert 0 < main <= qr <= width
        if width < 700:
            assert manual is table is None
        else:
            assert 0 < table <= manual <= width
    for name, case in CASES.items():
        assert case["medium"] == ("manual" if name in ("D", "J") else "copy" if name in ("E7", "E14") else "handbook")
        assert case["goal"] == {"I": "link", "J": "edit"}.get(name, "create")
        assert case["role"] == ("pharmacist" if name in ("F", "G", "I") else "clerk")
        assert all(case[field] for field in ("start", "route", "edit", "preserve", "expected", "baseline"))
        for observation in case["baseline"]:
            assert observation["device"] in conditions["devices"] and "elapsed_ms" not in observation
            blocked = name in ("I", "G") or (name == "C" and observation["device"] == "phone")
            assert observation["reviews"] == (0 if blocked else 1)
            assert observation["create_requests"] == (0 if blocked or name == "J" else 2 if name == "H" else 1)
            assert observation.get("update_requests", 0) == int(name == "J")
            assert observation["result"].endswith("_stub") != blocked


def _lookup(codes):
    # 4行目の誤候補だけが10mg。選び直す製品は別コード。
    return {code: {"name": f"見本錠{int(code) % 100:02d} {10 if code == '690000104' else 5}mg",
                   "unit": "錠", "form_code": "1", "generic_name": "", "generic": False}
            for code in codes if 690000001 <= int(code) <= 690000060 or code == "690000104"}


def _handbook(name):
    """手帳の原本。Bの4行目は規格違い、別の剤4の単位は「日分」でなく「日」。"""
    rows = example(date="R081220")[:6]
    rows[5] = "51,M01,13,1,9100001,1"
    sizes = [3, 2, 3, 1, 3] if name == "B" else [2] * (30 if name == "F" else 3)
    pos = 0
    for rp, number in enumerate(sizes, 1):
        for _ in range(number):
            pos += 1
            code = "690000104" if name == "B" and pos == 4 else str(690000000 + pos)
            drug, usage = oral_rp(rp, name=f"見本錠{pos:02d} 5mg", code=code, amount="1", usage=USAGE,
                                 days=14 if name == "B" and rp == 4 else 7)
            rows.append(drug)
        rows.append(usage.replace(",日分,", ",日,") if name == "B" and rp == 4 else usage)
    return encode(rows)


def _expected_lines(expected):
    """測定票の正解から原本順に展開。入力データを組み立てる側からは呼ばない。"""
    data = SOURCE[expected["source"]]
    if expected["source"] == "sixty":
        sizes = [data["rows_per_rp"]] * data["rp_count"]
        days = [data["days"]] * data["rp_count"]
    else:
        sizes = data["rows_per_rp"]
        days = expected.get("days_per_rp", data["days_per_rp"])
    pos = 0
    for rp, (size, duration) in enumerate(zip(sizes, days, strict=True), 1):
        for _ in range(size):
            pos += 1
            yield origin.Line(f"見本錠{pos:02d} 5mg", str(690000000 + pos), ORAL["amount"], duration, ORAL["unit"], rp)


def _assert_oral(expected, record):
    for row, wanted in zip(record["lines"], _expected_lines(expected), strict=True):
        dose, direction = row["dosage"], row["direction"]
        assert origin.Line(row["drug_name"], row["drug_code"], dose["amount"], row["days"],
                           dose["unit"], row["rp_no"]) == wanted
        assert (row["code_system"], dose["potency"]) == ("mhlw_medicine", ORAL["potency"])
        assert (direction["form"], direction["code"]) == (ORAL["form"], ORAL["usage_code"])
        assert (row["usage"], row["per_day"]) == (ORAL["usage"], ORAL["per_day"])
        assert row["started_on"] is row["ended_on"] is row["times"] is None
    if expected["source"] == "sixty":
        assert expected["complex"] == "u01.F"
        target = COMPLEX["u01"]["F"]
        assert len(record["lines"]) == target["lines"]
        group, = record["prep_groups"]
        assert (group["kind"], group["positions"]) == ("one_pack", target["one_pack"])
        mix, = record["mixes"]
        assert (mix["rp_no"], mix["ratio_text"]) == (expected["mix_rp"], expected["ratio_text"])
        for i, row in enumerate(record["lines"], 1):
            assert bool(row["one_pack"]) == (i in target["one_pack"])
            assert row["pack_exclusion"] == (expected["pack_exclusion"] if i in target["excluded"] else "")
            assert row["mix_no"] == (mix["mix_no"] if i in target["mix"] else None)
    else:
        assert not record["prep_groups"] and not record["mixes"]
        assert not any(row["one_pack"] or row["pack_exclusion"] or row["mixing"] for row in record["lines"])


def _scan_one(desk, symbols, member):
    answer = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                               "symbols": list(symbols)}, member=member)
    assert answer["patient"] == "match" and not answer["blocked"]
    draft, = answer["drafts"]
    assert draft["patient"] == "match" and not draft["blocked"]
    return draft


def _read_same_day(desk, name, member):
    draft = _scan_one(desk, [(_handbook(name), None)], member)
    record = draft["record"]
    values = {k: record[k] for k in ("institution", "department", "prescriber", "lines")}
    # 別紙で同日と確認して明示する。旧画面の初期値に依存しない。
    assert CASES[name]["expected"]["issued_on_basis"] == "same_as_dispensed"
    assert draft["dispensed_on"] == "2026-12-20" and record["issued_on"] == ""
    values.update(patient_id=desk["patient"], issued_on=draft["dispensed_on"], received_at="2026-12-20T10:15")
    lines = values["lines"]
    if name == "B":
        assert [i for i, row in enumerate(lines, 1) if not row["drug_name"]] == [4]
        assert [i for i, row in enumerate(lines, 1) if row["days"] is None] == [9]
        assert lines[3]["rp_no"] == 2 and lines[8]["rp_no"] == 4
        code = "690000004"
        item = _lookup({code})[code]
        lines[3].update(drug_name=item["name"], drug_code=code, code_system="mhlw_medicine",
                        selection_digest=products.selection_digest("mhlw_medicine", code, item))
        lines[8]["days"] = 14
    if name == "F":
        lines[1]["pack_exclusion"] = "moisture"
        for row in lines[58:]:
            row["mix_no"] = 1
        values.update(prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1]}],
                      mixes=[{"mix_no": 1, "rp_no": 30, "ratio_text": "1:1"}])
    return {"values": values, "use_dispensed_on": True,
            "read": {"id": draft["read_id"], "row_ids": list(range(1, len(lines) + 1)), "excluded": []}}


def _manual_or_previous(desk, name, member):
    lines = [line(f"見本錠{i:02d} 5mg", (i + 1) // 2, drug_code=str(690000000 + i), days=7,
                  usage=USAGE, code="1011000400000000", per_day=1) for i in range(1, 7)]
    values = {"patient_id": desk["patient"], "issued_on": "2026-12-20", "received_at": "2026-12-20T10:15",
              "institution": "M01", "lines": lines, "prep_groups": [], "mixes": []}
    if name in ("C", "D"):
        return {"values": values}
    previous = prescriptions.create(desk["db"], dict(values, issued_on="2026-12-13", received_at="2026-12-13T10:15"),
                                    actor=member)
    values["copied_from"] = previous["prescription_id"]
    if name == "E14":
        for row in lines:
            row["days"] = 14
    return {"values": values, "expected_source_version": previous["version"],
            "expected_previous_key": f"source:{previous['source_id']}", "expected_patient_version": 1}


@pytest.mark.parametrize("name", ["A", "B", "C", "D", "E7", "E14", "F", "H"])
def test_same_day_manual_and_previous_register_the_expected_prescription_once(counter, monkeypatch, name):
    desk = counter
    monkeypatch.setattr(products, "_lookup", _lookup)
    case = CASES[name]
    expected, member = case["expected"], desk[case["role"]]
    request = (_read_same_day(desk, name, member) if expected["entry_method"] == "read"
               else _manual_or_previous(desk, name, member))
    previous = request["values"].get("copied_from")
    assert count(desk) == int(previous is not None) and count(desk, "pharmacy_dispensing_orders") == 0
    shown = write(desk, "prescription.preview", request, member=member)
    assert shown["header"]["issued_on_basis"] == expected["issued_on_basis"]
    _assert_oral(expected, shown)
    assert count(desk) == int(previous is not None) and count(desk, "pharmacy_dispensing_orders") == 0
    body = dict(request, expected_digest=shown["digest"], request_key=key())
    saved = write(desk, "prescription.create", body, member=member)
    if name == "H":
        assert write(desk, "prescription.create", body, member=member) == saved
    rx_id = saved["record"]["prescription_id"]
    reopened, = pharmacy_api.read(desk["db"], "prescriptions", {"patient": desk["patient"], "id": rx_id})["items"]
    for record in (saved["record"], reopened):
        _assert_oral(expected, record)
        assert record["patient_id"] == desk["patient"] and record["copied_from"] == previous
        assert record["period_confirmed_at"] is record["period_confirmed_by"] is None
        for field in ("issued_on", "received_at", "institution", "department", "prescriber"):
            assert record[field] == ORAL[field]
        for field in ("entry_method", "dispensed_on", "issued_on_basis"):
            assert record[field] == expected[field]
    if previous:
        original = prescriptions.prescription(desk["db"], previous)
        _assert_oral(CASES["D"]["expected"], original)
        assert original["issued_on"] == SOURCE["previous"]["issued_on"]
    order, = pharmacy_api.read(desk["db"], "dispensing.board", {})["items"]
    assert order["prescription_id"] == rx_id and order["step"] == "packaging"
    assert count(desk) - int(previous is not None) == SHEET["conditions"]["create"]["prescriptions"] == 1
    assert count(desk, "pharmacy_dispensing_orders") == SHEET["conditions"]["create"]["orders"] == 1


def test_b_does_not_accept_the_other_strength_the_old_days_or_a_dropped_row(counter, monkeypatch):
    desk = counter
    monkeypatch.setattr(products, "_lookup", _lookup)
    request = _read_same_day(desk, "B", desk["clerk"])
    expected = CASES["B"]["expected"]
    shown = write(desk, "prescription.preview", request)
    assert all(shown["lines"][3][k] == v for k, v in expected["line4"].items())
    assert shown["lines"][8]["days"] == expected["rp4_days"]
    _assert_oral(expected, shown)
    for index, changes in ((3, {"drug_name": "見本錠04 10mg"}), (8, {"days": 7}), (9, {"rp_no": 4})):
        wrong = deepcopy(shown)
        wrong["lines"][index].update(changes)
        with pytest.raises(AssertionError):
            _assert_oral(expected, wrong)
    shown["lines"].pop()
    with pytest.raises(ValueError):
        _assert_oral(expected, shown)
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 0


def _infusion_request(counter, member, amount):
    case = COMPLEX["cases"][CASES["G"]["expected"]["source"]]
    book = _scan_one(counter, [(encode(x01._rows(case, "book")), None)], member)
    values = x01._manual(case, counter["patient"])
    for row, original in zip(values["lines"], book["record"]["lines"], strict=True):
        assert row["drug_code"] == original["drug_code"]
        row["selection_digest"] = original["selection_digest"]
    read = {"id": book["read_id"], "row_ids": [1, 2, 3], "excluded": []}
    rate = {"amount": amount, "numerator_unit": "mL", "time_unit": "hour"}
    values["instructions"] = [{
        "kind": "continuous_infusion", "status": "confirmed", "origin": {"kind": "manual"},
        "targets": [{"scope": "mix", "number": 1}], "value": {"route": "continuous_iv", "rate": rate},
    }]
    return {"values": values, "read": read}



def test_g_changes_only_the_verified_flow(counter, monkeypatch):
    expected = CASES["G"]["expected"]
    assert expected["complex"] == "u01.G"
    assert expected["issued_on"] == origin.ISSUED < origin.DISPENSED == expected["dispensed_on"]
    assert expected["issued_on_basis"] == "manual"
    flow = COMPLEX["u01"]["G"]
    assert flow["case"] == CASES["G"]["expected"]["source"] == "continuous_rescue"
    assert flow["changed"] == ["flow"] and flow["unit"] == "mL/h" and flow["before"] != flow["after"]
    assert CASES["G"]["edit"] == ["issued_on", "mix1.flow"]
    assert COMPLEX["cases"][flow["case"]]["check"]["mix1.流量"][0] == "unrecorded"

    # U12 の合成値を再現する。薬や対象は変えず、別紙で確認した流量だけを直す。
    monkeypatch.setattr(products, "_lookup", x01._lookup)
    case = COMPLEX["cases"][flow["case"]]
    member = counter[CASES["G"]["role"]]
    body = _infusion_request(counter, member, "0.25")
    values, read = body["values"], body["read"]
    initial = write(counter, "prescription.preview", body, member=member)
    assert initial["instructions"] == values["instructions"]
    values["instructions"][0]["value"]["rate"]["amount"] = "0.5"
    shown = write(counter, "prescription.preview", body, member=member)
    assert initial["digest"] != shown["digest"] and initial["lines"] == shown["lines"]
    assert initial["mixes"] == shown["mixes"]
    assert count(counter) == count(counter, "pharmacy_dispensing_orders") == 0
    saved = register(counter, values, read, digest=shown["digest"], member=member)["record"]
    stored = prescriptions.prescription(counter["db"], saved["prescription_id"])
    for result in (shown, saved, stored):
        x01._assert_review(case, result)
        assert result["instructions"] == values["instructions"]
    assert (stored["issued_on"], stored["dispensed_on"]) == (expected["issued_on"], expected["dispensed_on"])
    assert stored["issued_on_basis"] == expected["issued_on_basis"]
    assert count(counter) == count(counter, "pharmacy_dispensing_orders") == 1


def _book_history(counter, member, source):
    return pharmacy_api.read(counter["db"], "dispensing-sources", {
        "patient": str(counter["patient"]), "id": str(source["read_source_id"]),
    }, registry=REGISTRY, actor_context={"staff_id": member, "resident": True, "auth_method": "session"})["record"]


@pytest.mark.parametrize("name", ["F", "G"])
def test_pharmacist_registers_all_handbook_lines_with_the_prescription(counter, monkeypatch, name):
    """旧測定票の新規登録とは別に、現行画面で薬剤師が手帳も同時に関連付ける経路を確かめる。"""
    member = counter[CASES[name]["role"]]
    if name == "G":
        monkeypatch.setattr(products, "_lookup", x01._lookup)
        request = _infusion_request(counter, member, "0.5")
    else:
        monkeypatch.setattr(products, "_lookup", _lookup)
        request = _read_same_day(counter, name, member)
    pairs = [{"source_position": i, "prescription_position": i} for i in request["read"]["row_ids"]]
    request.update(expected_patient_version=1, dispensing_link={"read_id": request["read"]["id"], "pairs": pairs})
    preview = write(counter, "prescription.preview", request, member=member)
    assert count(counter) == count(counter, "pharmacy_dispensing_orders") == count(counter, "pharmacy_dispensing_sources") == 0
    body = dict(request, expected_digest=preview["digest"], request_key=key())
    saved = write(counter, "prescription.create", body, member=member)
    assert write(counter, "prescription.create", body, member=member) == saved
    assert count(counter) == count(counter, "pharmacy_dispensing_orders") == count(counter, "pharmacy_dispensing_sources") == 1
    rx, source = saved["record"], saved["dispensing_source"]
    assert source["state"] == "linked" and source["prescription_id"] == rx["prescription_id"]
    assert source["prescription_version"] == rx["version"]
    stored = prescriptions.prescription(counter["db"], rx["prescription_id"])
    if name == "G":
        x01._assert_review(COMPLEX["cases"]["continuous_rescue"], stored)
        assert stored["instructions"] == request["values"]["instructions"]
    else:
        _assert_oral(CASES[name]["expected"], stored)
    document = _book_history(counter, member, source)
    linked, pending = document["versions"]
    assert linked["state"] == "linked" and pending["state"] == "pending"
    assert len(pairs) == (60 if name == "F" else 3)
    assert linked["pairs"] == pairs


def test_i_requires_both_originals_and_zero_new_prescriptions_and_orders(counter):
    originals = origin.cases(raw)
    expected = CASES["I"]["expected"]
    assert expected["issued_on"] == origin.ISSUED and expected["dispensed_on"] == origin.DISPENSED
    for source, field in (("source", "prescribed"), ("linked", "dispensed")):
        row, = originals[expected[source]].entered
        assert [row.drug_code, row.amount, row.unit, row.days] == expected[field]
    assert CASES["I"]["edit"] == ["link"]
    changes = SHEET["conditions"]["link"]
    assert changes == {"prescriptions": 0, "orders": 0, "links": 1, "dispensing_documents": 1}
    member = counter[CASES["I"]["role"]]
    pid = counter["patient"]

    def totals():
        return tuple(count(counter, table) for table in (
            "pharmacy_prescriptions", "pharmacy_dispensing_orders", "pharmacy_dispensing_sources"))

    paper = _scan_one(counter, originals[expected["source"]].symbols, member)
    values = {k: paper["record"][k] for k in ("institution", "department", "prescriber", "issued_on", "lines")}
    values["patient_id"] = pid
    read = {"id": paper["read_id"], "row_ids": [1], "excluded": []}
    shown = write(counter, "prescription.preview", {"values": values, "read": read}, member=member)
    assert totals() == (0, 0, 0)
    rx = register(counter, values, read, digest=shown["digest"], member=member)["record"]
    rx_id = rx["prescription_id"]
    before = totals()
    assert before == (1, 1, 0)
    order, = pharmacy_api.read(counter["db"], "dispensing.board", {})["items"]

    book = _scan_one(counter, originals[expected["linked"]].symbols, member)
    link = {"patient_id": pid, "expected_patient_version": 1, "read_id": book["read_id"],
            "action": "link", "prescription_id": rx_id, "prescription_version": rx["version"],
            "pairs": [{"source_position": 1, "prescription_position": 1}]}
    preview = write(counter, "prescription.reconcile-preview", link, member=member)
    assert totals() == before
    request = {**link, "expected_digest": preview["digest"], "request_key": key()}
    result = write(counter, "prescription.reconcile", request, member=member)
    after = totals()
    assert tuple(a - b for a, b in zip(after, before, strict=True)) == (
        changes["prescriptions"], changes["orders"], changes["dispensing_documents"])
    assert write(counter, "prescription.reconcile", request, member=member) == result
    assert totals() == after

    db = counter["db"]
    stored = prescriptions.prescription(db, rx_id)
    assert stored == rx
    assert pharmacy_api.read(db, "dispensing.board", {})["items"] == [order]
    assert (stored["version"], stored["issued_on"]) == (rx["version"], expected["issued_on"])
    row, = stored["lines"]
    assert [row["drug_code"], row["dosage"]["amount"], row["dosage"]["unit"], row["days"]] == expected["prescribed"]
    document = _book_history(counter, member, result["record"])
    assert document["dispensed_on"] == expected["dispensed_on"]
    source, = document["lines"]
    assert [source["drug_code"], source["amount"], source["unit"], source["quantity"]] == expected["dispensed"]
    assert source["quantity_unit"] == "日分"
    linked, pending = document["versions"]
    assert (pending["state"], pending["prescription_id"], pending["pairs"]) == ("pending", None, [])
    assert (linked["state"], linked["prescription_id"], linked["prescription_version"]) == ("linked", rx_id, rx["version"])
    assert sum(version["state"] == "linked" for version in document["versions"]) == changes["links"]
    assert linked["pairs"] == link["pairs"]


def test_j_corrects_an_existing_record_without_another_order(counter, monkeypatch):
    monkeypatch.setattr(products, "_lookup", _lookup)
    case = CASES["J"]
    expected, changes = case["expected"], SHEET["conditions"][case["goal"]]
    previous, member = SOURCE[expected["original"]], counter[case["role"]]
    request = _manual_or_previous(counter, "D", member)
    request["values"].update(issued_on=previous["issued_on"], received_at=previous["received_at"])
    shown = write(counter, "prescription.preview", request, member=member)
    before = write(counter, "prescription.create", dict(
        request, expected_digest=shown["digest"], request_key=key()), member=member)["record"]
    rx_id = before["prescription_id"]
    orders = count(counter, "pharmacy_dispensing_orders")
    assert orders == count(counter) == 1
    assert before["issued_on"] == "2026-12-13" and expected["issued_on"] == "2026-12-12"
    assert case["edit"] == ["issued_on"] and expected["issued_on_basis"] == "corrected"
    edit = {"id": rx_id, "expected_version": before["version"], "values": {"issued_on": expected["issued_on"]}}
    preview = write(counter, "prescription.preview", edit, member=member)
    assert preview["header"]["issued_on_basis"] == expected["issued_on_basis"]
    assert prescriptions.prescription(counter["db"], rx_id)["issued_on"] == before["issued_on"]
    amended = write(counter, "prescription.update", dict(edit, expected_digest=preview["digest"]), member=member)
    stored = prescriptions.prescription(counter["db"], rx_id)
    for row in (amended["record"], stored):
        assert row["prescription_id"] == rx_id and row["version"] == before["version"] + changes["version_delta"]
        assert row["issued_on"] == expected["issued_on"] and row["received_at"] == previous["received_at"]
        assert row["issued_on_basis"] == expected["issued_on_basis"]
        assert row["entry_method"] == before["entry_method"] == expected["entry_method"]
        assert row["dispensed_on"] == expected["dispensed_on"] is None
        _assert_oral(expected, row)
    assert count(counter) - 1 == changes["prescriptions"] == 0
    assert count(counter, "pharmacy_dispensing_orders") - orders == changes["orders"] == 0
