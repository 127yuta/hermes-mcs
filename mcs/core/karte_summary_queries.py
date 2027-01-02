"""保存済みの連携サマリー(カルテ要約)の行・原本記録・紐付け判定を読む。"""
from datetime import datetime

from mcs_values import canonical, payload_hash, positive, strict_json, text_sha256


def karte_summary_row(db, project_id: int):
    """Newest summary row in the borrowed connection, including its metadata."""
    return db.execute(
        "SELECT artifact_id,content,meta FROM artifacts "
        "WHERE kind='karte_summary' AND project_id=? "
        "ORDER BY +artifact_id DESC LIMIT 1", (project_id,)).fetchone()


def _karte_json(raw):
    """Reject ambiguous numbers, keys and escaped lone surrogates before projection."""
    try:
        value = strict_json(raw)
        canonical(value)  # Every retained value must also be encodable by payload_hash.
        return value
    except (TypeError, ValueError, RecursionError):
        return None


def karte_summary_content(raw, meta) -> dict | None:
    """Verify the original stored bytes when a digest exists. Legacy rows lack it."""
    content = _karte_json(raw)
    if meta is None or not _valid_karte_body(content):
        return None
    if isinstance(meta, dict) and "sha256" in meta:
        if not isinstance(raw, str) or meta["sha256"] != text_sha256(raw):
            return None
    return content


def _valid_karte_body(content) -> bool:
    """Legacy summaries may omit empty when a comment is present."""
    if not isinstance(content, dict):
        return False
    empty = content.get("empty", False)
    comment = content.get("comment")
    return (empty is True and comment is None
            or empty is False and isinstance(comment, str))


def _updater_text(content, key):
    updater = content.get("updater")
    value = updater.get(key) if isinstance(updater, dict) else None
    return value if isinstance(value, str) else None


def karte_source_record(row, project_id, *, historical=False):
    """Shape one immutable Karte original and anchor only timezone-aware source timestamps."""
    content = karte_summary_content(row['content'], _karte_json(row['meta']))
    return _karte_record(row['artifact_id'], project_id, content, historical)


def _karte_record(artifact_id, project_id, content, historical):
    valid = content is not None
    body = content.get('comment') if valid else None
    posted = content.get('updated_at') if valid else None
    timestamp = None
    if isinstance(posted, str):
        try:
            parsed = datetime.fromisoformat(posted.replace('Z', '+00:00'))
            if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                timestamp = parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return {'message_id': 0, 'source_key': 'karte:' + str(artifact_id),
            'source_artifact_id': artifact_id, 'historical': historical,
            'project_id': project_id, 'body_text': body if isinstance(body, str) else '',
            'body_state': 'full' if valid else 'partial',
            'empty': valid and content.get('empty') is True, 'content_hash': payload_hash(content or {}),
            'source': 'karte_summary', 'body_length': len(body) if isinstance(body, str) else 0,
            'posted_at': posted, 'posted_at_ts': timestamp, 'first_seen': 0,
            'sender_name': _updater_text(content, 'name') if valid else None}


def karte_summary_bound(meta, karte_id) -> bool:
    """Whether a stored 連携サマリー belongs to the patient's current karte: both IDs are the same integer.

    A patient without a linked karte_id has no summary of its own, so nothing binds to it."""
    return (isinstance(meta, dict) and type(meta.get("karte_id")) is int
            and type(karte_id) is int and meta["karte_id"] == karte_id)


def stored_karte_meta(raw) -> dict | None:
    """Validate a retained original's own link independently of today's patient scope."""
    meta = _karte_json(raw)
    return meta if isinstance(meta, dict) and positive(meta.get("karte_id")) else None


def bound_karte_meta(raw, karte_id) -> dict | None:
    """Require an unambiguous stored link before using an original for a patient."""
    if not positive(karte_id):
        return None
    meta = stored_karte_meta(raw)
    return meta if karte_summary_bound(meta, karte_id) else None


def bound_karte_sources(rows, project_id, karte_id, *, source_key=None):
    """Read newest first. Only a later linked row establishes history, even for a single-key read."""
    seen_linked = False
    for index, row in enumerate(rows):
        meta = bound_karte_meta(row["meta"], karte_id)
        if meta is None:
            continue
        if not seen_linked:
            seen_linked = True
            if index != 0:
                continue  # The linked head is neither current nor superseded.
        if source_key is not None and source_key != "karte:" + str(row["artifact_id"]):
            continue
        content = karte_summary_content(row["content"], meta)
        yield _karte_record(row["artifact_id"], project_id, content, index != 0)


def karte_summary_current(db, project_id: int, *, karte_id=...) -> dict | None:
    """Read the newest stored summary, optionally requiring the patient's current ID.

    Storage readers omit karte_id. An explicit None means no linked karte.
    Never search older rows for a match after a change of karte.
    """
    row = karte_summary_row(db, project_id)
    if not row:
        return None
    meta = (_karte_json(row["meta"] or "{}") if karte_id is ...
            else bound_karte_meta(row["meta"], karte_id))
    content = karte_summary_content(row["content"], meta)
    if content is None:
        return None
    content["fetched_at"] = (meta.get("fetched_at")
                             if isinstance(meta, dict) else None)
    return content


def karte_summary_block(content: dict | None) -> dict | None:
    """The read-model shape one stored 連携サマリー content maps to —
    shared by the patient rollup and the 🧾 summary line so the two
    never drift on the same artifact."""
    if not _valid_karte_body(content):
        return None
    return {"comment": content.get("comment"),
            "updated_at": content.get("updated_at"),
            "updater_profession": _updater_text(content, "profession"),
            "empty": content.get("empty", False)}
