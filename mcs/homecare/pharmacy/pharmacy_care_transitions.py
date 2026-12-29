"""入退院や滞在先の変更を、前回処方の版・薬の行・服用時点ごとに照合する。"""
from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass

import homecare_absences
import homecare_links
from homecare_records import calendar_date, record_id, require_same_version
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash
import pharmacy_discharge as discharge
import pharmacy_expected as expected
import pharmacy_home_observations as observations
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources


def _prescription(db, patient, key, version):
    row = db.execute("SELECT version,voided_at FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=?",
                     (patient, key)).fetchone()
    if row is None:
        raise ValueError("not_found")
    require_same_version(row, version)
    if row["voided_at"] is not None:
        raise Conflict("version_conflict")
    return prescriptions.prescription(db, key, for_review=True, positions=True)


@dataclass(frozen=True)
class _Course:
    position: int
    timing: str | None
    slots: tuple
    start: str | None
    end: str | None
    confirmed: bool
    pending: tuple


def _courses(rx):
    """Resolve instructions on ordered rows, but expose the stored positions used by discharge and home records."""
    for n, line in enumerate(rx["lines"], 1):
        slots = tuple(expected.line_timings(line))
        rules = expected.line_schedules(rx.get("instructions"), n, line.get("rp_no"))
        # A morning exception must not replace the evening's own dates. Inside
        # each slot only its applicable instructions cover the whole selection.
        split = slots and any(rule.get("timings") for rule in rules)
        for timing in slots if split else (None,):
            selected = [rule for rule in rules if not timing or not rule.get("timings") or timing in rule["timings"]]
            pending = tuple((r.get("starts_on"), r.get("ends_on")) for r in selected
                            if r["status"] not in ("none", "not_applicable", "confirmed"))
            # An unconfirmed exception is a separate check for its effective
            # interval. It does not erase the underlying course's boundaries.
            known = [dict(r, timings=[]) for r in selected if r["status"] == "confirmed"]
            if not slots and any(r.get("timings") and r["status"] == "confirmed" for r in selected):
                # The remaining timings cannot be identified. A single dated
                # exception is not the period of the entire medicine.
                period = {"mark": "unknown"}
            else:
                period = expected.line_period(dict(line, schedule_instructions=known), rx["issued_on"])
            start = period.get("start") if period["mark"] != "point" else None
            end = period.get("end") or period.get("recorded_end")
            if period.get("start_substituted"):
                start = None
                if period.get("derivation") != "entered_end":
                    end = None
            elif period.get("reason") in ("no_days", "spacing") and not known:
                start = line.get("started_on") or None
            confirmed = bool(period["mark"] == "period" and start and end and rx["period_confirmed_at"]
                             and line["line_kind"] == "regular"
                             and not rx.get("unreadable_targets"))
            yield _Course(line["position"], timing, slots, start, end.isoformat() if end else None, confirmed, pending)


class _Review:
    """Use the same inclusive window for every source. Unknown scope is never a medication match."""

    def __init__(self, rx, through, position, current):
        self.rx = rx
        self.current = current
        self.current_courses = list(_courses(current)) if current else []
        self.through = through
        self.positions = {line["position"] for line in rx["lines"]}
        self.courses = [c for c in _courses(rx) if position is None or c.position == position]
        if not self.courses:
            raise ValueError("not_found")
        if through and all(c.start and c.start > through for c in self.courses):
            raise ValueError("bad_request")
        self.items = []

    def add(self, destination, reference, reasons, *, start=None, end=None, positions=None, timing=None, hold=True):
        if self.through and start and start > self.through:
            return
        eligible = defaultdict(list)
        for c in self.courses:
            if positions is not None and c.position not in positions:
                continue
            if c.start and ((end and end < c.start) or (self.through and c.start > self.through)):
                continue
            if timing and ((c.timing and timing != c.timing) or (c.slots and timing not in c.slots)):
                continue
            held = hold(c) if callable(hold) else hold
            eligible[timing or c.timing, held].append(c.position)
        for (slot, held), matched in eligible.items():
            self.items.append({"scope": "unknown" if positions is None else "linked", "positions": matched,
                               "timing": slot, "starts_on": start, "ends_on": end, "hold": held,
                               "reasons": reasons, "destination": destination, "reference": reference})

    def targets(self, links):
        """None is unresolved. An empty set means explicitly linked elsewhere."""
        if not links:
            return None
        positions = set()
        for target in links:
            if not target.get("prescription_id"):
                return None
            if target["prescription_id"] != self.rx["prescription_id"]:
                continue
            if (target["prescription_version"] != self.rx["version"] or target.get("stale")
                    or target.get("position") not in self.positions):
                return None
            positions.add(target["position"])
        return positions


