"""処方の旧行と今回の行を適用順に照合する。原指示や服用量は生成・変更しない。"""
from __future__ import annotations

from collections import defaultdict
import json

from homecare_records import InvalidFields, calendar_date, record_id
from homecare_store import Conflict
from mcs_util import payload_hash, positive
from pharmacy_change_impact import archived_prescriptions
from pharmacy_change_reasons import medication_evidence
from pharmacy_expected import line_timings
from pharmacy_medication_changes import SLOTS, load_courses, product, source_editions
import pharmacy_sources as sources
import pharmacy_prescriptions as prescriptions

_LINE_FIELDS = ("drug_name", "code_system", "drug_code", "rp_no", "line_kind", "direction", "usage", "usage_read", "timings",
                "per_day", "interval_days", "dose", "dosage", "portion_codes", "daily_quantity", "quantity_unit",
                "total_quantity", "total_unit", "days", "times", "started_on", "ended_on", "unreadable_direction")
_UNCERTAIN = ("pending", "conflict", "unavailable")


def _line(rx, position):
    if not rx or not position or position > len(rx["lines"]):
        return None
    line = rx["lines"][position - 1]
    return {"prescription_id": rx["prescription_id"], "version": rx["version"], "position": position,
            "issued_on": rx["issued_on"], "line": {key: line[key] for key in _LINE_FIELDS if key in line}}


def _key(ref):
    return ref and (ref["prescription_id"], ref["version"], ref["position"])


def _active(db, patient, wanted):
    ids = {row[0] for row in db.execute(
        "SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? "
        "AND medication_changes IS NOT NULL AND voided_at IS NULL", (patient,))}
    return load_courses(db, patient, ids | wanted)


def _events(db, patient, courses):
    rows = [(rx, n, item) for rx in courses.values()
            for n, item in enumerate(rx.get("medication_changes", ()), 1)]
    refs = {(ref["prescription_id"], ref["version"]) for _, _, item in rows
            if "prescription_id" in (ref := item.get("previous", {}))}
    live = {**courses, **load_courses(db, patient, {key for key, _ in refs} - courses.keys())}
    editions = source_editions(db, live, refs)
    reasons = medication_evidence(db, patient, {i["reason_id"] for _, _, i in rows if "reason_id" in i})
    events = []
    for rx, number, item in rows:
        previous, key = item.get("previous"), rx["prescription_id"]
        before, issues = None, []
        if rx.get("voided_at") is not None:
            issues.append("voided")
        if previous:
            source = rx
            if "prescription_id" in previous:
                old, version = previous["prescription_id"], previous["version"]
                source = editions.get((old, version))
                if not source or live[old]["voided_at"] is not None or old != key and live[old]["version"] != version:
                    issues.append("previous_changed")
            before = _line(source, previous["position"])
            if not before:
                issues.append("missing_row")
        if "reason_id" in item and reasons.get(item["reason_id"], {}).get("version") != item["reason_version"]:
            issues.append("reason_unavailable")
        after = _line(rx, item.get("position"))
        slots = {side: sorted(line_timings(ref["line"]), key=SLOTS.index) if ref else []
                 for side, ref in (("before", before), ("after", after))}
        events.append({"prescription_id": key, "version": rx["version"], "number": number, "item": item,
                       "before": before, "after": after, "issues": issues, "slots": slots})
    return sorted(events, key=_start)


def _start(event):
    item = event["item"]
    return item.get("starts_on", ""), SLOTS.index(item["first_timing"]) if "first_timing" in item else -1


def _state(event, on, slot):
    item = event["item"]
    affected = item["timings"] or event["slots"]["before"] + event["slots"]["after"]
    if affected and slot not in affected:
        return "unaffected"
    if event["issues"]:
        return "unavailable"
    moment = on, SLOTS.index(slot)
    if _start(event) > moment:
        return "future"
    if item["confirmation"] != "confirmed":
        return item["confirmation"]
    end = item.get("ends_on")
    if end and moment > (end, SLOTS.index(item["last_timing"]) if "last_timing" in item else len(SLOTS)):
        return "awaiting_resume" if item["relation"] in ("hold", "replace") else "ended"
    return "active"


