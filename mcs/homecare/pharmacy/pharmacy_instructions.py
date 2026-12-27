"""処方と調剤の版に結び付ける追加指示。既存の用量・用法・調製の欄を正本とする。"""
from __future__ import annotations

import json

from homecare_records import InvalidFields, calendar_date
from homecare_store import Conflict
from pharmacy_instruction_fields import (
    FieldValueError,
    calendar_span,
    clean_choice,
    clean_dates,
    clean_positive_int,
    clean_quantity,
    clean_targets,
    clean_text,
    clean_weekdays,
    count_weekdays,
)
import pharmacy_rp as rp
import pharmacy_staff

MAX_INSTRUCTIONS = 240
MAX_STEPS = 20
_FIELDS = {"kind", "status", "origin", "targets", "starts_on", "ends_on", "timings", "value"}
_STATES = ("unknown", "not_applicable", "omitted", "none", "conflict", "confirmed")
_KINDS = ("schedule", "packing", "processing", "mixing")
_METHODS = {
    "processing": ("crush", "divide", "decapsulate", "suspend"),
    "packing": ("one_pack", "separate", "excluded"),
    "mixing": ("compound", "at_use"),
}
_UNITS = ("錠", "カプセル", "包", "枚", "個", "本", "袋", "mg", "g", "μg", "mL", "単位")
_BASES = ("product", "ingredient", "potency")

# X03: 服用スケジュール（隔日・曜日・指定日・休薬周期・交互・漸増減・条件付き頓用）
SCHEDULE_PATTERNS = (
    "daily",
    "every_other_day",
    "weekdays",
    "specific_dates",
    "cycle",
    "alternating",
    "titration",
    "prn_conditional",
)
START_BASES = ("specified_date", "after_current_finish", "first_dose", "unknown")
CYCLE_PHASES = ("on", "off", "unknown")
TITRATION_DIRECTIONS = ("increase", "decrease", "custom")

# X04: 包外理由・別包理由
PACKING_EXCLUSION_REASONS = frozenset((*rp.PACK_EXCLUSIONS, "crushed_separate"))
PACKING_SEPARATE_REASONS = frozenset(
    ("powder", "crushed_separate", "timing", "dosage_form", "physician", "preference", "other")
)

# X05: 加工の投与経路と薬剤師による実行可否確認の状態
PROCESSING_ROUTES = ("oral", "enteral_tube", "other")
CONFIRMATION_STATES = ("unconfirmed", "confirmed", "contraindicated", "unknown")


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


def is_processing_confirmed(item):
    """Return True only when a processing instruction has an explicit pharmacist confirmation."""
    if not isinstance(item, dict) or item.get("kind") != "processing" or item.get("status") != "confirmed":
        return False
    value = item.get("value")
    if not isinstance(value, dict):
        return False
    confirmation = value.get("confirmation")
    return isinstance(confirmation, dict) and confirmation.get("status") == "confirmed"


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


def _pharmacists(db, checks):
    if not checks:
        return
    ids = sorted({staff_id for _, staff_id in checks})
    found = db.execute(
        "SELECT s.staff_id FROM staff s "
        "JOIN staff_qualifications q ON q.staff_id=s.staff_id "
        "WHERE s.active=1 AND q.code=? AND s.staff_id IN (SELECT value FROM json_each(?))",
        (pharmacy_staff.PHARMACIST, json.dumps(ids)),
    )
    valid = {row[0] for row in found}
    bad = [f"instructions.{index}.confirmed_by" for index, staff_id in checks if staff_id not in valid]
    if bad:
        raise InvalidFields(bad)


def _clean_timings_field(raw, field="timings"):
    errors = []
    slots = rp.clean_timings(raw, errors)
    if errors or not slots or len(slots) != len(raw):
        raise FieldValueError(field)
    return slots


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
        result["timings"] = _clean_timings_field(raw["timings"])
    return result


def _clean_step_quantity(raw, *, meanings=("single", "day", "total")):
    return clean_quantity(raw, units=_UNITS, bases=_BASES, meanings=meanings, allow_fraction=True)


def _clean_alternating_steps(raw):
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_STEPS:
        raise FieldValueError("steps")
    allowed = {"quantity", "per_day", "timings"}
    steps = []
    for entry in raw:
        if not isinstance(entry, dict) or entry.keys() - allowed or "quantity" not in entry:
            raise FieldValueError("steps")
        step = {"quantity": _clean_step_quantity(entry["quantity"])}
        if "per_day" in entry:
            step["per_day"] = clean_positive_int(entry["per_day"], "steps", maximum=24)
        if "timings" in entry:
            step["timings"] = _clean_timings_field(entry["timings"], "steps")
        steps.append(step)
    return steps


