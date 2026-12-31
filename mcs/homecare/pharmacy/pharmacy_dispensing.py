"""処方ごとの調剤指図。現在の工程は一覧用に保持し、実施者と確認内容は追記した履歴から読む。"""
from collections import defaultdict
from fractions import Fraction
import hashlib
from itertools import zip_longest
import json
import time

import homecare_links
import homecare_outputs
import homecare_settings
from homecare_records import (InvalidFields, calendar_date, clock_time, page, record_id, require_actor,
                              require_same_version, text_field)
from homecare_store import Conflict, audit, in_values, transaction
import pharmacy_expected
import pharmacy_instruction_diff as instruction_diff
import pharmacy_instruction_store as instruction_store
import pharmacy_instructions as instruction_rules
from pharmacy_medication_changes import dose_changes
import pharmacy_prescriptions
from pharmacy_settings import SETTINGS
from pharmacy_staff import require_pharmacist
from snapshot_access import table_exists

STEPS = ("input", "packaging", "audit", "stapling", "set")
CHECKS = ("prescription", "drug", "packaging", "label", "patient")
_SELECT = """SELECT o.*, p.name AS patient_name, e.visit_id, r.issued_on, r.institution, r.department,
  v.created_at AS visit_created_at, v.visit_date, v.start_time, v.staff_id, v.status AS visit_status,
  (SELECT CASE WHEN x.action='start' THEN x.actor_staff_id END FROM pharmacy_dispensing_events x
   WHERE x.order_id=o.order_id ORDER BY x.order_version DESC LIMIT 1) AS assignee,
  r.voided_at IS NOT NULL AS voided
  FROM pharmacy_dispensing_orders o JOIN patients p USING(patient_id)
  JOIN pharmacy_prescriptions r ON r.prescription_id=o.prescription_id AND r.patient_id=o.patient_id
  LEFT JOIN pharmacy_visit_episodes e ON e.episode_id=o.episode_id AND e.patient_id=o.patient_id
  LEFT JOIN visits v ON v.visit_id=e.visit_id AND v.patient_id=o.patient_id"""
_BOARD_ORDER = " ORDER BY o.priority='urgent' DESC,o.priority='high' DESC,o.due_on IS NULL,o.due_on,o.order_id"


CONTENT_FIELDS = ("issued_on", "prescription_kind", "institution", "department",
                  "prescriber", "lines", "prep_groups", "mixes")


def content_digest(rx):
    # Bind the actual instructions, excluding receipt, confirmation, void and restore metadata.
    content = [rx[key] for key in CONTENT_FIELDS]
    if rx.get("instructions"):
        content.append(rx["instructions"])
    # A transfer note only asks for a check next time; it changes nothing dispensed or taken.
    if changes := dose_changes(rx.get("medication_changes")):
        content.append({"medication_changes": changes})
    # Prescriptions without a sealed paper keep their original byte sequence.
    if work_digest := (rx.get("paper_origin") or {}).get("work_digest"):
        content.append(work_digest)
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def compare_work(db, prescriptions, references):
    """Return the current digests and changed (prescription, working version, saved digest) references.

    A pre-paper digest proves only the registered content. For such a match, independently require the
    sealed paper in force at the working version to agree with the prescription being compared.
    """
    digests = {key: content_digest(rx) for key, rx in prescriptions.items()}
    changed, legacy, wanted = set(), {}, set()
    for key, version, saved in references:
        if not saved or saved == digests.get(key):
            continue
        changed.add((key, version, saved))
        rx = prescriptions.get(key)
        if (not rx or not (rx.get("paper_origin") or {}).get("work_digest")
                or type(version) is not int or not 0 < version <= rx["version"]):
            continue
        if key not in legacy:
            legacy[key] = content_digest({**rx, "paper_origin": None})
        if saved == legacy[key]:
            wanted.add((key, rx["patient_id"], version))
    if wanted and table_exists(db, "pharmacy_paper_prescriptions"):
        for key, version, prior in db.execute("""
                WITH wanted AS (
                    SELECT json_extract(value,'$[0]') AS id, json_extract(value,'$[1]') AS patient,
                           json_extract(value,'$[2]') AS edition FROM json_each(?))
                SELECT id, edition, (SELECT p.work_digest FROM pharmacy_paper_prescriptions p
                    WHERE p.prescription_id=wanted.id AND p.patient_id=wanted.patient AND p.version<=wanted.edition
                    ORDER BY p.version DESC LIMIT 1) FROM wanted""", (json.dumps(list(wanted)),)):
            if prior and prior == prescriptions[key]["paper_origin"]["work_digest"]:
                changed.discard((key, version, legacy[key]))
    return digests, changed


