"""定期内服の前回確定終了日の翌日と剤単位集約を純粋計算で求める（#1806 / #1749-1）。

DB・現在時刻・タイムゾーン変換・24時間加算を使わず、呼び出し元が渡す対応済みの前回行・今回行と
判定入力だけを暦日で照合し、自動初期値・参考のみ・対象外と根拠・理由を副作用なしで返す。"""
from __future__ import annotations

from datetime import date, timedelta
import math

from homecare_records import calendar_date
import pharmacy_directions as directions

AUTO_INITIAL, REFERENCE_ONLY, EXCLUDED, MAX_DAYS = "auto_initial", "reference_only", "excluded", 999
_ORAL_FORM = "1"
_SPECIAL_SUPPLEMENTS = frozenset({"1", "3"})
_EXCLUDED_ROLES = frozenset({"new", "added", "temporary", "bridge"})
_EXCLUDED_MATCHES = frozenset({"none", "new", "added"})
_REFERENCE_MATCHES = frozenset({"ambiguous", "duplicate", "interrupted", "resumed", "unresolved_change", "conflict"})
_FORBIDDEN_DATE_KEYS = (
    "dispensed_on", "delivered_on", "received_on", "visit_date",
    "expected_ended_on", "set_last_on", "supply_next", "supply_runout",
)
_KIND_REASONS = {
    "prn": "prn_not_eligible", "topical": "topical_not_eligible", "injection": "injection_not_eligible",
    "2": "prn_not_eligible", "3": "topical_not_eligible", "5": "injection_not_eligible",
}


def _pos_int(v):
    return type(v) is int and v > 0


def _valid_days(v):
    return type(v) is int and 1 <= v <= MAX_DAYS


def _present(v):
    if isinstance(v, str):
        return bool(v.strip())
    return (v > 0) if type(v) is int else (type(v) is float and math.isfinite(v) and v > 0)


def _parse_date(v):
    return date.fromisoformat(v) if calendar_date(v) else None


def _add_days(day, offset):
    try:
        return day + timedelta(days=offset)
    except OverflowError:
        return None


def _diff_summary(target, candidate):
    delta = (target - candidate).days
    if delta > 0:
        return {"direction": "gap", "days": delta, "label": f"{delta}日空く"}
    return ({"direction": "overlap", "days": -delta, "label": f"{-delta}日重なる"} if delta < 0
            else {"direction": "match", "days": 0, "label": "一致"})


def _non_regular_oral_reason(line):
    direction = line.get("direction")
    if direction is not None and not isinstance(direction, dict):
        return "non_regular_oral"
    direct, nested = line.get("form"), (direction.get("form") if isinstance(direction, dict) else None)
    if (direct is not None and not isinstance(direct, str)) or (nested is not None and not isinstance(nested, str)):
        return "non_regular_oral"
    form = None if (direct is not None and nested is not None and direct != nested) else (direct if direct is not None else nested)
    kind = line.get("line_kind")
    if kind == "regular" and form == _ORAL_FORM and directions.KINDS.get(form) == "regular":
        return None
    return ((_KIND_REASONS.get(kind) if isinstance(kind, str) else None)
            or (_KIND_REASONS.get(form) if isinstance(form, str) else None) or "non_regular_oral")


def _has_special_schedule(line):
    interval, direction = line.get("interval_days"), line.get("direction")
    if interval is not None and (type(interval) is not int or interval != 1):
        return True
    if isinstance(direction, dict) and direction.get("supplements") is not None:
        supps = direction["supplements"]
        if not isinstance(supps, (list, tuple)) or any(
            not isinstance(it, dict) or not isinstance(it.get("kind"), str) or it["kind"] in _SPECIAL_SUPPLEMENTS
            for it in supps
        ):
            return True
    return bool(line.get("special_schedule") or line.get("schedule_flags") or line.get("schedule_instructions"))


def _assessment_reasons(raw):
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["mid_course_change"]
    items, reasons = raw.get("reasons"), []
    if isinstance(items, str):
        if items.strip():
            reasons.append(items.strip())
    elif isinstance(items, (list, tuple, set, frozenset)):
        reasons.extend(it.strip() if isinstance(it, str) and it.strip() else "mid_course_change" for it in items)
    elif items is not None:
        reasons.append("mid_course_change")
    if raw.get("hold") and not reasons:
        reasons.append("mid_course_change")
    return reasons


