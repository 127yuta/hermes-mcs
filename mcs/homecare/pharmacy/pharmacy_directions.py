"""処方編2.5の剤形・用法・用法補足。用量は薬品単位で照合し、日数と回数を混同しない。"""
from __future__ import annotations

from decimal import Decimal
import re
import unicodedata

import pharmacy_dosage as dosage
import pharmacy_usage_master as master

FORMS = {"1": "内服", "2": "頓服", "3": "外用", "4": "内服滴剤", "5": "注射", "6": "医療材料", "9": "不明"}
SUPPLEMENTS = {"1": "漸減", "2": "一包化", "3": "隔日", "4": "粉砕", "5": "用法の続き", "6": "部位", "7": "1回使用量"}
# Retain the ledger's grouping for the visit sheet and the next-date calculation. These are not drug-master form codes.
KINDS = {"1": "regular", "2": "prn", "3": "topical", "4": "other", "5": "injection", "6": "other", "9": "other"}
_FIELDS = {"form", "form_name", "code", "edition", "supplements"}


def valid_text(value, limit):
    """N fields have UTF-8 byte limits. Reject separators, line breaks, unpaired surrogates and empty values."""
    return (isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
            and not any(c in ",\u2028\u2029" or unicodedata.category(c).startswith("C") for c in value)
            and len(value.encode("utf-8")) <= limit)


def _supplements(items, errors):
    # 181 follows the order on the form. Kinds 5 and 6 carry text without a JAMI supplement or site code.
    if not isinstance(items, list) or len(items) > 99:
        errors.append("direction.supplements")
        return []
    supplements = []
    for index, item in enumerate(items, 1):
        if (not isinstance(item, dict) or set(item) != {"kind", "text"} or not isinstance(item["kind"], str)
                or item["kind"] not in SUPPLEMENTS or not valid_text(item["text"], 150) or item in supplements):
            errors.append(f"direction.supplements.{index}")
        else:
            supplements.append({"kind": item["kind"], "text": item["text"]})
    return supplements


def _check_details(entry, supplements, errors):
    extra = [item["text"] for item in supplements if item["kind"] == "5"]
    sites = [item["text"] for item in supplements if item["kind"] == "6"]
    if entry["site"] >= 2 and not sites:
        errors.append("direction.site")
    elif entry["site"] == 2 and not all(re.search("[左右両]", text) for text in sites):
        errors.append("direction.side")
    if any(entry[key] for key in ("guide", "condition", "timing", "clock", "interval")) and (
            not extra or all(text == entry["name"] or re.search("[○〇]", text) for text in extra)):
        errors.append("direction.extra")


def _direction(raw, name, errors):
    if not isinstance(raw, dict) or raw.keys() - _FIELDS:
        errors.append("direction")
        return {}, None
    form, label = raw.get("form"), raw.get("form_name", "")
    if not isinstance(form, str) or form not in FORMS:
        errors.append("direction.form")
        form = ""
    if label != "" and (form != "9" or not valid_text(label, 6)):
        errors.append("direction.form_name")
    if raw.get("edition") != master.EDITION:
        errors.append("direction.edition")
    supplements = _supplements(raw.get("supplements", []), errors)
    code = raw.get("code")
    entry = master.get(code)
    if not valid_text(name, 150):
        errors.append("usage")
    if code == master.DUMMY_CODE:
        # A specific official name cannot become a local alias of the dummy code.
        if isinstance(name, str) and master.match_name(name):
            errors.append("direction.code")
    elif entry is None:
        errors.append("direction.code")
    else:
        if entry["name"] != name:
            errors.append("usage")
        _check_details(entry, supplements, errors)
    return {"form": form, "form_name": label, "code": code, "edition": master.EDITION, "supplements": supplements}, entry


def _daily_count(entry, supplements, count, errors):
    if count is not None and (type(count) is not int or not 1 <= count <= 99):
        errors.append("per_day")
        return None
    if not entry:
        return count
    if entry["per_day"]:
        if count is not None and count != entry["per_day"]:
            errors.append("per_day")
        return entry["per_day"]
    if entry["variable"] and count is not None:
        errors.append("per_day")
    if entry["specify_count"]:
        # The count belongs in 181 as well. A stray number in a time, condition or site does not specify it.
        values = []
        for item in supplements:
            if item["kind"] == "5":
                text = "".join(unicodedata.normalize("NFKC", item["text"]).split())
                if part := re.fullmatch(r"(?:1日)?([0-9]{1,2})回", text):
                    values.append(int(part[1]))
        if not count:
            errors.append("per_day")
        if not values or any(value != count for value in values):
            errors.append("direction.extra")
    return count


def dispensing_quantity(line):
    """101 counts days or administrations. For a total already given in 201 the multiplier is exactly one."""
    form = line["direction"]["form"]
    return line.get("days") if form == "1" else line.get("times") if form == "2" else 1


def _compatibility_values(row):
    """Non-editable views for existing readers, derived from one authoritative set of quantities."""
    amount = row["dosage"]
    form = row["direction"]["form"]
    value, unit = amount["amount"], amount["unit"]
    single = value if form == "2" else amount["single"]
    daily = form == "1"
    return {"dose": dosage.with_unit(single, unit) if single else "",
            "daily_quantity": float(value) if daily else None, "quantity_unit": unit if daily else "",
            "total_quantity": None if daily else float(Decimal(value) * dispensing_quantity(row)),
            "total_unit": "" if daily else unit}


def clean(line, row, errors):
    """Validate shared 101/111/181 values and the current drug. No free-text interpretation on the write path."""
    direction, entry = _direction(line.get("direction"), line.get("usage"), errors)
    row["direction"] = direction
    form = direction.get("form")
    kind = row["line_kind"] = KINDS.get(form, "")
    if "line_kind" in line and line["line_kind"] != kind:
        errors.append("line_kind")
    if not row["rp_no"]:
        errors.append("rp_no")
    if form == "1" and not row["days"]:
        errors.append("days")
    if form == "2" and not row["times"]:
        errors.append("times")
    row["per_day"] = _daily_count(entry, direction.get("supplements", []), line.get("per_day"), errors)
    row["dosage"] = dosage.clean(line.get("dosage"), form=form, daily_count=row["per_day"], errors=errors)
    if errors:
        return
    for key, projected in _compatibility_values(row).items():
        # A read record may be sent back verbatim. Reject stale projections after a field was edited.
        if key in line and (isinstance(line[key], bool) or line[key] != projected):
            errors.append(key)
        row[key] = projected