def attach_content_changes(db, rows, id_field, version_field):
    """Compare dispensing instructions in bulk only where the prescription version advanced."""
    pending = [row for row in rows if row["prescription_digest"] and row[version_field] != row["current_version"]]
    current = pharmacy_prescriptions.for_ids(db, list({row[id_field] for row in pending}))
    _, changed = compare_work(db, current, ((r[id_field], r[version_field], r["prescription_digest"]) for r in pending))
    for row in rows:
        saved = row.pop("prescription_digest")
        row["content_changed"] = bool(saved and (row[id_field], row[version_field], saved) in changed)


def whole_line_quantity(line, quantity):
    """Only an exact product or potency match covers the whole recorded amount. Never convert units."""
    dosage = line.get("dosage") or {}
    form = (line.get("direction") or {}).get("form")
    basis = {"1": "product", "2": "potency"}.get(dosage.get("potency"))
    active_schedule = any(inst.get("status") not in ("none", "not_applicable")
                          for inst in line.get("schedule_instructions") or ())
    if (not basis or quantity.get("basis") != basis or quantity.get("unit") != dosage.get("unit")
            or active_schedule or line.get("unreadable_direction")):
        return False
    meaning = quantity.get("meaning")
    try:
        amount = Fraction(dosage["amount"])
        checked = Fraction(quantity["amount"])
        if checked <= 0 or amount <= 0:
            return False
        if meaning == "single" and form == "1":
            if dosage.get("portions"):
                parts = [Fraction(part) for part in dosage["portions"]]
                return sum(parts) == amount and all(part == checked for part in parts)
            # A daily total alone does not establish equal portions at multiple times.
            if line.get("per_day") != 1 and not dosage.get("single"):
                return False
            return checked * (line.get("per_day") or 0) == amount and (
                not dosage.get("single") or Fraction(dosage["single"]) == checked)
        if meaning == "total":
            if form == "1":
                return checked == amount * (line.get("days") or 0)
            if form == "2":
                return checked == amount * (line.get("times") or 0)
            return form in ("3", "4", "5", "6", "9") and checked == amount
        return (form, meaning) in (("1", "day"), ("2", "single")) and checked == amount
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        return False


def _crush_line_timings(line):
    """Use line timings only when readable and matched to an explicit daily count."""
    if line.get("unreadable_direction"):
        return ()
    slots = pharmacy_expected.line_timings(line)
    if not slots or type(line.get("per_day")) is not int or line["per_day"] != len(slots):
        return ()
    dosage = line.get("dosage") or {}
    portions = dosage.get("portions")
    if portions and len(portions) != len(slots):
        return ()
    if dosage.get("single") and dosage.get("amount") and (line.get("direction") or {}).get("form") in (None, "1"):
        try:
            if Fraction(dosage["single"]) * len(slots) != Fraction(dosage["amount"]):
                return ()
        except (TypeError, ValueError, ZeroDivisionError):
            return ()
    return slots


def _whole_crush_scope(rx, position, item):
    """Resolve explicit limits against this line, never against another member of the group."""
    start, end = item.get("starts_on"), item.get("ends_on")
    quantity = item["value"].get("quantity")
    if not (start or end or quantity):
        return True
    line = pharmacy_expected.scheduled_line(rx["lines"][position - 1], rx["instructions"], position=position)
    if start or end:
        if not rx.get("issued_on") or "line_kind" not in line:
            return False
        period = pharmacy_expected.line_period(line, rx["issued_on"])
        if (period["mark"] != "period" or not period.get("start")
                or period["end"].isoformat() < period["start"]
                or (start and start != period["start"])
                or (end and end != period["end"].isoformat())):
            return False
    return not quantity or whole_line_quantity(line, quantity)


