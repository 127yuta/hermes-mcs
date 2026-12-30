"""定期開始日の提案、期間の出所と自動案の使用履歴を保つ編集・再照合（#1877）。"""
from copy import deepcopy
from homecare_records import calendar_date
from pharmacy_carryover_validation import _require
import pharmacy_regular_continuation as cont
import pharmacy_prescriptions as prescriptions
ORIGIN_AUTO, ORIGIN_PAPER_SOURCE, ORIGIN_MANUAL = "auto", "paper_source", "manual"
ORIGIN_EXPLICIT_CLEAR, ORIGIN_BATCH, ORIGIN_UNKNOWN_DRAFT = "explicit_clear", "batch", "unknown_draft"
VALID_ORIGINS = frozenset({ORIGIN_AUTO, ORIGIN_PAPER_SOURCE, ORIGIN_MANUAL, ORIGIN_EXPLICIT_CLEAR, ORIGIN_BATCH})
SPLIT_PLAN_CONTRACT = "pharmacy_rp_split_plan"
_FORBIDDEN = {*cont._FORBIDDEN_DATE_KEYS, "longest_ended_on", "max_ended_on", "common_started_on"}
_PERIOD = (("started_on", "start_origin"), ("ended_on", "end_origin"))
_FUTURE_KINDS = frozenset({"stop", "change", "suspension", "admission", "temporary"})
_ROW_OPS = frozenset({"add_row", "move_row", "split_rp", "merge_rp", "undo_delete"})
_CTX_KEYS = (("generation", "generation_mismatch"), ("patient_id", "patient_mismatch"), ("source_key", "source_mismatch"))
def _md(iso, with_year=False):
    day = cont._parse_date(iso)
    return f"{day.year}/{day.month}/{day.day}" if with_year else f"{day.month}/{day.day}"
def normalize_origin(raw):
    return raw if isinstance(raw, str) and raw in VALID_ORIGINS else ORIGIN_UNKNOWN_DRAFT

def is_protected_origin(origin):
    return origin != ORIGIN_AUTO
def _valid_uid(value):
    return cont._pos_int(value) or (isinstance(value, str) and bool(value.strip()))
def _line_uid(line):
    return line.get("position") if line.get("row_uid") is None else line["row_uid"]
def _validate_identities(lines):
    _require(all(isinstance(line, dict) for line in lines), "lines")
    positions, uids = [line.get("position") for line in lines], [_line_uid(line) for line in lines]
    _require(all(cont._pos_int(position) for position in positions) and len(positions) == len(set(positions)), "position")
    _require(all(map(_valid_uid, uids)) and len(uids) == len(set(uids)), "row_uid")
def _auto_used(row):
    used = row.get("auto_used", False)
    _require(type(used) is bool, "auto_used")
    return used or row.get("start_origin") in (ORIGIN_AUTO, ORIGIN_BATCH)
def _context(raw, name="context"):
    _require(raw is None or isinstance(raw, dict), name)
    ctx = {"disabled": False, **(raw or {})}
    ids_ok = all(k not in ctx or ctx[k] is None or cont._pos_int(ctx[k]) for k in ("generation", "patient_id"))
    source_ok = ctx.get("source_key") is None or isinstance(ctx.get("source_key"), str) and bool(ctx["source_key"].strip())
    _require(type(ctx["disabled"]) is bool and ids_ok and source_ok, name)
    return ctx

def check_context_match(context, expected):
    ctx, exp = _context(context), _context(expected, "expected")
    reasons = [reason for key, reason in _CTX_KEYS if exp.get(key) is not None and ctx.get(key) != exp[key]]
    return not reasons, reasons, ctx

def _guard(state, expected, context=None):
    _require(isinstance(state, dict) and isinstance(state.get("lines"), list), "plan_state")
    _validate_identities(state["lines"])
    stored = state.get("context")
    _, reasons, ctx = check_context_match(stored if context is None else context, expected)
    if stored is not None and context is not None:
        reasons += check_context_match(stored, ctx)[1] + check_context_match(ctx, stored)[1]
    return ctx, sorted(set(reasons))

