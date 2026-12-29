"""入退院や滞在先の変更を、前回処方の版・薬の行・服用時点ごとに照合する。"""
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import dataclass

import homecare_absences
import homecare_links
from homecare_records import calendar_date, record_id, require_same_version
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash
import pharmacy_directions
import pharmacy_discharge as discharge
import pharmacy_dosage
import pharmacy_expected as expected
import pharmacy_home_observations as observations
from pharmacy_instruction_fields import calendar_span
import pharmacy_instructions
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
    rules: tuple[dict, ...]

    @property
    def earliest(self):
        """An undated start leaves the review open even when a later instruction is confirmed."""
        return min([self.start or "", *(day or "" for day, _ in self.pending)])

    def matching_slots(self, timing):
        """An observation can narrow the prescription's slots, never supply a missing one."""
        slots = (self.timing,) if self.timing else self.slots
        return [slot for slot in slots if not timing or timing == slot]

    def may_cover(self, timing):
        """Keep evidence even when the prescription has no identifiable slot."""
        return not self.slots or bool(self.matching_slots(timing))

    def excludes_pack(self, timing, start, end):
        """Check the whole pack against the confirmed period, then each instruction's own dose days."""
        if self.confirmed and not self.pending and (start < self.start or end > self.end):
            return True
        slot = timing or self.timing
        only_dates = bool(self.rules) and not self.pending
        covered = 0
        for rule in self.rules:
            if (rule["value"]["pattern"] != "specific_dates"
                    or (rule.get("timings") and slot not in rule["timings"])):
                only_dates = False
                continue
            first = max(start, rule.get("starts_on", start))
            last = min(end, rule.get("ends_on", end))
            if first <= last:
                count = sum(first <= day <= last for day in rule["value"]["dates"])
                if count < calendar_span(first, last):
                    return True
                # Confirmed instructions on a slot cannot overlap.
                covered += count
        return only_dates and covered < calendar_span(start, end)


def _instruction_first_day(line, rule):
    """Check the days of one instruction before combining consecutive periods on this slot."""
    value = rule["value"]
    if value.get("start_basis") == "unknown":
        return None
    start, detail = expected._schedule_dates(line, rule)
    if not start or not detail:
        return None
    end = detail["end"].isoformat()
    span = calendar_span(start, end)
    calendar_days = value.get("calendar_days", span)
    if value["pattern"] == "daily":
        return start if calendar_days == span and value.get("dose_days", span) == span else None
    if value["pattern"] != "specific_dates" or not (dates := value.get("dates")):
        return None
    # The first or last specified dose can bound the known days without
    # occupying the first or last day of the full calendar period.
    entered_start = rule.get("starts_on") or line.get("started_on")
    entered_end = detail["derivation"] != "schedule_specific_dates"
    if span > calendar_days or (entered_start and entered_end and span != calendar_days):
        return None
    if value.get("dose_days", len(dates)) != len(dates) or not all(start <= day <= end for day in dates):
        return None
    return min(dates)


def _first_dose(line, slots, rules, start, *, lines):
    """Require a dosing day for this course before a discharge observation can narrow its slots."""
    if any(pharmacy_directions.spacing(line)):
        return None
    if not rules:
        # A taper or free-text continuation can change the days. Only a confirmed
        # schedule for this slot can resolve it, never the contents of the note.
        supplements = (line.get("direction") or {}).get("supplements", ())
        return None if any(item["kind"] in ("1", "5") for item in supplements) else start

    first_days = []
    for rule in rules:
        value = rule["value"]
        if len(rules) > 1 and value["pattern"] != "daily":
            return None
        day = _instruction_first_day(line, rule)
        if not day:
            return None
        first_days.append(day)
        # Count the original scope, not the one slot being examined or the pack's slot.
        scope = set(rule.get("timings") or slots)
        if not scope.issubset(slots) or value.get("per_day") not in (None, len(scope)):
            return None
        # A dose shared by several targets is not a dose for each of them.
        if "quantity" in value:
            if len(pharmacy_instructions.positions(rule["targets"], lines, ())) != 1:
                return None
            if not pharmacy_dosage.quantity_matches(line, value["quantity"], len(slots), whole=scope == set(slots)):
                return None
    return min(first_days)


