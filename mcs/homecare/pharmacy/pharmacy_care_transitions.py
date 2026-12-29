"""入退院や滞在先の変更を、前回処方の版・薬の行・服用時点ごとに照合する。"""
from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date

import homecare_absences
import homecare_links
from homecare_records import calendar_date, record_id, require_same_version
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash
import pharmacy_directions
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
    first_dose: str | None
    dose_dates: tuple[str, ...]

    def covers(self, timing):
        if not timing or not self.slots:
            return True
        return timing == self.timing if self.timing else timing in self.slots


def _dosing_days(line, rules, start, end):
    """Keep the explicit dates used for both the first dose and the pack check."""
    if any(pharmacy_directions.spacing(line)) or any(r["value"].get("start_basis") == "unknown" for r in rules):
        return None, ()
    if all(r["value"]["pattern"] == "daily" for r in rules):
        return start, ()
    if len(rules) == 1 and rules[0]["value"]["pattern"] == "specific_dates" and (dates := rules[0]["value"].get("dates")):
        first = min(dates)
        if start <= first <= end:
            return first, tuple(dates)
    return None, ()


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
            end = end.isoformat() if end else None
            first, dates = _dosing_days(line, known, start, end) if confirmed and not pending else (None, ())
            yield _Course(line["position"], timing, slots, start, end, confirmed, pending, first, dates)


def _by_position(courses):
    grouped = defaultdict(list)
    for course in courses:
        grouped[course.position].append(course)
    return grouped


def _pack_conflict(courses, timing, seen):
    """A placed pack must agree with both the slot and any explicit dose days for that slot."""
    if not timing:
        return None
    course = next((c for c in courses if c.covers(timing)), None)
    if not course:
        return "timing_mismatch"
    if course.dose_dates and seen["result"] == "set" and seen["starts_on"]:
        start, end = seen["starts_on"], seen["ends_on"]
        days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        if sum(start <= day <= end for day in course.dose_dates) < days:
            return "schedule_mismatch"
    return None


@dataclass(frozen=True)
class _Target:
    """None leaves the previous lines unresolved. An empty set explicitly rules them out."""
    positions: frozenset[int] | None = None
    timing: str | None = None
    conflict: str | None = None
    current_position: int | None = None

    @property
    def previous_timing(self):
        # A new prescription's slot cannot identify a previous prescription's slot.
        return None if self.conflict == "timing_mismatch" or self.current_position is not None else self.timing

    def checks(self):
        reasons = ["target_unknown"] if self.positions is None else []
        if self.conflict:
            reasons.append(self.conflict)
        return reasons