def _result(state, reasons=(), **extra):
    return dict(applied=not reasons, stale=bool(reasons), discard_reasons=list(reasons), state=state, **extra)

def _future_hits(start, end, future_events):
    events = () if future_events is None else future_events
    _require(isinstance(events, (list, tuple)), "future_events")
    hits = []
    _require(all(isinstance(event, dict) for event in events), "future_events")
    active = (event for event in events if event.get("status") != "cancelled" and event.get("cancelled_at") is None and event.get("kind") in _FUTURE_KINDS)
    for event in active:
        first = event.get("starts_on") or event.get("day")
        last = first if event.get("ends_on", "") == "" else event["ends_on"]
        _require(calendar_date(first) and (last is None or calendar_date(last)) and (last is None or last >= first), "future_events")
        if first <= end and (last is None or last >= start):
            hits.append(deepcopy(event))
    return hits

def _reset_auto(row, reason):
    row.update(started_on=None, start_origin=None, decision=cont.REFERENCE_ONLY, reasons=sorted({*row["reasons"], reason}))
    if row["end_origin"] == ORIGIN_AUTO:
        row.update(ended_on=None, end_origin=None)

def _prepare(line, saved, added):
    if added:
        _auto_used(line)
        line.update(role="added", auto_used=False)
    row = dict(row_uid=_line_uid(line), deleted=bool(line.get("deleted")), auto_removed=bool(saved.get("auto_removed")),
               auto_used=saved.get("auto_used", line.get("auto_used", False)))
    for key, origin in _PERIOD:
        value, source = saved.get(key, line.get(key)), saved.get(origin, line.get(origin))
        if (added and source not in (ORIGIN_MANUAL, ORIGIN_PAPER_SOURCE)) or (source == ORIGIN_AUTO and not row.get("started_on")):
            value = source = None
        present = value not in (None, "")
        _require(not present or calendar_date(value) and source != ORIGIN_EXPLICIT_CLEAR, "period")
        row[origin] = normalize_origin(source) if present or source is not None else None
        row[key] = value if present else None
        line[key] = None if source == ORIGIN_AUTO else row[key]
    _require(not row["started_on"] or not row["ended_on"] or row["started_on"] <= row["ended_on"], "period")
    line["manual_override"] = bool(line.get("manual_override") or row["start_origin"] and not row["started_on"])
    return row

def _before(row, issued, start):
    first, day = cont._parse_date(start), cont._parse_date(issued)
    diff = max(0, (day - first).days) if day and first else 0
    row.update(before_issued_diff=diff, paper_source_check_required=bool(diff))

def _undecided(data):
    return data.get("correspondence_decided") is not None and data["correspondence_decided"] is not True

