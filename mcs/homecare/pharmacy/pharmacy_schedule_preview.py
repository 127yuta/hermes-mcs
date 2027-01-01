"""服用予定の変更前後プレビューと適用前再照合（#1782）。

入力の処方案・フォーム・Undo・次回候補・保存内容は変更せず、#1781 の予定展開を
変更前後へ適用して、集合差・固定末・日数入力・根拠変更・保留/除外を返す。
"""
from __future__ import annotations

import datetime
from collections import Counter, defaultdict
from dataclasses import dataclass

from homecare_records import InvalidFields, calendar_date
from mcs_util import payload_hash
import pharmacy_dose_schedule as dose_schedule
import pharmacy_schedule_projection as schedule_projection
from pharmacy_medication_changes import SLOTS
from pharmacy_prescriptions import period_end
import pharmacy_rp

OPERATION_KINDS = frozenset({"line", "days", "started_on"})
DAYS_INPUTS = frozenset({"prescription_days", "on_hand_days", "dispensing_plan_days", "effective_days"})
TARGET_KEYS = ("positions", "rp_nos", "row_uids", "drug_keys")
SNAPSHOT_CATEGORIES = ("scope", "versions", "usage", "change_date", "shared", "exclusions", "period", "supply", "basis")
_MANUAL_ORIGINS = frozenset({"manual", "manual_retype_auto", "batch_reference", "cleared", "explicit_clear"})
_META_VERSION_KEYS = ("patient_id", "generation", "source_key", "prescription_id", "prescription_version", "instruction_version", "version", "revision")
_META_CHANGE_KEYS = ("issued_on", "changed_on", "change_date")
_USAGE_KEYS = (
    "drug_name", "code_system", "drug_code", "drug_key", "usage_read", "line_kind", "direction", "timings", "usage", "free_text", "per_day",
    "interval_days", "times", "schedule_pattern", "steps", "instructions", "schedule_instructions", "holds", "interruptions",
    "comment", "paper_schedule_untranscribed", "route", "administration", "infusion", "continuous", "unreadable_direction", "unreadable_instructions",
)
_PERIOD_KEYS = (
    "issued_on", "ended_on", "ends_on", "days", "calendar_days", "consecutive_days", "dose_days", "days_kind", "started_on", "starts_on", "first_timing",
    "last_timing", "start_basis", "origin", "start_origin", "end_origin", "period_origin", "manual_edited", "manual_override",
    "individually_edited",
)
_BASIS_COMPARE_KEYS = (
    "prescription_id", "prescription_version", "instruction_version", "start_basis", "days_kind", "timing_source",
    "previous_prescription_id", "previous_version", "previous_position", "previous_stored_position",
    "end_derivation", "previous_started_on", "previous_ended_on", "previous_span_days", "previous_days",
)
_UNCONFIRMED_PREVIOUS = {"period_unconfirmed", "previous_voided", "previous_version_mismatch", "period_version_mismatch",
                         "previous_period_unknown", "period_conflict", "explicit_end_mismatch", "previous_days_invalid",
                         "substituted_date_forbidden", "previous_period_reversed"}


def _require(ok, field):
    if not ok:
        raise InvalidFields([field])


def _pos_int(value):
    return type(value) is int and value >= 1


def _valid_uid(value):
    return _pos_int(value) or isinstance(value, str) and bool(value.strip())


def _digest(value, field="values"):
    try:
        return payload_hash(value)
    except (TypeError, ValueError, RecursionError):
        raise InvalidFields([field]) from None


def _operation(raw):
    _require(isinstance(raw, dict), "operation")
    kind = raw.get("kind")
    _require(isinstance(kind, str) and kind in OPERATION_KINDS, "operation.kind")
    targets = raw.get("targets")
    _require(isinstance(targets, dict) and not set(targets) - set(TARGET_KEYS), "operation.targets")
    normalized = dict(raw)
    normalized_targets = {}
    for key in TARGET_KEYS:
        values = targets.get(key, [])
        _require(isinstance(values, (list, tuple)), f"operation.targets.{key}")
        if key in ("positions", "rp_nos"):
            _require(all(_pos_int(value) for value in values), f"operation.targets.{key}")
        elif key == "row_uids":
            _require(all(_valid_uid(value) for value in values), f"operation.targets.{key}")
        else:
            _require(all(isinstance(value, str) and bool(value.strip()) for value in values), f"operation.targets.{key}")
        normalized_targets[key] = sorted(set(values), key=lambda v: (type(v).__name__, v))
    _require(any(normalized_targets.values()), "operation.targets")
    normalized["targets"] = normalized_targets
    days_input = raw.get("days_input", "prescription_days")
    _require(isinstance(days_input, str) and days_input in DAYS_INPUTS, "operation.days_input")
    normalized["days_input"] = days_input
    return normalized


