"""前回から採用した調剤方法と服用期間だけを、確認した版・対象・根拠に結び付ける。"""
from copy import deepcopy
import re

from homecare_records import InvalidFields, calendar_date, require_same_version
from homecare_store import Conflict
from mcs_util import canonical, payload_hash, positive, search_fold
from pharmacy_dispensing import content_digest
from pharmacy_instruction_fields import FieldValueError, clean_targets
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
import pharmacy_read_sources as reads
import pharmacy_rp as rp
import pharmacy_sources as sources
from pharmacy_supply import KINDS as ADJUSTMENT_KINDS


# Every set must have been read, including an empty result over the reviewed interval.
EVENTS = ("inquiries", "temporary", "stops", "admissions", "discharges", "receipts", "papers", "periods")
_FIELDS = {"line": {"started_on", "ended_on", "days", "timings", "one_pack", "mixing", "pack_exclusion",
                    "pack_exclusion_note", "comment"}, "group": {"kind", "timings", "label", "note"},
           "mix": {"ratio_text", "note"}}
_HEADER = {"patient_id", "source_key", "prescription_id", "version", "targets"}
_WINDOW = {"target", "source", "on", "through"}


def _require(condition, field="carryover"):
    if not condition:
        raise InvalidFields([field])


def _same(left, right):
    # Equality alone would identify a JSON boolean with a position or a version.
    return canonical(left) == canonical(right)


def _records(rows):
    _require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows))
    return rows


def _one(rows):
    found = list(rows)
    _require(len(found) == 1)
    return found[0]


def _key(rx):
    key = rx["effective_source_id"]
    _require(positive(key))
    return sources.group_key(key, rx["institution"], rx["department"])


def _timings(raw):
    errors = []
    slots = rp.clean_timings(raw, errors)
    _require(not errors and len(slots) == len(raw), "carryover.timings")
    return slots


def _origin(body, rx, source, *, checking):
    """Use the checked registration route, never a matching drug or comparison partner."""
    method = rx["entry_method"]
    values = body.get("values", {})
    _require(isinstance(values, dict) and not {"entry_method", "copy_origin", "read_source_kind",
                                              "read_source_version"} & values.keys())
    saved = rx.get("prescription_id") is not None
    copied = rx.get("copied_from")
    if "patient_id" in values:
        _require(_same(values["patient_id"], rx["patient_id"]), "patient_id")
    if "id" in body:
        _require(_same(body["id"], rx.get("prescription_id")), "id")
    if saved or method != "copy":
        _require(values.get("copied_from") is None and body.get("expected_source_version") is None
                 and body.get("expected_previous_key") is None, "copied_from")
    _require((body.get("read") is not None) == (not saved and method == "read"), "read")
    result = {"entry_method": method}
    if method != "read":
        _require(rx.get("read_source_kind") is None and rx.get("read_source_version") is None, "read")
    if method == "copy":
        origin = prescriptions.public_record(rx).get("copy_origin")
        _require(origin and copied == source["prescription_id"], "copied_from")
        require_same_version(source, origin["source_version"])
        if not saved:
            key = body.get("expected_previous_key")
            _require(_same(values.get("copied_from"), copied) and
                     origin["kind"] == ("history" if key is None else "previous_do")
                     and (checking or key is None or key == _key(source)), "copied_from")
            require_same_version(source, body.get("expected_source_version"))
        result.update(copied_from=copied, copy_origin=origin)
    else:
        _require(method in ("manual", "read") and copied is None and "copy_origin" not in rx, "copied_from")
        if method == "read":
            kind, edition = rx["read_source_kind"], rx["read_source_version"]
            _require(kind in ("rx", "techo") and edition in reads._EDITIONS[kind], "read")
            if not saved:
                _require(isinstance(body["read"], dict) and body["read"], "read")
            result.update(read_source_kind=kind, read_source_version=edition)
    return result


