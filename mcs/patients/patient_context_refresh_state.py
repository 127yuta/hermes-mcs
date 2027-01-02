"""Patient context contracts, artifact identity and shared execution dependencies."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
import hashlib
import json
import math
import re
import time as time
import fetch_job_kinds
import writer_lock
from writer_lock import acquire_run_lock as acquire_run_lock
import local_llm
import cloud_inference
import inference_baseline
import inference_dependency_loss as dependency_loss
import patient_context_artifacts as context_artifacts
from clinical_chunking import PLAN_VERSION
from mcs_queries import JST
from mcs_util import KNOWN_ERROR_CODES, loads_dict, valid_hash
from inference_version import CURRENT_VERSION, VERSION_KEY, current_meta_pred
import patient_context_plan as context_plan
import mcs_queries as context_queries
import patient_context_quality_identity as quality_identity



KIND = "patient_context_v1"


LEGACY_KIND = "patient_context_nightly_v1"


SCAN = "patient_context_scan_v1"


CHUNK = "patient_context_scan_chunk_v1"


SCAN_RESCAN = "patient_context_scan_rescan_v1"


CHUNK_RESCAN = "patient_context_scan_rescan_chunk_v1"


PROGRESS = "patient_context_progress_v1"


# One row at project_id 0: the work-state counts of the worker's last complete status pass.
WORK_COUNTS = "patient_context_work_counts_v1"


QUALITY = "patient_context_summary_quality_v1"


QUALITY_FAIL = "patient_context_summary_quality_fail_v1"


QUALITY_PASS = "patient_context_summary_quality_pass_v1"


QUALITY_REPAIR = "patient_context_summary_quality_repair_v1"


QUALITY_REPAIR_CANDIDATE = "patient_context_summary_quality_repair_candidate_v1"


QUALITY_RETRY = "patient_context_summary_quality_retry_v1"


QUALITY_CLAIM = fetch_job_kinds.PATIENT_CONTEXT_SUMMARY_QUALITY_CLAIM


QUALITY_SKIP = "patient_context_summary_quality_skipped_v1"


SOURCE_REPAIR = "patient_context_source_quality_repair_v1"


SOURCE_REPAIR_CANDIDATE = "patient_context_source_quality_repair_candidate_v1"


_INTERNAL_PROOF = "__mcs_internal_proof_v1"


CONTRACT = "patient-context-nightly/1"


SUMMARY_CONTRACT = "patient-context-summary/1"


CALL_SECONDS = 300


# Contract generations, raised by hand. Raise one when a change alters what a
# scan stores (planning, the scan request, quote validation) or what an overview
# selects and reads (fact selection, read-time projection, dependency loss). An
# edit that keeps that output keeps the generation, so stored scans and overviews
# stay current across releases. tests/patients/test_context_contract_split.py
# makes every edit of the bound modules state which of the two it is.
# Scan generation 5 shipped in v1.5.0. Its digest may change only for edits that
# preserve what a scan stores.
SCAN_GENERATION = 5
SUMMARY_GENERATION = 1

# Failure-retry handling generation, raised by hand when retry semantics change.
RETRY_GENERATION = 1

# Generation 1 keeps the identity stored artifacts already carry.
_FIRST_GENERATION = {
    "scan": "ae22b17c9f9ad0ce1f3c230e508a1a981e80ef0442d43855da5ec96cb76e678e",
    "summary": "be58533d66cdb3292212e8c508c58c64472dccbdf378260900e216ce1a8048bc",
}


def _generation_code(name, generation):
    if generation == 1:
        return _FIRST_GENERATION[name]
    return hashlib.sha256(f"patient-context-code/1:{name}:{generation}".encode()).hexdigest()


# Scan contract: the code that plans chunks, asks for and quotes source facts.
# Facts store no read-time interpretation (temporal is computed on reading).
_SCAN_CODE = _generation_code("scan", SCAN_GENERATION)


# Summary contract: fact selection, read-time temporal projection and
# dependency loss. Lane rotation and the bookmark planner only schedule work.
_SUMMARY_CODE = _generation_code("summary", SUMMARY_GENERATION)


COMMIT_MARGIN = cloud_inference.COMMIT_MARGIN
RUN_LOCK_WAIT_S = 60


def wait_run_lock(*, deadline=None, fence=None, fence_every_s=1.0):
    """Wait up to ``RUN_LOCK_WAIT_S`` for the run lock; returns ``(fd, waited)``.

    The tick and lane 2 hold the lock for minutes, so one try almost always
    loses. ``deadline`` is the unit deadline: the wait stops ``COMMIT_MARGIN``
    before it. The lock entry and the clock are this module's, which tests replace."""
    return writer_lock.poll_run_lock(
        RUN_LOCK_WAIT_S, acquire=lambda: acquire_run_lock(), clock=time,
        deadline=None if deadline is None else deadline - COMMIT_MARGIN,
        fence=fence, fence_every_s=fence_every_s)


_quality_kind = context_artifacts.quality_kind


def _quality_expected(identity, fid, selected):
    return quality_identity.patient_quality_expected(identity, fid, selected)


# The outcome of a quality step that did not pass is kept as ``quality_state``: on the source's
# scan row for an audit (lane C) and on the patient's progress row for the overview (lane A).
# It is the deferral reason without the prefix of its purpose.
SOURCE_QUALITY, SUMMARY_QUALITY = "source_quality_", "summary_quality_"


def quality_state(reason, prefix):
    """The quality state a deferral ``reason`` of one purpose (``prefix``) stands for, else None."""
    return reason[len(prefix):] if reason and reason.startswith(prefix) else None


def quality_refused(state):
    """The quality step judged against the material: held or failed."""
    return state in ("held", "failed")


def quality_unsettled(state):
    """A quality state that keeps the material out of use until an audit settles it: refused, or unknown."""
    return state in ("held", "failed", "unknown")


# An overview check that ended unsettled waits under the key of the input it was given
# (``quality_hold_key`` on the progress row): a failure until that input changes; a hold or an
# unknown, which may also pass by itself, for a wait that doubles while the same verdict repeats
# on that input, up to this many seconds. A changed input leaves only the plain retry time.
SUMMARY_QUALITY_WAIT_MAX_S = 3 * 3600