def _uncovered_crush_lines(rx):
    """Older registrations can carry a crush group without an additional processing instruction."""
    groups = rx.get("prep_groups") or ()
    pending = {(group["group_no"], pos, timing) for group in groups if group["kind"] == "crush"
               for pos in group["positions"]
               for timing in group.get("timings") or _crush_line_timings(rx["lines"][pos - 1]) or (None,)}
    if not pending:
        return []
    for item in rx.get("instructions") or ():
        if (not isinstance(item, dict) or item.get("kind") != "processing"
                or (item.get("value") or {}).get("method") != "crush" or not item.get("targets")):
            continue
        targets = item["targets"]
        positions = instruction_rules.positions(targets, rx["lines"], groups)
        selected = {t["number"] for t in targets} if targets[0]["scope"] == "group" else None
        # An unchecked instruction already blocks its own targets below. A limited check
        # cannot authorize another group, time of day or an unrestricted course.
        timings = item.get("timings")
        if instruction_rules.is_processing_confirmed(item):
            positions = {pos for pos in positions if _whole_crush_scope(rx, pos, item)}
        pending = {(group, pos, timing) for group, pos, timing in pending
                   if pos not in positions or (selected and group not in selected) or (timings and timing not in timings)}
    return sorted({pos for _, pos, _ in pending})


def _instruction_blockers(rx):
    """Return unconfirmed or conflicting complex instructions that must block dispensing progress."""
    if rx.get("unreadable_targets"):
        return [{"kind": "instruction", "reason": "missing_target", "targets": []}]
    blockers = []
    for item in rx.get("instructions") or ():
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        status = item.get("status")
        targets = list(item.get("targets") or ())
        if reason := instruction_rules.confirmation_blocker(item):
            blockers.append({"kind": kind, "reason": reason, "targets": targets})
        elif kind in ("continuous_infusion", "injection_mix") and status != "confirmed":
            blockers.append({"kind": kind, "reason": f"status_{status}", "targets": targets})
        elif status == "conflict" or instruction_rules.mixture_conflicts(item, rx):
            blockers.append({"kind": kind, "reason": "status_conflict", "targets": targets})
    if missing := _uncovered_crush_lines(rx):
        blockers.append({"kind": "processing", "reason": "processing_unconfirmed",
                         "targets": [{"scope": "line", "number": pos} for pos in missing]})
    return blockers


def _working_course(row, instructions):
    """The sealed instructions on the unique audited rows used for this order, never on today's rows.

    None when that audit cannot prove them. The caller still compares the result with the saved digest."""
    if not instructions or not row["snapshot"] or not row["content_digest"]:
        return None
    saved = json.loads(row["snapshot"])
    if (saved.get("voided_at") is not None or saved.get("void_kind") == "wrong_patient"
            or not isinstance(saved.get("paper_origin") or {}, dict)
            or not isinstance(saved.get("lines"), list) or not saved["lines"]
            or not all(isinstance(line, dict) and line.get("drug_name") for line in saved["lines"])):
        return None
    # A confirmation or a receipt may keep a sparse set of stored row numbers. Match the seal
    # against that edition's audited order only. Never recover the mapping from today's rows.
    if "instruction_positions" in saved:
        positions = saved.pop("instruction_positions")
        if (not isinstance(positions, list) or len(positions) != len(saved["lines"])
                or not all(type(n) is int and n > 0 for n in positions) or sorted(set(positions)) != positions):
            return None
        try:
            instructions = instruction_rules.ordered_targets(instructions, {n: i for i, n in enumerate(positions, 1)})
        except InvalidFields:
            return None
    if saved.get("instructions") != instructions:
        return None
    try:
        content_digest(saved)
    except KeyError:  # A partial legacy snapshot cannot establish the original drug correspondence.
        return None
    return saved


