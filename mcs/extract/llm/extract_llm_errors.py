"""Persist bounded extraction failures and source-bound work leases."""
import contextlib
import json
import math
import os
import sqlite3
import time
import writer_lock
import inference_version as inference
import bounded_http
import cloud_request_guard
import cloud_usage_record
from clinical_chunking import PLAN_VERSION
import local_llm
from llm_retry import CONGESTION_RETRY_S, congestion_exemption, exemption_count_select
import mcs_util
import mcs_queries
from mcs_queries import (current_extract_pred,
                         json_or_null)
from mcs_util import loads_dict
from writer_lock import acquire_run_lock

from extract_llm_call_context import (
    _opener_request,
)
from extract_llm_context import (
    _chunk_context,
    _frame_meta,
    _thread_context,
)
from extract_llm_progress import (
    cloud_completion_any,
)
from extract_llm_proofs import (
    _artifact_witness,
    _checkpoint_identity,
    _checkpoint_keys,
    _delete_checkpoint_keys_tx,
    _verify_atomic_witness,
)
from extract_llm_provider import (
    _actual_model,
    _resolved_llm,
)
from extract_llm_qc import (
    _AUTO_RETRY_SQL,
    _retry_budget_sql,
    _prior_extract,
)
from extract_llm_selection import (
    _read_artifact_cursor,
    _retry_due_sql,
    _write_artifact_cursor,
    _selection_sql,
    cloud_lane_sql,
)
from extract_llm_source_contract import (
    EXTRACT_VERSION,
    KIND,
    REVIVE_COOLDOWN_S,
    REVIVE_MAX,
    REVIVE_PER_INPUT,
    TIMEOUT,
    _CARRY_MARGIN_S,
    _EXTRACT_LEASE_S,
    _INFERENCE_VERSION,
    _PREPARE_HOLD_S,
    _owns_current_source,
    _source_provably_changed,
    _source_writable,
    _writer_current,
    _writer_current_diagnostic,
)
from extract_llm_store import (
    _record_hold_tx,
)

def _llm_up(deadline: float | None = None) -> bool:
    try:
        status, _headers, raw = _opener_request(
            local_llm.probe_urls(_resolved_llm()[0])[0], "GET", None, 3, deadline)
        return status == 200 and len(raw) <= bounded_http.MAX_RESPONSE_BYTES
    except (OSError, ValueError):
        return False


def _failure_observation(value):
    """Bounded fixed-shape failure metadata; no source text or provider response text."""
    if not isinstance(value, dict):
        return None
    out = {}
    for key in ("failure_reason", "fallback_code", "refusal_stage", "refusal_code"):
        item = value.get(key)
        if type(item) is str and len(item) <= 64 and all(c in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in item):
            out[key] = item
    chunk = value.get("failed_chunk")
    # Root indices are decimal strings here. Split paths use the checkpoint grammar.
    if type(chunk) is str and len(chunk) <= 16 and (
            (chunk.isascii() and chunk.isdecimal()) or _checkpoint_keys(chunk)):
        out["failed_chunk"] = chunk
    issues = value.get("repair_issues")
    if isinstance(issues, dict) and len(issues) <= 32:
        clean = {}
        for key, count in issues.items():
            if (type(key) is str and len(key) <= 64 and all(c in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in key)
                    and type(count) is int and 0 <= count <= 1000000):
                clean[key] = count
        if clean:
            out["repair_issues"] = clean
    receipts = value.get("cloud_receipt_ids")
    if isinstance(receipts, list):
        clean = [item for item in receipts[:8]
                 if type(item) is str and len(item) == 32 and all(c in "0123456789abcdef" for c in item)]
        if clean:
            out["cloud_receipt_ids"] = clean
    return out or None


# A congestion-observed timeout retries soon and free of the attempt
# ceiling only this many times per body; beyond it the failure is charged
# like any other so a permanently slow server cannot retry forever.


def _fail_tx(ledger, r, attempts: int, auto_retry: int = 0, *, scoped_cleanup=False, result_witness=None,
             congestion_exempt: bool = False, congestion_count: int = 0):
    """In-transaction error artifact insert — caller holds `with
    ledger.db` AND has already cleared prior error rows in the same tx.
    extract_version is stamped so a prior schema version's permanent
    failure never blocks the current version's retry budget."""
    if not ledger.db.in_transaction:
        ledger.db.execute("BEGIN IMMEDIATE")
    meta = {inference.VERSION_KEY: _INFERENCE_VERSION, "hash": r["content_hash"], "error": True,
            "extract_version": EXTRACT_VERSION,
            "attempts": attempts + 1,
            "next_try": time.time() + min(3600, 300 * (attempts + 1))}
    if congestion_exempt:
        # observed contention caused this timeout: the ceiling never moves,
        # the exemption count does, and the row returns soon instead of
        # walking the escalation back into the same congested hour
        meta["attempts"] = attempts
        meta["next_try"] = time.time() + CONGESTION_RETRY_S
    if congestion_count:
        # the spent cap rides on charged rows too: past the cap every
        # congested failure charges like any other instead of restarting
        # a fresh free series after each charge
        meta["congestion_exemptions"] = congestion_count
    if any(key not in r.keys() for key in ("parent_id", "posted_at", "posted_at_ts")):
        source = ledger.db.execute("SELECT * FROM messages WHERE message_id=? AND content_hash=?",
                                   (r["message_id"], r["content_hash"])).fetchone()
        if source is not None:
            r = {**dict(source), **dict(r)}
    if not _source_writable(ledger.db, r):
        return
    actual_model = _actual_model(r)
    can_bind = all(key in r.keys() for key in ("parent_id", "posted_at", "posted_at_ts"))
    context = (r["_context"] if "_context" in r.keys() else _thread_context(ledger.db, r)) if can_bind else None
    meta.update(actual_model=actual_model, plan_version=PLAN_VERSION,
                context_binding=_chunk_context(r, context) if can_bind else None)
    meta.update(_frame_meta(r))
    if auto_retry:
        meta["auto_retry"] = auto_retry
    observation = _failure_observation(r.get("_failure_observation") if isinstance(r, dict) else None)
    if observation is not None:
        meta["failure_observation"] = observation
    content_json = json.dumps({"_model": actual_model, "_error": True}, ensure_ascii=False)
    meta_json = json.dumps(meta, ensure_ascii=False)
    created_at = time.time()
    cur = ledger.db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (KIND, r['project_id'], r['message_id'], content_json, actual_model, meta_json, created_at))
    if cur.rowcount != 1:
        raise RuntimeError('extract_insert_unverified')
    witness = _artifact_witness(cur.lastrowid, KIND, r, content_json, actual_model, meta_json, created_at)
    _verify_atomic_witness(ledger.db, r, [witness])
    if result_witness is not None:
        result_witness.append(witness)
    if meta["attempts"] >= 5:
        prior = _prior_extract(ledger.db, r)
        if prior and (loads_dict(prior["meta"]).get("extract_version") != EXTRACT_VERSION
                      or not inference.is_current(loads_dict(prior["meta"]), target=_INFERENCE_VERSION)):
            hold_witness = _record_hold_tx(ledger, r, prior, "attempts_exhausted", remove_chunks=not scoped_cleanup)
            if result_witness is not None:
                result_witness.extend(hold_witness)
            return True
    return False