def _discharge_events(header):
    """Displaced dates are historical references only. A later actual date wins regardless of entry order."""
    data = header["details"]
    actual, cancelled = data.get("discharged_on"), data.get("cancelled_on")
    plan = data.get("planned_on") or header.get("discharge_planned_on")
    previous = data.get("previous_plan")
    if previous and previous != plan:
        yield "plan_replaced", previous, False
    if cancelled:
        yield "plan_cancelled", plan or cancelled, False
    elif actual:
        if plan and plan != actual:
            yield "plan_replaced", plan, False
        yield "discharged", actual, True
    elif plan:
        yield "planned_only", plan, True
    else:
        yield "discharge_date_unknown", None, True
    if data.get("readmitted_on"):
        yield "readmitted", data["readmitted_on"], True


def _medicine(review, header, row):
    stale = bool(header["stale"] or row["stale"])
    ref = {"root_id": row["root_id"], "version": row["version"]}
    reasons = []
    if stale:
        reasons.append("evidence_changed")
    if row["state"] != "confirmed" or stale:
        reasons.append("reconciliation_pending")
    data = row["details"]
    if data.get("difference"):
        reasons.append("instruction_difference")
    if data.get("remaining"):
        reasons.append("check_remaining")
    if not data.get("use_source") or data.get("used") in (None, "", "不明", "未確認", "確認できず"):
        reasons.append("use_unknown")

    # A corrected header/inquiry invalidates the clinical decision, not a still
    # exact prescription key. Never reuse a position on a different edition.
    seen = row.get("observation")
    timing = None
    if not row["prescription_id"]:
        positions = review.targets(seen["targets"]) if seen and seen["current"] and not seen["stale"] else None
    elif review.current and row["prescription_id"] == review.current["prescription_id"]:
        # The new course has its own position. Even matching codes cannot tell us
        # which previous drug it replaced or whether the old packs were used.
        positions = None
        ref.update(prescription_id=row["prescription_id"], prescription_version=row["prescription_version"],
                   position=row["position"])
        day = header["details"].get("discharged_on")
        if day and not stale and row["state"] == "confirmed":
            starts = [{"starts_on": c.start, "timings": [c.timing] if c.timing else list(c.slots)}
                      for c in review.current_courses if c.position == row["position"] and c.confirmed
                      and not c.pending and c.start > day and (not review.through or c.start <= review.through)]
            if starts:
                ref["current_starts"] = starts
    else:
        positions = review.targets([{k: row[k] for k in ("prescription_id", "prescription_version", "position")}])
    if positions and seen and seen["current"] and not seen["stale"] and seen["timing"] != "unknown":
        # A contrary observation cannot make an explicitly linked prescription
        # disappear when filtering by its usual dosing times.
        if row["prescription_id"] and any(c.position in positions and c.slots and seen["timing"] not in c.slots
                                           for c in review.courses):
            reasons.append("timing_mismatch")
        else:
            timing = seen["timing"]
    if positions is None:
        reasons.append("target_unknown")
    return positions, timing, ref, reasons


def _discharges(review, rows):
    children = defaultdict(list)
    for row in rows:
        children[row["transition_id"]].append(row)
    boundaries = defaultdict(list)
    for header in children[None]:
        root = header["root_id"]
        ref = {"transition_id": root, "transition_version": header["version"]}
        medicines = [_medicine(review, header, line) for line in children[root]
                     if line["state"] != "excluded" or line["stale"] or header["stale"]]
        if not children[root]:
            checks = ["target_unknown"]
            if header["stale"]:
                checks.append("evidence_changed")
            medicines = [(None, None, {}, checks)]
        for reason, day, active in _discharge_events(header):
            if reason == "readmitted":
                # A new stay has no medicine links of its own. In particular,
                # an exclusion at the prior discharge cannot clear it.
                review.add("discharge", ref, [reason, "check_inpatient_use", "target_unknown"], start=day)
                continue
            if reason == "discharged":
                boundaries[day].append(medicines)
            for positions, timing, line, checks in medicines:
                reasons = [reason, *checks] if active else [reason]
                reference = ref | line
                if reason == "discharged":
                    # Confirmation alone is not a new start instruction for the old course.
                    reasons.append("check_restart")
                else:
                    reference.pop("current_starts", None)
                review.add("discharge", reference, reasons, positions=positions, timing=timing,
                           start=day, end=day, hold=active)
    return boundaries