def _public_operation(operation):
    # 操作の照合には全入力を使うが、自由記載や薬品名を含み得るキーは公開しない。
    targets = operation["targets"]
    value = operation.get("value")
    safe = {}
    if isinstance(value, dict):
        for key, item in value.items():
            if (key in (*DAYS_INPUTS, "days") and type(item) is int
                    or key in ("started_on", "starts_on", "ended_on") and calendar_date(item)
                    or key in ("first_timing", "last_timing") and item in SLOTS):
                safe[key] = item
    return {"kind": operation["kind"], "days_input": operation["days_input"], "value": safe,
            "targets": {**targets, "drug_keys": [_digest(k) for k in targets["drug_keys"]]}}


def _validate_line(raw, index):
    _require(isinstance(raw, dict), "lines")
    line = dict(raw)
    if line.get("position") is None:
        line["position"] = index
    _require(_pos_int(line["position"]), "lines.position")
    _require(line.get("rp_no") is None or _pos_int(line["rp_no"]), "lines.rp_no")
    _require(line.get("row_uid") is None or _valid_uid(line["row_uid"]), "lines.row_uid")
    _require(line.get("basis") is None or isinstance(line["basis"], dict), "lines.basis")
    extension = line.get("extension")
    _require(extension is None or isinstance(extension, dict), "lines.extension")
    extension = extension or {}
    fixed = line.get("fixed_end") or extension.get("fixed_end") or None
    _require(fixed is None or calendar_date(fixed), "lines.extension.fixed_end")
    _require(extension.get("fixed_end") in (None, "", fixed), "lines.extension.fixed_end")
    findings = extension.get("findings", [])
    _require(isinstance(findings, (list, tuple)) and all(isinstance(item, dict) for item in findings),
             "lines.extension.findings")
    line["fixed_end"] = fixed
    return line


def _days_inputs(line):
    prescription = line.get("days") if line.get("days") is not None else line.get("prescription_days")
    dispensing = line.get("dispensing_plan_days") if line.get("dispensing_plan_days") is not None else line.get("dispensed_days")
    return {
        "prescription_days": prescription,
        "on_hand_days": line.get("on_hand_days"),
        "dispensing_plan_days": dispensing,
        "effective_days": line.get("effective_days"),
        "effective_days_confirmed": line.get("effective_days_confirmed") is True,
    }


def schedule_line(line):
    """計算済みの終了日は再利用せず、明示の固定末だけを展開に渡す。下書きの行は行キーで照合する。"""
    inputs = _days_inputs(line)
    row = dict(line, ended_on=line.get("fixed_end", line.get("ended_on")), days=inputs["prescription_days"])
    if line.get("row_uid") is not None:
        row["line_key"] = line["row_uid"]
    row.pop("ends_on", None)
    effective = inputs["effective_days"]
    if inputs["effective_days_confirmed"] and _pos_int(effective):
        row["days"] = effective
        for kind in dose_schedule.DAYS_KINDS:
            if kind == row.get("days_kind") or row.get(kind) is not None and kind != "dose_days":
                row[kind] = effective
    return row


def _matches(line, plan, targets):
    return (line["position"] in targets["positions"] or line.get("rp_no") in targets["rp_nos"]
            or line.get("row_uid") in targets["row_uids"] or plan["drug_key"] in targets["drug_keys"])


@dataclass
class ExpandedSchedule:
    """同じ展開結果を履歴との照合と、変更前後の比較で共用する。"""
    state: dict
    courses: list
    plans: list
    blocked: set[int] | None = None