def _prior_instructions(db, rows):
    """Read each working version and attach each distinct instruction edition once, including removals."""
    if not rows or not table_exists(db, "pharmacy_instruction_versions"):
        return {}
    marks, args = in_values([row["order_id"] for row in rows])
    editions, working = defaultdict(dict), {}
    for row in db.execute(f"""
            WITH working AS (
              SELECT DISTINCT o.prescription_id,o.patient_id,o.content_version AS version,o.content_digest,r.void_kind,
                   (SELECT max(v.version) FROM pharmacy_instruction_versions v
                    WHERE v.owner_kind='prescription' AND v.owner_id=o.prescription_id
                    AND v.patient_id=o.patient_id AND v.version<=o.content_version) AS instruction_version
              FROM pharmacy_dispensing_orders o JOIN pharmacy_prescriptions r
                ON r.prescription_id=o.prescription_id AND r.patient_id=o.patient_id
              WHERE o.order_id IN ({marks}) AND r.instruction_version>o.content_version)
            SELECT w.*, CASE WHEN w.instruction_version IS NOT NULL AND w.void_kind IS NOT 'wrong_patient' THEN
                (SELECT CASE WHEN count(*)=1 THEN max(a.after_json) END FROM audit_events a
                 WHERE a.entity_id=w.prescription_id AND a.kind IN ('pharmacy.prescription.create',
                       'pharmacy.prescription.update','pharmacy.prescription.restore','pharmacy.prescription.confirm-periods')
                 AND CASE WHEN json_valid(a.after_json) THEN json_extract(a.after_json,'$.patient_id')=w.patient_id
                     AND json_extract(a.after_json,'$.prescription_id')=w.prescription_id
                     AND json_extract(a.after_json,'$.version')=w.version END)
                END AS snapshot FROM working w""", args):
        # The current edition is already attached. Multiple earlier working versions can share one seal.
        key, edition = row["prescription_id"], row["instruction_version"]
        sealed = editions[key].setdefault(edition, dict(row)) if edition else {}
        working[key, row["version"], row["content_digest"]] = row, sealed
    # attach accepts one edition per prescription. Batch unrelated prescriptions even when their versions differ.
    for batch in zip_longest(*(versions.values() for versions in editions.values())):
        instruction_store.attach(db, "prescription", (row for row in batch if row is not None))
    courses, sealed_courses = {}, defaultdict(list)
    for ref, (row, sealed) in working.items():
        instructions = sealed.get("instructions", [])
        courses[ref] = {"patient_id": row["patient_id"], "instructions": instructions, "lines": []}
        if saved := _working_course(row, instructions):
            sealed_courses[ref[0]].append((ref, saved))
    # compare_work takes one edition per prescription, so batch by edition rather than reading order by order.
    for batch in zip_longest(*sealed_courses.values()):
        batch = dict(item for item in batch if item is not None)
        _, changed = compare_work(db, {ref[0]: saved for ref, saved in batch.items()}, batch)
        courses.update((ref, saved) for ref, saved in batch.items() if ref not in changed)
    return courses


def _state(row, rx, prior, digests, changed):
    order = dict(row)
    rx_instructions = rx.get("instructions") or []
    blocked_reasons = _instruction_blockers(rx)
    ref = row["prescription_id"], row["content_version"], row["content_digest"]
    before = prior.get(ref) if ref in changed else None
    board_summary = instruction_diff.summarize_prior_instructions(
        None if rx.get("unreadable_targets") else before, rx)["dispensing_board"]
    detail_sections = instruction_diff.required_detail_sections(rx.get("lines") or [], rx_instructions)
    order["current_version"] = rx["version"]
    order["current_digest"] = digests[row["prescription_id"]]
    order["changed"] = ref in changed
    order["stale"] = bool(order["voided"] or order["changed"] or rx.get("unreadable_targets"))
    order["blocked_reasons"] = blocked_reasons
    order["instruction_summary"] = board_summary
    order["required_detail_sections"] = detail_sections
    order["ready"] = order["status"] == "ready" and not order["stale"] and not blocked_reasons
    order["started"] = order["assignee"] is not None
    return order


def _summaries(db, rows, prescriptions=None):
    rows = list(rows)
    if prescriptions is None:
        prescriptions = pharmacy_prescriptions.for_ids(db, list({r["prescription_id"] for r in rows}))
    prior = _prior_instructions(db, [row for row in rows if row["content_version"] and
                                     row["content_version"] < prescriptions[row["prescription_id"]]["version"]])
    digests, changed = compare_work(db, prescriptions, (
        (row["prescription_id"], row["content_version"], row["content_digest"]) for row in rows))
    return [_state(row, prescriptions[row["prescription_id"]], prior, digests, changed) for row in rows]


