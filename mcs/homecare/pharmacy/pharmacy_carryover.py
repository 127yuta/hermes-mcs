"""処方の引継ぎを、今回の行・服用時点・適用期間ごとに照合する。保存や残薬の充当は行わない。"""
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import date, timedelta

import homecare_links
from homecare_records import InvalidFields, record_id
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash, positive
from pharmacy_carryover_evidence import Evidence, READ_ERRORS, line_keys, packing_references
import pharmacy_directions
from pharmacy_expected import checked_line_timings, line_timings
from pharmacy_instructions import positions
from pharmacy_medication_changes import SLOTS
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources


def _checked_version(db, patient, key, version):
    row = db.execute("SELECT version,voided_at FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=?",
                     (patient, record_id(key))).fetchone()
    if not row:
        raise ValueError("not_found")
    if not positive(version) or row["version"] != version or row["voided_at"] is not None:
        raise Conflict("version_conflict")


def _bindings(db, current, references):
    """Use only the original #1748 edition and its unambiguous row pairs."""
    patient = record_id(current["patient_id"])
    if references["patient_id"] != patient:
        raise ValueError("not_found")
    key, version = current.get("prescription_id"), current.get("version", current.get("current_version"))
    if key is not None:
        _checked_version(db, patient, key, version)
    if (key, version) != (references["current"], references["current_version"]):
        raise Conflict("version_conflict")
    matches = references["matches"]
    if len(matches) != len(current["lines"]) or any(m["position"] != i for i, m in enumerate(matches, 1)):
        raise InvalidFields(["regular_references"])
    candidates = packing_references(db, current, matches)
    if not candidates:
        return None, {}
    editions = {(r["prescription_id"], r["version"]) for r in candidates.values()}
    if len(editions) != 1 or any(ident == key for ident, _ in editions):
        raise Conflict("version_conflict")
    ident, edition = editions.pop()
    _checked_version(db, patient, ident, edition)
    previous = prescriptions.prescription(db, ident, for_review=True, positions=True, include_instruction_state=True,
                                          include_empty_instructions=True)
    source = sources.key_of(db, previous)
    if (not source or source != sources.key_of(db, current) or previous["issued_on"] >= current["issued_on"]
            or previous["prescription_kind"] != "regular" or current["prescription_kind"] != "regular"
            or previous["instruction_state"] not in ("empty", "cleared", "present")
            or current.get("unreadable_targets") or current.get("instruction_state") in ("unreadable", "unavailable")):
        return previous, {}
    old_keys, new_keys = line_keys(previous), line_keys(current)
    counts = Counter(r["position"] for r in candidates.values())
    links = {}
    for pos, ref in candidates.items():
        old = ref["position"]
        if not positive(old) or old > len(old_keys) or previous["lines"][old - 1]["position"] != ref["stored_position"]:
            raise Conflict("version_conflict")
        if counts[old] == 1 and old_keys[old - 1] and old_keys[old - 1] == new_keys[pos - 1]:
            links[old] = pos
    return previous, links


def _at_timing(rx, members, timing):
    return {n for n in members if not (slots := line_timings(rx["lines"][n - 1])) or timing in slots}


def _scope(rx, pos, timing):
    """Resolve groups and additional instructions in their own edition, then restrict them to one timing."""
    line = rx["lines"][pos - 1]
    groups = [group for group in rx["prep_groups"] if pos in group["positions"]]
    members, methods, issues, orders = {pos}, set(), set(), []
    for group in groups:
        if group["timings"] and timing not in group["timings"]:
            continue
        members.update(_at_timing(rx, group["positions"], timing))
        if group["kind"] == "crush":
            issues.add("processing_review")
        else:
            methods.add(group["kind"])
        if group["note"]:
            issues.add("packing_note")
    if line.get("one_pack") and not any(g["kind"] == "one_pack" for g in groups):
        methods.add("one_pack")
    if line.get("pack_exclusion"):
        methods.add("excluded")
        if line.get("pack_exclusion_note"):
            issues.add("packing_note")
    if line.get("mixing"):
        if line.get("mix_no"):
            mix = [n for n, other in enumerate(rx["lines"], 1) if other.get("mix_no") == line["mix_no"]]
            members.update(_at_timing(rx, mix, timing))
            if rx["mixes"][line["mix_no"] - 1].get("note"):
                issues.add("packing_note")
        else:
            issues.add("mix_unknown")
    for number, item in enumerate(rx.get("instructions", ()), 1):
        if item["kind"] not in ("packing", "processing", "mixing") or (
                item.get("timings") and timing not in item["timings"]):
            continue
        targets = positions(item["targets"], rx["lines"], rx["prep_groups"])
        if pos in targets:
            orders.append((number, item, _at_timing(rx, targets, timing)))
    return members, methods, issues, orders