def expand_state(state, name="values", max_days=dose_schedule.MAX_PLAN_DAYS):
    _require(isinstance(state, dict) and isinstance(state.get("lines"), (list, tuple)), name)
    for key in ("instructions", "groups", "medication_changes"):
        _require(state.get(key) is None or isinstance(state[key], (list, tuple)), f"{name}.{key}")
    _require(all(isinstance(item, dict) for item in state.get("medication_changes") or ()), f"{name}.medication_changes")
    lines = [_validate_line(line, i) for i, line in enumerate(state["lines"], 1)]
    _require(len({line["position"] for line in lines}) == len(lines), "lines.position")
    expanded = [schedule_line(line) for line in lines]
    plans = dose_schedule.expand_prescription_schedules(
        expanded, instructions=state.get("instructions"), groups=list(state.get("groups") or ()),
        medication_changes=state.get("medication_changes"), max_days=max_days)
    return ExpandedSchedule(dict(state, lines=lines), expanded, plans)


def _prepare_state(expansion, operation):
    by_key = {}
    for line, row, plan in zip(expansion.state["lines"], expansion.courses, expansion.plans, strict=True):
        days = _days_inputs(line)
        uid = line.get("row_uid")
        key = _digest(["row", uid] if uid is not None else ["position", line["position"]])
        _require(key not in by_key, "lines.row_uid")
        # 保持するのは日付と時点の組だけ。射影（#1820）を共通の結果形式とし、ここで再計算しない。
        projected = schedule_projection.time_points(plan)
        doses = {(point["date"], point["timing"]) for point in projected["points"] if point["kind"] == "dose"}
        overlaps = _overlapping_findings(line, doses)
        # 保存済み履歴と照合できた場合は、前後両側に付く変更名より時点ごとの判定を優先する。
        if expansion.blocked is not None:
            blocked = line["position"] in expansion.blocked
        else:
            blocked = any(_BLOCKING_CHANGES.intersection(finding.get("reasons") or ()) for finding in overlaps)
        if blocked or "schedule_change_unconfirmed" in (line.get("reasons") or ()):
            plan = dose_schedule.withhold_schedule(plan)
            projected = schedule_projection.time_points(plan)
            doses = set()
        by_key[key] = {
            "key": key, "line": line, "plan": plan, "projection": projected, "doses": doses, "days_inputs": days, "schedule_days": row["days"],
            "targeted": _matches(line, plan, operation["targets"]), "overlaps": {_finding_key(finding) for finding in overlaps},
            "basis": _comparison_basis(line, plan),
        }
    return by_key


def _pick(source, keys):
    return {key: source[key] for key in keys if key in source}


def _meta(state, keys):
    out = _pick(state, keys)
    for container in ("basis", "context"):
        value = state.get(container)
        if isinstance(value, dict):
            for key in keys:
                if key in value:
                    out[f"{container}.{key}"] = value[key]
    return out


def _fingerprint_state(state, by_key):
    """版が違う理由を区分別に照合できるようにし、原本をスナップショットに残さない。"""
    lines = [info["line"] for info in by_key.values()]

    def fields(*keys):
        return [_pick(line, keys) for line in lines]

    return {
        "scope": _digest([fields("position", "rp_no", "row_uid"), [k for k, v in by_key.items() if v["targeted"]]]),
        "versions": _digest([_meta(state, _META_VERSION_KEYS), fields(*_META_VERSION_KEYS)]),
        "usage": _digest([state.get("instructions") or [], fields(*_USAGE_KEYS)]),
        "change_date": _digest([_meta(state, _META_CHANGE_KEYS), state.get("medication_changes") or [], fields(*_META_CHANGE_KEYS)]),
        "shared": _digest([state.get("groups") or [], state.get("mixes") or [], fields("position", "rp_no", "mix_no", "one_pack")]),
        "exclusions": _digest([fields("line_kind", "pack_exclusion", "packing"), [v["plan"]["exclusion_reason"] for v in by_key.values()]]),
        "period": _digest([fields("fixed_end", *_PERIOD_KEYS), [_schedule_part(v["plan"]) for v in by_key.values()]]),
        "supply": _digest([fields("use_id", "current_item_version", "unverified_supply"),
                           [v["days_inputs"] for v in by_key.values()]]),
        "basis": _digest([state.get("basis"), fields("basis", "extension", "decision", "reasons", "provisional")]),
    }