class Deferred(Exception):
    """Admission or remaining time is unavailable; no attempt is charged to the unit."""


# The gate at which a quality step (or the save-time quality check) ended without
# passing. Observation only: a recorded code never decides an outcome.
QUALITY_DETAIL_CODES = frozenset({
    # live refusals of the step's current() check
    "deadline", "admission", "writer_changed", "jev_key_changed", "cloud_key_changed",
    "semantic_config_invalid", "semantic_off", "jev_withheld", "jev_scope_excluded",
    "skip_condition_changed", "skip_condition_unread", "patient_paused", "cloud_stopped",
    "assessment_changed", "config_changed", "claim_lost",
    # changed inputs
    "summary_changed", "identity_changed", "chunks_changed", "scope_excluded",
    # the read fence
    "own_write_mismatch", "version_unwitnessed", "witness_mismatch", "replay_commit",
    # steps that end without raising
    "origin_unverified", "jev_unavailable", "jev_window_closed", "jev_usage_unread", "jev_circuit_unclassified",
    "claim_unavailable", "failure_recorded", "jev_client_hooks", "request_problem", "retry_wait", "retry_held",
    "jev_not_evaluated", "prior_failure_blocks_skip", "skip_unrecorded", "candidate_failed",
    # repairs
    "cloud_off", "repair_profile", "repair_budget", "repair_deadline", "repair_prompt_capacity",
    "repair_dispatch", "repair_evidence_held", "repair_slot_unknown", "repair_deferred",
    "repair_local_wait", "repair_local_capacity", "repair_local_held",
    "repair_other_spent", "repair_evidence_unresolved", "repair_headerless_work",
    # the save-time check
    "save_proof_unread", "save_proof_changed", "save_policy_changed", "save_receipt_invalid",
    "save_repair_unverified",
    # Deferred codes a quality step raises (ValueError codes are in KNOWN_ERROR_CODES)
    "patient_summary_quality_lock", "patient_summary_quality_budget_changed",
    "patient_summary_quality_source_changed", "patient_context_source_repair_changed",
    "patient_context_source_repair_lock", "patient_context_capacity_or_deadline",
    "patient_context_admission_deferred", "patient_context_turn_busy",
    "patient_context_endpoint_unsent", "patient_context_endpoint_unavailable",
})


_QUALITY_DETAIL_TYPE = re.compile(r"[A-Z][A-Za-z0-9]{0,69}(?:Error|Exception|Stale|Fallback)")


_quality_detail = ContextVar("patient_context_quality_detail", default=None)


@contextmanager
def capture_quality_detail():
    """Collect the first gate code that the quality checks in this scope record."""
    detail = {"code": None}
    token = _quality_detail.set(detail)
    try:
        yield detail
    finally:
        _quality_detail.reset(token)


def record_quality_detail(code):
    """Note the gate that stops a quality check; the first code in a scope stands.

    Nothing reads the note back to decide an outcome, and outside a capture it is dropped."""
    detail = _quality_detail.get()
    if detail is not None and detail["code"] is None:
        detail["code"] = code


def bounded_quality_detail(value):
    """A fixed gate code, a shared error code or an exception type name; else ``unclassified``."""
    if type(value) is str and (value in QUALITY_DETAIL_CODES or value in KNOWN_ERROR_CODES
                               or _QUALITY_DETAIL_TYPE.fullmatch(value)):
        return value
    return "unclassified"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def _credential_tag(jev_key, cloud_key):
    """Fingerprint the Jev and cloud keys so a key change invalidates work without keeping the keys."""
    return _digest([str(key) if key else None for key in (jev_key, cloud_key)])


def quality_credential_tag(cfg):
    """Fingerprint only the credentials the configured quality path can use."""
    import cloud_policy
    import extract_llm
    import semantic_policy
    _, _, jev_key = semantic_policy.patient_quality_config(cfg)
    return _credential_tag(jev_key, cloud_policy.selected_key(extract_llm.HOME, cfg))


def _digest_iter(items):
    """_digest(list(items)) without holding the items: same bytes, one item at a time."""
    h = hashlib.sha256(b"[")
    for n, item in enumerate(items):
        h.update(((b"," if n else b"") + json.dumps(item, sort_keys=True, ensure_ascii=False,
                                                    separators=(",", ":")).encode()))
    h.update(b"]")
    return h.hexdigest()


_facts_sig = context_artifacts.facts_signature


def _settings_shape(value):
    """有効な設定辞書ならそのまま、それ以外は None。enabled・publication 以外のキーや真偽値でない値は不正。"""
    if (not isinstance(value, dict) or set(value) - {"enabled", "publication"}
            or any(type(v) is not bool for v in value.values())):
        return None
    return value


