"""現行処方と薬別の交付実績を JP Core 1.2.0 の内服・外用リソースへ読み取り専用で変換する。"""
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
import math
import re

import homecare_auth
import homecare_links
from homecare_store import read_snapshot
from mcs_util import positive
import pharmacy_directions as directions
import pharmacy_dispensing_sources as sources
import pharmacy_jp_core_validation as validation
import pharmacy_medication_changes as changes
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products as products
import pharmacy_usage_master as master

_CORE = "http://jpfhir.jp/fhir/core/"
_MHLW = _CORE + "mhlw/"
_REQUEST = "MedicationRequest"
_DISPENSE = "MedicationDispense"
_DRUG = {"yj": "http://capstandard.jp/iyaku.info/CodeSystem/YJ-code",
         "general_name": _MHLW + "CodeSystem/MedicationGeneralOrderCode"}
# MERIT-9 の単位名と保存時の幅正規化に対応。接頭辞の大小を一括変換しない。
_UNITS = {
    "回": "TIME", "枚": "SHT", "本": "HON", "個": "KO", "アンプル": "AMP", "カプセル": "CAP",
    "錠": "TAB", "丸": "PILL", "包": "PCK", "瓶": "BTL", "袋": "BAG", "管": "TUBE",
    "シリンジ": "SYRG", "回分": "DOSE", "単位": "UNT", "滴": "DROP", "mg": "MG", "g": "G",
    "mL": "ML", "ml": "ML", "バイアル": "VIL", "μg": "MCG", "キット": "KIT",
}
_WIDTH = str.maketrans("ｍｇＬｌµ", "mgLlμ")
_EXTENSION = _CORE + "Extension/StructureDefinition/"
_KEYS = {"patient_id", "prescription_id", "version", "position", "handed_over", "quantity", "unit"}
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                        r"(?:\.([0-9]+))?(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))")


def _when(value, *, day=False):
    if isinstance(value, str):
        try:
            if day and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                return date.fromisoformat(value)
            if match := _TIMESTAMP.fullmatch(value):
                # datetime は秒未満を6桁で切り捨てるため、比較用に小数部を分ける。
                return datetime.fromisoformat(value).replace(microsecond=0), (match[1] or "").rstrip("0")
        except ValueError:
            pass
    return None


def _reject(result, position, kind, *missing):
    result["rejected"].append({"position": position, "kind": kind, "missing": list(missing)})


def _current(db, patient, key, version):
    if not db.execute(f"SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=? "
                      f"AND version=? AND {prescriptions.EFFECTIVE}", (patient, key, version)).fetchone():
        return None
    rx = prescriptions.prescription(db, key, for_review=True, positions=True, include_instruction_state=True)
    if (any(not positive(rx[k]) or rx[k] != expected for k, expected in
            (("patient_id", patient), ("prescription_id", key), ("version", version)))
            or not isinstance(_when(rx["issued_on"], day=True), date)
            or not rx["lines"] or rx["instruction_state"] not in ("empty", "cleared")
            or rx.get("instructions") or rx["mixes"] or rx["prep_groups"] or rx.get("unreadable_targets")
            or not isinstance(rx.get("copy_origin", {}), dict)
            or any(not positive(line["position"]) or not positive(line["rp_no"]) or line.get("unreadable_direction")
                   for line in rx["lines"])
            or any(item["confirmation"] != "confirmed" for item in rx.get("medication_changes", ()))):
        return None
    if db.execute("SELECT 1 FROM pharmacy_inquiries WHERE patient_id=? AND prescription_id=? "
                  "AND kind='inquiry' AND status='sent'", (patient, key)).fetchone():
        return None
    changes.recheck_receipt(db, rx, regular=rx.get("copy_origin", {}).get("kind") == "previous_do")
    # 照合用のダイジェストには position を含めない。手帳との結合は既存の読取経路に任せる。
    headers = db.execute("""
        SELECT d.read_source_id,d.state FROM pharmacy_dispensing_sources d
        JOIN pharmacy_dispensing_source_versions v USING(read_source_id,version,state)
        WHERE d.patient_id=? AND v.prescription_id=? AND d.state='linked'""", (patient, key))
    if sources.outdated_sources(db, patient, headers):
        return None
    return rx


def _deliveries(rx, deliveries, result):
    positions = {line["position"] for line in rx["lines"]}
    found = {}
    for item in deliveries if isinstance(deliveries, (tuple, list)) else (None,):
        pos = item.get("position") if isinstance(item, dict) else None
        if not positive(pos) or pos not in positions:
            _reject(result, None, _DISPENSE, "position")
        elif (pos in found or item.keys() != _KEYS
              or any(not positive(item[k]) or item[k] != rx[k] for k in ("patient_id", "prescription_id", "version"))):
            found[pos] = None
        else:
            found[pos] = item
    return found


