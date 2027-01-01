"""Keep the comparison baseline and displaced results outside every live result kind."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import time

from extraction_predicates import current_extract_pred, json_or_null
from inference_version import CURRENT_VERSION, LLM_EXTRACT_VERSION, current_meta_pred
from mcs_util import loads_dict, payload_hash, strict_json
import patient_context_artifacts as context_artifacts


EXTRACTION = "inference_baseline_extract_v1"
UPGRADE_EXTRACTION = "inference_baseline_upgrade_extract_v1"
OVERVIEW = "inference_baseline_overview_v1"
SCAN = "inference_baseline_scan_v1"
CHUNK = "inference_baseline_chunk_v1"
HISTORY_EXTRACTION = "inference_history_extract_v1"
HISTORY_OVERVIEW = "inference_history_overview_v1"
HISTORY_SCAN = "inference_history_scan_v1"
HISTORY_CHUNK = "inference_history_chunk_v1"
CONTEXT_HISTORY = (HISTORY_OVERVIEW, HISTORY_SCAN, HISTORY_CHUNK)
EXTRACTION_HISTORY = (UPGRADE_EXTRACTION, HISTORY_EXTRACTION)
HISTORY_KINDS = (*EXTRACTION_HISTORY, *CONTEXT_HISTORY)
KINDS = (EXTRACTION, OVERVIEW, SCAN, CHUNK, *HISTORY_KINDS)


_displacements = ContextVar("inference_displacements", default=None)


@contextmanager
def verify_displacements(db):
    """Recheck every retained row after the writer's remaining steps, before commit.

    A later progress or accounting write can affect a copy already checked by
    the individual replacement. A refused step rolls the transaction back.
    """
    if not db.in_transaction:
        raise RuntimeError("inference_baseline_scope")
    witnesses = []
    token = _displacements.set((db, witnesses))
    try:
        yield
        if db.in_transaction:
            for witness in witnesses:
                verify_tx(db, witness)
    finally:
        _displacements.reset(token)


def scan_completed(doc):
    """Whether a source's scan holds a finished result that is worth keeping."""
    return doc.get("complete") is True and not doc.get("failure") and not doc.get("held")


def retain_context_tx(db, kind, pid, rows, *, rewritten=None, changed=True):
    """Keep completed source results per source and backend, and the published overview only.

    ``rewritten`` says whether the scan that would be kept is only being written again in
    place; then nothing is kept, and an older row never takes its place in the archive."""
    for row in sorted(rows, key=lambda r: r["artifact_id"], reverse=True):
        meta = loads_dict(row["meta"]) or {}
        if meta.get("invalidated"):
            continue
        if kind == OVERVIEW and meta.get("published") is True:
            history = HISTORY_OVERVIEW if changed else None
            return _retain_displaced_tx(db, OVERVIEW, history, pid, [row], slot="")
        if kind == SCAN:
            saved = loads_dict(row["content"]) or {}
            if scan_completed(saved):
                if rewritten is not None and rewritten(saved, meta):
                    return []
                slot = payload_hash([meta.get("source_key"), meta.get("backend_slot")])
                return _retain_displaced_tx(db, SCAN, HISTORY_SCAN, pid, [row], slot=slot)
    return []


def retain_chunks_tx(db, pid, rows, *, changed=True):
    """Save all parts of a displaced source unit, including facts beyond the scan's preview."""
    grouped = {}
    for row in rows:
        meta = loads_dict(row["meta"]) or {}
        if row["kind"] != context_artifacts.ORIGINAL_KIND or meta.get("invalidated"):
            continue
        slot = payload_hash([meta.get("source_key"), meta.get("unit_key") or meta.get("chunk_key")])
        grouped.setdefault((row["message_id"], slot), []).append(row)
    history = HISTORY_CHUNK if changed else None
    return [witness for (_, slot), group in grouped.items()
            for witness in _retain_displaced_tx(db, CHUNK, history, pid, group, slot=slot)]


def retain_source_tx(db, pid, rows):
    """Retain the completed scans and source units before either writer invalidates them."""
    witnesses = retain_chunks_tx(db, pid, rows)
    for row in rows:
        if row["kind"] == context_artifacts.SCAN_KIND:
            witnesses.extend(retain_context_tx(db, SCAN, pid, [row]))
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


def retain_extraction_tx(db, pid, original, *, changed=True):
    """Keep the existing generation-boundary archive distinct from same-generation replacements."""
    generation = (loads_dict(original["meta"]) or {}).get("extract_version")
    history = UPGRADE_EXTRACTION
    if generation == LLM_EXTRACT_VERSION:
        history = HISTORY_EXTRACTION if changed else None
    return _retain_displaced_tx(db, EXTRACTION, history, pid, [original], slot="")


def _retain_displaced_tx(db, kind, history, pid, originals, *, slot):
    """Preserve the first comparison group, then each later displaced row once by its original ID.

    The same result can pass through retirement and replacement. An existing copy
    must match the complete original before it can stand in for that row.
    """
    witnesses = retain_group_tx(db, kind, pid, originals, slot=slot)
    if witnesses[0]["inserted"] or history is None:
        return witnesses
    remaining = {row["artifact_id"]: row for row in originals}
    seen = set()
    for row in witnesses:
        saved = _copy_meta(row)
        key = saved["artifact_id"]
        if key in seen:
            raise RuntimeError("inference_baseline_unverified")
        seen.add(key)
        if key in remaining:
            _check_original(row, saved, remaining.pop(key))
    if remaining:
        witnesses.extend(_history_tx(db, history, pid, originals[0]["message_id"], remaining))
    return witnesses