def config_diagnosis(cfg):
    """患者コンテキストの設定読取の一本化（#1906）。省略・旧設定のみ・新旧併存・明示停止・設定不正を区別する。

    返すのは読取の診断だけで、生成や公開の許可は従来どおり ``options`` の解決に従う。
    旧設定だけが停止の時に新しい空辞書が加わると停止の意思が見えなくなるため、その併存を
    ``legacy_stop_shadowed`` として明示する。診断は設定の補完・有効化には使わない。"""
    if not isinstance(cfg, dict):
        # 設定そのものが読めない時は省略ではなく不正として閉じる（従来どおり）。
        return {"source": "invalid", "invalid": True, "effective": {"enabled": False, "publication": False},
                "stopped_explicitly": False, "legacy_stop_shadowed": False, "legacy": None, "current": None}
    ext = cfg.get("extract", {})
    if not isinstance(ext, dict):
        return {"source": "invalid", "invalid": True, "effective": {"enabled": False, "publication": False},
                "stopped_explicitly": False, "legacy_stop_shadowed": False, "legacy": None, "current": None}
    has_new = "patient_context" in ext
    has_old = "patient_context_nightly" in ext
    raw_new, raw_old = ext.get("patient_context"), ext.get("patient_context_nightly")
    new_shape = _settings_shape(raw_new) if has_new else None
    old_shape = _settings_shape(raw_old) if has_old else None
    invalid = (has_new and new_shape is None) or (has_old and old_shape is None)
    if not has_new and not has_old:
        source = "omitted"
    elif has_new and has_old:
        source = "both"
    elif has_new:
        source = "current"
    else:
        source = "legacy_only"
    chosen = new_shape if has_new else old_shape
    if chosen is None and (has_new or has_old):
        effective = {"enabled": False, "publication": False}
    else:
        base = chosen or {}
        effective = {k: base.get(k, True) for k in ("enabled", "publication")}
    legacy_stop_shadowed = bool(
        has_new and new_shape is not None and not new_shape
        and old_shape is not None and old_shape.get("enabled") is False)
    # #2036 生成と公開の停止を別々に診断する。解決（``options``）の新旧優先規則は変えず、
    # 側面ごとに指定元・明示停止・実効値と、旧側の停止が引き継がれなかった理由を分離する。
    aspects = {}
    for key in ("enabled", "publication"):
        old_stop = bool(has_old and old_shape is not None and old_shape.get(key) is False)
        explicit_true_new = bool(has_new and new_shape is not None and new_shape.get(key) is True)
        # 新しい辞書があると旧側は丸ごと読まれない。そこで旧側の停止が実効値に残らない時は引き継がれなかったと診断する。
        not_carried = bool(has_new and not invalid and old_stop and effective.get(key) is not False)
        aspects[key] = {
            "source": ("current" if has_new else "legacy") if (has_new or has_old) else "default",
            "explicitly_stopped": chosen is not None and chosen.get(key) is False,
            "explicitly_enabled": chosen is not None and chosen.get(key) is True,
            "effective": effective.get(key),
            "legacy_stop_not_carried": not_carried,
            # 新側の明示的な有効指定と、省略による既定値での上書きを区別する。意図は推測せず指定の差だけを返す。
            "legacy_loss_reason": ("new_explicit_true" if explicit_true_new else "new_omitted") if not_carried else None,
        }
    return {"source": source, "invalid": invalid, "effective": effective,
            "stopped_explicitly": chosen is not None and chosen.get("enabled") is False,
            "legacy_stop_shadowed": legacy_stop_shadowed,
            "aspects": aspects,
            "legacy": old_shape if has_old else None, "current": new_shape if has_new else None}


def options(cfg):
    """Enabled by default; explicit opt-out and malformed settings stay closed."""
    return dict(config_diagnosis(cfg)["effective"])


def workday_window(now):
    """Return the current JST calendar day's id and next midnight."""
    stamp = datetime.fromtimestamp(now, JST)
    start = stamp.date()
    end = datetime.combine(start + timedelta(days=1), datetime.min.time(), JST)
    return start.isoformat(), end.timestamp()


def _latest_row(db, kind, pid, mid=None):
    """The newest matching stored record, or None only if the row is absent."""
    mid = None if kind in (SCAN, CHUNK) and mid == 0 else mid
    kinds = (kind, LEGACY_KIND) if kind == KIND else (kind,)
    return db.execute("SELECT content,meta FROM artifacts WHERE kind IN ("
                      + ",".join("?" for _ in kinds) + ") AND project_id=? "
                      "AND message_id IS ? AND " + current_meta_pred("meta", target=CURRENT_VERSION)
                      + " ORDER BY +artifact_id DESC LIMIT 1",
                      (*kinds, pid, mid)).fetchone()


def _latest(db, kind, pid, mid=None):
    row = _latest_row(db, kind, pid, mid)
    return (loads_dict(row[0]) or {}, loads_dict(row[1]) or {}) if row else ({}, {})


def _prior_to_candidates(db, query, params, before_id):
    """First non-private record, including an unreadable or withdrawn one. Never skip that boundary."""
    return db.execute(query + " AND artifact_id<? AND CASE WHEN json_valid(meta) THEN "
                      "json_type(meta,'$.published') END IS NOT 'false' ORDER BY +artifact_id DESC LIMIT 1",
                      (*params, before_id)).fetchone()


def _overview_rows(db, pid):
    """Return the latest candidate and its live predecessor. Never read the archive here."""
    query = ("SELECT artifact_id,content,meta FROM artifacts WHERE kind IN (?,?) AND project_id=? "
             "AND message_id IS NULL AND " + current_meta_pred("meta", target=CURRENT_VERSION))
    params = (KIND, LEGACY_KIND, pid)
    rows = db.execute(query + " ORDER BY +artifact_id DESC LIMIT 2", params).fetchall()
    result = [(row[0], loads_dict(row[1]) or {}, loads_dict(row[2]) or {}) for row in rows]
    if len(result) == 2 and all(meta.get("published") is False for _, _, meta in result):
        # A second private candidate must not hide the current publication. Stop at
        # the first non-candidate, including a malformed record or a withdrawal.
        prior = _prior_to_candidates(db, query, params, result[-1][0])
        if prior and (meta := loads_dict(prior[2]) or {}).get("published") is True:
            result[1] = (prior[0], loads_dict(prior[1]) or {}, meta)
    return result


def _publication_fence(rows):
    """Bind both heads, including in-place changes hidden by a newer progress id."""
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _shown_row(db, pid):
    """The overview the display reads, as ``(artifact_id, content, meta)``.

    It is the newest row, or, while that row is not published, the published row kept beside it
    (``_replace(keep=...)``). The display's own checks decide whether it is shown; with no row
    the id is None."""
    rows = _overview_rows(db, pid)
    if not rows:
        return None, {}, {}
    shown = next((row for row in rows if row[2].get("published") is True), rows[0])
    return (None, {}, {}) if shown[2].get("invalidated") else shown


def _shown(db, pid):
    """The overview the display reads (``_shown_row``), as ``(content, meta)``."""
    return _shown_row(db, pid)[1:]


