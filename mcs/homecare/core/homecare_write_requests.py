"""One stored answer per browser request key, so a create resent after a lost reply is stored once.

A record form keeps the key of a create whose answer never arrived and resends the same body. The key,
the op and a digest of the request are recorded in the same transaction as the create, so either both
commit or neither does; a repeat returns the first answer instead of running the create again.
Document outputs retain only their event IDs. A repeat cannot return an old paper or print twice.
A refusal from the create itself is marked ``request_key_unused``: nothing is stored under that key, so the
form may drop it. Rows older than a day are deleted before a key is looked up and by ``prune``.
"""
from __future__ import annotations

import hashlib
import json
import re
import time

import homecare_links as links
import homecare_records as records
from homecare_store import Conflict, transaction

RETENTION_S = 24 * 3600
_CLOCK_SKEW_S = 5 * 60
# Creates whose handler only writes this database through homecare_store.transaction, which joins the
# caller's transaction. Each op is opted in after that check; file and network work must stay outside.
DOCUMENT_OUTPUTS = frozenset({"document.output", "document.output-bundle"})
OPS = DOCUMENT_OUTPUTS | frozenset({
    "allergy.create", "communication.confirm", "communication.record", "condition.create", "duty.create", "external-visit.create", "facility.create",
    "facility-contact.create", "handover.record", "keyperson.create", "meeting.create", "message.create",
    "notice.ack", "organization.create", "organization-contact.create", "patient.create", "received-document.record",
    "delivered-document.record",
    "round.create", "series.create", "staff-event.create", "task.comment", "task.create", "visit.create",
    "visit_carryover.add", "contact.topics",
})


def uses_key(op, body):
    """True when this op accepts a request receipt and the caller supplied one."""
    return op in OPS and body.get("request_key") is not None