def _previous_period(prev_rx, prev_line):
    if any(src.get(k) not in (None, "", "recorded") for src in (prev_rx, prev_line)
           for k in ("date_source", "start_source", "end_source")):
        return None, ["substituted_date_forbidden"], {}
    start, end = _parse_date(prev_line.get("started_on")), _parse_date(prev_line.get("ended_on"))
    if start is None or end is None:
        reasons = ["previous_period_missing"] + (
            ["substituted_date_forbidden"]
            if any(src.get(k) not in (None, "") for src in (prev_rx, prev_line) for k in _FORBIDDEN_DATE_KEYS) else [])
        return None, reasons, {}
    if end < start:
        return None, ["previous_period_reversed"], {}
    if (next_day := _add_days(end, 1)) is None:
        return None, ["date_out_of_range"], {}
    reasons, confirmed = [], prev_rx.get("period_confirmed")
    if (not _present(prev_rx.get("period_confirmed_by")) or not _present(prev_rx.get("period_confirmed_at"))
            or (confirmed is not None and confirmed is not True)):
        reasons.append("period_unconfirmed")
    if prev_rx.get("voided_at"):
        reasons.append("previous_voided")
    version, cur_ver = prev_rx.get("version"), prev_rx.get("current_version")
    if not _pos_int(version) or (cur_ver is not None and (not _pos_int(cur_ver) or cur_ver != version)):
        reasons.append("previous_version_mismatch")
    conf_ver, consistent = prev_rx.get("period_confirmed_version"), prev_rx.get("period_consistent")
    if ((conf_ver is not None and (not _pos_int(conf_ver) or not _pos_int(version) or conf_ver != version))
            or (consistent is not None and consistent is not True)):
        reasons.append("period_version_mismatch")
    span_days, eff_days = (end - start).days + 1, prev_line.get("days")
    dispensed, on_hand, cov = prev_line.get("dispensed_days"), prev_line.get("on_hand_days"), prev_line.get("coverage_confirmed")
    if prev_line.get("breakdown_ambiguous") or (cov is not None and cov is not True):
        reasons.append("ambiguous_dispense_breakdown")
    elif dispensed is not None or on_hand is not None:
        if (cov is not True or type(dispensed) is not int or type(on_hand) is not int or dispensed < 0 or on_hand < 0
                or not _valid_days(eff_days) or dispensed + on_hand != eff_days):
            reasons.append("ambiguous_dispense_breakdown")
    if not _valid_days(eff_days):
        reasons.append("previous_days_invalid")
    elif span_days != eff_days:
        reasons.append("explicit_end_mismatch")
    return next_day, reasons, {"previous_started_on": start.isoformat(), "previous_ended_on": end.isoformat(),
                               "previous_span_days": span_days, "previous_days": eff_days}


def _row(pos, rp_no, decision, *, auto_s=None, auto_e=None, ref_s=None, ref_e=None,
         existing=None, existing_diff=None, issued_gap=None, provisional=False, reasons=(), basis=None):
    return {"position": pos, "rp_no": rp_no, "decision": decision, "auto_started_on": auto_s, "auto_ended_on": auto_e,
            "reference_started_on": ref_s, "reference_ended_on": ref_e, "existing_started_on": existing,
            "existing_diff": existing_diff, "issued_gap": issued_gap, "provisional": provisional,
            "reasons": sorted(set(reasons)), "basis": basis or {}}


def _excluded(current, cur_line, prev_rx, prev_line, role, match_status):
    reasons = ["line_deleted"] if cur_line.get("deleted") else []
    if (cur_kind := current.get("prescription_kind")) != "regular":
        reasons.append("temporary_prescription" if cur_kind == "temporary" else "prescription_kind_not_regular")
    if isinstance(role, str) and role in _EXCLUDED_ROLES:
        reasons.append("new_or_added_line" if role in ("new", "added") else "non_continuable_role")
    if isinstance(match_status, str) and match_status in _EXCLUDED_MATCHES:
        reasons.append("new_or_added_line" if match_status in ("new", "added") else "no_previous_match")
    if reason := _non_regular_oral_reason(cur_line):
        reasons.append(reason)
    if _has_special_schedule(cur_line):
        reasons.append("special_schedule")
    if isinstance(prev_rx, dict) and prev_rx.get("prescription_kind") != "regular":
        reasons.append("previous_temporary_prescription" if prev_rx.get("prescription_kind") == "temporary"
                       else "previous_kind_not_regular")
    if isinstance(prev_line, dict):
        if reason := _non_regular_oral_reason(prev_line):
            reasons.append(f"previous_{reason}")
        if _has_special_schedule(prev_line):
            reasons.append("previous_special_schedule")
    return reasons


