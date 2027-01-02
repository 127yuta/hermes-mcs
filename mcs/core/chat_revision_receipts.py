"""Bind a local dependency review to one displaced chat occurrence, not its current replacement."""
import sqlite3
import time

from mcs_values import canonical, payload_hash, positive, strict_json, valid_hash

KIND = "chat_revision_review_v1"
REVIEWABLE = ("unanalysed", "patient_context_audit_unverified")


def ticket(pid, origin):
    """Identify an observed original without its text or any asserted facts."""
    mid, revision = origin.get("message_id"), origin.get("revision")
    if (positive(pid) and positive(mid) and positive(revision)
            and type(origin.get("source_key")) is int and origin["source_key"] == mid
            and valid_hash(origin.get("content_hash")) and valid_hash(origin.get("binding"))):
        return payload_hash([pid, mid, origin["content_hash"], revision, origin["binding"]])
    return None


def _proof(key, revision, gaps, barriers, contract):
    return {"review": key, "revision": revision, "gaps": payload_hash(sorted(gaps)), "barriers": payload_hash(sorted(barriers)),
            "local_contract": contract}


def save_tx(db, pid, origin, gap_ids, barriers, contract):
    """Commit a text-free result. The caller must first authenticate and consume the exact original."""
    key = ticket(pid, origin)
    if not db.in_transaction or not key or not gap_ids or not valid_hash(contract):
        raise ValueError("chat_revision_review_invalid")
    proof = _proof(key, origin["revision"], gap_ids, barriers, contract)
    content = canonical(proof).decode()
    meta = canonical({"identity": payload_hash([KIND, pid, origin["message_id"], proof])}).decode()
    before = db.total_changes
    cur = db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                     "VALUES(?,?,?,?,?,?)", (KIND, pid, origin["message_id"], content, meta, time.time()))
    if cur.rowcount != 1 or db.total_changes != before + 1:
        raise sqlite3.DatabaseError("chat_revision_review_unverified")


def verified(db, pid, pending, gaps, barriers):
    """A duplicate, modified, incomplete or unrelated receipt cannot release a missing version."""
    result, seen = {}, set()
    rows = db.execute("""SELECT a.message_id,a.content,a.meta,r.content_hash
        FROM main.artifacts a LEFT JOIN main.message_revisions r ON r.message_id=a.message_id
        AND r.seq=CASE WHEN json_valid(a.content) THEN json_extract(a.content,'$.revision') END
        AND r.body_state='full'
        WHERE a.kind=? AND a.project_id=?""", (KIND, pid))
    for mid, raw, meta, digest in rows:
        try:
            doc = strict_json(raw)
            key = doc.get("review") if isinstance(doc, dict) else None
            if not valid_hash(key) or key not in gaps:
                continue
            if key in seen:
                result.pop(key, None)
                continue
            seen.add(key)
            origin = pending[key]
            if (ticket(pid, origin) != key or mid != origin["message_id"] or not valid_hash(doc.get("local_contract"))
                    or digest != origin["content_hash"] or not positive(doc.get("revision"))
                    or doc != _proof(key, origin["revision"], gaps[key], barriers.get(key, ()), doc["local_contract"])):
                continue
            signature = payload_hash([KIND, pid, mid, doc])
            if strict_json(meta) != {"identity": signature}:
                continue
        except (ValueError, TypeError, RecursionError, OverflowError):
            continue
        result[key] = signature
    return result