def _at(scope, day, *, current):
    members, methods, issues, orders = scope
    members, methods, issues = members.copy(), methods.copy(), issues.copy()
    active, outside, confirmed = [], set(), set()
    for number, item, targets in orders:
        start, end = item.get("starts_on"), item.get("ends_on")
        if (start or end) and not day:
            issues.add("limited_packing")
        elif (start and day < start) or (end and day > end):
            if not current and item["kind"] == "packing":
                outside.add(item.get("value", {}).get("method"))
            continue
        active.append(number)
        if item["kind"] != "packing":
            if item["status"] not in ("none", "not_applicable"):
                issues.add("processing_review")
        elif item["status"] == "confirmed":
            value = item["value"]
            methods.add(value["method"])
            confirmed.add(value["method"])
            if value.get("note") or value.get("exclusion_note"):
                issues.add("packing_note")
            if "crushed_separate" in (value.get("reason"), value.get("exclusion_reason")):
                issues.add("processing_review")
            if value["method"] == "one_pack":
                members.update(targets)
        elif item["status"] not in ("none", "not_applicable"):
            issues.add("packing_unconfirmed")
    # 保存時に同包群から付く one_pack 印だけでは、指示の期限を延長できない。
    if outside and (not methods or (methods & outside) - confirmed):
        issues.add("limited_packing")
    if len(methods) > 1:
        issues.add("packing_conflict")
    return members, methods, issues, active


