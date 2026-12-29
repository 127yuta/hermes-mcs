"""処方提案の対象行を人が選び、反映範囲、実施確認、再評価を独立して追記する。"""
from collections import defaultdict
import json
import time

from homecare_auth import require_level
import homecare_links
import homecare_scope
from homecare_records import (InvalidFields, calendar_date, page_offset, record_id, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit, transaction
from pharmacy_receipts import local_minute
from mcs_util import payload_hash
from pharmacy_staff import PHARMACIST, require_pharmacist
from snapshot_access import table_exists

RESULTS = {"scope": ("included", "excluded", "unknown"), "use": ("used", "unused", "unknown"),
           "assessment": ("better", "same", "worse", "uncertain")}
BASIS = ("inquiry_version", "target_version", "reflection_version")
PAGE = 25

# Replacing prescription lines may reuse a position for a different drug. Even an unchanged
# position belongs to its original edition until reviewed again by a pharmacist.
_PROPOSAL_ROWS = """
SELECT i.patient_id,i.inquiry_id,i.version AS inquiry_version,i.channel,i.status,i.sent_at,i.target_drug,
       i.content,i.rationale,i.answered_at,i.answer,i.answer_source,i.reflected_scope,
       i.prescription_id,i.reflected_prescription_id,i.reflected_version,
       t.version AS target_version,r.version AS reflection_version,
       (i.status='withdrawn' OR t.voided_at IS NOT NULL OR r.voided_at IS NOT NULL) AS cancelled
FROM pharmacy_inquiries i
LEFT JOIN pharmacy_prescriptions t ON i.prescription_id=t.prescription_id AND i.patient_id=t.patient_id
LEFT JOIN pharmacy_prescriptions r ON i.reflected_prescription_id=r.prescription_id AND i.patient_id=r.patient_id
WHERE i.kind='proposal' AND i.sent_at IS NOT NULL
"""
_PROPOSALS = _PROPOSAL_ROWS + " AND i.patient_id=? "

_RECORD_ROWS = """
SELECT r.patient_id,r.record_id,r.version AS record_version,r.visit_id,v.visit_date,r.confirmed_at,
       r.guidance,r.points,r.patient_specific,(v.status='cancelled') AS cancelled
FROM pharmacy_visit_records r
JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id
WHERE r.status='confirmed'
"""
_RECORDS = _RECORD_ROWS + " AND r.patient_id=? "

_RECORD_BOUND_ROWS = """
        SELECT o.* FROM records p JOIN pharmacy_record_intervention_outcomes o
        ON o.record_id=p.record_id AND o.patient_id=p.patient_id AND o.record_version=p.record_version
        WHERE NOT p.cancelled
"""
_RECORD_LIVE = f"""
    live AS ({_RECORD_BOUND_ROWS} AND NOT EXISTS (
        SELECT 1 FROM pharmacy_record_intervention_outcomes n WHERE n.supersedes=o.outcome_id))
"""
_RECORD_PENDING = _RECORD_LIVE + """,
    reviewable AS (
        SELECT x.*,count(*) FILTER (WHERE x.kind='use' AND x.result='used' AND x.source_kind='direct')
            OVER (PARTITION BY x.record_id,x.prescription_id,x.position,x.drug_name) AS direct_count
        FROM live x WHERE x.use_id IS NULL OR EXISTS (
            SELECT 1 FROM live u WHERE u.outcome_id=x.use_id AND u.result='used' AND u.source_kind='direct')),
    round_plans AS (
        SELECT r.record_id,r.review_on,r.use_ids,json_extract(r.use_ids,'$[0]') AS anchor
        FROM records p JOIN pharmacy_record_intervention_rounds r ON r.patient_id=p.patient_id
        AND r.record_id=p.record_id AND r.record_version=p.record_version
        WHERE r.state IN ('done','partial') AND r.review_on!='' AND r.closed_on=''
        AND NOT EXISTS (SELECT 1 FROM pharmacy_record_intervention_rounds n WHERE n.supersedes=r.round_id)
        AND NOT EXISTS (
            SELECT 1 FROM json_each(r.use_ids) id WHERE NOT EXISTS (
                SELECT 1 FROM reviewable u WHERE u.record_id=r.record_id AND u.outcome_id=id.value
                AND u.kind='use' AND u.result='used' AND u.source_kind='direct'))
        AND NOT EXISTS (
            SELECT 1 FROM reviewable a WHERE a.record_id=r.record_id AND a.kind='assessment'
            AND a.use_id IN (SELECT value FROM json_each(r.use_ids))
            AND a.outcome_id NOT IN (SELECT value FROM json_each(r.excluded_assessments)))),
    pending AS (
        SELECT x.* FROM reviewable x LEFT JOIN pharmacy_prescription_lines l
        ON l.prescription_id=x.prescription_id AND l.position=x.position
        WHERE NOT EXISTS (SELECT 1 FROM reviewable a
            WHERE a.record_id=x.record_id AND a.prescription_id IS x.prescription_id
            AND a.position IS x.position AND a.drug_name=x.drug_name AND a.kind='assessment'
            AND CASE WHEN (l.line_kind='prn' OR x.direct_count>1)
                     AND x.kind='use' AND x.result='used' AND x.source_kind='direct'
                     THEN a.use_id=x.outcome_id ELSE 1 END))
"""


_BOUND_ROWS = """
        SELECT o.* FROM proposals p JOIN pharmacy_intervention_outcomes o
        ON o.inquiry_id=p.inquiry_id AND o.patient_id=p.patient_id AND o.inquiry_version=p.inquiry_version
        AND o.target_version IS p.target_version AND o.reflection_version IS p.reflection_version
        WHERE NOT p.cancelled
"""
_LIVE = f"""
    live AS ({_BOUND_ROWS} AND NOT EXISTS (
        SELECT 1 FROM pharmacy_intervention_outcomes n WHERE n.supersedes=o.outcome_id))
"""


_PENDING = _LIVE + """,
    reviewable AS (
        SELECT x.*,count(*) FILTER (WHERE x.kind='use' AND x.result='used' AND x.source_kind='direct')
            OVER (PARTITION BY x.inquiry_id,x.prescription_id,x.position) AS direct_count
        FROM live x WHERE x.use_id IS NULL OR EXISTS (
            SELECT 1 FROM live u WHERE u.outcome_id=x.use_id AND u.result='used' AND u.source_kind='direct')),
    -- A round is one reminder. All uses must still be valid, and any included assessment resolves it.
    round_plans AS (
        SELECT r.inquiry_id,r.review_on,r.use_ids,json_extract(r.use_ids,'$[0]') AS anchor
        FROM proposals p JOIN pharmacy_intervention_rounds r ON r.patient_id=p.patient_id
        AND r.inquiry_id=p.inquiry_id AND r.inquiry_version=p.inquiry_version
        WHERE r.state IN ('done','partial') AND r.review_on!='' AND r.closed_on=''
        AND NOT EXISTS (SELECT 1 FROM pharmacy_intervention_rounds n WHERE n.supersedes=r.round_id)
        AND NOT EXISTS (
            SELECT 1 FROM json_each(r.use_ids) id WHERE NOT EXISTS (
                SELECT 1 FROM reviewable u WHERE u.inquiry_id=r.inquiry_id AND u.outcome_id=id.value
                AND u.kind='use' AND u.result='used' AND u.source_kind='direct'))
        AND NOT EXISTS (
            SELECT 1 FROM reviewable a WHERE a.inquiry_id=r.inquiry_id AND a.kind='assessment'
            AND a.use_id IN (SELECT value FROM json_each(r.use_ids))
            AND a.outcome_id NOT IN (SELECT value FROM json_each(r.excluded_assessments)))),
    pending AS (
        SELECT x.* FROM reviewable x LEFT JOIN pharmacy_prescription_lines l
        ON l.prescription_id=x.prescription_id AND l.position=x.position
        WHERE NOT EXISTS (SELECT 1 FROM reviewable a
            WHERE a.inquiry_id=x.inquiry_id AND a.prescription_id IS x.prescription_id
            AND a.position IS x.position AND a.kind='assessment'
            AND CASE WHEN (l.line_kind='prn' OR x.direct_count>1)
                     AND x.kind='use' AND x.result='used' AND x.source_kind='direct'
                     THEN a.use_id=x.outcome_id ELSE 1 END))
"""


def pending_reviews(db, patients):
    """Dated items for the caller's patient scope, without loading each patient's proposal history."""
    clause, args = homecare_links.patients_clause(patients, "i.patient_id")
    rows = [dict(row) for row in db.execute(f"""
        WITH proposals AS ({_PROPOSAL_ROWS}{clause} AND i.status!='rejected'), {_PENDING},
        dates AS (
            SELECT outcome_id,review_on FROM pending WHERE review_on!=''
            UNION ALL SELECT anchor,review_on FROM round_plans)
        SELECT x.patient_id,x.outcome_id,x.version,x.inquiry_id,x.inquiry_version,NULL AS record_id,NULL AS record_version,
               min(d.review_on) AS review_on,x.prescription_id,x.position,
               x.kind='use' AND x.result='used' AND x.source_kind='direct' AS direct_use,x.observed_at
        FROM reviewable x JOIN dates d USING(outcome_id) GROUP BY x.outcome_id ORDER BY min(d.review_on),x.outcome_id""", args)]
    if table_exists(db, "pharmacy_record_intervention_outcomes") and table_exists(db, "pharmacy_record_intervention_rounds"):
        r_clause, r_args = homecare_links.patients_clause(patients, "r.patient_id")
        rows.extend(dict(row) for row in db.execute(f"""
            WITH records AS ({_RECORD_ROWS}{r_clause}), {_RECORD_PENDING},
            dates AS (
                SELECT outcome_id,review_on FROM pending WHERE review_on!=''
                UNION ALL SELECT anchor,review_on FROM round_plans)
            SELECT x.patient_id,x.outcome_id,x.version,NULL AS inquiry_id,NULL AS inquiry_version,
                   x.record_id,x.record_version,min(d.review_on) AS review_on,x.prescription_id,x.position,
                   x.kind='use' AND x.result='used' AND x.source_kind='direct' AS direct_use,x.observed_at
            FROM reviewable x JOIN dates d USING(outcome_id) GROUP BY x.outcome_id""", r_args))
        rows.sort(key=lambda row: (row["review_on"], row["record_id"] is not None, row["outcome_id"]))
    return rows


def direct_uses(db, patient):
    """Explicit uses for a patient already in scope. A quote is never another intervention."""
    return [dict(row) for row in db.execute(f"""
        WITH proposals AS ({_PROPOSALS}), {_LIVE}
        SELECT x.patient_id,x.outcome_id,x.version,x.inquiry_id,x.inquiry_version,x.prescription_id,x.position,
               x.drug_name,x.observed_at,x.precision,x.review_on,x.carryover_id,x.target_version,x.reflection_version,
               p.target_drug,p.content FROM live x JOIN proposals p USING(inquiry_id)
        WHERE x.kind='use' AND x.result='used' AND x.source_kind='direct'
        ORDER BY x.outcome_id DESC""", (record_id(patient),))]


def live_history(db, patient, start, end, *, by_use=False, include_stale=False, snapshot=None):
    """Timeline for an already scoped patient. An unknown date stays unknown even on the recording day."""
    if not calendar_date(start) or not calendar_date(end) or end < start:
        raise InvalidFields(["from", "to"])
    # Keep the actual report date. Only an explicit link to a live use moves it to that day's comparison.
    # Keep obsolete editions for review, but cancelled proposals and prescriptions belong only in history.
    # They must never inherit a drug, a route or a usage link from the new edition at that position.
    history = "SELECT x.*,0 AS stale FROM live x"
    if include_stale:
        history = """
            SELECT o.*,x.outcome_id IS NULL AS stale
            FROM proposals p JOIN pharmacy_intervention_outcomes o
              ON o.inquiry_id=p.inquiry_id AND o.patient_id=p.patient_id
            LEFT JOIN live x ON x.outcome_id=o.outcome_id
            WHERE NOT p.cancelled AND NOT EXISTS (
                SELECT 1 FROM pharmacy_intervention_outcomes n WHERE n.supersedes=o.outcome_id)"""
    anchor = "coalesce(substr(nullif(u.observed_at,''),1,10),day)" if by_use else "day"
    query = f"""
        WITH proposals AS ({_PROPOSALS}), {_LIVE}, history AS ({history}), visible AS (
        SELECT x.*,l.line_kind,l.route,l.drug_code,l.code_system,u.outcome_id IS NOT NULL AS use_valid,
               u.observed_at AS use_observed_at,u.precision AS use_precision,u.version AS use_version,
               coalesce(substr(nullif(x.observed_at,''),1,10),date(x.created_at,'unixepoch','+9 hours')) AS day
        FROM history x LEFT JOIN live u ON NOT x.stale AND u.outcome_id=x.use_id
        LEFT JOIN pharmacy_prescription_lines l ON NOT x.stale AND l.prescription_id=x.prescription_id AND l.position=x.position
        WHERE x.kind IN ('use','assessment') AND {anchor} BETWEEN ? AND ?)"""
    # Both windows share a patient revision even if one has no matching day. Never publish IDs
    # outside the window. A correction can move an assessment into or out of either window.
    if snapshot is None:
        query += " SELECT * FROM visible"
    else:
        query += """
        SELECT v.*,CASE WHEN row_number() OVER ()=1 THEN (
            SELECT json_group_array(json_array(outcome_id,stale)) FROM (
                SELECT outcome_id,stale FROM history WHERE kind IN ('use','assessment') ORDER BY outcome_id))
            END AS basis
        FROM (SELECT 1) LEFT JOIN visible v ON true"""
    rows = [dict(row) for row in db.execute(query + " ORDER BY day,observed_at,outcome_id", (record_id(patient), start, end))]
    if snapshot is not None:
        basis = next(item for row in rows if (item := row.get("basis")) is not None)
        snapshot["outcome_revision"] = payload_hash([patient, basis])
        for row in rows:
            del row["basis"]
        if rows[0]["outcome_id"] is None:
            return []
    return rows


def _open_plans(db, patient):
    return [dict(row) for row in db.execute(
        "SELECT c.patient_id,c.carryover_id,c.body,v.visit_date FROM visit_carryovers c JOIN visits v ON v.visit_id=c.from_visit_id "
        "WHERE c.patient_id=? AND v.patient_id=? AND v.status!='cancelled' AND NOT EXISTS "
        "(SELECT 1 FROM visit_carryover_results m WHERE m.carryover_id=c.carryover_id AND m.action!='carried') "
        "ORDER BY c.carryover_id", (patient, patient))]


def _lines(db, patient, ids):
    rows = defaultdict(list)
    if ids:
        for row in db.execute(
                "SELECT l.prescription_id,l.position,l.drug_name,l.dose,l.usage,l.line_kind FROM pharmacy_prescription_lines l "
                "JOIN pharmacy_prescriptions p USING(prescription_id) WHERE p.patient_id=? AND p.prescription_id "
                "IN (SELECT value FROM json_each(?)) ORDER BY l.prescription_id,l.position", (patient, json.dumps(sorted(ids)))):
            rows[row["prescription_id"]].append(dict(row))
    return rows


def _attach(db, patient, proposals):
    by_id = {p["inquiry_id"]: p for p in proposals}
    ids = {p[key] for p in proposals for key in ("prescription_id", "reflected_prescription_id") if p[key]}
    lines = _lines(db, patient, ids)
    for p in proposals:
        p.update(version=0, history=[], lines=[])
        for rx in dict.fromkeys((p["prescription_id"], p["reflected_prescription_id"])):
            if rx:
                p["lines"].extend(lines[rx])
    for row in db.execute(
            "SELECT o.*,s.name AS evaluator,n.outcome_id AS replaced_by FROM pharmacy_intervention_outcomes o "
            "JOIN staff s ON s.staff_id=o.actor LEFT JOIN pharmacy_intervention_outcomes n ON n.supersedes=o.outcome_id "
            "WHERE o.patient_id=? AND o.inquiry_id IN (SELECT value FROM json_each(?)) ORDER BY o.outcome_id",
            (patient, json.dumps(list(by_id)))):
        proposal = by_id[row["inquiry_id"]]
        stale = bool(proposal["cancelled"]) or any(row[key] != proposal[key] for key in BASIS)
        proposal["history"].append(dict(row, stale=stale))
        proposal["version"] = row["version"]
    for proposal in proposals:
        uses = {e["outcome_id"] for e in proposal["history"]
                if e["result"] == "used" and e["source_kind"] == "direct" and not e["stale"] and not e["replaced_by"]}
        for event in proposal["history"]:
            if event["use_id"] and event["use_id"] not in uses:
                event["stale"] = True


def for_prescription(db, patient, key):
    """閲覧範囲を確認済みの患者について、処方を明示した提案と観察を一括で返す。"""
    items = [dict(row) for row in db.execute(
        _PROPOSALS + " AND (i.prescription_id=? OR i.reflected_prescription_id=?)", (patient, key, key))]
    _attach(db, patient, items)
    return items


def _round_reader(ctx):
    # Check the session here, and active staff and qualifications in the list query itself.
    session = getattr(ctx, "actor_context", None) or {}
    actor = session.get("staff_id")
    if session.get("auth_method") != "session" or type(actor) is not int:
        return None, "[]"
    try:
        require_level("clinical_confirm")
    except ValueError:
        return None, "[]"
    return actor, json.dumps(list(ctx.registry.done_requires.get("pharmacy.home_visit") or (PHARMACIST,)))


def _attach_records(db, patient, records):
    by_id = {r["record_id"]: r for r in records}
    for r in records:
        summary = " / ".join(filter(None, (r.get("guidance"), r.get("points"), r.get("patient_specific"))))
        r.update(source_kind="visit_record", version=0, history=[], lines=[], summary=summary[:120])
    if not by_id or not table_exists(db, "pharmacy_record_intervention_outcomes"):
        return
    for row in db.execute(
            "SELECT o.*,s.name AS evaluator,n.outcome_id AS replaced_by FROM pharmacy_record_intervention_outcomes o "
            "JOIN staff s ON s.staff_id=o.actor LEFT JOIN pharmacy_record_intervention_outcomes n ON n.supersedes=o.outcome_id "
            "WHERE o.patient_id=? AND o.record_id IN (SELECT value FROM json_each(?)) ORDER BY o.outcome_id",
            (patient, json.dumps(list(by_id)))):
        rec = by_id[row["record_id"]]
        stale = bool(rec["cancelled"]) or row["record_version"] != rec["record_version"]
        rec["history"].append(dict(row, stale=stale))
        rec["version"] = row["version"]
    rx_ids = {e["prescription_id"] for rec in records for e in rec["history"] if e["prescription_id"]}
    lines = _lines(db, patient, rx_ids)
    for rec in records:
        seen = set()
        for event in rec["history"]:
            rx = event["prescription_id"]
            if rx and rx not in seen:
                seen.add(rx)
                rec["lines"].extend(lines[rx])
        uses = {e["outcome_id"] for e in rec["history"]
                if e["result"] == "used" and e["source_kind"] == "direct" and not e["stale"] and not e["replaced_by"]}
        for event in rec["history"]:
            if event["use_id"] and event["use_id"] not in uses:
                event["stale"] = True


def _read_records(db, params, ctx):
    """Explicitly anchored non-proposal interventions bound to confirmed visit records."""
    patient = record_id(params.get("patient"))
    args = [patient]
    where = ""
    single = "record" in params
    if single:
        ident = record_id(params["record"])
        homecare_links.require_row_patient_scope(db, "pharmacy_visit_records", "record_id", ident, ctx.allowed)
        where = " AND r.record_id=?"
        args.append(ident)
    elif params.get("all_records") != "1":
        where = " AND EXISTS (SELECT 1 FROM pharmacy_record_intervention_outcomes x WHERE x.patient_id=r.patient_id AND x.record_id=r.record_id)"
    planned_round = "EXISTS (SELECT 1 FROM round_plans rp WHERE rp.record_id=p.record_id)"
    dated = f"(EXISTS (SELECT 1 FROM reviewable x WHERE x.record_id=p.record_id AND x.review_on!='') OR {planned_round})"
    conditions = {
        "all": "1",
        "withdrawn": "p.cancelled",
        "unplanned": "NOT p.cancelled",
        "undated": "NOT p.cancelled AND NOT " + dated,
        "worse": "NOT p.cancelled AND EXISTS (SELECT 1 FROM reviewable x WHERE x.record_id=p.record_id AND x.result='worse')",
        "pending": f"""NOT p.cancelled AND
            (NOT EXISTS (SELECT 1 FROM reviewable x WHERE x.record_id=p.record_id) OR
             EXISTS (SELECT 1 FROM pending x WHERE x.record_id=p.record_id) OR {planned_round})""",
    }
    selected = params.get("filter", "all")
    condition = conditions.get(selected) if isinstance(selected, str) else None
    if not condition:
        raise ValueError("bad_request")
    previsit = params.get("planned") == "previsit"
    args.extend(_round_reader(ctx))
    plans = [] if previsit and "carryovers" not in params else _open_plans(db, patient)
    if previsit or params.get("planned") == "1" or selected == "unplanned":
        if "carryovers" in params:
            raw = params["carryovers"]
            if not isinstance(raw, str):
                raise ValueError("bad_request")
            selected_ids = {record_id(key) for key in raw.split(",")}
            plans = [plan for plan in plans if plan["carryover_id"] in selected_ids]
        linked = """EXISTS (
            SELECT 1 FROM pharmacy_record_intervention_outcomes x WHERE x.record_id=p.record_id AND x.patient_id=p.patient_id
            AND x.carryover_id IN (SELECT value FROM json_each(?))
            AND NOT EXISTS (SELECT 1 FROM pharmacy_record_intervention_outcomes n WHERE n.supersedes=x.outcome_id))"""
        if previsit:
            condition += f" AND NOT p.cancelled AND ({linked} OR {dated})"
        else:
            condition += " AND NOT p.cancelled AND " + ("NOT " if selected == "unplanned" else "") + linked
        args.append(json.dumps([item["carryover_id"] for item in plans]))
    offset = page_offset(params)
    items = [dict(row) for row in db.execute(f"""
        WITH records AS ({_RECORDS}{where}), {_RECORD_PENDING}
        SELECT p.*,count(*) OVER () AS total,
            CASE WHEN NOT p.cancelled AND EXISTS (
                SELECT 1 FROM staff s JOIN staff_qualifications q USING(staff_id)
                WHERE s.active=1 AND s.staff_id=? AND q.code IN (SELECT value FROM json_each(?)))
            THEN coalesce((SELECT max(r.round_id) FROM pharmacy_record_intervention_rounds r
                WHERE r.patient_id=p.patient_id AND r.record_id=p.record_id),0) END AS latest_round,
            (SELECT json_group_object(id.value,r.review_on) FROM round_plans r,json_each(r.use_ids) id
             WHERE r.record_id=p.record_id) AS round_dates
        FROM records p WHERE {condition}
        ORDER BY p.record_id DESC LIMIT ? OFFSET ?""", (*args, PAGE, offset))]
    count = items[0]["total"] if items else 0
    _attach_records(db, patient, items)
    for rec in items:
        latest = rec.pop("latest_round")
        if latest is not None:
            rec["round_revision"] = payload_hash([patient, "record", rec["record_id"], latest])
        dates = json.loads(rec.pop("round_dates"))
        for event in rec["history"]:
            if day := dates.get(str(event["outcome_id"])):
                event["round_review_on"] = day
    return {"items": items, "plans": plans, "count": count, "more": offset + len(items) < count,
            "history_revision": homecare_scope.ledger_version(db)}


def read(db, params, ctx):
    """Filter whole proposals before paging. Only explicitly selected lines participate in evaluation."""
    if "record" in params or params.get("source") == "record":
        if "id" in params:
            raise ValueError("bad_request")
        return _read_records(db, params, ctx)
    patient = record_id(params.get("patient"))
    args = [patient]
    where = ""
    if "id" in params:
        ident = record_id(params["id"])
        homecare_links.require_row_patient_scope(db, "pharmacy_inquiries", "inquiry_id", ident, ctx.allowed)
        where = " AND i.inquiry_id=?"
        args.append(ident)
    planned_round = "EXISTS (SELECT 1 FROM round_plans r WHERE r.inquiry_id=p.inquiry_id)"
    dated = f"(EXISTS (SELECT 1 FROM reviewable x WHERE x.inquiry_id=p.inquiry_id AND x.review_on!='') OR {planned_round})"
    conditions = {
        "all": "1",
        "withdrawn": "p.cancelled",
        "answered": "NOT p.cancelled AND p.status='sent' AND p.answered_at IS NOT NULL",
        "unplanned": "NOT p.cancelled AND p.status!='rejected'",
        "undated": "NOT p.cancelled AND p.status!='rejected' AND NOT " + dated,
        "worse": "NOT p.cancelled AND EXISTS (SELECT 1 FROM reviewable x WHERE x.inquiry_id=p.inquiry_id AND x.result='worse')",
        # A line-level assessment cannot stand in for a particular repeated or PRN use.
        # A quote or second-hand account does not create another use awaiting assessment.
        "pending": f"""NOT p.cancelled AND p.status!='rejected' AND
            (NOT EXISTS (SELECT 1 FROM reviewable x WHERE x.inquiry_id=p.inquiry_id) OR
             EXISTS (SELECT 1 FROM pending x WHERE x.inquiry_id=p.inquiry_id) OR {planned_round})""",
    }
    selected = params.get("filter", "all")
    condition = conditions.get(selected) if isinstance(selected, str) else None
    if not condition:
        raise ValueError("bad_request")
    previsit = params.get("planned") == "previsit"
    # Only handovers already shown for this visit qualify. No IDs means none, even if
    # there are open handovers from a later visit. A review date stands on its own.
    args.extend(_round_reader(ctx))
    plans = [] if previsit and "carryovers" not in params else _open_plans(db, patient)
    if previsit or params.get("planned") == "1" or selected == "unplanned":
        if "carryovers" in params:
            raw = params["carryovers"]
            if not isinstance(raw, str):
                raise ValueError("bad_request")
            selected_ids = {record_id(key) for key in raw.split(",")}
            plans = [plan for plan in plans if plan["carryover_id"] in selected_ids]
        # A changed basis requires review. Do not drop an open handover when it becomes stale.
        linked = """EXISTS (
            SELECT 1 FROM pharmacy_intervention_outcomes x WHERE x.inquiry_id=p.inquiry_id AND x.patient_id=p.patient_id
            AND x.carryover_id IN (SELECT value FROM json_each(?))
            AND NOT EXISTS (SELECT 1 FROM pharmacy_intervention_outcomes n WHERE n.supersedes=x.outcome_id))"""
        if previsit:
            condition += f" AND NOT p.cancelled AND ({linked} OR {dated})"
        else:
            condition += " AND NOT p.cancelled AND " + ("NOT " if selected == "unplanned" else "") + linked
        args.append(json.dumps([item["carryover_id"] for item in plans]))
    offset = page_offset(params)
    items = [dict(row) for row in db.execute(f"""
        WITH proposals AS ({_PROPOSALS}{where}), {_PENDING}
        SELECT p.*,count(*) OVER () AS total,
            CASE WHEN NOT p.cancelled AND EXISTS (
                SELECT 1 FROM staff s JOIN staff_qualifications q USING(staff_id)
                WHERE s.active=1 AND s.staff_id=? AND q.code IN (SELECT value FROM json_each(?)))
            THEN coalesce((SELECT max(r.round_id) FROM pharmacy_intervention_rounds r
                WHERE r.patient_id=p.patient_id AND r.inquiry_id=p.inquiry_id),0) END AS latest_round,
            (SELECT json_group_object(id.value,r.review_on) FROM round_plans r,json_each(r.use_ids) id
             WHERE r.inquiry_id=p.inquiry_id) AS round_dates
        FROM proposals p WHERE {condition}
        ORDER BY p.inquiry_id DESC LIMIT ? OFFSET ?""", (*args, PAGE, offset))]
    count = items[0]["total"] if items else 0
    _attach(db, patient, items)
    for proposal in items:
        latest = proposal.pop("latest_round")
        if latest is not None:
            proposal["round_revision"] = payload_hash([patient, proposal["inquiry_id"], latest])
        dates = json.loads(proposal.pop("round_dates"))
        for event in proposal["history"]:
            if day := dates.get(str(event["outcome_id"])):
                event["round_review_on"] = day
    by_id = {p["inquiry_id"]: p for p in items if not p["cancelled"]}
    if by_id:
        for ref in db.execute(
                "SELECT l.source_id,l.source_version,p.problem_id,p.title,p.version FROM pharmacy_problems p "
                "JOIN pharmacy_problem_links l USING(problem_id) WHERE p.patient_id=? AND l.kind='inquiry' "
                "AND l.removed_at IS NULL AND l.source_id IN (SELECT value FROM json_each(?)) ORDER BY l.link_id DESC",
                (patient, json.dumps(list(by_id)))):
            proposal = by_id[ref["source_id"]]
            if ref["source_version"] == str(proposal["inquiry_version"]):
                proposal.setdefault("problems", []).append({k: ref[k] for k in ("problem_id", "title", "version")})
    return {"items": items, "plans": plans, "count": count, "more": offset + len(items) < count,
            "history_revision": homecare_scope.ledger_version(db)}


def _clean(values, correcting, *, allow_drug_name=False):
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    assessment = values.get("kind") == "assessment"
    fields = {"informant": 100, "evidence": 1000, "item": 100, "value": 200, "unit": 40, "scale": 100, "reason": 200}
    allowed = (*fields, "kind", "result", "observed_at", "precision", "prescription_id", "position",
               "source_kind", "use_id", "review_on", *(("drug_name",) if allow_drug_name else ()))
    bad = unknown_fields(values, allowed)
    kind, result = values.get("kind"), values.get("result")
    if not isinstance(kind, str) or result not in RESULTS.get(kind, ()):
        raise InvalidFields(["kind", "result"])
    when, precision = values.get("observed_at"), values.get("precision")
    if not ((precision == "minute" and local_minute(when)) or
            (kind == "use" and ((precision == "day" and calendar_date(when)) or (precision == "unknown" and when == "")))):
        bad.append("observed_at")
    review_on = values.get("review_on", "")
    if review_on != "" and not calendar_date(review_on):
        bad.append("review_on")
    source = values.get("source_kind", "unknown")
    if source not in ("direct", "reported", "quote", "unknown"):
        bad.append("source_kind")
    required = {"informant", "evidence"}
    if assessment:
        required.add("item")
        if result != "uncertain":
            required.add("value")
    if correcting:
        required.add("reason")
    clean = {key: text_field(values, bad, key, limit, required=key in required) for key, limit in fields.items()}
    if not assessment:
        bad.extend(k for k in ("item", "value", "unit", "scale") if clean[k])
    if not correcting and clean["reason"]:
        bad.append("reason")
    if bad:
        raise InvalidFields(bad)
    return dict(clean, review_on=review_on, source_kind=source, kind=kind, result=result, observed_at=when, precision=precision)


def _write_record(db, body, ctx):
    if unknown_fields(body, ("actor", "record_id", "record_version", "patient", "expected_version",
                             "values", "carryover_id", "supersedes")):
        raise InvalidFields(["values"])
    patient, ident = record_id(body.get("patient")), record_id(body.get("record_id"))
    source = db.execute(_RECORDS + " AND r.record_id=?", (patient, ident)).fetchone()
    if source is None:
        raise InvalidFields(["record_id"])
    rec = dict(source)
    if rec["cancelled"]:
        raise Conflict("bad_transition")
    version = body.get("record_version")
    if type(version) is not int or version != rec["record_version"]:
        raise Conflict("version_conflict")
    _attach_records(db, patient, [rec])
    require_same_version(rec, body.get("expected_version"))
    previous = body.get("supersedes")
    values = body.get("values")
    fields = _clean(values, previous is not None, allow_drug_name=True)
    if fields["kind"] == "scope":
        raise InvalidFields(["kind"])
    rx, position = values.get("prescription_id"), values.get("position")
    if rx is not None or position is not None:
        rx, position = record_id(rx), record_id(position)
        line = db.execute(
            "SELECT l.drug_name FROM pharmacy_prescription_lines l JOIN pharmacy_prescriptions p USING(prescription_id) "
            "WHERE p.patient_id=? AND p.prescription_id=? AND p.voided_at IS NULL AND l.position=?",
            (patient, rx, position)).fetchone()
        if not line:
            raise InvalidFields(["position"])
        drug = line["drug_name"]
    else:
        bad = []
        drug = text_field(values, bad, "drug_name", 180, required=True)
        if bad:
            raise InvalidFields(bad)
    if previous is not None:
        previous = record_id(previous)
        old = next((row for row in rec["history"] if row["outcome_id"] == previous), None)
        if not old or old["replaced_by"] or old["kind"] != fields["kind"]:
            raise Conflict("version_conflict")
    use = values.get("use_id")
    if use is not None:
        use = record_id(use)
        linked = next((row for row in rec["history"] if row["outcome_id"] == use), None)
        if (not linked or linked["replaced_by"] or linked["stale"] or linked["source_kind"] != "direct"
                or linked["result"] != "used" or linked["prescription_id"] != rx or linked["position"] != position
                or linked["drug_name"] != drug or previous == use
                or (fields["kind"] == "assessment" and fields["observed_at"] < linked["observed_at"])
                or (fields["kind"] != "assessment" and not (
                    fields["result"] == "used" and fields["source_kind"] in ("reported", "quote")))):
            raise InvalidFields(["use_id"])
    carryover = body.get("carryover_id")
    if carryover is not None:
        carryover = record_id(carryover)
        if not any(row["carryover_id"] == carryover for row in _open_plans(db, patient)):
            raise InvalidFields(["carryover_id"])
    fields.update(record_id=ident, record_version=rec["record_version"], patient_id=patient, version=rec["version"] + 1,
                  prescription_id=rx, position=position, drug_name=drug, carryover_id=carryover,
                  supersedes=previous, use_id=use, actor=ctx.actor, created_at=time.time())
    names = ",".join(fields)
    outcome = db.execute(
        f"INSERT INTO pharmacy_record_intervention_outcomes({names}) VALUES({','.join('?' for _ in fields)})",
        tuple(fields.values())).lastrowid
    fields["outcome_id"] = outcome
    audit(db, ctx.actor, "pharmacy.outcome.record", outcome, None, fields)
    return {"record": fields}


def write(db, body, op, ctx):
    """The proposal's independent history version prevents a retry from appending twice."""
    with transaction(db):
        if (ctx.staff_id is not None and (type(ctx.staff_id) is not int or ctx.staff_id != ctx.actor)
                or "actor" in body and (type(body["actor"]) is not int or body["actor"] != ctx.actor)):
            raise ValueError("actor_required")
        require_pharmacist(db, ctx.actor, ctx.registry)
        if "record_id" in body:
            return _write_record(db, body, ctx)
        if unknown_fields(body, ("actor", "id", "patient", "expected_version", *BASIS, "values", "carryover_id", "supersedes")):
            raise InvalidFields(["values"])
        patient, ident = record_id(body.get("patient")), record_id(body.get("id"))
        source = db.execute(_PROPOSALS + " AND i.inquiry_id=?", (patient, ident)).fetchone()
        if source is None:
            raise InvalidFields(["id"])
        p = dict(source)
        if p["cancelled"]:
            raise Conflict("bad_transition")
        for key in BASIS:
            if key not in body or type(body[key]) is not type(p[key]) or body[key] != p[key]:
                raise Conflict("version_conflict")
        _attach(db, patient, [p])
        require_same_version(p, body.get("expected_version"))
        previous = body.get("supersedes")
        values = body.get("values")
        fields = _clean(values, previous is not None)
        if fields["kind"] == "scope" and not p["reflected_prescription_id"]:
            raise InvalidFields(["kind"])
        rx, position = values.get("prescription_id"), values.get("position")
        if p["prescription_id"] or p["reflected_prescription_id"]:
            rx, position = record_id(rx), record_id(position)
            line = next((line for line in p["lines"] if line["prescription_id"] == rx and line["position"] == position), None)
            if not line:
                raise InvalidFields(["position"])
            drug = line["drug_name"]
        else:
            if rx is not None or position is not None:
                raise InvalidFields(["position"])
            drug = p["target_drug"]
        if previous is not None:
            previous = record_id(previous)
            old = next((row for row in p["history"] if row["outcome_id"] == previous), None)
            if not old or old["replaced_by"] or old["kind"] != fields["kind"]:
                raise Conflict("version_conflict")
        use = values.get("use_id")
        if use is not None:
            use = record_id(use)
            linked = next((row for row in p["history"] if row["outcome_id"] == use), None)
            if (not linked or linked["replaced_by"] or linked["stale"] or linked["source_kind"] != "direct"
                    or linked["result"] != "used" or linked["prescription_id"] != rx or linked["position"] != position
                    or previous == use
                    or (fields["kind"] == "assessment" and fields["observed_at"] < linked["observed_at"])
                    or (fields["kind"] != "assessment" and not (
                        fields["result"] == "used" and fields["source_kind"] in ("reported", "quote")))):
                raise InvalidFields(["use_id"])
        carryover = body.get("carryover_id")
        if carryover is not None:
            carryover = record_id(carryover)
            if not any(row["carryover_id"] == carryover for row in _open_plans(db, patient)):
                raise InvalidFields(["carryover_id"])
        fields.update(inquiry_id=ident, patient_id=patient, version=p["version"] + 1, **{key: p[key] for key in BASIS},
                      prescription_id=rx, position=position, drug_name=drug, carryover_id=carryover,
                      supersedes=previous, use_id=use, actor=ctx.actor, created_at=time.time())
        names = ",".join(fields)
        outcome = db.execute(f"INSERT INTO pharmacy_intervention_outcomes({names}) VALUES({','.join('?' for _ in fields)})",
                             tuple(fields.values())).lastrowid
        fields["outcome_id"] = outcome
        audit(db, ctx.actor, "pharmacy.outcome.record", outcome, None, fields)
        return {"record": fields}