def _resolve(row, entry, state, current, events):
    line, reasons = entry["current_line"], set(row["reasons"])
    start, end = row.pop("auto_started_on"), row.pop("auto_ended_on")
    for key in ("existing_started_on", "existing_diff", "issued_gap"):
        row.pop(key)
    row.update(entry["saved"], **{key: line.get(key) for key in ("days", "direction", "prep_method")})
    origin = row["start_origin"]
    row["auto_removed"] |= state["auto_removed"] and origin is None
    row["provisional"] |= state["provisional"] or _undecided(entry)
    blockers = {"prescription_kind_unconfirmed": not state["prescription_kind"], "auto_disabled": state["disabled"],
                "correspondence_undecided": _undecided(current) or _undecided(entry), "auto_removed": row["auto_removed"],
                "source_validation_failed": entry.get("source_validation_ok") is False,
                "future_event_intersection": start and _future_hits(start, end, events)}
    reasons.update(k for k, blocked in blockers.items() if blocked)
    sources = (current, entry, line, entry.get("previous_line"))
    if any(isinstance(src, dict) and src.get(k) in _FORBIDDEN for src in sources for k in ("date_source", "start_source", "end_source")):
        row.update(reference_started_on=None, reference_ended_on=None)
        reasons.add("substituted_date_forbidden")
    if origin:
        reasons.add({ORIGIN_EXPLICIT_CLEAR: "explicit_clear_preserved", ORIGIN_UNKNOWN_DRAFT: "unknown_draft_origin_preserved"}.get(origin, "existing_start_preserved"))
    if start and reasons:
        row["decision"] = cont.REFERENCE_ONLY
    elif start:
        row.update(started_on=start, start_origin=ORIGIN_AUTO)
        if row["end_origin"] is None:
            row.update(ended_on=end, end_origin=ORIGIN_AUTO)
    ref, previous = row["reference_started_on"], row["basis"].get("previous_ended_on")
    row.update(reasons=sorted(reasons), gap_days=0, overlap_days=0, recheck_dispensing_instructions=False, start_choices=[],
               provisional_basis_label=f"{_md(previous)}まで → {_md(ref)}からの予定" if row["provisional"] and previous and ref else None)
    if ref and "issued_on_after_next_day" in reasons:
        row["start_choices"] = [dict(kind="from_previous_next_day", label="前回終了翌日から", started_on=ref),
                                dict(kind="specify_start_date", label="開始日を指定", started_on=None)]
    _before(row, state["issued_on"], row["started_on"] or ref)

def _summarize(state, entries=None):
    lines = state["lines"]
    index = {row["position"]: row for row in lines}
    keys = ("position", "reference_started_on", "started_on", "start_origin", "auto_used", "reasons", "basis")
    for group in state["rp_groups"]:
        rows = [index[pos] for pos in group["positions"]]
        if entries is not None:
            flags = ("formal_split_required", "original_order_confirmed", "inquiry_confirmed")
            confirmed = any(entries[pos].get(k) is True for pos in group["positions"] for k in flags)
            group.update(auto_split=False, unified=False, split_guidance_required=group["rp_no"] is not None and confirmed)
            del group["aggregated"], group["auto_started_on"], group["auto_ended_on"]
            if len({(r["started_on"], r["ended_on"], r["start_origin"]) for r in rows}) > 1:
                for row in (r for r in rows if r["start_origin"] == ORIGIN_AUTO):
                    _reset_auto(row, "rp_mixed_eligibility")
        for row in rows:
            row["auto_used"] = _auto_used(row)
        reasons = set(group["reasons"]).union(*(r["reasons"] for r in rows)) & {"rp_start_split", "rp_mixed_eligibility"}
        mixed = bool(reasons) or len({r["started_on"] for r in rows if r["started_on"]}) > 1
        guidance = mixed and group["split_guidance_required"]
        decision = rows[0]["decision"] if len({(r["decision"], r["ended_on"]) for r in rows}) == 1 else cont.REFERENCE_ONLY
        group.update(decision=decision, mixed_rp=mixed, split_guidance_required=guidance, split_plan_contract=SPLIT_PLAN_CONTRACT if guidance else None,
                     reasons=sorted(reasons.union(*(r["reasons"] for r in rows))), line_bases=[{k: r[k] for k in keys} for r in rows])
    groups = _date_groups(state, lines)
    active = [row for row in lines if not row.get("deleted") and row.get("decision") != cont.EXCLUDED]
    state.update(date_groups=groups, auto_used=any(row["auto_used"] for row in lines),
                 all_same_start=len(groups) == 1 and bool(active) and all(row.get("started_on") == groups[0]["started_on"] for row in active))
    return state

