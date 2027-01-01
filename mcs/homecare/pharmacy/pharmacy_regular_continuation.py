"""定期内服の前回確定終了日の翌日と剤単位集約を求める（#1806・#1807 / #1749）。

``evaluate_line`` と ``plan_continuation`` は DB・現在時刻・タイムゾーン変換・24時間加算を使わない純粋計算。
``read`` は #1748 の元行照合と #1764 の引継ぎ判定を同じ読取りから渡すだけで、何も保存しない。"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import date, timedelta
import math

import homecare_links
from homecare_records import InvalidFields, calendar_date, record_id
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash
import pharmacy_care_transitions as transitions
import pharmacy_carryover as carryover
import pharmacy_directions as directions
import pharmacy_expected as expected
from pharmacy_medication_changes import product
import pharmacy_medication_review as review
from pharmacy_paper_lifecycle import PAPER_SCHEDULE_UNTRANSCRIBED
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_history as regular_history
from pharmacy_residuals import continuation_day_reasons, day_reasons

AUTO_INITIAL, REFERENCE_ONLY, EXCLUDED, MAX_DAYS = "auto_initial", "reference_only", "excluded", 999
_ORAL_FORM = "1"
_SPECIAL_SUPPLEMENTS = frozenset({"1", "3", "5"})
_EXCLUDED_ROLES = frozenset({"new", "added", "temporary", "bridge"})
_EXCLUDED_MATCHES = frozenset({"none", "new", "added"})
_REFERENCE_MATCHES = frozenset({"ambiguous", "duplicate", "interrupted", "resumed", "unresolved_change", "conflict"})
_FORBIDDEN_DATE_KEYS = ("dispensed_on", "delivered_on", "received_on", "visit_date",
                        "expected_ended_on", "set_last_on", "supply_next", "supply_runout")
_KIND_REASONS = {"prn": "prn_not_eligible", "topical": "topical_not_eligible", "injection": "injection_not_eligible",
                 "2": "prn_not_eligible", "3": "topical_not_eligible", "5": "injection_not_eligible"}


def _pos_int(v):
    return type(v) is int and v > 0


def _valid_days(v):
    return type(v) is int and 1 <= v <= MAX_DAYS


def _parse_date(v):
    return date.fromisoformat(v) if calendar_date(v) else None


def _present(v):
    return bool(v.strip()) if isinstance(v, str) else ((v > 0) if type(v) is int else (type(v) is float and math.isfinite(v) and v > 0))


def _add_days(day, offset):
    try:
        return day + timedelta(days=offset)
    except OverflowError:
        return None


def _diff_summary(target, candidate):
    delta = (target - candidate).days
    return ({"direction": "gap", "days": delta, "label": f"{delta}日空く"} if delta > 0
            else {"direction": "overlap", "days": -delta, "label": f"{-delta}日重なる"} if delta < 0
            else {"direction": "match", "days": 0, "label": "一致"})


def _non_regular_oral_reason(line):
    kind, direction = line.get("line_kind"), line.get("direction")
    if kind != "regular":
        return (_KIND_REASONS.get(kind) if isinstance(kind, str) else None) or "non_regular_oral"
    for form in (line.get("form"), direction.get("form") if isinstance(direction, dict) else None):
        if form is not None and (not isinstance(form, str) or form != _ORAL_FORM or directions.KINDS.get(form) != "regular"):
            return (_KIND_REASONS.get(form) if isinstance(form, str) else None) or "non_regular_oral"
    return None


def _valid_supplements(supps):
    if not isinstance(supps, (list, tuple)) or len(supps) > 99:
        return False
    pairs = []
    for it in supps:
        if (not isinstance(it, dict) or set(it) != {"kind", "text"} or not isinstance(it["kind"], str)
                or it["kind"] not in directions.SUPPLEMENTS or not directions.valid_text(it["text"], 150)):
            return False
        pairs.append((it["kind"], it["text"]))
    return len(pairs) == len(set(pairs))


def _unreadable_direction(line):
    direction = line.get("direction")
    return (bool(line.get("unreadable_direction")) or not isinstance(direction, dict)
            or direction.get("form") != _ORAL_FORM or directions.KINDS.get(direction["form"]) != "regular"
            or not _valid_supplements(direction.get("supplements", [])))


def _has_special_schedule(line):
    interval, direction = line.get("interval_days"), line.get("direction")
    supps = direction.get("supplements") if isinstance(direction, dict) else None
    return (bool(interval is not None and (type(interval) is not int or interval != 1))
            or (isinstance(supps, (list, tuple))
                and any(isinstance(it, dict) and isinstance(it.get("kind"), str) and it["kind"] in _SPECIAL_SUPPLEMENTS for it in supps))
            or bool(line.get("special_schedule") or line.get("schedule_flags") or line.get("schedule_instructions")))


def _assessment_reasons(raw):
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["mid_course_change"]
    items = raw.get("reasons")
    if isinstance(items, str):
        reasons = [items.strip()] if items.strip() else []
    elif isinstance(items, (list, tuple, set, frozenset)):
        reasons = [it.strip() if isinstance(it, str) and it.strip() else "mid_course_change" for it in items]
    else:
        reasons = ["mid_course_change"] if items is not None else []
    return reasons or (["mid_course_change"] if raw.get("hold") else [])


def _previous_period(prev_rx, prev_line):
    if any(src.get(k) not in (None, "", "recorded") for src in (prev_rx, prev_line)
           for k in ("date_source", "start_source", "end_source")):
        return None, ["substituted_date_forbidden"], {}
    start, end = _parse_date(prev_line.get("started_on")), _parse_date(prev_line.get("ended_on"))
    if start is None or end is None:
        subst = any(src.get(k) not in (None, "") for src in (prev_rx, prev_line) for k in _FORBIDDEN_DATE_KEYS)
        return None, ["previous_period_missing"] + (["substituted_date_forbidden"] if subst else []), {}
    if end < start:
        return None, ["previous_period_reversed"], {}
    if (next_day := _add_days(end, 1)) is None:
        return None, ["date_out_of_range"], {}
    reasons, confirmed = [], prev_rx.get("period_confirmed")
    if (not _present(prev_rx.get("period_confirmed_by")) or not _present(prev_rx.get("period_confirmed_at"))
            or (confirmed is not None and confirmed is not True)):
        reasons.append("period_unconfirmed")
    if prev_rx.get("voided_at") is not None:
        reasons.append("previous_voided")
    version, cur_ver = prev_rx.get("version"), prev_rx.get("current_version")
    if not _pos_int(version) or (cur_ver is not None and (not _pos_int(cur_ver) or cur_ver != version)):
        reasons.append("previous_version_mismatch")
    conf_ver, consistent = prev_rx.get("period_confirmed_version"), prev_rx.get("period_consistent")
    if ((conf_ver is not None and (not _pos_int(conf_ver) or not _pos_int(version) or conf_ver != version))
            or (consistent is not None and consistent is not True)):
        reasons.append("period_version_mismatch")
    span_days, eff_days = (end - start).days + 1, prev_line.get("days")
    disp, hand, cov = prev_line.get("dispensed_days"), prev_line.get("on_hand_days"), prev_line.get("coverage_confirmed")
    if (prev_line.get("breakdown_ambiguous") or (cov is not None and cov is not True)
            or ((disp is not None or hand is not None)
                and (cov is not True or type(disp) is not int or type(hand) is not int
                     or disp < 0 or hand < 0 or not _valid_days(eff_days) or disp + hand != eff_days))):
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
    if not cur_line.get(PAPER_SCHEDULE_UNTRANSCRIBED) and _has_special_schedule(cur_line):
        reasons.append("special_schedule")
    if isinstance(prev_rx, dict) and prev_rx.get("prescription_kind") != "regular":
        reasons.append("previous_temporary_prescription" if prev_rx.get("prescription_kind") == "temporary"
                       else "previous_kind_not_regular")
    if isinstance(prev_line, dict):
        if prev_line.get("deleted"):
            reasons.append("previous_line_deleted")
        if isinstance(prev_role := prev_line.get("role"), str) and prev_role in ("temporary", "bridge"):
            reasons.append("previous_non_continuable_role")
        if reason := _non_regular_oral_reason(prev_line):
            reasons.append(f"previous_{reason}")
        if not prev_line.get(PAPER_SCHEDULE_UNTRANSCRIBED) and _has_special_schedule(prev_line):
            reasons.append("previous_special_schedule")
    return reasons


def evaluate_line(current, entry):
    """対応する前回行・今回行の1件を副作用なしで評価し、継続区分・候補日・根拠・理由を返す。"""
    if not isinstance(current, dict) or not isinstance(entry, dict) or not isinstance(entry.get("current_line"), dict):
        raise InvalidFields(["current" if not isinstance(current, dict) else "entry"])
    cur_line = entry["current_line"]
    pos, rp_no = cur_line.get("position"), cur_line.get("rp_no")
    if not _pos_int(pos) or (rp_no is not None and not _pos_int(rp_no)):
        raise InvalidFields([k for k, ok in (("position", _pos_int(pos)), ("rp_no", rp_no is None or _pos_int(rp_no))) if not ok])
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

    prev_role = prev_line.get("role") if isinstance(prev_line, dict) else None
    ref_reasons = (["role_unconfirmed"] if role not in (None, "", "continue")
                   or prev_role not in (None, "", "continue", "new", "added") else [])
    if any(line.get(PAPER_SCHEDULE_UNTRANSCRIBED) for line in (cur_line, prev_line) if isinstance(line, dict)):
        ref_reasons.append(PAPER_SCHEDULE_UNTRANSCRIBED)
    if _unreadable_direction(cur_line) or (isinstance(prev_line, dict) and _unreadable_direction(prev_line)):
        ref_reasons.append("unreadable_direction")
    if match_status != "unique":
        ref_reasons.append(f"match_{match_status}" if isinstance(match_status, str) and match_status in _REFERENCE_MATCHES
                           else "match_unconfirmed")
    elif not has_prev:
        ref_reasons.append("no_previous_match")
    if any(src.get(k) for src in (current, cur_line, prev_rx, prev_line) if isinstance(src, dict)
           for k in ("split_refill_unknown", "fill_review")):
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
        end_date = _add_days(next_day, cur_days - 1)
        ref_e = end_date.isoformat() if end_date else None
        if end_date is None:
            ref_reasons.append("date_out_of_range")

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
        return _row(pos, rp_no, AUTO_INITIAL, auto_s=ref_s, auto_e=ref_e, ref_s=ref_s, ref_e=ref_e, existing=existing_raw, basis=basis)
    return _row(pos, rp_no, REFERENCE_ONLY, ref_s=ref_s, ref_e=ref_e, existing=existing_raw,
                existing_diff=existing_diff, issued_gap=issued_gap, provisional=provisional, reasons=ref_reasons, basis=basis)


def _rp_entry(rp_no, positions, decision, *, aggregated=False, start=None, end=None, reasons=()):
    return {"rp_no": rp_no, "positions": positions, "decision": decision, "aggregated": aggregated,
            "auto_started_on": start, "auto_ended_on": end, "reasons": sorted(set(reasons))}


def plan_continuation(current, entries):
    """処方内の全行を決定的に評価し、同一剤の全行が同一の自動初期値で一致する場合だけ剤単位に集約する。"""
    if not isinstance(current, dict) or not isinstance(entries, (list, tuple)):
        raise InvalidFields(["current" if not isinstance(current, dict) else "entries"])
    evaluated = sorted((evaluate_line(current, e) for e in entries), key=lambda row: row["position"])
    if len({row["position"] for row in evaluated}) != len(evaluated):
        raise InvalidFields(["position"])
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


# ここから下は実DBの照合（#1807）。判定規則は #1748・#1764 と上の純粋計算に置き、ここでは対応づけだけを行う。

_NO_MATCH = frozenset({"no_unique_match", "no_previous_regular"})


def _roles(rx):
    """薬品行ごとの明示された役割。「継続」より臨時・追加などの指定を優先する。"""
    roles = {}
    for item in rx.get("medication_changes") or ():
        pos, role = item.get("position"), item.get("role")
        if pos and role and roles.get(pos) in (None, "continue"):
            roles[pos] = role
    return roles


def _judged_line(rx, position, roles, days):
    """保存した行に、判定に使う表示位置・役割・連日でない追加指示の有無を添えた複製を返す。"""
    line = dict(rx["lines"][position - 1], position=position)
    if role := roles.get(position):
        line["role"] = role
    if days[position - 1] == PAPER_SCHEDULE_UNTRANSCRIBED:
        line[PAPER_SCHEDULE_UNTRANSCRIBED] = True
    rules = expected.line_schedules(rx.get("instructions"), position, line.get("rp_no"))
    if days[position - 1] == "schedule" and any(
            rule.get("status") == "confirmed" and (rule.get("value") or {}).get("pattern") not in (None, "daily")
            for rule in rules):
        line["schedule_instructions"] = True
    return line


def _previous_entry(rx, source, courses, roles, days):
    """前回の版と行。開始日・終了日の記載がなければ、確定した服用期間が一組のときだけ使う。"""
    position = source["position"]
    line = _judged_line(rx, position, roles, days)
    line["stored_position"] = source["stored_position"]
    if courses and all(course["confirmed"] for course in courses):
        for field, part in (("started_on", "starts_on"), ("ended_on", "ends_on")):
            values = {course[part] for course in courses}
            if not line.get(field) and len(values) == 1:
                line[field] = values.pop()
    header = {key: rx.get(key) for key in ("prescription_id", "version", "prescription_kind",
                                           "period_confirmed_by", "period_confirmed_at", "voided_at")}
    header["current_version"], header["version"] = rx["version"], source["version"]
    return header, line


def _match_status(match, source, history, line, previous_products):
    """見つからない行と確かめられない行を分ける。同じ薬が前回にあれば、用量などの変更として保留する。"""
    reasons = set(match["reasons"])
    if match["source"] and not reasons:
        return "unique"
    if source:
        return "unresolved_change"
    if history in ("failed", "unknown"):
        return "unconfirmed"
    for reason, status in (("ambiguous_line", "ambiguous"), ("conflict", "conflict")):
        if reason in reasons:
            return status
    if reasons <= _NO_MATCH:
        return "unresolved_change" if product(line) in previous_products else "none"
    return "unconfirmed"


def _extension(row, evidence, current_line):
    """今回の期間に重なる中止・固定終了・部分日の根拠。#1782 が再検査に使い、確定には変えない。

    期間は #1764 の照合と同じで、今回行に記載された開始日・終了日を参考候補より優先する。"""
    start = current_line.get("started_on") or row["reference_started_on"]
    end = current_line.get("ended_on") or prescriptions.period_end(start, current_line.get("days"))
    findings = [{key: fact[key] for key in ("kind", "reference", "reasons", "timing", "starts_on", "ends_on")}
                for fact in evidence
                if start and fact["period"] and fact["reasons"]
                and (not end or not fact["starts_on"] or fact["starts_on"] <= end)
                and (not fact["ends_on"] or fact["ends_on"] >= start)]
    return {"starts_on": start, "ends_on": end, "fixed_end": current_line.get("ended_on") or None, "findings": findings}


