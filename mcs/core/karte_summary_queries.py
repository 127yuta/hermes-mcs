"""保存済みの連携サマリー(カルテ要約)の行・原本記録・紐付け判定を読む。"""
import json
from datetime import datetime

from mcs_values import loads_dict, payload_hash, positive, strict_json


def karte_summary_row(db, project_id: int):
    """Newest summary row in the borrowed connection, including its metadata."""
    return db.execute(
        "SELECT artifact_id,content,meta FROM artifacts "
        "WHERE kind='karte_summary' AND project_id=? "
        "ORDER BY +artifact_id DESC LIMIT 1", (project_id,)).fetchone()



def karte_source_record(row, project_id, *, historical=False):
    """Shape one immutable Karte original and anchor only timezone-aware source timestamps."""
    content = loads_dict(row['content']) or {}
    body = content.get('comment')
    posted = content.get('updated_at')
    timestamp = None
    if isinstance(posted, str):
        try:
            parsed = datetime.fromisoformat(posted.replace('Z', '+00:00'))
            if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                timestamp = parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return {'message_id': 0, 'source_key': 'karte:' + str(row['artifact_id']),
            'source_artifact_id': row['artifact_id'], 'historical': historical,
            'project_id': project_id, 'body_text': body if isinstance(body, str) else '',
            'body_state': 'full' if isinstance(body, str) or content.get('empty') is True else 'partial',
            'empty': content.get('empty') is True, 'content_hash': payload_hash(content),
            'source': 'karte_summary', 'body_length': len(body) if isinstance(body, str) else 0,
            'posted_at': posted, 'posted_at_ts': timestamp, 'first_seen': 0,
            'sender_name': (content.get('updater') or {}).get('name')}

def karte_summary_bound(meta, karte_id) -> bool:
    """Whether a stored 連携サマリー belongs to the patient's current karte: both IDs are the same integer.

    A patient without a linked karte_id has no summary of its own, so nothing binds to it."""
    return (isinstance(meta, dict) and type(meta.get("karte_id")) is int
            and type(karte_id) is int and meta["karte_id"] == karte_id)


def bound_karte_meta(raw, karte_id) -> dict | None:
    """Require an unambiguous stored link before using an original for a patient."""
    if not positive(karte_id):
        return None
    try:
        meta = strict_json(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return meta if karte_summary_bound(meta, karte_id) else None


def karte_summary_current(db, project_id: int, *, karte_id=...) -> dict | None:
    """Read the newest stored summary, optionally requiring the patient's current ID.

    Storage readers omit karte_id. An explicit None means no linked karte.
    Never search older rows for a match after a change of karte.
    """
    row = karte_summary_row(db, project_id)
    if not row:
        return None
    try:
        content = json.loads(row["content"])
        meta = (json.loads(row["meta"] or "{}") if karte_id is ...
                else bound_karte_meta(row["meta"], karte_id))
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(content, dict) or (karte_id is not ... and meta is None):
        return None
    content["fetched_at"] = (meta.get("fetched_at")
                             if isinstance(meta, dict) else None)
    return content


def karte_summary_block(content: dict) -> dict:
    """The read-model shape one stored 連携サマリー content maps to —
    shared by the patient rollup and the 🧾 summary line so the two
    never drift on the same artifact."""
    updater = content.get("updater") \
        if isinstance(content.get("updater"), dict) else {}
    return {"comment": content.get("comment"),
            "updated_at": content.get("updated_at"),
            "updater_profession": updater.get("profession"),
            "empty": bool(content.get("empty"))}