def _instructions(source, rx, snapshot):
    """Only a versioned copy can bind an additional order to the previous prescription."""
    for course in (source, rx):
        items = _records(course.get("instructions", []))
        if "instruction_state" in course or course is source:
            state = course.get("instruction_state")
            _require(state in ("empty", "cleared", "present") and (state == "present") == bool(items), "instructions")
        for item in items:
            _require(item["status"] in instructions._STATES and (item["status"] == "confirmed") == ("value" in item)
                     and isinstance(item.get("value", {}), dict), "instructions")
    for item in rx.get("instructions", []):
        value, origin = item.get("value", {}), item["origin"]
        if origin["kind"] == "prescription":
            _require(rx["entry_method"] == "copy" and _same(origin, {
                "kind": "prescription", "id": source["prescription_id"], "version": source["version"]
            }), "instructions")
            _require("confirmed_by" not in value.get("confirmation", {}) and "applied_at" not in value,
                     "instructions")
        elif origin["kind"] == "dispensing":
            _require(origin.keys() == {"kind", "id", "version"} and positive(origin["id"])
                     and positive(origin["version"]), "instructions")
            _one(row for row in _records(snapshot["dispensing_sources"]) if row["state"] != "voided" and
                 _same([row["patient_id"], row["read_source_id"], row["version"]],
                       [rx["patient_id"], origin["id"], origin["version"]]))
        else:
            _require(origin["kind"] in ("manual", "corrected") and origin.keys() == {"kind"}, "instructions")


def _check_copy(snapshot):
    rx = snapshot["current"]
    if rx.get("prescription_id") and any(i["origin"]["kind"] == "prescription" for i in rx.get("instructions", ())):
        # A correction's own copy_row_ids point only one edition back. Use the traced creation links.
        positions = [None] * len(rx["lines"])
        links, _ = _source_rows(snapshot, range(1, len(positions) + 1))
        for link in links:
            positions[link["position"] - 1] = link["source"]["position"]
        _require("regular_copy" not in rx or _same(rx["regular_copy"]["positions"], positions))
        rx = {**rx, "copy_row_ids": positions}
    # Check also for a relabelled previous decision, including an approval under a manual origin.
    instructions.check_copied_instructions(snapshot["source"], rx["lines"], rx)


def _context(body, snapshot, *, checking=False):
    rx, source = snapshot["current"], snapshot["source"]
    refs, residual = snapshot["references"], snapshot["residual"]
    patient, ident, version = (source[key] for key in ("patient_id", "prescription_id", "version"))
    _require(all(map(positive, (patient, ident, version))) and source["voided_at"] is None)
    current = rx.get("prescription_id")
    edition = rx.get("version", rx.get("current_version"))
    context = {"patient_id": patient, "prescription_id": ident, "version": version}
    _require(_same(rx.get("current_version", edition), edition))
    if "expected_version" in body:
        _require(positive(edition) and _same(body["expected_version"], edition), "expected_version")
    if "expected_patient_id" in body:
        _require(_same(body["expected_patient_id"], patient), "expected_patient_id")
    if "expected_patient_version" in body:
        _require(positive(body["expected_patient_version"]) and
                 _same(snapshot["patient_version"], body["expected_patient_version"]), "expected_patient_version")
        context["patient_version"] = snapshot["patient_version"]
    _require((current is None and edition is None) or
             (positive(current) and positive(edition) and current != ident and rx.get("voided_at") is None))
    _require(all(_same(row["patient_id"], patient) for row in (rx, refs, residual)))
    _require(_same([refs["current"], refs["current_version"]], [current, edition])
             and _same([residual["prescription_id"], residual["version"]], [ident, version]))
    _require(snapshot["has_unresolved_paper"] is False and not any(
        issue.get("prescription_id") in (None, ident) for issue in _records(refs["unresolved"])), "carryover.source")
    for course in (rx, source):
        _require(not course.get("unreadable_targets") and calendar_date(course["issued_on"])
                 and 0 < len(_records(course["lines"])) <= prescriptions.MAX_LINES
                 and all(not row.get("unreadable_direction") for row in course["lines"]))
        for row in (*course["lines"], *_records(course["prep_groups"])):
            _timings(row["timings"])
    _require(search_fold(source["department"]) == search_fold(rx["department"]))
    stored = [line["position"] for line in source["lines"]]
    _require(all(map(positive, stored)) and stored == sorted(set(stored)))
    context.update(current=current, current_version=edition, origin=_origin(body, rx, source, checking=checking))
    _instructions(source, rx, snapshot)
    return context