def _schedule_history(db, patient, rows, result):
    """試算にだけ使う入院の照合と、前回末日そのものを信頼できるかの判定。"""
    stays = None
    for line in result["lines"]:
        row = rows[line["position"]]
        previous = row["period"]["previous"]
        if previous:
            # 今回の開始日が翌日と違っても、前回の各時点の確定期間と記載が一致すれば差を示せる。
            basis = line["basis"]
            basis["previous_end_confirmed"] = all(
                c["confirmed"] and c["starts_on"] == basis.get("previous_started_on")
                and c["ends_on"] == basis.get("previous_ended_on") for c in previous
            ) and not any("period_conflict" in fact["reasons"] for fact in row["evidence"])
            continue
        # 対応済みの薬には退院時の照合がある。対象外と判明した薬に全員分の入院を重ねない。
        if stays is None:
            try:
                stays = transitions.unmatched_hospital_periods(db, patient)
            except carryover.READ_ERRORS:
                result["history"]["transitions"] = "failed"
                return
        row["evidence"] = [*row["evidence"], *stays]


def _previous_products(db, current, history):
    """未対応の行が前回の薬の変更かを、同じ処方元・診療科の直近の定期だけで確かめる。"""
    if history == "failed" or not current.get("issued_on"):
        return frozenset()
    request = {"part": "previous-regular", "issued_on": current["issued_on"]}
    items = review.read(db, current["patient_id"], request)["items"]
    series = regular_history._source(db, current)
    return frozenset(product(row["line"]) for item in items
                     if item["prescription_id"] != current.get("prescription_id") and regular_history._matches(item, series)
                     for row in item.get("rows", ())) - {None}