def evaluate_line(current, entry):
    """対応する前回行・今回行の1件を副作用なしで評価し、継続区分・候補日・根拠・理由を返す。"""
    if not isinstance(current, dict) or not isinstance(entry, dict) or not isinstance(entry.get("current_line"), dict):
        raise ValueError("invalid_entry")
    cur_line = entry["current_line"]
    pos, rp_no = cur_line.get("position"), cur_line.get("rp_no")
    if not _pos_int(pos) or (rp_no is not None and not _pos_int(rp_no)):
        raise ValueError("invalid_position_or_rp_no")
    prev_rx, prev_line = entry.get("previous_prescription"), entry.get("previous_line")
    has_prev = isinstance(prev_rx, dict) and isinstance(prev_line, dict)
    match_status, role = entry.get("match_status", "unique" if has_prev else "none"), cur_line.get("role")
    basis = {"previous_prescription_id": prev_rx.get("prescription_id") if isinstance(prev_rx, dict) else None,
             "previous_version": prev_rx.get("version") if isinstance(prev_rx, dict) else None,
             "previous_position": prev_line.get("position") if isinstance(prev_line, dict) else None,
             "previous_stored_position": prev_line.get("stored_position") if isinstance(prev_line, dict) else None,
             "current_days": cur_line.get("days") if _valid_days(cur_line.get("days")) else None}
    raw_existing = cur_line.get("started_on")
    existing_raw = raw_existing if isinstance(raw_existing, str) and raw_existing else None
    if excluded := _excluded(current, cur_line, prev_rx, prev_line, role, match_status):
        return _row(pos, rp_no, EXCLUDED, existing=existing_raw, reasons=excluded, basis=basis)

    ref_reasons = (["role_unconfirmed"] if role not in (None, "", "continue") else [])
    if cur_line.get("unreadable_direction") or (isinstance(prev_line, dict) and prev_line.get("unreadable_direction")):
        ref_reasons.append("unreadable_direction")
    if match_status != "unique":
        ref_reasons.append(f"match_{match_status}" if isinstance(match_status, str) and match_status in _REFERENCE_MATCHES
                           else "match_unconfirmed")
    elif not has_prev:
        ref_reasons.append("no_previous_match")
    if (current.get("split_refill_unknown") or current.get("fill_review") or cur_line.get("split_refill_unknown")
            or (isinstance(prev_rx, dict) and (prev_rx.get("split_refill_unknown") or prev_rx.get("fill_review")))):
        ref_reasons.append("split_refill_unknown")
    if cur_line.get("partial_start_uncertain") or (isinstance(prev_line, dict) and prev_line.get("partial_start_uncertain")):
        ref_reasons.append("partial_start_uncertain")
    ref_reasons.extend(_assessment_reasons(entry.get("assessment")))

    next_day = None
    if has_prev:
        next_day, period_reasons, period_basis = _previous_period(prev_rx, prev_line)
        ref_reasons.extend(period_reasons)
        basis.update(period_basis)
    cur_days = cur_line.get("days")
    if not _valid_days(cur_days):
        ref_reasons.append("invalid_current_days")
    ref_s, ref_e = (next_day.isoformat() if next_day else None), None
    if next_day and _valid_days(cur_days):
        if (end_date := _add_days(next_day, cur_days - 1)) is None:
            ref_reasons.append("date_out_of_range")
        else:
            ref_e = end_date.isoformat()

    provisional, issued_gap, raw_issued = False, None, current.get("issued_on")
    if raw_issued in (None, ""):
        provisional = True
        ref_reasons.append("issued_on_missing")
    elif (issued_date := _parse_date(raw_issued)) is None:
        ref_reasons.append("invalid_issued_on")
    elif next_day and issued_date > next_day:
        ref_reasons.append("issued_on_after_next_day")
        issued_gap = _diff_summary(issued_date, next_day)

    existing_diff = None
    if raw_existing not in (None, ""):
        if (entered := _parse_date(raw_existing)) is None:
            ref_reasons.append("invalid_current_started_on")
        else:
            ref_reasons.append("existing_start_preserved")
            existing_diff = _diff_summary(entered, next_day) if next_day else None
    if cur_line.get("ended_on") not in (None, ""):
        ref_reasons.append("existing_end_preserved" if _parse_date(cur_line.get("ended_on")) else "invalid_current_ended_on")
    if cur_line.get("manual_override") or cur_line.get("individually_edited"):
        ref_reasons.append("individual_edit_preserved")

    if not ref_reasons and ref_s and ref_e:
        return _row(pos, rp_no, AUTO_INITIAL, auto_s=ref_s, auto_e=ref_e, ref_s=ref_s, ref_e=ref_e,
                    existing=existing_raw, basis=basis)
    return _row(pos, rp_no, REFERENCE_ONLY, ref_s=ref_s, ref_e=ref_e, existing=existing_raw,
                existing_diff=existing_diff, issued_gap=issued_gap, provisional=provisional,
                reasons=ref_reasons, basis=basis)


