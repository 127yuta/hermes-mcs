"""Private, short-lived originals for auditing displaced, unevaluated chat revisions."""
import math
import sqlite3

from mcs_util import html_to_text
from mcs_values import canonical, payload_hash, positive, strict_json, text_sha256, valid_hash
from patient_read_scope import patient_scope_value_sql

_KEEP = 24 * 60 * 60
_GAPS = ('unanalysed', 'patient_context_audit_unverified')
_FIELDS = ('project_id', 'message_id', 'content_hash', 'body_html', 'body_text', 'body_state',
           'parent_id', 'sender_id', 'sender_name', 'sender_type', 'profession', 'organization',
           'posted_at', 'posted_at_ts', 'first_seen')


def initialize_tx(db, now):
    """Open a new or restored ledger. Never backfill originals from the current message."""
    db.execute("""CREATE TABLE IF NOT EXISTS main.chat_revision_evidence(
        project_id INTEGER NOT NULL, message_id INTEGER NOT NULL, revision INTEGER NOT NULL,
        content_hash TEXT NOT NULL, binding TEXT NOT NULL, karte_id INTEGER,
        captured_at REAL NOT NULL, source TEXT NOT NULL, progress TEXT NOT NULL,
        checksum TEXT NOT NULL, PRIMARY KEY(project_id,message_id,revision))""")
    db.execute("CREATE INDEX IF NOT EXISTS main.chat_revision_expiry ON chat_revision_evidence(captured_at)")
    # A relink can be learned on a listing, long before the next body is fetched.
    db.execute("""CREATE TABLE IF NOT EXISTS main.chat_revision_boundary(
        project_id INTEGER PRIMARY KEY, changed_at REAL NOT NULL)""")
    prune_tx(db, now)


def prune_tx(db, now):
    """Expiry is measured from displacement, never from the last audit attempt."""
    expired = " FROM main.chat_revision_evidence WHERE captured_at<=? OR captured_at>?"
    db.execute("DELETE" + expired, (now - _KEEP, now))
    if db.execute("SELECT 1" + expired + " LIMIT 1", (now - _KEEP, now)).fetchone():
        raise sqlite3.DatabaseError('chat_revision_expiry_unverified')


def clear_tx(db, pid, mid):
    """A deleted post discards all its outstanding revisions, even on a replay."""
    db.execute("DELETE FROM main.chat_revision_evidence WHERE project_id=? AND message_id=?", (pid, mid))
    if db.execute("SELECT 1 FROM main.chat_revision_evidence WHERE project_id=? AND message_id=?",
                  (pid, mid)).fetchone():
        raise sqlite3.DatabaseError('chat_revision_delete_unverified')


def restricted(state, reason):
    return state == 'forbidden' or reason in ('forbidden', 'permission_denied', 'access_revoked')


def boundary_tx(db, pid, now):
    """Do not adopt originals from an earlier permission or patient assignment, even after ABA."""
    cur = db.execute("""INSERT INTO main.chat_revision_boundary(project_id,changed_at) VALUES(?,?)
                  ON CONFLICT(project_id) DO UPDATE SET changed_at=MAX(changed_at,excluded.changed_at)""", (pid, now))
    if cur.rowcount != 1:
        raise sqlite3.DatabaseError('chat_revision_boundary_unverified')


def _present(db):
    return db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='chat_revision_evidence'").fetchone()


def _time(value):
    return type(value) in (int, float) and 0 <= value < 2**63 and math.isfinite(value)


# The same scope check gates enumeration and the single-statement hydrated read.
_SCOPE = f"""SELECT project_id,karte_id FROM main.patients WHERE project_id=? AND project_type='medical'
            AND (karte_id IS NULL OR (typeof(karte_id)='integer' AND karte_id>0))
            AND ({patient_scope_value_sql()})=1"""