def _states(events, on, slot):
    """同一の元行・時点で競合する判断を記録順で選ばない。再開には新しい明示指示が必要。"""
    states = [_state(event, on, slot) for event in events]
    targets = defaultdict(list)
    for index, event in enumerate(events):
        if states[index] not in ("unaffected", "future", "ended"):
            targets[_key(event["before"] or event["after"])].append(index)
    for target, indices in targets.items():
        if not target:
            continue
        simultaneous = defaultdict(list)
        for index in indices:
            simultaneous[_start(events[index])].append(index)
        for group in simultaneous.values():
            if len(group) > 1:
                for index in group:
                    states[index] = "conflict"
        prior = None
        for index in indices:
            if states[index] in _UNCERTAIN:
                continue
            relation = events[index]["item"]["relation"]
            if prior is not None:
                if relation in ("resume", "stop", "hold"):
                    states[prior] = "superseded"
                elif events[prior]["item"]["relation"] in ("stop", "hold", "replace", "switch", "total"):
                    states[index] = "conflict"
                    states[prior] = "conflict"
                    continue
            if relation in ("stop", "hold", "replace", "resume", "switch", "total", "none"):
                prior = index
    return states


def _needs_continuation(event, on):
    """別処方の期限付き総量が終わっても、旧処方の継続が不明なら旧量に戻さない。"""
    item, before = event["item"], event["before"]
    if item["relation"] != "total" or not before or before["prescription_id"] == event["prescription_id"]:
        return False
    line = before["line"]
    return not (line.get("started_on") and line.get("ended_on") and line["started_on"] <= on <= line["ended_on"])


def _applies(event, state, on, slot, blocked):
    relation = event["item"]["relation"]
    if state in _UNCERTAIN or state == "awaiting_resume" or state == "ended" and _needs_continuation(event, on):
        return "review"
    old, new = event["slots"]["before"], event["slots"]["after"]
    if state in ("future", "unaffected") or state == "ended" and relation in ("add", "total"):
        # 再開の指示は、その開始前に旧指示が有効である根拠にはならない。
        selected = ["before"] if event["before"] and relation != "resume" and _key(event["before"]) not in blocked else []
    elif state != "active" or relation in ("stop", "hold"):
        selected = []
    else:
        selected = ["before", "after"] if relation == "add" else ["after"]
    for side in selected:
        line = event[side]["line"]
        if line.get("started_on") and line["started_on"] > on or line.get("ended_on") and line["ended_on"] < on:
            return "review"
    if any(not event["slots"][side] for side in selected):
        return "review"
    if "before" in selected and slot in old:
        return "both" if "after" in selected and slot in new else "before"
    return "after" if "after" in selected and slot in new else "none"


def _detail(db, patient, params, on):
    key, version = record_id(params.get("id")), record_id(params.get("version"))
    if set(params) - {"patient", "part", "id", "version", "on", "timing"}:
        raise ValueError("bad_request")
    slots = [params["timing"]] if "timing" in params else SLOTS
    if any(slot not in SLOTS for slot in slots):
        raise ValueError("bad_request")
    courses = _active(db, patient, {key})
    current = courses.get(key)
    if not current:
        raise ValueError("not_found")
    historical = version != current["version"]
    if historical:
        selected = archived_prescriptions(db, current, version).get(version)
        if not selected:
            raise Conflict("version_conflict")
        courses = {key: selected}
    else:
        selected = current
    events = _events(db, patient, courses)
    for slot in slots:
        states = _states(events, on, slot)
        blocked = {_key(event["before"]) for event, state in zip(events, states, strict=True)
                   if state in (*_UNCERTAIN, "awaiting_resume")
                   or state == "active" and event["item"]["relation"] not in ("add", "none")}
        for event, state in zip(events, states, strict=True):
            applies = _applies(event, state, on, slot, blocked)
            event.setdefault("timings", {})[slot] = {"state": state, "applies": applies}
    visible = [event for event in events if event["prescription_id"] == key
               or (event["item"].get("previous") or {}).get("prescription_id") == key]
    withdrawn = []
    for row in db.execute("""
        SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.update' AND entity_id=?
          AND CASE WHEN json_valid(after_json) THEN json_extract(after_json,'$.patient_id')=?
            AND json_extract(after_json,'$.prescription_id')=? AND json_extract(after_json,'$.version')<=?
            AND json_type(after_json,'$.medication_withdrawals')='array' END ORDER BY event_id""",
                          (key, patient, key, version)):
        saved = json.loads(row[0])
        withdrawn.extend(dict(item, version=saved["version"] - 1) for item in saved["medication_withdrawals"])
    return {"patient_id": patient, "prescription_id": key, "version": version, "current_version": current["version"],
            "historical": historical, "voided": selected.get("voided_at") is not None, "on": on,
            "lines": [_line(selected, i) for i in range(1, len(selected["lines"]) + 1)],
            "events": visible, "withdrawals": withdrawn}


def _window(on, through):
    if not calendar_date(on) or not calendar_date(through) or through < on:
        raise InvalidFields(["regular_copy.on"])
    return on, through