def _simple_direction(line, usage):
    direction = line["direction"]
    form = direction["form"]
    count = directions.dispensing_quantity(line)
    if not positive(count) or count > 999:
        return False
    # 保存時と同じ検査で用法・分量と互換表示欄の矛盾も弾く。
    errors = []
    checked = dict(line)
    directions.clean(line, checked, errors)
    if (errors or checked["dosage"] != line["dosage"] or checked["per_day"] != line["per_day"]
            or (form != "1" and line["days"] is not None) or (form != "2" and line["times"] is not None)
            or line["dosage"]["portions"] or line.get("portion_codes") or direction["supplements"]
            or line["interval_days"] not in (None, 1) or line["per_day"] != usage["per_day"]
            or (line["timings"] and set(line["timings"]) != set(usage["timings"]))
            or any(line.get(k) for k in ("started_on", "ended_on", "one_pack", "mixing", "mix_no",
                                         "pack_exclusion", "pack_exclusion_note", "comment", "route", "administration"))):
        return False
    return True


def _common(rx, line, index):
    missing = []
    direction = directions.read_stored(line["direction"], decoded=True)
    form = direction.get("form")
    if form not in ("1", "2", "3") or directions.KINDS[form] != line["line_kind"]:
        missing.append("medicationReference" if form == "5" else "direction.form")

    system, code = line["code_system"], line["drug_code"]
    if system not in _DRUG or not products.valid_product_code(system, code):
        missing.append("medicationCodeableConcept.coding.code")
    if not directions.valid_text(line["drug_name"], 180):
        missing.append("medicationCodeableConcept.coding.display")
    usage = master.get(direction.get("code"))
    if (not usage or direction["code"] == master.DUMMY_CODE or direction.get("edition") != master.EDITION
            or form not in usage["forms"] or usage["name"] != line["usage"]):
        missing.append("dosageInstruction.timing.code.coding.code")
    if not line["usage"]:
        missing.append("dosageInstruction.text")
    if missing:
        return {}, missing
    if not _simple_direction(line, usage):
        return {}, ["dosageInstruction"]
    text = line["usage"]
    timing = {"system": "http://jami.jp/CodeSystem/MedicationUsage", "code": usage["code"]}
    instruction = {"text": text, "timing": {"code": {"coding": [timing]}}}
    if usage["as_needed"]:
        instruction["asNeededBoolean"] = True
    return {
        "identifier": [{"system": _MHLW + "IdSystem/" + name, "value": str(number)}
                       for name, number in (("Medication-RPGroupNumber", line["rp_no"]),
                                            ("MedicationAdministrationIndex", index))],
        "subject": {"reference": f"Patient/{rx['patient_id']}"},
        "medicationCodeableConcept": {"coding": [{"system": _DRUG[system], "code": code, "display": line["drug_name"]}]},
        "dosageInstruction": [instruction],
    }, []


def _quantity(value, unit, path, missing):
    if isinstance(value, Decimal) and value.is_finite() and 0 < value < 2**63:
        numeric = int(value) if value == value.to_integral() else float(value)
        if Decimal(str(numeric)) == value:
            value = numeric
    if not (positive(value) or type(value) is float and math.isfinite(value) and 0 < value < 2**63):
        missing.append(path + ".value")
    if isinstance(unit, str):
        unit = unit.translate(_WIDTH)
    if not isinstance(unit, str) or unit not in _UNITS:
        missing.append(path + ".code")
    if missing:
        return None
    return {"value": value, "unit": unit, "system": _MHLW + "CodeSystem/MedicationUnitMERIT9Code",
            "code": _UNITS[unit]}


def _days(value):
    return {"value": value, "unit": "日", "system": "http://unitsofmeasure.org", "code": "d"}


