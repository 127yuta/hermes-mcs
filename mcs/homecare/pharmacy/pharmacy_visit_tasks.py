"""訪問の用件と自己負担金の回収。訪問の実施、保険請求、入金の記録を独立に扱う。"""
import time

import homecare_links as links
import homecare_records as records
import homecare_scope as scope
import homecare_store as store
import homecare_visit_map as visit_map
import homecare_visits as visits
import pharmacy_care_reviews as insurance
from pharmacy_preparation import attach_preparation as attach_preparation

# The original ledger also records payments and pickups against "その他の訪問".
INCLUDE_CORE_OTHER = True
COLLECTION_ONLY = ("pharmacy.task.collection", "pharmacy.task.bereavement")
COLLECTIONS = ("none", "pending", "waiting", "collected", "waived")
OPEN_COLLECTIONS = ("pending", "waiting")
METHODS = ("", "cash", "transfer", "debit", "cashless", "other")
TASKS = ("none", "pending", "done")
CLAIMS = ("none", "pending", "submitted")
FIELDS = ("collection", "method", "amount_yen", "service_on", "prescription", "paperwork", "claim")
_PAYMENT = ("collection", "method", "amount_yen", "service_on")
_MARKS = ("collection", "prescription", "paperwork", "claim")


def _task_kinds():
    from pharmacy_module import MODULE  # the declaration imports this module through its api
    return visits.task_kinds(MODULE)


def _current(visit, latest, kinds):
    """Keep an earlier pharmacy task available to settle through the pharmacy's own routes."""
    if visit["visit_id"] in latest:
        return latest[visit["visit_id"]]
    if visit["kind"] not in kinds:
        raise ValueError("invalid_visit_kind")
    return {"collection": "pending" if visit["kind"] in COLLECTION_ONLY else "none", "method": "",
            "amount_yen": None, "service_on": "", "prescription": "none", "paperwork": "none", "claim": "none"}


def _latest(db, ids):
    if not ids:
        return {}
    marks, args = store.in_values(ids)
    return {row["visit_id"]: dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_visit_tasks WHERE task_revision IN "
        f"(SELECT MAX(task_revision) FROM pharmacy_visit_tasks WHERE visit_id IN ({marks}) GROUP BY visit_id)", args)}


def _status(visit, tasks, rows):
    day = tasks["service_on"] or visit["visit_date"]
    return {**{key: tasks[key] for key in FIELDS}, "billing": insurance.flags(rows, day)}


def attach(db, items):
    """Enrich only the visits the caller has already authorized. No certificate or bank details on cards."""
    latest = _latest(db, [v["visit_id"] for v in items])
    kinds = _task_kinds()
    reviews = insurance.histories(db, {v["patient_id"] for v in items})
    for visit in items:
        tasks = _current(visit, latest, kinds)
        visit["visit_tasks"] = _status(visit, tasks, reviews[visit["patient_id"]])


def history(db, visit_id):
    """The timeline is requested for one row, never embedded in the daily schedule."""
    return [dict(row) for row in db.execute(
        "SELECT t.*,s.name AS actor_name FROM pharmacy_visit_tasks t JOIN staff s ON s.staff_id=t.actor_staff_id "
        "WHERE t.visit_id=? ORDER BY t.task_revision DESC", (visit_id,))]


def _open_total(items):
    """What the whole filtered list still has to collect. A missing amount is counted, never read as zero."""
    due = [v["visit_tasks"]["amount_yen"] for v in items if v["visit_tasks"]["collection"] in OPEN_COLLECTIONS]
    return {"count": len(items), "collections": len(due), "amount_yen": sum(yen for yen in due if yen is not None),
            "without_amount": due.count(None)}