def _date_groups(state, lines):
    buckets = {}
    for row in lines:
        if not row["deleted"] and row["started_on"]:
            buckets.setdefault(row["started_on"], []).append(row)
    years = {d[:4] for d in (*buckets, state["issued_on"]) if calendar_date(d)}
    groups = []
    for iso in sorted(buckets):
        rows = buckets[iso]
        rps = sorted({r["rp_no"] for r in rows if r["rp_no"]})
        ungrouped = [r["position"] for r in rows if not r["rp_no"]]
        rp_count = len(rps) + len(ungrouped)
        crosses = len(years) > 1 or any(d and d[:4] != iso[:4] for r in rows for d in (r["ended_on"], r["basis"].get("previous_ended_on")))
        groups.append({"started_on": iso, "rp_numbers": rps, "ungrouped_positions": ungrouped, "rp_count": rp_count, "drug_count": len(rows),
                       "origins": sorted({row["start_origin"] for row in rows if row.get("start_origin")}), "crosses_year": crosses,
                       "label": f"{_md(iso, crosses)}開始 {rp_count}剤"})
    return groups

def plan_regular_starts(current, entries, *, context=None, expected=None, row_states=None, auto_removed=False, future_events=None):
    ok, discard, ctx = check_context_match(context, expected)
    if not ok:
        return {"applied": False, "stale": True, "discard_reasons": discard, "disabled": False, "context": ctx, "lines": [],
                "rp_groups": [], "date_groups": [], "all_same_start": False, "auto_used": False}
    _require(row_states is None or isinstance(row_states, dict) and all(_valid_uid(k) and isinstance(v, dict) for k, v in row_states.items()), "row_states")
    _require(type(auto_removed) is bool, "auto_removed")
    return _build(current, entries, ctx, row_states or {}, auto_removed, future_events)

def _build(current, entries, ctx, saved, removed, events, operation=None, added=()):
    _require(isinstance(current, dict) and isinstance(entries, (list, tuple)), "entries")
    copied = deepcopy(entries)
    lines = [e.get("current_line") if isinstance(e, dict) else None for e in copied]
    _validate_identities(lines)
    fresh = {_line_uid(line) for line in lines} - saved.keys()
    _require(set(added) <= fresh and (operation != "add_row" or fresh), "added_uids")
    by_pos = {}
    for entry, line in zip(copied, lines):
        uid, pos = _line_uid(line), line["position"]
        new = operation == "add_row" and uid in fresh or uid in added
        if operation == "add_row" and (entry.get("match_status") in ("new", "added") or line.get("role") in ("new", "added")):
            _require(uid in fresh or "new_or_added_line" in saved[uid]["reasons"], "added_uids")
        by_pos[pos] = dict(entry, saved=_prepare(line, saved.get(uid) or {}, new))
    kind = current.get("prescription_kind") or ""
    state = cont.plan_continuation(dict(current, prescription_kind=kind or "regular"), copied)
    state.update(applied=True, stale=False, discard_reasons=[], disabled=ctx["disabled"], context=ctx, auto_removed=removed,
                 prescription_kind=kind, provisional=state["provisional"] or not kind or _undecided(current))
    for row in state["lines"]:
        _resolve(row, by_pos[row["position"]], state, current, events)
    return _summarize(state, by_pos)

def _rebuild(state, current, entries, context, expected, events, operation=None, added=()):
    ctx, reasons = _guard(state, expected, context)
    if reasons:
        return _result(deepcopy(state), reasons)
    _require(isinstance(added, (list, tuple, set, frozenset)) and all(_valid_uid(uid) for uid in added), "added_uids")
    saved = {_line_uid(r): dict(r, auto_removed=bool(operation and r["auto_removed"]), auto_used=_auto_used(r)) for r in state["lines"]}
    rebuilt = _build(current, entries, ctx, saved, bool(operation and state["auto_removed"]), events, operation, added)
    return _result(rebuilt, **({"operation": operation} if operation else {}))

def restore_previous_continuation(plan_state, current, entries, *, context=None, expected=None, future_events=None):
    return _rebuild(plan_state, current, entries, context, expected, future_events)

def reconcile_row_operation(plan_state, current, entries, *, operation, added_uids=(), context=None, expected=None, future_events=None):
    _require(operation in _ROW_OPS, "operation")
    return _rebuild(plan_state, current, entries, context, expected, future_events, operation, added_uids)

