"""Keep the first displaced inference in the private ledger, outside every live result kind."""
import json

from extraction_predicates import current_extract_pred, json_or_null


EXTRACTION = "inference_baseline_extract_v1"
OVERVIEW = "inference_baseline_overview_v1"
SCAN = "inference_baseline_scan_v1"
CHUNK = "inference_baseline_chunk_v1"
KINDS = (EXTRACTION, OVERVIEW, SCAN, CHUNK)


def current_extraction(db, pid, mid):
    """Select the last successful extraction while the original message is still current."""
    return db.execute(
        "SELECT a.* FROM artifacts a JOIN messages m ON m.message_id=a.message_id "
        "WHERE a.kind='extract_llm' AND a.message_id=? AND m.project_id=? " + current_extract_pred()
        + f" AND COALESCE(json_extract({json_or_null('a.content')},'$._error'),0)=0"
        + " ORDER BY a.artifact_id DESC LIMIT 1", (mid, pid)).fetchone()


def retain_tx(db, kind, pid, original, *, slot=""):
    """Save one comparison row per scope under the caller's writer transaction.

    The original content and metadata stay byte-for-byte text. The envelope keeps
    the original identity (including legacy NULL projects) without turning this
    copy into a current result, a cloud receipt or an input to the next pass.
    Return the exact row to check after other writes in the same transaction.
    """
    return next(iter(retain_group_tx(db, kind, pid, [original], slot=slot)), None)


def retain_group_tx(db, kind, pid, originals, *, slot):
    """Capture every shard of the first unit together, even if a later unit has more shards."""
    if not db.in_transaction or kind not in KINDS or not originals:
        raise RuntimeError("inference_baseline_scope")
    mid = originals[0]["message_id"]
    if any(row["project_id"] not in (None, pid) or row["message_id"] != mid for row in originals):
        raise RuntimeError("inference_baseline_scope")
    previous = db.execute(
        "SELECT * FROM artifacts WHERE kind=? AND project_id=? AND message_id IS ? "
        "AND json_extract(meta,'$.slot')=?", (kind, pid, mid, slot)).fetchall()
    if previous:
        return [dict(row, inserted=False) for row in previous]
    return [_copy_tx(db, kind, pid, mid, row, slot) for row in originals]


def _copy_tx(db, kind, pid, mid, original, slot):
    meta = json.dumps({"slot": slot, "artifact_id": original["artifact_id"], "kind": original["kind"],
                       "project_id": original["project_id"], "meta": original["meta"]}, ensure_ascii=False)
    values = dict(kind=kind, project_id=pid, message_id=mid, content=original["content"],
                  model=original["model"], meta=meta, created_at=original["created_at"])
    cur = db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                     "VALUES(:kind,:project_id,:message_id,:content,:model,:meta,:created_at)", values)
    if cur.rowcount != 1:
        raise RuntimeError("inference_baseline_unverified")
    return {**values, "artifact_id": cur.lastrowid, "inserted": True}


def verify_tx(db, witness):
    """Refuse a replacement if a later write removed or changed its comparison row."""
    if witness is not None and (not db.in_transaction or db.execute(
            "SELECT 1 FROM artifacts WHERE artifact_id=:artifact_id AND kind IS :kind "
            "AND project_id IS :project_id AND message_id IS :message_id AND content IS :content "
            "AND model IS :model AND meta IS :meta AND created_at IS :created_at", witness).fetchone() is None):
        raise RuntimeError("inference_baseline_unverified")