def _row_reason(ref, event, state, on, through):
    item, key = event["item"], _key(ref)
    previous = item.get("previous")
    original = _key(event["before"])
    current = _key(event["after"])
    same = current == key
    linked = original == key
    role, relation = item.get("role"), item["relation"]
    if previous and previous.get("prescription_id") == key[0] and previous["version"] != key[1] and not same:
        # Never relink by number after a correction. Only flag possible matches for human review.
        if not original or product(ref["line"]) == product(event["before"]["line"]):
            return "previous_changed"
    overlaps = item.get("ends_on", through) >= on and item.get("starts_on", "") <= through
    # A bridge ending in the evening can overlap a regular morning course. Flag the dates, never merge doses.
    if (not same and overlaps and event["after"] and product(ref["line"])
            and (role == "bridge" and (not previous or linked)
                 or not previous and (role in ("temporary", "unknown") or relation == "unknown"))
            and product(ref["line"]) == product(event["after"]["line"])):
        return "bridge_overlap" if role == "bridge" else "relation_missing"
    if state == "unaffected" or not (same or linked):
        return None
    if same and role in ("temporary", "bridge"):
        return role if item["confirmation"] == "confirmed" and state not in _UNCERTAIN else "pending"
    if state in _UNCERTAIN:
        return state
    if state == "future":
        return "future" if same or overlaps and through > on else None
    if state == "ended" and linked and _needs_continuation(event, on):
        return "continuation_unknown"
    if state in ("ended", "superseded"):
        return None
    if state == "awaiting_resume":
        return state
    if linked and role == "bridge":
        return "bridge_overlap"
    if linked and relation not in ("none", "add"):
        return relation
    return None


_EXCLUDED = {"temporary", "bridge", "ended_prn", "stop", "switch", "resume"}


def _candidate(rx, position, events, states, others, on, through):
    ref = _line(rx, position)
    line = ref["line"]
    slots = sorted(line_timings(line), key=SLOTS.index)
    checks, references = [], set()
    for slot in slots or ["unknown"]:
        issues = set()
        if not product(line):
            issues.add("product")
        if line.get("unreadable_direction") or not line.get("direction"):
            issues.add("direction")
        if line["line_kind"] == "prn":
            issues.add("ended_prn" if line.get("ended_on") and line["ended_on"] < on else "prn")
        elif not slots:
            issues.add("timing")
        for other in others:
            old = other["line"]
            if other["prescription_id"] == rx["prescription_id"]:
                if other["position"] == position or old["line_kind"] != line["line_kind"]:
                    continue
                if slots and line_timings(old) and slot not in line_timings(old):
                    continue
            if (product(line) and product(line) == product(old) and (not old.get("started_on") or old["started_on"] <= through)
                    and (not old.get("ended_on") or old["ended_on"] >= on)):
                issues.add("relation_missing")
        for event, phases in zip(events, states, strict=True):
            for phase in ([phases[slot]] if slots else set(phases.values())):
                issue = _row_reason(ref, event, phase, on, through)
                if issue:
                    issues.add(issue)
                    references.add((event["prescription_id"], event["version"], event["number"]))
        status = "review" if issues - _EXCLUDED else "excluded" if issues else "eligible"
        checks.append({"timing": slot, "status": status, "reasons": sorted(issues)})
    statuses = {check["status"] for check in checks}
    status = checks[0]["status"] if len(statuses) == 1 else "review"
    return {**ref, "status": status, "checks": checks, "references": [
        {"prescription_id": key, "version": version, "number": number} for key, version, number in sorted(references)]}