def _revival_source_sql() -> str:
    """Use the same source scope for selection, conditional update and verification."""
    # Preserve old records without a body hash. A recorded hash must still match.
    safe = json_or_null("artifacts.meta")
    return ("EXISTS (SELECT 1 FROM messages m WHERE m.message_id=artifacts.message_id "
            "AND (artifacts.project_id IS NULL OR "
            "(typeof(artifacts.project_id)='integer' AND artifacts.project_id=m.project_id)) "
            f"AND {mcs_queries.ELIGIBLE_MESSAGE} "
            f"AND (json_type({safe},'$.hash') IS NULL OR json_extract({safe},'$.hash')=m.content_hash))")


def _revival_error_sql():
    """Current failures, including rows that are waiting or not yet exhausted."""
    return (f"CASE WHEN json_extract({json_or_null('meta')},'$.error')=1 THEN "
            "COALESCE(json_extract(meta,'$.invalidated'),0)=0 "
            f"AND json_extract(meta,'$.extract_version')={EXTRACT_VERSION} "
            f"AND {inference.current_meta_pred('meta', target=_INFERENCE_VERSION)} "
            f"AND {_revival_source_sql()} END")


class _RevivalDeadline(Exception):
    """A voluntary stop. Never commit a partly updated body or its checkpoint."""


def _check_revival_time(deadline):
    if time.monotonic() >= deadline:
        raise _RevivalDeadline()


def _revival_metadata(raw, created, now):
    """Apply the same cooldown and sibling backoff before selection and before writing."""
    if created is None or not math.isfinite(created):
        return None, False
    try:
        meta = mcs_util.strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        return None, False
    count, attempts = meta.get("auto_retry", 0), meta.get("attempts", 0)
    if type(count) is not int or count < 0 or type(attempts) is not int or attempts < 0:
        return None, False
    # Exhausted rows receive a new next_try. Untouched siblings keep theirs.
    due = meta.get("next_try")
    ready = created <= now - REVIVE_COOLDOWN_S
    if attempts < 5 and "hash" in meta and due is not None:
        if type(due) not in (int, float):
            return None, False
        ready = ready and due <= now
    return meta, ready


def _revival_group(db, mid, size, now, encoding, deadline):
    """Preflight the planned update and retain costs and counts without the payload."""
    before = time.monotonic()
    rows = _revival_snapshot(db, mid, encoding, deadline)
    read_cost = time.monotonic() - before
    plan = _plan_revival(rows, now, encoding, deadline)
    if plan is None:
        return None
    preferred, capped, updates = plan
    return size, preferred, capped, len(updates), read_cost