def _digest(op, body, staff_id):
    """The request a key stands for: op, the session's staff member and the body without the key."""
    payload = {key: value for key, value in body.items() if key != "request_key"}
    text = json.dumps([op, staff_id, payload], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _write_answer(answer, allowed):
    """The stored row: the create's answer and the launch scope it was validated under.

    Rows written before the scope was recorded are the bare answer JSON; they expire within the
    retention, and until then they replay as before."""
    scope = None if allowed is None else sorted(int(pid) for pid in allowed)
    return json.dumps([answer, scope], ensure_ascii=False)


def _read_answer(answer_json):
    """``(answer, scope)`` of one stored row; the scope is the sentinel ``"legacy"`` for old rows."""
    parsed = json.loads(answer_json)
    if isinstance(parsed, list) and len(parsed) == 2:
        return parsed[0], parsed[1]
    return parsed, "legacy"


def once(db, op, body, run, *, staff_id=None, allowed=None, registry=None, mark_replay=False):
    """Run ``run(body_without_key)`` once per request key; a repeat of the same request returns its answer.

    The replay is the create's answer, never a re-validation: it is only returned while the viewer's
    current launch scope still covers every project the create was validated against. A scoped replay
    of a create that ran without any scope restriction cannot prove that, so it is refused instead of
    leaking the stored answer.

    For a document output we store only the event IDs. A repeated request is rejected instead of
    sending the paper again, even if it still has the same digest.

    A module's op (``<module>/<op>``) is accepted when its route declares ``dated_request_key``, which ``registry``
    knows; its handler calls this itself, with its own authorization checks."""
    dated = op in DOCUMENT_OUTPUTS or op == "contact.topics" or (registry is not None and op in registry.dated_ops)
    key = body.get("request_key")
    if ((op not in OPS and not dated) or not isinstance(key, str)
            or not 16 <= len(key) <= 120 or not key.isascii()):
        raise records.InvalidFields(["request_key"])
    if dated and not re.fullmatch(r"[0-9]{13}-[a-zA-Z0-9_-]{16,106}", key):
        raise records.InvalidFields(["request_key"])
    digest = _digest(op, body, staff_id)
    with transaction(db):
        now = time.time()
        _prune(db, now)
        row = db.execute("SELECT op,digest,answer_json FROM write_requests WHERE request_key=?", (key,)).fetchone()
        if row is not None:
            if row["op"] != op or row["digest"] != digest:
                raise records.InvalidFields(["request_key"])
            answer, scope = _read_answer(row["answer_json"])
            if scope != "legacy" and allowed is not None and (scope is None or not set(scope) <= set(allowed)):
                raise ValueError("project_not_allowed")
            if op == "patient.create" and "linked_project" in answer:
                patient = answer["record"]["patient_id"]
                links.require_patient_scope(db, patient, allowed)
                if links.patient_of(db, answer["linked_project"]) != patient:
                    raise Conflict("version_conflict")
            if op == "contact.topics":
                records.require_actor(db, body.get("actor"))
                links.require_patient_scope(db, answer["record"]["patient_id"], allowed)
            if op == "visit.create":
                links.require_patient_scope(db, answer["record"]["patient_id"], allowed)
            if op == "visit_carryover.add":
                links.require_patient_scope(db, answer["carryover"]["patient_id"], allowed)
            if op == "series.create":
                links.require_params_in_scope(db, allowed, body.get("values"))
            if op == "staff-event.create" and allowed is not None and answer.get("warnings"):
                # The original overlap warnings contain patient names. A room may still be in
                # scope after a patient has left it, even if the event or visit has since moved.
                ids = sorted({warning["visit_id"] for warning in answer["warnings"]})
                clause, args = links.scope_clause(db, allowed, "patient_id")
                visible = db.execute(
                    "SELECT count(*) FROM visits WHERE visit_id IN (SELECT value FROM json_each(?))" + clause,
                    (json.dumps(ids), *args)).fetchone()[0]
                if visible != len(ids):
                    raise ValueError("project_not_allowed")
            if op == "round.create" and allowed is not None:
                # Check the original reply, including residents skipped at creation.
                # The current round may no longer contain those visits or residents.
                record = answer["record"]
                patients = links.in_scope_patient_ids(db, allowed)
                for rows in (record["visits"], record["skipped"], record["absent"], answer["warnings"]):
                    if any(row["patient_id"] not in patients for row in rows if "patient_id" in row):
                        raise ValueError("project_not_allowed")
            if op in DOCUMENT_OUTPUTS:
                # Do not release potentially superseded or out-of-scope papers on a replay.
                raise Conflict("output_already_recorded")
            if mark_replay and isinstance(answer, dict):
                return {**answer, "replayed": True}
            return answer
        if dated:
            # Once a receipt is pruned, even a browser clock ahead by the maximum skew must
            # never make its key look new again. Existing receipts retain the full 24 hours.
            issued = int(key[:13]) / 1000
            if not now - RETENTION_S + _CLOCK_SKEW_S < issued <= now + _CLOCK_SKEW_S:
                raise records.InvalidFields(["request_key"])
        try:
            answer = run({name: value for name, value in body.items() if name != "request_key"})
        except ValueError as refused:
            # The whole transaction rolls back, so the key stays unused and the browser may start over.
            refused.request_key_unused = True
            raise
        receipt = answer
        if op in DOCUMENT_OUTPUTS:
            papers = [answer["record"]] if op == "document.output" else answer["records"]
            receipt = {"output_ids": [paper["output_id"] for paper in papers]}
        db.execute("INSERT INTO write_requests(request_key,op,digest,answer_json,at) VALUES(?,?,?,?,?)",
                   (key, op, digest, _write_answer(receipt, allowed), now))
    return answer


def _prune(db, now):
    return db.execute("DELETE FROM write_requests WHERE at < ?", (now - RETENTION_S,)).rowcount


def prune(db, *, now=None):
    """Delete the stored answers (they may name a patient) older than the retention; returns how many went."""
    with transaction(db):
        return _prune(db, time.time() if now is None else now)