_LIVE = f"""FROM main.chat_revision_evidence e
            JOIN ({_SCOPE}) p ON p.project_id=e.project_id AND p.karte_id IS e.karte_id
            JOIN main.messages m ON m.project_id=e.project_id AND m.message_id=e.message_id
            WHERE e.captured_at>? AND e.captured_at<=? AND m.body_state='full'
            AND NOT EXISTS (SELECT 1 FROM main.chat_revision_boundary b
                WHERE b.project_id=e.project_id AND b.changed_at>=e.captured_at)"""


def pending(db, pid, *, now):
    """Enumerate in revision order without reading any body or checkpoint."""
    if not positive(pid) or not _time(now) or not _present(db):
        return ()
    rows = db.execute("SELECT e.message_id,e.revision,e.content_hash,e.binding " + _LIVE
                      + " ORDER BY e.message_id,e.revision", (pid, now - _KEEP, now))
    return (tuple(row) for row in rows if positive(row[0]) and positive(row[1])
            and valid_hash(row[2]) and valid_hash(row[3]))


def _key(pid, origin):
    if not positive(pid) or type(origin) is not dict:
        return None
    mid, rev = origin.get('message_id'), origin.get('revision')
    if (not positive(mid) or not positive(rev) or not positive(origin.get('source_key'))
            or origin['source_key'] != mid or origin.get('kind') not in _GAPS
            or not valid_hash(origin.get('content_hash')) or not valid_hash(origin.get('binding'))):
        return None
    return pid, mid, rev, origin['content_hash'], origin['binding']


def _verified(db, pid, origin, now):
    """Check the original occurrence, its displacement and the chain to the still-live message."""
    from inference_dependency_loss import source_binding_from_row
    key = _key(pid, origin)
    if not key or not _time(now) or not _present(db):
        return None
    row = db.execute("""SELECT e.karte_id,e.captured_at,e.source,e.progress,e.checksum,m.first_seen """
        + _LIVE + """
        AND e.message_id=? AND e.revision=? AND e.content_hash=? AND e.binding=?
        AND EXISTS (SELECT 1 FROM main.message_revisions r JOIN main.message_revisions n
            ON n.message_id=r.message_id AND n.seq=r.seq+1
            WHERE r.message_id=e.message_id AND r.seq=e.revision AND r.content_hash=e.content_hash
            AND r.body_state='full' AND n.observed_at=e.captured_at)
        AND m.content_hash=(SELECT content_hash FROM main.message_revisions
            WHERE message_id=e.message_id ORDER BY seq DESC LIMIT 1)
        AND NOT EXISTS (SELECT 1 FROM main.message_revisions r
            LEFT JOIN main.message_revisions prev ON prev.message_id=r.message_id AND prev.seq=r.seq-1
            WHERE r.message_id=e.message_id AND r.seq>=e.revision AND (
                r.body_state!='full' OR (r.seq>1 AND prev.seq IS NULL)
                OR r.prev_content_hash IS NOT prev.content_hash))""", (pid, now - _KEEP, now, *key[1:])).fetchone()
    if row is None:
        return None
    karte, captured, raw, saved, checksum, first_seen = row
    try:
        if (not _time(captured) or not isinstance(raw, str) or not isinstance(saved, str)
                or payload_hash([key, karte, captured, raw, saved]) != checksum):
            return None
        source, progress = strict_json(raw), strict_json(saved)
        if (type(source) is not dict or source.keys() != set(_FIELDS) or type(progress) is not dict
                or not positive(source['project_id']) or source['project_id'] != pid
                or not positive(source['message_id']) or source['message_id'] != key[1]
                or source['content_hash'] != key[3] or source['first_seen'] != first_seen
                or source['body_state'] not in (None, 'full') or not source['body_text']
                or not isinstance(source['body_html'], str) or text_sha256(source['body_html']) != key[3]
                or html_to_text(source['body_html']) != source['body_text']
                or source_binding_from_row({**source, '_source_revision': key[2]}) != key[4]):
            return None
    except (ValueError, TypeError, RecursionError):
        return None
    del source['body_html']
    source['_binding'] = key[4]
    return {'source': source, 'progress': progress, 'expires_at': captured + _KEEP}, row


