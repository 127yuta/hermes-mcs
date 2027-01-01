"""処方引継ぎの照合材料を、前回版の行と今回の行を混同せずに集める。"""
from collections import defaultdict
from datetime import date, timedelta
import json
import sqlite3

from homecare_store import Conflict
from mcs_util import payload_hash
import pharmacy_care_transitions as transitions
from pharmacy_change_impact import archived_prescriptions, audit_batch
import pharmacy_copy
import pharmacy_dispensing_sources as dispensing_sources
import pharmacy_expected as expected
import pharmacy_fill_basis as fill_basis
import pharmacy_instructions
from pharmacy_medication_changes import SLOTS, dose_changes
import pharmacy_medication_review as review
from pharmacy_paper_lifecycle import PAPER_SCHEDULE_UNTRANSCRIBED
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_history as history
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_evidence as residual
from pharmacy_residuals import continuation_day_reasons, day_reasons
from pharmacy_rx_products import product_key


READ_ERRORS = (sqlite3.DatabaseError, json.JSONDecodeError, RecursionError, RuntimeError)


def line_keys(rx, *, same_prescription=False):
    """原本の行番号は同じ処方の訂正前後にだけ使う。重複で一意に決まらない行は対応させない。"""
    return [(key, origin if same_prescription else None, row.get("daily_quantity"), row.get("quantity_unit"))
            if key else None
            for (key, origin), row in zip(history.correction_keys(rx), rx["lines"], strict=True)]


def packing_references(db, current, matches):
    """行全体が中止などで除外されても、時点を特定できる指示の照合用に元行を保持する。"""
    refs = {m["position"]: m["source"] for m in matches if m["source"] and not m["reasons"]}
    timed = {"intervening_change", "stop", "hold", "replace", "switch", "resume", "total", "superseded", "awaiting_resume",
             "pending", "conflict", "previous_changed", "future", "ended", "relation_missing", "bridge_overlap"}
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
    verified = history.references(db, result, current)["matches"]
    pairs = history._pairs([r["line"] for r in item["rows"]], pharmacy_copy.registered_lines(current))
    for match, (old, _) in zip(verified, pairs, strict=True):
        pos = match["position"]
        if pos in withheld and old and set(match["reasons"]) <= timed:
            row = item["rows"][old - 1]
            if history.conflicting_source(result, pos, row):
                continue
            refs[pos] = {**_edition(row), "position": old, "stored_position": row["stored_position"]}
    return refs


def _edition(rx):
    return {key: rx[key] for key in ("prescription_id", "version")}


def _dispensing(review, explained):
    """前回の保存行に結び付いた資料だけを比べる。手帳から服用日や残薬使用を作らない。"""
    basis = review["basis"]
    records = defaultdict(list)
    for record in basis["dispensing_records"]:
        if record["line_key"]:
            records[record["line_key"]].append(record)
    stale = defaultdict(list)
    for record in basis["stale_unmatched"]:
        stale[record["reviewed_position"]].append(record)
    lines = {line["line_key"]: line for line in review["lines"]}
    for target in basis["original_prescription"]["lines"]:
        number, key = target["ordinal"], target["line_key"]
        line, books, unmatched = lines[key], records[key], stale[target["position"]]
        if not books and not unmatched:
            continue
        reasons = []
        if line["delivery_conflict"]:
            reasons.append("delivery_conflict")
        if (unmatched or line["zero_delivery_check"] or line["not_dispensed"]
                or any(book["recheck_required"] or not book["source"] or not book["days"]
                       or number not in explained and book["days"] != target["days"] for book in books)):
            reasons.append("ambiguous_dispense_breakdown")
        # 監査・判定には資料の版と内容の照合値だけを渡す。別の行の照合結果は含めない。
        # 元の確定期間だけで求められる日付は、同じ日数の資料を重ねても変わらない。
        if reasons or number in explained:
            yield number, (payload_hash([books, unmatched, reasons]), reasons)