def _clean_titration_steps(raw, period, calendar_days):
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_STEPS:
        raise FieldValueError("steps")
    allowed = {"quantity", "days", "starts_on", "ends_on", "per_day", "timings"}
    steps, dated, total_days = [], [], 0
    all_have_days = True
    parent_start = period.get("starts_on")
    parent_end = period.get("ends_on")
    for entry in raw:
        if not isinstance(entry, dict) or entry.keys() - allowed or "quantity" not in entry:
            raise FieldValueError("steps")
        step = {"quantity": _clean_step_quantity(entry["quantity"])}
        if "per_day" in entry:
            step["per_day"] = clean_positive_int(entry["per_day"], "steps", maximum=24)
        if "timings" in entry:
            step["timings"] = _clean_timings_field(entry["timings"], "steps")
        for name in ("starts_on", "ends_on"):
            if name in entry:
                if not calendar_date(entry[name]):
                    raise FieldValueError("steps")
                step[name] = entry[name]
        s_start = step.get("starts_on")
        s_end = step.get("ends_on")
        if s_start and s_end and s_end < s_start:
            raise FieldValueError("steps")
        if parent_start and ((s_start and s_start < parent_start) or (s_end and s_end < parent_start)):
            raise FieldValueError("steps")
        if parent_end and ((s_start and s_start > parent_end) or (s_end and s_end > parent_end)):
            raise FieldValueError("steps")
        if "days" in entry:
            days = clean_positive_int(entry["days"], "steps")
            if s_start and s_end and days != calendar_span(s_start, s_end):
                raise FieldValueError("steps")
            step["days"] = days
            total_days += days
        else:
            all_have_days = False
        if s_start or s_end:
            dated.append((s_start or "0000-01-01", s_end or "9999-12-31"))
        steps.append(step)
    # 段階同士の期間重複は拒否する。欠落期間（ギャップ）は勝手に休薬にせず保持する。
    for idx, (a_start, a_end) in enumerate(dated):
        for b_start, b_end in dated[idx + 1:]:
            if a_start <= b_end and b_start <= a_end:
                raise FieldValueError("steps")
    if all_have_days and calendar_days is not None and total_days > calendar_days:
        raise FieldValueError("steps")
    return steps


