"""One stored answer per browser request key, so a create resent after a lost reply is stored once.

A record form keeps the key of a create whose answer never arrived and resends the same body. The key,
the op and a digest of the request are recorded in the same transaction as the create, so either both
commit or neither does; a repeat returns the first answer instead of running the create again.
A refusal from the create itself is marked ``request_key_unused``: nothing is stored under that key, so the
form may drop it. Rows older than a day are deleted before a key is looked up and by ``prune``.
"""
from __future__ import annotations

import hashlib
import json
import time

import homecare_records as records
from homecare_store import transaction

RETENTION_S = 24 * 3600
# Creates whose handler only writes this database through homecare_store.transaction, which joins the
# caller's transaction. Each op is opted in after that check; file and network work must stay outside.
OPS = frozenset({
    "allergy.create", "condition.create", "duty.create", "external-visit.create", "facility.create",
    "facility-contact.create", "handover.record", "keyperson.create", "meeting.create", "message.create",
    "notice.ack", "organization.create", "organization-contact.create", "patient.create",
    "round.create", "series.create", "staff-event.create", "task.comment", "task.create", "visit.create",
})


def _digest(op, body, staff_id):
    """The request a key stands for: op, the session's staff member and the body without the key."""
    payload = {key: value for key, value in body.items() if key != "request_key"}
    text = json.dumps([op, staff_id, payload], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def once(db, op, body, run, *, staff_id=None):
    """Run ``run(body_without_key)`` once per request key; a repeat of the same request returns its answer."""
    key = body.get("request_key")
    if op not in OPS or not isinstance(key, str) or not 16 <= len(key) <= 120 or not key.isascii():
        raise records.InvalidFields(["request_key"])
    digest = _digest(op, body, staff_id)
    with transaction(db):
        now = time.time()
        _prune(db, now)
        row = db.execute("SELECT op,digest,answer_json FROM write_requests WHERE request_key=?", (key,)).fetchone()
        if row is not None:
            if row["op"] != op or row["digest"] != digest:
                raise records.InvalidFields(["request_key"])
            return json.loads(row["answer_json"])
        try:
            answer = run({name: value for name, value in body.items() if name != "request_key"})
        except ValueError as refused:
            # The whole transaction rolls back, so the key stays unused and the browser may start over.
            refused.request_key_unused = True
            raise
        db.execute("INSERT INTO write_requests(request_key,op,digest,answer_json,at) VALUES(?,?,?,?,?)",
                   (key, op, digest, json.dumps(answer, ensure_ascii=False), now))
    return answer


def _prune(db, now):
    return db.execute("DELETE FROM write_requests WHERE at < ?", (now - RETENTION_S,)).rowcount


def prune(db, *, now=None):
    """Delete the stored answers (they may name a patient) older than the retention; returns how many went."""
    with transaction(db):
        return _prune(db, time.time() if now is None else now)