def _rp_entry(rp_no, positions, decision, *, aggregated=False, start=None, end=None, reasons=()):
    return {"rp_no": rp_no, "positions": positions, "decision": decision, "aggregated": aggregated,
            "auto_started_on": start, "auto_ended_on": end, "reasons": sorted(set(reasons))}


def plan_continuation(current, entries):
    """処方内の全行を決定的に評価し、同一剤の全行が同一の自動初期値で一致する場合だけ剤単位に集約する。"""
    if not isinstance(current, dict) or not isinstance(entries, (list, tuple)):
        raise ValueError("invalid_arguments")
    evaluated = sorted((evaluate_line(current, e) for e in entries), key=lambda row: row["position"])
    if len({row["position"] for row in evaluated}) != len(evaluated):
        raise ValueError("duplicate_position")
    groups = {}
    for row in evaluated:
        groups.setdefault((0, row["rp_no"], 0) if row["rp_no"] is not None else (1, 0, row["position"]), []).append(row)
    rp_groups = []
    for key in sorted(groups):
        rows = groups[key]
        rp_no, positions, decisions = rows[0]["rp_no"], [r["position"] for r in rows], {r["decision"] for r in rows}
        auto_ranges = {(r["auto_started_on"], r["auto_ended_on"]) for r in rows if r["decision"] == AUTO_INITIAL}
        ref_ranges = {(r["reference_started_on"], r["reference_ended_on"]) for r in rows if r["reference_started_on"]}
        if decisions == {AUTO_INITIAL} and len(auto_ranges) == 1:
            start, end = next(iter(auto_ranges))
            rp_groups.append(_rp_entry(rp_no, positions, AUTO_INITIAL, aggregated=rp_no is not None, start=start, end=end))
        elif decisions == {EXCLUDED}:
            rp_groups.append(_rp_entry(rp_no, positions, EXCLUDED, reasons=[x for r in rows for x in r["reasons"]]))
        else:
            conflicts = (["rp_start_split"] if len(ref_ranges) > 1 or len(auto_ranges) > 1 else []) + (
                ["rp_mixed_eligibility"] if len(decisions) > 1 else [])
            for row in rows:
                if row["decision"] == AUTO_INITIAL:
                    row.update(decision=REFERENCE_ONLY, auto_started_on=None, auto_ended_on=None,
                               reasons=sorted(set(row["reasons"]) | set(conflicts)))
            rp_groups.append(_rp_entry(rp_no, positions, REFERENCE_ONLY,
                                       reasons=[x for r in rows for x in r["reasons"]] + conflicts))
    return {"issued_on": current.get("issued_on") or None, "prescription_kind": current.get("prescription_kind") or "",
            "provisional": current.get("issued_on") in (None, ""), "lines": evaluated, "rp_groups": rp_groups}