def period_evidence(db, rx, ctx, *, adopted=False):
    """前回に非交付だった製品の期間だけを保留する。元行の番号を調整後の行番号に使わない。"""
    data, confirmed, documents = _period_documents(db, rx, ctx, adopted=adopted)
    rows = db.execute("""
        SELECT a.adjustment_id,a.version,a.source_prescription_id,a.source_prescription_version,
               a.source_position,a.source_digest
        FROM pharmacy_zero_dispense_adjustments a JOIN pharmacy_prescriptions p
          ON p.prescription_id=a.source_prescription_id AND p.patient_id=a.patient_id
        WHERE a.patient_id=? AND a.prescription_id=? AND a.outcome='not_dispensed'
          AND a.cancelled_at IS NULL AND p.void_kind IS NOT 'wrong_patient'
        ORDER BY a.adjustment_id""", (rx["patient_id"], rx["prescription_id"])).fetchall()
    if not rows:
        return data, confirmed, documents
    limits = defaultdict(int)
    for row in rows:
        key = row["source_prescription_id"]
        limits[key] = max(limits[key], row["source_prescription_version"])
    versions = audit_batch(db, rx["patient_id"], limits)
    products = defaultdict(list)
    for row in rows:
        source = versions.get(row["source_prescription_id"], {}).get(row["source_prescription_version"])
        position = row["source_position"]
        line = source["lines"][position - 1] if source and 0 < position <= len(source["lines"]) else {}
        digest = dispensing_sources.line_digest({k: v for k, v in line.items() if k != "position"}) if line else None
        product = product_key(line.get("code_system"), line.get("drug_code")) if digest == row["source_digest"] else None
        products[product].append([row["adjustment_id"], row["version"]])
    for number, line in enumerate(rx["lines"], 1):
        product = product_key(line.get("code_system"), line.get("drug_code"))
        if None in products or product in products:
            revision, reasons = documents.get(number, (None, []))
            reason = "history_unchecked" if None in products else "residual_review"
            documents[number] = (payload_hash([revision, products.get(product), products.get(None)]), [*reasons, reason])
    return data, confirmed, documents


def _period_documents(db, rx, ctx, *, adopted=False):
    """採用元の処方と保存行だけで照合する。今回の診療科などを訂正し継続候補から外れても同じ資料を読む。"""
    patient = rx["patient_id"]
    compare = adopted or rx["period_confirmed_at"] is not None
    actor = getattr(ctx, "staff_id", None) if compare else None
    data = residual.read(db, patient, rx["prescription_id"], actor=actor, allowed=ctx.allowed)
    if data["patient_id"] != patient or _edition(data) != _edition(rx):
        raise Conflict("version_conflict")
    if not compare:
        return data, [], {}
    review = data.get("reconciliation")
    if not review or review.get("unavailable"):
        # 職員未指定や照合不能を「資料なし」と扱わない。資料の内容は返さない。
        positions = defaultdict(list)
        for doc in dispensing_sources._reviewed_for_prescription(db, patient, rx["prescription_id"]):
            for pair in doc["pairs"]:
                positions[pair["prescription_position"]].append([doc["read_source_id"], doc["version"], pair])
        return data, [], {n: (payload_hash(positions[line["position"]]), ["history_unchecked"])
                          for n, line in enumerate(rx["lines"], 1) if line["position"] in positions}
    basis = review["basis"]
    if basis["patient_id"] != patient or _edition(basis["original_prescription"]) != _edition(rx):
        raise Conflict("version_conflict")
    confirmed = list(residual.confirmed_breakdowns(rx, data)) if rx["period_confirmed_at"] else []
    return data, confirmed, dict(_dispensing(review, {number for number, _, _ in confirmed}))