def _drop_kept_tx(db, pid):
    """Delete the published overview kept beside a newer one that is not published; returns whether one was."""
    if not db.in_transaction:
        raise RuntimeError("patient_context_source_transaction_required")
    rows = _overview_rows(db, pid)
    if len(rows) < 2 or rows[0][2].get("published") is True or rows[1][2].get("published") is not True:
        return False
    prior = db.execute("DELETE FROM artifacts WHERE artifact_id=? RETURNING *", (rows[1][0],)).fetchone()
    if prior is None:
        raise RuntimeError("patient_context_write_unverified")
    for witness in inference_baseline.retain_context_tx(db, inference_baseline.OVERVIEW, pid, [prior]):
        inference_baseline.verify_tx(db, witness)
    return True


def _published_version(db, pid):
    """Newest context/progress row of this patient: the selection-time
    inputs are stale once it moves."""
    return db.execute("SELECT MAX(+artifact_id) FROM artifacts WHERE project_id=? "
                      "AND kind IN (?,?,?) AND " + current_meta_pred("meta", target=CURRENT_VERSION),
                      (pid, KIND, LEGACY_KIND, PROGRESS)).fetchone()[0]


def _artifact_meta(kind, meta, mid):
    meta = {**meta, VERSION_KEY: CURRENT_VERSION}
    if kind in (SCAN, CHUNK, SCAN_RESCAN, CHUNK_RESCAN):
        meta.setdefault("source_key", mid if mid is not None else 0)
    if kind in (SCAN, SCAN_RESCAN):
        meta['backend_slot'] = _digest([meta.get('contract'), meta.get('provider'),
                                        meta.get('source_binding'), _local_producer(meta)])
    return meta


def _local_producer(meta):
    """The local model of a locally produced row; a cloud row never depends on it."""
    return None if meta.get("provider") else (meta.get("provenance") or {}).get("model")


def _unit_key(source_sig, chunk_span, contract, provider, local_model, occurrence):
    """One source unit per input, scan contract and producing backend.

    `provider` is the route's provider (a local fallback keeps its cloud route),
    so a fallback unit never collides with a plain local unit of the same model."""
    return _digest([source_sig, chunk_span, contract, provider, local_model, occurrence])


def _stored_unit_key(meta, chunk_span):
    """The unit key of a stored source unit, from its own backend identity."""
    return _unit_key(meta["source_sig"], chunk_span, meta["contract"],
                     meta.get("provider") or meta.get("route_provider"),
                     _local_producer(meta), meta["source_occurrence"])


# What an audit, its hold or a retry records on a scan row. The rest of the row is the scan's own result.
_scan_audit_fields = frozenset((
    "audited", "audited_chunks_sig", "source_quality_audit_key", "source_quality_state",
    "quality_state", "quality_hold_key", "quality_repeats", "quality_reask_at", "quality_reask_local", "quality_refused_sig",
    "failure", "failure_breakdown", "failure_at", "held", "attempts", "next_try",
    "checks", "retry_generation", "retry_model", "same_reason", "same_reason_streak"))


def _same_scan(saved, content):
    """Whether ``content`` only updates the audit state of a completed scan and can be retained in its place.

    A row that now fails or is held is never retained later, so writing one still displaces the scan."""
    return inference_baseline.scan_completed(content) and all(
        saved.get(key) == content.get(key) for key in (saved.keys() | content.keys()) - _scan_audit_fields)


def _same_result(row, content, meta):
    """Only an exact rewrite leaves all of the existing evidence in place."""
    return (row["model"] == meta.get("model", "") and row["meta"] == json.dumps(meta, ensure_ascii=False)
            and row["content"] == json.dumps(content, ensure_ascii=False))


def _replace(ledger, kind, pid, content, meta, mid=None, *, write_count=None, keep=None):
    """Write the row in place of the current rows of its slot; ``keep`` names one row to leave."""
    # Linked summaries have no messages row; their checkpoint is patient-scoped.
    meta = _artifact_meta(kind, meta, mid)
    mid = None if kind in (SCAN, CHUNK) and mid == 0 else mid
    kinds = (kind, LEGACY_KIND) if kind == KIND else (kind,)
    # Keep previous inference generations and distinct original karte records.
    deleted = ledger.db.execute("DELETE FROM artifacts WHERE artifact_id IS NOT ? AND kind IN ("
                      + ",".join("?" for _ in kinds) + ") AND project_id=? AND message_id IS ? AND "
                      + current_meta_pred("meta", target=CURRENT_VERSION)
                      + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') END IS ?"
                      + (" AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.backend_slot') END=?" if kind == SCAN else "")
                      + (" AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.chunk_key') END=?" if kind == CHUNK else "")
                      + (" RETURNING *" if kind in (KIND, SCAN, CHUNK) else ""),
                      (keep, *kinds, pid, mid, meta.get("source_key"), *([meta['backend_slot']] if kind == SCAN else []),
                       *([meta["chunk_key"]] if kind == CHUNK else [])))
    witnesses = []
    if kind == SCAN:
        witnesses = inference_baseline.retain_context_tx(
            ledger.db, inference_baseline.SCAN, pid, deleted.fetchall(),
            rewritten=lambda saved, prior: prior.get("source_sig") == meta.get("source_sig") and _same_scan(saved, content))
    elif kind in (KIND, CHUNK):
        displaced = deleted.fetchall()
        if kind == KIND:
            changed = meta.get("published") is not True or not any(
                row["kind"] == kind and _same_result(row, content, meta) for row in displaced)
            witnesses = inference_baseline.retain_context_tx(
                ledger.db, inference_baseline.OVERVIEW, pid, displaced, changed=changed)
        elif displaced:
            # Older parts without a unit key are displaced only by this per-part delete.
            witnesses = inference_baseline.retain_chunks_tx(ledger.db, pid, displaced)
    artifact_id = ledger.artifact_add_tx(kind, json.dumps(content, ensure_ascii=False),
                                         project_id=pid, message_id=mid, model=meta.get("model", ""), meta=meta)
    for witness in witnesses:
        inference_baseline.verify_tx(ledger.db, witness)
    if write_count is not None:
        if deleted.rowcount < 0:
            raise ValueError("patient_context_source_adoption_changed")
        write_count[0] += deleted.rowcount + 1 + sum(row["inserted"] for row in witnesses)
    elif not _adoption_artifact_matches(ledger.db, artifact_id, kind, pid, mid, content, meta):
        raise RuntimeError("patient_context_write_unverified")
    return artifact_id