def _requested(line, instruction, missing):
    dose, form = line["dosage"], line["direction"]["form"]
    count = directions.dispensing_quantity(line)
    amount, unit = Decimal(dose["amount"]), dose["unit"]
    request = {"quantity": _quantity(amount * count, unit, "dispenseRequest.quantity", missing)}
    if missing:
        return request
    if form == "3":
        # 外用は総量のみ。原薬量を製剤の交付量とはみなせない。
        if dose["potency"] != "1":
            missing.append("dosageInstruction.doseAndRate.type")
        return request
    strength = {"system": _MHLW + "CodeSystem/MedicationIngredientStrengthType", "code": dose["potency"]}
    rate = {"type": {"coding": [strength]}}
    instruction["doseAndRate"] = [rate]
    path = "dosageInstruction.doseAndRate."
    if form == "1":
        rate["rateRatio"] = {"numerator": _quantity(amount, unit, path + "rateRatio.numerator", missing),
                             "denominator": _days(1)}
        instruction["extension"] = [{"url": _EXTENSION + "JP_MedicationDosage_UsageDuration",
                                     "valueDuration": _days(count)}]
        request["expectedSupplyDuration"] = _days(count)
        if dose["single"]:
            single = Fraction(dose["single"])
            value = Decimal(single.numerator) / single.denominator
            if Fraction(value) != single:
                missing.append(path + "doseQuantity.value")
            else:
                rate["doseQuantity"] = _quantity(value, unit, path + "doseQuantity", missing)
    else:
        rate["doseQuantity"] = _quantity(amount, unit, path + "doseQuantity", missing)
        request["extension"] = [{"url": _EXTENSION + "JP_MedicationRequest_DispenseRequest_ExpectedRepeatCount",
                                 "valueInteger": count}]
    return request


def _emit(result, pos, kind, common, **fields):
    resource = {"resourceType": kind, "meta": {"profile": [_CORE + "StructureDefinition/JP_" + kind]},
                **common, **fields}
    if errors := validation.validate(resource):
        _reject(result, pos, kind, *errors)
    else:
        result["requests" if kind == _REQUEST else "dispenses"].append(resource)


def _project_line(result, rx, line, index, authored, deliveries):
    pos = line["position"]
    try:
        common, missing = _common(rx, line, index)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        common, missing = {}, ["prescription.lines"]
    if missing:
        for kind in (_REQUEST, _DISPENSE):
            _reject(result, pos, kind, *missing)
        return
    when = _when(authored)
    proven = rx.get("issued_on_basis") in ("manual", "corrected", "rx_51")
    if not proven or when is None or authored[:10] != rx["issued_on"]:
        missing.append("authoredOn")
        when = None
    order = deepcopy(common)
    requested = _requested(line, order["dosageInstruction"][0], missing)
    if missing:
        _reject(result, pos, _REQUEST, *missing)
    else:
        _emit(result, pos, _REQUEST, order, status="active", intent="order",
              authoredOn=authored, dispenseRequest=requested)

    if pos in deliveries and deliveries[pos] is None:
        _reject(result, pos, _DISPENSE, "delivery")
        return
    item = deliveries.get(pos, {})
    handed = _when(item.get("handed_over"), day=True)
    missing = []
    if (handed is None or (when and isinstance(handed, tuple) and handed < when)
            or (proven and (not when or not isinstance(handed, tuple)) and item["handed_over"][:10] < rx["issued_on"])):
        missing.append("whenHandedOver")
    quantity = _quantity(item.get("quantity"), item.get("unit"), "quantity", missing)
    if missing:
        _reject(result, pos, _DISPENSE, *missing)
    else:
        _emit(result, pos, _DISPENSE, common, status="completed", quantity=quantity,
              whenHandedOver=item["handed_over"])


def project(db, patient_id, prescription_id, *, allowed, expected_version, authored_on=None, deliveries=()):
    """認可済みの起動範囲で現行版を読み、患者は Patient/<id> で参照する。

    交付行の position は保存キーで、表示順ではない。交付数量は 2**63 未満の正の数に限り、
    Decimal は JSON 数値への変換で桁が失われない場合だけ受け付ける。
    """
    result = {"requests": [], "dispenses": [], "rejected": []}
    homecare_auth.require_level("read_only")
    rx = None
    if all(map(positive, (patient_id, prescription_id, expected_version))):
        with nullcontext() if db.in_transaction else read_snapshot(db):
            homecare_links.require_patient_scope(db, patient_id, allowed)
            homecare_links.require_row_patient_scope(db, "pharmacy_prescriptions", "prescription_id",
                                                     prescription_id, allowed)
            try:
                rx = _current(db, patient_id, prescription_id, expected_version)
            except (ValueError, KeyError, TypeError, RuntimeError, AttributeError, OverflowError):
                # 旧版の破損した指示・根拠の内容を拒否理由に含めない。
                rx = None
    if rx is None:
        for kind in (_REQUEST, _DISPENSE):
            _reject(result, None, kind, "prescription")
        return result
    actual = _deliveries(rx, deliveries, result)
    counts = Counter()
    for line in rx["lines"]:
        counts[line["rp_no"]] += 1
        _project_line(result, rx, line, counts[line["rp_no"]], authored_on, actual)
    return result