def _comparison_basis(line, plan):
    # 展開器の未指定値で前回の版や照会根拠を上書きしない。
    basis = dict(line.get("basis") or {})
    basis.update({k: v for k, v in plan["basis"].items() if k in _BASIS_COMPARE_KEYS and v is not None})
    if plan["instruction_version"] is not None:
        basis["instruction_version"] = plan["instruction_version"]
    return _pick(basis, _BASIS_COMPARE_KEYS)


def _schedule_part(plan):
    return _pick(plan, ("status", "starts_on", "ends_on", "first_dose", "last_dose", "dosing_days", "planned_doses"))


def _input_part(info):
    plan = info["plan"]
    return {
        "fixed_end": info["line"]["fixed_end"],
        "days_inputs": info["days_inputs"],
        "schedule_days": info["schedule_days"],
        "basis": {"revision": _digest(info["basis"])},
        **_pick(plan, ("timings", "truncated", "exclusion_reason", "unresolved_reasons")),
    }


def _finding_key(finding):
    reasons = finding.get("reasons")
    if isinstance(reasons, (list, tuple)):
        reasons = sorted(str(reason) for reason in reasons)
    # 別紙との重複区間は試算の末日で切られる。同じ開始・時点の重複を延長だけで新規にしない。
    end = None if finding.get("kind") in ("prescription", "medication_change") else finding.get("ends_on")
    reference = finding.get("reference")
    if finding.get("kind") == "discharge" and isinstance(reference, dict) and "current_starts" in reference:
        # 今回の初回日は照合の末日までしか載らない。版の照合には残し、重なりの同一性からだけ外す。
        reference = {key: value for key, value in reference.items() if key != "current_starts"}
    return _digest([finding.get("kind"), reference, reasons, finding.get("timing"),
                    finding.get("starts_on"), end], "lines.extension.findings")


_BLOCKING_CHANGES = frozenset({"stop", "hold", "switch", "replace", "total", "awaiting_resume", "previous_changed",
                               "pending", "conflict", "continuation_unknown"})


def _overlapping_findings(line, doses):
    found = []
    for finding in (line.get("extension") or {}).get("findings", ()):
        start, end = finding.get("starts_on"), finding.get("ends_on")
        timing = finding.get("timing")
        # 中止などの片側だけの日付は、その日限りの指示とは限らない。
        if any((not start or start <= day) and (not end or day <= end)
               and (timing not in SLOTS or timing == slot) for day, slot in doses):
            found.append(finding)
    return found


def _manual_conflict(line, operation):
    if operation["kind"] == "line":
        return False
    if any(line.get(key) is True for key in ("manual_edited", "manual_override", "individually_edited")):
        return True
    keys = ("origin", "period_origin", "end_origin")
    if operation["kind"] == "started_on":
        keys += ("start_origin",)
    return any(line.get(key) in _MANUAL_ORIGINS for key in keys)


def _unchecked(line):
    return ("history_unchecked" in (line.get("reasons") or ())
            or any("history_unchecked" in (item.get("reasons") or ())
                   for item in (line.get("extension") or {}).get("findings", ())))


def _intrinsic_problems(info, operation):
    line, plan = info["line"], info["plan"]
    reasons = set()
    if _unchecked(line):
        reasons.add("history_unchecked")
    if line.get("unverified_supply"):
        reasons.add("unverified_supply")
    if plan["status"] == "excluded":
        reasons.add("schedule_excluded")
    elif plan["status"] != "resolved":
        reasons.add("comparison_unresolved")
    if _manual_conflict(line, operation) or (operation["kind"] == "days" and line["fixed_end"]):
        reasons.add("manual_input_conflict")
    inputs = info["days_inputs"]
    specified = operation["days_input"] == "effective_days" and info["targeted"]
    if specified and not (inputs["effective_days_confirmed"] and _pos_int(inputs["effective_days"])):
        reasons.add("effective_days_unconfirmed")
    return reasons