def _retire_source_tx(db, pid, scope, params):
    """Preserve the original rows before retirement changes their metadata."""
    if not db.in_transaction:
        raise RuntimeError("patient_context_source_transaction_required")
    rows = db.execute("SELECT * FROM artifacts " + scope + " ORDER BY artifact_id DESC", params).fetchall()
    witnesses = inference_baseline.retain_source_tx(db, pid, rows)
    changed = db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',json('true')) " + scope, params)
    if changed.rowcount != len(rows):
        raise RuntimeError("patient_context_write_unverified")
    for witness in witnesses:
        inference_baseline.verify_tx(db, witness)


def _retire_cloud_scan_tx(ledger, pid, mid, source_key, source_sig):
    """Take one source input's cloud scan and its units out of every selection.

    Local work replaced their paid requests, so their receipts can never verify again. The
    rows stay as invalidated history, like the scan rows of a source that changed."""
    scope = (
        "WHERE kind IN (?,?) AND project_id=? AND message_id IS ? AND "
        + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') IS ? "
        "AND json_extract(meta,'$.source_sig') IS ? AND json_type(meta,'$.provider')='object' "
        "AND json_extract(meta,'$.invalidated') IS NOT 1 END")
    _retire_source_tx(ledger.db, pid, scope, (SCAN, CHUNK, pid, mid or None, source_key, source_sig))


def _retire_local_unit_tx(ledger, pid, unit_key):
    """Take the stored rows of one local source unit, which its checkpoint never moved past, out of every selection.

    A local unit is free to run again. The rows stay as invalidated history until the unit's
    next save replaces every row of its key (:func:`_save_source_chunk_tx`)."""
    scope = (
        "WHERE kind=? AND project_id=? AND " + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.unit_key') IS ? "
        "AND json_type(meta,'$.provider') IS NULL AND json_extract(meta,'$.invalidated') IS NOT 1 END")
    _retire_source_tx(ledger.db, pid, scope, (CHUNK, pid, unit_key))


