"""処方引継ぎの照合材料を、前回版の行と今回の行を混同せずに集める。"""
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
import sqlite3

from homecare_store import Conflict
from mcs_util import payload_hash
import pharmacy_care_transitions as transitions
from pharmacy_change_impact import archived_prescriptions
import pharmacy_copy
import pharmacy_dosage
import pharmacy_expected as expected
import pharmacy_inquiries as inquiries
from pharmacy_instruction_fields import calendar_span
import pharmacy_instructions
from pharmacy_medication_changes import SLOTS, product
import pharmacy_medication_review as review
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_history as history
import pharmacy_residual_evidence as residual
from pharmacy_residuals import day_reasons
import pharmacy_sources as sources


READ_ERRORS = (sqlite3.DatabaseError, json.JSONDecodeError, RecursionError, RuntimeError)


def line_keys(rx):
    """#1748 と同じく、日数・日付・並びを識別子にしない。重複する行は対応を認めない。"""
    return [(*key, row.get("daily_quantity"), row.get("quantity_unit")) if key else None
            for key, row in zip(history.correction_keys(rx), rx["lines"], strict=True)]


def packing_references(db, current, matches):
    """行全体が中止などで除外されても、時点を特定できる指示の照合用に元行を保持する。"""
    refs = {m["position"]: m["source"] for m in matches if m["source"] and not m["reasons"]}
    timed = {"intervening_change", "stop", "hold", "replace", "switch", "resume", "superseded", "awaiting_resume",
             "pending", "previous_changed", "future", "ended", "relation_missing", "bridge_overlap"}
    withheld = {m["position"] for m in matches if not m["source"] and m["reasons"] and set(m["reasons"]) <= timed}
    if not withheld:
        return refs
    # #1748 が元行・複製履歴の検証後に時点ごとの理由をまとめる前の、一意な行対を同じ読取範囲で得る。
    copy = current.get("regular_copy", {})
    issued = current["issued_on"]
    result = review._issued_regular(db, current["patient_id"], issued, copy.get("on", issued),
                                    copy.get("through", issued), used=copy.get("used", ""), current=current)
    series = history._source(db, current)
    item = next((r for r in result["items"] if history._matches(r, series)), None)
    if not item:
        return refs
    verified = history.references(db, result, current)
    pairs = history._pairs([r["line"] for r in item["rows"]], pharmacy_copy.registered_lines(current))
    for match, (old, _) in zip(verified, pairs, strict=True):
        pos = match["position"]
        if pos in withheld and old and set(match["reasons"]) <= timed:
            row = item["rows"][old - 1]
            refs[pos] = {**_edition(row), "position": old, "stored_position": row["stored_position"]}
    return refs


def _after(day):
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat() if day and day < "9999-12-31" else None


def _edition(rx):
    return {key: rx[key] for key in ("prescription_id", "version")}