def _members(rx, ref):
    scope = ref["scope"]
    _require(isinstance(scope, str) and scope in _FIELDS)
    lines, groups, mixes = rx["lines"], rx["prep_groups"], rx["mixes"]
    # The stored position can be sparse. Targets address the ordered edition.
    ordered = [{**row, "position": n} for n, row in enumerate(lines, 1)]
    targets = clean_targets([ref], ordered, groups, mixes)
    numbers = instructions.positions(targets, lines, groups)
    _require(numbers and all(positive(n) and n <= len(lines) for n in numbers))
    if scope == "group":
        _require(len(numbers) == len(groups[ref["number"] - 1]["positions"]))
    elif scope == "mix":
        _require(len(numbers) >= 2)
    rows = {"line": lines, "group": groups, "mix": mixes}
    return sorted(numbers), rows[scope][ref["number"] - 1]


def _source_rows(snapshot, positions):
    """Resolve each requested row against the selected source edition, including sparse stored positions."""
    rx, source = snapshot["current"], snapshot["source"]
    matches = _records(snapshot["references"]["matches"])
    links, blocked = [], []
    for n in positions:
        match = _one(row for row in matches if _same(row["position"], n))
        ref = match["source"]
        if ref is None and match["reasons"]:
            blocked.append([n, sorted(match["reasons"])])
            continue
        _require(match["reasons"] == [] and isinstance(ref, dict))
        pos = ref["position"]
        _require(positive(pos) and pos <= len(source["lines"]))
        _require(_same(ref, {"prescription_id": source["prescription_id"], "version": source["version"],
                             "position": pos, "stored_position": source["lines"][pos - 1]["position"]}))
        _require(sum(_same(row["source"], ref) for row in matches) == 1)
        if rx["entry_method"] == "copy":
            for rows in (rx.get("copy_row_ids"), rx.get("regular_copy", {}).get("positions")):
                if rows is not None:
                    _require(len(rows) == len(rx["lines"]) and positive(rows[n - 1]))
                    _require(rx.get("prescription_id") is not None or rows[n - 1] == pos)
        links.append({"position": n, "source": ref})
    return links, blocked


def _binding(snapshot, target, *, checking=False):
    source = snapshot["source"]
    _require(target["target"]["scope"] == target["source"]["scope"])
    positions, current = _members(snapshot["current"], target["target"])
    previous, old = _members(source, target["source"])
    links, blocked = _source_rows(snapshot, positions)
    # The written ratio follows the ingredient order. Other groups can move as a whole.
    linked = [row["source"]["position"] for row in links]
    _require((checking or not blocked) and set(linked) <= set(previous))
    _require(blocked or (linked if target["target"]["scope"] == "mix" else sorted(linked)) == previous)
    return current, previous, {"rows": links, "blocked": blocked, "source": old,
                               "lines": [source["lines"][n - 1] for n in linked]}


def _window(snapshot, item):
    _require(calendar_date(item["on"]) and calendar_date(item["through"]) and item["on"] <= item["through"])
    return _one(row for row in _records(snapshot["windows"])
                if all(_same(row[key], snapshot["source"][key]) for key in ("patient_id", "prescription_id", "version"))
                and all(_same(row[key], item[key]) for key in _WINDOW))