class _Review:
    """Use the same inclusive window for every source. Unknown scope is never a medication match."""

    def __init__(self, rx, through, position, current):
        previous = list(_courses(rx))
        self.current = current
        self.editions = {rx["prescription_id"]: (rx["version"], _by_position(previous))}
        self.current_courses = _by_position(_courses(current)) if current else {}
        if current:
            self.editions[current["prescription_id"]] = current["version"], self.current_courses
        self.through = through
        selected = [c for c in previous if position is None or c.position == position]
        if not selected:
            raise ValueError("not_found")
        self.courses = [c for c in selected if not through or not c.start or c.start <= through]
        if not self.courses:
            raise ValueError("bad_request")
        self.earliest = min(c.start or "" for c in self.courses)
        self.items = []
        self.evidence_versions = {}
        self.start_candidates = []
        self.current_conflicts = set()

    def remember(self, row):
        """A second correction can change the evidence without changing an existing hold."""
        observation = None
        if seen := row.get("observation"):
            observation = (seen["observation_id"], seen["version"], seen["current_visit_version"],
                           seen["current"], seen["stale"])
        self.evidence_versions[row["root_id"]] = (row["version"], bool(row["stale"]),
                                                 bool(row.get("post_stale")), observation)

    def overlaps(self, start, end):
        """An unknown start or end cannot exclude a record from the review."""
        return not ((self.through and start and start > self.through) or (end and end < self.earliest))

    def matching(self, start, end, target):
        """Select the same courses before post lookup and when emitting a check."""
        if not self.overlaps(start, end):
            return
        timing = target.previous_timing
        for c in self.courses:
            if target.positions is not None and c.position not in target.positions:
                continue
            if c.start and end and end < c.start:
                continue
            if not c.covers(timing):
                continue
            yield c

    def add(self, destination, reference, reasons, *, start=None, end=None, latest=None, target=_Target(), hold=True,
            check_start=False):
        eligible = defaultdict(list)
        for c in self.matching(start, end or latest, target):
            held = hold(c) if callable(hold) else hold
            eligible[target.previous_timing or c.timing, held].append(c.position)
        # Count a current line once even when it affects several previous slots.
        if target.current_position is not None and any(held for _, held in eligible):
            if target.conflict:
                self.current_conflicts.add(target.current_position)
            elif check_start:
                self.start_candidates.append((target, start, reference))
        for (slot, held), matched in eligible.items():
            self.items.append({"scope": "unknown" if target.positions is None else "linked", "positions": matched,
                               "timing": slot, "starts_on": start, "ends_on": end, "hold": held,
                               "reasons": reasons, "destination": destination, "reference": reference})
        return bool(eligible)

    def targets(self, line=None, *, pack=None):
        """Resolve a direct line or a pack's links by edition, then check each linked line's own slots."""
        seen = line.get("observation") if line else pack
        fresh = seen and seen["current"] and not seen["stale"]
        timing = seen["timing"] if fresh and seen["timing"] != "unknown" else None
        direct = line is not None and line["prescription_id"] is not None
        if direct:
            # A changed header or inquiry does not change an exact prescription key.
            links = [line]
        else:
            # Even a retired observation can identify a different prescription.
            # A retired link cannot narrow the selected prescription to a particular line.
            links = seen["targets"] if seen else ()
        if not links:
            return [_Target(timing=timing if pack else None)]
        previous = defaultdict(set)
        targets = []
        unknown = False
        for link in links:
            key, position = link.get("prescription_id"), link.get("position")
            if not key:
                unknown = True
                continue
            if key not in self.editions:
                continue
            version, courses = self.editions[key]
            if (link.get("prescription_version") != version or position not in courses
                    or (not direct and (not seen["current"] or link.get("stale")))):
                unknown = True
                continue
            conflict = _pack_conflict(courses[position], timing, seen)
            if self.current and key == self.current["prescription_id"]:
                targets.append(_Target(timing=timing, conflict=conflict, current_position=position))
            else:
                previous[conflict].add(position)
        for conflict, positions in previous.items():
            targets.append(_Target(frozenset(positions), timing, conflict))
        if unknown:
            targets.append(_Target())
        return targets or [_Target(frozenset())]

    def current_reference(self, target):
        if target.current_position is None:
            return {}
        return {"prescription_id": self.current["prescription_id"], "prescription_version": self.current["version"],
                "position": target.current_position}

    def resolve_starts(self):
        """Wait for all discharge lines and standalone packs before returning any first dose."""
        for target, day, reference in self.start_candidates:
            if target.current_position in self.current_conflicts:
                continue
            starts = []
            for c in self.current_courses[target.current_position]:
                if not c.first_dose or c.first_dose <= day:
                    continue
                if (self.through and c.first_dose > self.through) or not c.covers(target.timing):
                    continue
                slot = c.timing or (target.timing if c.slots else None)
                starts.append({"starts_on": c.first_dose, "timings": [slot] if slot else list(c.slots)})
            if starts:
                reference["current_starts"] = starts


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
    elif plan and not data.get("readmitted_on"):
        yield "planned_only", plan, True
    else:
        # Readmission bounds an undated discharge even if an earlier plan is still on file.
        yield "discharge_date_unknown", None, True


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

    for target in review.targets(row):
        reference = ref | review.current_reference(target)
        yield target, reference, [*reasons, *target.checks()], row


def _transitions(review, db, patient, reader, home):
    absences = homecare_absences.for_patient(db, patient)
    # Hospital absences cannot overlap. Only a matching admission date can
    # supply the end of a readmission; a nearby discharge is not enough.
    stays = {r["started_on"]: r["ended_on"] for r in absences if r["kind"] == "hospital"}
    ends = {end for start, end in stays.items() if end and review.overlaps(start, end)}

    def include(header, lines):
        data = header["details"]
        readmitted = data.get("readmitted_on")
        if readmitted and review.overlaps(readmitted, stays.get(readmitted)):
            return True
        # A later actual discharge can identify the affected drugs even
        # when the discharge itself lies beyond the proposed end.
        if data.get("discharged_on") in ends:
            return True
        # A missing actual date can be no later than readmission. Do not
        # substitute that upper bound for the missing date in the result.
        for _, day, _ in _discharge_events(header):
            latest = day or readmitted
            if not review.overlaps(day, latest):
                continue
            if not lines or any(c for line in lines for target in review.targets(line)
                                for c in review.matching(day, latest, target)):
                return True
        return False

    groups = discharge.verified_transitions(db, patient, reader, home=home, include=include)
    boundaries = defaultdict(list)
    readmissions = []
    for header, lines in groups:
        # The post can disappear when a correction has already invalidated every child.
        review.remember(header)
        ref = {"transition_id": header["root_id"], "transition_version": header["version"]}
        readmitted = header["details"].get("readmitted_on")
        if readmitted:
            readmissions.append((readmitted, ref, header["stale"]))
        medicines = [item for line in lines if line["state"] != "excluded" or line["stale"] or header["stale"]
                     for item in _medicine(review, header, line)]
        if not lines:
            checks = ["target_unknown"]
            if header["stale"]:
                checks.append("evidence_changed")
            medicines = [(_Target(), {}, checks, header)]
        for reason, day, active in _discharge_events(header):
            if reason == "discharged" and day in ends:
                # A same-day readmission cannot inherit the earlier stay's targets.
                previous_stay = day == readmitted and stays.get(day) == day
                boundaries[day].append([] if previous_stay else [target for target, *_ in medicines])
                for row in lines:
                    review.remember(row)
            for target, line, checks, row in medicines:
                reasons = [reason, *checks] if active else [reason]
                reference = ref | line
                if reason == "discharged":
                    # Confirmation alone is not a new start instruction for the old course.
                    reasons.append("check_restart")
                confirmed = row["state"] == "confirmed" and not (header["stale"] or row["stale"])
                if review.add("discharge", reference, reasons, target=target,
                              start=day, end=day, latest=readmitted, hold=active,
                              check_start=reason == "discharged" and confirmed):
                    review.remember(row)
    for day, ref, stale in readmissions:
        _stay(review, boundaries, "readmitted", day, stays.get(day), ref, stale=stale)
    for row in absences:
        _stay(review, boundaries, row["kind"], row["started_on"], row["ended_on"],
              {"absence_id": row["absence_id"], "version": row["version"]})