def _previous_end_diff(info):
    if not info or info["plan"]["status"] != "resolved":
        return None
    first = info["plan"]["first_dose"]
    line = info["line"]
    basis = line.get("basis") or {}
    previous = basis.get("previous_ended_on") or basis.get("previous_confirmed_end")
    unconfirmed = any(basis.get(key) is False for key in ("previous_period_confirmed", "previous_end_confirmed", "period_confirmed"))
    problems = _UNCONFIRMED_PREVIOUS.intersection(line.get("reasons") or ())
    if basis.get("previous_end_confirmed") is True:
        problems.discard("period_conflict")
    if not first or not calendar_date(previous) or unconfirmed or problems:
        return None
    return (datetime.date.fromisoformat(first["date"]) - datetime.date.fromisoformat(previous)).days


def _dose_list(doses):
    return [{"date": day, "timing": slot}
            for day, slot in sorted(doses, key=lambda pair: (pair[0], SLOTS.index(pair[1])))]


def _comparison_status(before, after):
    if before is None:
        return "added"
    if after is None:
        return "removed"
    statuses = {before["plan"]["status"], after["plan"]["status"]}
    if "excluded" in statuses:
        return "excluded"
    if "unresolved" in statuses:
        return "unresolved"
    if before["doses"] == after["doses"] and _schedule_part(before["plan"]) == _schedule_part(after["plan"]):
        return "same"
    return "changed"


def _period_problems(before, after):
    """行の終了日と、日程指示が決める期間のどちらも、変更後の入力と照合する。"""
    old, new, plan = before["line"], after["line"], after["plan"]
    days = after["schedule_days"]
    changed = days != before["schedule_days"]
    moved = old.get("started_on") != new.get("started_on")
    kind = new.get("days_kind")
    courses = plan["basis"].get("courses") or ()
    fixed = old["fixed_end"] or new["fixed_end"]
    if courses and (changed or moved):
        # 明細の終了日が空でも、指示の終了日や暦日数で展開が止まることがある。
        if moved and new.get("started_on") != plan["starts_on"]:
            return {"manual_input_conflict"}
        fixed = fixed or plan["ends_on"]
    if not fixed:
        return set()
    if (plan["ends_on"] and plan["ends_on"] > fixed) or any(day > fixed for day, _ in after["doses"]):
        return {"fixed_end_exceeded"}
    if kind == "dose_days":
        return {"manual_input_conflict"} if (changed or moved) and days != plan["dosing_days"] else set()
    if courses and not (changed or moved):
        return set()
    if not kind and any(c["pattern"] != "daily" or c["interval_days"] not in (None, 1) for c in courses):
        # 非連日で日数の意味が明示されていない場合は、暦日数と仮定しない。
        return {"manual_input_conflict"}
    end = period_end(plan["starts_on"], days)
    if end and end > fixed:
        return {"fixed_end_exceeded"}
    return {"manual_input_conflict"} if (changed or moved) and end != fixed else set()


def _pair_problems(before, after, operation, basis_changes):
    if before is None:
        return {"added_after_selection"}
    if after is None:
        return {"target_missing_after"}
    old, new = before["line"], after["line"]
    reasons = _intrinsic_problems(after, operation)
    if _unchecked(old):
        reasons.add("history_unchecked")
    if before["plan"]["status"] == "unresolved":
        reasons.add("comparison_unresolved")
    if before["plan"]["status"] == "excluded":
        reasons.add("schedule_excluded")
    if before["plan"]["drug_key"] != after["plan"]["drug_key"]:
        reasons.add("drug_changed")
    if any(old.get(k) != new.get(k) for k in ("rp_no", "mix_no", "position")):
        reasons.add("shared_scope_changed")
    if set(basis_changes) - {"end_derivation"}:
        reasons.add("basis_changed")
    if _manual_conflict(old, operation):
        reasons.add("manual_input_conflict")
    if old["fixed_end"] and old["fixed_end"] != new["fixed_end"]:
        reasons.add("fixed_end_moved")
    plan = after["plan"]
    reasons.update(_period_problems(before, after))
    if operation["days_input"] in ("on_hand_days", "dispensing_plan_days") and before["schedule_days"] != after["schedule_days"]:
        reasons.add("unconfirmed_shortening_basis")
    # 同じ入院とすでに重なっていても、新たに増える服用時点は照合する。
    added = after["doses"] - before["doses"] if before["plan"]["status"] == plan["status"] == "resolved" else set()
    if after["overlaps"] - before["overlaps"] or (added and any(
            "check_inpatient_use" in f.get("reasons", ()) for f in _overlapping_findings(new, added))):
        reasons.add("schedule_intersection_new")
    first, proposed = before["plan"]["first_dose"], plan["first_dose"]
    if first and proposed and (proposed["date"], SLOTS.index(proposed["timing"])) < (first["date"], SLOTS.index(first["timing"])):
        reasons.add("earlier_start_adds_dose")
    return reasons


