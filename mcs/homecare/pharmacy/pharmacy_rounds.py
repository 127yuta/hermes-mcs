"""実施を担当した薬剤師と対象使用回を明示して介入を追記する。入力者・担当者から補わない。"""
from __future__ import annotations

from contextlib import nullcontext
import json
import time

import homecare_records as records
from homecare_store import Conflict, audit, read_snapshot, transaction
from homecare_visits import site_today
from mcs_util import payload_hash
import pharmacy_outcomes
import pharmacy_wishes
from pharmacy_staff import require_pharmacist

STATES = ("done", "partial", "unused", "proposal", "cancelled")
CLOSURES = ("hospital", "transfer", "finished", "other")
_LISTS = ("performers", "use_ids", "excluded_assessments")


def decode(row):
    return {**row, **{key: json.loads(row[key]) for key in _LISTS}}


def _material_record(db, patient, params, ctx):
    record = records.record_id(params.get("record"))
    data = pharmacy_outcomes.read(db, {"patient": patient, "record": record}, ctx)
    if not data["items"]:
        raise Conflict("version_conflict")
    anchor, = data["items"]
    records.require_same_version({"version": anchor["record_version"]}, records.record_id(params.get("record_version")))
    if anchor["cancelled"]:
        raise Conflict("bad_transition")
    live = [r for r in anchor["history"] if not r["stale"] and not r["replaced_by"]]
    uses = [r for r in live if r["result"] == "used" and r["source_kind"] == "direct"]
    assessments = [r for r in live if r["kind"] == "assessment" and r["use_id"]]
    rows = [decode(r) for r in db.execute(
        "SELECT r.*,n.round_id AS replaced_by FROM pharmacy_record_intervention_rounds r "
        "LEFT JOIN pharmacy_record_intervention_rounds n ON n.supersedes=r.round_id "
        "WHERE r.patient_id=? AND r.record_id=? ORDER BY r.round_id DESC", (patient, record))]
    revision = rows[0]["round_id"] if rows else 0
    return dict(patient_id=patient, record_id=record, record_version=anchor["record_version"],
                history_version=anchor["version"], revision=revision,
                round_revision=payload_hash([patient, "record", record, revision]),
                uses=uses, assessments=assessments, items=rows)


def _material(db, patient, params, ctx):
    if "record" in params:
        if "inquiry" in params:
            raise records.InvalidFields(["record"])
        return _material_record(db, patient, params, ctx)
    inquiry = records.record_id(params.get("inquiry"))
    data = pharmacy_outcomes.read(db, {"patient": patient, "id": inquiry}, ctx)
    if not data["items"]:
        raise Conflict("version_conflict")
    proposal, = data["items"]
    records.require_same_version({"version": proposal["inquiry_version"]}, records.record_id(params.get("inquiry_version")))
    if proposal["cancelled"]:
        raise Conflict("bad_transition")
    live = [r for r in proposal["history"] if not r["stale"] and not r["replaced_by"]]
    uses = [r for r in live if r["result"] == "used" and r["source_kind"] == "direct"]
    assessments = [r for r in live if r["kind"] == "assessment" and r["use_id"]]
    rows = [decode(r) for r in db.execute(
        "SELECT r.*,n.round_id AS replaced_by FROM pharmacy_intervention_rounds r "
        "LEFT JOIN pharmacy_intervention_rounds n ON n.supersedes=r.round_id "
        "WHERE r.patient_id=? AND r.inquiry_id=? ORDER BY r.round_id DESC", (patient, inquiry))]
    revision = rows[0]["round_id"] if rows else 0
    return dict(patient_id=patient, inquiry_id=inquiry, inquiry_version=proposal["inquiry_version"],
                history_version=proposal["version"], revision=revision, round_revision=payload_hash([patient, inquiry, revision]),
                uses=uses, assessments=assessments, items=rows)


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    with nullcontext() if db.in_transaction else read_snapshot(db):
        pharmacy_wishes.reader(db, patient, ctx)
        return _material(db, patient, params, ctx)


def _ids(values, name):
    ids = values.get(name, [])
    if not isinstance(ids, list) or not all(type(key) is int for key in ids) or len(ids) != len(set(ids)):
        raise records.InvalidFields([name])
    return sorted(records.record_id(key) for key in ids)


def _dates(values, old, days):
    start, review, closed = (values.get(name, "") for name in ("effective_on", "review_on", "closed_on"))
    closure = values.get("closure", "")
    if (not records.calendar_date(start) or start > site_today() or old and start < old["effective_on"] or
            any(day > start for day in days)):
        raise records.InvalidFields(["effective_on"])
    if review != "" and (not records.calendar_date(review) or any(day > review for day in days)):
        raise records.InvalidFields(["review_on"])
    if (closed != "" and (not records.calendar_date(closed) or closed > start or any(day > closed for day in days)
                          or closure not in CLOSURES) or closed == "" and closure != ""):
        raise records.InvalidFields(["closed_on", "closure"])
    return dict(effective_on=start, implemented_on=next(iter(days), ""), review_on=review, closed_on=closed, closure=closure)