def outstanding(db, params, *, allowed):
    """Open work through a date, including past visits. Apply every filter before totals and paging."""
    day = params.get("through")
    group = params.get("task", "all")
    actor = records.record_id(params["actor"]) if params.get("actor") is not None else None
    staff = params.get("staff", "all")
    method = params.get("method") or ""
    if (not records.calendar_date(day) or method not in METHODS
            or group not in ("all", "collection", "prescription", "paperwork", "claim", "hold")
            or method and group not in ("all", "collection")):
        raise ValueError("bad_request")
    patients = links.compose_scope(links.in_scope_patient_ids(db, allowed),
                                   scope.visit_filter(db, params.get("scope", "all"), actor=actor))
    where, args = links.patients_clause(patients, "v.patient_id")
    if staff == "none":
        where += " AND v.staff_id IS NULL"
    elif staff != "all":
        where += " AND v.staff_id=?"
        args += (records.record_id(staff),)
    if group in ("all", "collection", "hold"):
        # A collection-only appointment starts as pending even if no amount was entered.
        condition = "(t.collection IN ('pending','waiting') OR (t.task_revision IS NULL AND v.kind IN (?,?)))"
        args += COLLECTION_ONLY
        if method:
            condition += " AND t.method=?"
            args += (method,)
        elif group != "collection":
            condition += " OR t.prescription='pending' OR t.paperwork='pending' OR t.claim='pending'"
    else:
        condition = {"prescription": "t.prescription='pending'", "paperwork": "t.paperwork='pending'",
                     "claim": "t.claim='pending'"}[group]
    items = [dict(row) for row in db.execute(
        "SELECT v.visit_id,v.patient_id,v.kind,v.status,v.visit_date,v.start_time,v.staff_id,v.version,"
        "p.name AS patient_name,s.name AS staff_name FROM visits v JOIN patients p USING(patient_id) "
        "LEFT JOIN staff s ON s.staff_id=v.staff_id LEFT JOIN pharmacy_visit_tasks t ON t.task_revision=("
        "SELECT MAX(task_revision) FROM pharmacy_visit_tasks WHERE visit_id=v.visit_id) "
        f"WHERE v.visit_date<=? AND v.status!='cancelled' {where} AND ({condition}) "
        "ORDER BY v.visit_date,v.start_time IS NULL,v.start_time,v.visit_id", (day, *args))]
    # A hold depends on the service day and the reviewed proofs, so it is decided here and not in SQL.
    attach(db, items)
    if group == "hold":
        items = [visit for visit in items if visit["visit_tasks"]["billing"]["no_claim"]]
    page = records.page(lambda limit, offset: items[offset:offset + limit], params, size=40)
    # Do not silently skip rows when somebody else settles, moves or releases an item while
    # the operator pages through the list.
    return {**page, "totals": _open_total(items),
            "history_revision": visit_map.version([(visit["visit_id"], visit["version"]) for visit in items])}


def _checked(visit, old, values):
    if not isinstance(values, dict) or records.unknown_fields(values, FIELDS):
        raise records.InvalidFields(["values"])
    row = {k: values.get(k, old[k]) for k in FIELDS}
    bad = [key for key, choices in (("collection", COLLECTIONS), ("method", METHODS), ("prescription", TASKS),
                                   ("paperwork", TASKS), ("claim", CLAIMS)) if row[key] not in choices]
    if visit["status"] == "cancelled":
        bad.append("status")
    if row["collection"] == "none" and (row["method"] or row["amount_yen"] is not None or row["service_on"]):
        bad.append("collection")
    if row["collection"] in ("waiting", "collected") and not row["method"]:
        bad.append("method")
    if row["amount_yen"] is not None and (type(row["amount_yen"]) is not int or not 1 <= row["amount_yen"] <= 99999999):
        bad.append("amount_yen")
    if row["service_on"] != "" and (visit["kind"] not in COLLECTION_ONLY or not records.calendar_date(row["service_on"])
                                    or row["service_on"] > visit["visit_date"]):
        bad.append("service_on")
    if visit["kind"] in COLLECTION_ONLY:
        if row["collection"] == "none":
            bad.append("collection")
        if row["prescription"] != "none" or row["paperwork"] != "none":
            bad.append("prescription")
    if row["claim"] != "none" and (visits.is_errand(visit["kind"]) or row["claim"] == "submitted" and visit["status"] != "done"):
        bad.append("claim")
    if bad:
        raise records.InvalidFields(bad)
    return row