def read(db, current, ctx, *, revision=None, disabled=False, planner=plan_continuation, for_schedule=False):
    """今回の入力または登録済みの版を、同じ読取りで照合して継続案を返す。何も保存しない。

    ``disabled`` は復旧用で、DBを読まず継続案を返さない。日付の入力と日数からの終了日計算には関与しない。
    ``planner`` は通常の継続判定か、同じ照合結果から画面の初期値を求める処理。
    ``for_schedule`` は服用回数の試算に限り、中止などの照合に使う元行を返す。
    ``revision`` は以前の戻り値と根拠が変わっていないことを確かめる。"""
    if disabled:
        return {"disabled": True, "lines": [], "rp_groups": [], "approval": False, "actual": False}
    with nullcontext() if db.in_transaction else read_snapshot(db):
        patient = record_id(current["patient_id"])
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        references = (review.regular_references(db, patient, current, for_schedule=for_schedule)
                      if "version" in current else review.preview_references(db, current, {}, for_schedule=for_schedule))
        positions = range(1, len(current["lines"]) + 1)
        carried = carryover.read(db, current, references, ctx, row_keys=list(positions))
        history = carried["history"]["source"]
        rows = {row["position"]: row for row in carried["rows"]}
        roles, days, editions = _roles(current), continuation_day_reasons(current), {}
        products = None
        entries = []
        for pos, match in zip(positions, references["matches"], strict=True):
            row, line = rows[pos], _judged_line(current, pos, roles, days)
            # 行全体の対応が保留でも、#1764 が時点ごとに元行を特定できれば参考日付の根拠にする。
            source = row["source"] or next((part["source"] for part in row["packing"] if part["source"]), None)
            entry = {"current_line": line, "assessment": {"reasons": row["period"]["reasons"]}}
            if source:
                key = source["prescription_id"]
                if key not in editions:
                    rx = prescriptions.prescription(db, key, for_review=True, include_instruction_state=True,
                                                    include_empty_instructions=True)
                    editions[key] = rx, _roles(rx), day_reasons(rx)
                rx, previous_roles, previous_days = editions[key]
                entry["previous_prescription"], previous_line = _previous_entry(
                    rx, source, row["period"]["previous"], previous_roles, previous_days)
                entry["previous_line"] = previous_line
                following = prescriptions.period_end(previous_line.get("ended_on"), 2)
                if following and row["period"]["next_start"] not in (None, following):
                    # 記載された終了日と確定期間の翌日が食い違う日付は自動にしない。
                    entry["assessment"]["reasons"] = [*row["period"]["reasons"], "period_conflict"]
            elif products is None:
                products = _previous_products(db, current, history)
            entry["match_status"] = _match_status(match, source, history, line, products or ())
            entries.append(entry)
        result = planner(current, entries)
        result.update(patient_id=patient, history=carried["history"], disabled=False, approval=False, actual=False)
        if for_schedule:
            _schedule_history(db, patient, rows, result)
            result["schedule_sources"] = references["schedule_sources"]
        for line in result["lines"]:
            pos = line["position"]
            facts = rows[pos]["evidence"]
            line["extension"] = _extension(line, facts, current["lines"][pos - 1])
            # 登録時に採用した薬だけを再照合できるよう、別剤や包装だけの根拠を混ぜない。
            period = [fact for fact in facts if fact["period"]]
            line["period_revision"] = payload_hash([rows[pos]["period"], period, line["decision"], line["reasons"]])
            # 開始日を手入力した薬でも、登録確認の後に同じ薬の残数や訪問の取消が変わったら再確認する。
            counts = [[fact["reference"], fact["reasons"]] for fact in facts if fact["kind"] == "residual"]
            line["manual_revision"] = payload_hash([line["basis"], counts] if counts else line["basis"])
            # 期間の保留と包装の可否は分ける。前回の包装は #1764 の結果のまま渡す。
            line["packing"] = rows[pos]["packing"]
        result["revision"] = payload_hash([result, carried["revision"]])
        if revision is not None and result["revision"] != revision:
            raise Conflict("version_conflict")
        return result