def _intervals(start, end, boundaries):
    """Inclusive ranges; never enumerate all calendar days or move a dated instruction into the next month."""
    if not start or not end or end < start:
        yield start, end
        return
    for day in sorted(d for d in boundaries if start < d <= end):
        yield start, (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        start = day
    yield start, end


def _packing_at(rows, scopes, links, timing, day):
    """同じ時点で包と混合が重なる場合は、両方の構成をたどって影響範囲を決める。"""
    groups, details = {}, {}
    active = set()
    for pos in scopes:
        start, end = rows[pos]["window"]
        if not day or (not start or start <= day) and (not end or day <= end):
            active.add(pos)
    for pos, (before, now) in scopes.items():
        if pos not in active:
            continue
        row = rows[pos]
        prior, methods, reasons, old_instructions = _at(before, day, current=False)
        present, specified, issues, current_instructions = _at(now, day, current=True)
        members = {links.get(n) for n in prior} | present
        if not prior:
            reasons.add("no_source")
        if members - active:
            reasons.add("composition_changed")
        reasons.update(issues, row["base"])
        if not methods:
            reasons.add("packing_unspecified")
        origin = row["packing_origin"]
        if isinstance(origin, dict):
            origin = origin.get(timing)
        if row["original_prep"]:
            origin = origin or "original"
        if origin or specified or current_instructions:
            origin = origin or row["origin"]
            reasons.add("current_packing")
        if specified and methods and specified != methods:
            reasons.add("packing_conflict")
        for fact in row["evidence"]:
            if (fact["packing"] and fact["timing"] in (None, timing) and
                    (not day or not fact["starts_on"] or fact["starts_on"] <= day) and
                    (not day or not fact.get("packing_until") or fact["packing_until"] >= day)):
                reasons.update(fact["reasons"])
        linked = members & active
        for member in tuple(linked):
            linked.update(groups.get(member, ()))
        for member in linked:
            groups[member] = linked
        details[pos] = {"timing": timing, "source": row["packing_source"], "reasons": sorted(reasons),
                        "previous": sorted(methods),
                        "current": sorted(specified), "previous_instructions": old_instructions,
                        "current_instructions": current_instructions, "origin": origin}
    for pos, group in groups.items():
        blocked = any(details[other]["reasons"] for other in group)
        info = details[pos]
        info.update(members=[rows[n]["row_key"] for n in sorted(group)], eligible=not blocked)
        if blocked and not info["reasons"]:
            info["reasons"] = ["shared_packing"]
    return details


def _packing(rows, previous, current, links, timing):
    old_by_pos = {pos: old for old, pos in links.items()}
    scopes, boundaries = {}, set()
    for pos, row in rows.items():
        if timing not in (line_timings(current["lines"][pos - 1]) or ["unknown"]):
            continue
        old = old_by_pos.get(pos)
        before = _scope(previous, old, timing) if old else (set(), set(), set(), [])
        now = _scope(current, pos, timing)
        scopes[pos] = before, now
        limits = [(item.get("starts_on"), item.get("ends_on")) for _, item, _ in before[3] + now[3]]
        limits.append(row["window"])
        limits.extend((f["starts_on"], f.get("packing_until")) for f in row["evidence"]
                      if f["packing"] and f["timing"] in (None, timing))
        for start, end in limits:
            if start:
                boundaries.add(start)
            if following := prescriptions.period_end(end, 2):
                boundaries.add(following)
    # A boundary on a different group must not split an independent result.
    cache = {}
    for pos in scopes:
        row = rows[pos]
        for first, last in _intervals(*row["window"], boundaries):
            day = first if first and last and first <= last else None
            if day not in cache:
                cache[day] = _packing_at(rows, scopes, links, timing, day)
            packing = cache[day][pos]
            prior = row["packing"][-1] if row["packing"] else None
            if prior and all(prior[k] == v for k, v in packing.items()):
                prior["ends_on"] = last
            else:
                row["packing"].append(dict(packing, starts_on=first, ends_on=last))


def _paper_lines(rx):
    origin = rx.get("paper_origin")
    if not origin:
        return [None] * len(rx["lines"])
    try:
        return paper._paper_targets(origin, rx["lines"])
    except InvalidFields:
        return [None] * len(rx["lines"])


def _fill_review(rx, target):
    origin = rx.get("paper_origin") or {}
    return bool(origin and (not target or origin.get("split") or origin.get("refill_count") or origin.get("note_divided")
                            or target.get("split_current") or target.get("split_total")
                            or rx.get("paper_origin_basis", origin.get("basis")) == "corrected"))


def _period(current, pos, old, evidence, facts, reasons, origin):
    line = current["lines"][pos - 1]
    period = set()
    start, end, next_day = line.get("started_on"), line.get("ended_on"), None
    prior = []
    if old:
        previous = evidence.previous
        window = evidence.ends[pos]
        start, end, next_day = window.start, window.end, window.following
        before = previous["lines"][old - 1]
        for c in evidence.courses[before["position"]]:
            prior.append({"timing": c.timing, "starts_on": c.start, "ends_on": c.end, "confirmed": c.confirmed})
            if (not c.confirmed or not c.first_dose or c.pending or not before.get("days")
                    or prescriptions.period_end(c.start, before["days"]) != c.end):
                period.add("previous_period_unknown")
        if not next_day or not start or not end or end < start:
            period.add("period_unknown")
        if start and (start < current["issued_on"] or next_day and start != next_day):
            period.add("period_conflict")
        if (evidence.previous_days[old - 1] or evidence.current_days[pos - 1] or not pharmacy_directions.first_dose_matches(
                line, len(line_timings(line)), shared=current["rp_numbers"].count(line.get("rp_no")) > 1, rules=())):
            period.add("not_daily")
        if not line.get("days") or prescriptions.period_end(start, line.get("days")) != end:
            period.add("period_unknown")
    period.update(reasons)
    for fact in facts:
        if fact["period"]:
            period.update(fact["reasons"])
    if line.get("started_on") or line.get("ended_on") or any(
            i["kind"] == "schedule" and pos in positions(i["targets"], current["lines"], current["prep_groups"])
            for i in current.get("instructions", ())):
        origin = origin or _origin(current)
    if origin:
        period.add("current_period")
    return (start, end), {"origin": origin, "previous": prior, "next_start": next_day, "reasons": period,
                          "current": {k: line.get(k) for k in ("started_on", "ended_on")}}


def _origin(current):
    copied = (current.get("copy_origin") or {}).get("kind")
    return copied or ("original" if current.get("read_source_kind") or current.get("paper_origin") else "manual")


def _quantity(line, target, reasons, origin):
    quantity = {field: line.get(field) for field in ("days", "times", "daily_quantity", "quantity_unit",
                                                     "total_quantity", "total_unit")}
    quantity_reasons = {"current_only"}
    if "fill_review" in reasons:
        quantity_reasons.add("fill_review")
    if target and any(target.get(k) and target[k] != line.get(k) for k in ("days", "times")):
        quantity_reasons.add("original_mismatch")
    return {"eligible": False, "origin": origin, "current": quantity,
            "original": {k: target.get(k) for k in ("origin_position", "days", "times", "amount", "unit")}
            if target else None, "reasons": sorted(quantity_reasons)}


def _row(current, pos, key, match, protected, target, old, evidence, history):
    line = current["lines"][pos - 1]
    previous = evidence.previous if old else None
    source = match["source"] if old else None
    reasons = set(match["reasons"])
    if history in ("unknown", "failed") or "unreadable" in reasons:
        reasons.add("history_unchecked")
    if not source and not reasons:
        reasons.add("no_unique_match")
    if _fill_review(current, target) or old and _fill_review(previous, evidence.paper[old - 1]):
        reasons.add("fill_review")
    # 薬品行自体の矛盾は、追加指示のない時点にも及ぶ。剤の構成は版ごとに確認する。
    if old and (checked_line_timings(line, current["lines"]) is None
                or checked_line_timings(previous["lines"][old - 1], previous["lines"]) is None):
        reasons.add("dosage")
    origin = _origin(current)
    original_prep = bool(target and target.get("prep") or (current.get("paper_origin") or {}).get("note_prep")
                         or any(s["kind"] == "2" for s in (line.get("direction") or {}).get("supplements", ())))
    facts = evidence.items[pos] if evidence else []
    window, period = _period(current, pos, old, evidence, facts, reasons, protected.get("period"))
    packing_source = source
    if old and not source:
        # 行全体の source と日付は保留したまま。除外理由を時点付きの原指示ですべて説明できる場合だけ分ける。
        timed = {reason for fact in facts if fact["kind"] in ("medication_change", "prescription") and fact["timing"]
                 for reason in fact["reasons"]}
        if set(match["reasons"]) <= timed:
            reasons.difference_update(match["reasons"])
            packing_source = {"prescription_id": previous["prescription_id"], "version": previous["version"],
                              "position": old, "stored_position": previous["lines"][old - 1]["position"]}
    return {"row_key": key, "position": pos, "source": source, "base": reasons, "window": window,
            "packing_source": packing_source,
            "origin": origin, "packing_origin": protected.get("packing"), "original_prep": original_prep,
            "packing": [], "evidence": facts, "period": period,
            "quantity": _quantity(line, target, reasons, protected.get("quantity", origin))}


def _shared_dates(rows, current):
    groups = defaultdict(list)
    for pos, row in rows.items():
        groups[current["lines"][pos - 1].get("rp_no") or -pos].append(row)
    for group in groups.values():
        dates = {r["period"]["next_start"] for r in group}
        held = any(r["period"]["reasons"] for r in group) or len(dates) != 1
        for row in group:
            period = row["period"]
            if held and len(group) > 1:
                period["reasons"].add("shared_period")
            period.update(eligible=not held, reasons=sorted(period["reasons"]), members=[r["row_key"] for r in group])
            if held:
                period["next_start"] = None


def _protected(fields):
    origins = ("original", "manual", "cleared", "previous_do", "history")
    if not isinstance(fields, dict) or fields.keys() - {"packing", "period", "quantity"}:
        return False
    for key, value in fields.items():
        if key == "packing" and isinstance(value, dict):
            if not value or value.keys() - set(SLOTS) or any(v not in origins for v in value.values()):
                return False
        elif value not in origins:
            return False
    return True


def read(db, current, references, ctx, *, row_keys, protected=None, revision=None):
    """Read a validated draft/live edition and its server-computed regular_references in the same snapshot."""
    protected = {} if protected is None else protected
    if (not isinstance(row_keys, (list, tuple)) or len(row_keys) != len(current["lines"])
            or not all(positive(k) or isinstance(k, str) and k.strip() for k in row_keys)
            or len(set(row_keys)) != len(row_keys) or not isinstance(protected, dict) or protected.keys() - set(row_keys)
            or not all(_protected(fields) for fields in protected.values())):
        raise InvalidFields(["row_keys"])
    with nullcontext() if db.in_transaction else read_snapshot(db):
        patient = record_id(current["patient_id"])
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        try:
            previous, links = _bindings(db, current, references)
        except READ_ERRORS:
            previous, links, history = None, {}, "failed"
        else:
            history = "present" if links else "unknown" if previous or any(
                u["reason"] == "unreadable" for u in references["unresolved"]) else "none"
        evidence = None
        if links:
            evidence = Evidence(previous, current, links, _paper_lines(previous))
            evidence.collect(db, ctx)
        reverse = {pos: old for old, pos in links.items()}
        rows = {pos: _row(current, pos, key, match, protected.get(key, {}), target, reverse.get(pos), evidence, history)
                for pos, (key, match, target) in enumerate(zip(row_keys, references["matches"], _paper_lines(current),
                                                             strict=True), 1)}
        _shared_dates(rows, current)
        for timing in (*SLOTS, "unknown"):
            _packing(rows, previous, current, links, timing)
        for row in rows.values():
            for field in ("window", "base", "origin", "packing_origin", "packing_source", "original_prep"):
                del row[field]
        result = {"patient_id": patient, "current": references["current"], "current_version": references["current_version"],
                  "rows": list(rows.values()), "unresolved": references["unresolved"],
                  "history": {"source": history, **(evidence.history if evidence else {})},
                  "approval": False, "actual": False}
        inputs = [current.get(k) for k in (*prescriptions.FIELDS, "instructions", "medication_changes", "paper_origin",
                                           "copy_origin", "copied_from", "read_source_kind")]
        result["revision"] = payload_hash([result, inputs, evidence.versions if evidence else []])
        if revision is not None and result["revision"] != revision:
            raise Conflict("version_conflict")
        return result
