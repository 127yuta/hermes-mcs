"""File intake from external systems (#632).

Batches record what arrived exactly once by content hash; records are what is inside, keyed so the same
record arriving in another file is never reflected twice. Parsing happens outside the ledger transaction;
oversized, unreadable or malformed files change nothing but their own held batch row. File contents are
never written to logs, errors or notices."""
from __future__ import annotations

import hashlib
import json
import time

import homecare_external_ids
from homecare_records import record_id
from homecare_store import Conflict, audit, transaction


DEFAULT_LIMITS = {"max_bytes": 20 * 1024 * 1024, "max_records": 5000, "extensions": ()}


def _hash(content):
    return hashlib.sha256(content).hexdigest()


def intake_file(db, source, filename, content, parse, *, limits=None, actor):
    """Accept one file from ``source``. ``parse(content)`` returns a list of record dicts
    (record_key required; external_number, name, kana, birth_date, payload optional) or raises.

    Idempotent on (source, content hash): a re-sent file returns the first answer and adds nothing.
    The batch row is one transaction with its record rows; nothing else in the ledger is touched."""
    require_actor_or_system(actor)
    limits = {**DEFAULT_LIMITS, **(limits or {})}
    if not isinstance(content, (bytes, bytearray)):
        raise ValueError("bad_request")
    content = bytes(content)
    digest = _hash(content)
    with transaction(db):
        prior = db.execute("SELECT * FROM import_batches WHERE source=? AND content_hash=?",
                           (source, digest)).fetchone()
        if prior is not None:
            return dict(prior)
    now = time.time()
    if len(content) > limits["max_bytes"]:
        return _hold(db, source, filename, digest, len(content), now, "too_large", actor)
    if limits["extensions"] and not any(str(filename).endswith(one) for one in limits["extensions"]):
        return _hold(db, source, filename, digest, len(content), now, "bad_extension", actor)
    try:
        rows = parse(content)  # outside any transaction: a slow parser never holds the writer lock
    except Exception:
        return _hold(db, source, filename, digest, len(content), now, "unparseable", actor, invalid=True)
    if not isinstance(rows, list) or any(type(row) is not dict or not str(row.get("record_key") or "").strip()
                                         for row in rows):
        return _hold(db, source, filename, digest, len(content), now, "malformed_records", actor, invalid=True)
    if len(rows) > limits["max_records"]:
        return _hold(db, source, filename, digest, len(content), now, "too_many_records", actor)
    with transaction(db):
        cur = db.execute("""INSERT INTO import_batches
            (source,filename,content_hash,byte_size,parser,record_count,duplicate_count,state,hold_reason,received_at)
            VALUES(?,?,?,?,?,?,0,'parsed','',?)""",
            (source, str(filename or "")[:200], digest, len(content),
             str(getattr(parse, "importer_code", "") or "")[:80], len(rows), now))
        batch_id = cur.lastrowid
        duplicates = 0
        for row in rows:
            key = str(row["record_key"]).strip()[:120]
            number = str(row.get("external_number") or "")[:60]
            exists = db.execute("SELECT 1 FROM import_records WHERE source=? AND record_key=?",
                                (source, key)).fetchone()
            if exists is not None:
                duplicates += 1
                continue
            bound = homecare_external_ids._active_links(db, source=source, number=number) if number else []
            state = "ready" if bound else "unmatched"
            patient_id = bound[0]["patient_id"] if bound else None
            db.execute("""INSERT INTO import_records
                (batch_id,source,record_key,external_number,clue_name,clue_kana,clue_birth_date,payload_json,
                 state,patient_id,note,version,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,'',1,?,?)""",
                (batch_id, source, key, number, str(row.get("name") or "")[:60], str(row.get("kana") or "")[:60],
                 row.get("birth_date") or None,
                 json.dumps(row.get("payload") or {}, ensure_ascii=False, sort_keys=True),
                 state, patient_id, now, now))
        if duplicates:
            db.execute("UPDATE import_batches SET duplicate_count=? WHERE batch_id=?", (duplicates, batch_id))
        batch = dict(db.execute("SELECT * FROM import_batches WHERE batch_id=?", (batch_id,)).fetchone())
        batch["duplicates"] = duplicates
        return batch