def _copy_meta(row):
    """SQLite and the JSON decoder must agree on the identity of an archived row."""
    try:
        saved = strict_json(row["meta"])
    except (TypeError, ValueError, RecursionError):
        raise RuntimeError("inference_baseline_unverified") from None
    if not isinstance(saved, dict) or type(saved.get("artifact_id")) is not int:
        raise RuntimeError("inference_baseline_unverified")
    return saved


def _check_original(copy, saved, original):
    """Compare the original fields, including the raw metadata of legacy unscoped results."""
    if (copy["content"] != original["content"] or copy["model"] != original["model"]
            or any(field not in saved or saved[field] != original[field]
                   for field in ("artifact_id", "project_id", "kind", "meta", "created_at"))):
        raise RuntimeError("inference_baseline_unverified")


def retain_tx(db, kind, pid, original, *, slot=""):
    """Save one comparison row per scope under the caller's writer transaction.

    The original content and metadata stay byte-for-byte text. The envelope keeps
    the original identity (including legacy NULL projects) without turning this
    copy into a current result, a cloud receipt or an input to the next pass.
    Return the exact row to check after other writes in the same transaction.
    """
    return next(iter(retain_group_tx(db, kind, pid, [original], slot=slot)), None)


def _history_rows(db, kind, pid, mid, keys, *, identity_only=False):
    """Match either identity field so a broken pair cannot silently create a second copy.

    Generation changes affect the destination of a new extraction, never the
    identity of an existing one. Both destinations share the same lookup.
    """
    kinds = EXTRACTION_HISTORY if kind in EXTRACTION_HISTORY else (kind,)
    if len(keys) == 1:
        key = next(iter(keys))
        match = "json_extract(meta,'$.slot')=? OR json_extract(meta,'$.artifact_id')=?"
        params = (str(key), key)
    else:
        ids = json.dumps(list(keys))
        match = ("json_extract(meta,'$.slot') IN (SELECT CAST(value AS TEXT) FROM json_each(?)) "
                 "OR json_extract(meta,'$.artifact_id') IN (SELECT value FROM json_each(?))")
        params = (ids, ids)
    columns = "artifact_id, meta" if identity_only else "*"
    placeholders = ",".join("?" for _ in kinds)
    return db.execute(
        f"SELECT {columns} FROM artifacts WHERE kind IN ({placeholders}) AND project_id=? AND message_id IS ? "
        f"AND CASE WHEN json_valid(meta) THEN {match} ELSE 1 END", (*kinds, pid, mid, *params))


def _history_tx(db, kind, pid, mid, originals):
    """Read only requested IDs, verify existing copies, then fill gaps in the original order."""
    existing = {}
    with closing(_history_rows(db, kind, pid, mid, originals)) as rows:
        for row in rows:
            saved = _copy_meta(row)
            key = saved["artifact_id"]
            if key not in originals or key in existing or saved.get("slot") != str(key):
                raise RuntimeError("inference_baseline_unverified")
            _check_original(row, saved, originals[key])
            existing[key] = dict(row, inserted=False)
    return _track(db, [existing[key] if key in existing else _copy_tx(db, kind, pid, mid, row, str(key))
                       for key, row in originals.items()])


def verify_unique_tx(db, witness):
    """The writer's exact-row check alone cannot detect a second copy added by a later step."""
    if witness["kind"] in HISTORY_KINDS:
        saved = _copy_meta(witness)
        key = saved["artifact_id"]
        if not db.in_transaction or saved.get("slot") != str(key):
            raise RuntimeError("inference_baseline_unverified")
        with closing(_history_rows(db, witness["kind"], witness["project_id"], witness["message_id"],
                                   (key,), identity_only=True)) as rows:
            found = rows.fetchone()
            if (found is None or found[0] != witness["artifact_id"] or found[1] != witness["meta"]
                    or rows.fetchone() is not None):
                raise RuntimeError("inference_baseline_unverified")


def retain_group_tx(db, kind, pid, originals, *, slot):
    """Capture every shard of the first unit together, even if a later unit has more shards."""
    if not db.in_transaction or kind not in KINDS or not originals:
        raise RuntimeError("inference_baseline_scope")
    mid = originals[0]["message_id"]
    if (any(row["project_id"] not in (None, pid) or row["message_id"] != mid
            or type(row["artifact_id"]) is not int for row in originals)
            or len({row["artifact_id"] for row in originals}) != len(originals)):
        raise RuntimeError("inference_baseline_scope")
    if kind in HISTORY_KINDS:
        key = originals[0]["artifact_id"]
        if len(originals) != 1 or slot != str(key):
            raise RuntimeError("inference_baseline_scope")
        return _history_tx(db, kind, pid, mid, {key: originals[0]})
    previous = db.execute(
        "SELECT * FROM artifacts WHERE kind=? AND project_id=? AND message_id IS ? "
        "AND json_extract(meta,'$.slot')=?", (kind, pid, mid, slot)).fetchall()
    if previous:
        return _track(db, [dict(row, inserted=False) for row in previous])
    return _track(db, [_copy_tx(db, kind, pid, mid, row, slot) for row in originals])


def _track(db, witnesses):
    pending = _displacements.get()
    if pending is not None and pending[0] is db:
        pending[1].extend(witnesses)
    return witnesses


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
    if witness is not None:
        verify_unique_tx(db, witness)