def read(db, pid, origin, *, now):
    """Read exactly one eligible historical chat occurrence on the caller's snapshot."""
    result = _verified(db, pid, origin, now)
    return result[0] if result else None


def eligible_gap(gaps):
    return next((gap for gap in gaps if gap.get('kind') in _GAPS), None)


def retain_tx(db, previous, origin, now):
    """Save one occurrence, shared by all its eligible gaps, or fail the whole intake."""
    if previous['body_state'] not in (None, 'full') or not previous['body_text']:
        return
    pid = previous['project_id']
    scope = db.execute(_SCOPE + """ AND NOT EXISTS (SELECT 1 FROM main.chat_revision_boundary b
            WHERE b.project_id=patients.project_id AND (? IS NULL OR b.changed_at>=?))""",
            (pid, previous['updated_seen'], previous['updated_seen'])).fetchone()
    if not scope:
        return
    key = _key(pid, origin)
    if not db.in_transaction or not key or key[1] != previous['message_id']:
        raise ValueError('chat_revision_origin_invalid')
    # record_tx may deduplicate. Require the matching stored gap before adopting its original.
    from inference_dependency_loss import KIND, SCHEMA
    identity = payload_hash([SCHEMA, pid, {k: v for k, v in origin.items() if k != 'artifact_id'},
                             None, None, True, False])
    if not db.execute("""SELECT 1 FROM main.artifacts WHERE kind=? AND project_id=? AND message_id=?
            AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.identity')=? END
            AND CASE WHEN json_valid(content) THEN json_type(content,'$.gap')='true' END LIMIT 1""",
            (KIND, pid, key[1], identity)).fetchone():
        raise sqlite3.DatabaseError('chat_revision_gap_unverified')
    raw = canonical({field: previous[field] for field in _FIELDS}).decode()
    checksum = payload_hash([key, scope[1], float(now), raw, '{}'])
    before = db.total_changes
    cur = db.execute("""INSERT INTO main.chat_revision_evidence
        (project_id,message_id,revision,content_hash,binding,karte_id,captured_at,source,progress,checksum)
        VALUES(?,?,?,?,?,?,?,?,'{}',?)""", (*key, scope[1], now, raw, checksum))
    if cur.rowcount != 1 or db.total_changes != before + 1 or read(db, pid, origin, now=now) is None:
        raise sqlite3.DatabaseError('chat_revision_write_unverified')


def _checkpoint(value):
    if type(value) is not dict:
        return None
    try:
        encoded = canonical(value).decode()
        if strict_json(encoded) == value:
            return encoded
    except (ValueError, TypeError, RecursionError):
        pass
    return None


def update_tx(db, pid, origin, *, now, previous, progress):
    """Compare and replace one checkpoint. Only confirmed completion consumes the original."""
    if not db.in_transaction:
        raise ValueError('chat_revision_transaction_required')
    result = _verified(db, pid, origin, now)
    if not result or _checkpoint(previous) != result[1][3]:
        return False
    karte, captured, raw, _, checksum, _ = result[1]
    key = _key(pid, origin)
    where = " WHERE project_id=? AND message_id=? AND revision=? AND checksum=?"
    before = db.total_changes
    if progress is None:
        cur = db.execute("DELETE FROM main.chat_revision_evidence" + where, (*key[:3], checksum))
    else:
        encoded = _checkpoint(progress)
        if encoded is None:
            return False
        updated = payload_hash([key, karte, captured, raw, encoded])
        cur = db.execute("UPDATE main.chat_revision_evidence SET progress=?,checksum=?" + where,
                         (encoded, updated, *key[:3], checksum))
    if cur.rowcount != 1 or db.total_changes != before + 1:
        raise sqlite3.DatabaseError('chat_revision_update_unverified')
    return True