def _revival_window(db, now, after, highwater, *, deadline=math.inf, write_deadline=None,
                    tail=False, limit=32768, history_limit=256):
    """Bound both the raw walk and sibling lookups before assigning candidate slots."""
    encoding = db.execute("PRAGMA encoding").fetchone()[0]
    _check_revival_time(deadline)
    # A tail follows exactly one raw row, one history probe and one candidate.
    # Reserve a full history for that probe even when it was shorter.
    slots = REVIVE_MAX * 4 - int(tail)
    limit -= int(tail)
    resume = after + 1 if highwater and not tail else None
    if not highwater:
        highwater = db.execute(
            f"SELECT COALESCE(MAX(artifact_id),0) FROM artifacts WHERE kind='{KIND}'").fetchone()[0]
    _check_revival_time(deadline)
    # Reserve the same number of raw sibling probes as the former 120 fixed
    # lookups. A small history leaves room to look past more capped posts.
    remaining = slots * (history_limit + 1)
    decisions, candidates = {}, {}
    skipped = 0
    with contextlib.closing(db.execute(
            "SELECT artifact_id, CASE WHEN typeof(message_id)='integer' THEN message_id END, "
            "CASE WHEN created_at<=? AND typeof(message_id)='integer' "
            "AND typeof(meta)='text' AND octet_length(meta)<=131072 THEN CASE "
            f"WHEN {_revival_error_sql()} THEN CASE "
            "WHEN json_type(meta,'$.attempts')='integer' AND json_extract(meta,'$.attempts')>=5 "
            "THEN CASE WHEN json_type(meta,'$.hash') IS NULL THEN 'legacy' ELSE 'current' END END END END "
            f"FROM artifacts WHERE kind='{KIND}' "
            "AND artifact_id>? AND artifact_id<=? ORDER BY artifact_id LIMIT ?",
            (now - REVIVE_COOLDOWN_S, after, highwater, limit))) as cursor:
        for aid, mid, source in cursor:
            if time.monotonic() >= deadline:
                break
            if source is None:
                after = aid
                continue
            if mid not in decisions:
                # Keep one lookahead row to distinguish a complete group
                # from a truncated one. Resume BEFORE an undecided row.
                bound = min(history_limit, remaining - 1)
                if bound < 1:
                    break
                size = db.execute(_revival_history_sql(limit=bound), (mid,)).fetchone()
                remaining -= size[0] if size else bound + 1
                if size is None and bound < history_limit:
                    break
                try:
                    _check_revival_time(deadline)
                    decisions[mid] = _revival_group(db, mid, size[0], now, encoding, deadline) if size else None
                    _check_revival_time(deadline)
                except _RevivalDeadline:
                    break
            after = aid
            decision = decisions[mid]
            if decision is None:
                continue
            count, preferred, capped, needed, read_cost = decision
            if source != preferred:
                continue
            if capped:
                skipped += 1
                continue
            candidates.setdefault(mid, (count > 1, aid, mid, needed, read_cost))
            # On resume, finish the pending head before any later snapshot.
            # Even on a new sweep, stop scanning if this candidate needs
            # part of the scan time for the two remaining reads.
            if (aid == resume or len(candidates) >= slots or
                    (write_deadline is not None and 2 * read_cost >= write_deadline - deadline)):
                break
    # The captured high-water row might have been removed since the previous visit.
    if after < highwater and time.monotonic() < deadline and not db.execute(
            f"SELECT 1 FROM artifacts WHERE kind='{KIND}' AND artifact_id>? AND artifact_id<=? LIMIT 1",
            (after, highwater)).fetchone():
        after = highwater
    # Singletons can use residual space. Among larger histories, avoid
    # repeatedly postponing the first undecided post behind smaller ones.
    groups = [(needed, aid, mid, cost) for _, aid, mid, needed, cost in sorted(candidates.values())]
    return groups, after, highwater, skipped


def _revival_history_sql(*, limit=256):
    """Count a raw index prefix before any JSON work. No result means hold the whole post."""
    return ("SELECT COUNT(*) FROM artifacts WHERE artifact_id IN "
            f"(SELECT artifact_id FROM artifacts WHERE kind='{KIND}' AND message_id=? LIMIT {limit + 1}) "
            f"HAVING COUNT(*)<={limit} AND COALESCE(MAX(octet_length(meta)),0)<=131072")


def _revival_snapshot(db, mid, encoding, deadline):
    """Prefer exact body matches. Only fall back to hashless history when no such failure exists."""
    # Bind the indexed lookup to a size check in the SAME statement, also inside
    # the write transaction before the worker's retry aggregates are evaluated.
    rows = db.execute(
        "SELECT artifact_id,project_id,CASE WHEN typeof(created_at) IN ('real','integer') THEN created_at END, "
        "CASE WHEN typeof(content)='text' AND octet_length(content)<=1048576 THEN CAST(content AS BLOB) END, "
        "CASE WHEN typeof(model)='text' AND octet_length(model)<=131072 THEN CAST(model AS BLOB) END, "
        f"CASE WHEN typeof(meta)='text' AND {_AUTO_RETRY_SQL}>=0 "
        "AND (model IS NULL OR (typeof(model)='text' AND octet_length(model)<=131072)) "
        "THEN CAST(meta AS BLOB) END, json_type(meta,'$.hash') IS NULL AS legacy "
        f"FROM artifacts WHERE kind=? AND message_id=CASE WHEN ({_revival_history_sql()})>0 THEN ? END "
        f"AND {_revival_error_sql()} ORDER BY legacy, artifact_id LIMIT ?", (KIND, mid, mid, REVIVE_MAX + 1))
    snapshot = []
    try:
        for aid, pid, created, content, model, raw, legacy in rows:
            _check_revival_time(deadline)
            if not snapshot:
                first_legacy = legacy
            elif legacy != first_legacy:
                break
            if created is None or content is None or raw is None:
                return []
            snapshot.append((aid, pid, created, content.decode(encoding),
                             None if model is None else model.decode(encoding), raw.decode(encoding)))
    except UnicodeDecodeError:
        return []
    return snapshot


def _plan_revival(rows, now, encoding, deadline):
    """Validate every sibling before declaring a cap or spending a candidate slot."""
    if not rows or len(rows) > REVIVE_MAX:
        return None
    exhausted, spent, ready = {}, 0, True
    try:
        for aid, _pid, created, content, model, raw in rows:
            if len(content) > 262144 or (model is not None and len(model) > 32768):
                return None
            _check_revival_time(deadline)
            meta, due = _revival_metadata(raw, created, now)
            if meta is None:
                return None
            preferred = "current" if "hash" in meta else "legacy"
            ready = ready and due
            spent = max(spent, meta.get("auto_retry", 0))
            if meta.get("attempts", 0) >= 5:
                exhausted[aid] = meta
        # A waiting sibling can still prove that the body reached its cap.
        if spent >= REVIVE_PER_INPUT:
            return preferred, True, {}
        if not ready or not exhausted:
            return None
        updates = {}
        for aid, meta in exhausted.items():
            _check_revival_time(deadline)
            meta.update(attempts=4, next_try=now, auto_retry=spent + 1)
            updates[aid] = json.dumps(meta, ensure_ascii=False)
            if len(updates[aid].encode(encoding)) > 131072:
                return None
        return preferred, False, updates
    except (ValueError, TypeError, RecursionError):
        return None


