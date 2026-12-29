"""電子処方箋の薬品コード・名称と単位を、処方編201・211と単位設定の別紙に照らす。"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from pharmacy_directions import valid_text
import pharmacy_rx_exclusions as exclusions

_CODES = {
    "mhlw_medicine": re.compile(r"[0-9]{9}"),
    "mhlw_material": re.compile(r"[0-9]{9}"),
    "yj": re.compile(r"[0-9]{7}[A-Z][0-9]{4}"),
    # The ninth character can be a letter for an exception in the general-name master.
    "general_name": re.compile(r"[0-9]{7}[A-Z][A-Z0-9]ZZZ"),
}
# 処方編別表13 → 医薬品マスター第28項目。頓服・不明から投与経路は推定しない。
_MASTER_FORM = {"1": "1", "4": "1", "3": "6", "5": "4"}

# 201: discontinued placeholders. The unit annex also excludes the inpatient variants.
_UNAVAILABLE = {"666660000", "2000000X0000", "777770000", "630011001", "630011002", "632923201"}

# The insurance master can use a different billing unit, or none at all. Keep these exceptions
# keyed by the published YJ and receipt codes, not by a guessed ingredient or dosing schedule.
_FIXED_UNITS = {
    "2439400G1020": "キット", "622007102": "キット",
    "2439402G1029": "キット", "629903201": "キット",
    "2439403A1020": "筒", "622923201": "筒",
    "2646729S2035": "枚", "620007608": "枚",
}
_SHEETS = {"2482011F1020", "621982201", "2482011F1039", "622915701",
           "2482011F1047", "623003101", "2482013F1020", "622978101"}
_STARTER = {"2399019X1024", "622980301"}
_ENZYMES = {"7990002B2036", "610444134", "7990002B2044", "621201302"}


def excluded_medicines():
    """The same exclusion set applies to prescription suggestions and manual entry."""
    return exclusions.unavailable_codes().union(_UNAVAILABLE)


def valid_product_code(system, code):
    return (isinstance(system, str) and system in _CODES and isinstance(code, str)
            and bool(_CODES[system].fullmatch(code) and code.strip("0")) and code not in _UNAVAILABLE)


def _code_error(system, code):
    if not valid_product_code(system, code):
        return "drug_code"
    # 201 uses receipt code type 2 for both. A material label cannot make a patient-choice code usable.
    if system in ("mhlw_medicine", "mhlw_material") and code in exclusions.unavailable_codes():
        return "drug_code.patient_choice"
    return None


def product_key(system, code):
    """登録できないコードは、旧記録の照合でも製品の識別に使わない。"""
    return None if _code_error(system, code) else (system, code)


def _product(line, prefix, bad):
    system, code = line.get("code_system"), line.get("drug_code")
    material = line["direction"]["form"] == "6"
    name_valid = valid_text(line.get("drug_name"), 180)
    if not name_valid:
        bad.append(prefix + "drug_name")
    if not isinstance(system, str) or system not in _CODES or material != (system == "mhlw_material"):
        bad.append(prefix + "code_system")
        if not code:
            bad.append(prefix + "drug_code")
        return False
    if error := _code_error(system, code):
        bad.append(prefix + error)
        return False
    return name_valid


def _sheet_error(line, starter):
    """The published alternatives are whole sheets or one unit once daily for whole cycles."""
    dose = line["dosage"]
    # Both publications prohibit 211. They disagree on the starter pack's individual unit.
    if dose["conversion"]:
        return "conversion"
    if dose["unit"] == "シート":
        # 201 amounts have already been normalized, including removal of trailing zeros.
        return None if dose["amount"].isdigit() else "amount.sheet"
    if dose["unit"] != "錠" and not (starter and dose["unit"] == "カプセル"):
        return "unit"
    cycle = 7 if starter else 28
    if (line["direction"]["form"] != "1" or line.get("per_day") != 1 or dose["amount"] != "1"
            or not line.get("days") or line["days"] % cycle):
        return f"amount.cycle{cycle}"
    return None


def prescription_unit(code, unit):
    """Use the approved unit unless the annex specifies a different dispensing unit."""
    if code in _ENZYMES:
        return "20000単位"
    return _FIXED_UNITS.get(code) or (unit or "")


def form_conflicts(form, item):
    """読取の候補にも登録時と同じ剤形の矛盾だけを適用する。"""
    expected, actual = _MASTER_FORM.get(form), item.get("form_code")
    return expected is not None and actual in _MASTER_FORM.values() and actual != expected


def _lookup(codes):
    if not codes:
        return {}
    import drug_catalog
    import pharmacy_drug_search
    return drug_catalog.lookup_many(pharmacy_drug_search.config(), codes)


def attach_product_units(records):
    """Add display hints for exact matches across a page without changing saved lines."""
    candidates = [(record, str(position), line) for record in records
                  for position, line in enumerate(record["lines"], 1)
                  if line.get("code_system") == "mhlw_medicine"
                  and isinstance(line.get("drug_code"), str) and _CODES["mhlw_medicine"].fullmatch(line["drug_code"])]
    known = _lookup({line["drug_code"] for _, _, line in candidates})
    for record, position, line in candidates:
        code = line["drug_code"]
        item = known.get(code)
        if item and item["name"] == line.get("drug_name"):
            unit = prescription_unit(code, item.get("unit"))
            if unit.strip():
                record.setdefault("product_units", {})[position] = unit


def _unit_error(line, item):
    """Return the conflicting dosage field. The enclosing dosage validator checks decimal syntax."""
    dosage = line["dosage"]
    unit, standard, conversion = dosage["unit"], dosage["standard_unit"], dosage["conversion"]
    code = line["drug_code"]
    if code in _SHEETS or code in _STARTER or line["drug_name"].startswith("ドロエチ配合錠"):
        return _sheet_error(line, code in _STARTER)
    if code in _ENZYMES:
        # The annex's 20,000 is written without a comma in a record field.
        if unit == "g":
            if standard != "20000単位":
                return "standard_unit"
            return None if conversion == "2" else "conversion"
        if unit != "20000単位":
            return "unit"
        return "conversion" if conversion else None
    expected = unicodedata.normalize("NFKC", prescription_unit(code, item.get("unit")))
    if not expected:
        return None
    if standard and standard != expected:
        return "standard_unit"
    if unit != expected and not conversion:
        return "conversion"
    if unit == expected and conversion:
        return "conversion"
    return None


def _identity(item):
    form = item.get("form_code")
    return (item.get("generic_name") or "", item.get("unit") or "",
            form if form in _MASTER_FORM.values() else "", item.get("generic") is True)


def selection_digest(system, code, item):
    """Bind a picker choice to the displayed product, including annex unit overrides."""
    ingredient, unit, form, generic = _identity(item)
    fields = (system, code, item["name"], ingredient, prescription_unit(code, unit), form, generic)
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def validate(lines, bad, *, identities=None, selections=None):
    """Check one prescription in one approved lookup. Return positions requiring a check against the original.

    When requested, collect visible product details from the same lookup for the review digest.
    Only receipt medicine codes are indexed. Other systems and unknown products still require
    original transcription. The published patient-choice exclusions also apply without a dictionary.
    """
    products = []
    codes = set()
    for position, line in enumerate(lines, 1):
        prefix = f"lines.{position}."
        if not _product(line, prefix, bad):
            continue
        products.append((position, prefix, line))
        if line["code_system"] == "mhlw_medicine":
            codes.add(line["drug_code"])

    known = _lookup(codes)
    unverified = []
    for position, prefix, line in products:
        item = known.get(line["drug_code"], {}) if line["code_system"] == "mhlw_medicine" else {}
        if selections and position in selections:
            token = selections[position]
            if (not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token)
                    or not item or item["name"] != line["drug_name"]
                    or token != selection_digest(line["code_system"], line["drug_code"], item)):
                bad.append(prefix + "drug_name.selection")
                continue
        if item and identities is not None:
            identities[line["drug_code"]] = _identity(item)
        if not (item.get("unit") or "").strip():
            unverified.append(position)
        if item and item["name"] != line["drug_name"]:
            bad.append(prefix + "drug_name")
        if form_conflicts(line["direction"]["form"], item):
            bad.append(prefix + "direction.form.product")
        if line.get("dosage") and line["code_system"] != "mhlw_material":
            conflict = _unit_error(line, item)
            if conflict:
                bad.append(prefix + "dosage." + conflict)
    return unverified