def _edit(state, expected, targets, apply, **extra):
    _, reasons = _guard(state, expected)
    result = deepcopy(state)
    if reasons:
        return _result(result, reasons)
    result["auto_removed"] |= apply is None
    positions = set(targets or ())
    for row in result["lines"]:
        if apply is None and row["start_origin"] == ORIGIN_AUTO:
            _reset_auto(row, "auto_removed")
            row["auto_removed"] = True
        elif apply and not row["deleted"] and row["position"] in positions:
            apply(row, extra)
    return _result(_summarize(result), **extra)

def _calculate(row, events, changed=False):
    end = prescriptions.period_end(row["started_on"], row["days"]) if cont._valid_days(row["days"]) else None
    hits = _future_hits(row["started_on"], end, events) if end else []
    reasons = set(row["reasons"]) - {"future_event_intersection", "date_out_of_range"}
    if hits or not end:
        reasons.add("future_event_intersection" if hits else "date_out_of_range")
        if changed:
            row.update(ended_on=None, end_origin=None)
    else:
        row.update(ended_on=end, end_origin=ORIGIN_AUTO)
    row["reasons"] = sorted(reasons)
    return not end or bool(hits), hits

def edit_start_date(plan_state, target_positions, new_started_on, *, origin=ORIGIN_MANUAL, expected=None, future_events=None):
    start = None if new_started_on in (None, "") else new_started_on
    _require(origin in VALID_ORIGINS and (start is None or origin != ORIGIN_EXPLICIT_CLEAR), "origin")
    _require(start is None or calendar_date(start), "new_started_on")
    def edit(row, extra):
        changed = start != row["started_on"]
        ref = cont._parse_date(row["reference_started_on"])
        delta = (cont._parse_date(start) - ref).days if ref and start else 0
        row.update(started_on=start, start_origin=origin if start else ORIGIN_EXPLICIT_CLEAR, auto_removed=False,
                   gap_days=max(delta, 0), overlap_days=max(-delta, 0), recheck_dispensing_instructions=changed or bool(delta))
        if row["decision"] == cont.AUTO_INITIAL:
            row["decision"] = cont.REFERENCE_ONLY
        _before(row, plan_state["issued_on"], start)
        if row["end_origin"] != ORIGIN_AUTO:
            _require(not start or not row["ended_on"] or start <= row["ended_on"], "new_started_on")
        elif start:
            _calculate(row, future_events, changed)
        else:
            row.update(ended_on=None, end_origin=ORIGIN_EXPLICIT_CLEAR)
    return _edit(plan_state, expected, target_positions, edit)

def edit_date_group(plan_state, from_started_on, to_started_on, *, expected=None, future_events=None):
    _require(calendar_date(from_started_on) and calendar_date(to_started_on), "started_on")
    targets = (r["position"] for r in plan_state["lines"] if r["decision"] != cont.EXCLUDED
               and r["started_on"] == from_started_on and r["start_origin"] in (ORIGIN_AUTO, ORIGIN_BATCH))
    return edit_start_date(plan_state, targets, to_started_on, origin=ORIGIN_BATCH, expected=expected, future_events=future_events)

def change_days(plan_state, target_positions, new_days, *, future_events=None, dispense_only_shortening=False, expected=None):
    _require(cont._valid_days(new_days), "new_days")
    _require(type(dispense_only_shortening) is bool, "dispense_only_shortening")
    def edit(row, extra):
        row["days"] = new_days
        if row["started_on"] and row["end_origin"] == ORIGIN_AUTO and row["decision"] != cont.EXCLUDED:
            stopped, hits = _calculate(row, future_events)
            extra["auto_recalc_stopped"] |= stopped
            extra["intersecting_events"].extend(hits)
    return _edit(plan_state, expected, () if dispense_only_shortening else target_positions, edit, dispense_only_preserved=dispense_only_shortening,
                 auto_recalc_stopped=False, intersecting_events=[])

def remove_auto_starts(plan_state, *, expected=None):
    return _edit(plan_state, expected, (), None)