def for_prescription(db, rx):
    """Return the board's own states, including cancelled orders, for one scoped prescription."""
    rows = db.execute(_SELECT + " WHERE o.patient_id=? AND o.prescription_id=? ORDER BY o.order_id",
                      (rx["patient_id"], rx["prescription_id"]))
    return _summaries(db, rows, {rx["prescription_id"]: rx})


def stale_orders(db, patients):
    """Limit by allowed patient IDs before looking at orders, then verify actual content in bulk."""
    scope = "" if patients is None else " AND o.patient_id IN (SELECT value FROM json_each(?))"
    values = () if patients is None else (json.dumps(list(patients)),)
    rows = db.execute(_SELECT + " WHERE o.status<>'cancelled' AND "
                      "(r.voided_at IS NOT NULL OR r.version>o.content_version)" + scope + " ORDER BY o.order_id", values)
    return [row for row in _summaries(db, rows) if row["stale"]]


def board(db, params, ctx):
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "o.patient_id")
    # A prescription link can point outside this page or to a completed order. Resolve the same
    # first non-cancelled order as the active lookup, without reading all its lines a second time.
    focus = {}
    if "focus_patient" in params or "focus_prescription" in params:
        patient = record_id(params.get("focus_patient"))
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        prescription = record_id(params.get("focus_prescription"))
        row = db.execute("SELECT o.order_id FROM pharmacy_dispensing_orders o WHERE o.patient_id=? "
                         "AND o.prescription_id=? AND o.status<>'cancelled'" + clause + _BOARD_ORDER + " LIMIT 1",
                         (patient, prescription, *values)).fetchone()
        focus["focus_order_id"] = row["order_id"] if row else None
    ongoing = params.get("status") == "open"
    if ongoing:
        clause += " AND (o.status='open' OR (o.status='ready' AND r.version>o.content_version))"
    for key, column in (("status", "o.status"), ("step", "o.step"), ("patient", "o.patient_id"),
                        ("prescription", "o.prescription_id"), ("due_on", "o.due_on")):
        value = params.get(key)
        if value and not (ongoing and key == "status"):
            if key in ("patient", "prescription"):
                value = record_id(value)
            elif not isinstance(value, str) or (key == "due_on" and not calendar_date(value)):
                raise ValueError("bad_request")
            clause += f" AND {column}=?"
            values = (*values, value)

    if params.get("active") == "1":
        clause += " AND o.status!='cancelled'"

    def fetch(limit, offset):
        query = _SELECT + " WHERE 1" + clause + _BOARD_ORDER
        if not ongoing:
            return _summaries(db, db.execute(query + " LIMIT ? OFFSET ?", (*values, limit, offset)))
        # A newer version can be a period confirmation alone. Count only visible rows toward offset and more.
        rows = db.execute(query, values)
        result = []
        while batch := rows.fetchmany(limit):
            for order in _summaries(db, batch):
                if order["status"] == "ready" and not order["stale"]:
                    continue
                if offset:
                    offset -= 1
                    continue
                result.append(order)
                if len(result) == limit:
                    return result
        return result
    return {**page(fetch, params, size=50), **focus}


def by_visits(db, params, ctx):
    ids = params.get("visit_ids")
    if isinstance(ids, str):
        ids = ids.split(",")
    if not isinstance(ids, list) or len(ids) > 500:
        raise ValueError("bad_request")
    visits = [record_id(value) for value in ids]
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "o.patient_id")
    result = {str(key): [] for key in visits}
    rows = db.execute(_SELECT + " WHERE e.visit_id IN (SELECT value FROM json_each(?))"
                      " AND o.status!='cancelled'" + clause + " ORDER BY o.order_id", (json.dumps(visits), *values))
    for row in _summaries(db, rows):
        if row["stale"]:
            row["status"] = "voided" if row["voided"] else "changed"
        result[str(row["visit_id"])].append(row)
    return {"visits": result}


def _order(db, key):
    row = db.execute(_SELECT + " WHERE o.order_id=?", (key,)).fetchone()
    if not row:
        raise ValueError("not_found")
    rx = pharmacy_prescriptions.prescription(db, row["prescription_id"], for_review=True)
    order, = _summaries(db, [row], {rx["prescription_id"]: rx})
    events = []
    for event in db.execute("SELECT * FROM pharmacy_dispensing_events WHERE order_id=? ORDER BY order_version", (key,)):
        item = dict(event)
        item["checks"] = json.loads(item.pop("checks_json"))
        item["removal"] = json.loads(item.pop("removal_json") or "null")
        events.append(item)
    order["events"] = events
    order["workers"] = sorted({e["actor_staff_id"] for e in events if e["step"] in STEPS[:2]
                               and e["action"] in ("start", "done", "not_applicable")})
    return order


