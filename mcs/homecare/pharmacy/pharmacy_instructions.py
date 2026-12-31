"""処方と調剤の版に結び付ける追加指示。既存の用量・用法・調製の欄を正本とする。"""
from __future__ import annotations

from collections import Counter, defaultdict
import json

import homecare_auth
from homecare_records import InvalidFields, calendar_date
from homecare_store import Conflict
from pharmacy_instruction_complex import (
    COMPLEX_KINDS,
    check_complex,
    clean_complex,
    is_narcotic_pca_confirmed,
    rate_missing_weight,
)
from pharmacy_instruction_fields import (
    CONFIRMATION_STATES,
    FieldValueError,
    calendar_span,
    clean_choice,
    clean_confirmation,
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
PRN_INTERVAL_MINUTES_MAX = 43200
# 提供開始までは無効。読取・比較は停止中も原表記を保つ。
PRN_INTERVAL_MINUTES_ENABLED = False
_FIELDS = {"kind", "status", "origin", "targets", "starts_on", "ends_on", "timings", "value"}
_STATES = ("unknown", "not_applicable", "omitted", "none", "conflict", "confirmed")
_KINDS = ("schedule", "packing", "processing", *COMPLEX_KINDS)
_ROUTED_INJECTIONS = ("injection", "continuous_infusion", "narcotic_pca")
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

# X05: 加工の投与経路（確認状態定数は pharmacy_instruction_fields で共有）
PROCESSING_ROUTES = ("oral", "enteral_tube", "other")

__all__ = [
    "CONFIRMATION_STATES",
    "MAX_INSTRUCTIONS",
    "MAX_STEPS",
    "PACKING_EXCLUSION_REASONS",
    "PACKING_SEPARATE_REASONS",
    "PRN_INTERVAL_MINUTES_ENABLED",
    "PRN_INTERVAL_MINUTES_MAX",
    "PROCESSING_ROUTES",
    "SCHEDULE_PATTERNS",
    "check_confirmations",
    "check_copied_instructions",
    "clean",
    "confirmation_blocker",
    "confirmations_retained",
    "course_line_keys",
    "has_prn_interval_minutes",
    "is_narcotic_pca_confirmed",
    "is_processing_confirmed",
    "mixture_conflicts",
    "ordered_targets",
    "positions",
]


def has_prn_interval_minutes(items):
    """Return True when any confirmed prn_conditional schedule carries min_interval_minutes."""
    return any(
        isinstance(item, dict)
        and item.get("kind") == "schedule"
        and item.get("status") == "confirmed"
        and isinstance(item.get("value"), dict)
        and item["value"].get("pattern") == "prn_conditional"
        and "min_interval_minutes" in item["value"]
        for item in (items or ())
    )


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


def _line_identity(line):
    # The reviewed source row can move. Each timing code stays paired with its ordered dose.
    return json.dumps([line.get(k) for k in (
        "drug_name", "code_system", "drug_code", "line_kind", "dosage", "dose", "route",
        "administration", "usage", "direction", "timings", "per_day", "interval_days",
        "days", "times", "started_on", "ended_on", "origin_position", "portion_codes")], sort_keys=True)


def course_line_keys(lines):
    """A unique product course can move. Repeated courses need the same occurrence and layout."""
    identities = [_line_identity(line) for line in lines]
    locations = {}
    for pos, (identity, line) in enumerate(zip(identities, lines), 1):
        locations.setdefault(identity, []).append((pos, line.get("rp_no"), line.get("mix_no")))
    # A position or an Rp number alone can be reused after deleting a sibling.
    return [(identity,) if len(locations[identity]) == 1 else (identity, pos, tuple(locations[identity]))
            for pos, identity in enumerate(identities, 1)]


def _target_binding(target, lines, groups, mixes, line_keys):
    scope = target["scope"]
    details = ()
    if scope == "group":
        group = groups[target["number"] - 1]
        details = (group["kind"], tuple(group["timings"]))
    elif scope == "mix":
        details = (mixes[target["number"] - 1]["ratio_text"],)
    # A written ratio follows the order of the drugs within the mixture.
    members = [line_keys[pos - 1] if line_keys is not None else _line_identity(lines[pos - 1])
               for pos in sorted(positions([target], lines, groups))]
    if scope != "mix":
        members.sort()
    return details, tuple(members)


def _binding(item, lines, groups, mixes, line_keys=None):
    """Resolve numbers within their own edition, preserving membership and repeated products."""
    targets = item["targets"]
    return targets[0]["scope"], tuple(sorted(_target_binding(t, lines, groups, mixes, line_keys) for t in targets))


def _map_components(value, resolve):
    """Component and diluent references follow the same line identity as the instruction."""
    def component(part):
        if "line_no" not in part:
            return part
        return {**part, "line_no": resolve(part["line_no"])}

    result = dict(value)
    if "components" in value:
        result["components"] = [component(part) for part in value["components"]]
    if "diluent" in value:
        result["diluent"] = component(value["diluent"])
    return result


def ordered_targets(items, numbers):
    """Bind a sealed edition to its ordered rows for editing and comparisons. Never change the seal."""
    ordered = []
    for index, item in enumerate(items, 1):
        try:
            refs = [{**ref, "number": numbers[ref["number"]]} if ref["scope"] == "line" else ref
                    for ref in item["targets"]]
            current = {**item, "targets": refs}
            if "value" in item:
                current["value"] = _map_components(item["value"], numbers.__getitem__)
        except KeyError:
            raise InvalidFields([f"instructions.{index}.targets"]) from None
        ordered.append(current)
    return ordered


def _signature(item, lines, groups, mixes, line_keys):
    """Compare a retained origin or confirmation with the corresponding sealed edition."""

    body = {k: v for k, v in item.items() if k != "targets"}
    if "value" in body:
        body["value"] = _map_components(item["value"], lambda number: line_keys[number - 1])
    return _binding(item, lines, groups, mixes, line_keys), json.dumps(body, sort_keys=True)


def _confirmation_signature(item, lines, prep, line_keys):
    """Tie a PCA check to this order and all overlapping injections on its actual products."""
    groups, mixes = prep["prep_groups"], prep["mixes"]
    binding, body = _signature(item, lines, groups, mixes, line_keys)
    if item["kind"] != "narcotic_pca":
        return binding, body

    # A line or RP can refer to a mixture without naming it. Bind the ratio to
    # all ingredients in table order, independently of the mixture number.
    members = {}
    for line, key in zip(lines, line_keys):
        if line.get("mix_no") is not None:
            members.setdefault(line["mix_no"], []).append(key)
    ratios = {mix["mix_no"]: mix["ratio_text"] for mix in mixes}

    def clinical(order):
        # A saved unconfirmed order can be checked again against the same source. A row
        # renumbering or a different origin reference alone does not change the instructions.
        order = dict(order)
        order.pop("origin", None)
        if "value" in order:
            order["value"] = {k: v for k, v in order["value"].items() if k != "confirmation"}
        numbers = {lines[n - 1].get("mix_no") for n in positions(order["targets"], lines, groups)} - {None}
        mixtures = tuple(sorted((ratios[n], tuple(members[n])) for n in numbers))
        return _signature(order, lines, groups, mixes, line_keys), mixtures

    selected = positions(item["targets"], lines, groups)
    related = [clinical(other) for other in prep.get("instructions", ())
               if other["kind"] in ("injection", "injection_mix", "continuous_infusion")
               and selected & positions(other["targets"], lines, groups)
               and _overlaps_period(item, other) and _overlaps_timings(item, other)]
    return (clinical(item), tuple(sorted(related, key=json.dumps))), body


def _take_recorded(recorded, signature):
    """Only one unambiguous prior instruction can exempt one submitted instruction."""
    if recorded[signature] != 1:
        return False
    del recorded[signature]
    return True


def _evidence(item):
    check = item.get("value", {}).get("confirmation", {})
    if "confirmed_by" in check:
        return check["confirmed_by"], check["evidence_version"], check["evidence_date"]


def check_confirmations(lines, prep, *, before, actor, copying=False):
    """Only the saving pharmacist can make a new judgement. Never move an old one to another drug."""
    checks = [(i, item, key) for i, item in enumerate(prep.get("instructions", ()), 1) if (key := _evidence(item))]
    if not checks:
        return
    previous = (before or {}).get("instructions", ())
    prior, held, recorded = {}, set(), Counter()
    old_keys = course_line_keys(before["lines"]) if previous else ()
    line_keys = course_line_keys(lines)
    for old in previous:
        if old["kind"] not in ("processing", "narcotic_pca"):
            continue
        signature = _confirmation_signature(old, before["lines"], before, old_keys)
        if key := _evidence(old):
            prior.setdefault(key, set()).add(signature[0])
            recorded[signature] += 1
        elif not copying:
            # An explicitly saved unconfirmed target can now be checked, even when the
            # same pharmacist and evidence remain in use on another line.
            held.add((old["kind"], _detail_key(old), signature[0]))
    for index, item, key in checks:
        signature = _confirmation_signature(item, lines, prep, line_keys)
        if not copying and _take_recorded(recorded, signature):
            continue
        # A matching source or an explicitly pending order permits a fresh check by its author only.
        if key in prior and signature[0] not in prior[key] and (item["kind"], _detail_key(item), signature[0]) not in held:
            raise InvalidFields([f"instructions.{index}.reconfirm"])
        if actor is not None:
            # actor は保存と pharmacy_period_confirmation_guard._fresh の事前検査が渡す。新しい確認は臨床の確定で、
            # 通常起動の保存は拒否する(事前検査が新しい確認を持ってここへ来るのは、ログインした薬剤師だけ)。
            homecare_auth.require_level("clinical_confirm")
            if key[0] != actor:
                raise InvalidFields([f"instructions.{index}.confirmed_by"])


def confirmations_retained(before, after, changed):
    """Whether an edition that moves rows keeps every check, adding none: each one must avoid the ``changed``
    rows of ``before`` and match exactly one check of ``after`` under the signature an ordinary correction uses."""
    def checks(course):
        return [item for item in course.get("instructions", ()) if "confirmation" in item.get("value", {})]

    held = checks(before)
    if any(positions(item["targets"], before["lines"], before["prep_groups"]) & changed for item in held):
        return False
    keys = course_line_keys(before["lines"])
    recorded = Counter(_confirmation_signature(item, before["lines"], before, keys) for item in held)
    keys = course_line_keys(after["lines"])
    return (all(_take_recorded(recorded, _confirmation_signature(item, after["lines"], after, keys))
                for item in checks(after)) and not recorded)


def _limited(item):
    value = item.get("value", {})
    return item.get("starts_on") or item.get("ends_on") or value.get("dates") or value.get("steps")


def _copy_restrictions(item):
    """Compare the original decision itself, even if the caller changed the origin or notes."""
    value = item.get("value", {})
    if proof := _evidence(item):
        yield "confirmation", proof
    if applied := value.get("applied_at"):
        yield "applied_at", applied
    if item["status"] == "confirmed" and _limited(item):
        schedule = json.dumps([value.get("dates"), value.get("steps")], sort_keys=True)
        yield "period", item["kind"], _detail_key(item), item.get("starts_on"), item.get("ends_on"), schedule
    delivery = value.get("delivery_form", {})
    for key in delivery.keys() - {"recipient", "container"}:
        yield "delivery", key, delivery[key], value.get("applied_at")


def _copy_signature(item, lines, prep, row_ids, *, clear_applied=False):
    """期間指定や前回の適用内容を消すときも、指示の種類・対象・服用時点を残して照合する。"""
    order = {k: v for k, v in item.items() if k != "origin"}
    if item["status"] == "confirmed" and (_limited(item) or clear_applied):
        order = {k: v for k, v in order.items() if k not in ("starts_on", "ends_on", "value")}
        order["status"] = "unknown"
    elif "value" in order:
        value = {k: v for k, v in order["value"].items() if k not in ("confirmation", "applied_at")}
        if "delivery_form" in value:
            value["delivery_form"] = {k: v for k, v in value["delivery_form"].items() if k in ("recipient", "container")}
        order["value"] = value
    return _signature(order, lines, prep["prep_groups"], prep["mixes"], row_ids), order["status"]


def _copy_row_ids(source, lines, prep):
    """除外行も含む元の版と一意に対応し、申告した元行とも一致する組だけを使う。"""
    import pharmacy_copy as copying

    regular = prep.get("regular_copy")
    declared = regular["positions"] if regular else prep.get("copy_row_ids")
    # 手入力行は元行を消費しない。複製した行同士の対応は、除外行を含む元の版全体と照合する。
    copied = [i for i in range(len(lines)) if declared is None or declared[i] is not None]
    pairs = copying.compare_details(copying.registered_lines(source), [lines[i] for i in copied],
                                    include_line_pairs=True)["line_pairs"]
    ids = [0] * len(lines)
    for old, new in pairs.items():
        index = copied[new - 1]
        if declared is None or declared[index] == old:
            ids[index] = old
    if regular and any(old and old != found for old, found in zip(declared, ids, strict=True)):
        raise InvalidFields(["regular_copy.positions"])
    return ids


def _copy_targets(item, binding, row_ids):
    """履歴と従来の前回Doでは、同じ対象への指示内容の編集を許す。成分・希釈液の対応は保つ。"""
    value = item.get("value", {})
    components = tuple(row_ids[part["line_no"] - 1] for part in value.get("components", ()) if "line_no" in part)
    diluent = value.get("diluent", {}).get("line_no")
    return (item["kind"], tuple(item.get("timings", ())), binding,
            components, row_ids[diluent - 1] if diluent else None)


def _check_preparations(source, lines, prep, original, row_ids):
    """追加指示がなくても、複製した群・混合を欠けた行や別の行に引き継がない。"""
    def bindings(rows, course, ids, scope, field):
        for number in range(1, len(course[field]) + 1):
            target = {"scope": scope, "number": number}
            yield _target_binding(target, rows, course["prep_groups"], course["mixes"], ids)

    for scope, field, suffix in (("group", "prep_groups", ".positions"), ("mix", "mixes", "")):
        recorded = Counter(bindings(source["lines"], source, original, scope, field))
        for number, signature in enumerate(bindings(lines, prep, row_ids, scope, field), 1):
            if any(signature[1]) and not _take_recorded(recorded, signature):
                raise InvalidFields([f"{field}.{number}{suffix}"])


def check_copied_instructions(source, lines, prep):
    """版を指定した複製では前回の実績・承認を転記せず、元の指示を同じ対象だけに結び付ける。"""
    previous = source.get("instructions", ())
    restricted = {key for item in previous for key in _copy_restrictions(item)}
    regular = "regular_copy" in prep
    inherited = []
    for index, item in enumerate(prep.get("instructions", ()), 1):
        carried = item["origin"]["kind"] == "prescription"
        if any(carried or key in restricted for key in _copy_restrictions(item)):
            raise InvalidFields([f"instructions.{index}.reconfirm"])
        if carried or regular and item in previous and any(
                prep["regular_copy"]["positions"][n - 1] for n in positions(item["targets"], lines, prep["prep_groups"])):
            inherited.append((index, item))
    if not regular and not inherited:
        return
    original = range(1, len(source["lines"]) + 1)
    row_ids = _copy_row_ids(source, lines, prep)
    recorded, by_target = Counter(), defaultdict(list)
    for old in previous:
        signature, status = _copy_signature(old, source["lines"], source, original)
        recorded[signature] += 1
        by_target[_copy_targets(old, signature[0], original)].append((signature, status, old))
    bodies = {body for _, body in recorded}
    for index, item in inherited:
        signature, status = _copy_signature(item, lines, prep, row_ids)
        if signature not in recorded:
            matches = by_target.get(_copy_targets(item, signature[0], row_ids), ())
            if len(matches) == 1:
                prior, prior_status, old = matches[0]
                if status == "unknown" and old.get("value", {}).get("applied_at"):
                    # 別の薬にも同じ未確認指示があり得る。対象ごとに元の適用内容を外す。
                    cleared, _ = _copy_signature(old, source["lines"], source, original, clear_applied=True)
                    valid = signature == cleared
                elif regular:
                    # 定期薬だけの写しで許すのは、適用内容を外して不明に戻すことだけ。
                    raise InvalidFields([f"instructions.{index}.targets"])
                elif signature[1] in bodies:
                    # 別の行からそのまま移した内容を、残った行に対する編集として受け付けない。
                    raise InvalidFields([f"instructions.{index}.targets"])
                else:
                    valid = prior_status == status == "confirmed"
                if not valid:
                    raise InvalidFields([f"instructions.{index}.reconfirm"])
                signature = prior
        if not _take_recorded(recorded, signature):
            raise InvalidFields([f"instructions.{index}.targets"])
    if regular:
        _check_preparations(source, lines, prep, original, row_ids)


def is_processing_confirmed(item):
    """Return True only when a processing instruction has an explicit pharmacist confirmation."""
    if not isinstance(item, dict) or item.get("kind") != "processing" or item.get("status") != "confirmed":
        return False
    value = item.get("value")
    if not isinstance(value, dict):
        return False
    confirmation = value.get("confirmation")
    return isinstance(confirmation, dict) and confirmation.get("status") == "confirmed"


def confirmation_blocker(item):
    """Check what a transcribed instruction still needs before dispensing can proceed."""
    kind = item.get("kind")
    if kind == "processing" and not is_processing_confirmed(item):
        return "processing_unconfirmed"
    if kind == "narcotic_pca" and not is_narcotic_pca_confirmed(item):
        return "narcotic_pca_unconfirmed"
    if kind == "continuous_infusion" and rate_missing_weight((item.get("value") or {}).get("rate")):
        return "status_unknown"
    return None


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


def _schedule(value, scope, period, *, allow_prn_interval_minutes=False):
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
        "prn_conditional": {
            "condition", "max_times", "max_per_day",
            "min_interval_hours", "min_interval_minutes", "quantity",
        },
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
        if "min_interval_hours" in value and "min_interval_minutes" in value:
            raise FieldValueError("min_interval_minutes")
        if "min_interval_hours" in value:
            interval = clean_positive_int(value["min_interval_hours"], "min_interval_hours", maximum=720)
            if max_per_day is not None and (max_per_day - 1) * interval >= 24:
                raise FieldValueError("min_interval_hours")
            result["min_interval_hours"] = interval
        if "min_interval_minutes" in value:
            if allow_prn_interval_minutes is not True:
                raise FieldValueError("min_interval_minutes")
            interval_min = clean_positive_int(
                value["min_interval_minutes"], "min_interval_minutes", maximum=PRN_INTERVAL_MINUTES_MAX)
            if max_per_day is not None and (max_per_day - 1) * interval_min >= 1440:
                raise FieldValueError("min_interval_minutes")
            result["min_interval_minutes"] = interval_min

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
        result["confirmation"] = clean_confirmation(value["confirmation"])
    return result


def _one(raw, lines, groups, mixes, before, copied_from, read, *, allow_prn_interval_minutes=False):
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
    unchanged = False
    if status == "confirmed":
        raw_value = raw.get("value")
        if kind == "schedule":
            item["value"] = _schedule(raw_value, scope, period, allow_prn_interval_minutes=allow_prn_interval_minutes)
        elif kind == "packing":
            item["value"] = _packing(raw_value, scope, selected, lines, groups, targets, period)
        elif kind == "processing":
            item["value"] = _processing(raw_value, scope, selected, groups, targets)
        else:
            # Retain an older edition only on the same rows. Dispensing still rechecks it.
            unchanged = bool(before and raw in before.get("instructions", ())
                             and selected == positions(targets, before["lines"], before["prep_groups"])
                             and all(lines[n - 1].get("rp_no") == before["lines"][n - 1].get("rp_no")
                                     and _line_identity(lines[n - 1]) == _line_identity(before["lines"][n - 1])
                                     for n in selected)
                             and _binding(raw, lines, groups, mixes) == _binding(
                                 raw, before["lines"], before["prep_groups"], before["mixes"]))
            item["value"] = clean_complex(kind, raw_value, scope, selected, lines, groups, targets,
                                          unchanged=unchanged, period=period)
    elif "value" in raw:
        raise FieldValueError("value")
    return item, selected, unchanged


def mixture_conflicts(item, rx):
    """Old sealed instructions remain readable. They cannot authorize contradictory dispensing."""
    if item.get("kind") not in COMPLEX_KINDS or item.get("status") != "confirmed":
        return False
    lines = rx["lines"]
    selected = positions(item["targets"], lines, rx.get("prep_groups", ()))
    if not selected or not all(1 <= pos <= len(lines) for pos in selected):
        return True
    try:
        period = any(name in item for name in ("starts_on", "ends_on", "timings"))
        check_complex(item["kind"], item["value"], item["targets"][0]["scope"], selected, lines, period)
        if item["kind"] in _ROUTED_INJECTIONS:
            others = ((other, positions(other["targets"], lines, rx.get("prep_groups", ())), False)
                      for other in rx["instructions"] if other["kind"] in _ROUTED_INJECTIONS and other is not item)
            _check_conflicts(others, item, selected, lines)
    except FieldValueError:
        return True
    return False


def _detail_key(item):
    if item["status"] != "confirmed":
        return None
    kind, value = item["kind"], item["value"]
    if kind == "schedule":
        return value.get("pattern")
    if kind in ("packing", "processing", "mixing"):
        return value.get("method")
    if kind == "topical_mix":
        site = value.get("site") or {}
        return (value.get("method"), site.get("location"), site.get("laterality"))
    if kind == "powder_liquid_mix":
        return (value.get("dosage_form"), value.get("method"))
    if kind == "injection":
        return (value.get("route"), value.get("technique"))
    if kind == "injection_mix":
        return value.get("prep_mode")
    if kind == "continuous_infusion":
        return (value.get("route"), value.get("applied_at"), value.get("change_kind"))
    if kind == "narcotic_pca":
        return (value.get("route"), value.get("applied_at"))
    return None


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


def _check_conflicts(accepted, item, selected, lines, *, unchanged=False):
    if item["status"] != "confirmed":
        return
    kind = item["kind"]
    routed = kind in _ROUTED_INJECTIONS
    if not routed and kind not in ("schedule", "packing", "processing"):
        return
    if routed:
        # The same route applies across injection kinds within each explicit RP.
        rps = {lines[pos - 1].get("rp_no") for pos in selected} - {None}
        selected = selected | {pos for pos, line in enumerate(lines, 1) if line.get("rp_no") in rps}
    for other, other_selected, other_unchanged in accepted:
        if other["status"] != "confirmed":
            continue
        if other["kind"] != kind and not (routed and other["kind"] in _ROUTED_INJECTIONS):
            continue
        if not (selected & other_selected):
            continue
        if not _overlaps_period(item, other) or not _overlaps_timings(item, other):
            continue
        if routed:
            if unchanged and other_unchanged:
                continue
            if kind == other["kind"] == "injection":
                if _detail_key(item) == _detail_key(other):
                    continue
            elif item["value"]["route"] == other["value"]["route"]:
                continue
        if kind == "processing" and item["value"]["method"] != other["value"]["method"]:
            continue
        raise FieldValueError("conflict")


def clean(db, raw, patient_id, lines, groups, mixes, *, before=None, copied_from=None, read=None,
          allow_prn_interval_minutes=False):
    """Validate against the new line set. Never carry old position references to a new set implicitly."""
    if not isinstance(raw, list) or len(raw) > MAX_INSTRUCTIONS:
        raise InvalidFields(["instructions"])
    result, accepted, seen, sources, pharmacist_checks = [], [], set(), set(), []
    previous = (before or {}).get("instructions", ())
    old_keys = course_line_keys(before["lines"]) if previous else ()
    recorded = Counter(_signature(old, before["lines"], before["prep_groups"], before["mixes"], old_keys)
                       for old in previous if "id" in old["origin"]
                       or "confirmed_by" in old.get("value", {}).get("confirmation", {}))
    line_keys = course_line_keys(lines) if recorded else ()
    for index, entry in enumerate(raw, 1):
        try:
            item, selected, unchanged = _one(
                entry, lines, groups, mixes, before, copied_from, read,
                allow_prn_interval_minutes=allow_prn_interval_minutes,
            )
            key = (item["kind"], _detail_key(item),
                   tuple(sorted((t["scope"], t.get("number", 0)) for t in item["targets"])),
                   tuple(item.get("timings", [])), item.get("starts_on"), item.get("ends_on"))
            if key in seen:
                raise FieldValueError("duplicate")
            _check_conflicts(accepted, item, selected, lines, unchanged=unchanged)
            seen.add(key)
            origin = item["origin"]
            # A retained reference is historical evidence. A new or changed one must belong
            # to the permitted source and pass the live patient and version check.
            retained = bool(recorded) and _take_recorded(recorded, _signature(item, lines, groups, mixes, line_keys))
            if "id" in origin and not retained:
                if origin["kind"] == "prescription" and origin["id"] not in (copied_from, (before or {}).get("prescription_id")):
                    raise FieldValueError("origin")
                sources.add((origin["kind"], origin["id"], origin["version"]))
            if not retained and item["kind"] in ("processing", "narcotic_pca") and item["status"] == "confirmed":
                confirmation = item["value"].get("confirmation")
                if confirmation and "confirmed_by" in confirmation:
                    pharmacist_checks.append((index, confirmation["confirmed_by"]))
            accepted.append((item, selected, unchanged))
            result.append(item)
        except ValueError as error:
            raise InvalidFields([f"instructions.{index}.{error}"]) from error
    _sources(db, patient_id, sources)
    _pharmacists(db, pharmacist_checks)
    return result