class Evidence:
    """All public positions belong to the current draft. Source positions remain on their own references."""

    def __init__(self, previous, current, links, paper):
        self.previous = previous
        self.current = current
        self.links = links  # 前回表示順 → 今回表示順
        self.paper = paper
        self.previous_days = day_reasons(previous)
        self.current_days = continuation_day_reasons(current)
        self.patient = current["patient_id"]
        self.items = defaultdict(list)
        self.history = {}
        self.reconciliation = None
        self.versions = []
        self.courses, self.ends = history.course_windows(previous, current, links)
        self.starts = {pos: min(c.earliest for c in self.courses[previous["lines"][old - 1]["position"]])
                       for old, pos in links.items()}
        known = [window.end for window in self.ends.values()]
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
                through = self.ends[pos].end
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
            days = self.previous_days if prior else self.current_days
            for n, reason in enumerate(days, 1):
                if reason == PAPER_SCHEDULE_UNTRANSCRIBED:
                    ref = {"position": n, "scope": "previous" if prior else "current"}
                    if prior:
                        ref.update(_edition(rx))
                    self.add([self.links.get(n) if prior else n], "schedule", ref, [reason])
            for number, rule in enumerate(rx.get("instructions", ()), 1):
                if rule["kind"] != "schedule" or rule["status"] in ("none", "not_applicable"):
                    continue
                targets = pharmacy_instructions.positions(rule["targets"], rx["lines"], rx["prep_groups"])
                for n in sorted(targets):
                    pos = self.links.get(n) if prior else n
                    line = rx["lines"][n - 1]
                    if not pos or expected.same_daily_schedule(line, rule, targets, lines=rx["lines"],
                                                               instructions=rx["instructions"]):
                        continue
                    ref = {"number": number, "position": n, "scope": "previous" if prior else "current"}
                    if prior:
                        ref.update(_edition(rx))
                    reason = "schedule_changed" if rule["status"] == "confirmed" else "schedule_unconfirmed"
                    start, end, _ = expected.schedule_interval(line, rx["issued_on"], rule)
                    for timing in rule.get("timings") or [None]:
                        self.add([pos], "schedule", ref, [reason], timing=timing, start=start, end=end,
                                 packing=True, limited=True)

    def _corrections(self, db, ctx):
        """Only a fresh confirmation can supersede a change made under a retained period confirmation."""
        rx = self.previous
        if not rx["period_confirmed_at"]:
            return
        archived = archived_prescriptions(db, rx)
        keys = line_keys(rx, same_prescription=True)
        for number in range(rx["version"] - 1, 0, -1):
            prior = archived.get(number)
            if not prior:
                self.history["corrections"] = "unknown"
                self.add(self.links.values(), "correction", {"prescription_id": rx["prescription_id"], "version": number},
                         ["history_unchecked"], packing=True)
                break
            if prior.get("period_confirmed_at") != rx["period_confirmed_at"]:
                break
            before = line_keys(prior, same_prescription=True)
            changed = [pos for old, pos in self.links.items() if not keys[old - 1] or keys[old - 1] not in before]
            self.add(changed, "correction", _edition(prior), ["corrected_course"], packing=True)

    def _residuals(self, db, ctx, *, adopted=False):
        rx = self.previous
        if rx["patient_id"] != self.patient:
            raise Conflict("version_conflict")
        data, confirmed, documents = period_evidence(db, rx, ctx, adopted=adopted)
        review = data.get("reconciliation")
        if review and not review.get("unavailable"):
            self.reconciliation = review
        self._runout(data["supply"])
        matched = set()
        for number, use, record in confirmed:
            if number not in self.links:
                continue
            matched.add((use["use_id"], use["version"]))
            ref = {"line_no": number, "guard": "consistent", "read_source_id": record["read_source_id"],
                   "version": record["version"], "status": record["state"]}
            self.add([self.links[number]], "adjustment", ref, [], period=False)
        for number, (revision, reasons) in documents.items():
            self.add([self.links.get(number)], "dispensing", {"line_no": number, "revision": revision}, reasons)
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
            affected = [pos for old, pos in self.links.items() if self.ends[pos].following == basis["date"] or (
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

    def _inquiries(self, db, ctx):
        key, current = self.previous["prescription_id"], self.current.get("prescription_id")
        rows, retained, undecided = adjustments.continuation_review(db, self.previous, current, self.reconciliation)
        # 照会の反映と期間の確定だけでは、残薬を先に使うか期間を短くするかは決まらない。
        for number, decision in undecided.items():
            ref = {"inquiry_id": decision["inquiry_id"], "version": decision["inquiry_version"]}
            self.add([self.links.get(number)], "inquiry", ref, ["residual_review"])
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
                         and (row["reflected_version"] == row["current_version"] or row["inquiry_id"] in retained)
                         and not row["content_changed"])
            ref = {"inquiry_id": row["inquiry_id"], "version": row["version"], "status": row["status"],
                   "answered": bool(row["answered_at"])}
            self.add(positions or self.links.values(), "inquiry", ref, [] if reflected else ["inquiry_pending"],
                     packing=not reflected and row["category"] != "residual", period=not reflected)

    def _recorded_window(self, old, item, reasons):
        """未確定の服用期間は、重なりの照合に限って同じ薬の記録日までとする。"""
        rx = self.previous
        line = rx["lines"][old - 1]
        if (item["destination"] == "prescriptions" and item["reference"] == _edition(rx)
                and not item["starts_on"] and not item["ends_on"]
                and reasons in ({"previous_period_unknown"}, {"previous_period_unknown", "previous_start_unknown"})
                and not rx["period_confirmed_at"] and not rx.get("unreadable_targets")
                and line["line_kind"] == "regular" and not self.previous_days[old - 1]):
            courses = [c for c in self.courses[line["position"]] if c.timing == item["timing"]]
            if len(courses) == 1:
                course = courses[0]
                if (not course.pending and course.end and course.end == line.get("ended_on")
                        and course.start == line.get("started_on")
                        and (not course.start or prescriptions.period_end(course.start, line["days"]) == course.end)):
                    return course.start, course.end
        return item["starts_on"], item["ends_on"]

    def _transitions(self, db, ctx):
        rx = self.previous
        params = {"patient": self.patient, "prescription": rx["prescription_id"], "version": rx["version"],
                  "through": self.through or ""}
        if self.current.get("prescription_id"):
            # 訂正の下書きは、照合済みの保存版を current_version に持つ。
            params.update(current=self.current["prescription_id"],
                          current_version=self.current.get("version", self.current.get("current_version")))
        data = transitions.read(db, params, ctx)
        self.versions.append(data["revision"])
        stored = {rx["lines"][n - 1]["position"]: n for n in self.links}
        for item in data["items"]:
            hold = item["hold"]
            for n in item["positions"]:
                if n not in stored:
                    continue
                old = stored[n]
                pos = self.links[old]
                reasons = set(item["reasons"])
                if self.ends[pos].end and "proposed_end_unknown" in reasons:
                    reasons.remove("proposed_end_unknown")
                    if not reasons:
                        continue
                start, end = self._recorded_window(old, item, reasons)
                self.add([pos], item["destination"], item["reference"], reasons, timing=item["timing"],
                         start=start, end=end, period=hold,
                         packing=hold and item["destination"] == "home-observations", limited=True)

    def _changes(self, db, ctx):
        """Resolve live amendments in effective order, including a not-yet-saved correction in place of its old edition."""
        rx, current = self.previous, self.current
        key, editing = rx["prescription_id"], current.get("prescription_id")
        headers = prescriptions.history_headers(db, self.patient)
        source_keys = {h["prescription_id"]: (history.series_key(h["source_key"], h["institution"], h["department"]),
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
        previous = {pos: review._line(rx, old) for old, pos in self.links.items()}
        lines = {pos: ref["line"] for pos, ref in previous.items()}
        skipped, pairs = [], []
        for ident in sorted(others):
            other = courses[ident]
            same_day = other["issued_on"] in (rx["issued_on"], current["issued_on"])
            same_source = source_keys[ident][0] == source_keys[key][0]
            if other["prescription_kind"] == "regular" and same_source:
                self.add(self.links.values(), "prescription", _edition(other),
                         ["multiple_papers" if same_day else "newer_regular"], start=other["issued_on"], packing=True)
            elif same_day:
                for n, candidates in fill_basis.same_day_candidates(lines, other["lines"]):
                    peer = dict(review._line(other, n), reason="same_day")
                    pairs.extend((previous[pos], peer) for pos in candidates)
            elif same_source:
                # 旧行を指定した指示は処方元にかかわらず下の時点別照合で扱う。
                defined = {item.get("position") for item in dose_changes(other.get("medication_changes"))}
                skipped.extend(review._line(other, n) for n in range(1, len(other["lines"]) + 1) if n not in defined)
        pairs.extend(review._product_pairs(previous.values(), skipped))
        events, editions = review._events(db, self.patient, courses)
        # 前回の行が引き継いだ元の行への中止。今回の行で新規を確認した薬には及ぼさず、
        # 継続・再開を確認した薬には、その時点以後の指示だけを及ぼす。
        known = {**editions, **{(r["prescription_id"], r["version"]): r for r in courses.values()}}
        confirmed = history.continuations(current)

        def reached(pos, index):
            """指示が届く (今回の行 pos の時点, 前回の行の時点)。"""
            line = current["lines"][pos - 1]
            own = history.own_slots(line)
            followed, open_slots = history.split_changes(confirmed[pos], own) if pos in confirmed else ((), own)
            for ref, change, covered in followed:
                if ref:
                    source = (current if ref["prescription_id"] == current["prescription_id"]
                              else known.get((ref["prescription_id"], ref["version"])))
                    before = source["lines"][ref["position"] - 1] if source else None
                    since = history.since_continued(change, before, line)
                    open_slots |= {pair for pair in covered if history.stops_after(events, index, since, pair)}
            old = {new: old for old, new in self.links.items()}[pos]
            return history.carried_slots(open_slots, expected.line_timings(line),
                                         expected.line_timings(rx["lines"][old - 1]))

        stops = [(self.links[old], index, row, slot, at)
                 for old, index, row, old_slot, at in history.check_copied_rows(db, rx, events, known).stops
                 if old in self.links for slot, via in reached(self.links[old], index)
                 if old_slot in (None, via)]
        self._events(events, courses, current, editions, source_keys, previous, pairs, stops)

    def _event_checks(self, events, decisions, overlaps, day, watched, previous):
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
                # 非服用日と中止後は、確定した併用追加の照合先だけを残す。未確定・競合は保留する。
                inactive_add = (item["relation"] == "add" and event["timings"][slot]["state"] not in review._UNCERTAIN
                                and slot not in overlaps.effective[i])
                for pos in targets - {None}:
                    checks[i, slot, pos].update(() if inactive_add else issues)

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
        return {("medication_change", *key): reasons for key, reasons in checks.items()}

    def _events(self, events, courses, current, editions, source_keys, previous, pairs, stops):
        # 前回の定期同士は複製時の重なりも確認する。今回と別紙は実際の服用期間だけを比べる。
        bounded = {peer["prescription_id"]: {} for _, peer in pairs}
        bounded[current["prescription_id"]] = self.ends
        present = review._repeated(current)
        pairs.extend(review._product_pairs(previous.values(), review._repeated(self.previous)))
        pairs.extend(review._product_pairs(present, present))
        if not events and not pairs:
            return
        watched = {review._key(ref): pos for pos, ref in previous.items()}
        watched.update({(current["prescription_id"], current["version"], pos): pos
                        for pos in range(1, len(current["lines"]) + 1)})
        boundary = min(self.starts.values()) or "0001-01-01"
        # 期間未定の行で全体の終端が開いても、ほかの行は包装の最終日まで服用日を区別する。
        first = min([self.previous["issued_on"], *(day for day in self.starts.values() if day)])
        last = max((w.end for w in self.ends.values() if w.end), default=current["issued_on"])
        windows = review._review_intervals(courses, events, editions, source_keys, boundary,
                                          self.through or "9999-12-31", bounded, detail=(first, last))
        spans = defaultdict(list)
        for day, following, resolved, decisions, overlaps in windows:
            checks = self._event_checks(resolved, decisions, overlaps, day, watched, previous)
            for pos, i, row, current_slot, at in stops:
                for slot in (current_slot,) if current_slot else SLOTS:
                    if review._lineage_holds(events, decisions, day, slot, i, row, at):
                        checks.setdefault(("medication_change", i, slot, pos), set()).add("continuation_unknown")
            for row, slot, other in review._overlapping_lines(pairs, overlaps):
                pos = watched[review._key(row)]
                key = review._key(other)
                checks["prescription", key, slot, pos] = {other.get("reason", "relation_missing")}
                state = decisions[slot].get(key)
                for i in state.pending if state else ():
                    if slot in overlaps.effective[i] and events[i]["item"]["confirmation"] != "confirmed":
                        checks.setdefault(("medication_change", i, slot, pos), set()).update(
                            ("relation_missing", events[i]["item"]["confirmation"]))
            for key, reasons in checks.items():
                # 無関係な薬の境界で根拠を分割すると、照合内容が同じでも revision が変わってしまう。
                intervals = spans[key]
                if not reasons:
                    continue
                start = day
                if intervals and intervals[-1][1:] == (day, reasons):
                    start = intervals.pop()[0]
                intervals.append((start, following, reasons))

        for (kind, i, slot, pos), intervals in sorted(spans.items()):
            if kind == "prescription":
                ident, version, position = i
                ref = {"prescription_id": ident, "version": version, "position": position}
            else:
                event = events[i]
                ref = {**_edition(event), "number": event["number"],
                       "recorded_at": courses[event["prescription_id"]].get("updated_at")}
            if not ref["prescription_id"]:
                ref.update(prescription_id=None, version=None)
            if not intervals:
                # 初回の服用前に中止されても #1748 の途中指示は残る。包装を保留する区間はない。
                item = events[i]["item"]
                self.add([pos], kind, ref, ["intervening_change"], timing=slot,
                         start=item.get("starts_on"), end=item.get("ends_on"))
            for start, following, reasons in intervals:
                end = (date.fromisoformat(following) - timedelta(days=1)).isoformat() if following else self.through
                limited = kind == "prescription" or bool(reasons & {"relation_missing", "bridge_overlap"}) or (
                    reasons <= {"temporary", "bridge", "new", "add", "ended", "future"})
                if kind == "medication_change":
                    reasons = reasons | {"intervening_change"}
                self.add([pos], kind, ref, reasons, start=start, end=end, timing=slot, packing=True, limited=limited)