def _refs(info):
    line = info["line"]
    return {"line_key": info["key"], "position": line["position"], "rp_no": line.get("rp_no"),
            "row_uid": line.get("row_uid"), "drug_key": _digest(info["plan"]["drug_key"])}


def _evaluate_pair(before, after, operation):
    refs = _refs(before or after)
    refs.pop("drug_key")
    targeted = bool(before and before["targeted"])
    status = _comparison_status(before, after)
    basis_changes = [key for key in _BASIS_COMPARE_KEYS
                     if before and after and before["basis"].get(key) != after["basis"].get(key)]
    reasons = _pair_problems(before, after, operation, basis_changes)
    decision = "outside_scope"
    if targeted:
        if status in ("removed", "excluded"):
            decision = "excluded"
        else:
            decision = "hold" if reasons else "eligible"
    old = before["doses"] if before else set()
    new = after["doses"] if after else set()
    if status == "unresolved":
        old = new = set()  # 不明な側を服用なしと解釈して、反対側の予定を全て増減にしない。
    return {
        **refs,
        "drug_key_before": before and _digest(before["plan"]["drug_key"]),
        "drug_key_after": after and _digest(after["plan"]["drug_key"]),
        "targeted": targeted, "decision": decision, "reasons": sorted(reasons),
        "before": _schedule_part(before["plan"]) if before else None,
        "after": _schedule_part(after["plan"]) if after else None,
        "input": {"before": _input_part(before) if before else None, "after": _input_part(after) if after else None,
                  "basis_changes": basis_changes},
        "diff": {
            "added_doses": _dose_list(new - old), "removed_doses": _dose_list(old - new),
            "unchanged_dose_count": len(old & new), "comparison_status": status,
            "previous_end_diff_days": _previous_end_diff(after),
        },
    }


def _group_targets(rows, before, after):
    """元の剤でまとめ、共有範囲が変わった剤や一部だけの選択を自動適用しない。"""
    members = defaultdict(set)
    for info in (*before.values(), *after.values()):
        if rp := info["line"].get("rp_no"):
            members[rp].add(info["key"])
    selected = defaultdict(list)
    for row in rows:
        if row["targeted"]:
            selected[("rp", row["rp_no"]) if row["rp_no"] else ("line", row["position"])].append(row)
    groups = []
    for kind, number in sorted(selected, key=lambda k: (k[0] == "line", k[1])):
        group = selected[kind, number]
        keys = {row["line_key"] for row in group}
        reasons = {reason for row in group for reason in row["reasons"]}
        if kind == "rp":
            if keys != members[number]:
                reasons.add("shared_rp")
            shared_values = []
            for info in after.values():
                if info["line"].get("rp_no") != number:
                    continue
                shared = pharmacy_rp._shared(info["line"]), info["schedule_days"]
                if shared not in shared_values:
                    shared_values.append(shared)
            if len(shared_values) > 1:
                reasons.add("shared_scope_changed")
        shared_reasons = {"shared_rp", "shared_scope_changed"} & reasons
        if shared_reasons:
            for row in group:
                row["reasons"] = sorted(set(row["reasons"]) | shared_reasons)
        if all(row["decision"] == "excluded" for row in group):
            status = "excluded"
        elif reasons:
            status = "hold"
            for row in group:
                if row["decision"] == "eligible":
                    row.update(decision="hold", reasons=sorted(set(row["reasons"]) | reasons))
        else:
            status = "eligible"
        groups.append({"target_key": f"{kind}:{number}", "rp_no": group[0]["rp_no"],
                       "positions": sorted(row["position"] for row in group), "line_keys": sorted(keys),
                       "status": status, "reasons": sorted(reasons)})
    return groups