def _schedule(value, scope, period):
    if scope not in ("prescription", "rp", "line"):
        raise FieldValueError("targets")
    if not isinstance(value, dict):
        raise FieldValueError("value")
    pattern = clean_choice(value.get("pattern"), "pattern", SCHEDULE_PATTERNS)
    common = {"pattern", "start_basis", "calendar_days", "dose_days"}
    pattern_fields = {
        "daily": {"quantity", "per_day"},
        "every_other_day": {"quantity", "per_day"},
        "weekdays": {"weekdays", "quantity", "per_day"},
        "specific_dates": {"dates", "quantity", "per_day"},
        "cycle": {"on_days", "off_days", "cycles", "phase", "quantity", "per_day"},
        "alternating": {"steps"},
        "titration": {"steps", "direction"},
        "prn_conditional": {"condition", "max_times", "max_per_day", "min_interval_hours", "quantity"},
    }[pattern]
    if value.keys() - (common | pattern_fields):
        raise FieldValueError("value")
    result = {"pattern": pattern}

    starts_on = period.get("starts_on")
    ends_on = period.get("ends_on")
    span = calendar_span(starts_on, ends_on) if starts_on and ends_on else None

    if "start_basis" in value:
        basis = clean_choice(value["start_basis"], "start_basis", START_BASES)
        if basis == "specified_date" and not starts_on:
            raise FieldValueError("starts_on")
        if basis == "unknown" and starts_on:
            raise FieldValueError("starts_on")
        result["start_basis"] = basis

    calendar_days = None
    if "calendar_days" in value:
        calendar_days = clean_positive_int(value["calendar_days"], "calendar_days")
        if span is not None and calendar_days != span:
            raise FieldValueError("calendar_days")
        result["calendar_days"] = calendar_days

    dose_days = None
    if "dose_days" in value:
        dose_days = clean_positive_int(value["dose_days"], "dose_days")
        if calendar_days is not None and dose_days > calendar_days:
            raise FieldValueError("dose_days")
        if span is not None and dose_days > span:
            raise FieldValueError("dose_days")
        result["dose_days"] = dose_days

    if "per_day" in value:
        result["per_day"] = clean_positive_int(value["per_day"], "per_day", maximum=24)
    if "quantity" in value:
        meanings = ("single", "total") if pattern == "prn_conditional" else ("single", "day", "total")
        result["quantity"] = _clean_step_quantity(value["quantity"], meanings=meanings)

    if pattern == "every_other_day":
        limit = span if span is not None else calendar_days
        if limit is not None and dose_days is not None and dose_days > (limit + 1) // 2:
            raise FieldValueError("dose_days")
    elif pattern == "weekdays":
        days = clean_weekdays(value.get("weekdays"), "weekdays")
        if span is not None:
            matched = count_weekdays(starts_on, ends_on, days)
            if matched == 0:
                raise FieldValueError("weekdays")
            if dose_days is not None and dose_days > matched:
                raise FieldValueError("dose_days")
        result["weekdays"] = days
    elif pattern == "specific_dates":
        dates = clean_dates(value.get("dates"), "dates")
        if (starts_on and dates[0] < starts_on) or (ends_on and dates[-1] > ends_on):
            raise FieldValueError("dates")
        if dose_days is not None and dose_days != len(dates):
            raise FieldValueError("dose_days")
        result["dates"] = dates
    elif pattern == "cycle":
        on_days = clean_positive_int(value.get("on_days"), "on_days", maximum=365)
        off_days = clean_positive_int(value.get("off_days"), "off_days", maximum=365)
        result["on_days"] = on_days
        result["off_days"] = off_days
        if "cycles" in value:
            cycles = clean_positive_int(value["cycles"], "cycles", maximum=365)
            if dose_days is not None and dose_days > cycles * on_days:
                raise FieldValueError("dose_days")
            if calendar_days is not None and calendar_days > cycles * (on_days + off_days):
                raise FieldValueError("calendar_days")
            result["cycles"] = cycles
        if "phase" in value:
            result["phase"] = clean_choice(value["phase"], "phase", CYCLE_PHASES)
    elif pattern == "alternating":
        result["steps"] = _clean_alternating_steps(value.get("steps"))
    elif pattern == "titration":
        if "direction" in value:
            result["direction"] = clean_choice(value["direction"], "direction", TITRATION_DIRECTIONS)
        result["steps"] = _clean_titration_steps(value.get("steps"), period, calendar_days)
    elif pattern == "prn_conditional":
        result["condition"] = clean_text(value.get("condition"), "condition", max_length=120)
        if "max_times" in value:
            result["max_times"] = clean_positive_int(value["max_times"], "max_times", maximum=999)
        max_per_day = None
        if "max_per_day" in value:
            max_per_day = clean_positive_int(value["max_per_day"], "max_per_day", maximum=24)
            result["max_per_day"] = max_per_day
        if "min_interval_hours" in value:
            interval = clean_positive_int(value["min_interval_hours"], "min_interval_hours", maximum=720)
            if max_per_day is not None and (max_per_day - 1) * interval >= 24:
                raise FieldValueError("min_interval_hours")
            result["min_interval_hours"] = interval

    return result


def _line_one_pack_conflicts(position, line, groups, timings):
    """Return True when a line-level or group-level one_pack mark conflicts with an excluded instruction."""
    if not line.get("one_pack"):
        return False
    if not timings:
        return True
    member_groups = [g for g in groups if g["kind"] == "one_pack" and position in g["positions"]]
    if not member_groups:
        return True
    requested = set(timings)
    for group in member_groups:
        group_timings = group.get("timings") or []
        if not group_timings or (requested & set(group_timings)):
            return True
    return False


