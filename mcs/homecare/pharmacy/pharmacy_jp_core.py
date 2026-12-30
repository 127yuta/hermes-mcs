"""現行処方と薬別の交付実績を JP Core 1.2.0 の内服・外用リソースへ読み取り専用で変換する。"""
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
import math
import re

import homecare_auth
import homecare_links
from homecare_store import read_snapshot
from mcs_util import positive
import pharmacy_directions as directions
import pharmacy_dispensing_sources as sources
import pharmacy_dosage
import pharmacy_instructions as instructions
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
# JP Core 1.2.0 の内服・注射例で単位名と MERIT-9 の組を確認できるものだけ。
_UNITS = {"錠": "TAB", "本": "HON", "アンプル": "AMP"}
_KEYS = {"patient_id", "prescription_id", "version", "position", "handed_over", "quantity", "unit"}
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                        r"(?:\.[0-9]+)?(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))")


def _when(value, *, day=False):
    if isinstance(value, str):
        try:
            if day and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                return date.fromisoformat(value)
            if _TIMESTAMP.fullmatch(value):
                return datetime.fromisoformat(value)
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
    if (not rx["lines"] or rx["instruction_state"] not in ("empty", "cleared", "present")
            or any(line.get("unreadable_direction") for line in rx["lines"])
            or any(order["status"] != "confirmed" or instructions.confirmation_blocker(order)
                   or instructions.mixture_conflicts(order, rx)
                   for order in rx.get("instructions", ()))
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


def _common(rx, line, index):
    missing = []
    direction = line.get("direction") or {}
    form = direction.get("form")
    if form not in ("1", "2", "3") or directions.KINDS[form] != line["line_kind"]:
        missing.append("medicationReference" if form == "5" else "direction.form")
    if not positive(line["rp_no"]):
        missing.append("identifier.rpNumber")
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
    text = " ".join([line["usage"], *(item["text"] for item in direction["supplements"])])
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
    if not (positive(value) or type(value) is float and math.isfinite(value) and value > 0):
        missing.append(path + ".value")
    if not isinstance(unit, str) or unit not in _UNITS:
        missing.append(path + ".code")
    if missing:
        return None
    return {"value": value, "unit": unit, "system": _MHLW + "CodeSystem/MedicationUnitMERIT9Code",
            "code": _UNITS[unit]}


def _requested(line, missing):
    errors = []
    dose = pharmacy_dosage.clean(line["dosage"], form=line["direction"]["form"],
                                 daily_count=line["per_day"], errors=errors)
    count = directions.dispensing_quantity(line)
    value = None
    if not errors and positive(count) and count <= 999:
        total = Decimal(dose["amount"]) * count
        value = int(total) if total == total.to_integral() else float(total)
    return _quantity(value, dose["unit"], "dispenseRequest.quantity", missing)


def _resource(kind, common, **fields):
    return {"resourceType": kind, "meta": {"profile": [_CORE + "StructureDefinition/JP_" + kind]},
            **deepcopy(common), **fields}


def _project_line(result, rx, line, index, authored, deliveries):
    pos = line["position"]
    common, missing = _common(rx, line, index)
    if missing:
        for kind in (_REQUEST, _DISPENSE):
            _reject(result, pos, kind, *missing)
        return
    when = _when(authored)
    proven = rx.get("issued_on_basis") in ("manual", "corrected", "rx_51")
    if not proven or when is None or authored[:10] != rx["issued_on"]:
        missing.append("authoredOn")
        when = None
    requested = _requested(line, missing)
    if missing:
        _reject(result, pos, _REQUEST, *missing)
    else:
        result["requests"].append(_resource(_REQUEST, common, status="active", intent="order",
                                            authoredOn=authored, dispenseRequest={"quantity": requested}))

    if pos in deliveries and deliveries[pos] is None:
        _reject(result, pos, _DISPENSE, "delivery")
        return
    item = deliveries.get(pos, {})
    handed = _when(item.get("handed_over"), day=True)
    missing = []
    if (handed is None or (when and isinstance(handed, datetime) and handed < when)
            or (proven and (not when or not isinstance(handed, datetime)) and item["handed_over"][:10] < rx["issued_on"])):
        missing.append("whenHandedOver")
    quantity = _quantity(item.get("quantity"), item.get("unit"), "quantity", missing)
    if missing:
        _reject(result, pos, _DISPENSE, *missing)
    else:
        result["dispenses"].append(_resource(_DISPENSE, common, status="completed", quantity=quantity,
                                             whenHandedOver=item["handed_over"]))


def project(db, patient_id, prescription_id, *, allowed, expected_version, authored_on=None, deliveries=()):
    """認可済みの起動範囲で現行版を読む。交付行の position は保存キーで、表示順ではない。"""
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
            except (ValueError, KeyError, TypeError, RuntimeError):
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