def _stay(review, boundaries, kind, start, end, ref, *, stale=False):
    hospital = kind in ("hospital", "readmitted")
    reasons = ["visit_pause" if kind == "pause" else kind]
    if not end:
        reasons.append("open_end")
    elif end == start:
        reasons.append("same_day")
    if hospital:
        reasons.append("check_inpatient_use")
    if stale:
        reasons.append("evidence_changed")
    # Only a single, fully targeted actual discharge at this boundary can
    # narrow it. A plan, nearby date or visit never closes a hospital stay.
    same_day = boundaries.get(end, ())
    if hospital and len(same_day) == 1 and same_day[0] and all(t.positions is not None for t in same_day[0]):
        targets = defaultdict(set)
        for target in same_day[0]:
            if target.positions:
                targets[target.previous_timing].update(target.positions)
        scopes = [_Target(frozenset(positions), timing) for timing, positions in targets.items()]
    else:
        scopes = [_Target()]
        if kind == "readmitted":
            reasons.append("target_unknown")
    for target in scopes:
        review.add("discharge" if hospital else "home-observations", ref, reasons,
                   start=start, end=end, target=target, hold=hospital)


def _residencies(review, db, patient):
    for row in db.execute("SELECT residency_id,version,started_on,ended_on FROM patient_residencies "
                          "WHERE patient_id=? ORDER BY residency_id", (patient,)):
        ref = {"residency_id": row["residency_id"], "version": row["version"]}
        for field, reason in (("started_on", "residency_start"), ("ended_on", "residency_end")):
            if day := row[field]:
                review.add("home-observations", ref, [reason], start=day, end=day, hold=False)


def _packs(review, rows):
    for row in rows:
        start, end = row["starts_on"] or None, row["ends_on"] or None
        reasons = [{"set": "pack_set", "empty": "pack_empty", "unclear": "pack_unclear"}[row["result"]]]
        if row["stale"]:
            reasons.append("evidence_changed")
        if not row["witnessed"]:
            reasons.append("not_witnessed")
        if not start or row["timing"] == "unknown":
            reasons.append("pack_time_unknown")
        reference = {"observation_id": row["observation_id"], "version": row["version"],
                     "visit_version": row["current_visit_version"]}
        for target in review.targets(pack=row):
            # A matching new pack alone says nothing about remaining old packs.
            unresolved = row["stale"] or bool(target.conflict) or row["result"] == "unclear"
            if target.current_position is not None and not unresolved:
                continue

            def needs_check(course):
                # A set within the old course does not prove a remainder. Empty never proves use.
                return unresolved or (row["result"] == "set" and (
                    target.positions is None or not target.timing or not end or not course.end or end > course.end))

            review.add("home-observations", reference | review.current_reference(target),
                       [*reasons, *target.checks()], start=start, end=end, target=target, hold=needs_check)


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
            target = _Target(frozenset([course.position]), course.timing)
            if reasons:
                review.add("prescriptions", previous, reasons, target=target)
            for start, end in course.pending:
                review.add("prescriptions", previous, ["schedule_unconfirmed"], start=start, end=end,
                           target=target)
        home = observations.history(db, patient, include_old=True)
        _transitions(review, db, patient, ctx.care_events, home)
        _residencies(review, db, patient)
        _packs(review, (row for row in home if row["current"]))
        review.resolve_starts()
        revision = payload_hash([result, source, comparison, review.evidence_versions,
                                 homecare_links.history_heads(db, patient_id=patient)])
        if "revision" in params and params["revision"] != revision:
            raise Conflict("version_conflict")
        return {**result, "revision": revision}