def _values(item, window, current):
    fields, manual = item["fields"], item.get("manual", [])
    scope = item["target"]["scope"]
    _require(isinstance(fields, list) and fields and isinstance(manual, list) and len(set(manual)) == len(manual)
             and len(set(fields)) == len(fields) and set(manual) <= set(fields) <= _FIELDS[scope])
    values = {}
    for name in fields:
        proposed = window["values"][name]
        _require(proposed is not None)
        if name in manual or not _same(current[name], proposed):
            continue  # Never attribute a manual edit to the proposal, even when the values coincide.
        if name == "timings":
            proposed = _timings(proposed)
        elif name in ("started_on", "ended_on"):
            _require(calendar_date(proposed))
        elif name == "days":
            _require(positive(proposed) and proposed <= 999)
        elif name in ("one_pack", "mixing"):
            _require(proposed is True)
        elif name == "kind":
            _require(proposed in rp.PREP_KINDS)
        else:
            _require(isinstance(proposed, str))
        values[name] = proposed
    if "started_on" in values and "ended_on" in values:
        _require(values["started_on"] <= values["ended_on"])
    return values


def _normalize(raw, snapshot):
    _require(isinstance(raw, dict) and raw.keys() == _HEADER)
    source = snapshot["source"]
    _require(all(_same(raw[k], source[k]) for k in ("patient_id", "prescription_id")))
    require_same_version(source, raw["version"])
    _require(raw["source_key"] == _key(source) == _key(snapshot["current"]))
    selected, seen = [], set()
    for item in _records(raw["targets"]):
        _require(_WINDOW | {"fields"} <= item.keys() <= _WINDOW | {"fields", "manual", "default", "adjustment"})
        binding = _binding(snapshot, item)
        window = _window(snapshot, item)
        ref = item["target"]
        key = (ref["scope"], ref["number"])
        _require(key not in seen)
        seen.add(key)
        values = _values(item, window, binding[0])
        target = {k: item[k] for k in _WINDOW}
        for dep in ("default", "adjustment"):
            names = set(window.get(dep + "_fields", ()))
            if names.intersection(values):
                target[dep] = item[dep]
            elif dep in item:
                _require(names.intersection(item["fields"]))
        if values:
            target["values"] = values
            target["rows"] = binding[2]["rows"]
            selected.append((target, _proof(snapshot, target, binding, window, checking=False)))
    _require(seen)
    selected.sort(key=lambda pair: canonical(pair[0]["target"]))
    return {**raw, "targets": [item for item, _ in selected]}, [proof for _, proof in selected]


def _default(snapshot, target):
    chosen = target["default"]
    _require(chosen.keys() == {"revision", "effective_on"} and positive(chosen["revision"])
             and calendar_date(chosen["effective_on"]))
    rx = snapshot["current"]
    rows = [r for r in _records(snapshot["defaults"]) if _same(r["patient_id"], rx["patient_id"])]
    _require(all(calendar_date(r["effective_on"]) and positive(r["revision"]) for r in rows))
    rows = [r for r in rows if r["effective_on"] <= rx["issued_on"]]
    if rows:
        row = max(rows, key=lambda r: (r["effective_on"], r["revision"]))
        return {k: row[k] for k in chosen}


def _adjustment(residual, target, window):
    supply = residual["supply"]
    chosen = target["adjustment"]
    _require(chosen.keys() == {"adjustment_id", "version"} and all(map(positive, chosen.values())))
    matches = [r for r in _records(supply["adjustments"]) if _same(r["adjustment_id"], chosen["adjustment_id"])]
    forecast = supply["forecast"]
    if not matches or not forecast:
        return None
    row = _one(matches)
    if row["kind"] not in ADJUSTMENT_KINDS or not _same(window.get("adjustment"), {"kind": row["kind"], **chosen}):
        return None
    correction = forecast["dates"][row["kind"]]["correction"]
    if (row["active"] is not True or row["cancelled_at"] is not None or row["period_conflict"] is True
            or not _same(chosen["version"], row["version"]) or not correction or "observation_state" in correction
            or not all(_same(correction[k], row[k]) for k in ("adjustment_id", "version", "adjusted_on"))
            or not _same(row["basis_prescription_id"], forecast["prescription_id"])
            or not any(_same(pair, [residual["prescription_id"], residual["version"]])
                       for pair in forecast["issue_versions"])):
        return None
    observation = None
    if row["observation_id"] is not None:
        observation = _one(r for r in _records(supply["observations"])
                           if _same(r["observation_id"], row["observation_id"]))
        if (observation["old_version"] is not False or observation["visit_status"] == "cancelled"
                or not _same(observation["version"], row["observation_version"])):
            return None
    return [row, observation, sorted(forecast["issue_versions"])]