def _revive_body(db, mid, rows, updates, now, encoding, deadline):
    """Atomically re-open every blocking row, or none when the worker would still be blocked."""
    with db:
        if not _writer_current(full=True):
            return 0
        witness = ("kind=? AND message_id=? AND project_id IS ? "
                   "AND created_at IS ? AND content IS ? AND model IS ? AND meta IS ? "
                   "AND CASE WHEN octet_length(meta)<=131072 THEN " + _revival_source_sql() + " END")
        expected = []
        for aid, pid, created, content, model, raw in rows:
            _check_revival_time(deadline)
            updated = updates.get(aid, raw)
            expected.append((aid, pid, created, content, model, updated))
            if aid not in updates:
                continue
            # A writer may have appended history after planning. Guard the first
            # write itself, then verify all siblings again before committing.
            cur = db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=? AND "
                             f"CASE WHEN ({_revival_history_sql()})>0 THEN {witness} END",
                             (updated, aid, mid, KIND, mid, pid, created, content, model, raw))
            _check_revival_time(deadline)
            if cur.rowcount != 1:
                db.rollback()
                return 0
        # Recheck even non-exhausted siblings: an inserted/capped row must
        # neither consume this body's last revival nor count as progress.
        if _revival_snapshot(db, mid, encoding, deadline) != expected:
            # A race on an untouched sibling is a no-op. A write that failed
            # its own postcondition is still a hard integrity failure.
            for aid, pid, created, content, model, updated in expected:
                _check_revival_time(deadline)
                if aid in updates and not db.execute(
                        "SELECT 1 FROM artifacts WHERE artifact_id=? AND " + witness,
                        (aid, KIND, mid, pid, created, content, model, updated)).fetchone():
                    raise RuntimeError("extract_revive_unverified")
            db.rollback()
            return 0
        _check_revival_time(deadline)
        if not db.execute(
                f"SELECT 1 FROM messages m WHERE m.message_id=? AND ({_retry_budget_sql()}) "
                f"AND {_retry_due_sql()}", (mid, now)).fetchone() or not _writer_current(full=True):
            db.rollback()
            return 0
        _check_revival_time(deadline)
    return len(updates)


def revive_failed(ledger, now: float | None = None, *, started: float | None = None) -> dict:
    """Re-open exhausted current-version error rows for one more try."""
    start = time.monotonic() if started is None else started
    now = time.time() if now is None else now
    out = {"revived": 0, "skipped_cap": 0}
    db = ledger.db
    if db.in_transaction or not _writer_current():
        return out
    # Stay below the resident writer's 3s reacquisition wait. A borrowed
    # connection may have its own progress handler: never replace it.
    previous_wait = db.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        if previous_wait > 100:
            db.execute("PRAGMA busy_timeout=100")
        _revival_pass(db, now, out, start + 1.0, start + 1.85, start + 2.0)
    except _RevivalDeadline:
        # No new checkpoint. Successfully committed rows are no longer exhausted.
        pass
    except sqlite3.OperationalError as exc:
        if (previous_wait <= 100 or
                getattr(exc, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)):
            raise
    finally:
        if previous_wait > 100:
            db.execute(f"PRAGMA busy_timeout={previous_wait}")
    return out


def _defer_revival_head(db, after, highwater, finish):
    """Defer only the leading run of one post until the next sweep, without reading its JSON."""
    head = None
    with contextlib.closing(db.execute(
            "SELECT artifact_id, CASE WHEN typeof(message_id)='integer' THEN message_id END "
            f"FROM artifacts WHERE kind='{KIND}' AND artifact_id>? AND artifact_id<=? "
            "ORDER BY artifact_id LIMIT 256", (after, highwater))) as rows:
        for aid, mid in rows:
            _check_revival_time(finish)
            if mid is None or (head is not None and mid != head):
                break
            head, after = mid, aid
    return after


def _revival_batch(db, now, out, after, highwater, scan_deadline, write_deadline, *, tail):
    """Close the read transaction before confirming each selected body."""
    _check_revival_time(scan_deadline)
    resume = after + 1 if highwater and not tail else None
    with db:
        db.execute("BEGIN")
        groups, after, highwater, skipped = _revival_window(
            db, now, after, highwater, deadline=scan_deadline, write_deadline=write_deadline, tail=tail)
    out["skipped_cap"] += skipped
    encoding = db.execute("PRAGMA encoding").fetchone()[0]
    deferred = False
    for index, (needed, first, mid, read_cost) in enumerate(groups):
        try:
            _check_revival_time(write_deadline)
            # Use the estimate only to defer. A fresh plan still governs
            # every write, including growth since the scan transaction.
            if out["revived"] + needed > REVIVE_MAX:
                after = min(after, first - 1)
                continue
            # Budget for the same snapshot before and after the write.
            # Do not start an expensive transaction at the expense of its checkpoint.
            if time.monotonic() + 2 * read_cost >= write_deadline:
                deferred = True
                after = min(after, first - 1)
                continue
            if not _writer_current(full=True):
                return
            _check_revival_time(write_deadline)
            rows = _revival_snapshot(db, mid, encoding, write_deadline)
            plan = _plan_revival(rows, now, encoding, write_deadline)
            _check_revival_time(write_deadline)
            if plan is None:
                continue
            _, capped, updates = plan
            if capped or first not in updates:
                continue
            if out["revived"] + len(updates) > REVIVE_MAX:
                after = min(after, first - 1)
                continue
            out["revived"] += _revive_body(db, mid, rows, updates, now, encoding, write_deadline)
        except _RevivalDeadline:
            # Singletons were processed first. An earlier multi-row post
            # may still be pending even when the current ID is larger.
            after = min(after, min(aid for _, aid, _, _ in groups[index:]) - 1)
            deferred = True
            break
    # Only the one-row resume can split the sweep. Budget at least the
    # observed read time before starting a second scan in the same pass.
    more = (after == resume and after < highwater and len(groups) == 1
            and groups[0][1] == resume and out["revived"] > 0
            and time.monotonic() + groups[0][3] < scan_deadline)
    return after, highwater, deferred, more


