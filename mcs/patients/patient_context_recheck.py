"""Release one patient's stored patient-context holds and failures under one receipted human approval (#901).

The worker keeps a held or failed scan, overview or source audit held until its inputs, code or
model change (``patient_context_refresh_readiness._ready``). For a held or failed row this operation
only marks its retry signal as older code (it drops ``retry_generation``), exactly the state a code
change leaves: the worker's own path then finds the row due and clears its failure when a unit binds
it (``_reopened``). The failure stays on disk until that retry saves, so a scan that failed keeps
reading as an explicit gap and a published overview stays shown (``_scan_publishable``). A source
audit's or overview's quality wait has no failure; its wait (``quality_hold_key``, ``next_try``) is
dropped instead, which changes no publication: its ``quality_state`` keeps it out as before. It
erases no result: scanned facts (chunks), overviews, quality receipts and the refusal
markers of a judgement (``quality_state``, ``quality_refused_sig``) stay, so a refused judgement
still stands until a new audit verifies it. It promises no time; the patient waits for its turn.

The preview names counts by kind only, never identifiers or text; its hash binds the patient and
each target row, its current inputs and publication, so a later edit or relink requires a new approval. Every refusal
changes nothing, and no other patient's row is ever written.
"""
from __future__ import annotations

import hashlib
import json
import os

import mcs_queries
import patient_context_quota
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import patient_context_status
import patient_context_room_links
from inference_version import CURRENT_VERSION, current_meta_pred
from llm_switch import Refused
from mcs_util import canonical, load_config_checked, payload_hash, strict_json, valid_hash, valid_text

COMMAND = "ops.patient_context_recheck"
# The retry state ``patient_context_refresh_readiness._reopened`` clears for a changed retry signal;
# a quality wait drops it (it holds no failure) together with its hold key.
RETRY_KEYS = ("failure", "held", "attempts", "failure_at", "next_try", "same_reason", "same_reason_streak")
# The marker whose absence reads as a retry signal of older code (``_retry_signal_changed``).
RETRY_SIGNAL = "retry_generation"
# The key that keeps an unsettled quality verdict waiting while its input is unchanged.
HOLD_KEY = "quality_hold_key"
CATEGORIES = ("held", "failed", "quality_held")
REFUSALS = frozenset({
    "config_unreadable", "patient_context_disabled", "patient_not_active", "patient_out_of_scope",
    "generation_active", "model_unreadable", "patient_paused", "input_unverified",
    "quality_claim_active", "nothing_to_release", "preview_changed", "patient_busy"})


class _ModelUnreadable(Exception):
    """The active-model marker could not be read where the comparison needed it (``_model_resolver``)."""


def _model_resolver(cfg):
    """The lazy, memoized read of the local model the retry signal names (None when ``cfg`` is None).

    ``local_llm.resolve`` reads the active-model marker on every call, and a model switch replaces
    it apart from the patient lock and the ledger transaction; one value keeps what is approved,
    written and counted the same set of rows. The read is lazy because only a failure row whose
    checks and generation are current can be excluded by the comparison: a recheck of quality
    waits, and one of failures already due for the worker's retry, never touches the marker, so a
    broken marker (empty or unreadable) does not stop them. The marker's own failures — an empty
    one (``Refused``), one the read permissions refuse (``OSError``) or one that is not UTF-8
    (``UnicodeError``) — are re-raised only as ``_ModelUnreadable``, so nothing else a target scan
    does can ever be misreported as a broken marker."""
    saved = []

    def resolve():
        if not saved:
            try:
                saved.append(None if cfg is None else readiness.local_llm.resolve(cfg)[1])
            except (OSError, UnicodeError, Refused) as error:
                raise _ModelUnreadable() from error
        return saved[0]

    return resolve


def _signal_changed(doc, resolve):
    """``readiness._retry_signal_changed`` with the model read through ``resolve`` (``_model_resolver``)."""
    if readiness._retry_signal_changed(doc):
        return True
    model = resolve()
    return bool(model is not None and doc.get("retry_model") != model)


def _category(doc, resolve):
    """Which hold a stored row's retry state is, or None when it holds nothing to release.

    A failure whose retry signal already reads as older code or another model is due for the
    worker's own retry (``_ready``), so it holds nothing more to release, though its failure stays
    shown until that retry runs."""
    if doc.get("failure"):
        if _signal_changed(doc, resolve):
            return None
        return "held" if doc.get("held") else "failed"
    if doc.get(HOLD_KEY) is not None and state.quality_unsettled(doc.get("quality_state")):
        return "quality_held"
    return None


def _released(doc):
    if doc.get("failure"):  # the failure and its counts stay until the worker's retry clears them
        return {key: value for key, value in doc.items() if key != RETRY_SIGNAL}
    return {key: value for key, value in doc.items() if key not in RETRY_KEYS and key != HOLD_KEY}