def detail(db, params, ctx):
    key = record_id(params.get("id"))
    homecare_links.require_row_patient_scope(db, "pharmacy_dispensing_orders", "order_id", key, ctx.allowed)
    order = _order(db, key)
    return {"record": order, "prescription": pharmacy_prescriptions.prescription(db, order["prescription_id"], for_review=True),
            "allow_exception": homecare_settings.stored_value(db, SETTINGS, "pharmacy.audit.allow_same_person_exception")}


def _text(body, key, limit=500, required=True):
    bad = []
    value = text_field(body, bad, key, limit, required=required)
    if bad:
        raise InvalidFields(bad)
    return value


def _checks(db, values):
    if not isinstance(values, dict) or set(values) != set(CHECKS):
        raise InvalidFields(["checks"])
    result = {}
    for key, item in values.items():
        if not isinstance(item, dict) or item.get("result") not in ("done", "not_applicable"):
            raise InvalidFields(["checks"])
        staff = record_id(item.get("staff_id"))
        if not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1", (staff,)).fetchone():
            raise InvalidFields(["staff_id"])
        result[key] = {"result": item["result"], "staff_id": staff,
                       "reason": _text(item, "reason", 200, item["result"] == "not_applicable")}
    return result


def attach_removals(db, patient, rows, key):
    """Read only links to this page, including the order version of each removal."""
    targets = {row[key]: row for row in rows}
    if not targets:
        return
    for event in db.execute(
            "SELECT e.order_id,e.order_version,e.at,json_extract(e.removal_json,?) AS target "
            "FROM pharmacy_dispensing_orders o JOIN pharmacy_dispensing_events e USING(order_id) "
            "WHERE o.patient_id=? AND e.action='removal' AND target IN (SELECT value FROM json_each(?)) "
            "ORDER BY e.at DESC", ("$." + key, patient, json.dumps(list(targets)))):
        targets[event["target"]].setdefault("removals", []).append(dict(event))


def _removal(db, patient, body):
    item = body.get("removal")
    if not isinstance(item, dict) or item.get("disposition") not in ("store", "return", "consult"):
        raise InvalidFields(["removal"])
    quantity = item.get("quantity")
    if type(quantity) not in (int, float) or not 0 < quantity <= 1000000:
        raise InvalidFields(["quantity"])
    links = {}
    for key, table, active in (("item_key", "pharmacy_residual_items", "removed=0"),
                               ("inquiry_id", "pharmacy_inquiries", "status<>'withdrawn'")):
        if item.get(key) is not None:
            ident = record_id(item[key])
            if not db.execute(f"SELECT 1 FROM {table} WHERE {key}=? AND patient_id=? AND {active}",
                              (ident, patient)).fetchone():
                raise InvalidFields([key])
            links[key] = ident
    return {**links, "drug": _text(item, "drug", 100), "quantity": quantity, "unit": _text(item, "unit", 20),
            "disposition": item["disposition"], "related": _text(item, "related", 200, False)}


def _unique_active(db, rx, kind):
    if db.execute("SELECT 1 FROM pharmacy_dispensing_orders WHERE prescription_id=? AND kind=? AND status<>'cancelled'",
                  (rx, kind)).fetchone():
        raise Conflict("order_exists")


def _schedule(db, body, patient):
    episode = body.get("episode_id")
    if episode is not None:
        episode = record_id(episode)
        if not db.execute("SELECT 1 FROM pharmacy_visit_episodes e JOIN visits v USING(visit_id,patient_id) "
                          "WHERE e.episode_id=? AND e.patient_id=? AND e.phase!='cancelled' AND v.status!='cancelled'",
                          (episode, patient)).fetchone():
            raise InvalidFields(["episode_id"])
    due = body.get("due_on") or None
    if due is not None and not calendar_date(due):
        raise InvalidFields(["due_on"])
    return episode, due


