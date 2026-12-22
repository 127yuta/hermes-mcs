"""The hash chain over output records (#453): written with each record, checked by the compliance command.

It shows an edit or removal inside the chain. Removing the newest records, or the whole chain, shows only
against a ``(count, head)`` kept from an earlier check; records from before the chain cannot be checked.
"""
from __future__ import annotations

import hashlib
import json

GENESIS = "0" * 64
_COLUMNS = "output_id, at, actor_staff_id, report, scope_json, format, fieldset, row_count"


def _digest(previous, row):
    text = json.dumps([previous, *row], ensure_ascii=False, separators=(",", ":"), default=repr)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def append(db, output_id):
    """Chain the record just written, inside the writer's transaction, so both are saved or neither is."""
    last = db.execute("SELECT entry_hash FROM output_event_chain ORDER BY output_id DESC LIMIT 1").fetchone()
    previous = last[0] if last else GENESIS
    row = db.execute(f"SELECT {_COLUMNS} FROM output_events WHERE output_id=?", (output_id,)).fetchone()
    db.execute("INSERT INTO output_event_chain VALUES(?,?,?)", (output_id, previous, _digest(previous, tuple(row))))


def verify(db, *, checkpoint=None) -> dict:
    """``ok`` with the chained ``records`` and ``head``, or the first ``output_id`` that does not match.

    ``checkpoint=(records, head)`` from an earlier run must still be in the chain."""
    links = {row[0]: (row[1], row[2]) for row in db.execute(
        "SELECT output_id, previous_hash, entry_hash FROM output_event_chain")}
    head, count, unchained, seen = GENESIS, 0, 0, set()

    def failed(problem, output_id=None):
        return {"ok": False, "records": count, "problem": problem, "output_id": output_id}

    if checkpoint is not None and checkpoint[0] == 0 and checkpoint[1] != GENESIS:
        return failed("checkpoint_changed")
    for row in db.execute(f"SELECT {_COLUMNS} FROM output_events ORDER BY output_id"):
        output_id = row[0]
        link = links.get(output_id)
        if link is None:
            if count:
                return failed("record_not_chained", output_id)
            unchained += 1
            continue
        seen.add(output_id)
        if link[0] != head or link[1] != _digest(head, tuple(row)):
            return failed("record_changed", output_id)
        head, count = link[1], count + 1
        if checkpoint is not None and count == checkpoint[0] and head != checkpoint[1]:
            return failed("checkpoint_changed", output_id)
    if set(links) - seen:
        return failed("record_missing", min(set(links) - seen))
    if checkpoint is not None and count < checkpoint[0]:
        return failed("records_missing")
    return {"ok": True, "records": count, "head": head, "unchained": unchained}