def _stored_object(raw):
    """Only unambiguous JSON text that the receipt writer can write back as UTF-8."""
    if not isinstance(raw, str):
        return None
    try:
        value = strict_json(raw)
        if "\\u" in raw:
            canonical(value)  # reject unpaired surrogates in JSON escapes
        return value if isinstance(value, dict) else None
    except (ValueError, RecursionError):
        return None


def _targets(db, pid, resolve):
    """The patient's current progress row and current source scan rows that hold something, read once.

    A scan row of a source that changed, was deleted or emptied is no longer read by anyone
    (``patient_context_status._source_current``), so it is not a target; an unreadable one is counted."""
    found, unreadable = [], 0
    current = current_meta_pred("meta", target=CURRENT_VERSION)
    row = db.execute("SELECT artifact_id,content,meta FROM artifacts WHERE kind=? AND project_id=? "
                     "AND message_id IS NULL AND " + current + " ORDER BY artifact_id DESC LIMIT 1",
                     (state.PROGRESS, pid)).fetchone()
    if row is not None:
        doc, meta = _stored_object(row[1]), _stored_object(row[2])
        if doc is None or meta is None:
            unreadable += 1
        elif _category(doc, resolve):
            found.append(("progress", row[0], row[1], doc, meta, None))
    for artifact_id, mid, content, raw_meta in db.execute(
            "SELECT artifact_id,message_id,content,meta FROM artifacts WHERE kind=? AND project_id=? AND "
            + current + " AND COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.invalidated'),0)=0 "
            "ORDER BY artifact_id", (state.SCAN, pid)):
        doc, meta = _stored_object(content), _stored_object(raw_meta)
        if doc is None or meta is None:
            unreadable += 1
            continue
        # model-free narrowing first, as ``patient_context_status`` does it: rows holding nothing
        # never reach the source lookup, and a failure already due for the worker's retry is excluded
        # without the marker. Only a current-signal failure or a quality wait can remain.
        if doc.get("failure"):
            if readiness._retry_signal_changed(doc):
                continue
        elif not _category(doc, resolve):
            continue
        key = meta.get("source_key", mid)
        try:
            live = patient_context_status._source_current(db, pid, key, meta.get("source_binding"))
        except (ValueError, TypeError, KeyError, OverflowError):
            unreadable += 1
            continue
        # liveness before the comparison: a row nobody reads any more is skipped without reading
        # the marker, so a stale failure cannot make an unrelated recheck depend on it
        if live and _category(doc, resolve):
            found.append(("scan", artifact_id, content, doc, meta, mid))
    return found, unreadable


def _refusal(db, pid, cfg, now, targets):
    if cfg is None:
        return "config_unreadable"
    if not state.options(cfg)["enabled"]:
        return "patient_context_disabled"
    if db.execute("SELECT 1 FROM patients WHERE project_id=? AND COALESCE(is_archived,0)=0", (pid,)).fetchone() is None:
        return "patient_not_active"
    # MCS refused this patient: the worker never selects it (``_out_of_scope``), so a release would wait forever.
    scope = mcs_queries.patient_context_scope(db, pid)
    if state._out_of_scope({"scope": scope}):
        return "patient_out_of_scope"
    if mcs_queries.paused(db, pid):
        return "patient_paused"
    if patient_context_quota.next_generation(db, pid, now=now)["state"] == "active":
        return "generation_active"
    if db.execute("SELECT 1 FROM fetch_jobs WHERE kind=? AND project_id=? AND next_try>? LIMIT 1",
                  (state.QUALITY_CLAIM, pid, now)).fetchone():
        return "quality_claim_active"
    if not targets:
        return "nothing_to_release"
    return None


def preview(db, pid, *, cfg, now):
    """What a recheck of this patient would release, as counts by kind and code; no identifiers or text.

    ``cfg`` None reads as an unreadable configuration. ``other_patients`` is always 0: only the
    named patient's rows are ever read as targets, and the counts say so."""
    return _plan(db, pid, cfg, now)[0]