def _reschedule(db, body, order, actor):
    if "episode_id" not in body or "due_on" not in body:
        raise InvalidFields(["episode_id", "due_on"])
    episode, due = _schedule(db, body, order["patient_id"])
    key = order["order_id"]
    db.execute("UPDATE pharmacy_dispensing_orders SET episode_id=?,due_on=?,version=version+1,updated_at=? "
               "WHERE order_id=?", (episode, due, time.time(), key))
    audit(db, actor, "pharmacy.dispensing.schedule", key,
          {"episode_id": order["episode_id"], "due_on": order["due_on"]},
          {"episode_id": episode, "due_on": due})
    return _order(db, key)


def _create(db, body, actor):
    rx = pharmacy_prescriptions.prescription(db, record_id(body.get("prescription")))
    require_same_version(rx, body.get("expected_version"))
    if rx["voided_at"] is not None:
        raise ValueError("prescription_voided")
    patient = rx["patient_id"]
    episode, due = _schedule(db, body, patient)
    if "patient" in body and record_id(body["patient"]) != patient:
        raise InvalidFields(["patient"])
    kind = body.get("kind", rx["prescription_kind"] or "regular")
    priority = body.get("priority", "normal")
    if kind not in ("regular", "temporary", "partial") or priority not in ("normal", "high", "urgent"):
        raise InvalidFields(["kind", "priority"])
    input_done = body.get("input_done", False)
    if type(input_done) is not bool or (input_done and rx["entry_method"] not in ("import", "read")):
        raise InvalidFields(["input_done"])
    return _insert(db, rx, actor, kind, priority, due, episode, input_done)


def from_registration_tx(db, rx, actor):
    """The registering staff member completed input. No separate visit or second registration is required."""
    if not db.in_transaction:
        raise RuntimeError("dispensing registration outside transaction")
    return _insert(db, rx, actor, rx["prescription_kind"] or "regular", "normal", None, None, True, registration=True)


def _insert(db, rx, actor, kind, priority, due, episode, input_done, *, registration=False):
    patient = rx["patient_id"]
    _unique_active(db, rx["prescription_id"], kind)
    now = time.time()
    key = db.execute("INSERT INTO pharmacy_dispensing_orders(patient_id,prescription_id,"
                     "episode_id,kind,priority,due_on,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (patient, rx["prescription_id"], episode, kind, priority, due, actor, now, now)).lastrowid
    order = _order(db, key)
    audit(db, actor, "pharmacy.dispensing.create", key, None, {"prescription_id": rx["prescription_id"],
          "patient_id": patient, "kind": kind, "episode_id": episode, "priority": priority, "due_on": due})
    if input_done:
        return _append(db, order, actor, "input", "done", "packaging", "open", registration=registration)
    return order


def _append(db, order, actor, step, action, next_step, status, *, reason="", checks=None, same=False,
            recheck=None, removal=None, registration=False):
    key, version, now = order["order_id"], order["version"] + 1, time.time()
    db.execute("INSERT INTO pharmacy_dispensing_events(order_id,order_version,step,action,checks_json,reason,"
               "same_person,recheck_at,removal_json,actor_staff_id,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (key, version, step, action, json.dumps(checks or {}, ensure_ascii=False), reason, int(same), recheck,
                json.dumps(removal, ensure_ascii=False) if removal else None, actor, now))
    digest = order["content_digest"]
    content_version = order["content_version"]
    # Registration records who entered the prescription, before any dispensing work has begun.
    if action == "restart" or (digest is None and action != "cancel" and not registration):
        digest = order["current_digest"]
        content_version = order["current_version"]
    db.execute("UPDATE pharmacy_dispensing_orders SET step=?,status=?,version=?,updated_at=?,content_digest=?,"
               "content_version=? WHERE order_id=?", (next_step, status, version, now, digest, content_version, key))
    updated = _order(db, key)
    # The drug and disposition stay on the immutable event, identified here by event_id.
    logged = {k: v for k, v in updated["events"][-1].items() if k != "removal"}
    audit(db, actor, "pharmacy.dispensing." + action, key, {"step": order["step"], "status": order["status"]},
          {"event": logged, "step": next_step, "status": status})
    return updated


