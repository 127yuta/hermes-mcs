"""処方引継ぎの照合材料を、前回版の行と今回の行を混同せずに集める。"""
from collections import defaultdict
from datetime import date, timedelta
import json
import sqlite3

from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash
import pharmacy_care_transitions as transitions
from pharmacy_change_impact import archived_prescriptions
import pharmacy_copy
import pharmacy_expected as expected
import pharmacy_inquiries as inquiries
from pharmacy_instructions import course_line_keys
from pharmacy_medication_changes import SLOTS, _shape, product
import pharmacy_medication_review as review
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_evidence as residual
from pharmacy_residuals import day_reasons
import pharmacy_sources as sources


READ_ERRORS = (sqlite3.DatabaseError, json.JSONDecodeError, RecursionError, RuntimeError)


def line_keys(rx):
    """#1748 と同じく、日数・日付・並びを識別子にしない。重複する行は対応を認めない。"""
    lines = pharmacy_copy.registered_lines(rx)
    keys = course_line_keys([dict(row, days=None, started_on=None, ended_on=None, origin_position=None)
                             for row in lines])
    return [(*key, row.get("daily_quantity"), row.get("quantity_unit")) if len(key) == 1 else None
            for key, row in zip(keys, lines, strict=True)]


def _after(day):
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat() if day and day < "9999-12-31" else None


def _edition(rx):
    return {key: rx[key] for key in ("prescription_id", "version")}


