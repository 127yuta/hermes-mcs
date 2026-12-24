"""Keep the comparison baseline and displaced extraction generations outside every live result kind."""
import json
import time

from extraction_predicates import current_extract_pred, json_or_null
from inference_version import CURRENT_VERSION, LLM_EXTRACT_VERSION, current_meta_pred
from mcs_util import loads_dict, payload_hash
import patient_context_artifacts as context_artifacts


EXTRACTION = "inference_baseline_extract_v1"
UPGRADE_EXTRACTION = "inference_baseline_upgrade_extract_v1"
OVERVIEW = "inference_baseline_overview_v1"
SCAN = "inference_baseline_scan_v1"
CHUNK = "inference_baseline_chunk_v1"
KINDS = (EXTRACTION, UPGRADE_EXTRACTION, OVERVIEW, SCAN, CHUNK)


def scan_completed(doc):
    """Whether a source's scan holds a finished result that is worth keeping."""
    return doc.get("complete") is True and not doc.get("failure") and not doc.get("held")


def retain_context_tx(db, kind, pid, rows, *, rewritten=None):
    """Keep completed source results per source and backend, and the published overview only.

    ``rewritten`` says whether the scan that would be kept is only being written again in
    place; then nothing is kept, and an older row never takes its place in the archive."""
    for row in sorted(rows, key=lambda r: r["artifact_id"], reverse=True):
        meta = loads_dict(row["meta"]) or {}
        if meta.get("invalidated"):
            continue
        if kind == OVERVIEW and meta.get("published") is True:
            return retain_tx(db, OVERVIEW, pid, row)
        if kind == SCAN:
            saved = loads_dict(row["content"]) or {}
            if scan_completed(saved):
                if rewritten is not None and rewritten(saved):
                    return None
                slot = payload_hash([meta.get("source_key"), meta.get("backend_slot")])
                return retain_tx(db, SCAN, pid, row, slot=slot)
    return None


def retain_chunks_tx(db, pid, rows):
    """Save all parts of a displaced source unit, including facts beyond the scan's preview."""
    grouped = {}
    for row in rows:
        meta = loads_dict(row["meta"]) or {}
        if row["kind"] != context_artifacts.ORIGINAL_KIND or meta.get("invalidated"):
            continue
        slot = payload_hash([meta.get("source_key"), meta.get("unit_key") or meta.get("chunk_key")])
        grouped.setdefault((row["message_id"], slot), []).append(row)
    return [witness for (_, slot), group in grouped.items()
            for witness in retain_group_tx(db, CHUNK, pid, group, slot=slot)]


def retain_source_tx(db, pid, rows):
    """Retain the completed scans and source units before either writer invalidates them."""
    witnesses = retain_chunks_tx(db, pid, rows)
    for row in rows:
        if row["kind"] == context_artifacts.SCAN_KIND:
            if witness := retain_context_tx(db, SCAN, pid, [row]):
                witnesses.append(witness)
    return witnesses


def retain_message_tx(db, pid, mid):
    """Keep the completed scans and their parts before a message edit retires them."""
    rows = db.execute(
        "SELECT * FROM artifacts WHERE kind IN (?,?) AND project_id=? AND message_id=? AND "
        + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.invalidated') IS NOT 1 END"
        + " ORDER BY artifact_id DESC",
        (context_artifacts.SCAN_KIND, context_artifacts.ORIGINAL_KIND, pid, mid)).fetchall()
    return retain_source_tx(db, pid, rows)


def current_extraction(db, pid, mid):
    """Select the last successful extraction while the original message is still current."""
    return db.execute(
        "SELECT a.* FROM artifacts a JOIN messages m ON m.message_id=a.message_id "
        "WHERE a.kind='extract_llm' AND a.message_id=? AND m.project_id=? " + current_extract_pred()
        + f" AND COALESCE(json_extract({json_or_null('a.content')},'$._error'),0)=0"
        + " ORDER BY a.artifact_id DESC LIMIT 1", (mid, pid)).fetchone()


def retain_extraction_tx(db, pid, original):
    """Protect the original comparison and the live result at a generation boundary.

    A backend switch may already have filled the comparison slot. In that case the
    old generation's last successful result needs its own copy. It cannot join the
    comparison kind, where two rows for one message would be ambiguous.
    """
    witnesses = retain_group_tx(db, EXTRACTION, pid, [original], slot="")
    if witnesses[0]["inserted"] or (loads_dict(original["meta"]) or {}).get("extract_version") == LLM_EXTRACT_VERSION:
        return witnesses

    def matches(row):
        saved = loads_dict(row["meta"]) or {}
        return (row["content"] == original["content"] and row["model"] == original["model"]
                and all(saved.get(key) == original[key] for key in ("artifact_id", "project_id", "kind", "meta", "created_at")))

    if not any(matches(row) for row in witnesses):
        copies = retain_group_tx(db, UPGRADE_EXTRACTION, pid, [original], slot=str(original["artifact_id"]))
        if len(copies) != 1 or not matches(copies[0]):
            raise RuntimeError("inference_baseline_unverified")
        witnesses.extend(copies)
    return witnesses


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
    # The column is this copy's own write time: every artifact row is dated by its write, and
    # the generation quota bounds an undatable record by the rows stored after it. The first
    # result's time travels in the envelope with the rest of its identity.
    meta = json.dumps({"slot": slot, "artifact_id": original["artifact_id"], "kind": original["kind"],
                       "project_id": original["project_id"], "created_at": original["created_at"],
                       "meta": original["meta"]}, ensure_ascii=False)
    values = dict(kind=kind, project_id=pid, message_id=mid, content=original["content"],
                  model=original["model"], meta=meta, created_at=time.time())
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