def _absences(review, rows, boundaries):
    for row in rows:
        start, end = row["started_on"], row["ended_on"]
        hospital = row["kind"] == "hospital"
        reasons = ["visit_pause" if row["kind"] == "pause" else row["kind"]]
        if not end:
            reasons.append("open_end")
        elif end == start:
            reasons.append("same_day")
        if hospital:
            reasons.append("check_inpatient_use")
        # Only a single, fully targeted actual discharge at this boundary can
        # narrow it. A plan, nearby date or visit never closes a hospital stay.
        same_day = boundaries.get(end, ())
        if hospital and len(same_day) == 1 and same_day[0] and all(p is not None for p, *_ in same_day[0]):
            targets = defaultdict(set)
            for positions, timing, *_ in same_day[0]:
                if positions:
                    targets[timing].update(positions)
        else:
            targets = {None: None}
        for timing, positions in targets.items():
            review.add("discharge" if hospital else "home-observations",
                       {"absence_id": row["absence_id"], "version": row["version"]},
                       reasons, start=start, end=end, positions=positions, timing=timing, hold=hospital)


def _residencies(review, db, patient):
    for row in db.execute("SELECT residency_id,version,started_on,ended_on FROM patient_residencies "
                          "WHERE patient_id=? ORDER BY residency_id", (patient,)):
        ref = {"residency_id": row["residency_id"], "version": row["version"]}
        for field, reason in (("started_on", "residency_start"), ("ended_on", "residency_end")):
            if day := row[field]:
                review.add("home-observations", ref, [reason], start=day, end=day, hold=False)


def _packs(review, rows):
    for row in rows:
        positions = review.targets(row["targets"])
        start, end = row["starts_on"] or None, row["ends_on"] or None
        timing = row["timing"] if row["timing"] != "unknown" else None
        reasons = [{"set": "pack_set", "empty": "pack_empty", "unclear": "pack_unclear"}[row["result"]]]
        if row["stale"]:
            reasons.append("evidence_changed")
        if not row["witnessed"]:
            reasons.append("not_witnessed")
        if not start or not timing:
            reasons.append("pack_time_unknown")
        if positions is None:
            reasons.append("target_unknown")

        def needs_check(course):
            # A set within the old course is evidence for reconciliation, not
            # proof that those packs remained beyond it. Empty never proves use.
            if row["stale"] or row["result"] == "unclear":
                return True
            return row["result"] == "set" and (positions is None or not timing or not end
                                               or not course.end or end > course.end)

        review.add("home-observations", {"observation_id": row["observation_id"], "version": row["version"],
                                         "visit_version": row["current_visit_version"]},
                   reasons, start=start, end=end, positions=positions, timing=timing, hold=needs_check)


def read(db, params, ctx):
    """Recheck the previous edition and proposed end in one snapshot. Never apply a period or consume stock."""
    if set(params) - {"part", "patient", "prescription", "version", "position", "through", "current",
                      "current_version", "revision", "actor", "scope"}:
        raise ValueError("bad_request")
    patient, key = record_id(params.get("patient")), record_id(params.get("prescription"))
    version = record_id(params.get("version"))
    position = record_id(params["position"]) if "position" in params else None
    through = params.get("through", "")
    if through != "" and not calendar_date(through):
        raise ValueError("bad_request")
    with nullcontext() if db.in_transaction else read_snapshot(db):
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        rx = _prescription(db, patient, key, version)
        source = sources.key_of(db, rx)
        current = None
        if "current" in params or "current_version" in params:
            ident, edition = record_id(params.get("current")), record_id(params.get("current_version"))
            if ident == key:
                raise ValueError("bad_request")
            current = _prescription(db, patient, ident, edition)
        review = _Review(rx, through or None, position, current)
        result = {"patient_id": patient, "prescription_id": key, "version": version,
                  "position": position, "through": review.through, "items": review.items}
        comparison = None
        if current:
            comparison = sources.key_of(db, current)
            result["current"] = {"prescription_id": current["prescription_id"], "version": current["version"]}
            if not source or not comparison or source != comparison:
                reason = "other_source" if source and comparison else "source_unknown"
                review.add("prescriptions", result["current"], [reason])
        previous = {"prescription_id": key, "version": version}
        for course in review.courses:
            reasons = []
            if not course.confirmed:
                reasons.append("previous_period_unknown")
                if not course.start:
                    reasons.append("previous_start_unknown")
                if not course.end:
                    reasons.append("previous_end_unknown")
            if not through:
                reasons.append("proposed_end_unknown")
            if reasons:
                review.add("prescriptions", previous, reasons, positions={course.position}, timing=course.timing)
            for start, end in course.pending:
                review.add("prescriptions", previous, ["schedule_unconfirmed"], start=start, end=end,
                           positions={course.position}, timing=course.timing)
        home = observations.history(db, patient)
        rows = discharge.verified_rows(db, patient, ctx.care_events, home=home)
        boundaries = _discharges(review, rows)
        _absences(review, homecare_absences.for_patient(db, patient), boundaries)
        _residencies(review, db, patient)
        _packs(review, home)
        revision = payload_hash([result, source, comparison, homecare_links.history_heads(db, patient_id=patient)])
        if "revision" in params and params["revision"] != revision:
            raise Conflict("version_conflict")
        return {**result, "revision": revision}