class Evidence:
    """All public positions belong to the current draft. Source positions remain on their own references."""

    def __init__(self, previous, current, links, paper):
        self.previous = previous
        self.current = current
        self.links = links  # 前回表示順 → 今回表示順
        self.paper = paper
        self.previous_days = day_reasons(previous)
        self.current_days = day_reasons(dict(current, instructions=current.get("instructions", [])))
        self.patient = current["patient_id"]
        self.items = defaultdict(list)
        self.history = {}
        self.versions = []
        self.courses = defaultdict(list)
        for course in transitions._courses(previous):
            self.courses[course.position].append(course)
        self.ends = {}
        self.starts = {}
        for old, pos in links.items():
            stored = previous["lines"][old - 1]["position"]
            courses = self.courses[stored]
            self.starts[pos] = min(c.earliest for c in courses)
            ends = {c.end for c in courses if c.confirmed}
            next_day = _after(next(iter(ends))) if len(ends) == 1 and all(c.confirmed for c in courses) else None
            line = current["lines"][pos - 1]
            start = line.get("started_on") or next_day
            end = line.get("ended_on") or prescriptions.period_end(start, line.get("days"))
            self.ends[pos] = start, end, next_day
        known = [end for _, end, _ in self.ends.values()]
        self.through = max(known) if known and all(known) else None
        if self.through and self.through < min(self.starts.values()):
            self.through = None

    def add(self, positions, kind, reference, reasons, *, timing=None, start=None, end=None,
            packing=False, period=True, limited=False):
        """Reasons apply to a whole shared date, but a reservation can start halfway through a pack."""
        for pos in sorted(set(positions) - {None}):
            if timing and (slots := expected.line_timings(self.current["lines"][pos - 1])) and timing not in slots:
                continue
            if pos in self.ends:
                through = self.ends[pos][1]
                if (through and start and start > through) or (end and end < self.starts[pos]):
                    continue
            self.items[pos].append({"kind": kind, "reference": reference, "reasons": sorted(set(reasons)),
                                    "timing": timing, "starts_on": start, "ends_on": end,
                                    "packing": packing, "period": period, "packing_until": end if limited else None})

    def collect(self, db, ctx):
        self._mixtures()
        for name, read in (("corrections", self._corrections), ("changes", self._changes),
                           ("residuals", self._residuals), ("inquiries", self._inquiries),
                           ("transitions", self._transitions)):
            before = sum(map(len, self.items.values()))
            try:
                read(db, ctx)
            except READ_ERRORS:
                self.history[name] = "failed"
                self.add(self.links.values(), name, {}, ["history_unchecked"], packing=True)
            else:
                self.history.setdefault(name, "present" if sum(map(len, self.items.values())) > before else "none")

    def _mixtures(self):
        """A written ratio follows the ordered members, even after a change of group number."""
        for old, pos in self.links.items():
            before, now = self.previous["lines"][old - 1], self.current["lines"][pos - 1]
            if not before.get("mixing") and not now.get("mixing"):
                continue
            a, b = before.get("mix_no"), now.get("mix_no")
            members = [self.links.get(n) for n, line in enumerate(self.previous["lines"], 1) if line.get("mix_no") == a]
            current = [n for n, line in enumerate(self.current["lines"], 1) if line.get("mix_no") == b]
            if (not a or not b or members != current or
                    self.previous["mixes"][a - 1]["ratio_text"] != self.current["mixes"][b - 1]["ratio_text"]):
                self.add([pos], "mix", {"mix_no": a}, ["composition_changed"], period=False, packing=True)

    def _corrections(self, db, ctx):
        """Only a fresh confirmation can supersede a change made under a retained period confirmation."""
        rx = self.previous
        if not rx["period_confirmed_at"]:
            return
        archived = archived_prescriptions(db, rx)
        keys = line_keys(rx)
        for number in range(rx["version"] - 1, 0, -1):
            prior = archived.get(number)
            if not prior:
                self.history["corrections"] = "unknown"
                self.add(self.links.values(), "correction", {"prescription_id": rx["prescription_id"], "version": number},
                         ["history_unchecked"], packing=True)
                break
            if prior.get("period_confirmed_at") != rx["period_confirmed_at"]:
                break
            before = line_keys(prior)
            changed = [pos for old, pos in self.links.items() if not keys[old - 1] or keys[old - 1] not in before]
            self.add(changed, "correction", _edition(prior), ["corrected_course"], packing=True)

    def _residuals(self, db, ctx):
        rx = self.previous
        data = residual.read(db, self.patient, rx["prescription_id"])
        if data["patient_id"] != self.patient or _edition(data) != _edition(rx):
            raise Conflict("version_conflict")
        matched = self._adjustments(data.get("adjustment"))
        # 全体の revision には別の訪問の申告も入る。薬に結び付いた現物と使用版だけを採る。
        for item in data["counts"]:
            candidates = item["candidate_lines"]
            uses = [u for u in item["uses"] if not u["cancelled_at"]]
            positions = {self.links.get(n) for n in candidates}
            positions.update(self.links.get(u["line_no"]) for u in uses if u["scope"] == "selected"
                             and u["prescription_version"] == rx["version"])
            reasons = set(item["reasons"])
            pending = any((u["use_id"], u["version"]) not in matched for u in uses)
            if pending:
                reasons.add("allocation_review")
            retired = reasons & {"removed", "recounted", "visit_cancelled", "cleared"}
            hold = pending or not retired and item["remaining"] != 0
            ref = {"item_key": item["item_key"], "version": item["version"], "candidate_lines": candidates,
                   "source": _edition(rx),
                   "uses": [{"use_id": u["use_id"], "version": u["version"]} for u in uses]}
            if any(positions):
                self.versions.append(payload_hash(item))
            self.add(positions, "residual", ref, reasons | ({"residual_review"} if hold else set()), period=hold)

    def _adjustments(self, adjustment):
        """#1762 で照合した保存済みの使用版だけを採る。交付日数から服用日数を作らない。"""
        matched = set()
        if not adjustment:
            return matched
        rx = self.previous
        if adjustment["patient_id"] != self.patient or _edition(adjustment) != _edition(rx):
            raise Conflict("version_conflict")
        for row in adjustment["lines"]:
            line_no = row["line_no"]
            if line_no not in self.links:
                continue
            allocation, dispensed = row["residual_allocation"], row["dispensing"]
            guard = allocation["double_reduction_guard"]["status"]
            if guard == "none" and dispensed["status"] == "unrecorded":
                continue
            ref = {"line_no": line_no, "guard": guard, "read_source_id": dispensed["read_source_id"],
                   "version": dispensed["version"], "status": dispensed["status"]}
            hold = guard not in ("consistent", "none") or dispensed["status"] in ("stale", "not_dispensed")
            if guard == "none" and dispensed["dispensed_days"] != row["schedule"]["planned_days"]:
                hold = True
            if guard == "consistent" and not hold:
                matched.update((u["use_id"], u["use_version"]) for u in allocation["saved_uses"]
                               if u["active"] and not u["stale"] and u["prescription_id"] == rx["prescription_id"]
                               and u["prescription_version"] == rx["version"] and u["line_no"] == line_no)
            self.add([self.links[line_no]], "adjustment", ref, ["allocation_review"] if hold else [], period=hold)
        return matched

    def _inquiries(self, db, ctx):
        key, current = self.previous["prescription_id"], self.current.get("prescription_id")
        rows = inquiries._entries(db, "i.patient_id=? AND (i.prescription_id IN (?,?) "
                                  "OR i.reflected_prescription_id IN (?,?))",
                                  (self.patient, key, current, key, current), "i.inquiry_id", -1)
        for row in rows:
            if row["status"] in ("withdrawn", "rejected"):
                continue
            # 名称は保留候補を絞るためだけに使い、照会結果を転記する根拠にしない。
            target = row["target_drug"]
            rx = self.current if current and row["prescription_id"] == current else self.previous
            positions = [n if rx is self.current else self.links.get(n)
                         for n, line in enumerate(rx["lines"], 1) if line["drug_name"] == target]
            reflected = (row["status"] == "reflected" and row["reflected_prescription_id"] is not None
                         and row["reflected_prescription_id"] in (key, current)
                         and row["reflected_version"] == row["current_version"] and not row["content_changed"])
            ref = {"inquiry_id": row["inquiry_id"], "version": row["version"], "status": row["status"],
                   "answered": bool(row["answered_at"])}
            self.add(positions or self.links.values(), "inquiry", ref, [] if reflected else ["inquiry_pending"],
                     packing=not reflected and row["category"] != "residual", period=not reflected)

    def _transitions(self, db, ctx):
        rx = self.previous
        params = {"patient": self.patient, "prescription": rx["prescription_id"], "version": rx["version"],
                  "through": self.through or ""}
        if self.current.get("prescription_id") and "version" in self.current:
            params.update(current=self.current["prescription_id"], current_version=self.current["version"])
        data = transitions.read(db, params, ctx)
        self.versions.append(data["revision"])
        stored = {rx["lines"][n - 1]["position"]: pos for n, pos in self.links.items()}
        for item in data["items"]:
            hold = item["hold"]
            for n in item["positions"]:
                if n not in stored:
                    continue
                reasons = set(item["reasons"])
                if self.ends[stored[n]][1] and "proposed_end_unknown" in reasons:
                    reasons.remove("proposed_end_unknown")
                    if not reasons:
                        continue
                self.add([stored[n]], item["destination"], item["reference"], reasons, timing=item["timing"],
                         start=item["starts_on"], end=item["ends_on"], period=hold,
                         packing=hold and item["destination"] == "home-observations", limited=True)

    def _changes(self, db, ctx):
        """Resolve live amendments in effective order, including a not-yet-saved correction in place of its old edition."""
        rx, current = self.previous, self.current
        key, editing = rx["prescription_id"], current.get("prescription_id")
        headers = prescriptions.history_headers(db, self.patient)
        series = sources.key_of(db, rx)
        others = {h["prescription_id"] for h in headers if h["prescription_id"] not in (key, editing)
                  and rx["issued_on"] <= h["issued_on"] and (not self.through or h["issued_on"] <= self.through)}
        courses = review._active(db, self.patient, others | {key})
        current_id = editing or 0
        changes = current.get("medication_changes", courses.get(current_id, {}).get("medication_changes", []))
        courses[current_id] = dict(current, prescription_id=current_id, medication_changes=changes, voided_at=None,
                                   version=current.get("version") or (current.get("current_version") or 0) + 1)
        try:
            for course in courses.values():
                for change in course.get("medication_changes", ()):
                    if _shape(change, "medication_changes") != change:
                        raise InvalidFields(["medication_changes"])
        except (InvalidFields, TypeError):
            self.history["changes"] = "unknown"
            self.add(self.links.values(), "changes", {}, ["history_unchecked"], packing=True)
            return
        for ident in sorted(others):
            other = courses[ident]
            same_day = other["issued_on"] in (rx["issued_on"], current["issued_on"])
            if other["prescription_kind"] == "regular" and sources.key_of(db, other) == series:
                self.add(self.links.values(), "prescription", _edition(other),
                         ["multiple_papers" if same_day else "newer_regular"], start=other["issued_on"], packing=True)
            else:
                for n, line in enumerate(other["lines"], 1):
                    if any(item.get("position") == n for item in other.get("medication_changes", ())):
                        continue  # The explicit course is evaluated with its own effective dates below.
                    for slot in expected.line_timings(line) or [None]:
                        positions = self._overlap(line, slot)
                        self.add(positions, "prescription", {**_edition(other), "position": n},
                                 ["same_day" if same_day else "relation_missing"], timing=slot,
                                 start=line.get("started_on") or other["issued_on"], end=line.get("ended_on"),
                                 packing=True, limited=True)
        events = review._events(db, self.patient, courses)
        self._events(events, courses, courses[current_id])

    def _overlap(self, line, slot):
        """An ambiguous product overlap is only a reason to hold, never a new link."""
        return {pos for old, pos in self.links.items() if product(line)
                and product(line) == product(self.previous["lines"][old - 1])
                and (not slot or slot in expected.line_timings(self.previous["lines"][old - 1]))}

    def _events(self, events, courses, current):
        if not events:
            return
        previous = self.previous
        boundary = min(self.starts.values())
        days = review._review_days(events, (), boundary or "0001-01-01", self.through or "9999-12-31")
        # The same event can gain a conflict on a later boundary. Do not decide by the newest recording.
        conflicts = set()
        for day in days:
            for slot in SLOTS:
                conflicts.update((i, slot) for i, state in enumerate(review._states(events, day, slot)) if state == "conflict")
        for i, event in enumerate(events):
            item = event["item"]
            start, first = review._start(event)
            end = item.get("ends_on")
            if end and boundary and end < boundary or self.through and start > self.through:
                continue
            for slot in sorted(set(review._affected(event)) or set(SLOTS), key=SLOTS.index):
                changed = self._targets(event, slot, current)
                if not changed:
                    continue
                issues = set(event["issues"])
                if (i, slot) in conflicts:
                    issues.add("conflict")
                if item["confirmation"] != "confirmed":
                    issues.add(item["confirmation"])
                relation, role = item["relation"], item.get("role")
                if relation != "none":
                    issues.add(relation)
                if role in ("temporary", "bridge", "unknown") or role == "new" and event["prescription_id"] != previous["prescription_id"]:
                    issues.add(role)
                if not issues:
                    continue
                effective = _after(start) if start and SLOTS.index(slot) < first else start or None
                until = end
                if item.get("last_timing") and SLOTS.index(slot) > SLOTS.index(item["last_timing"]):
                    if end == "0001-01-01":
                        continue
                    until = (date.fromisoformat(end) - timedelta(days=1)).isoformat()
                if effective and until and effective > until:
                    continue
                ref = {**_edition(event), "number": event["number"],
                       "recorded_at": courses[event["prescription_id"]].get("updated_at")}
                if not ref["prescription_id"]:
                    ref.update(prescription_id=None, version=None)
                self.add(changed, "medication_change", ref, issues | {"intervening_change"},
                         start=effective, end=until, timing=slot, packing=True,
                         limited=relation in ("none", "add") and item["confirmation"] == "confirmed" and not event["issues"])

    def _targets(self, event, slot, current):
        positions = set()
        for side in ("before", "after"):
            ref = event[side]
            if not ref or not review._at_slot(event, side, slot):
                continue
            if _edition(ref) == _edition(self.previous):
                positions.add(self.links.get(ref["position"]))
            elif _edition(ref) == _edition(current):
                positions.add(ref["position"])
            else:
                positions.update(self._overlap(ref["line"], slot))
        if "missing_row" in event["issues"]:
            positions.update(self.links.values())
        return positions
