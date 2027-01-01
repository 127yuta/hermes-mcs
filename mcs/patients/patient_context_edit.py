"""Identify revised posts shared with the published overview, without storing a timer or a copy."""
import json

from mcs_values import valid_hash
import patient_context_plan as plan
import patient_context_quota as quota
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state


def corrections(db, pid, snapshot, overview, *, now, keys=None):
    """Require the current occurrence, its predecessor and the body at publication.

    A covered post need not have supplied a quotation. When it did, the
    quotation must agree with the revision at publication. A return to that
    text still counts as a new occurrence.
    """
    doc, meta = overview
    at = doc.get("as_of")
    if (meta.get("published") is not True or meta.get("invalidated")
            or not valid_hash(meta.get("source_sig")) or doc.get("source_sig") != meta["source_sig"]
            or not quota._time(at) or at > now):
        return {}
    covered = set(sources._source_scope(meta.get("source_scope")) or ())
    if keys is not None:
        covered.intersection_update(keys)
    current = {}
    for source in snapshot["sources"]:
        sources._scan_check(db)
        mid = plan.source_key(source)
        if (mid in covered and source.get("project_id") == pid and source.get("source") == "chat"
                and source.get("message_id") == mid and plan.source_usable(source)
                and valid_hash(source.get("content_hash"))):
            current[mid] = source["content_hash"]
    if not current:
        return {}
    quoted = {}
    for fact in doc.get("facts", ()):
        mid = fact.get("source_key")
        if mid in current:
            digest = fact.get("content_hash")
            if (fact.get("project_id") != pid or fact.get("message_id") != mid
                    or not valid_hash(digest) or quoted.get(mid, digest) != digest):
                return {}
            quoted[mid] = digest
    rows = db.execute("""
        SELECT m.message_id,r.seq,r.content_hash,r.prev_content_hash,r.observed_at,b.seq,b.content_hash
        FROM messages m JOIN message_revisions r ON r.message_id=m.message_id
            AND r.seq=(SELECT MAX(seq) FROM message_revisions WHERE message_id=m.message_id)
        JOIN message_revisions p ON p.message_id=m.message_id AND p.seq=r.seq-1
            AND p.content_hash=r.prev_content_hash AND p.body_state='full'
        JOIN message_revisions b ON b.message_id=m.message_id AND b.body_state='full'
            AND b.seq=(SELECT MAX(seq) FROM message_revisions WHERE message_id=m.message_id
                       AND seq<r.seq AND observed_at<=?)
        WHERE m.project_id=? AND m.message_id IN (SELECT value FROM json_each(?))
            AND m.body_state='full' AND r.body_state='full' AND m.content_hash=r.content_hash
            AND r.observed_at>=? AND r.observed_at<=?
        """, (at, pid, json.dumps(list(current)), at, now))
    edited = {}
    for mid, seq, digest, previous, observed, baseline, original in rows:
        if (type(seq) is int and type(baseline) is int and 0 < baseline < seq
                and quota._time(observed) and valid_hash(previous) and previous != digest
                and current[mid] == digest and valid_hash(original) and original == quoted.get(mid, original)
                and (observed > at or mid in quoted and digest != original)):
            edited[mid] = observed
    return edited


def review_time(db, pid, snapshot, overview, *, now):
    """Bound the local wait by the earlier of the quiet period and the end-of-day cutoff."""
    if snapshot["route"]["provider"] or snapshot.get("_cloud_scan"):
        return None
    cutoff = state.workday_window(now)[1] - 120
    if now >= cutoff:
        return None
    latest = max(corrections(db, pid, snapshot, overview, now=now).values(), default=None)
    if latest is None or now >= latest + 60:
        return None
    return {"last_edit_at": latest, "edit_review_at": min(latest + 60, cutoff)}


def edit_wait(db, pid, snapshot, overview, *, now, used):
    """Only for an otherwise eligible, new local generation."""
    if used == quota.DAILY_LIMIT - 1:
        return review_time(db, pid, snapshot, overview, now=now)
    return None