def _save_source_chunk_tx(ledger, pid, mid, source_key, chunk_span, facts, meta):
    """Replace one source unit and its dependency record within the borrowed writer transaction."""
    if not ledger.db.in_transaction:
        raise RuntimeError("patient_context_source_transaction_required")
    unit_key = _stored_unit_key(meta, chunk_span)
    parts = max(1, math.ceil(len(facts) / context_plan.MAX_SOURCE_FACTS))
    # A unit's complete shard set and cursor advance have one owner TX.
    # An empty successful unit still proves its source interval was visited.
    replaced_ids = [row[0] for row in ledger.db.execute("SELECT artifact_id FROM artifacts WHERE kind=? AND project_id=? AND "
        + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.unit_key') END=?", (CHUNK, pid, unit_key))]
    loss_snapshot = dependency_loss.capture_tx(ledger.db, pid, mid, artifact_ids=replaced_ids,
        **({"source_key": source_key} if isinstance(source_key, str) else {})) if replaced_ids else None
    displaced = ledger.db.execute("DELETE FROM artifacts WHERE kind=? AND project_id=? AND "
        + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.unit_key') END=? RETURNING *",
        (CHUNK, pid, unit_key)).fetchall()
    shards = [
        ({"chunk_span": chunk_span, "part": part, "parts": parts,
          "facts": facts[part * context_plan.MAX_SOURCE_FACTS:(part + 1) * context_plan.MAX_SOURCE_FACTS]},
         {**meta, "unit_key": unit_key, "chunk_key": _digest([unit_key, part])})
        for part in range(parts)]
    # A unit is one result. Even a change confined to the last part displaces the entire set.
    rewritten = len(displaced) == parts and all(
        row["message_id"] == (mid or None) and _same_result(row, body, _artifact_meta(CHUNK, info, mid))
        for row, (body, info) in zip(sorted(displaced, key=lambda r: r["artifact_id"]), shards))
    witnesses = inference_baseline.retain_chunks_tx(ledger.db, pid, displaced, changed=not rewritten)
    replacement_ids = [_replace(ledger, CHUNK, pid, body, info, mid) for body, info in shards]
    if loss_snapshot is not None:
        dependency_loss.record_tx(ledger.db, loss_snapshot, replacement_ids=replacement_ids)
    for witness in witnesses:
        inference_baseline.verify_tx(ledger.db, witness)
    return replacement_ids


def _invalidate_rescan_tx(ledger, pid, source_key, *, keep_signal=None, write_count=None):
    """Retire hidden rescan rows of one source; active scan rows are never touched."""
    if not ledger.db.in_transaction:
        raise RuntimeError("patient_context_source_transaction_required")
    signal_clause = ""
    params = [SCAN_RESCAN, CHUNK_RESCAN, pid, source_key]
    if keep_signal is not None:
        signal_clause = " AND COALESCE(json_extract(meta,'$.rescan_signal_key'),'')<>?"
        params.append(keep_signal)
    cur = ledger.db.execute(
        "UPDATE artifacts SET meta=json_set(meta,'$.invalidated',json('true')) "
        "WHERE kind IN (?,?) AND project_id=? AND " + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') END IS ? "
        "AND json_extract(meta,'$.invalidated') IS NOT 1" + signal_clause,
        params)
    if write_count is not None:
        if cur.rowcount < 0:
            raise ValueError("patient_context_source_adoption_changed")
        write_count[0] += cur.rowcount
    return cur.rowcount


def _save_rescan_chunk_tx(ledger, pid, mid, source_key, chunk_span, facts, meta, rescan_signal_key, *, write_count=None):
    """Write one hidden rescan unit without touching the active rows of the same unit key."""
    if not ledger.db.in_transaction:
        raise RuntimeError("patient_context_source_transaction_required")
    unit_key = _stored_unit_key(meta, chunk_span)
    parts = max(1, math.ceil(len(facts) / context_plan.MAX_SOURCE_FACTS))
    replacement_ids = []
    for part in range(parts):
        content = {"chunk_span": chunk_span, "part": part, "parts": parts,
                   "facts": facts[part * context_plan.MAX_SOURCE_FACTS:(part + 1) * context_plan.MAX_SOURCE_FACTS]}
        row_meta = _artifact_meta(CHUNK_RESCAN, {**meta, "unit_key": unit_key,
            "chunk_key": _digest([unit_key, part]), "rescan_signal_key": rescan_signal_key}, mid)
        mid_value = None if mid == 0 else mid
        replacement_ids.append(ledger.artifact_add_tx(
            CHUNK_RESCAN, json.dumps(content, ensure_ascii=False), project_id=pid,
            message_id=mid_value, model=row_meta.get("model", ""), meta=row_meta))
    if write_count is not None:
        write_count[0] += len(replacement_ids)
    return replacement_ids


def _write_rescan_scan_tx(ledger, pid, content, meta, mid, rescan_signal_key, *, write_count=None):
    """Write the newest hidden rescan checkpoint, invalidating earlier hidden checkpoints of its signal."""
    if not ledger.db.in_transaction:
        raise RuntimeError("patient_context_source_transaction_required")
    row_meta = _artifact_meta(SCAN_RESCAN, {**meta, "rescan_signal_key": rescan_signal_key}, mid)
    mid_value = None if mid == 0 else mid
    cur = ledger.db.execute(
        "UPDATE artifacts SET meta=json_set(meta,'$.invalidated',json('true')) "
        "WHERE kind=? AND project_id=? AND message_id IS ? AND " + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') END IS ? "
        "AND COALESCE(json_extract(meta,'$.rescan_signal_key'),'')=? "
        "AND json_extract(meta,'$.invalidated') IS NOT 1",
        (SCAN_RESCAN, pid, mid_value, row_meta.get("source_key"), rescan_signal_key))
    artifact_id = ledger.artifact_add_tx(SCAN_RESCAN, json.dumps(content, ensure_ascii=False),
        project_id=pid, message_id=mid_value, model=row_meta.get("model", ""), meta=row_meta)
    if write_count is not None:
        if cur.rowcount < 0:
            raise ValueError("patient_context_source_adoption_changed")
        write_count[0] += cur.rowcount + 1
    return artifact_id


def _adoption_artifact_matches(db, artifact_id, kind, pid, mid, content, meta):
    meta = _artifact_meta(kind, meta, mid)
    mid = None if kind in (SCAN, SCAN_RESCAN) and mid == 0 else mid
    row = db.execute("SELECT kind=?,project_id=?,message_id IS ?,content=?,model=?,meta=? "
        "FROM artifacts WHERE artifact_id=?", (kind, pid, mid, json.dumps(content, ensure_ascii=False),
        meta.get("model", ""), json.dumps(meta, ensure_ascii=False), artifact_id)).fetchone()
    return row is not None and all(value == 1 for value in row)


def _adoption_epoch_expected(db):
    row = db.execute("SELECT job_id,payload FROM fetch_jobs WHERE kind='semantic_sched' "
                     "AND project_id=0 AND message_id=0").fetchone()
    if row is None:
        return None
    state = loads_dict(row[1])
    value = state.get('analysis_epoch', 0) if isinstance(state, dict) else None
    if type(value) is not int or not 0 <= value < 2**63 - 1:
        raise ValueError("patient_context_source_adoption_epoch")
    expected = db.execute("SELECT json_set(?, '$.analysis_epoch', ?)", (row[1], value + 1)).fetchone()[0]
    return row[0], expected


def _contract():
    """Scan contract: code and versions only, never a backend or model name.

    Extraction generations are not part of it: each source signature binds the
    items and summaries the scan reads. ``context`` stays for the item
    derivation code that the signature does not hash."""
    import extract_llm
    return {"version": CONTRACT, VERSION_KEY: CURRENT_VERSION, "chunks": PLAN_VERSION, "facts": 2,
            "scan_code": _SCAN_CODE, "context": extract_llm.PATIENT_CONTEXT_VERSION}


def _prior_scan_contracts():
    """The scan contracts of the earlier scan generations, newest first.

    Only ``scan_code`` differs from the current contract: a stored result of one stays
    readable until the current generation replaces it. A different plan, fact or
    item-derivation version is never among them."""
    current = _contract()
    return [{**current, "scan_code": _generation_code("scan", generation)}
            for generation in range(SCAN_GENERATION - 1, 0, -1)]


def _prior_scan_contract(contract):
    """Whether ``contract`` is one of ``_prior_scan_contracts``."""
    return isinstance(contract, dict) and contract in _prior_scan_contracts()


def _summary_contract():
    """Summary contract: selection, read-time projection and dependency loss."""
    return {"version": SUMMARY_CONTRACT, "code": _SUMMARY_CODE}


def _checks():
    """Retry marker: a contract code change reopens exhausted retries."""
    return _digest([_SCAN_CODE, _SUMMARY_CODE])


def _rescan_signal(cfg):
    """The retry signal of one hidden rescan attempt."""
    return _digest(["patient-context-rescan/1", _checks(), RETRY_GENERATION, local_llm.resolve(cfg)[1]])


def _route(cfg, pid=None):
    """Accepted provenance for this patient: the scan contract, the eligible cloud provider and the local model."""
    import cloud_inference
    import cloud_policy
    route = {"contract": _contract(), "provider": None,
             "local_model": local_llm.resolve(cfg)[1], "local_model_pinned": True}
    if pid is not None:
        settings = cloud_inference.resolve_cloud_settings(cfg)
        if (settings["mode"] == "on"
                and cloud_policy.eligible(settings, "patient_context", pid)):
            route["provider"] = cloud_inference.cloud_provider_contract(cfg, route="patient_context", purpose="patient_context")
    return route


def _local_provenance(cfg):
    return {"backend": "local", "model": local_llm.resolve(cfg)[1], "profile": None}


def _cloud_provenance(provider_contract, model, selection):
    return {"backend": provider_contract.get("backend"), "model": model,
            "profile": (selection or {}).get("profile")}


# Backend identity of one artifact, copied as a whole whenever a row is reused.
_BACKEND_KEYS = ("contract", "provider", "route_provider", "local_fallback", "model", "provenance", "sent_provider")


def _record_backend(meta, provenance, *, provider=None, route_provider=None, sent_provider=None):
    """Record which backend produced this artifact; a local result under a cloud route is a fallback.

    ``sent_provider`` is the contract that actually answered when another provider stood in
    for a stopped one; ``provider`` stays the route's, so the artifact remains current."""
    for key in ("provider", "route_provider", "local_fallback", "sent_provider"):
        meta.pop(key, None)
    if provider is not None:
        meta["provider"] = provider
        if sent_provider is not None:
            meta["sent_provider"] = sent_provider
    elif route_provider is not None:
        meta.update(route_provider=route_provider, local_fallback=True)
    meta.update(model=provenance["model"], provenance=provenance)


def _sources_intact(sources):
    return all(context_plan.source_usable(source) or source.get("body_state") == "deleted"
               or source.get("body_state") in (None, "full") and source.get("body_length") == 0
               for source in sources)


def _cloud_input_binding(db, pid, snapshot):
    """Bind paid-response adoption to original occurrences as well as the input contract.

    This is the overview's binding: its input is every source of the patient. A scan binds to
    its own source instead (:func:`_cloud_scan_binding`)."""
    pairs = [(pid, source['message_id']) for source in snapshot['sources'] if source['source'] == 'chat']
    bindings = []
    for offset in range(0, len(pairs), 64):
        bindings.extend(dependency_loss.source_bindings(db, pairs[offset:offset + 64]))
    for source in snapshot['sources']:
        if isinstance(context_plan.source_key(source), str):
            bindings.append(dependency_loss.source_binding(db, pid, 0, source_key=context_plan.source_key(source)))
    if any(not valid_hash(binding) for binding in bindings):
        raise ValueError('patient_context_cloud_source_changed')
    # Signed without the summary contract: a summary-only code change keeps this binding.
    return _digest([snapshot['scan_source_sig'], snapshot['contract'], snapshot['route']['provider'], bindings,
                    [(context_plan.source_key(s), s.get('first_seen')) for s in snapshot['sources']]])


def _cloud_scan_binding(source_sig, contract, provider, occurrence):
    """Bind one source's paid scan answers to that source's own input.

    A scan asks the cloud about one source, so the patient's other sources are no part of what
    its answer depends on: the source signature, the scan contract, the provider and the
    original occurrence are. The chunk span needs no place here: every scan request carries its
    own span, and an answer is taken up only for the exact request."""
    return _digest(["scan", source_sig, contract, provider, occurrence])


route_accepts = context_artifacts.route_accepts


def _quality_assessment_code(scfg=None):
    """Read the quality-checking code identity without probing provider credentials."""
    return quality_identity.patient_quality_assessment_code(scfg)


def _quality_assessment_code_for_config(cfg):
    """Read the configured judge's quality code without probing provider credentials."""
    import semantic_policy
    scfg, _errors = semantic_policy.semantic_config(cfg, key_present=True)
    return _quality_assessment_code(scfg)


def _quality_assessment_for_config(cfg):
    """Read the configured judge's quality code and policy without probing provider credentials."""
    import semantic_policy
    scfg, _errors = semantic_policy.semantic_config(cfg, key_present=True)
    return _quality_assessment(scfg)


def _receipt_policies(cfg):
    """Return valid semantic policies for stored quality receipts without probing credentials.

    Automatic selection can produce Jev or local receipts. Pausing that selection
    must still let readers verify either result without enabling either judge."""
    import semantic_policy
    primary, errors = semantic_policy.semantic_config(cfg, key_present=True)
    if errors:
        return [], errors
    block = cfg.get("semantic", {})
    if "judge" in block:
        return [primary], []
    if block.get("mode") != "off":
        local = semantic_policy.local_fallback_candidate(primary)
        return ([primary, local] if local is not None else [primary]), []
    # Reconstruct the actual automatic policy, including its candidate
    # fingerprint. Pinning judge=local would identify a different candidate.
    cfg = {**cfg, "semantic": {k: v for k, v in block.items() if k != "mode"}}
    local_policy, local_errors = semantic_policy.semantic_config(cfg, key_present=False)
    if local_errors or local_policy["judge"] == primary["judge"]:
        return [primary], []
    policies = [primary, local_policy]
    # Shadow binds the judge selection rule as well as the actual judge.
    # The explicit off mode names fixed Jev, while an automatic Jev PASS
    # carries the pre-pause fingerprint. Canonical uses its approved rule.
    if primary["fact_source"] == "shadow":
        automatic_jev, jev_errors = semantic_policy.jev_scope_policy(cfg)
        if not jev_errors and automatic_jev["candidate_fingerprint"] != primary["candidate_fingerprint"]:
            policies.append(automatic_jev)
    for policy in policies[1:]:
        for key in ("mode", "project_ids", "daily_request_budget"):
            policy[key] = primary[key]
    return policies, []


def _quality_schedule_key(cfg, assessment=None):
    """Bind overview quality recheck scheduling to config, assessment code and judge policy."""
    if assessment is None:
        assessment = _quality_assessment_for_config(cfg)
    return _digest([cfg, assessment["code"], assessment["policy"]])


def _quality_assessment(scfg):
    """Bind quality-checking code and policy without spending or publication toggles."""
    import semantic_policy
    return {"code": _quality_assessment_code(scfg),
            "policy": semantic_policy.policy_fingerprint(scfg)}


def _cloud_wait_scope(cfg, snapshot):
    """What every not-sent wait of a patient depends on: the settings, the route and whether the cloud serves it."""
    return _digest([cfg, snapshot["route"], bool(snapshot.get("_cloud_scan"))])


def _cloud_wait_key(scope, unit):
    """The key a unit's not-sent wait is kept under: another setting or another input is another key."""
    return _digest([scope, unit])


def _valid_cloud_waits(waits):
    """The well-formed ``{key: [repeats, until]}`` entries of a stored progress row."""
    return {key: entry for key, entry in (waits.items() if isinstance(waits, dict) else ())
            if valid_hash(key) and isinstance(entry, list) and len(entry) == 2
            and type(entry[0]) is int and entry[0] >= 0
            and type(entry[1]) in (int, float) and 0 <= entry[1] < 2 ** 63}


def _cloud_waiting(waits, key, now):
    """Whether the unit still waits. A time further ahead than any wait (the clock went back) does not hold it."""
    entry = waits.get(key)
    return entry is not None and now < entry[1] <= now + SUMMARY_QUALITY_WAIT_MAX_S


def _next_cloud_waits(waits, key, now, *, refused):
    """The stored waits after the unit ``key`` ran: a unit that was not refused waits no longer.

    The first refusal sets no wait, so what the pass itself settled is taken up at once. From the
    second in a row the unit waits 60 seconds, doubled each time, up to
    ``SUMMARY_QUALITY_WAIT_MAX_S``. A count is forgotten a day after its wait ended, or when it ends
    further ahead than any wait (the clock went back). At most 128 are kept: this unit's, whose
    count could not grow otherwise, and the latest of the others."""
    waits = {name: entry for name, entry in _valid_cloud_waits(waits).items()
             if now - 86400 < entry[1] <= now + SUMMARY_QUALITY_WAIT_MAX_S}
    previous = waits.pop(key, None)
    kept = dict(sorted(waits.items(), key=lambda item: item[1][1], reverse=True)[:127 if refused else 128])
    if refused:
        repeats = previous[0] + 1 if previous is not None else 0
        wait = min(60 * 2 ** min(repeats - 1, 16), SUMMARY_QUALITY_WAIT_MAX_S) if repeats else 0
        kept[key] = [repeats, now + wait]
    return kept


def _source_sig(source):
    """Use a verified recorded signature only in a restored display snapshot."""
    return source.get("_recorded_sig") or context_plan.source_signature(source)


def _source_quality_hold_key(db, pid, cfg, source, chunks_sig):
    binding = dependency_loss.source_binding(db, pid, source["message_id"],
        **({"source_key": context_plan.source_key(source)} if isinstance(context_plan.source_key(source), str) else {}))
    scope = context_queries.patient_context_scope(db, pid)
    return _digest([cfg, _quality_assessment_for_config(cfg), scope, binding, source.get("first_seen"),
                    _source_sig(source), chunks_sig, context_artifacts.SOURCE_REPAIR_RULE])


def _comparison_context(value, sources, *, facts=None, prefix_ids=()):
    """Compare validated source facts, resolving summary selections by their IDs."""
    import extract_llm
    entries = value.get("facts", []) if isinstance(value, dict) else [
        fact for sentence in value for key in sentence.get("fact_ids", [])
        for fact in (facts or []) if fact.get("id") == key]
    by_source = {(source.get("source"), source["project_id"], source["message_id"], source["content_hash"]): source
                 for source in sources}
    result = set()
    for fact in entries:
        if fact.get("id") in prefix_ids:
            continue
        source = by_source.get(tuple(fact.get(key) for key in ("source", "project_id", "message_id", "content_hash")))
        if source is None:
            raise ValueError("cloud_comparison_source_invalid")
        assertion = {key: fact.get(key) for key in ("category", "text", "reported_subject", "subject",
                                                  "temporality", "negated", "status", "details")}
        result.add(extract_llm._comparison_fact(source, "patient_context", assertion, fact.get("evidence"),
                                               evidence_span=fact.get("evidence_span")))
    return result


def _scan_sig(db, pid, *, source_keys=None, contract=None) -> str:
    """Digest of the patient's per-source scan rows, read at the caller's observation point.

    ``contract`` keeps only the rows of that scan contract: an overview of an earlier
    scan generation was digested when no row of a later one existed."""
    selected = None if source_keys is None else set(source_keys)
    keys = set()

    def rows():
        # One decode per row; Python rows stream into the digest, while SQLite may sort their payloads first.
        # The unary + keeps SQLite on idx_artifacts_lookup instead of walking every artifact of the patient in id order.
        for row in db.execute(
                "SELECT message_id,content,meta FROM artifacts WHERE kind IN (?,?) AND project_id=? AND "
                + current_meta_pred("meta", target=CURRENT_VERSION) + " ORDER BY +artifact_id", (SCAN, CHUNK, pid)):
            row = tuple(row)
            if selected is not None or contract is not None:
                meta = loads_dict(row[2])
                if selected is not None and meta is not None and meta.get('source_key', row[0]) not in selected:
                    continue
                if contract is not None and (meta or {}).get('contract') != contract:
                    continue
            ref = (loads_dict(row[1]) or {}).get("accepted_candidate_ref")
            if isinstance(ref, dict) and valid_hash(ref.get("repair_input_key")):
                keys.add(ref["repair_input_key"])
            yield row
        if keys:
            # One pass over this patient's candidates. The stored digest orders the
            # 64-character hex keys lexically, then each key's rows by artifact ID.
            key = "CASE WHEN json_valid(meta) THEN json_extract(meta,'$.repair_input_key') END"
            for row in db.execute("SELECT message_id,content,meta FROM artifacts WHERE kind=? "
                    f"AND project_id=? AND {key} IN (SELECT value FROM json_each(?)) "
                    f"ORDER BY {key},+artifact_id", (SOURCE_REPAIR_CANDIDATE, pid, json.dumps(sorted(keys)))):
                yield tuple(row)
    return _digest_iter(rows())


def _out_of_scope(snapshot) -> bool:
    """No readable scope, or MCS explicitly refused this patient: not context-refresh work.
    A fetch failure of another kind stays in scope (not counted as nothing to do)."""
    scope = snapshot["scope"]
    return not scope or scope.get("fetch_state") == "forbidden" or scope.get("fetch_reason") in (
        "forbidden", "permission_denied", "access_revoked")