def _residual(residual, positions, stored, target):
    counts, places = [], []
    for row in _records(residual["counts"]):
        uses = _records(row["uses"])
        candidates = row["candidate_lines"]
        _require(isinstance(candidates, list) and all(map(positive, candidates)))
        if (positions.intersection(candidates) or any(
                u["prescription_id"] == residual["prescription_id"] and u["prescription_version"] == residual["version"]
                and u["line_no"] in positions for u in uses)):
            _require(positive(row["version"]) and all(positive(u["version"]) for u in uses))
            counts.append({**row, "candidate_lines": sorted(candidates), "uses": sorted(uses, key=canonical),
                           "removals": sorted(row["removals"], key=canonical)})
    keys = {row["item_key"] for row in counts}
    for place in _records(residual["places"]):
        if not _overlaps(place, target):
            continue
        links = [t for t in _records(place["targets"]) if t.get("item_key") in keys or
                 t.get("prescription_id") == residual["prescription_id"]
                 and t["prescription_version"] == residual["version"] and t["position"] in stored]
        if links:
            _require(positive(place["version"]))
            places.append({**place, "targets": sorted(links, key=canonical)})
    return {"counts": sorted(counts, key=canonical), "places": sorted(places, key=canonical)}


def _overlaps(row, target):
    start, end = row.get("starts_on"), row.get("ends_on")
    if start == end == "":  # The stored home observation explicitly has no dates.
        return True
    _require(all(day is None or calendar_date(day) for day in (start, end)) and not (start and end and start > end))
    return not (start and start > target["through"] or end and end < target["on"])


def _events(rows, source, target):
    relevant = []
    for row in _records(rows):
        if (not _same(row.get("patient_id", source["patient_id"]), source["patient_id"])
                or row.get("source_key", _key(source)) != _key(source)
                or search_fold(row.get("department", source["department"])) != search_fold(source["department"])
                or not _overlaps(row, target)):
            continue
        _require(positive(row["version"]) and positive(row["id"]))
        relevant.append(row)
    return sorted(relevant, key=canonical)


def source_facts(source, residual, events, previous, target):
    """前回の側の根拠。今回の処方を使わないので、保存後の再照合にも使える。"""
    stored = {source["lines"][n - 1]["position"] for n in previous}
    facts = _residual(residual, set(previous), stored, target)
    facts["groups"] = [g for g in source["prep_groups"] if set(previous).intersection(g["positions"])]
    relevant = [order for order in source.get("instructions", []) if set(previous).intersection(
        instructions.positions(order["targets"], source["lines"], source["prep_groups"]))]
    facts["instructions"] = [source["instruction_state"], relevant]
    for kind in EVENTS:
        facts[kind] = _events(events[kind], source, target)
    return facts


def _proof(snapshot, target, members, window, *, checking):
    current, previous, binding = members
    source, residual = snapshot["source"], snapshot["residual"]
    facts = source_facts(source, residual, window["events"], previous, target)
    supply = residual["supply"]
    _require(supply["scope"] == "source" and supply["source"] == _key(source))
    facts["source"] = [_key(source), _key(snapshot["current"]), search_fold(source["department"])]
    facts["rows"] = binding
    facts["proposal"] = {k: [current[k], window["values"][k], k in window.get("default_fields", ()),
                             k in window.get("adjustment_fields", ())] for k in target["values"]}
    if "default" in target:
        facts["default"] = _default(snapshot, target)
        _require(checking or _same(facts["default"], target["default"]), "carryover.default")
    if "adjustment" in target:
        facts["adjustment"] = _adjustment(residual, target, window)
        _require(checking or facts["adjustment"] is not None, "carryover.adjustment")
    return {name: payload_hash(value) for name, value in facts.items()}