def _revival_pass(db, now, out, scan_deadline, write_deadline, finish):
    """Reserve separate time for writes and the last fully classified scan position."""
    _check_revival_time(scan_deadline)
    cursor_kind = "extract_retry_scan"
    exists, old, after, highwater = _read_artifact_cursor(db, cursor_kind, restart_invalid=True)
    previous = after, highwater
    for tail in (False, True):
        result = _revival_batch(db, now, out, after, highwater, scan_deadline, write_deadline, tail=tail)
        if result is None:
            return
        after, highwater, deferred, more = result
        if not more:
            break
    # Retry an interrupted position first. If the same fixed sweep stalls
    # again, give later posts a turn. Resetting the sweep revisits this one.
    if (not out["revived"] and after < highwater and (after, highwater) == previous
            and (deferred or time.monotonic() >= scan_deadline)):
        _check_revival_time(finish)
        after = _defer_revival_head(db, after, highwater, finish)
    if after >= highwater:
        after = highwater = 0
    if exists or highwater:
        with db:
            _check_revival_time(finish)
            if _writer_current(full=True):
                payload = json.dumps({"version": 1, "cursor": after, "highwater": highwater})
                _check_revival_time(finish)
                _write_artifact_cursor(db, cursor_kind, exists, old, payload)
                if not _writer_current(full=True):
                    db.rollback()
                _check_revival_time(finish)


def _current_error_rows(safe: str) -> str:
    """FROM/WHERE of the current-version error rows of one message body."""
    return ("FROM artifacts a JOIN messages m ON m.message_id=a.message_id "
            "WHERE a.kind=? AND a.message_id=? "
            + current_extract_pred("a", "m", content=False, error_check=False, inference_target=_INFERENCE_VERSION)
            + f" AND json_extract({safe},'$.error')=1 "
            f"AND COALESCE(json_extract({safe},'$.extract_version'),0)=? "
            f"AND json_extract({safe},'$.hash')=?")


def _error_congestion_exemptions(ledger, mid: int, content_hash) -> int:
    """Highest congestion-exemption count on the message's CURRENT-version
    error rows for THIS body — the per-input cap of free congestion retries,
    mirroring _error_attempts."""
    safe = json_or_null("a.meta")
    return ledger.db.execute(
        exemption_count_select(_current_error_rows(safe), safe),
        (KIND, mid, EXTRACT_VERSION, content_hash)).fetchone()[0] or 0


def _fail(ledger, r, attempts: int, *, lease=None, congestion_exempt: bool = False, before_tx=None):
    """Record an error artifact with retry metadata — a transient failure
    must retry later, a permanent one must stop (Oracle B21). Prior
    error rows are folded in, not stacked."""
    if ledger.db.in_transaction:
        return
    with ledger.db:
        if not ledger.db.in_transaction:
            ledger.db.execute("BEGIN IMMEDIATE")
        if not _source_writable(ledger.db, r):
            return
        if lease is not None and not _owns_current_source(ledger, r, lease):
            return
        if lease is not None:
            size, layout, identities = _checkpoint_identity(
                ledger.db, r, r.get("_context"), r["_chunk_size"])
            if (size != r["_chunk_size"] or layout != r.get("_checkpoint_layout")
                    or identities != r.get("_checkpoint_identity") or r.get("_checkpoint_conflict")):
                return
        if before_tx is not None:
            # A paired write (the body's cloud attempt end) commits with the error row
            # and its validation-failure receipts, or not at all.
            before_tx()
        prev = _error_attempts(ledger, r["message_id"], r["content_hash"])
        revived = _error_auto_retry(ledger, r["message_id"],
                                    r["content_hash"])
        # the exemption cap is decided here, not by the caller: once the
        # body's free congestion retries are spent the failure charges the
        # ceiling like any other, so a permanently slow server walks the
        # row to the same permanent stop as before
        # the spent count is read for every failure, congested or not: a
        # quiet failure in the middle must not restart the free series
        exempted = _error_congestion_exemptions(ledger, r["message_id"], r["content_hash"])
        # the one shared decision (llm_retry.congestion_exemption) caps the
        # free series for extract and semantic alike; a quiet failure only
        # carries the count, never spends it
        exempt_now, exempt_count = (congestion_exemption(exempted)
                                    if congestion_exempt else (False, exempted))
        _clear_error_tx(ledger, r["message_id"], r["project_id"])
        if not _source_writable(ledger.db, r):
            raise RuntimeError("extract_source_changed_during_write")
        witness = []
        held = _fail_tx(ledger, r, max(attempts, prev), revived, scoped_cleanup=lease is not None,
                        result_witness=witness,
                        congestion_exempt=bool(exempt_now),
                        congestion_count=exempt_count)
        if held and lease is not None:
            _delete_checkpoint_keys_tx(ledger.db, r, r.get("_context"), identities.keys())
        if not witness:
            raise RuntimeError("extract_insert_unverified")
        _verify_atomic_witness(ledger.db, r, witness)
        _record_validation_failures_tx(ledger, r)