def _packing(value, scope, selected, lines, groups, targets, period):
    if not isinstance(value, dict):
        raise FieldValueError("value")
    method = clean_choice(value.get("method"), "method", _METHODS["packing"])
    allowed = {
        "one_pack": {"method", "group_label"},
        "separate": {"method", "reason", "note", "group_label"},
        "excluded": {"method", "exclusion_reason", "exclusion_note"},
    }[method]
    if value.keys() - allowed:
        raise FieldValueError("value")
    if scope == "group" and any(groups[ref["number"] - 1]["kind"] != method for ref in targets):
        raise FieldValueError("targets")
    if scope == "mix":
        raise FieldValueError("targets")
    if method == "one_pack" and any(lines[n - 1].get("pack_exclusion") for n in selected):
        raise FieldValueError("targets")
    if method == "excluded" and any(
            _line_one_pack_conflicts(n, lines[n - 1], groups, period.get("timings")) for n in selected):
        raise FieldValueError("targets")

    result = {"method": method}
    if "group_label" in value:
        result["group_label"] = clean_text(value["group_label"], "group_label", max_length=40)
    if method == "excluded":
        reason = None
        if "exclusion_reason" in value:
            reason = clean_choice(value["exclusion_reason"], "exclusion_reason", PACKING_EXCLUSION_REASONS)
            result["exclusion_reason"] = reason
        if "exclusion_note" in value:
            if reason is None:
                raise FieldValueError("exclusion_reason")
            result["exclusion_note"] = clean_text(value["exclusion_note"], "exclusion_note", max_length=100)
        elif reason == "other":
            raise FieldValueError("exclusion_note")
    elif method == "separate":
        reason = None
        if "reason" in value:
            reason = clean_choice(value["reason"], "reason", PACKING_SEPARATE_REASONS)
            result["reason"] = reason
        if "note" in value:
            if reason is None:
                raise FieldValueError("reason")
            result["note"] = clean_text(value["note"], "note", max_length=100)
        elif reason == "other":
            raise FieldValueError("note")
    return result


def _clean_confirmation(raw):
    if not isinstance(raw, dict):
        raise FieldValueError("confirmation")
    allowed = {"status", "evidence_source", "evidence_version", "evidence_date", "confirmed_by", "note"}
    if raw.keys() - allowed:
        raise FieldValueError("confirmation")
    status = clean_choice(raw.get("status"), "confirmation", CONFIRMATION_STATES)
    result = {"status": status}
    if "evidence_source" in raw:
        result["evidence_source"] = clean_text(raw["evidence_source"], "evidence_source", max_length=100)
    if "evidence_version" in raw:
        result["evidence_version"] = clean_text(raw["evidence_version"], "evidence_version", max_length=60)
    if "evidence_date" in raw:
        if not calendar_date(raw["evidence_date"]):
            raise FieldValueError("evidence_date")
        result["evidence_date"] = raw["evidence_date"]
    if "confirmed_by" in raw:
        result["confirmed_by"] = clean_positive_int(raw["confirmed_by"], "confirmed_by", maximum=2**63 - 1)
    if "note" in raw:
        result["note"] = clean_text(raw["note"], "note", max_length=200)

    if status in ("confirmed", "contraindicated"):
        if "confirmed_by" not in result:
            raise FieldValueError("confirmed_by")
        if "evidence_version" not in result:
            raise FieldValueError("evidence_version")
        if "evidence_date" not in result:
            raise FieldValueError("evidence_date")
    elif "confirmed_by" in result:
        raise FieldValueError("confirmed_by")
    return result


def _processing(value, scope, selected, groups, targets):
    if not isinstance(value, dict):
        raise FieldValueError("value")
    allowed = {"method", "quantity", "product_digest", "route", "note", "confirmation"}
    if value.keys() - allowed:
        raise FieldValueError("value")
    method = clean_choice(value.get("method"), "method", _METHODS["processing"])
    if scope == "group" and any(groups[ref["number"] - 1]["kind"] != method for ref in targets):
        raise FieldValueError("targets")
    if scope == "mix":
        raise FieldValueError("targets")
    result = {"method": method}
    if "quantity" in value:
        if len(selected) != 1:
            raise FieldValueError("quantity")
        result["quantity"] = clean_quantity(
            value["quantity"], units=_UNITS, bases=_BASES,
            meanings=("single", "day", "total"), allow_fraction=True)
    if "product_digest" in value:
        result["product_digest"] = clean_text(value["product_digest"], "product_digest", max_length=128)
    if "route" in value:
        result["route"] = clean_choice(value["route"], "route", PROCESSING_ROUTES)
    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=100)
    if "confirmation" in value:
        result["confirmation"] = _clean_confirmation(value["confirmation"])
    return result


