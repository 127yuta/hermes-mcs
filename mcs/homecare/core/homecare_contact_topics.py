"""同一患者・同一窓口の未解決用件。相手の名前、代表番号、自由記載からは結合しない。"""
from __future__ import annotations

import hashlib
import json

import homecare_contacts as contacts
from homecare_modules import read_hook
import homecare_notices as notices
import homecare_records as records
from homecare_store import Conflict
import homecare_visits as visits

PAGE = 25
LIMIT = 10


def _stamp(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _recipient_version(db, patient, recipient, today):
    """A rename, reassignment, or change back to an earlier number invalidates a selection."""
    kind, ident = recipient["kind"], recipient["id"]
    if kind == "patient":
        revisions = db.execute("SELECT version FROM patients WHERE patient_id=?", (patient,))
    elif kind == "keyperson":
        revisions = db.execute("SELECT version FROM patient_keypersons WHERE patient_id=? AND keyperson_id=?",
                               (patient, ident))
    elif kind == "organization":
        revisions = db.execute(
            "SELECT c.version,o.version,r.link_id,r.version FROM organization_contacts c "
            "JOIN organizations o USING(organization_id) JOIN patient_organizations r USING(organization_id) "
            "WHERE c.contact_id=? AND r.patient_id=? AND r.started_on<=? AND (r.ended_on IS NULL OR r.ended_on>=?) "
            "ORDER BY r.link_id", (ident, patient, today, today))
    else:
        revisions = db.execute(
            "SELECT c.version,f.version,r.residency_id,r.version FROM facility_contacts c "
            "JOIN facilities f USING(facility_id) JOIN patient_residencies r USING(facility_id) "
            "WHERE c.contact_id=? AND r.patient_id=? AND r.started_on<=? AND (r.ended_on IS NULL OR r.ended_on>=?) "
            "ORDER BY r.residency_id", (ident, patient, today, today))
    return _stamp(patient, recipient, [tuple(row) for row in revisions])


def _person(db, patient, params, today):
    kind, ident = params.get("recipient_kind"), records.record_id(params.get("recipient_id"))
    person = next((r for r in contacts.recipients(db, patient, today=today)
                   if (r["kind"], r["id"]) == (kind, ident)), None)
    if not person:
        raise Conflict("version_conflict")
    return person, _recipient_version(db, patient, person, today)


def _carryovers(db, patient):
    """A handover is never matched by its wording. A new mark or a moved visit changes its version."""
    return {r["carryover_id"]: dict(r) for r in db.execute(
        "SELECT c.carryover_id,c.body,v.visit_date,v.version||':'||COALESCE(m.mark_id,0) AS source_version "
        "FROM visit_carryovers c JOIN visits v ON v.visit_id=c.from_visit_id AND v.patient_id=c.patient_id "
        "LEFT JOIN visit_carryover_marks m ON m.mark_id=(SELECT MAX(mark_id) FROM visit_carryover_marks "
        "WHERE carryover_id=c.carryover_id) WHERE c.patient_id=? AND v.status!='cancelled' "
        "AND COALESCE(m.action,'') NOT IN ('checked','withdrawn') ORDER BY c.carryover_id", (patient,))}


def _inquiries(db, registry, patient, ids):
    if not ids:
        return {}
    for module in registry.modules:
        hook = getattr(module.api, "inquiries_for_contacts", None)
        if hook is not None:
            return read_hook(hook, db, patient, ids)
    return None


def _notices(db, registry, patient, rows, today):
    keys = {r["notice_key"] for r in rows if r["notice_key"]}
    if not keys:
        return {}, False
    failed = []
    active = {key: row for row in notices.compute(db, registry, today, unavailable=failed)
              if row["patient_id"] == patient for key in notices.answered_ids(row) if key in keys}
    return active, bool(failed)


def _candidates(db, registry, patient, person, today):
    waiting = contacts._waiting(db, {patient})
    eligible = [row for row in waiting if row["recipient_kind"] == person["kind"] and row["recipient_id"] == person["id"]
                and row["purpose"] != "core.previsit" and row["purpose"] in registry.contact_purposes]
    inquiries = _inquiries(db, registry, patient, {row["inquiry_id"] for row in eligible if row["inquiry_id"]})
    live, partial = _notices(db, registry, patient, eligible, today)
    epochs = dict(db.execute("SELECT thread_id,MAX(contact_id) FROM contact_logs WHERE patient_id=? GROUP BY thread_id",
                             (patient,)))
    items = {}
    for row in eligible:
        inquiry = (inquiries or {}).get(row["inquiry_id"])
        notice = live.get(row["notice_key"])
        if (row["inquiry_id"] and not inquiry) or (row["notice_key"] and not notice):
            partial = True
            continue
        # The epoch includes a reversal, even if it restores the previously shown tail.
        row["source_stamp"] = _stamp(epochs[row["thread_id"]], row["notice_key"], notice, inquiry)
        row["inquiry"] = inquiry
        row["notice"] = notice
        items[row["thread_id"]] = row
    return items, partial or inquiries is None


def _summary(row, registry, today, names):
    return {"thread_id": row["thread_id"], "after": row["contact_id"], "source_stamp": row["source_stamp"],
            "purpose_label": registry.contact_purposes[row["purpose"]].label, "result_label": contacts.RESULTS[row["result"]],
            "due_date": row["due_date"], "due_time": row["due_time"], "contacted_at": row["contacted_at"],
            "next_staff_id": row["next_staff_id"], "next_staff_name": names.get(row["next_staff_id"], ""),
            "state": "undated" if not row["due_date"] else "due" if row["due_date"] <= today else "waiting",
            "subject": (row["inquiry"] or {}).get("target_drug") or (row["notice"] or {}).get("label") or row["memo"][:60]}


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    today = visits.site_today()
    person, version = _person(db, patient, params, today)
    rows, partial = _candidates(db, ctx.registry, patient, person, today)
    names = contacts._staff_names(db)
    if "thread" in params or "after" in params:
        row = rows.get(records.record_id(params.get("thread")))
        if row is None or row["contact_id"] != records.record_id(params.get("after")):
            raise Conflict("version_conflict")
        notice = row["notice"]
        return {"recipient_version": version, "source_stamp": row["source_stamp"],
                "contact": contacts._shown(row, ctx.registry, names), "inquiry": row["inquiry"],
                "notice": {k: notice[k] for k in ("label", "key", "detail") if k in notice} if notice else None}
    offset = records.page_offset(params)
    selected = params.get("selected", "")
    if not isinstance(selected, str) or len(selected) > LIMIT * 21 or selected.count(",") >= LIMIT:
        raise ValueError("bad_request")
    ids = [records.record_id(item) for item in selected.split(",")] if selected else []
    page = list(rows.values())[offset:offset + PAGE]
    carryovers = _carryovers(db, patient)
    return {"recipient": person, "recipient_version": version, "state": "partial" if partial else "ok",
            "items": [_summary(row, ctx.registry, today, names) for row in page],
            "selected": [_summary(rows[key], ctx.registry, today, names) for key in ids if key in rows],
            "more": offset + PAGE < len(rows), "carryovers": list(carryovers.values())}