def _advance(db, order, body, ctx):
    step, action, actor = body.get("step"), body.get("action"), ctx.actor
    current = order["step"]
    if step not in STEPS:
        raise InvalidFields(["step"])
    if step == "audit" or action in ("remand", "removal") or (action == "restart" and current in ("stapling", "set")):
        require_pharmacist(db, actor, ctx.registry)
    if action == "restart":
        if not order["changed"] or step != current:
            raise ValueError("bad_transition")
        if body.get("expected_digest") != order["current_digest"]:
            raise Conflict("version_conflict")
        return _append(db, order, actor, "input", action, "input", "open")
    if action in ("remand", "removal"):
        reason = _text(body, "reason")
        if action == "removal":
            if current != "set" or step != current:
                raise ValueError("bad_transition")
            return _append(db, order, actor, step, action, "audit", "open", reason=reason, removal=_removal(db, order["patient_id"], body))
        if STEPS.index(step) > STEPS.index(current):
            raise ValueError("bad_transition")
        # A return even to stapling or assembly requires a fresh audit.
        target = STEPS[min(STEPS.index(step), STEPS.index("audit"))]
        return _append(db, order, actor, step, action, target, "open", reason=reason)
    if step == "set" and current in ("input", "packaging", "audit"):
        raise Conflict("audit_incomplete")
    if order["status"] != "open" or step != current:
        raise ValueError("bad_transition")
    if order.get("blocked_reasons") and step in ("packaging", "audit", "stapling", "set"):
        raise Conflict("unconfirmed_instruction")
    if action == "start" and not order["started"]:
        return _append(db, order, actor, step, action, current, "open")
    if action == "not_applicable" and step == "packaging":
        return _append(db, order, actor, step, action, "audit", "open", reason=_text(body, "reason"))
    if action != "done":
        raise ValueError("bad_transition")
    if step == "audit":
        same = actor in order["workers"]
        reason, when = "", None
        if same:
            if not homecare_settings.stored_value(db, SETTINGS, "pharmacy.audit.allow_same_person_exception"):
                raise Conflict("same_person_audit")
            when = body.get("recheck_at")
            if body.get("same_person") is not True or not (
                    isinstance(when, str) and len(when) == 16 and when[10] == "T"
                    and calendar_date(when[:10]) and clock_time(when[11:])):
                raise InvalidFields(["same_person", "recheck_at"])
            reason = _text(body, "reason")
        return _append(db, order, actor, step, action, "stapling", "open", checks=_checks(db, body.get("checks")),
                       same=same, reason=reason, recheck=when)
    if step == "set":
        return _append(db, order, actor, step, action, step, "ready")
    return _append(db, order, actor, step, action, STEPS[STEPS.index(step) + 1], "open")


def write(db, body, op, ctx):
    with transaction(db):
        require_actor(db, ctx.actor)
        if op == "dispensing.create":
            return {"record": _create(db, body, ctx.actor)}
        order = _order(db, record_id(body.get("id")))
        require_same_version(order, body.get("expected_version"))
        if order["status"] == "cancelled":
            raise ValueError("bad_transition")
        cancelling = op == "dispensing.cancel"
        action = body.get("action") if op == "dispensing.step" else None
        if order["voided"] and not cancelling and action != "removal":
            raise Conflict("prescription_voided")
        # A prescription correction can change the instructions without advancing the order version.
        if "expected_digest" in body and body["expected_digest"] != order["current_digest"]:
            raise Conflict("version_conflict")
        if cancelling:
            return {"record": _append(db, order, ctx.actor, order["step"], "cancel", order["step"], "cancelled",
                                      reason=_text(body, "reason"))}
        if op == "dispensing.schedule":
            return {"record": _reschedule(db, body, order, ctx.actor)}
        if action not in ("remand", "removal") and any(
                item["reason"] == "missing_target" for item in order["blocked_reasons"]):
            raise Conflict("unconfirmed_instruction")
        if order["changed"] and action not in ("restart", "remand", "removal"):
            raise Conflict("version_conflict")
        if op == "dispensing.issue":
            sheet = body.get("sheet")
            if sheet not in ("work", "set"):
                raise InvalidFields(["sheet"])
            scope = {"order_id": order["order_id"], "version": order["version"], "patient_id": order["patient_id"]}
            homecare_outputs.record_output(db, ctx.actor, "dispensing-" + sheet, scope, "print", "document", 1)
            return detail(db, body, ctx)
        return {"record": _advance(db, order, body, ctx)}