def _review(body, snapshot):
    base = snapshot["digest"]
    if "carryover" not in body:
        return {"digest": base}
    context = _context(body, snapshot)
    _check_copy(snapshot)
    selected, proofs = _normalize(body["carryover"], snapshot)
    if not selected["targets"]:
        return {"digest": base}
    _require(isinstance(base, str) and re.fullmatch("[a-f0-9]{64}", base), "expected_digest")
    digest = payload_hash([base, context, content_digest(snapshot["current"]), selected, proofs])
    result = {"digest": digest, "carryover": selected, "context": context, "proofs": proofs}
    if context["origin"]["entry_method"] != "copy" and snapshot["source"].get("instructions"):
        result["reference_only"] = list(range(1, len(snapshot["source"]["instructions"]) + 1))
    return result


def review(body, snapshot):
    """Build a detached review from validated, authorized records. Never echo read originals."""
    try:
        return deepcopy(_review(body, snapshot))
    except (KeyError, TypeError, AttributeError, IndexError, FieldValueError):
        raise InvalidFields(["carryover"]) from None


def recheck(body, reviewed, latest):
    """Return only affected targets and their causes. A nonempty result blocks the write."""
    before = review(body, reviewed)
    if "carryover" not in before:
        return []
    _require(body.get("expected_digest") == before["digest"], "expected_digest")
    try:
        if not _same(_context(body, latest, checking=True), before["context"]):
            raise Conflict("version_conflict")
        stale = []
        for target, prior in zip(before["carryover"]["targets"], before["proofs"], strict=True):
            members = _binding(latest, target, checking=True)
            now = _proof(latest, target, members, _window(latest, target), checking=True)
            reasons = sorted(key for key in prior if prior[key] != now[key])
            if reasons:
                stale.append({"target": target["target"], "reasons": reasons})
        if stale:  # Report a lost row before trying to bind a copied instruction to it.
            return stale
        _check_copy(latest)
        if reviewed["digest"] != latest["digest"] or content_digest(reviewed["current"]) != content_digest(latest["current"]):
            raise Conflict("version_conflict")
        return []
    except (KeyError, TypeError, AttributeError, IndexError, FieldValueError):
        raise InvalidFields(["carryover"]) from None


def preserve_correction(before, patch):
    """Retain opaque data on an unrelated legacy edit. Never move it to replacement rows."""
    if "carryover" in before and "carryover" not in patch:
        unchanged = list(range(1, len(before.get("lines", ())) + 1))
        protected = {"issued_on", "prescription_kind", "institution", "department", "lines", "prep_groups",
                     "mixes", "instructions", "medication_changes", "paper_origin"}
        if ("copy_row_ids" in patch and (not unchanged or not _same(patch["copy_row_ids"], unchanged))
                or any(not _same(before.get(field), patch[field]) for field in protected & patch.keys())):
            raise ValueError("stale_client")
    return deepcopy({**before, **patch})


def check_replay(body, receipt, current, *, staff_id):
    """Classify a known create before any fresh review. The caller owns key expiry and access checks."""
    key = body.get("request_key")
    _require(isinstance(key, str) and re.fullmatch(r"[0-9]{13}-[a-zA-Z0-9_-]{16,106}", key), "request_key")
    if receipt is None and current is None:
        return False
    if receipt is None or current is None or receipt["request_key"] != key:
        raise Conflict("version_conflict")
    payload = {k: v for k, v in body.items() if k not in ("request_key", "entry_stats")}
    digest = payload_hash(["pharmacy/prescription.create", staff_id, payload])
    _require(receipt["digest"] == digest, "request_key")
    saved = receipt["record"]
    if current["voided_at"] is not None or not _same(body["values"]["patient_id"], saved["patient_id"]) or any(
            not positive(saved[k]) or not _same(saved[k], current[k]) for k in ("patient_id", "prescription_id", "version")):
        raise Conflict("version_conflict")
    return True
