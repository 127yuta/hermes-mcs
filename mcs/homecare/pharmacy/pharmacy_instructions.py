"""処方と調剤の版に結び付ける追加指示。既存の用量・用法・調製の欄を正本とする。"""
from __future__ import annotations

import json

from homecare_records import InvalidFields, calendar_date
from homecare_store import Conflict
from pharmacy_instruction_fields import FieldValueError, clean_quantity, clean_targets
import pharmacy_rp as rp

MAX_INSTRUCTIONS = 240
_FIELDS = {"kind", "status", "origin", "targets", "starts_on", "ends_on", "timings", "value"}
_STATES = ("unknown", "not_applicable", "omitted", "none", "conflict", "confirmed")
_METHODS = {"processing": ("crush", "divide", "decapsulate", "suspend"),
            "packing": ("one_pack", "separate", "excluded"),
            "mixing": ("compound", "at_use")}
_UNITS = ("錠", "カプセル", "包", "枚", "個", "本", "袋", "mg", "g", "μg", "mL", "単位")
_BASES = ("product", "ingredient", "potency")


def positions(targets, lines, groups):
    """Resolve the explicitly selected scope within a single normalized revision."""
    scope = targets[0]["scope"]
    if scope == "prescription":
        return set(range(1, len(lines) + 1))
    numbers = {ref["number"] for ref in targets}
    if scope == "line":
        return numbers
    if scope == "group":
        return {p for group in groups if group["group_no"] in numbers for p in group["positions"]}
    field = "mix_no" if scope == "mix" else "rp_no"
    return {pos for pos, line in enumerate(lines, 1) if line.get(field) in numbers}


def _origin(value, before, copied_from, read):
    if not isinstance(value, dict):
        raise FieldValueError("origin")
    kind = value.get("kind")
    if kind in ("manual", "corrected"):
        if value.keys() != {"kind"} or (kind == "corrected" and not (read or before or copied_from)):
            raise FieldValueError("origin")
        return {"kind": kind}
    if kind not in ("prescription", "dispensing") or value.keys() != {"kind", "id", "version"}:
        # The reader, never the submitted form, supplies an unedited original.
        raise FieldValueError("origin")
    if any(type(value[field]) is not int or not 0 < value[field] < 2**63 for field in ("id", "version")):
        raise FieldValueError("origin")
    if kind == "prescription" and value["id"] not in (copied_from, (before or {}).get("prescription_id")):
        raise FieldValueError("origin")
    return dict(value)


def _sources(db, patient_id, sources):
    # Validate all selected references for this patient without one query per instruction.
    for kind, table, key, active in (
            ("prescription", "pharmacy_prescriptions", "prescription_id", "voided_at IS NULL"),
            ("dispensing", "pharmacy_dispensing_sources", "read_source_id", "state!='voided'")):
        requested = {(number, version) for name, number, version in sources if name == kind}
        if not requested:
            continue
        found = db.execute(f"SELECT {key},version FROM {table} WHERE patient_id=? AND {active} AND {key} IN "
                           "(SELECT value FROM json_each(?))",
                           (patient_id, json.dumps([number for number, _ in requested])))
        if {tuple(row) for row in found} != requested:
            raise Conflict("version_conflict")


def _period(raw):
    result = {}
    for name in ("starts_on", "ends_on"):
        if name in raw:
            if not calendar_date(raw[name]):
                raise FieldValueError(name)
            result[name] = raw[name]
    if result.get("starts_on", "") > result.get("ends_on", "9999-12-31"):
        raise FieldValueError("ends_on")
    if "timings" in raw:
        errors = []
        slots = rp.clean_timings(raw["timings"], errors)
        if errors or not slots or len(slots) != len(raw["timings"]):
            raise FieldValueError("timings")
        result["timings"] = slots
    return result


def _preparation(kind, value, scope, selected, lines, groups, targets):
    if not isinstance(value, dict) or value.keys() - {"method", "quantity"}:
        raise FieldValueError("value")
    method = value.get("method")
    if method not in _METHODS[kind]:
        raise FieldValueError("method")
    if scope == "group" and any(groups[ref["number"] - 1]["kind"] != method for ref in targets):
        raise FieldValueError("targets")
    if scope == "mix" and kind != "mixing":
        raise FieldValueError("targets")
    if method == "one_pack" and any(lines[n - 1].get("pack_exclusion") for n in selected):
        raise FieldValueError("targets")
    if method == "excluded" and any(lines[n - 1].get("one_pack") for n in selected):
        raise FieldValueError("targets")
    if method == "compound" and (scope != "mix" or len(targets) != 1):
        raise FieldValueError("targets")
    result = {"method": method}
    if "quantity" in value:
        if kind == "packing" or (kind == "processing" and len(selected) != 1):
            raise FieldValueError("quantity")
        result["quantity"] = clean_quantity(
            value["quantity"], units=_UNITS, bases=_BASES,
            meanings=("single", "day", "total") if kind == "processing" else ("container", "preparation"),
            allow_fraction=kind == "processing")
    return result


def _one(raw, lines, groups, mixes, before, copied_from, read):
    if not isinstance(raw, dict) or raw.keys() - _FIELDS:
        raise FieldValueError("fields")
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _METHODS:
        raise FieldValueError("kind")
    status = raw.get("status")
    if status not in _STATES:
        raise FieldValueError("status")
    targets = clean_targets(raw.get("targets"), lines, groups, mixes)
    selected = positions(targets, lines, groups)
    if not selected:
        raise FieldValueError("targets")
    origin = _origin(raw.get("origin"), before, copied_from, read)
    item = {"kind": kind, "status": status, "origin": origin, "targets": targets, **_period(raw)}
    if status == "confirmed":
        item["value"] = _preparation(kind, raw.get("value"), targets[0]["scope"], selected, lines, groups, targets)
    elif "value" in raw:
        raise FieldValueError("value")
    return item


def clean(db, raw, patient_id, lines, groups, mixes, *, before=None, copied_from=None, read=None):
    """Validate against the new line set. Never carry old position references to a new set implicitly."""
    if not isinstance(raw, list) or len(raw) > MAX_INSTRUCTIONS:
        raise InvalidFields(["instructions"])
    result, seen, sources = [], set(), set()
    for index, entry in enumerate(raw, 1):
        try:
            item = _one(entry, lines, groups, mixes, before, copied_from, read)
            key = (item["kind"], tuple(sorted((t["scope"], t.get("number", 0)) for t in item["targets"])),
                   tuple(item.get("timings", [])), item.get("starts_on"), item.get("ends_on"))
            if key in seen:
                raise FieldValueError("duplicate")
            seen.add(key)
            origin = item["origin"]
            if "id" in origin:
                sources.add((origin["kind"], origin["id"], origin["version"]))
            result.append(item)
        except ValueError as error:
            raise InvalidFields([f"instructions.{index}.{error}"]) from error
    _sources(db, patient_id, sources)
    return result