def _hold(db, source, filename, digest, size, now, reason, actor, invalid=False):
    """A file outside the limits or one that cannot be parsed: the batch row is the whole truth of it —
    no record rows, no module data, and the content itself is never copied anywhere."""
    with transaction(db):
        prior = db.execute("SELECT * FROM import_batches WHERE source=? AND content_hash=?",
                           (source, digest)).fetchone()
        if prior is not None:
            return dict(prior)
        cur = db.execute("""INSERT INTO import_batches
            (source,filename,content_hash,byte_size,parser,record_count,duplicate_count,state,hold_reason,received_at)
            VALUES(?,?,?,?,'',0,0,?,?,?)""",
            (source, str(filename or "")[:200], digest, size,
             "invalid" if invalid else "held", reason, now))
        row = dict(db.execute("SELECT * FROM import_batches WHERE batch_id=?", (cur.lastrowid,)).fetchone())
        audit(db, actor, "import-batch.hold", row["batch_id"], None,
              {"source": source, "state": row["state"], "hold_reason": reason})
        return row


def require_actor_or_system(actor):
    if type(actor) is not int:
        raise ValueError("actor_required")


def on_link_resolved(db, patient_id, source, external_number, *, actor):
    """A staff member bound this number (#634): the records waiting for it become ready exactly once.
    Never re-opens anything reflected or refused."""
    require_actor_or_system(actor)
    now = time.time()
    with transaction(db):
        rows = db.execute("""SELECT record_id FROM import_records
            WHERE source=? AND external_number=? AND state='unmatched'""", (source, external_number)).fetchall()
        for row in rows:
            db.execute("UPDATE import_records SET state='ready',patient_id=?,version=version+1,updated_at=? WHERE record_id=?",
                       (patient_id, now, row["record_id"]))
        return len(rows)


def transition(db, record, target, *, actor, note=""):
    """Versioned record transitions for the reflector (#688): ready→reflected / ready→unimportable.
    Records never move backwards, and a reflected record is final."""
    require_actor_or_system(actor)
    record_id_value = record_id(record)
    allowed = {"ready": {"reflected", "unimportable"}, "unmatched": {"unimportable"}}
    now = time.time()
    with transaction(db):
        row = db.execute("SELECT * FROM import_records WHERE record_id=?", (record_id_value,)).fetchone()
        if row is None:
            raise Conflict("not_found")
        if target not in allowed.get(row["state"], set()):
            raise Conflict("bad_transition")
        before = dict(row)
        db.execute("UPDATE import_records SET state=?,note=?,version=version+1,updated_at=? WHERE record_id=?",
                   (target, str(note or "")[:200], now, record_id_value))
        after = dict(db.execute("SELECT * FROM import_records WHERE record_id=?", (record_id_value,)).fetchone())
        audit(db, actor, "import-record.transition", record_id_value, before, after)
        return after


def due(db, source=None):
    """Records ready to reflect, oldest first — what #688 picks up."""
    filters, params = ["state='ready'"], []
    if source is not None:
        filters.append("source=?")
        params.append(source)
    return [dict(row) for row in db.execute(
        f"SELECT * FROM import_records WHERE {' AND '.join(filters)} ORDER BY record_id", params)]


def status(db):
    """The office's intake overview: per source the last receipt, the holds and the record states."""
    sources = {}
    for row in db.execute("""SELECT source,max(received_at) AS last_received,
            sum(state='held') AS held, sum(state='invalid') AS invalid, count(*) AS batches
            FROM import_batches GROUP BY source ORDER BY source"""):
        sources[row["source"]] = {"source": row["source"], "last_received": row["last_received"],
                                  "held_batches": row["held"], "invalid_batches": row["invalid"],
                                  "batches": row["batches"],
                                  "hold_reasons": [dict(one) for one in db.execute(
                                      "SELECT batch_id,filename,state,hold_reason,received_at FROM import_batches"
                                      " WHERE source=? AND state IN ('held','invalid') ORDER BY batch_id DESC LIMIT 5",
                                      (row["source"],))]}
    for row in db.execute("SELECT source,state,count(*) AS n FROM import_records GROUP BY source,state"):
        sources.setdefault(row["source"], {"source": row["source"], "last_received": None, "held_batches": 0,
                                           "invalid_batches": 0, "batches": 0, "hold_reasons": []})
        sources[row["source"]].setdefault("records", {})[row["state"]] = row["n"]
    for one in sources.values():
        one.setdefault("records", {})
    return {"sources": sorted(sources.values(), key=lambda one: one["source"]),
            "unmatched_total": db.execute("SELECT count(*) FROM import_records WHERE state='unmatched'").fetchone()[0]}