def _plan(db, pid, cfg, now):
    """The preview, its target rows and the corresponding link revision, with at most one model read.

    The marker is only read when a failure row whose other retry signals are current needs the
    comparison. An empty or unreadable marker raises out of ``selected_model``; catching it here
    refuses the recheck as ``model_unreadable`` instead of raising into the command drain, where
    the exception is not a per-command data failure and would stop every later command. Refusals
    that need no targets still take precedence over it."""
    resolve = _model_resolver(cfg)
    kept = {name: db.execute("SELECT COUNT(*) FROM artifacts WHERE project_id=? AND kind IN (" + ",".join("?" * len(kinds))
                             + ")", (pid, *kinds)).fetchone()[0]
            for name, kinds in (("chunks", (state.CHUNK,)), ("overviews", (state.KIND, state.LEGACY_KIND)))}
    released = {kind: dict.fromkeys(CATEGORIES, 0) for kind in ("progress", "scan")}
    try:
        targets, unreadable = _targets(db, pid, resolve)
    except _ModelUnreadable:
        refusal = _refusal(db, pid, cfg, now, ())
        if refusal in (None, "nothing_to_release"):
            refusal = "model_unreadable"
        return {"project_id": pid, "refusal": refusal, "released": released, "rows": 0, "codes": {},
                "unreadable_rows": 0, "kept": kept, "other_patients": 0,
                "preview_hash": payload_hash([pid, []])}, [], None
    codes = {}
    for kind, _, _, doc, _, _ in targets:
        released[kind][_category(doc, resolve)] += 1
        if doc.get("failure"):
            code = patient_context_status.reason_code(doc["failure"])
            codes[code] = codes.get(code, 0) + 1
    # Bind the source in meta, and the message ID used by legacy rows without a source key.
    binding = [pid, [[kind, artifact_id, hashlib.sha256(content.encode()).hexdigest(), payload_hash(meta), mid]
                     for kind, artifact_id, content, _, meta, mid in targets]]
    refusal = _refusal(db, pid, cfg, now, targets)
    revision = None
    if refusal is None:
        import patient_context_refresh_sources as sources
        # A progress row can survive an edit or a chart reassignment. Bind the worker's
        # provider-independent input generation, without resolving the active model a second time.
        try:
            snapshot = sources._snapshot(db, pid, cfg, hydrate=False,
                                         route={"contract": state._contract(), "provider": None})
            revision = snapshot["room_link_revision"]
            binding.extend((snapshot["input_sig"], state._published_version(db, pid)))
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
            refusal = "input_unverified"
    return {"project_id": pid, "refusal": refusal, "released": released,
            "rows": len(targets), "codes": {code: codes[code] for code in sorted(codes)},
            "unreadable_rows": unreadable, "kept": kept, "other_patients": 0,
            "preview_hash": payload_hash(binding)}, targets, revision


def validate_operation(req, base):
    """Operation rules for the shared human-confirmed envelope; the positive project_id is checked there."""
    if req.keys() - (base | {"reason", "preview_hash"}):
        return "unknown_field"
    if not valid_text(req.get("reason"), 2000):
        return "bad_reason"
    if not valid_hash(req.get("preview_hash")):
        return "bad_preview_hash"
    return None


def _patient_lock(db, pid):
    """The worker's own non-blocking lock for this patient (fd), or None when busy or unavailable."""
    import patient_context_refresh_selection
    return patient_context_refresh_selection._patient_lock(db, pid)


def apply_tx(ledger, req, now, *, cfg=None, filesystem_changes=None):
    """Release the patient's holds inside the caller's receipt transaction; return (error, extra).

    The patient's lock is taken without waiting and held until the receipt commits, so a worker
    cannot select the patient in the meantime. A unit already suspended keeps running regardless: it
    gives the lock up while it waits and takes it back on resume without waiting
    (``patient_context_refresh.py`` around ``_release_patient_lock``). What keeps such a unit from
    saving its older retry state over the release is the save's own checks: this runs under the
    receipt's BEGIN IMMEDIATE; the progress row is written as a new row (``_replace``), which moves
    the patient's ``_published_version`` fence; and the scan rows are rewritten in place, which
    changes ``_scan_sig``, so the save reads as moved and is refused. Rewriting the scan rows in
    place keeps the row the readers choose."""
    db = ledger.db
    pid = req["project_id"]
    if cfg is None:
        try:  # an unreadable configuration is None, never the defaults (which read as enabled)
            cfg = load_config_checked(wait=False)  # never wait out a settings update inside the receipt transaction
        except (OSError, ValueError):
            cfg = None
    fd = _patient_lock(db, pid)
    if fd is None:
        return "patient_busy", {}
    if filesystem_changes is not None:
        filesystem_changes.callback(os.close, fd)
    try:
        # one plan: the rows the hash approves are the rows written and the counts the receipt keeps
        found, targets, revision = _plan(db, pid, cfg, now)
        if found["refusal"] is not None:
            return found["refusal"], {}
        if found["preview_hash"] != req["preview_hash"]:
            return "preview_changed", {}
        db.execute("SAVEPOINT patient_context_recheck")
        for kind, artifact_id, content, doc, meta, _ in targets:
            if kind == "progress":
                state._replace(ledger, state.PROGRESS, pid, _released(doc), meta)
                continue
            changed = db.execute("UPDATE artifacts SET content=? WHERE artifact_id=? AND kind=? AND project_id=? "
                                 "AND content=?", (json.dumps(_released(doc), ensure_ascii=False), artifact_id,
                                                   state.SCAN, pid, content)).rowcount
            if changed != 1:
                db.execute("ROLLBACK TO patient_context_recheck")
                db.execute("RELEASE patient_context_recheck")
                return "preview_changed", {}
        try:
            error = "preview_changed" if patient_context_room_links.revision(pid) != revision else None
        except ValueError:
            error = "input_unverified"
        if error:
            db.execute("ROLLBACK TO patient_context_recheck")
        db.execute("RELEASE patient_context_recheck")
        if error:
            return error, {}
    finally:
        if filesystem_changes is None:
            os.close(fd)
    return None, {"reason": req["reason"], "released": found["released"], "rows": found["rows"],
                  "codes": found["codes"]}