def _courses(rx):
    """Resolve instructions on ordered rows, but expose the stored positions used by discharge and home records."""
    rp_counts = Counter(line.get("rp_no") for line in rx["lines"])
    for n, line in enumerate(rx["lines"], 1):
        slots = tuple(expected.line_timings(line))
        shared = rp_counts[line.get("rp_no")] > 1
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
            known = tuple(r for r in selected if r["status"] == "confirmed")
            if not slots and any(r.get("timings") for r in known):
                # The remaining timings cannot be identified. A single dated
                # exception is not the period of the entire medicine.
                period = {"mark": "unknown"}
            else:
                period = expected.line_period(dict(line, schedule_instructions=[dict(r, timings=[]) for r in known]),
                                              rx["issued_on"])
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
            first = None
            if confirmed and slots and not pending and pharmacy_directions.first_dose_matches(
                    line, len(slots), shared=shared, rules=known):
                first = _first_dose(line, slots, known, start, lines=rx["lines"])
            yield _Course(line["position"], timing, slots, start, end, confirmed, pending, first, known)


def _by_position(courses):
    grouped = defaultdict(list)
    for course in courses:
        grouped[course.position].append(course)
    return grouped


def _pack_conflict(courses, timing, seen):
    """Do not assign a pack with an unknown slot to the first matching course."""
    if not seen or not seen["current"] or seen["stale"]:
        return None
    possible = [c for c in courses if c.may_cover(timing)]
    if not possible:
        return "timing_mismatch"
    if seen["result"] == "set":
        start, end = seen["starts_on"], seen["ends_on"]
        if start and all(c.excludes_pack(timing, start, end) for c in possible):
            return "schedule_mismatch"
        if not timing or not start:
            return "pack_time_unknown"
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
        self.courses = [c for c in selected if not through or c.earliest <= through]
        if not self.courses:
            raise ValueError("bad_request")
        self.earliest = min(c.earliest for c in self.courses)
        self.items = []
        self.entry_versions = {}
        self.pack_ids = set()
        self.start_candidates = []
        self.current_conflicts = set()

    def remember(self, row):
        """Track independent sources even when another one has already invalidated the entry."""
        self.entry_versions[row["root_id"]] = (
            row["version"], bool(row["stale"]), bool(row.get("post_stale")), row["current_meeting_version"],
            row["current_inquiry_version"], row["inquiry_status"], row["inquiry_mismatch"])
        if seen := row.get("observation"):
            self.pack_ids.add(seen["observation_id"])

    def evidence_versions(self, home):
        """Use the existing newest-first history to follow corrections to a referenced pack, including cancellation."""
        latest, packs = {}, {}
        for seen in home:
            ident = seen["observation_id"]
            if seen["supersedes"]:
                latest[seen["supersedes"]] = latest.get(ident, ident)
            if ident in self.pack_ids:
                packs[ident] = (seen["version"], latest.get(ident), seen["current_visit_version"],
                                seen["current"], seen["stale"], tuple(t["stale"] for t in seen["targets"]))
        return self.entry_versions, packs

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
            if end and end < c.earliest:
                continue
            if not c.may_cover(timing):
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
                if not c.first_dose or c.first_dose <= day or (self.through and c.first_dose > self.through):
                    continue
                if slots := c.matching_slots(target.timing):
                    starts.append({"starts_on": c.first_dose, "timings": slots})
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
        # Cancelling a plan cannot rule out a discharge before a recorded readmission.
        if not data.get("readmitted_on"):
            return
    if actual:
        if plan and plan != actual:
            yield "plan_replaced", plan, False
        yield "discharged", actual, True
    elif plan and not data.get("readmitted_on"):
        yield "planned_only", plan, True
    else:
        # Readmission bounds an undated discharge even if an earlier plan is still on file.
        yield "discharge_date_unknown", None, True