def _regular(db, patient, on, through, used=()):
    """元の Do は全行のまま。明示定期を選んだ場合だけ、候補と外した行を同じ版から返す。"""
    _window(on, through)
    choices = sources.previous_choices(db, patient, used=used, regular_on=on)

    def group(row):
        return sources.group_key(row["effective_source_id"], row["institution"], row["department"])

    anchors = {group(row): row for row in choices["previous"]}
    if not anchors:
        return {"patient_id": patient, "on": on, "through": through, "items": [], "omitted": choices.get("previous_omitted")}
    ids = {row["prescription_id"] for row in anchors.values()}
    later = defaultdict(list)
    for row in prescriptions.history_headers(db, patient):
        source = sources.group_key(row["source_key"], row["institution"], row["department"])
        if (source in anchors and row["prescription_kind"] != "regular"
                and anchors[source]["issued_on"] <= row["issued_on"] <= through):
            later[source].append(row["prescription_id"])
            ids.add(row["prescription_id"])
    courses = _active(db, patient, ids)
    events = _events(db, patient, courses)
    evidence = payload_hash(events)
    annotated = {_key(event["after"]) for event in events if event["item"].get("previous")
                 or event["item"].get("role") in ("temporary", "bridge", "unknown")}
    states = [{} for _ in events]
    for slot in SLOTS:
        for phases, phase in zip(states, _states(events, on, slot), strict=True):
            phases[slot] = phase
    items = []
    for source, header in anchors.items():
        key = header["prescription_id"]
        rx = courses[key]
        skipped = [{**_line(courses[other], i), "reason": "temporary_prescription"
                    if courses[other]["prescription_kind"] == "temporary" else "kind_unknown"}
                   for other in later[source] for i in range(1, len(courses[other]["lines"]) + 1)]
        others = [ref for ref in skipped if _key(ref) not in annotated]
        numbers = range(1, len(rx["lines"]) + 1)
        unpaired = [_line(rx, i) for i in numbers if (key, rx["version"], i) not in annotated]
        rows = [_candidate(rx, i, events, states, others if (key, rx["version"], i) in annotated else others + unpaired,
                           on, through) for i in numbers]
        positions = [row["position"] for row in rows if row["status"] == "eligible"]
        item = {**header, "source_key": source, "rows": rows, "positions": positions, "skipped": skipped,
                "skipped_count": len(skipped),
                "excluded_count": sum(row["status"] == "excluded" for row in rows),
                "review_count": sum(row["status"] == "review" for row in rows)}
        item["revision"] = payload_hash([on, through, item, evidence])
        items.append(item)
    return {"patient_id": patient, "on": on, "through": through, "items": items,
            "omitted": choices.get("previous_omitted")}


def check_regular_copy(db, patient, origin, values, expected_key, expected_version):
    """保存時にも候補を読み直す。除外行・判断待ち・別時点を自動複製の元にできない。"""
    request = values["regular_copy"]
    if (not isinstance(request, dict) or request.keys() != {"on", "through", "revision", "positions"}
            or not positive(expected_version) or not expected_key):
        raise InvalidFields(["regular_copy"])
    result = _regular(db, patient, request["on"], request["through"])
    match = next((item for item in result["items"] if item["prescription_id"] == origin["prescription_id"]), None)
    if not match or match["source_key"] != expected_key or match["revision"] != request["revision"]:
        raise Conflict("version_conflict")
    positions, lines = request["positions"], values["lines"]
    if (not isinstance(positions, list) or len(positions) != len(lines) or not match["positions"]
            or any(pos is not None and not positive(pos) for pos in positions)
            or sorted(pos for pos in positions if pos) != match["positions"]
            or "copy_row_ids" in values and values["copy_row_ids"] != positions):
        raise InvalidFields(["regular_copy.positions"])
    if origin.get("note") and (values.get("note") or "").strip() == origin["note"]:
        raise InvalidFields(["note"])
    for pos, line in zip(positions, lines, strict=True):
        if pos is None:
            continue
        old = origin["lines"][pos - 1]
        start = line.get("started_on") or values["issued_on"]
        if (not request["on"] <= start <= request["through"] or values["issued_on"] < origin["issued_on"]
                or product(old) != product(line) or set(old.get("timings") or ()) != set(line.get("timings") or ())
                or set(line_timings(old)) != set(line_timings(line))
                or old.get("comment") and (line.get("comment") or "").strip() == old["comment"]):
            raise InvalidFields(["regular_copy.positions"])


def check_copied_instructions(items):
    """Do の参照元から時限の指示や実績、加工・注射の承認を有効な値として転記しない。"""
    for index, item in enumerate(items, 1):
        value = item.get("value", {})
        if item["origin"]["kind"] == "prescription" and (
                value.get("applied_at") or value.get("confirmation", {}).get("confirmed_by")
                or item["status"] == "confirmed" and (
                    item.get("starts_on") or item.get("ends_on") or value.get("dates") or value.get("steps"))):
            raise InvalidFields([f"instructions.{index}.reconfirm"])


def read(db, patient, params):
    """Called from the scoped prescriptions read, in its existing snapshot."""
    on = params.get("on")
    if not calendar_date(on):
        raise ValueError("bad_request")
    if params["part"] == "medication-changes":
        return _detail(db, patient, params, on)
    used = params.get("used", "")
    if not isinstance(used, str) or set(params) - {"part", "patient", "on", "through", "used"}:
        raise ValueError("bad_request")
    ids = {record_id(token) for token in used.split(",")} if used else set()
    return _regular(db, patient, on, params.get("through", on), ids)