def _record_validation_failures_tx(ledger, r):
    observation = r.get("_failure_observation") if isinstance(r, dict) else None
    fallback = observation.get("fallback_code") if isinstance(observation, dict) else None
    if fallback in {"cloud_validation_failed", "cloud_invalid_response",
                    "cloud_incomplete_response", "cloud_repair_invalid"}:
        for reservation in r.get("_cloud_failure_reservations") or []:
            if isinstance(reservation, dict) and type(reservation.get("reservation_id")) is str:
                cloud_usage_record.record_validation_failure_tx(
                    ledger, reservation,
                    failure_reason=observation.get("failure_reason") or fallback,
                    repair_issues=observation.get("repair_issues"))


def _record_cloud_validation_failures(ledger, r, *, lease=None, before_tx=None):
    """Record validation-failed paid answers (and any paired attempt close) in one transaction."""
    if ledger.db.in_transaction:
        return
    with ledger.db:
        ledger.db.execute("BEGIN IMMEDIATE")
        if not _source_writable(ledger.db, r):
            return
        if lease is not None and not _owns_current_source(ledger, r, lease):
            return
        if before_tx is not None:
            before_tx()
        _record_validation_failures_tx(ledger, r)


def _error_auto_retry(ledger, mid: int, content_hash) -> int:
    """Periodic revivals already spent on this body hash under the CURRENT
    extract version (0 for a new body or version) — carried so a refail
    keeps the per-input cap without an older version's spent revivals
    blocking the current version's budget."""
    safe = json_or_null("a.meta")
    return ledger.db.execute(
        f"SELECT COALESCE(MAX(CASE WHEN json_type({safe},'$.auto_retry')='integer' "
        f"THEN json_extract({safe},'$.auto_retry') ELSE 0 END),0) "
        + _current_error_rows(safe),
        (KIND, mid, EXTRACT_VERSION, content_hash)).fetchone()[0] or 0


def _error_attempts(ledger, mid: int, content_hash) -> int:
    """Highest attempts count on the message's CURRENT-version error
    rows for THIS body — read inside the write tx so a concurrent
    writer's row isn't rolled back to a stale count. Stale rows of an
    older body hash may linger until the next sweep; they must not
    fold into the fresh body's budget (mirrors _error_auto_retry)."""
    safe = json_or_null("a.meta")
    return ledger.db.execute(
        f"SELECT COALESCE(MAX(CASE WHEN json_type({safe},'$.attempts')='integer' "
        f"AND json_extract({safe},'$.attempts')>=0 THEN json_extract({safe},'$.attempts') ELSE 0 END),0) "
        + _current_error_rows(safe),
        (KIND, mid, EXTRACT_VERSION, content_hash)).fetchone()[0]


def _clear_error_tx(ledger, mid: int, project_id: int):
    ledger.db.execute(
        "DELETE FROM artifacts WHERE kind=? AND message_id=? AND (project_id IS NULL OR project_id=?) "
        "AND " + inference.current_meta_pred("meta", target=_INFERENCE_VERSION) + " AND json_valid(meta) AND json_extract(meta,'$.error')=1",
        (KIND, mid, project_id))


@contextlib.contextmanager
def _write_lock(enabled: bool, wait_s: float = 60, *, deadline=None):
    """Hold the run lock only across a DB write when `enabled`, waiting
    up to ``wait_s`` seconds for it.

    The tick holds the lock outside local transport, so it passes False.
    The standalone --all backlog drainer passes True so it
    never holds the lock longer than a single write — holding it across
    the whole backlog would starve the 10-min tick for days.

    Only result writes go through this lock: ``_commit``, ``_fail`` and
    the QC/thin/human re-mints. The drainer's other writes are lockless
    on purpose — claim leases (a cross-process fence of their own),
    rule-only ``extract_v1``/prefilter markers and chunk checkpoints.
    Claim renewal checks the owner token, lease and source hash; release
    checks the owner token and lease. Other writes use their respective
    source and generation guards. Taking the lock per row (up to 60 s
    each) while leases are held would stall the drainer for no proven gain."""
    fd = None
    if enabled and (deadline is None or time.monotonic() < deadline):
        # Poll at the shared RUN_LOCK_POLL_S like every other run-lock
        # waiter: a holder of a finished (often paid) result must not lose
        # each released window to faster-polling waiters.
        fd, _ = writer_lock.poll_run_lock(wait_s, acquire=lambda: acquire_run_lock(), clock=time,
                                          deadline=deadline)
    try:
        if enabled and fd is None:
            writer_lock.record_writer_refusal("run_lock_not_acquired", "write_lock")
        yield (fd is not None or not enabled) and _writer_current_diagnostic(full=enabled)
    finally:
        if fd is not None:
            os.close(fd)