def _save_tx(db, visit, values, *, actor, creating=False, expected_review=None):
    vid = visit["visit_id"]
    kinds = _task_kinds()
    previous = _current(visit, _latest(db, [vid]), kinds)
    tasks = _checked(visit, previous, values)
    if visit["kind"] not in kinds and any(previous[k] == "none" and tasks[k] != "none" for k in _MARKS):
        raise ValueError("invalid_visit_kind")
    reviews = insurance.histories(db, [visit["patient_id"]])[visit["patient_id"]]
    current = _status(visit, tasks, reviews)
    gate = current["billing"]
    # A planned stop, including a route batch, is never proof of payment. Receipt and claim
    # confirmations are separate updates to an existing visit and bind the insurance review.
    received = tasks["collection"] in ("waiting", "collected") and any(tasks[k] != previous[k] for k in _PAYMENT)
    submitted = tasks["claim"] == "submitted" and previous["claim"] != "submitted"
    if received or submitted:
        if gate["no_claim"] or gate["collection_hold"]:
            raise ValueError("billing_on_hold")
        if creating or type(expected_review) is not int or expected_review != gate["revision"]:
            raise store.Conflict("version_conflict")
    if all(tasks[key] == previous[key] for key in FIELDS):
        return current
    now = time.time()
    if not creating:
        visits.touch_tx(db, vid, visit["version"], now)
    revision = db.execute(
        f"INSERT INTO pharmacy_visit_tasks(visit_id,{','.join(FIELDS)},actor_staff_id,at) "
        f"VALUES(?,{','.join('?' * len(FIELDS))},?,?)",
        (vid, *(tasks[k] for k in FIELDS), actor, now)).lastrowid
    # Only a real touch can bridge two visit versions. Initial tasks at creation never advance the visit.
    before = {"revision": previous.get("task_revision")}
    after = {"revision": revision, "patient_id": visit["patient_id"]}
    if not creating:
        before["version"] = visit["version"]
        after["version"] = visit["version"] + 1
    store.audit(db, actor, "pharmacy.visit-tasks.save", vid, before, after)
    return current


def at_creation(db, visit, values, *, actor):
    """Inside visit.create's scope check, optimistic day check and optional idempotency transaction."""
    return _save_tx(db, visit, values, actor=actor, creating=True)


def save(db, visit_id, values, *, actor, expected_version, expected_review):
    # A clerk can record a payment against a completed visit without editing any clinical fields.
    with store.transaction(db):
        records.require_write_target(db, actor, "visit", visit_id)
        visit = visits.visit(db, visit_id)
        records.require_same_version(visit, expected_version)
        tasks = _save_tx(db, visit, values, actor=actor, expected_review=expected_review)
        return {"visit_id": visit_id, "visit_tasks": tasks, "version": visits.visit(db, visit_id)["version"]}


def before_change(db, before, after, *, enabled=True):
    """Do not silently change the subject of a recorded receipt or claim when moving/cancelling a visit."""
    if all(before[k] == after[k] for k in ("kind", "status", "visit_date")):
        return
    if not enabled and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pharmacy_visit_tasks'").fetchone():
        return
    saved = _latest(db, [before["visit_id"]]).get(before["visit_id"])
    if not saved:
        return
    if (saved["claim"] == "submitted" or saved["collection"] in ("waiting", "collected")) and (
            before["kind"] != after["kind"] or before["visit_date"] != after["visit_date"]
            or after["status"] == "cancelled" or saved["claim"] == "submitted" and after["status"] != "done"):
        raise ValueError("visit_settled")
    if before["kind"] != after["kind"] and after["kind"] not in _task_kinds() and any(
            saved[k] == "pending" for k in _MARKS):
        raise records.InvalidFields(["kind"])
    if after["status"] != "cancelled":
        _checked(after, saved, {})
