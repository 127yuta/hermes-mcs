"""前回期間未確定時の適格定期剤抽出・除外理由分離・手動一括開始日適用案を純粋計算で算出する（#1868）。

DB・現在時刻・タイムゾーン変換を使わず、前回未確定処方の適格定期剤候補と剤別除外理由、
手動一括開始日の適用案、1剤手修正・元に戻す・参考版不一致失効・復旧無効化を副作用なしで返す。"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy

from homecare_records import InvalidFields, calendar_date
import pharmacy_regular_continuation as cont

ORIGIN_MANUAL_BATCH_START, MAX_DAYS = "manual_batch_start", cont.MAX_DAYS
ORIGIN_MANUAL, ORIGIN_CLEARED, ORIGIN_ORIGINAL, ORIGIN_AUTO = "manual", "cleared", "original", "auto"
_MANUAL_ORIGINS, _ORIG_IN_ORIGINS = frozenset({ORIGIN_MANUAL, "manual_retype_auto"}), frozenset({None, ORIGIN_ORIGINAL, "paper_origin"})
_DUP_MATCHES, _NEW_MATCHES = frozenset({"duplicate", "ambiguous", "conflict"}), frozenset({"none", "new", "added"})
_HOLD_MATCHES = frozenset({"interrupted", "resumed", "unresolved_change"})
_DATE_KEYS = ("started_on", "ended_on", "original_started_on", "original_ended_on")
_PERIOD_ERR_KEYS = ("period_eligibility_error", "period_check_failed", "period_check_error", "period_eligibility_blocked")
_UNCONFIRMED = {"confirm_periods": False, "initial_confirm_periods": False, "period_confirmed_history": False, "next_continuation_basis": None}

def _check(ok, field):
    if not ok:
        raise InvalidFields([field])

def _opt_str(val, field):
    _check(val is None or isinstance(val, str), field)
    return val.strip() or None if isinstance(val, str) else None

def _opt_date(m, field):
    val = m.get(field)
    _check(val is None or val == "" or calendar_date(val), field)
    return val if isinstance(val, str) and val else None

def _valid_rx_id(val):
    return val is None or cont._pos_int(val) or (isinstance(val, str) and bool(val.strip()))

def _bool(val, field, *, opt=False):
    _check((opt and val is None) or type(val) is bool, field)
    return val

def _cleared(row):
    return _opt_str(row.get("origin"), "origin") == ORIGIN_CLEARED or bool(row.get("explicitly_cleared") or row.get("cleared"))

def _check_cleared_without_dates(row):
    _check(not (_cleared(row) and (row.get("started_on") or row.get("ended_on"))), "explicitly_cleared")

def _validate_lines(obj, field):
    _check(isinstance(obj, dict) and isinstance(obj.get("lines"), list), field)
    for row in obj["lines"]:
        _check(isinstance(row, dict) and cont._pos_int(row.get("position")) and (row.get("rp_no") is None or cont._pos_int(row.get("rp_no"))), "lines")
        _opt_str(row.get("origin"), "origin")
        _bool(row.get("period_confirmed"), "period_confirmed", opt=True)
        [_opt_date(row, k) for k in _DATE_KEYS]
        _check_cleared_without_dates(row)

def _validate_groups(plan):
    raw_elig, raw_excl = plan.get("eligible_rps"), plan.get("excluded_rps")
    _check(raw_elig is None or isinstance(raw_elig, (list, tuple)), "eligible_rps")
    _check(raw_excl is None or isinstance(raw_excl, (list, tuple)), "excluded_rps")
    elig, excl = {}, {}
    for g in raw_elig or ():
        _check(isinstance(g, dict) and cont._pos_int(g.get("rp_no")) and g["rp_no"] not in elig and cont._valid_days(g.get("days")) and calendar_date(g.get("previous_ended_on"))
               and isinstance(g.get("positions"), (list, tuple)) and all(cont._pos_int(x) for x in g["positions"]), "eligible_rps")
        elig[g["rp_no"]] = g
    for g in raw_excl or ():
        _check(isinstance(g, dict) and (g.get("rp_no") is None or cont._pos_int(g.get("rp_no")))
               and isinstance(g.get("reasons"), (list, tuple)) and all(isinstance(x, str) for x in g["reasons"]), "excluded_rps")
        if g.get("rp_no") is not None:
            excl[g["rp_no"]] = list(g["reasons"])
    return elig, excl

def _validate_prev_rx(rx):
    if rx is not None:
        _check(isinstance(rx, dict), "previous_prescription")
        _check(_valid_rx_id(rx.get("prescription_id")), "prescription_id")
        _bool(rx.get("period_confirmed"), "period_confirmed", opt=True)
        _opt_str(rx.get("unconfirmed_reason"), "unconfirmed_reason")

def _is_prev_confirmed(rx):
    if not isinstance(rx, dict):
        return False
    if (flag := _bool(rx.get("period_confirmed"), "period_confirmed", opt=True)) is not None:
        return flag
    return cont._present(rx.get("period_confirmed_by")) and cont._present(rx.get("period_confirmed_at"))

def _same_rx_id(left, right):
    return type(left) is type(right) and left == right

def _period_inconsistent(prev_rx):
    return prev_rx.get("period_consistent") is not None and prev_rx.get("period_consistent") is not True

def _batch_is_current(cur_line, prev_rx, prev_end_str):
    """一括適用行の参照先が現在の前回処方と一致するか。欠落は不一致。"""
    if not isinstance(prev_rx, dict) or prev_end_str is None:
        return False
    rx_id, ver = cur_line.get("reference_prescription_id"), cur_line.get("reference_previous_version")
    return (rx_id is not None and _same_rx_id(rx_id, prev_rx.get("prescription_id"))
            and cont._pos_int(ver) and _same_rx_id(ver, prev_rx.get("version"))
            and cur_line.get("reference_previous_ended_on") == prev_end_str
            and prev_rx.get("voided_at") is None and prev_rx.get("current_version") in (None, ver)
            and not _period_inconsistent(prev_rx))

def _non_regular_row(row):
    """計画時の判定と現在の行の値の両方で、定期でない理由を返す。"""
    return row.get("non_regular_reason") or cont._non_regular_oral_reason(row)

def _matches_eligibility(rows, group):
    """適格と判定した行の構成と日数が、適用先の行と一致するか。"""
    return (sorted(r["position"] for r in rows) == sorted(group["positions"])
            and all(type(r.get("days")) is int and r["days"] == group["days"] for r in rows))

def _norm_reason(text):
    low = text.lower()
    return ("residual_conflict" if "residual_conflict" in low or "carryover_conflict" in low else "residual_unknown" if "residual_unknown" in low or "ambiguous_dispense_breakdown" in low
            else "mid_course_change" if any(k in low for k in ("mid_course", "evening", "partial_start")) else text)

def _prev_end_check(prev_rx, prev_line):
    raw_s, p_days = prev_line.get("started_on"), prev_line.get("days")
    if (any(s.get(k) not in (None, "", "recorded") for s in (prev_rx, prev_line) for k in ("date_source", "start_source", "end_source")) or (end := cont._parse_date(prev_line.get("ended_on"))) is None
            or (p_days is not None and not cont._valid_days(p_days)) or (raw_s not in (None, "") and ((start := cont._parse_date(raw_s)) is None or end < start
                                            or (p_days is not None and (end - start).days + 1 != p_days)))):
        return None, ["schedule_unknown"]
    return (None, ["period_eligibility_error"]) if cont._add_days(end, 1) is None else (end.isoformat(), [])

def _residual_reasons(sources, prev_line):
    conflict = any(s.get("residual_conflict") or s.get("carryover_conflict") or s.get("residual_status") == "conflict" for s in sources)
    unknown = any(s.get("residual_unknown") or s.get("residual_status") not in (None, "conflict") for s in sources)
    rs = [code for cond, code in ((conflict, "residual_conflict"), (unknown, "residual_unknown")) if cond]
    if isinstance(prev_line, dict):
        d, h, cov, eff = prev_line.get("dispensed_days"), prev_line.get("on_hand_days"), prev_line.get("coverage_confirmed"), prev_line.get("days")
        if prev_line.get("breakdown_ambiguous") or (cov is not None and cov is not True) or ((d is not None or h is not None)
                and (cov is not True or type(d) is not int or type(h) is not int or d < 0 or h < 0 or (eff is not None and (not cont._valid_days(eff) or d + h != eff)))):
            rs.append("residual_unknown")
    return rs

def _line_snapshot(cur_line, prev_rx, prev_end_str, *, batch_current=False):
    """今回行を返り値の行にする。batch_current でない一括適用の日付は旧案として空欄にする。"""
    raw_o = _opt_str(cur_line.get("origin"), "origin")
    raw_s, raw_e, orig_s, orig_e = (_opt_date(cur_line, k) for k in _DATE_KEYS)
    cleared = _cleared(cur_line)
    manual = not cleared and (raw_o in _MANUAL_ORIGINS or bool(cur_line.get("manual_edited") or cur_line.get("manual_override") or cur_line.get("individually_edited")))
    stale = raw_o == ORIGIN_AUTO or (raw_o == ORIGIN_MANUAL_BATCH_START and not batch_current)
    eff_s, eff_e = (None, None) if stale else (raw_s, raw_e)
    orig_start = not cleared and not manual and (bool(cur_line.get("original_start_specified")) or orig_s is not None or (eff_s is not None and raw_o in _ORIG_IN_ORIGINS))
    orig_end = not cleared and not manual and not orig_start and (orig_e is not None or (eff_e is not None and raw_o in _ORIG_IN_ORIGINS))
    if cleared:
        start, end, origin = None, None, ORIGIN_CLEARED
    elif manual:
        start, end, origin = raw_s, raw_e, raw_o if raw_o in _MANUAL_ORIGINS else ORIGIN_MANUAL
    elif orig_start or orig_end or (raw_o and raw_o in _ORIG_IN_ORIGINS):
        start, end, origin = eff_s, eff_e, ORIGIN_ORIGINAL
    elif eff_s is not None or eff_e is not None:
        start, end, origin = eff_s, eff_e, raw_o
    else:
        start, end, origin = None, None, None
    refs = {"reference_prescription_id": prev_rx.get("prescription_id") if isinstance(prev_rx, dict) else None,
            "reference_previous_version": prev_rx.get("version") if isinstance(prev_rx, dict) and cont._pos_int(prev_rx.get("version")) else None,
            "reference_previous_ended_on": prev_end_str}
    if start is not None or end is not None:
        refs = {k: cur_line.get(k) for k in refs}  # 日付を残す行の参照は付け替えない
    days = cur_line.get("days")
    return {"position": cur_line["position"], "rp_no": cur_line.get("rp_no"), "line_kind": cur_line.get("line_kind"),
            "non_regular_reason": cont._non_regular_oral_reason(cur_line), "days": days if cont._valid_days(days) else None,
            "started_on": start, "ended_on": end,
            "original_started_on": orig_s or (start if orig_start else None), "original_ended_on": orig_e or (end if (orig_start or orig_end) else None),
            "origin": origin, "manual_edited": manual, "explicitly_cleared": cleared, "original_start_specified": orig_start, "batch_applied": False,
            **refs, "period_confirmed": False, "next_continuation_basis": None}

def _row_protection_reasons(row):
    o = _opt_str(row.get("origin"), "origin")
    if o == ORIGIN_CLEARED or row.get("explicitly_cleared"):
        return ["explicitly_cleared"]
    if o in _MANUAL_ORIGINS or row.get("manual_edited"):
        return ["manual_edited"]
    if row.get("original_start_specified") or row.get("original_started_on"):
        return ["original_start_specified"]
    dated = row.get("started_on") is not None or row.get("ended_on") is not None
    if o == ORIGIN_ORIGINAL or row.get("original_ended_on") or (dated and o not in (ORIGIN_MANUAL_BATCH_START, ORIGIN_AUTO)):
        return ["existing_period_preserved"]
    return []

def _evaluate_entry(current, entry, dup_keys, ver_conflict):
    cur_line, prev_rx, prev_line = entry["current_line"], entry.get("previous_prescription"), entry.get("previous_line")
    has_prev = isinstance(prev_rx, dict) and isinstance(prev_line, dict)
    match = entry["match_status"] if "match_status" in entry else ("unique" if has_prev else "none")
    role, prev_role = cur_line.get("role"), (prev_line.get("role") if isinstance(prev_line, dict) else None)
    sources = [s for s in (current, entry, cur_line, prev_rx, prev_line) if isinstance(s, dict)]
    line_sources = [s for s in (entry, cur_line, prev_line) if isinstance(s, dict)]
    prev_end_str, prev_end_rs = _prev_end_check(prev_rx, prev_line) if has_prev else (None, [])
    snap = _line_snapshot(cur_line, prev_rx, prev_end_str, batch_current=_batch_is_current(cur_line, prev_rx, prev_end_str))
    non_reg = snap["non_regular_reason"]
    p_nr = cont._non_regular_oral_reason(prev_line) if isinstance(prev_line, dict) else None
    bad_prev_rx = isinstance(prev_rx, dict) and (prev_rx.get("voided_at") is not None or prev_rx.get("prescription_id") is None or not cont._pos_int(prev_rx.get("version"))
                                                 or (prev_rx.get("current_version") is not None and (not cont._pos_int(prev_rx.get("current_version"))
                                                                               or prev_rx.get("current_version") != prev_rx.get("version")))
                                                 or _period_inconsistent(prev_rx))
    is_new = role in ("new", "added") or match in _NEW_MATCHES or (match == "unique" and not has_prev)
    match_rs = None if match == "unique" or match in _NEW_MATCHES else ("duplicate" if match in _DUP_MATCHES else f"match_{match}" if match in _HOLD_MATCHES else "match_unconfirmed")
    prev_key = (prev_rx.get("prescription_id"), prev_line.get("stored_position") or prev_line.get("position")) if has_prev else None
    filled_batch = snap["origin"] == ORIGIN_MANUAL_BATCH_START and (snap["started_on"] or snap["ended_on"])
    rs = (["existing_period_preserved"] if filled_batch else []) + _row_protection_reasons(snap) + _residual_reasons(sources, prev_line) + [
            _norm_reason(r) for r in cont._assessment_reasons(entry.get("assessment"))] + [
        code for cond, code in (
            (cur_line.get("deleted") or (isinstance(prev_line, dict) and prev_line.get("deleted")), "line_deleted"), (bool(non_reg or p_nr), non_reg or p_nr),
            (isinstance(prev_rx, dict) and prev_rx.get("prescription_kind") not in (None, "regular"),
             "temporary_prescription" if isinstance(prev_rx, dict) and prev_rx.get("prescription_kind") == "temporary" else "prescription_kind_not_regular"),
            (snap["rp_no"] is None or ver_conflict or bad_prev_rx or any(s.get(k) for s in sources for k in _PERIOD_ERR_KEYS), "period_eligibility_error"),
            (not non_reg and is_new, "new_or_added_line"), (role in ("temporary", "bridge") or prev_role in ("temporary", "bridge"), "non_continuable_role"),
            (match_rs is not None, match_rs), (any(s.get("duplicate") for s in line_sources) or prev_key in dup_keys, "duplicate"),
            (any(s.get("mid_course_change") or s.get("partial_start_uncertain") or s.get("start_timing") not in (None, "", "full_day") for s in line_sources), "mid_course_change"),
        ) if cond]
    if not non_reg:
        if (any(s.get("schedule_unknown") for s in line_sources) or any(s.get("split_refill_unknown") or s.get("fill_review") for s in sources)
                or cont._unreadable_direction(cur_line) or (isinstance(prev_line, dict) and cont._unreadable_direction(prev_line))
                or cont._has_special_schedule(cur_line) or (isinstance(prev_line, dict) and cont._has_special_schedule(prev_line)) or not cont._valid_days(cur_line.get("days"))):
            rs.append("schedule_unknown")
        rs.extend(prev_end_rs)
    return snap, sorted(set(rs)), prev_end_str, (has_prev and not is_new and not non_reg)

def _excluded_rp(rp_no, items, rp_reasons):
    keys = ("position", "rp_no", "started_on", "ended_on", "original_started_on", "original_ended_on", "origin")
    return {"rp_no": rp_no, "positions": [s["position"] for s, _, _, _ in items], "reasons": sorted(set(rp_reasons)),
            "preserved_lines": [{k: s[k] for k in keys} | {"reasons": sorted(set(rs or rp_reasons))} for s, rs, _, _ in items]}

def _batch_summary(lines):
    rows = [r for r in lines if r.get("origin") == ORIGIN_MANUAL_BATCH_START and cont._pos_int(r.get("rp_no"))]
    rps, starts = sorted({r["rp_no"] for r in rows}), {r.get("started_on") for r in rows if r.get("started_on") is not None}
    return {"applied_rp_nos": rps, "origin": ORIGIN_MANUAL_BATCH_START if rps else None, "applied_started_on": next(iter(starts)) if len(starts) == 1 else None}

def _manual_rps(lines):
    return sorted({r["rp_no"] for r in lines if (r.get("origin") in (_MANUAL_ORIGINS | {ORIGIN_CLEARED}) or r.get("manual_edited") or r.get("explicitly_cleared")) and cont._pos_int(r.get("rp_no"))})

def _unconfirmed_reason(current, prev_rxs, validated):
    nr = sorted({r for e in validated if isinstance(line := e.get("previous_line"), dict) and line.get("started_on") in (None, "") and (r := cont._non_regular_oral_reason(line))}
                | ({"prn_not_eligible"} if any(r.get("has_prn") for r in prev_rxs) else set()))
    has_mix = bool(nr) or any(bool(r.get("has_non_regular_mix")) for r in prev_rxs)
    explicit = next((s for r in [*prev_rxs, current] if (s := _opt_str(r.get("unconfirmed_reason"), "unconfirmed_reason"))), None)
    fallback = "non_regular_mixed" if has_mix else "no_previous_prescription" if not prev_rxs else "previous_period_unconfirmed"
    return {"code": explicit or fallback, "has_non_regular_mix": has_mix, "non_regular_reasons": nr}

def plan_candidates(current, entries, *, reference_ended_on=None, disabled=False):
    """前回期間未確定時の適格定期剤候補と剤別除外理由を副作用なしで算出する（初期入力0・事前選択0）。"""
    _check(isinstance(current, dict), "current")
    _check(isinstance(entries, (list, tuple)), "entries")
    _bool(disabled, "disabled")
    _opt_str(current.get("unconfirmed_reason"), "unconfirmed_reason")
    _validate_prev_rx(current.get("previous_prescription"))
    _check(reference_ended_on is None or calendar_date(reference_ended_on), "reference_ended_on")
    seen_pos, validated = set(), []
    for e in entries:
        _check(isinstance(e, dict) and isinstance(e.get("current_line"), dict), "entries")
        pos, rp_no = e["current_line"].get("position"), e["current_line"].get("rp_no")
        _check(cont._pos_int(pos) and pos not in seen_pos, "position")
        _check(rp_no is None or cont._pos_int(rp_no), "rp_no")
        _check("match_status" not in e or e["match_status"] is None or isinstance(e["match_status"], str), "match_status")
        _validate_prev_rx(e.get("previous_prescription"))
        if (pl := e.get("previous_line")) is not None:
            _check(isinstance(pl, dict), "previous_line")
            [_check(pl.get(k) is None or cont._pos_int(pl.get(k)), k) for k in ("stored_position", "position")]
            _opt_str(pl.get("role"), "role")
        _opt_str(e["current_line"].get("role"), "role")
        _check_cleared_without_dates(e["current_line"])
        seen_pos.add(pos)
        validated.append(e)
    validated.sort(key=lambda e: e["current_line"]["position"])
    prev_rxs = [r for r in [current.get("previous_prescription"), *(e.get("previous_prescription") for e in validated)] if isinstance(r, dict)]
    ref_pairs = {(r.get("prescription_id"), r.get("version")) for r in prev_rxs if cont._pos_int(r.get("version"))}
    ref_rx_id, ref_ver = next(iter(ref_pairs)) if len(ref_pairs) == 1 else (None, None)
    base = {"reference_prescription_id": ref_rx_id, "reference_previous_version": ref_ver, "initial_filled_count": 0,
            "preselected_rp_nos": [], "invalidated": False, "invalidation_reason": None, **_UNCONFIRMED}
    early = ("disabled" if (disabled or current.get("disabled")) else "previous_period_confirmed" if any(_is_prev_confirmed(r) for r in prev_rxs)
             else ("temporary_prescription" if current.get("prescription_kind") == "temporary" else "prescription_kind_not_regular") if current.get("prescription_kind") != "regular" else None)
    if early is not None:
        return {**base, "applicable": False, "disabled": early == "disabled", "ineligible_reason": early, "unconfirmed_reason": None,
                "reference_previous_ended_on": None, "eligible_rps": [], "excluded_rps": [],
                "lines": [_line_snapshot(e["current_line"], e.get("previous_prescription"), None, batch_current=False) for e in validated]}
    prev_keys = Counter((e["previous_prescription"].get("prescription_id"), e["previous_line"].get("stored_position") or e["previous_line"].get("position"))
                        for e in validated if isinstance(e.get("previous_prescription"), dict) and isinstance(e.get("previous_line"), dict)
                        and (e["previous_line"].get("stored_position") or e["previous_line"].get("position")) is not None)
    evaluated = [_evaluate_entry(current, e, {k for k, c in prev_keys.items() if c > 1}, len(ref_pairs) > 1) for e in validated]
    groups, candidates, excluded = {}, [], []
    for item in evaluated:
        groups.setdefault((0, item[0]["rp_no"], 0) if item[0]["rp_no"] is not None else (1, 0, item[0]["position"]), []).append(item)
    for key in sorted(groups):
        items = groups[key]
        rp_no, prev_ends, days_set = items[0][0]["rp_no"], {pe for _, _, pe, _ in items if pe is not None}, {s["days"] for s, _, _, _ in items if s["days"] is not None}
        rs = sorted(set([r for _, rl, _, _ in items for r in rl] + [c for cond, c in ((len(prev_ends) > 1, "different_previous_end"),
                    (len(items) > 1 and ((any(c for _, _, _, c in items) and any(rl for _, rl, _, _ in items)) or len(days_set) > 1), "mixed_rp")) if cond]))
        (candidates.append((rp_no, next(iter(prev_ends)), items)) if not rs and len(prev_ends) == 1 else excluded.append(_excluded_rp(rp_no, items, rs)))
    by_end = {}
    for rp_no, day, items in candidates:
        group = by_end.setdefault(day, {"ended_on": day, "rp_nos": [], "positions": []})
        group["rp_nos"].append(rp_no)
        group["positions"].extend(row["position"] for row, _, _, _ in items)
    if len(by_end) > 1:
        base["reference_end_groups"] = [by_end[day] for day in sorted(by_end)]
        for group in base["reference_end_groups"]:
            group["positions"].sort()
    most = max((len(group["rp_nos"]) for group in by_end.values()), default=0)
    winners = [day for day, group in by_end.items() if len(group["rp_nos"]) == most]
    common_end = reference_ended_on if reference_ended_on is not None else (winners[0] if len(winners) == 1 else None)
    eligible = []
    for rp_no, prev_end, items in candidates:
        (eligible.append({"rp_no": rp_no, "positions": [s["position"] for s, _, _, _ in items], "days": items[0][0]["days"],
                          "previous_ended_on": prev_end, "previous_prescription_id": ref_rx_id, "previous_version": ref_ver, "selected": False, "lines": [dict(s) for s, _, _, _ in items]})
         if common_end is not None and prev_end == common_end else excluded.append(_excluded_rp(rp_no, items, ["different_previous_end"])))
    excluded.sort(key=lambda g: (0, g["rp_no"], 0) if g["rp_no"] is not None else (1, 0, g["positions"][0]))
    return {**base, "applicable": True, "disabled": False, "ineligible_reason": None, "unconfirmed_reason": _unconfirmed_reason(current, prev_rxs, validated),
            "reference_previous_ended_on": common_end, "eligible_rps": eligible, "excluded_rps": excluded, "lines": [dict(s) for s, _, _, _ in evaluated]}

def _clear_non_preserved(line, *, include_batch=True):
    row = dict(line)
    if _row_protection_reasons(row):
        return row, False
    was_batch = row.get("origin") == ORIGIN_MANUAL_BATCH_START or bool(row.get("batch_applied"))
    if (include_batch and was_batch) or row.get("origin") == ORIGIN_AUTO:
        row.update(started_on=None, ended_on=None, origin=None, batch_applied=False, period_confirmed=False, next_continuation_basis=None)
    return row, was_batch

def apply_batch_start(plan, selected_rp_nos, started_on, *, disabled=False):
    """選択された適格定期剤だけに手動開始日を一括適用し、終了日を暦日算出する（期間確定フラグは初期オフ）。"""
    _validate_lines(plan, "plan")
    _bool(disabled, "disabled")
    _check(isinstance(selected_rp_nos, (list, tuple, set, frozenset)), "selected_rp_nos")
    _check((start_date := cont._parse_date(started_on)) is not None, "started_on")
    elig, excl = _validate_groups(plan)
    is_dis, meta = bool(disabled or plan.get("disabled")), {k: plan.get(k) for k in ("reference_prescription_id", "reference_previous_version", "reference_previous_ended_on")}
    if is_dis or not plan.get("applicable") or plan.get("invalidated"):
        reason = "disabled" if is_dis else (plan.get("invalidation_reason") or plan.get("ineligible_reason") or "not_applicable")
        return {**meta, **_UNCONFIRMED, "applicable": False, "disabled": is_dis, "origin": None, "applied_started_on": None, "applied_rp_nos": [],
                "rejected_rp_nos": [{"rp_no": r, "reasons": [reason]} for r in selected_rp_nos], "invalidated": bool(plan.get("invalidated") or is_dis),
                "invalidation_reason": reason if is_dis else plan.get("invalidation_reason"), "undo_snapshot": None, "lines": [_clear_non_preserved(r)[0] for r in plan["lines"]]}
    rows_by_rp, targets, rejected, seen = {}, {}, [], set()
    for r in plan["lines"]:
        if cont._pos_int(r.get("rp_no")):
            rows_by_rp.setdefault(r["rp_no"], []).append(r)
    for rp_no in selected_rp_nos:
        if not cont._pos_int(rp_no):
            rejected.append({"rp_no": rp_no, "reasons": ["invalid_rp_no"]})
        elif rp_no not in seen:
            seen.add(rp_no)
            if rp_no not in elig or rp_no not in rows_by_rp:
                rejected.append({"rp_no": rp_no, "reasons": list(excl.get(rp_no, ["not_eligible"]))})
            elif prot := sorted({rsn for r in rows_by_rp[rp_no] for rsn in _row_protection_reasons(r)}
                                | {why for r in rows_by_rp[rp_no] if (why := _non_regular_row(r))}
                                | ({"eligible_rp_mismatch"} if not _matches_eligibility(rows_by_rp[rp_no], elig[rp_no]) else set())):
                rejected.append({"rp_no": rp_no, "reasons": prot})
            elif (end_date := cont._add_days(start_date, elig[rp_no]["days"] - 1)) is None:
                rejected.append({"rp_no": rp_no, "reasons": ["date_out_of_range"]})
            else:
                targets[rp_no] = (started_on, end_date.isoformat(), elig[rp_no]["previous_ended_on"])
    before_lines = [_clear_non_preserved(r, include_batch=False)[0] for r in plan["lines"]]
    new_lines = [(dict(r) | {"started_on": targets[r["rp_no"]][0], "ended_on": targets[r["rp_no"]][1], "origin": ORIGIN_MANUAL_BATCH_START, "batch_applied": True,
                             "reference_prescription_id": meta["reference_prescription_id"], "reference_previous_version": meta["reference_previous_version"],
                             "reference_previous_ended_on": targets[r["rp_no"]][2], "period_confirmed": False, "next_continuation_basis": None}
                  if r.get("rp_no") in targets else dict(r)) for r in plan["lines"]]
    return {**meta, **_UNCONFIRMED, **_batch_summary(new_lines), "applicable": True, "disabled": False,
            "eligible_rps": deepcopy(list(plan.get("eligible_rps") or ())), "excluded_rps": deepcopy(list(plan.get("excluded_rps") or ())),
            "rejected_rp_nos": rejected, "invalidated": False, "invalidation_reason": None, "undo_snapshot": {**meta, "lines": before_lines} if targets else None, "lines": new_lines}

def edit_rp_start(state, rp_no, started_on=None, *, ended_on=None, clear=False):
    """反映後に1剤だけ手修正または意図した消去を行い、他剤・未確定状態を保持する。"""
    _validate_lines(state, "state")
    _bool(clear, "clear")
    _check(cont._pos_int(rp_no) and any(type(r.get("rp_no")) is int and r["rp_no"] == rp_no and not _non_regular_row(r) for r in state["lines"]), "rp_no")
    if clear:
        _check(started_on is None and ended_on is None, "clear")
        start_date = explicit_end = None
    else:
        _check((start_date := cont._parse_date(started_on)) is not None, "started_on")
        explicit_end = cont._parse_date(ended_on) if ended_on is not None else None
        _check(ended_on is None or (explicit_end is not None and explicit_end >= start_date), "ended_on")
    new_lines = []
    for row in state["lines"]:
        c = dict(row)
        if type(c.get("rp_no")) is int and c["rp_no"] == rp_no and not _non_regular_row(c):
            if clear:
                c.update(started_on=None, ended_on=None, origin=ORIGIN_CLEARED, manual_edited=False, explicitly_cleared=True, batch_applied=False, period_confirmed=False, next_continuation_basis=None)
            else:
                calc_end = explicit_end.isoformat() if explicit_end else None
                if explicit_end is None and cont._valid_days(c.get("days")):
                    _check((end_d := cont._add_days(start_date, c["days"] - 1)) is not None, "started_on")
                    calc_end = end_d.isoformat()
                c.update(started_on=started_on, ended_on=calc_end, origin=ORIGIN_MANUAL, manual_edited=True, explicitly_cleared=False,
                         batch_applied=False, reference_previous_ended_on=None, period_confirmed=False, next_continuation_basis=None)
        new_lines.append(c)
    return {**state, **_UNCONFIRMED, **_batch_summary(new_lines), "lines": new_lines}

def _strip_batch_and_auto(state, *, invalidated=False, invalidation_reason=None, disabled=None):
    _validate_lines(state, "state")
    pairs = [_clear_non_preserved(r) for r in state["lines"]]
    new_lines, cleared_rps, inv = [c for c, _ in pairs], sorted({c["rp_no"] for c, was_b in pairs if was_b and cont._pos_int(c.get("rp_no"))}), bool(state.get("invalidated")) or bool(invalidated)
    return {**state, **_UNCONFIRMED, "disabled": state.get("disabled", False) if disabled is None else bool(disabled), "origin": None, "applied_started_on": None, "applied_rp_nos": [],
            "undo_snapshot": None, "invalidated": inv, "invalidation_reason": (state.get("invalidation_reason") or invalidation_reason or "invalidated") if inv else None,
            "undone_rp_nos": cleared_rps, "invalidated_rp_nos": cleared_rps if inv else [], "preserved_manual_rp_nos": _manual_rps(new_lines), "lines": new_lines}

def undo_batch_start(state):
    """一括適用分だけを取り消し、手修正・意図した消去・原本指定を保持しつつ旧自動分を復活させない。"""
    return _strip_batch_and_auto(state)

def reconcile_previous_version(state, current_previous_version, *, previous_prescription_id=None,
                               previous_period_confirmed=False, disabled=False):
    """前回処方版の訂正・確定・復旧無効化を照合し、不一致や無効化時は旧案のみ無効化して手修正を保持する。"""
    _validate_lines(state, "state")
    _bool(previous_period_confirmed, "previous_period_confirmed")
    _bool(disabled, "disabled")
    _check(previous_prescription_id is not None and _valid_rx_id(previous_prescription_id), "prescription_id")
    ref_rx_id, ref_ver = state.get("reference_prescription_id"), state.get("reference_previous_version")
    _check(_valid_rx_id(ref_rx_id), "reference_prescription_id")
    rx_mismatch = not _same_rx_id(previous_prescription_id, ref_rx_id)
    ver_mismatch = not cont._pos_int(current_previous_version) or not cont._pos_int(ref_ver) or current_previous_version != ref_ver
    inv_reason = ("disabled" if (disabled or state.get("disabled")) else "previous_period_confirmed" if previous_period_confirmed
                  else "previous_prescription_mismatch" if rx_mismatch else "previous_version_mismatch" if ver_mismatch else None)
    if state.get("invalidated") or inv_reason is not None:
        return _strip_batch_and_auto(state, invalidated=True, invalidation_reason=state.get("invalidation_reason") or inv_reason or "invalidated",
                                     disabled=True if (disabled or state.get("disabled")) else None)
    return {**state, **_UNCONFIRMED, "invalidated": False, "invalidation_reason": None, "invalidated_rp_nos": [],
            "preserved_manual_rp_nos": _manual_rps(state["lines"]), "lines": [dict(r) for r in state["lines"]]}