def _selection(values, data, old):
    state = values.get("state")
    uses = _ids(values, "use_ids")
    allowed_states = tuple(s for s in STATES if s != "proposal") if "record_id" in data else STATES
    if state not in allowed_states or state == "cancelled" and not old:
        raise records.InvalidFields(["state"])
    if state == "cancelled":
        uses = old["use_ids"]
    elif bool(uses) != (state in ("done", "partial")):
        raise records.InvalidFields(["use_ids"])
    if old and bool(old["use_ids"]) and state in ("proposal", "unused"):
        raise records.InvalidFields(["state"])
    selected = {r["outcome_id"]: r for r in data["uses"] if r["outcome_id"] in uses}
    if len(selected) != len(uses):
        raise Conflict("version_conflict")
    days = {r["observed_at"][:10] for r in selected.values()}
    if len(days) > 1:
        raise records.InvalidFields(["use_ids"])
    dates = _dates(values, old, days)
    starts = {row["round_id"]: row["effective_on"] for row in data["items"]}
    # A correction releases a use on its effective day, not on the original implementation day.
    for row in data["items"]:
        if old and row["round_id"] == old["round_id"]:
            continue
        if row["replaced_by"] and starts[row["replaced_by"]] <= max(dates["effective_on"], row["effective_on"]):
            continue
        if set(uses).intersection(row["use_ids"]) or not uses and row["state"] in ("unused", "proposal"):
            raise Conflict("version_conflict")
    excluded = _ids(values, "excluded_assessments")
    if not set(excluded) <= {a["outcome_id"] for a in data["assessments"] if a["use_id"] in uses}:
        raise Conflict("version_conflict")
    return dict(state=state, use_ids=uses, excluded_assessments=excluded, **dates)


def _fields(db, ctx, body, data):
    records.require_same_version({"version": data["revision"]}, body.get("expected_version"))
    records.require_same_version({"version": data["history_version"]}, body.get("history_version"))
    previous = body.get("supersedes")
    old = None
    if previous is not None:
        previous = records.record_id(previous)
        old = next((r for r in data["items"] if r["round_id"] == previous and not r["replaced_by"]), None)
        if not old or old["state"] == "cancelled":
            raise Conflict("version_conflict")
    values = body.get("values")
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, (*_LISTS, "effective_on", "state", "purpose", "review_on", "closed_on", "closure", "reason"))
    purpose = records.text_field(values, bad, "purpose", 300, required=True)
    reason = records.text_field(values, bad, "reason", 300, required=bool(old or values.get("excluded_assessments")))
    performers = _ids(values, "performers")
    if not performers:
        bad.append("performers")
    if bad:
        raise records.InvalidFields(bad)
    for staff in performers:
        require_pharmacist(db, staff, ctx.registry)
    selection = _selection(values, data, old)
    if selection["state"] == "cancelled" and performers != old["performers"]:
        raise records.InvalidFields(["performers"])
    anchor_keys = ("patient_id", "record_id", "record_version", "history_version") if "record_id" in data else (
        "patient_id", "inquiry_id", "inquiry_version", "history_version")
    fields = {k: data[k] for k in anchor_keys}
    fields.update(selection, supersedes=previous, version=old["version"] + 1 if old else 1, performers=performers,
                  purpose=purpose, reason=reason, actor=ctx.actor, created_at=time.time())
    return fields


def write(db, body, op, ctx):
    with transaction(db):
        patient = pharmacy_wishes.writer(db, body, ctx)
        allowed = (("patient", "actor", "record", "record_version", "history_version", "expected_version", "supersedes", "values")
                   if "record" in body else
                   ("patient", "actor", "inquiry", "inquiry_version", "history_version", "expected_version", "supersedes", "values"))
        if records.unknown_fields(body, allowed):
            raise records.InvalidFields(["values"])
        fields = _fields(db, ctx, body, _material(db, patient, body, ctx))
        table = "pharmacy_record_intervention_rounds" if "record_id" in fields else "pharmacy_intervention_rounds"
        args = [json.dumps(v) if k in _LISTS else v for k, v in fields.items()]
        ident = db.execute(f"INSERT INTO {table}({','.join(fields)}) "
                           f"VALUES({','.join('?' for _ in fields)})", args).lastrowid
        audit(db, ctx.actor, "pharmacy.round.record", ident, None, fields)
        return {"record": dict(fields, round_id=ident)}