def _claim(ledger, r, lease_s: float = _EXTRACT_LEASE_S, *, lease_for=None,
           input_bound: bool = False) -> float | None:
    """Atomically claim a pending row via a fetch_jobs lease (F14).
    Start each claim with a freshly selected row. A previous claim's
    mutable row (or its copy) can still carry a pending release or hold.
    Returns this worker's lease expiry on success, None when another
    worker's live lease already covers the row — the ON CONFLICT
    conditional update is a single statement, so the check-and-set is
    race-free. ``lease_for(ledger)``, when given, decides the lease length
    inside the same writer transaction (its reads see what the claim writes
    against). ``input_bound`` marks a wait for an input-stable refusal: the
    claim records the row's source binding and any later claim replaces it
    once that binding changed, even under the same body hash."""
    if ledger.db.in_transaction:
        return None
    # A competing worker often acquires the same candidate after selection.
    # Only skip an unbound, same-body lease. This read can NEVER grant a
    # claim. Replacements and all other cases still use the atomic CAS.
    if ledger.db.execute(
            "SELECT 1 FROM fetch_jobs WHERE kind='extract_claim' AND project_id=? "
            "AND message_id=? AND next_try>? AND CASE WHEN json_valid(payload) THEN "
            "json_extract(payload,'$.hash')=? AND json_extract(payload,'$.binding') IS NULL END",
            (r["project_id"], r["message_id"], time.time(), r["content_hash"])).fetchone():
        return None
    ledger.db.execute("BEGIN IMMEDIATE")
    try:
        if not _source_writable(ledger.db, r):
            ledger.db.commit()
            return None
        if isinstance(r, dict) and r.get('_cloud_mode') in ('on', 'shadow'):
            now = time.time()
            terminal_loss = r.get('_terminal_cloud_loss') in cloud_request_guard.TERMINAL_LOSS_CODES
            followup = bool(r.get('_required_cloud_contract'))
            # The lane's own filter is re-read here, so the claim admits exactly
            # what selection would admit now (QC window, settled QC rows, or the
            # terminal-loss handoff a local pass selected).
            lane_sql, lane_params = cloud_lane_sql(now) if followup else ('', ())
            current = ledger.db.execute(
                _selection_sql(ledger.db, 'DESC', ' AND m.message_id=?' + lane_sql,
                               cloud_followup=followup, terminal_cloud_loss=terminal_loss),
                (r['message_id'], *lane_params, None, 1, 0, now, now, 1)).fetchone()
            if (r.get('_required_cloud_contract') and cloud_completion_any(ledger.db, r)[0] is not None):
                ledger.db.commit()
                return None
            if current is None or any(current[key] != r.get(key)
                                      for key in ('qc_src', 'qc_cloud', 'thin_src', 'human_src', 'attempts')):
                ledger.db.commit()
                return None
        binding = None
        if isinstance(r, dict):
            from inference_dependency_loss import source_binding
            binding = r['_source_binding'] = source_binding(ledger.db, r['project_id'], r['message_id'])
        if lease_for is not None:
            lease_s = lease_for(ledger)
        now = time.time()
        lease = now + lease_s
        token = os.urandom(16).hex() if isinstance(r, dict) else None
        payload = {inference.VERSION_KEY: _INFERENCE_VERSION, "hash": r["content_hash"],
                   "ver": EXTRACT_VERSION, "owner_token": token}
        if input_bound and mcs_util.valid_hash(binding):
            payload["binding"] = binding
        payload_json = json.dumps(payload)
        # Only a bound wait is replaced on a changed binding; a live lease or a
        # paid-unknown hold carries none and keeps the expiry/hash rule.
        cur = ledger.db.execute("""
      INSERT INTO fetch_jobs(kind,project_id,message_id,
        parent_id,payload,state,next_try,created_at,updated_at)
      VALUES('extract_claim',?,?,NULL,?,'pending',?,?,?)
      ON CONFLICT(kind,project_id,message_id) DO UPDATE SET
        payload=excluded.payload,state='pending',
        next_try=excluded.next_try,updated_at=excluded.updated_at
      WHERE fetch_jobs.next_try <= ?
         OR (CASE WHEN json_valid(fetch_jobs.payload)
                  AND json_extract(fetch_jobs.payload,'$.hash') IS NOT NULL
                  AND ? IS NOT NULL
             THEN json_extract(fetch_jobs.payload,'$.hash') IS NOT ?
             ELSE 0 END)
         OR (CASE WHEN json_valid(fetch_jobs.payload)
                  AND json_extract(fetch_jobs.payload,'$.binding') IS NOT NULL
                  AND ? IS NOT NULL
             THEN json_extract(fetch_jobs.payload,'$.binding') IS NOT ?
             ELSE 0 END)
        """, (r["project_id"], r["message_id"], payload_json,
              lease, now, now, now, r["content_hash"], r["content_hash"], binding, binding))
        ledger.db.commit()
    except BaseException:
        try:
            ledger.db.rollback()
        except sqlite3.Error:
            pass
        raise
    if cur.rowcount > 0 and isinstance(r, dict):
        r["_claim_token"] = token
        r["_current_lease"] = lease
        # Retain the exact values just written for an interrupted release only.
        r["_claim_at"] = now
        r["_claim_json"] = payload_json
    return lease if cur.rowcount > 0 else None


def _release_identity(r, lease):
    """Identify the original job even if its dictionary is reused for another claim."""
    return (r.get("project_id"), r.get("message_id"), lease, r.get("_claim_token"),
            r.get("_claim_at"), r.get("_claim_json"), r.get("content_hash"), r.get("_source_binding"))


def _claim_snapshot_pred(r):
    # Exact payload equality covers owner, body hash, version and any binding.
    return (" AND updated_at=? AND state='pending' AND payload=?",
            (r.get("_claim_at"), r.get("_claim_json")))


def _unchanged_claim(db, r, lease):
    guard, expected = _claim_snapshot_pred(r)
    return db.execute(
        "SELECT 1 FROM fetch_jobs WHERE kind='extract_claim' AND project_id=? AND message_id=? "
        "AND next_try=?" + guard, (r["project_id"], r["message_id"], lease, *expected)).fetchone() is not None