def build_schedule_preview(before, after, *, operation, max_days=dose_schedule.MAX_PLAN_DAYS):
    """選択した剤ごとに服用時点の差と自動適用の可否を返す。入力や保存状態は変更しない。"""
    return compare_expanded(expand_state(before, "before", max_days), expand_state(after, "after", max_days),
                            operation=operation)


def compare_expanded(original, proposed, *, operation):
    """サーバーが照合した予定を再展開せず、日付と時点を比較する。"""
    operation = _operation(operation)
    before, after = original.state, proposed.state
    left = _prepare_state(original, operation)
    right = _prepare_state(proposed, operation)
    rows = [_evaluate_pair(left.get(key), right.get(key), operation) for key in dict.fromkeys([*left, *right])]
    groups = _group_targets(rows, left, right)
    continued = [_pick(g, ("target_key", "rp_no", "positions", "line_keys")) for g in groups if g["status"] == "eligible"]
    dropped = [g for g in groups if g["status"] != "eligible"]
    newly = []
    for key, info in right.items():
        previous = left.get(key)
        if previous and previous["targeted"] or _intrinsic_problems(info, operation) or info["overlaps"]:
            continue
        if not previous or _intrinsic_problems(previous, operation) or previous["overlaps"]:
            newly.append(_refs(info))
    counts = Counter(row["diff"]["comparison_status"] for row in rows)
    decisions = Counter(row["decision"] for row in rows)
    targets = sorted(key for key, info in left.items() if info["targeted"])
    snapshot = {
        "operation": _digest(operation, "operation"), "target_line_keys": targets,
        "before": _fingerprint_state(before, left), "after": _fingerprint_state(after, right),
    }
    return {
        "status": "ready" if continued else "empty" if not rows else "hold",
        "operation": _public_operation(operation),
        "revision": _digest(snapshot), "snapshot": snapshot,
        "lines": rows, "target_groups": groups,
        "continued_targets": continued, "dropped_targets": dropped, "newly_eligible_lines": newly,
        "auto_applicable": bool(continued),
        "requires_review": bool(dropped or newly or counts["unresolved"]),
        "summary": {
            "line_count": len(rows), "target_line_count": len(targets),
            "eligible_line_count": decisions["eligible"], "held_line_count": decisions["hold"],
            "excluded_line_count": decisions["excluded"], "continued_target_count": len(continued),
            "dropped_target_count": len(dropped), "newly_eligible_count": len(newly),
            "same_count": counts["same"], "changed_count": counts["changed"], "unresolved_count": counts["unresolved"],
        },
    }


def validate_schedule_preview(shown, current):
    """表示後に根拠や選択が変わった場合は古い案全体を破棄し、再表示を求める。"""
    for name, result in (("shown", shown), ("current", current)):
        _require(isinstance(result, dict) and isinstance(result.get("snapshot"), dict), name)
        snapshot = result["snapshot"]
        _require(all(isinstance(snapshot.get(side), dict) and set(snapshot[side]) == set(SNAPSHOT_CATEGORIES)
                     for side in ("before", "after")), name)
    left, right = shown["snapshot"], current["snapshot"]
    reasons = set()
    if left.get("operation") != right.get("operation"):
        reasons.add("operation_mismatch")
    if left.get("target_line_keys") != right.get("target_line_keys"):
        reasons.add("scope_mismatch")
    for category in SNAPSHOT_CATEGORIES:
        if any(left[side][category] != right[side][category] for side in ("before", "after")):
            reasons.add(f"{category}_mismatch")
    if shown.get("revision") != _digest(left) or current.get("revision") != _digest(right):
        reasons.add("preview_mismatch")
    return {
        "applicable": not reasons and current.get("auto_applicable") is True,
        "stale": bool(reasons), "stale_reasons": sorted(reasons),
        "expected_revision": shown.get("revision"), "current_revision": current.get("revision"),
        "partial_allowed": False,
    }