def _mixing(value, scope, selected, groups, targets):
    if not isinstance(value, dict) or value.keys() - {"method", "quantity"}:
        raise FieldValueError("value")
    method = clean_choice(value.get("method"), "method", _METHODS["mixing"])
    if scope == "group" and any(groups[ref["number"] - 1]["kind"] != method for ref in targets):
        raise FieldValueError("targets")
    if method == "compound" and (scope != "mix" or len(targets) != 1):
        raise FieldValueError("targets")
    result = {"method": method}
    if "quantity" in value:
        result["quantity"] = clean_quantity(
            value["quantity"], units=_UNITS, bases=_BASES,
            meanings=("container", "preparation"), allow_fraction=False)
    return result


def _one(raw, lines, groups, mixes, before, copied_from, read):
    if not isinstance(raw, dict) or raw.keys() - _FIELDS:
        raise FieldValueError("fields")
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _KINDS:
        raise FieldValueError("kind")
    status = raw.get("status")
    if status not in _STATES:
        raise FieldValueError("status")
    targets = clean_targets(raw.get("targets"), lines, groups, mixes)
    selected = positions(targets, lines, groups)
    if not selected:
        raise FieldValueError("targets")
    origin = _origin(raw.get("origin"), before, copied_from, read)
    period = _period(raw)
    item = {"kind": kind, "status": status, "origin": origin, "targets": targets, **period}
    scope = targets[0]["scope"]
    if status == "confirmed":
        raw_value = raw.get("value")
        if kind == "schedule":
            item["value"] = _schedule(raw_value, scope, period)
        elif kind == "packing":
            item["value"] = _packing(raw_value, scope, selected, lines, groups, targets, period)
        elif kind == "processing":
            item["value"] = _processing(raw_value, scope, selected, groups, targets)
        else:
            item["value"] = _mixing(raw_value, scope, selected, groups, targets)
    elif "value" in raw:
        raise FieldValueError("value")
    return item, selected


def _overlaps_period(a, b):
    a_start = a.get("starts_on") or "0000-01-01"
    a_end = a.get("ends_on") or "9999-12-31"
    b_start = b.get("starts_on") or "0000-01-01"
    b_end = b.get("ends_on") or "9999-12-31"
    return a_start <= b_end and b_start <= a_end


def _overlaps_timings(a, b):
    a_timings = a.get("timings")
    b_timings = b.get("timings")
    if not a_timings or not b_timings:
        return True
    return bool(set(a_timings) & set(b_timings))


def _check_conflicts(accepted, item, selected):
    if item["status"] != "confirmed":
        return
    kind = item["kind"]
    if kind not in ("schedule", "packing", "processing"):
        return
    for other, other_selected in accepted:
        if other["status"] != "confirmed" or other["kind"] != kind:
            continue
        if not (selected & other_selected):
            continue
        if not _overlaps_period(item, other) or not _overlaps_timings(item, other):
            continue
        if kind == "processing" and item["value"]["method"] != other["value"]["method"]:
            continue
        raise FieldValueError("conflict")


def clean(db, raw, patient_id, lines, groups, mixes, *, before=None, copied_from=None, read=None):
    """Validate against the new line set. Never carry old position references to a new set implicitly."""
    if not isinstance(raw, list) or len(raw) > MAX_INSTRUCTIONS:
        raise InvalidFields(["instructions"])
    result, accepted, seen, sources, pharmacist_checks = [], [], set(), set(), []
    for index, entry in enumerate(raw, 1):
        try:
            item, selected = _one(entry, lines, groups, mixes, before, copied_from, read)
            detail_tag = item["value"].get("method") or item["value"].get("pattern") if item["status"] == "confirmed" else None
            key = (item["kind"], detail_tag, tuple(sorted((t["scope"], t.get("number", 0)) for t in item["targets"])),
                   tuple(item.get("timings", [])), item.get("starts_on"), item.get("ends_on"))
            if key in seen:
                raise FieldValueError("duplicate")
            _check_conflicts(accepted, item, selected)
            seen.add(key)
            origin = item["origin"]
            if "id" in origin:
                sources.add((origin["kind"], origin["id"], origin["version"]))
            if item["kind"] == "processing" and item["status"] == "confirmed":
                confirmation = item["value"].get("confirmation")
                if confirmation and "confirmed_by" in confirmation:
                    pharmacist_checks.append((index, confirmation["confirmed_by"]))
            accepted.append((item, selected))
            result.append(item)
        except ValueError as error:
            raise InvalidFields([f"instructions.{index}.{error}"]) from error
    _sources(db, patient_id, sources)
    _pharmacists(db, pharmacist_checks)
    return result