def _release(ledger, r, lease: float | None):
    """Release our exact lease or convert it to the bounded wait decided by the refusing path."""
    db = ledger.db
    if lease is None or db.in_transaction:
        return
    job = r if isinstance(r, dict) else {}
    token = job.get("_claim_token")
    if token and token == job.get("_held_token"):
        return  # Interrupted after commit but before the caller recorded success.
    hold = job.get("_commit_hold", False)
    hold_s = hold if type(hold) in (int, float) and hold > 0 else _PREPARE_HOLD_S
    retry = job.get("_release_retry")
    if retry and (not token or retry[0] != _release_identity(job, lease)):
        job.pop("_release_retry")
        return  # Leave a successor's intent alone, even at the same expiry.
    # A carried result may be refused after a failed DELETE. Keep the claim
    # check, but only reuse the deadline and binding of an existing hold.
    new_decision = not retry or (retry[1] is None and bool(hold))
    if new_decision:
        bound = job.get("_hold_input_bound") is True
        # Use the entry time only if BEGIN or a read fails before the first UPDATE.
        start = time.time() if hold else None
        until = None
    else:
        _, start, until, bound = retry
    try:
        if start is not None or retry:
            db.execute("BEGIN IMMEDIATE")
        if retry:
            # A commit may have succeeded despite the error. Even the original
            # row can be the finished wait when both timestamps coincide.
            if (not _unchanged_claim(db, job, lease)
                    or (not bound and start == job["_claim_at"] and until == lease)):
                db.rollback()
                return
        held = False
        if (start is not None and mcs_util.valid_hash(job.get("_source_binding")) and type(token) is str and token
                and _source_writable(db, r) and _owns_current_source(ledger, r, lease)):
            now = time.time()
            if new_decision:
                start = now
                until = start + hold_s
            # A short cloud wait may guide the next local selection on this
            # ledger. It neither extends the wait nor grants a replacement.
            walk = job.get("_guard_walk") if job.get("_defer_reason") == "cloud_guard" else None
            held = db.execute(
                "UPDATE fetch_jobs SET next_try=?,updated_at=?,payload=CASE WHEN ? "
                "THEN json_set(payload,'$.binding',?) WHEN ? IS NOT NULL "
                "THEN json_set(payload,'$.guard_walk',?,'$.guard_source',?) ELSE payload END WHERE kind='extract_claim' "
                "AND project_id=? AND message_id=? AND next_try=? AND next_try>? "
                "AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.owner_token') END IS ?",
                (until, now, bound, r["_source_binding"], walk, walk, r["_source_binding"], r["project_id"], r["message_id"],
                 lease, now, token)).rowcount
        if not held:
            if (retry and start is not None and job.get("_cloud_background") and lease > time.time()
                    and not _source_provably_changed(ledger, r)):
                db.rollback()  # Unverified cloud history keeps its finite claim.
                return
            db.execute(
                "DELETE FROM fetch_jobs WHERE kind='extract_claim' "
                "AND project_id=? AND message_id=? AND next_try=? "
                "AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.owner_token') END IS ?",
                (r["project_id"], r["message_id"], lease, token))
        db.commit()
        if held:
            job["_held_token"] = token
    except BaseException:
        if new_decision and isinstance(r, dict):
            if start is not None and until is None:
                until = start + hold_s
            r["_release_retry"] = (_release_identity(r, lease), start, until, bound)
        with contextlib.suppress(sqlite3.Error):
            if db.in_transaction:
                db.rollback()
        raise
    for key in ("_release_retry", "_commit_hold", "_hold_input_bound", "_claim_at", "_claim_json"):
        job.pop(key, None)


_RENEWABLE_CLAIM = (
    "WHERE kind='extract_claim' AND project_id=? AND message_id=? "
    "AND next_try=? "
    "AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.owner_token') END IS ? "
    "AND EXISTS (SELECT 1 FROM messages m "
    "WHERE m.message_id=fetch_jobs.message_id "
    "AND m.project_id=fetch_jobs.project_id AND m.content_hash=?) AND next_try>?"
)


def _renew(ledger, r, lease: float) -> float | None:
    """Keep a carried result covered through the next context unit.

    Pass the same row as the original claim, never a successor's row.
    Return None if the lease or body no longer matches. After a failed
    DELETE, an extension also requires the original pending row to match.
    """
    if ledger.db.in_transaction:
        return None
    now = time.time()
    # must outlast one 900 s context unit plus _CARRY_MARGIN_S, or the
    # next settle drops it; same length as a fresh claim
    token = r.get("_claim_token") if isinstance(r, dict) else None
    owner = (r["project_id"], r["message_id"], lease, token, r["content_hash"])
    # While the run lock is busy a resident may poll the same paid result
    # many times per minute. With a full context window still covered, check
    # the exact same owner/body fence without joining the writer queue.
    if lease > now + _EXTRACT_LEASE_S + _CARRY_MARGIN_S:
        if ledger.db.execute("SELECT 1 FROM fetch_jobs " + _RENEWABLE_CLAIM, (*owner, now)).fetchone() is None:
            return None
        now = time.time()
        if now + _EXTRACT_LEASE_S + _CARRY_MARGIN_S < lease:
            return lease
    new = max(lease, now + _EXTRACT_LEASE_S + TIMEOUT + 30)
    # Only a failed DELETE follows this renewal. Check the old snapshot in
    # the UPDATE itself and advance it only after the write commits.
    retry = r.get("_release_retry") if isinstance(r, dict) else None
    retry_delete = retry and retry[1] is None and retry[0] == _release_identity(r, lease)
    guard, expected = _claim_snapshot_pred(r) if retry_delete else ("", ())
    try:
        cur = ledger.db.execute("UPDATE fetch_jobs SET next_try=?, updated_at=? " + _RENEWABLE_CLAIM + guard,
                                (new, now, *owner, now, *expected))
        ledger.db.commit()
    except BaseException:
        try:
            ledger.db.rollback()
        except sqlite3.Error:
            pass
        raise

    if cur.rowcount > 0 and isinstance(r, dict):
        r["_current_lease"] = new
        r["_claim_at"] = now
        if retry_delete:
            r["_release_retry"] = (_release_identity(r, new), *retry[1:])
        if "_cloud_lease" in r:
            r["_cloud_lease"] = new
    return new if cur.rowcount > 0 else None