def _same_schedule(line, rule, targets):
    """同量と確認できる連日指示だけを通常の包装とみなす。複数薬の合計を各薬に割り振らない。"""
    if rule["status"] != "confirmed":
        return False
    value = rule["value"]
    slots = set(expected.line_timings(line))
    scope = set(rule.get("timings") or slots)
    days = value.get("calendar_days")
    if rule.get("starts_on") and rule.get("ends_on"):
        days = calendar_span(rule["starts_on"], rule["ends_on"])
    if (value["pattern"] != "daily" or not scope <= slots
            or value.get("start_basis") == "unknown" or value.get("per_day", len(scope)) != len(scope)
            or value.get("dose_days") not in (None, days)):
        return False
    dose = value.get("quantity")
    return not dose or len(targets) == 1 and pharmacy_dosage.quantity_matches(line, dose, len(slots), whole=scope == slots)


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
        self._schedules()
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

    def _schedules(self):
        """追加指示の対象を各版で解決し、連日・同量を確認できない区間だけ同包群を保留する。"""
        for rx in (self.previous, self.current):
            prior = rx is self.previous
            for number, rule in enumerate(rx.get("instructions", ()), 1):
                if rule["kind"] != "schedule" or rule["status"] in ("none", "not_applicable"):
                    continue
                targets = pharmacy_instructions.positions(rule["targets"], rx["lines"], rx["prep_groups"])
                for n in sorted(targets):
                    pos = self.links.get(n) if prior else n
                    line = rx["lines"][n - 1]
                    if not pos or _same_schedule(line, rule, targets):
                        continue
                    ref = {"number": number, "position": n, "scope": "previous" if prior else "current"}
                    if prior:
                        ref.update(_edition(rx))
                    reason = "schedule_changed" if rule["status"] == "confirmed" else "schedule_unconfirmed"
                    start, end = rule.get("starts_on"), rule.get("ends_on")
                    if rule["status"] == "confirmed":
                        # 追加指示自体の範囲を求める。薬品行全体の日数・終了日で指示を延長しない。
                        scoped = dict(line, days=None, ended_on=None, schedule_instructions=[dict(rule, timings=[])])
                        period, last = expected.course_bounds(scoped, rx["issued_on"])
                        start, end = period.get("start") or start, last.isoformat() if last else end
                    for timing in rule.get("timings") or [None]:
                        self.add([pos], "schedule", ref, [reason], timing=timing, start=start, end=end,
                                 packing=True, limited=True)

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
        self._runout(data["supply"])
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

    def _runout(self, supply):
        """残薬の補正は処方元の最初の薬切れに対するもの。補正日を個々の薬の開始日にしない。"""
        basis = (supply["forecast"] or {}).get("runout_basis")
        for item in supply["adjustments"]:
            if not item["active"] or item["kind"] != "runout":
                continue
            if not basis:
                self.history["residuals"] = "unknown"
                self.add(self.links.values(), "supply", {}, ["history_unchecked"])
                continue
            affected = [pos for old, pos in self.links.items() if self.ends[pos][2] == basis["date"] or (
                basis["prescription_id"] == self.previous["prescription_id"]
                and basis["position"] == self.previous["lines"][old - 1]["position"])]
            ref = {k: item[k] for k in ("adjustment_id", "version", "basis_prescription_id", "adjusted_on",
                                        "observation_id", "observation_version", "period_conflict")}
            ref.update(calculated=basis["date"], scope=supply["scope"])
            reasons = []
            if item["period_conflict"]:
                reasons.append("period_conflict")
            elif item["adjusted_on"] != basis["date"]:
                reasons.append("supply_review")
            self.add(affected, "supply", ref, reasons, period=bool(reasons))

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
        source_keys = {h["prescription_id"]: (sources.group_key(h["source_key"], h["institution"], h["department"]),
                                              h["prescription_kind"]) for h in headers}
        # 過去の定期を新しい定期と取り違えない。臨時・区分不明の重なりは発行順でなく服用期間で調べる。
        others = {h["prescription_id"] for h in headers if h["prescription_id"] not in (key, editing)
                  and (h["prescription_kind"] != "regular" or rx["issued_on"] <= h["issued_on"])
                  and (not self.through or h["issued_on"] <= self.through)}
        courses = review._active(db, self.patient, others | {key})
        if not history.readable_changes(courses):
            self.history["changes"] = "unknown"
            self.add(self.links.values(), "changes", {}, ["history_unchecked"], packing=True)
            return
        if "version" in current:
            courses[editing] = current
        else:
            current = review._include_draft(courses, source_keys, current)
        for ident in sorted(others):
            other = courses[ident]
            same_day = other["issued_on"] in (rx["issued_on"], current["issued_on"])
            if other["prescription_kind"] == "regular" and source_keys[ident][0] == source_keys[key][0]:
                self.add(self.links.values(), "prescription", _edition(other),
                         ["multiple_papers" if same_day else "newer_regular"], start=other["issued_on"], packing=True)
            else:
                for n, line in enumerate(other["lines"], 1):
                    if any(item.get("position") == n for item in other.get("medication_changes", ())):
                        continue  # The explicit course is evaluated with its own effective dates below.
                    scheduled = expected.scheduled_line(line, other.get("instructions"), position=n)
                    period, last = expected.course_bounds(scheduled, other["issued_on"])
                    start = period.get("start") or line.get("started_on") or other["issued_on"]
                    end = last.isoformat() if last else line.get("ended_on")
                    for slot in expected.line_timings(line) or [None]:
                        positions = self._overlap(line, slot)
                        self.add(positions, "prescription", {**_edition(other), "position": n},
                                 ["same_day" if same_day else "relation_missing"], timing=slot,
                                 start=start, end=end, packing=True, limited=True)
        events, editions = review._events(db, self.patient, courses)
        self._events(events, courses, current, editions, source_keys)

    def _overlap(self, line, slot):
        """An ambiguous product overlap is only a reason to hold, never a new link."""
        return {pos for old, pos in self.links.items() if product(line)
                and product(line) == product(self.previous["lines"][old - 1])
                and (not slot or slot in expected.line_timings(self.previous["lines"][old - 1]))}

    def _event_checks(self, events, decisions, overlaps, day, watched, previous, repeated):
        """この区間の時点別判定。直接指示と、別の行が有効な間だけの重複を区別する。"""
        checks = defaultdict(set)
        for i, event in enumerate(events):
            item = event["item"]
            issues = set(event["issues"])
            if item["confirmation"] != "confirmed":
                issues.add(item["confirmation"])
            if item["relation"] != "none":
                issues.add(item["relation"])
            role = item.get("role")
            if role in ("temporary", "bridge", "unknown") or (
                    role == "new" and event["prescription_id"] != self.previous["prescription_id"]):
                issues.add(role)
            if not issues:
                continue
            for slot in set(review._affected(event)) or SLOTS:
                if review._period(event, day, slot) != "active":
                    continue
                targets = {watched.get(review._key(event[side])) for side in ("before", "after")
                           if review._at_slot(event, side, slot)}
                if "missing_row" in issues:
                    targets.update(self.links.values())
                for pos in targets - {None}:
                    checks[i, slot, pos].update(issues)
                # 今回の別行が未確定なら、継続と入力されていても有効期間中の重複を確認する。
                if (item["confirmation"] != "confirmed" and slot in overlaps.effective[i]
                        and review._key(event["after"]) in watched):
                    for pos in self._overlap(event["after"]["line"], slot) - targets:
                        checks[i, slot, pos].update(("relation_missing", item["confirmation"]))

        for slot, rows in decisions.items():
            for key in watched.keys() & rows.keys():
                row = rows[key]
                for i, reason in {**row.blocked, **row.pending}.items():
                    item = events[i]["item"]
                    # 今回の継続が前回の服用中にまだ始まっていないこと自体は変更に数えない。
                    continuation = item.get("role") == "continue" and item["relation"] == "none"
                    outside = reason == "ended" or reason == "future" and day >= self.current["issued_on"]
                    if reason in ("superseded", "previous_changed", "awaiting_resume", "conflict", "pending") or (
                            continuation and outside):
                        checks[i, slot, watched[key]].add(reason)

        # #1748 は臨時を服用時点別、つなぎをその日のいずれかの時点に有効なら日単位で照合する。
        active = [(i, event) for i, event in enumerate(events) if overlaps.effective[i]]
        for pos, ref in previous.items():
            for slot in expected.line_timings(ref["line"]):
                row = decisions[slot].get(review._key(ref))
                reasons = {**row.blocked, **row.pending} if row else {}
                for i, event in active:
                    issue = review._copy_warning(ref, event, slot, overlaps, i, reasons.get(i))
                    if issue in ("relation_missing", "bridge_overlap"):
                        checks[i, slot, pos].add(issue)
                        if event["item"]["confirmation"] != "confirmed":
                            checks[i, slot, pos].add(event["item"]["confirmation"])
        # 臨時薬が終わっても、前回の行同士の未解決の重複まで解消したことにはならない。
        facts = {("medication_change", *key): reasons for key, reasons in checks.items()}
        explained = {(slot, pos) for (_, slot, pos), reasons in checks.items() if "relation_missing" in reasons}
        for row in review._review_rows(repeated, [], events, decisions, overlaps, day):
            pos = self.links.get(row["position"])
            for slot, reasons in row["checks"].items():
                if pos and "relation_missing" in reasons and (slot, pos) not in explained:
                    facts["prescription", row["position"], slot, pos] = {"relation_missing"}
        return facts

    def _events(self, events, courses, current, editions, source_keys):
        counts = Counter(product(line) for line in self.previous["lines"])
        repeated = [review._line(self.previous, n) for n, line in enumerate(self.previous["lines"], 1)
                    if product(line) and counts[product(line)] > 1]
        if not events and not repeated:
            return
        previous = {pos: review._line(self.previous, old) for old, pos in self.links.items()}
        watched = {review._key(ref): pos for pos, ref in previous.items()}
        watched.update({(current["prescription_id"], current["version"], pos): pos
                        for pos in range(1, len(current["lines"]) + 1)})
        changed = list(review._changed_references(courses, events, editions))
        boundary = min(self.starts.values()) or "0001-01-01"
        days = review._review_days(events, (self.previous, current), boundary, self.through or "9999-12-31")
        spans = defaultdict(list)
        for day, following in zip(days, days[1:] + [None], strict=True):
            resolved, decisions = review._resolve(events, day, SLOTS)
            review._hold_changed_references(changed, resolved, decisions)
            overlaps = review._overlap_rows(resolved, decisions, day, source_keys)
            checks = self._event_checks(resolved, decisions, overlaps, day, watched, previous, repeated)
            for key, reasons in checks.items():
                # 無関係な薬の境界で根拠を分割すると、照合内容が同じでも revision が変わってしまう。
                intervals = spans[key]
                start = day
                if intervals and intervals[-1][1:] == (day, reasons):
                    start = intervals.pop()[0]
                intervals.append((start, following, reasons))

        for (kind, i, slot, pos), intervals in sorted(spans.items()):
            if kind == "prescription":
                ref = {**_edition(self.previous), "position": i}
            else:
                event = events[i]
                ref = {**_edition(event), "number": event["number"],
                       "recorded_at": courses[event["prescription_id"]].get("updated_at")}
                if not ref["prescription_id"]:
                    ref.update(prescription_id=None, version=None)
            for start, following, reasons in intervals:
                end = (date.fromisoformat(following) - timedelta(days=1)).isoformat() if following else self.through
                limited = bool(reasons & {"relation_missing", "bridge_overlap"}) or (
                    reasons <= {"temporary", "bridge", "new", "add", "ended", "future"})
                if kind == "medication_change":
                    reasons = reasons | {"intervening_change"}
                self.add([pos], kind, ref, reasons, start=start, end=end, timing=slot, packing=True, limited=limited)