def _medicine(review, header, row, targets):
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

    for target in targets:
        reference = ref | review.current_reference(target)
        yield target, reference, [*reasons, *target.checks()], row


def _transitions(review, db, patient, reader, home):
    absences = homecare_absences.for_patient(db, patient)
    # Hospital absences cannot overlap. Only a matching admission date can
    # supply the end of a readmission; a nearby discharge is not enough.
    stays = {r["started_on"]: r["ended_on"] for r in absences if r["kind"] == "hospital"}
    ends = {end for start, end in stays.items() if end and review.overlaps(start, end)}
    line_targets = {}

    def include(header, lines):
        data = header["details"]
        readmitted = data.get("readmitted_on")
        # A missing actual date can be no later than readmission. Do not
        # substitute that upper bound for the missing date in the result.
        windows = [(day, day or readmitted) for _, day, _ in _discharge_events(header)
                   if review.overlaps(day, day or readmitted)]
        boundary = data.get("discharged_on") in ends
        if boundary:
            # A later discharge still identifies drugs for an overlapping stay.
            windows.append((None, data["discharged_on"]))
        relevant = boundary or bool(readmitted and review.overlaps(readmitted, stays.get(readmitted)))
        if not windows:
            return relevant
        # Save local evidence before post verification and before hiding exclusions.
        # At a hospital boundary even an unrelated line can narrow the stay's scope.
        for line in lines:
            targets = review.targets(line)
            if any(c for start, end in windows for target in targets for c in review.matching(start, end, target)):
                review.remember(line)
                relevant = True
            elif not boundary:
                continue
            line_targets[line["root_id"]] = targets
        return relevant or not lines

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
        medicines = [item for line in lines if line["root_id"] in line_targets
                     and (line["state"] != "excluded" or line["stale"] or header["stale"])
                     for item in _medicine(review, header, line, line_targets[line["root_id"]])]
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
            for target, line, checks, row in medicines:
                reasons = [reason, *checks] if active else [reason]
                reference = ref | line
                if reason == "discharged":
                    # Confirmation alone is not a new start instruction for the old course.
                    reasons.append("check_restart")
                confirmed = row["state"] == "confirmed" and not (header["stale"] or row["stale"])
                review.add("discharge", reference, reasons, target=target,
                           start=day, end=day, latest=readmitted, hold=active,
                           check_start=reason == "discharged" and confirmed)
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
        reference = {"observation_id": row["observation_id"], "version": row["version"],
                     "visit_version": row["current_visit_version"]}
        for target in review.targets(pack=row):
            # A matching new pack alone says nothing about remaining old packs.
            unresolved = row["stale"] or bool(target.conflict) or row["result"] == "unclear"
            if target.current_position is not None and not unresolved:
                if any(review.matching(start, end, target)):
                    review.pack_ids.add(row["observation_id"])
                continue

            def needs_check(course):
                # A set within the old course does not prove a remainder. Empty never proves use.
                return unresolved or (row["result"] == "set" and (
                    target.positions is None or not target.timing or not end or not course.end or end > course.end))

            checks = target.checks()
            if (not start or row["timing"] == "unknown") and "pack_time_unknown" not in checks:
                checks.append("pack_time_unknown")
            if review.add("home-observations", reference | review.current_reference(target),
                          [*reasons, *checks], start=start, end=end, target=target, hold=needs_check):
                review.pack_ids.add(row["observation_id"])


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
        revision = payload_hash([result, source, comparison, review.evidence_versions(home),
                                 homecare_links.history_heads(db, patient_id=patient)])
        if "revision" in params and params["revision"] != revision:
            raise Conflict("version_conflict")
        return {**result, "revision": revision}
