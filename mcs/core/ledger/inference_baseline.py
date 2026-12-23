"""Keep the first displaced inference in the private ledger, outside every live result kind."""
import json


EXTRACTION = "inference_baseline_extract_v1"
OVERVIEW = "inference_baseline_overview_v1"
SCAN = "inference_baseline_scan_v1"


def retain_tx(db, kind, pid, original, *, slot=""):
    """Save one comparison row per scope under the caller's writer transaction.

    The original content and metadata stay byte-for-byte text. The envelope keeps
    the original identity (including legacy NULL projects) without turning this
    copy into a current result, a cloud receipt or an input to the next pass.
    Return the exact row to check after other writes in the same transaction.
    """
    if not db.in_transaction or original["project_id"] not in (None, pid):
        raise RuntimeError("inference_baseline_scope")
    mid = original["message_id"]
    if db.execute(
            "SELECT 1 FROM artifacts WHERE kind=? AND project_id=? AND message_id IS ? "
            "AND json_extract(meta,'$.slot')=? LIMIT 1", (kind, pid, mid, slot)).fetchone():
        return None
    meta = json.dumps({"slot": slot, "artifact_id": original["artifact_id"], "kind": original["kind"],
                       "project_id": original["project_id"], "meta": original["meta"]}, ensure_ascii=False)
    values = dict(kind=kind, project_id=pid, message_id=mid, content=original["content"],
                  model=original["model"], meta=meta, created_at=original["created_at"])
    cur = db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                     "VALUES(:kind,:project_id,:message_id,:content,:model,:meta,:created_at)", values)
    if cur.rowcount != 1:
        raise RuntimeError("inference_baseline_unverified")
    return {**values, "artifact_id": cur.lastrowid}


def verify_tx(db, witness):
    """Refuse a replacement if a later write removed or changed its comparison row."""
    if witness is not None and (not db.in_transaction or db.execute(
            "SELECT 1 FROM artifacts WHERE artifact_id=:artifact_id AND kind IS :kind "
            "AND project_id IS :project_id AND message_id IS :message_id AND content IS :content "
            "AND model IS :model AND meta IS :meta AND created_at IS :created_at", witness).fetchone() is None):
        raise RuntimeError("inference_baseline_unverified")
