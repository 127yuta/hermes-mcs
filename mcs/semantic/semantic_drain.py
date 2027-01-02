"""Semantic drain engine: the durable-job worker (spec §14, §18).

Claims jobs, runs staged extraction/summary/audit, wires the Jev budget
and circuit, records plans, and emits notices. Transport, source bundles
and audit decisions are consumed from their defining modules. This worker
owns claims, guarded stage commits and job outcomes."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
import _mcs_path  # noqa: F401  registers every subdir as import root
from inference_version import CURRENT_VERSION as CURRENT_VERSION
from contextlib import ExitStack as ExitStack
from semantic_policy import KIND_ASSESS as KIND_ASSESS
from semantic_policy import KIND_AUDIT as KIND_AUDIT
from semantic_policy import KIND_BUNDLE as KIND_BUNDLE
from semantic_policy import KIND_CANDIDATE as KIND_CANDIDATE
from semantic_policy import KIND_COVERAGE as KIND_COVERAGE
from semantic_policy import KIND_DRAIN_RUN as KIND_DRAIN_RUN
from semantic_policy import KIND_FACTS as KIND_FACTS
from semantic_policy import KIND_FACTS_V2 as KIND_FACTS_V2
from semantic_policy import KIND_FACT_AUDIT as KIND_FACT_AUDIT
from semantic_policy import KIND_FACT_PROJ as KIND_FACT_PROJ
from semantic_policy import KIND_FACT_REPAIR as KIND_FACT_REPAIR
from semantic_policy import KIND_LOOP as KIND_LOOP
from semantic_policy import KIND_LOOP_EVENT as KIND_LOOP_EVENT
from semantic_policy import KIND_PLAN as KIND_PLAN
from semantic_policy import KIND_REPAIR as KIND_REPAIR
from semantic_policy import KIND_SHADOW_V2 as KIND_SHADOW_V2
from semantic_policy import KIND_SUMMARY as KIND_SUMMARY
from semantic_policy import KIND_SUMMARY_FORMAT_REPAIR as KIND_SUMMARY_FORMAT_REPAIR
from inference_version import LEGACY_VERSION as LEGACY_VERSION
from semantic_policy import SCHED_KIND as SCHED_KIND
from semantic_policy import SCHEMA_VERSION as SCHEMA_VERSION
from inference_version import VERSION_KEY as VERSION_KEY
from semantic_audit import audit_code as audit_code
from semantic_audit import audit_status_for as audit_status_for
import semantic_conversion as cohort  # noqa: F401 - retained facade module alias
from contextlib import contextmanager as contextmanager
import copy as copy
from semantic_store import current_artifact as current_artifact
from inference_version import current_meta_pred as current_meta_pred
import hashlib as hashlib
import heapq as heapq
from semantic_store import jev_state as jev_state
import mcs_util as mcs_util
from contextlib import nullcontext as nullcontext
import patient_priority as patient_priority
from inference_version import read_version as read_version
import semantic_audit as semantic_audit
import semantic_extraction as semantic_extraction
import semantic_facts as semantic_facts
import semantic_render as semantic_render
from mcs_util import strict_json as strict_json
from semantic_llm import summarize as summarize
import threading as threading
from semantic_loops import update_loops as update_loops
import writer_lock
import llm_availability  # noqa: E402
import semantic_store
from llm_retry import CLOUD_MAX_RETRIES
import semantic_transport
import semantic_unsent_defers
from semantic_summary_stages import (
    _shadow_v2_generation as _shadow_v2_generation,
    _shadow_v2_tried as _shadow_v2_tried,
    _jev_fail_flag as _jev_fail_flag,
    _job_diagnostics as _job_diagnostics,
    _why as _why,
    _summary_provenance as _summary_provenance,
    _summary_producer as _summary_producer,
    _summarize_observed as _summarize_observed,
    _claim_input_binding as _claim_input_binding,
    _summary_repair_pending as _summary_repair_pending,
    _summary_repair_evidence as _summary_repair_evidence,
    _empty_repair_prior as _empty_repair_prior,
    _empty_repair_candidate as _empty_repair_candidate,
    _store_empty_repair as _store_empty_repair,
    _reused_pass_current as _reused_pass_current,
    _prior_pending_findings as _prior_pending_findings,
    _write_result as _write_result,
    _park_needs_review as _park_needs_review,
)
from semantic_fact_stages import (
    _fact_stage as _fact_stage,
    _fact_v2_document as _fact_v2_document,
    _fact_canonical_audit as _fact_canonical_audit,
    _fact_legacy as _fact_legacy,
    _prefiltered as _prefiltered,
    proposition_quality_report as proposition_quality_report,
)
from semantic_job_processor import (
    _assess_target as _assess_target,
    _obtain_summary as _obtain_summary,
    _promote_loops as _promote_loops,
    _process_job_inner as _process_job_inner,
    _process_job as _process_job,
    _jev_error_brief as _jev_error_brief,
    _last_stage_artifact as _last_stage_artifact,
    _timed_llm as _timed_llm,
    NOT_SENT_BACKOFF_S as NOT_SENT_BACKOFF_S,
    _LLM_DOWN_REASONS as _LLM_DOWN_REASONS,
    _STAGE_KINDS as _STAGE_KINDS,
)
from semantic_scheduler_state import (
    _reload_job,
    _sched_state as _sched_state,
    _sched_write as _sched_write,
    _sched_update as _sched_update,
    _bounded_job_payload as _bounded_job_payload,
    _reservation_sched as _reservation_sched,
    _held_cursor_valid as _held_cursor_valid,
)
from semantic_reprocess import (
    _reprocess_patient_state as _reprocess_patient_state,
    _reprocess_proof_generation as _reprocess_proof_generation,
    _reprocess_proof_time_valid as _reprocess_proof_time_valid,
    _reprocess_bookmark_sealed as _reprocess_bookmark_sealed,
    reprocess_step as reprocess_step,
    reprocess_job as reprocess_job,
    _reprocess_execution_stale as _reprocess_execution_stale,
    _reprocess_execution_unverifiable as _reprocess_execution_unverifiable,
    _REPROCESS_PROOF_CONTRACT as _REPROCESS_PROOF_CONTRACT,
    _REALTIME_ORDER as _REALTIME_ORDER,
    _REALTIME_KEY as _REALTIME_KEY,
    LONG_FREE_DEFER_CAP as LONG_FREE_DEFER_CAP,
    _LONG_DEFERS_MAX as _LONG_DEFERS_MAX,
    _LONG_DEFERS_SCAN_BYTES as _LONG_DEFERS_SCAN_BYTES,
)
from semantic_due_selection import (
    _legacy_arrival,
    _revival_keys,
    _save_revival_cursor,
    _long_defers as _long_defers,
    _known_long_defer_generation as _known_long_defer_generation,
    _reserve_long_defer as _reserve_long_defer,
    _refund_long_defer as _refund_long_defer,
    _merge_long_defers as _merge_long_defers,
    _held_cursor_for as _held_cursor_for,
    _class_scope as _class_scope,
    selectable_version_sql as selectable_version_sql,
    _adopt_pending_arrival as _adopt_pending_arrival,
    _due_lanes as _due_lanes,
    _backlog_commit_reserve as _backlog_commit_reserve,
    _SchedulerUnavailable as _SchedulerUnavailable,
    _job_lock as _job_lock,
    _select_due as _select_due,
    _select_due_class as _select_due_class,
    _CloudSelectionIncomplete as _CloudSelectionIncomplete,
    _cloud_selection_identity as _cloud_selection_identity,
    _cloud_selection_memory_guard as _cloud_selection_memory_guard,
    _select_cloud_due as _select_cloud_due,
    _hold_cloud_job as _hold_cloud_job,
    _cloud_held_count as _cloud_held_count,
    _failover_refusal as _failover_refusal,
    _note_failover_refusal as _note_failover_refusal,
    _cloud_selection_page as _cloud_selection_page,
    _refill_due as _refill_due,
    _free_hold_scan_bound as _free_hold_scan_bound,
    _input_hold_digest as _input_hold_digest,
    _record_input_hold as _record_input_hold,
    _sweep_input_holds as _sweep_input_holds,
    _ARCHIVED_JOB as _ARCHIVED_JOB,
    _ELIGIBLE_SQL as _ELIGIBLE_SQL,
    _MALFORMED_JOB_SQL as _MALFORMED_JOB_SQL,
    BACKLOG_COMMIT_RESERVE_S as BACKLOG_COMMIT_RESERVE_S,
    _LONG_START_S as _LONG_START_S,
    _BACKLOG_TURN as _BACKLOG_TURN,
    _note_backlog_turn as _note_backlog_turn,
    _JOB_LOCK_BUCKETS as _JOB_LOCK_BUCKETS,
    _cloud_selection_lock as _cloud_selection_lock,
    _cloud_selection_progress as _cloud_selection_progress,
    _CLOUD_SELECTION_PAGE as _CLOUD_SELECTION_PAGE,
)
from semantic_drain_accounting import (
    _start_accounting,
    _JobAccounting,
    _record_job_defer,
    _job_metric as _job_metric,
    _defer_note as _defer_note,
    _apply_job_status as _apply_job_status,
    _free_hold as _free_hold,
    _hold_explains_deferral,
    _hold_waits_for_input as _hold_waits_for_input,
    _input_hold_recordable as _input_hold_recordable,
    _observation as _observation,
    _persist_drain_accounting as _persist_drain_accounting,
)

from functools import wraps, partial
import json
import math
import sqlite3
import time

from mcs_util import load_config, load_config_checked
from inference_version import (is_current)
import semantic_jev as jev
import semantic_local_jev as local_judge_module
import semantic_job_run
import semantic_policy
import semantic_patient_gate
import semantic_runtime as runtime

import semantic_publication as v4
from semantic_policy import BACKLOG_BUDGET_RESERVE as BACKLOG_BUDGET_RESERVE
from semantic_policy import (JOB_KIND, KIND_POLICY, KIND_USAGE, jev_lane_cap,
                             QC_JOB_KIND, drain_kinds, primary_verdicts_consumed, policy_fingerprint, runtime_config,
                             waits_for_jev_quota, local_judge)
import semantic_notice
from semantic_store import jev_usage_today
from semantic_jev_window import JEV_WAIT_SKIPS, jev_preflight_skip

import semantic_qc

# paused first, then rollout scope — the drain loop's long-standing priority
_GATE_ORDER = ("paused", "scope")

KIND_LOOP_COMPLETION = semantic_store.KIND_LOOP_COMPLETION

_partial_assessment = semantic_store._partial_assessment
_verified_prefilter = semantic_store._verified_prefilter
_valid_primary_assessment = semantic_store._valid_primary_assessment
_primary_assessment_history = semantic_store._primary_assessment_history
_valid_primary_history = semantic_store._valid_primary_history
_loop_completion_manifest = semantic_store._loop_completion_manifest
_reprocess_target_state = semantic_store.reprocess_target_state


_REPROCESS_JOB_MAX_BYTES = semantic_store._REPROCESS_JOB_MAX_BYTES


# Backlog lanes run the O(corpus) preamble maintenance (projection
# invalidation and the reprocess walk slice) under the shared run lock at
# most once per this interval per process; the tick's realtime lane still
# runs both on every pass, so the backlog copy is only a freshness backstop
# and must not cost a slice of lock time per job.
_BACKLOG_INVALIDATE_S = 600.0
# Room a QC job needs to start; its Jev calls have no pre-send cutoff.
_QC_START_RESERVE_S = 15.0
# Per-pass cap for the inference reprocess keyset walk: it is resumable by
# cursor, so a short slice each drain still advances it without letting one
# pass consume the window the model jobs and the snapshot tail need.
REPROCESS_STEP_BUDGET_S = 5.0
# The same hard time cap bounds every pass; use the widest keyset slice the
# resumable walker allows so the wait between maintenance passes is not spent
# re-reading tiny fixed pages.
REPROCESS_STEP_LIMIT = 128
# A backlog worker releases the run lock around every model/Jev call and
# must retake it before persisting the result. The tick (run_check) can
# hold that lock for its whole RUN_DEADLINE_S (480 s) after waiting
# LOCK_WAIT_S (150 s) itself; with the shared 150 s reacquire bound a call
# ending inside that window was abandoned (run_lock_lost), leaving the
# job untouched and exiting the resident (2026-10-09). Outwait a full
# tick instead — never past the pass deadline run_due was given.
RUN_LOCK_REACQUIRE_S = 660.0
_invalidated_at: float | None = None


class _LateLockRetake(BaseException):
    """Only waiting to retake the lock made the job late. Discard the result.

    As with RunLockLost, generic exception handlers must not charge an
    attempt for the discarded answer or error.
    """


class _DrainLock:
    """Track a borrowed run lock and the unlocked windows of one drain.

    Lock waits use the pass deadline, even when the served job has an
    earlier deadline. Selection runs outside a job. All timings are
    log-only and carry no job identity.
    """

    def __init__(self, ledger, fd, lane, deadline, held_since, out, lock_window=None):
        self.ledger = ledger
        self.lock_window = lock_window
        self.fd = fd
        self.wait_s = RUN_LOCK_REACQUIRE_S if lane == "backlog" else None
        self.deadline = deadline
        self.job_deadline = None
        self.held_since = held_since
        self.released = False
        self.out = out
        if fd is not None:
            out["lock_hold"] = {"hold_max_s": 0.0, "hold_sum_s": 0.0, "hold_count": 0}

    def start_transport(self):
        """Only passes that clear maintenance report transport timings."""
        self.out["transport"] = {
            "llm_transport_s": 0.0, "llm_reacquire_s": 0.0,
            "jev_transport_s": 0.0, "jev_reacquire_s": 0.0,
            "select_transport_s": 0.0, "select_reacquire_s": 0.0}

    def _record_hold(self, until):
        if self.fd is None:
            return
        stats = self.out["lock_hold"]
        hold = until - self.held_since
        stats["hold_sum_s"] += hold
        stats["hold_max_s"] = max(stats["hold_max_s"], hold)
        stats["hold_count"] += 1

    def finish(self):
        """Include the tail only if this process still holds the borrowed lock."""
        if self.fd is not None and not self.released:
            self._record_hold(time.monotonic())
        return self.out

    def record_loss(self, result, error):
        self.out["run_lock_lost"] = ("held" if error.held else
                                     "updated" if error.updated else "timeout")
        result["errors"].append("semantic: run_lock_lost")

    def call(self, kind, call, *args, **kwargs):
        started, ended, lost = time.monotonic(), None, False
        self._record_hold(started)
        try:
            window = self.lock_window or writer_lock.unlocked_transport
            with window(self.ledger.db, self.fd, wait_s=self.wait_s, deadline=self.deadline):
                try:
                    return call(*args, **kwargs)
                finally:
                    ended = time.monotonic()
        except writer_lock.RunLockLost as error:
            lost = True
            self.released = not error.held
            if ended is not None:
                wait = writer_lock.RUN_LOCK_REACQUIRE_S if self.wait_s is None else self.wait_s
                self.out["run_lock_lost_detail"] = {
                    "kind": kind, "transport_s": round(ended - started, 1),
                    "reacquire_s": round(time.monotonic() - ended, 1),
                    "window_s": round(max(0.0, min(wait, self.deadline - ended)), 1)}
            raise
        finally:
            if ended is not None:
                # Unrounded totals preserve the contribution of short calls.
                transport = self.out["transport"]
                transport[f"{kind}_transport_s"] += ended - started
                transport[f"{kind}_reacquire_s"] += time.monotonic() - ended
            self.held_since = time.monotonic()
            if (not lost and ended is not None and self.job_deadline is not None
                    and ended <= self.job_deadline < self.held_since):
                raise _LateLockRetake(kind)


def _drain_config(cfg, result):
    """Read one configuration generation and report each diagnostic once."""
    scfg, errors = runtime_config(cfg)
    generation = runtime.config_generation(cfg)
    for error in errors:
        if error not in result["errors"]:
            result["errors"].append(error)
    return scfg, errors, generation


def _drain_preamble(ledger, cfg, scfg, result, out, *, deadline, lane, cloud_only):
    """Return the initial scheduler state when the job loop may run.

    An enabled drain checks the scheduler before any maintenance. Invalidation
    also runs when disabled. Reprojection needs disk space but no model, so
    it precedes the endpoint breaker.
    """
    global _invalidated_at
    if scfg["mode"] != "off":
        try:
            initial_sched, _ = _reservation_sched(ledger)
        except Exception:
            result['errors'].append('semantic: long_defer_reservation_failed')
            out['long_defer_reservation_failed'] = True
            return None
    now_m = time.monotonic()
    maintenance = not cloud_only and (lane != "backlog" or _invalidated_at is None
                                      or now_m - _invalidated_at >= _BACKLOG_INVALIDATE_S)
    if maintenance:
        phase_started = time.perf_counter()
        v4.invalidate_projections(ledger.db, scfg)
        out["invalidate_s"] = round(time.perf_counter() - phase_started, 3)
        _invalidated_at = time.monotonic()
    if scfg["mode"] == "off":
        return None
    if maintenance:
        phase_started = time.perf_counter()
        try:
            out['inference_reprocess'] = reprocess_step(
                ledger, cfg, limit=REPROCESS_STEP_LIMIT,
                deadline=min(deadline,
                             time.monotonic() + REPROCESS_STEP_BUDGET_S))
        except Exception as error:
            out['inference_reprocess'] = {'status': 'error', 'complete': False}
            result['errors'].append(f'semantic_reprocess: {type(error).__name__}')
        out["reprocess_s"] = round(time.perf_counter() - phase_started, 3)
    free_mb = llm_availability.disk_free_mb(ledger.db)
    if free_mb is not None and free_mb < llm_availability.disk_floor_mb():
        out["disk_free_mb"] = round(free_mb)
        return None
    if not cloud_only:
        phase_started = time.perf_counter()
        try:
            out["reproject"] = v4.reproject_stale(ledger, scfg)
        except Exception as e:
            result["errors"].append(f"semantic_reproject: {type(e).__name__}")
        out["reproject_s"] = round(time.perf_counter() - phase_started, 3)
    # The endpoint breaker applies only to drains with semantic readers.
    circuit_s = llm_availability.circuit_open_s(ledger.db)
    if circuit_s and not cloud_only and primary_verdicts_consumed(scfg):
        out["circuit_open_s"] = round(circuit_s)
        return None
    return initial_sched


class _DrainJudge:
    """Keep one judgment client bound to the configuration that created it."""

    def __init__(self, scfg, generation, client, *, llm_fn, cloud_only, qc_ledger=None, read_qc_config):
        self._llm_fn = llm_fn
        self._cloud_only = cloud_only
        self._qc_ledger = qc_ledger
        self._qc_project_id = None  # No patient is selected during preflight.
        self._read_qc_config = read_qc_config
        self.qc_authorized = None
        self._injected = client is not None
        self._generation = generation
        self.client = client if self._injected else self._create(scfg)

    def _create(self, scfg):
        local = local_judge(scfg)
        if local:
            # A local judgment is itself a local-model call.
            if self._cloud_only or scfg["mode"] == "off":
                return None
        elif scfg["daily_request_budget"] <= 0 or scfg["jev_held"]:
            return None
        limits = {"attempt_timeout": scfg["attempt_timeout_seconds"],
                  "job_budget": scfg["job_budget_seconds"],
                  "max_attempts": scfg["max_attempts_per_try"]}
        if local:
            return local_judge_module.LocalJevClient(
                llm_fn=self._llm_fn, model=scfg["_judge_model"], **limits)
        self.qc_authorized = None
        ledger = self._qc_ledger
        if ledger is not None:
            key = jev.quality_api_key()
            current = self.qc_authorized = partial(
                semantic_qc.send_authorized, ledger, key, self._read_qc_config, self._generation,
                project_id=self._qc_project_id)
        else:
            key = jev.api_key()

            def current():
                return bool(key) and jev.api_key() == key
        return jev.JevClient(api_key=key, key_current=current, model=scfg["model"], **limits)

    def for_job(self, scfg, generation, *, ledger, job):
        """Refresh a managed client. A mismatched injected client stays unavailable."""
        client = self.client
        local = client is not None and getattr(client, "uses_jev_window", True) is False
        mismatch = client is not None and local != local_judge(scfg)
        if self._injected:
            return client, mismatch
        # Bind the same patient to reservation and dispatch. A later job
        # may check another patient or use the ordinary semantic policy.
        qc_ledger, pid = (ledger, job["project_id"]) if job["kind"] == QC_JOB_KIND else (None, None)
        if mismatch or client is None or self._generation != generation or (
                not local_judge(scfg) and (self._qc_ledger is not qc_ledger or self._qc_project_id != pid)):
            self._qc_ledger = qc_ledger
            self._qc_project_id = pid
            self._generation = generation
            self.client = self._create(scfg)
        return self.client, False

    def preflight(self, ledger, scfg, lane, skip, out):
        """Check this job's judge and set its live per-request quota and timeouts."""
        client = self.client
        cap = jev_lane_cap(scfg["daily_request_budget"], lane)
        if local_judge(scfg):
            return skip or (None if client is not None else "service_unavailable"), cap
        skip = skip or jev_preflight_skip(
            ledger, scfg, lane=lane, has_client=client is not None,
            key_present=client is not None and bool(getattr(client, "api_key", True)),
            usage_today=jev_usage_today)
        if client is not None and skip in (None, "daily_budget", "backlog_reserved"):
            if skip is None:
                # A single job may make multiple requests. Charge each against
                # the remaining quota even when earlier jobs used this client.
                remaining = cap - jev_usage_today(ledger)
                client.request_cap = client.requests_made + remaining
            else:
                out["budget_exhausted"] = True
            if hasattr(client, "attempt_timeout"):
                client.attempt_timeout = scfg["attempt_timeout_seconds"]
            if hasattr(client, "job_budget"):
                client.job_budget = scfg["job_budget_seconds"]
        return skip, cap


def _alternate_execution(cfg, scfg, payload):
    """A key appearing or disappearing must not re-seed a queued automatic job."""
    if not scfg.get("_fallback_model") or "mode" in cfg.get("semantic", {}):
        return False
    other = semantic_store.alternate_judge(scfg)
    return other is not None and runtime.execution_marker_state(
        payload, runtime.execution_generation(other)) == "current"


def _job_policy(db, cfg, scfg, token, payload, skip):
    """Bind the judge without changing the queue's policy or authorizing another send."""
    implicit = semantic_policy.implicit_jev_policy(scfg)
    reference = implicit or scfg
    candidate = (semantic_policy.local_fallback_policy(cfg, reference, skip) if skip else
                 semantic_policy.local_fallback_candidate(reference))
    if candidate is None:
        return None if implicit else scfg
    alternate = "execution_generation" in payload and _alternate_execution(cfg, scfg, payload)
    unavailable = implicit is not None or alternate or skip is not None
    closed = None
    if token.kind == QC_JOB_KIND:
        # A local continuation still needs the same proof after Jev recovers.
        closed = semantic_qc.terminal_skip(db, token, payload, reference)
        selected = semantic_qc.automatic_judge(db, token, payload, reference, candidate,
                                               unavailable=unavailable, closed_by=closed)
    else:
        selected = semantic_job_run.automatic_judge(
            db, token, payload, reference, candidate, unavailable=unavailable,
            implicit_local=scfg if implicit and not alternate else None)
    if selected is None:
        return None
    if not local_judge(selected):
        # The reconstructed external policy can verify a receipt, never authorize a call.
        return None if implicit or alternate else selected
    if semantic_job_run.has_judge_usage(db, token, payload, closed_by=closed):
        return None
    generation = payload["execution_generation"] if alternate else runtime.execution_generation(scfg)
    return {**selected, "_fallback_execution_generation": generation}


def _skip_verifiable(ledger, scfg, errors, cfg_path):
    """A skipped external judgment still needs a readable window and usage ledger."""
    if errors:
        return False
    if not local_judge(scfg) or semantic_policy.implicit_jev_policy(scfg):
        try:
            if scfg["until"] is not None and time.time() >= mcs_util.until_epoch(scfg["until"]):
                return False
            runtime._jev_window_check(config_path=cfg_path)
            jev_usage_today(ledger)
        except (jev.JevError, ValueError, sqlite3.Error):
            return False
    return True


def _prepare_due_work(ledger, scfg, policy, lane, jev_client, result, out):
    """Revisit waiting inputs and seed QC before selecting the first batch."""
    if lane == "backlog":
        try:
            input_holds = _sweep_input_holds(ledger, scfg, policy)
            if input_holds:
                out["input_holds"] = input_holds
        except Exception:
            result["errors"].append("semantic: input_hold_sweep_failed")
    if scfg["mode"] != "off" and scfg["extract_qc"] == "annotate":
        try:
            qc_cap = jev_lane_cap(scfg["daily_request_budget"], lane)
            if local_judge(scfg):
                qc_skip_mode = jev_client is None
            else:
                qc_skip_mode = (jev_client is None or scfg["jev_held"] or
                                not getattr(jev_client, "api_key", True) or
                                runtime.circuit_open(ledger) or jev_usage_today(ledger) >= qc_cap)
            if qc_skip_mode:
                semantic_qc._qc_seed(ledger, time.time(), skip_mode=True)
            else:
                semantic_qc._qc_seed(ledger, time.time())
        except Exception:
            result["errors"].append("semantic: qc_seed_failed")


class _ExecutionRepair:
    """Re-bind each selected outdated execution under its job lock until the pass deadline.

    Each re-bind is reprocess_job's own short fenced transaction, and the
    re-bound row is then served like any current job in the same slot. A
    stale root selected after the pass deadline waits on the bounded hold
    cursor. A row replaced before classification is held too, never
    re-bound under another input. (Until 2026-12 one re-bind per pass left
    a large archived backlog waiting a pass per row.)
    """

    def __init__(self, ledger, cfg, cfg_path, deadline, result):
        self.ledger = ledger
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.deadline = deadline
        self.result = result

    @staticmethod
    def _stale(job, scfg):
        payload = runtime.parse_payload(job)
        return is_current(payload) and _reprocess_execution_stale(
            payload, runtime.execution_generation(scfg))

    def resolve(self, job, scfg):
        """Return the row to use and its hold reason, if any. A vanished row is skipped."""
        if not self._stale(job, scfg) or _alternate_execution(self.cfg, scfg, runtime.parse_payload(job)):
            return job, None
        if time.monotonic() >= self.deadline:
            return job, 'semantic_repair_deferred'
        fresh = _reload_job(self.ledger, job['job_id'])
        if fresh is None:
            return None, None
        if fresh['payload'] != job['payload'] or fresh['state'] != job['state']:
            # Do not try to repair a replacement selected under another input.
            if self._stale(fresh, scfg):
                return fresh, 'semantic_repair_deferred'
            return fresh, None

        try:
            repair = reprocess_job(self.ledger, self.cfg, dict(fresh),
                                   deadline=self.deadline, cfg_path=self.cfg_path)
        except Exception as error:
            repair = {'status': 'error'}
            self.result['errors'].append(f'semantic_reprocess_job: {type(error).__name__}')
        status = repair.get('status')
        generation = repair.get('generation', runtime.execution_generation(scfg))
        if status in ('repaired', 'not_stale'):
            # The repair transaction may have observed a new config or row.
            job = _reload_job(self.ledger, job['job_id'])
            if job is None:
                return None, None
            payload = runtime.parse_payload(job)
            if not is_current(payload) or not _reprocess_execution_stale(payload, generation):
                return job, None
        elif status in ('paused', 'excluded'):
            runtime.transition(self.ledger, runtime.JobToken.from_row(job), 'defer', retry_in=300)
        return job, 'semantic: execution_repair_' + str(status)


def _intake_unverified(out, result):
    result["errors"].append("semantic: intake_hold_unverified")
    out["intake_hold_unverified"] = True


def _refund_unused(ledger, token, reservation, result):
    """Return an unused long-output reservation, recording any failure."""
    if reservation is None:
        return
    try:
        _refund_long_defer(ledger, token, reservation)
    except Exception:
        result["errors"].append("semantic: long_defer_refund_failed")


def _settle_deferral(accounting, token, reservation, status, scfg, job_progressed, result):
    """Settle the reserved defer, retaining the original short-budget stop signal."""
    diagnostics = accounting.diagnostics
    budget_short = status == "deferred_short"
    if budget_short and not job_progressed and not (
            diagnostics.get("not_sent") == "jev_next_call"
            and float(scfg["job_budget_seconds"]) >= runtime.jev_start_reserve(scfg)):
        # nothing persisted this pass: a free defer would loop
        # forever (and re-spend Jev every minute) — charge a bounded
        # attempt like any other overrun. A first Jev request the
        # pre-send cutoff refused was never sent, and a job budget
        # that fits one would let it start next pass: that stays free.
        status = "retry"
    elif (status == "deferred" and not job_progressed
            and accounting.llm_timing["dispatched"]
            and diagnostics.get("not_sent") is None
            and diagnostics.get("code") != "lock_retake_late"
            and not diagnostics.get("jev_wait")):
        # A possible send keeps its slot. Only a hold that explains the whole
        # defer earns one short recheck for this input and execution. Charge
        # further calls without progress, or an unexplained deadline, as retries.
        if (accounting.job["kind"] == JOB_KIND
                and _hold_explains_deferral(accounting.job, diagnostics, include_transient=True)
                and semantic_unsent_defers.recheck_available(
                    runtime.parse_payload(accounting.job), runtime.execution_generation(scfg))):
            diagnostics["dispatch_recheck"] = True
        else:
            status = "retry"
    if status in ("deferred", "deferred_backoff") \
            and diagnostics.get("not_sent") == "long_output_needs_budget":
        n = reservation[1]['n'] if reservation is not None else 0
        if n > LONG_FREE_DEFER_CAP:
            # this generation keeps meeting passes too short for
            # its long-output call — stop the free loop: charge
            # the attempt (ends 'failed' at the ceiling, where
            # revive_failed and the operator can see it)
            _why(diagnostics, "long_output_defer_capped")
            out = accounting.out
            out["long_output_capped"] = out.get("long_output_capped", 0) + 1
            status = "retry"
    else:
        _refund_unused(accounting.ledger, token, reservation, result)
    return status, budget_short


def idle_cloud_pass(ledger, cfg: dict) -> dict | None:
    """The result of a cloud-only pass that has no job to run, else None.

    The cloud worker asks this before it waits for the run lock. The real
    selector answers on its own read-only connection; what it accepted stays
    in its progress, so ``run_due`` selects and verifies the same job again
    under the lock. A read that cannot finish within its few seconds answers
    None: the pass then runs as if a job were waiting. ``cloud_held`` counts
    the jobs this lane alone keeps waiting out a refused send."""
    scfg, _errors = runtime_config(cfg)
    kinds = drain_kinds(scfg)
    if kinds:
        try:
            if _select_cloud_due(ledger, "backlog", kinds, scfg["extract_qc"] == "annotate", 1,
                                 deadline=time.monotonic() + 10, isolated=True)[0]:
                return None
        except _CloudSelectionIncomplete:
            return None
    return {"done": 0, "deferred": 0, "selected": 0, "cloud_held": _cloud_held_count() if kinds else 0}


@semantic_transport.with_local_model_scope
def run_due(ledger, cfg: dict, result: dict, deadline: float,
            jev_client=None, llm_fn=None, max_jobs: int = 4,
            cfg_path: str | None = None, run_lock_fd=None,
            lane: str | None = None, cloud_only: bool = False,
            prioritize_patients: bool = False, start_by: float | None = None,
            yield_to_extraction: bool = False, lock_window=None) -> dict:
    """Drain due semantic jobs inside the tick's remaining budget.
    start_by, when given, ends the window for starting jobs earlier than
    ``deadline``, which still bounds each started job's transports and commit.
    yield_to_extraction (the resident's own extraction could still select work)
    leaves notification-free jobs to a later pass (``_class_scope``).
    ``lock_window`` replaces ``writer_lock.unlocked_transport`` around each call
    with a caller's wrapper of it that also measures the window.
    OFF returns before any job creation, external calls, or auto-drain
    (AT-053) — the projection-invalidation maintenance can still run
    first. The caller's shared run lock is held by
    run_check; a standalone CLI takes acquire_run_lock itself.
    cfg_path, when given, re-validates config between jobs so an OFF
    flip mid-run takes effect at the next job boundary (AT-060)."""
    import cloud_policy
    started_at = time.perf_counter()
    started_wall = time.time()
    # run-lock hold epoch for lock_hold accounting: the caller holds the
    # lock from run_due entry until the first unlocked_transport release
    held_since = time.monotonic()
    if lane not in (None, "realtime", "backlog"):
        raise ValueError("semantic_lane_invalid")
    if cloud_only and (lane != "backlog" or llm_fn is not None):
        raise ValueError("semantic_cloud_lane_invalid")
    if type(max_jobs) is not int or not 1 <= max_jobs <= 32:
        raise ValueError("semantic_max_jobs_invalid")
    scfg, errors, cfg_generation = _drain_config(cfg, result)
    current_cfg = cfg
    observation_config_changed = False
    out = {"mode": scfg["mode"], "done": 0, "deferred": 0,
           "failed": 0, "left": None, "budget_exhausted": False,
           # jobs whose pass persisted at least one new stage artifact
           # (usage receipts excluded) — "no completion" is not "no
           # progress" for the tick's starvation guard (2026-09-30)
           "progressed": 0,
           # fixed-shape phase timings for the preamble maintenance calls
           "invalidate_s": None, "reprocess_s": None, "reproject_s": None}
    run_lock = _DrainLock(ledger, run_lock_fd, lane, deadline, held_since, out, lock_window)
    initial_sched = _drain_preamble(ledger, cfg, scfg, result, out,
                                    deadline=deadline, lane=lane, cloud_only=cloud_only)
    if initial_sched is None:
        return run_lock.finish()
    drain_started = _start_accounting(ledger, out, started_at)
    policy = policy_fingerprint(scfg)
    previous_policy = ledger.db.execute(
        "SELECT content FROM artifacts WHERE kind=? "
        "ORDER BY artifact_id DESC LIMIT 1", (KIND_POLICY,)).fetchone()
    if previous_policy is None or previous_policy["content"] != policy:
        ledger.artifact_add(KIND_POLICY, policy)
    cloud_backlog = llm_fn is None and lane == "backlog"
    if llm_fn is None:
        llm_fn = semantic_transport.llm_chat
    original_llm = llm_fn
    run_lock.start_transport()
    # Log-only totals belong to this pass output; only its explicit stage chain may add to them.
    shadow_stats = out["shadow_v2"] = {"calls": 0, "incomplete": 0, "s": 0.0}

    # Endpoint health shared with the extract lane's breaker: a refused
    # connection / 503 never consumes an attempt here (LLMNotSent -> free
    # defer, which also refreshes updated_at), so without this feed an
    # outage of any length stayed invisible to the breaker and the stall
    # alert. Counted once per pass; an answered call resets the streak.
    llm_health = {"down": False, "fed": False}
    marks_unsaved0 = semantic_transport.long_mark_failures()
    long_defers = _long_defers(ledger)

    @wraps(original_llm)
    def unlocked_llm(*args, **kwargs):
        try:
            text = run_lock.call("llm", original_llm, *args, **kwargs)
        except runtime.LLMNotSent as e:
            if getattr(e, "stage", "") in _LLM_DOWN_REASONS:
                if not llm_health["fed"]:
                    llm_availability.circuit_failure(ledger.db)
                llm_health["down"] = llm_health["fed"] = True
            raise
        if isinstance(text, str):
            llm_availability.circuit_success(ledger.db)
            llm_health["down"] = False
        return text

    llm_fn = unlocked_llm

    def read_qc_config():
        return cfg if cfg_path is None else load_config_checked(cfg_path, wait=False)

    qc_active = scfg["extract_qc"] == "annotate"
    judge = _DrainJudge(scfg, cfg_generation, jev_client, llm_fn=llm_fn, cloud_only=cloud_only,
                        qc_ledger=ledger if qc_active else None, read_qc_config=read_qc_config)
    jev_transport = partial(run_lock.call, "jev") if run_lock_fd is not None else None
    if not cloud_only:
        _prepare_due_work(ledger, scfg, policy, lane, judge.client, result, out)
    # Semantic jobs whose results no feature reads are never run: they stay
    # pending, unchanged, and become due again once a reader is enabled.
    kinds = drain_kinds(scfg)
    if JOB_KIND not in kinds:
        out["unread_semantic_pending"] = out["pending_by_kind"].get(JOB_KIND, 0)
    if not kinds:
        out["left"] = 0
        return run_lock.finish()
    # arrival-descended seeds outrank import/replay seeds: a deep
    # backfill must never starve a fresh notification's evaluation
    # (§19.1's existing-work-first ordering applied inside the queue
    # too). 'eligible' is set at seed time and survives payload merges,
    # so a merged arrival+history job keeps its priority.
    # T14: the backfill cohort additionally gets a guaranteed share of
    # every window — a continuous arrival stream cannot starve runnable
    # backlog (persisted accounting row keeps it restart-safe).
    # These shares apply within each patient class; archived patients
    # receive only capacity left by active patients.
    # QC dedicated frame: kind ordering puts semantic rows ahead of QC
    # in both cohorts. Long generations can consume the whole window
    # and starve QC without attempting it. QC gets a bounded share,
    # served FIRST
    # (each pass is one bounded chunked eval), expanding into whatever
    # the semantic lanes leave unused. A 1-job window cannot be split —
    # QC falls back to the persisted cohort alternation inside the
    # non-eligible lane.
    hold_lane = lane or 'combined'
    held_after = initial_sched.get('payload_hold_cursors', {}).get(hold_lane)

    def select_cloud(*args, **kwargs):
        try:
            return run_lock.call("select", _select_cloud_due, *args, **kwargs,
                                 deadline=deadline, isolated=run_lock_fd is not None)
        except writer_lock.RunLockLost as e:
            # Same outcome as a loss in a job's transport window: no further
            # writes, and the pass record (with run_lock_lost_detail) is still
            # returned to the caller instead of ending the worker silently.
            run_lock.record_loss(result, e)
            raise _CloudSelectionIncomplete("run_lock_lost") from e
    try:
        cursor_arg = {'held_after': held_after} if held_after is not None else {}
        local_selector = prioritize_patients or yield_to_extraction
        selector = (select_cloud if cloud_only else
                    partial(_select_due, prioritize_patients=prioritize_patients,
                            yield_to_extraction=yield_to_extraction) if local_selector else _select_due)
        first_batch = selector(ledger, lane, kinds, qc_active, max_jobs, long_defers,
                                  **cursor_arg)
    except _CloudSelectionIncomplete as error:
        out['cloud_selection_incomplete'] = True
        out['cloud_selection_reason'] = str(error)
        return run_lock.finish()
    except _SchedulerUnavailable:
        result['errors'].append('semantic: long_defer_reservation_failed')
        out['long_defer_reservation_failed'] = True
        return run_lock.finish()
    due = first_batch[0]
    consumed_turns = {}
    sched_mut = {"consumed_turns": consumed_turns, 'hold_cursor_expected': held_after}
    saw_held = False
    repair = _ExecutionRepair(ledger, cfg, cfg_path, deadline, result)

    def hold_job(job, mutation, reason='semantic: job_payload_held'):
        nonlocal saw_held
        saw_held = True
        out['payload_hold_count'] = out.get('payload_hold_count', 0) + 1
        reasons = out.setdefault('hold_reasons', [])
        if reason not in reasons:
            reasons.append(reason)
        if reason not in result['errors']:
            result['errors'].append(reason)
        cursor = _held_cursor_for(job, lane)
        if cursor is not None:
            sched_mut.update(hold_cursor_changed=True, hold_cursor_lane=hold_lane,
                             hold_cursor=cursor)
        if mutation.get('turn') and job['job_id'] == mutation.get('turn_job_id'):
            consumed_turns[mutation.get('turn_key', 'turn')] = mutation['turn']
    out["lanes"] = {"arrival": 0, "backfill": 0}
    if qc_active:
        out["lanes"]["qc"] = 0
    selected = {"qc": 0, "arrival": 0, "backfill": 0}
    # Kinds still selectable this pass: once a QC job waits for the Jev
    # quota, the other QC rows would only wait too, so later selections leave
    # them (state and attempts untouched) and the scan window goes to work
    # that can run.
    live_kinds = list(kinds)

    def quota_waits(kind):
        if kind in live_kinds and len(live_kinds) > 1:
            live_kinds.remove(kind)

    freed = {"n": 0}
    for job, cohort_name, mutation in _refill_due(
            ledger, lane, live_kinds, qc_active, max_jobs, long_defers,
            first_batch, selected, out, deadline, consumed_turns, held_after,
            selector=selector if cloud_only or local_selector else None, freed=freed):
        if start_by is not None and time.monotonic() >= start_by:
            out["start_window_closed"] = True
            break
        if job["kind"] not in live_kinds:
            continue
        if llm_health["down"] and (job["kind"] == JOB_KIND or local_judge(scfg)):
            # The endpoint refused this pass: the remaining model jobs
            # would each only re-defer (and rewrite updated_at); they
            # stay due for the next pass. External-Jev QC rows need no
            # local model, but local-judge QC rows do.
            continue
        with _job_lock(ledger, job["job_id"]) as held:
            if not held:
                out["lock_skipped"][job["kind"]] = \
                    out["lock_skipped"].get(job["kind"], 0) + 1
                continue
            if cloud_only:
                # Selection ran without the writer lock. Re-read the full job
                # and its live admission before any transition or model call.
                fresh = _reload_job(ledger, job['job_id'])
                live_cfg = load_config(cfg_path) if cfg_path is not None else load_config()
                project = job['project_id']
                admission = semantic_transport.cloud_lane_admission(
                    live_cfg, lane='backlog', project_id=project)
                if (time.monotonic() >= deadline or fresh is None or tuple(fresh) != tuple(job)
                        or not admission.open
                        or not cloud_policy.history_target_ready(ledger.db, project, job['message_id'])
                        or not mutation.get('cloud_snapshots', {}).get(job['job_id'])
                        or mutation['cloud_snapshots'][job['job_id']] != _cloud_selection_identity(
                            ledger.db, project, job['message_id'])):
                    out['cloud_selection_changed'] = True
                    continue
                job = fresh
            if job['kind'] == JOB_KIND:
                import semantic_intake_hold
                try:
                    semantic_intake_hold.validate_indexes(ledger.db)
                    invalid_payload = _known_long_defer_generation(job['payload']) is None
                    if invalid_payload and semantic_intake_hold.quarantine_invalid_job(ledger, job):
                        out['failed'] += 1
                        continue
                    intake_held = semantic_intake_hold.has_held_root(
                        ledger.db, job['project_id'], job['message_id'])
                except sqlite3.Error:
                    _intake_unverified(out, result)
                    break
                if intake_held:
                    hold_job(job, mutation, 'semantic: intake_held')
                    continue
                if invalid_payload:
                    hold_job(job, mutation)
                    continue
                # The adoption gate returns current rows unchanged.
                try:
                    job = _adopt_pending_arrival(ledger, job, out)
                except ValueError as error:
                    if str(error) != 'semantic_intake_hold_unverified':
                        raise
                    _intake_unverified(out, result)
                    break
                if job is None:
                    continue
                job, hold_reason = repair.resolve(job, scfg)
                if job is None:
                    continue
                if hold_reason is not None:
                    hold_job(job, mutation, hold_reason)
                    continue
            token = runtime.JobToken.from_row(job)
            payload = runtime.parse_payload(job)
            if (job['kind'] == JOB_KIND and is_current(payload)
                    and _reprocess_execution_unverifiable(payload)):
                # contract=1 without a verifiable stored generation is
                # unknown evidence: hold it on the bounded cursor instead
                # of letting it burn attempts in the model path.
                hold_job(job, mutation,
                         'semantic: execution_contract_unverified')
                continue
            limit = runtime.attempt_limit(payload)
            job_skip = None
            if not local_judge(scfg) and runtime.circuit_open(ledger):
                out["circuit_open"] = True
                circuit = runtime._circuit_state(ledger)
                if circuit["failure_class"] not in runtime._CIRCUIT_FAILURE_CLASSES:
                    break
                job_skip = "circuit_open"
            from mcs_queries import paused
            # the pause judgment stays here, before the per-job config re-read;
            # scope joins it at its own later point — one shared priority order
            if semantic_patient_gate.patient_gate(
                    _GATE_ORDER, paused=paused(ledger.db, job["project_id"])) == "paused":
                runtime.transition(ledger, token, "defer", retry_in=300)
                _defer_note(out, "paused")
                continue
            if cfg_path is not None:
                current_cfg = load_config(cfg_path)
                scfg, errors, current_generation = _drain_config(current_cfg, result)
                observation_config_changed |= current_generation != cfg_generation
                cfg_generation = current_generation
                if scfg["mode"] == "off":
                    runtime.transition(ledger, token, "defer", retry_in=300)
                    _defer_note(out, "mode_off")
                    out["mode"] = "off"
                    break
                if job["kind"] == JOB_KIND and not primary_verdicts_consumed(scfg):
                    out["unread_semantic_pending"] = out.get(
                        "pending_by_kind", {}).get(JOB_KIND, 0)
                    continue
            jev_client, client_mismatch = judge.for_job(scfg, cfg_generation, ledger=ledger, job=job)
            if client_mismatch:
                job_skip = "service_unavailable"
            # A semantic job's first call is exempt from the in-call reserve
            # gate. Starting below that reserve can burn a doomed
            # generation and a retry attempt before any useful progress.
            # Only start one when a call can plausibly fit, using the same
            # reserve applied to follow-up calls. Further stages defer
            # via BudgetShort without charging an attempt. QC rows and
            # semantic jobs without a local-model stage start on the short
            # floor here; one that will send to Jev also needs room for its
            # first request, checked below once its Jev skip is known.
            jev_only_job = job["kind"] == QC_JOB_KIND or not primary_verdicts_consumed(scfg)
            floor = deadline - (_QC_START_RESERVE_S if jev_only_job
                                else min(runtime.LLM_CALL_RESERVE_S,
                                         float(scfg["job_budget_seconds"]) * 2 / 3))
            if lane == "backlog":
                floor -= _backlog_commit_reserve(scfg)
            if time.monotonic() > floor:
                out["floor_skipped"][job["kind"]] = \
                    out["floor_skipped"].get(job["kind"], 0) + 1
                if job["kind"] == QC_JOB_KIND:
                    _defer_note(out, "deadline")
                    break
                continue
            if semantic_patient_gate.patient_gate(
                    _GATE_ORDER,
                    # already cleared above: a pause starting mid-job is next pass's fact
                    in_scope=(scfg["project_ids"] is None
                              or job["project_id"] in scfg["project_ids"])) == "scope":
                # outside the rollout scope — defer instead of leaving it
                # due-now, so a backlog of out-of-scope rows cannot fill
                # the whole max_jobs window and starve in-scope work. The
                # row stays pending: a later project_ids change resumes it.
                runtime.transition(ledger, token, "defer", retry_in=300)
                _defer_note(out, "out_of_scope")
                continue
            if token.attempts < 0 or token.attempts >= limit:
                # A row can be re-seeded or manually edited while it is waiting
                # in this due-list snapshot.  Close an exhausted row with the
                # complete token CAS before any client, budget, or network path.
                # Keep OFF/paused/out-of-scope rows untouched; they retain the
                # existing queue hold contract until the feature can run again.
                if runtime.transition(ledger, token, "failed",
                                      reason_code=runtime.failure_reason_code("attempt_limit")):
                    out["failed"] += 1
                else:
                    _defer_note(out, "commit_rejected")
                continue
            try:
                job_skip, lane_cap = judge.preflight(ledger, scfg, lane, job_skip, out)
            except (ValueError, sqlite3.Error):
                result["errors"].append("semantic: jev_skip_unverified")
                _defer_note(out, "jev_skip_unverified")
                break
            if (("_fallback_model" in scfg or (job_skip is None and not local_judge(scfg)))
                    and cloud_policy.stopped(ledger)):
                # A standing stop is a hold, never a quality result or a failed attempt.
                runtime.transition(ledger, token, "defer", retry_in=300)
                _defer_note(out, "paused")
                continue
            try:
                job_scfg = _job_policy(ledger.db, current_cfg, scfg, token, payload, job_skip)
            except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
                job_scfg = None
            if job_scfg is None:
                runtime.transition(ledger, token, "defer", retry_in=300)
                _defer_note(out, "jev_skip_unverified")
                continue
            fallback = semantic_policy.automatic_local_job(job_scfg)
            if fallback and (cloud_only or llm_health["down"] or llm_availability.circuit_open_s(ledger.db)):
                # Leave it immediately available to a worker with a local model.
                if cloud_only:
                    _hold_cloud_job(job, NOT_SENT_BACKOFF_S)
                _defer_note(out, "local_judge")
                continue
            if (job_skip is not None or fallback) and not _skip_verifiable(ledger, scfg, errors, cfg_path):
                if "semantic: jev_skip_unverified" not in result["errors"]:
                    result["errors"].append("semantic: jev_skip_unverified")
                runtime.transition(ledger, token, "defer", retry_in=300)
                _defer_note(out, "jev_skip_unverified")
                continue
            if fallback:
                jev_client = judge._create(job_scfg)
                job_skip = None
            if job_skip in JEV_WAIT_SKIPS and waits_for_jev_quota(scfg, lane, job["kind"]):
                # This job would complete with nothing but a skipped
                # assessment: leave it due for the next quota window. With no
                # local-model work in the pass nothing else can progress, so
                # the pass ends; otherwise local-model jobs go on.
                _defer_note(out, job_skip)
                if not primary_verdicts_consumed(scfg):
                    break
                quota_waits(job["kind"])
                continue
            if (job["kind"] == JOB_KIND and jev_only_job and job_skip is None
                    and time.monotonic() > deadline - runtime.jev_start_reserve(scfg)):
                # its first Jev request must pass the pre-send cutoff
                out["floor_skipped"][job["kind"]] = \
                    out["floor_skipped"].get(job["kind"], 0) + 1
                continue
            job_jev = None if job_skip is not None else jev_client
            reserve_fn = None
            if (job_jev is not None and not local_judge(job_scfg)
                    and getattr(jev_client, "supports_attempt_hooks", False)):
                reserve_fn = runtime.usage_reserver(
                    ledger, token, kind=KIND_USAGE, model=jev.model_in_use(scfg),
                    project_id=job["project_id"], message_id=job["message_id"],
                    daily_request_budget=lane_cap, config_path=cfg_path, authorized=judge.qc_authorized,
                    request_target=semantic_transport.jev_request_target if job["kind"] == JOB_KIND else None)
            reservation = None
            if job['kind'] == JOB_KIND:
                try:
                    reservation = _reserve_long_defer(ledger, token)
                except Exception as error:
                    cause = str(error) if type(error) is ValueError else None
                    if cause == 'semantic_intake_held':
                        hold_job(job, mutation, 'semantic: intake_held')
                        continue
                    if cause == 'semantic_intake_hold_unverified':
                        _intake_unverified(out, result)
                        break
                    if 'semantic: long_defer_reservation_failed' not in result['errors']:
                        result['errors'].append('semantic: long_defer_reservation_failed')
                    out['long_defer_reservation_failed'] = True
                    if cause == 'semantic_long_defers_capacity':
                        hold_job(job, mutation, 'semantic: long_defer_capacity')
                    elif cause in ('semantic_job_payload_unreadable', 'semantic_long_defer_generation_unknown'):
                        hold_job(job, mutation)
                    continue
                if reservation is None:
                    continue
            if start_by is not None and time.monotonic() >= start_by:
                # the gates above (job lock, cloud re-read, quota checks,
                # the long-defer reservation) can outlast the start window:
                # undo the reservation and leave the job due, unserved
                _refund_unused(ledger, token, reservation, result)
                out["start_window_closed"] = True
                break
            # only now has the job cleared every gate — the persisted
            # fairness counters count jobs that were actually served, not
            # selections lost to circuit/budget/pause breaks (T14)
            selected[cohort_name] += 1
            if job["job_id"] == mutation.get("turn_job_id"):
                consumed_turns[mutation.get("turn_key", "turn")] = mutation["turn"]
            if lane == "backlog":
                _note_backlog_turn(job["kind"])
            accounting = _JobAccounting(ledger, job, jev_client, llm_fn, out)
            diagnostics = accounting.diagnostics
            if job_skip is not None:
                diagnostics["jev_skip_reason"] = job_skip
            if cloud_only:
                diagnostics["failover_before"] = _failover_refusal(job)
            job_run_deadline = runtime.job_deadline(scfg, deadline)
            run_lock.job_deadline = job_run_deadline
            llm_failure_seq0 = semantic_transport.llm_failure_state()[0]
            try:
                if job["kind"] == QC_JOB_KIND:
                    qc_jev_transport = None
                    if local_judge(job_scfg):
                        # Local judgment is another bounded use of this job's
                        # local-model path. Account its time with the job's
                        # other model calls; it is never Jev-window transport.
                        def qc_jev_transport(_generate, prompt, timeout):
                            return runtime.llm_call(
                                accounting.timed_llm, prompt, job_run_deadline, timeout_cap=timeout,
                                max_tokens=getattr(job_jev, "max_tokens", None))
                    status = semantic_qc._process_qc_job(
                        ledger, job_scfg, job, job_jev, job_run_deadline,
                        reserve_fn=reserve_fn, cfg_path=cfg_path,
                        config_generation=cfg_generation,
                        jev_transport=qc_jev_transport if local_judge(job_scfg) else jev_transport,
                        jev_timing=None if local_judge(job_scfg) else accounting.jev_timing,
                        skip_reason=job_skip, lane=lane, diagnostics=diagnostics)
                else:
                    status = _process_job(
                        ledger, job_scfg, job, job_jev, accounting.timed_llm, job_run_deadline,
                        cfg_path=cfg_path,
                        config_generation=cfg_generation,
                        reserve_fn=reserve_fn, lane=lane, diagnostics=diagnostics, shadow_stats=shadow_stats,
                        jev_skip=job_skip,
                        jev_transport=None if local_judge(job_scfg) else jev_transport,
                        jev_timing=None if local_judge(job_scfg) else accounting.jev_timing,
                        cloud_transport=partial(run_lock.call, "llm")
                        if cloud_backlog else None, llm_timing=accounting.llm_timing, cloud_only=cloud_only)
            except writer_lock.RunLockLost as e:
                # An updater won the lock in a transport window (or the
                # bounded reacquire expired). Make no further writes: the job
                # stays pending with its attempts untouched. Its previously
                # committed long-defer reservation remains conservatively charged;
                # the _job_lock flock is released on return.
                # later jobs are not started, and the caller ends the
                # tick/batch on out["run_lock_lost"].
                run_lock.record_loss(result, e)
                return run_lock.finish()
            except _LateLockRetake:
                # the run lock is held again; nothing from the late call was
                # kept, and the input is not at fault
                _why(diagnostics, "lock_retake_late")
                status = "deferred"
            except Exception as e:
                _why(diagnostics, f"exception_{type(e).__name__}")
                _apply_job_status(ledger, token, limit, "error", False, out,
                                  reason_code=runtime.failure_reason_code(diagnostics["code"]))
                result["errors"].append(
                    f"semantic {job['message_id']}: {type(e).__name__}")
                status = None
            run_lock.job_deadline = None
            job_progressed = accounting.stop(status)
            status, budget_short = _settle_deferral(
                accounting, token, reservation, status, scfg, job_progressed, result)
            used = accounting.record(token, cohort_name, status, job_scfg, reserve_fn)
            if status is None:
                continue
            _record_job_defer(out, status, diagnostics, jev_error=getattr(job_jev, "last_error", None))
            if cloud_only:
                _note_failover_refusal(job, diagnostics.get("failover_provider"))
            free_hold = _free_hold(job, lane, status, diagnostics,
                                   used, accounting.llm_timing["dispatched"], job_progressed)
            input_wait = free_hold and _hold_waits_for_input(job, diagnostics)
            if (diagnostics.get("unsent_stopped") is True and payload.get("eligible")
                    and diagnostics.get("unsent_worker_wait") is not True):
                # like a parked hand-over: the realtime lane keeps retrying a new arrival
                input_wait = False
            if input_wait and _input_hold_recordable(diagnostics):
                try:
                    digest = _input_hold_digest(ledger, job, scfg, policy)
                    if digest is not None:
                        _record_input_hold(ledger, token, digest)
                except Exception as error:
                    note = ("semantic: input_hold_capacity" if type(error) is ValueError
                            and str(error) == "semantic_input_holds_capacity"
                            else "semantic: input_hold_state_unsaved")
                    if note not in result["errors"]:
                        result["errors"].append(note)
            # Only a hold known to wait on an input change takes the hourly
            # wait; a multi-target one needs every target's own cause.
            # Congestion evidence is the job's own last model failure: the
            # failure-write generation must have moved inside this job (a
            # stale note from an earlier job never exempts), the failure must
            # be a transport one whose /slots observation saw another slot
            # mid-work. Latest-wins per call: a job whose last call succeeded
            # carries no failure note at all, so a quiet failure after a
            # congested one can only under-exempt, never over-exempt.
            seq1, fail_code, fail_detail = semantic_transport.llm_failure_state()
            congested = (seq1 != llm_failure_seq0 and fail_code == "transport"
                         and isinstance(fail_detail, dict)
                         and fail_detail.get("congested") is True)
            passed_over = (cloud_only and status in ("deferred", "deferred_backoff")
                           and diagnostics.get("not_sent") == "cloud_not_sent"
                           and diagnostics.get("not_sent_stopped") is True
                           # a counted run of unsent defers ends here: _apply_job_status clears it
                           and semantic_unsent_defers.PAYLOAD_KEY not in payload
                           and _hold_cloud_job(job, NOT_SENT_BACKOFF_S))
            if passed_over or input_wait and diagnostics.get("unsent_stopped") is True:
                out["stops_held"] = out.get("stops_held", 0) + 1
            if passed_over:
                # The refused member holds no paid unit (another member of the job may), so
                # only this lane waits out the stop: the row stays due as it was for a local lane.
                out["deferred"] += 1
            elif _apply_job_status(ledger, token, limit, status, budget_short, out,
                                   free_hold=input_wait,
                                   worker_wait=diagnostics.get("unsent_worker_wait") is True,
                                   parked=diagnostics.get("unsent_parked") is True,
                                   arrival=bool(payload.get("eligible")),
                                   runtime_off=diagnostics.get("runtime_off") is True,
                                   reason_code=runtime.failure_reason_code(diagnostics["code"]),
                                   congestion=congested,
                                   recheck=diagnostics.get("dispatch_recheck") is True,
                                   unsent_hold=(job["kind"] == JOB_KIND
                                                and semantic_unsent_defers.counted(status, diagnostics)),
                                   execution=runtime.execution_generation(scfg)):
                break
            if diagnostics.get("jev_wait"):
                # the quota ran out inside this job: no later job can call Jev,
                # and only local-model work could still progress in this pass
                out["budget_exhausted"] = True
                if not primary_verdicts_consumed(scfg):
                    break
                quota_waits(job["kind"])
            # A free hold with no new work must not starve independent due jobs.
            if free_hold:
                selected[cohort_name] -= 1
                freed["n"] += 1
            if getattr(getattr(jev_client, "last_error", None),
                       "kind", "") == "payment_required":
                # the service refuses every call until the account is
                # settled — stop this pass here rather than spend one
                # more 402 per remaining job (2026-10-08)
                result["errors"].append("semantic: jev_payment_required")
                out["jev_blocked"] = "payment_required"
                break
    if out.get("run_lock_lost"):
        # a refill selection lost the run lock: nothing below may write
        return run_lock.finish()
    if held_after and not saw_held and sum(selected.values()):
        sched_mut.update(hold_cursor_changed=True, hold_cursor_lane=hold_lane, hold_cursor=None)
    if llm_health["fed"]:
        out["llm_down"] = True
    if (out.get('long_defer_reservation_failed')
            and 'semantic: long_defer_reservation_failed' not in result['errors']):
        result['errors'].append('semantic: long_defer_reservation_failed')
    unsaved = {cause: n - marks_unsaved0.get(cause, 0)
               for cause, n in semantic_transport.long_mark_failures().items()
               if n > marks_unsaved0.get(cause, 0)}
    if unsaved:
        # long-output marks this pass could not persist (T8): the
        # suppression still holds in-process, but a restart repeats
        # the base-ceiling call — surfaced instead of swallowed
        out["long_mark_unsaved"] = unsaved
    if not cloud_only and scfg["mode"] == "enforce" and scfg["summary_mode"] == "enforce":
        try:
            out["degraded_notices"] = semantic_notice.emit_degraded(ledger, scfg)
        except Exception:
            out["degraded_notices"] = 0
            result["errors"].append("semantic: degraded_scan_failed")
    if not out.get('cloud_selection_incomplete'):
        kind_ph = ",".join("?" * len(kinds))
        out["left"] = ledger.db.execute(
            f"SELECT COUNT(*) FROM fetch_jobs WHERE kind IN ({kind_ph}) "
            "AND state='pending' AND next_try<=?", (*kinds, time.time())).fetchone()[0]
    out["elapsed_s"] = time.perf_counter() - drain_started
    out["observation"] = _observation(
        started_wall, time.time(), cfg_generation, lane, out["job_metrics"])
    if observation_config_changed:
        # One run must not attribute earlier jobs to its final config,
        # even if settings changed and later returned to the initial value.
        out["observation"]["complete"] = False
    if due:
        _persist_drain_accounting(ledger, scfg, out, result, selected,
                                  qc_active, sched_mut, None,
                                  long_defers)
    return run_lock.finish()


# Bounded automatic retry of exhausted semantic and extract_qc jobs (owner
# requests 2026-09-30 and 2026-12-16). Bounded three ways so a permanently
# broken input cannot burn the Jev or local-model budget: at most REVIVE_MAX
# jobs of each kind per pass, each job at most REVIVE_PER_INPUT times for the
# same input generation, and only after REVIVE_COOLDOWN_S since it failed.
# A semantic job at the cap gets exactly one more revival when the execution
# generation (model, registry, interpretation policy) changed since its last
# revival: the same input under different execution is a new chance. QC rows
# have no such renewal, and only QC rows inside the QC age scope are revived.
# Each revival records manual_attempt_limit = attempts + 1 (attempt_limit
# still floors it at the default ceiling); a source change resets the count.
REVIVE_MAX = 20
REVIVE_PER_INPUT = CLOUD_MAX_RETRIES
REVIVE_COOLDOWN_S = 6 * 3600
# payload key: the execution generation of the job's latest revival
REVIVE_EXECUTION_KEY = "auto_retry_execution"


def revive_failed(ledger, now: float | None = None, *, cfg=None) -> dict:
    """Give exhausted 'failed' semantic/QC jobs one more bounded attempt.

    Oldest failures first. With ``cfg`` only the kinds the drain runs
    (``drain_kinds``) are revived; without it, semantic jobs only. Retries
    keep the source generation and accumulated attempts. Only a verified
    legacy arrival gets a new job generation on migration; explicit execution
    bindings stay failed on that path. ``auto_retry`` counts
    revivals of the current input so the per-input cap survives restarts,
    and ``retry_command_id`` fences a worker that captured the pre-revival
    payload (same mechanism as the human retry command). A revived job is
    pending again, so its failure ``reason_code`` is cleared; the next
    outcome writes its own. A job of a version the drain never selects
    (``selectable_version_sql``) would get no attempt: it stays failed with
    its reason, and is counted in neither result. skipped_cap counts
    exhausted inputs in the inspected window. scan_pending indicates
    the read budget ran out; the next pass resumes from the saved key.
    skipped_scheduler_invalid means that a damaged scheduler stopped
    the pass; revived still counts the attempts already committed."""
    now = time.time() if now is None else now
    out = {"revived": 0, "skipped_cap": 0}
    kinds, execution = (JOB_KIND,), None
    if cfg is not None:
        scfg, errors = runtime_config(cfg)
        kinds = () if errors else drain_kinds(scfg)
        if errors or JOB_KIND not in kinds:
            out["skipped_no_result_reader"] = not errors
            out["skipped_config_invalid"] = bool(errors)
        if not kinds:
            return out
        execution = runtime.execution_generation(scfg)
    try:
        for kind in kinds:
            _revive_kind(ledger, kind, now, execution if kind == JOB_KIND else None, out)
    except ValueError as exc:
        if exc.args != ("semantic_scheduler_invalid",):
            raise
        # The drain itself cannot start without its defer and hold records.
        out["skipped_scheduler_invalid"] = True
    return out


def _revival_input(kind, now):
    """Recheck one indexed key and exclude held rows before attempting a write."""
    query = (
        "SELECT job_id,kind,project_id,message_id,attempts,updated_at,"
        "CAST(payload AS BLOB) AS payload,CAST(reason_code AS BLOB) AS reason,"
        + selectable_version_sql() + " AS selectable FROM fetch_jobs "
        "WHERE job_id=? AND updated_at=? AND kind=? AND state='failed' "
        "AND typeof(payload)='text' AND octet_length(payload)<=? "
        "AND typeof(attempts)='integer' AND attempts>=0 AND attempts<? "
        "AND typeof(project_id)='integer' AND typeof(message_id)='integer' "
        "AND (reason_code IS NULL OR (typeof(reason_code)='text' AND octet_length(reason_code)<=256)) "
        "AND reason_code IS NOT 'semantic_payload_invalid' AND reason_code IS NOT 'semantic_retired' ")
    params = (kind, _REPROCESS_JOB_MAX_BYTES, runtime.MAX_SQL_INTEGER)
    scope, scope_params = runtime.revival_scope_sql(kind, now)
    return query + scope, params + scope_params


def _revival_payload(db, row, codec, execution, now, out):
    """Grant one more attempt only on a readable input with a verifiable retry budget."""
    import semantic_intake_hold
    if not row["selectable"]:
        return None
    try:
        raw = row["payload"].decode(codec)
    except UnicodeError:
        return None
    pl = semantic_intake_hold._validated_payload(db, raw, row["project_id"], row["message_id"])
    if pl is None or (row["kind"] == JOB_KIND and _reprocess_execution_unverifiable(pl)):
        return None
    # SQLite may see a NUL-suffixed key as the real version or arrival flag.
    # A legacy row must also pass the drain's exact-key adoption check.
    legacy = not is_current(pl)
    if legacy:
        # Only semantic arrivals have a migration path. An old QC token
        # cannot be committed by the processor, even if marked eligible.
        if row["kind"] != JOB_KIND:
            return None
        # Do not turn a history import or a replay into an arrival. A job
        # with an explicit execution contract belongs to the replay path.
        if (not _legacy_arrival(pl) or pl.get("eligible") is not True
                or not mcs_util.valid_hash(pl.get("source_generation"))
                or any("\0" in key for key in pl)
                or any(key in pl for key in ("execution_generation", "execution_contract",
                                              "reprocess_reasons", "summary_redo_targets"))
                or pl.get("reprocess_only", False) is not False
                or pl.get("notification_free", False) is not False):
            return None
        if "origin" in pl:
            origin = pl["origin"]
            if (not isinstance(origin, dict) or origin.get("notification_free", False) is not False
                    or not semantic_notice.arrival_source(origin.get("source"))
                    or not mcs_util.positive(origin.get("event_id"))):
                return None
    n = pl.get("auto_retry", 0)
    if type(n) is not int or not 0 <= n < runtime.MAX_SQL_INTEGER:
        return None
    if n >= REVIVE_PER_INPUT:
        previous = pl.get(REVIVE_EXECUTION_KEY)
        # A missing marker is a legacy row; a damaged one never renews the budget.
        if (execution is None or previous == execution
                or (REVIVE_EXECUTION_KEY in pl and not mcs_util.valid_hash(previous))):
            out["skipped_cap"] += 1
            return None
    pl["auto_retry"] = n + 1
    if execution is not None:
        pl[REVIVE_EXECUTION_KEY] = execution
    pl["manual_attempt_limit"] = row["attempts"] + 1
    pl["retry_command_id"] = f"auto-{int(now)}-{row['job_id']}"
    if row["kind"] == JOB_KIND:
        semantic_unsent_defers.reset(pl)
    return runtime.RevivalInput(pl, codec, legacy)


def _revive_kind(ledger, kind, now, execution, out) -> None:
    """Keep the scan bounded even when no failed input can be revived."""
    import semantic_intake_hold
    key = "revival_cursor_" + kind
    expected = _reservation_sched(ledger)[0].get(key)
    scan_limit = 1024
    remaining = 8 * _REPROCESS_JOB_MAX_BYTES
    keys, cutoff, position = _revival_keys(ledger.db, kind, now - REVIVE_COOLDOWN_S, expected, scan_limit + 1)
    query, params = _revival_input(kind, now)
    codec = semantic_intake_hold._codec(ledger.db)
    quota = out["revived"] + REVIVE_MAX
    # Arrival provenance can require walking a project's notification
    # history. Only verify otherwise runnable legacy jobs, at most one batch.
    legacy_left = REVIVE_MAX
    for index, (updated_at, job_id) in enumerate(keys):
        if out["revived"] >= quota or index >= scan_limit or remaining < _REPROCESS_JOB_MAX_BYTES:
            # Freeze the cutoff until the end of this sweep: new failures
            # cannot indefinitely postpone a second look at an earlier hold.
            position = [*keys[index - 1], cutoff]
            break
        row = ledger.db.execute(query, (job_id, updated_at, *params)).fetchone()
        if row is None:
            continue
        remaining -= len(row["payload"])
        prepared = _revival_payload(ledger.db, row, codec, execution, now, out)
        if prepared is None:
            continue
        if prepared.legacy:
            if not legacy_left:
                position = [*keys[index - 1], cutoff]
                break
            legacy_left -= 1
        with ledger.db:
            changed = runtime.revive_failed_tx(ledger, row, prepared, now)
        out["revived"] += changed
    if out["revived"] >= quota and expected is None:
        return  # A full batch leaves the oldest remaining failures first.
    _save_revival_cursor(ledger, key, expected, position)
    if position and out["revived"] < quota:
        out["scan_pending"] = True


def main() -> int:
    """Bounded background drain; transport releases the ingestion lock."""
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--drain", action="store_true",
                    help="loop run_due until the queue is empty or "
                         "--stop-after expires")
    ap.add_argument("--stop-after", type=float, default=3600.0)
    ap.add_argument("--max-jobs", type=int, default=8)
    ap.add_argument("--revive-failed", action="store_true",
                    help="before draining, give exhausted failed jobs one "
                         "more bounded attempt")
    args = ap.parse_args()
    if not args.drain:
        if not args.revive_failed:
            ap.error("--drain or --revive-failed required")
        # Bookkeeping only: revive_failed's per-row conditional UPDATE is
        # a CAS on the selected failed input, so it needs no run lock — taking one
        # made the 6-hourly maintenance report failure whenever a tick or
        # drain held the lock at that moment (2026-10).
        from ledger import Ledger
        from mcs_util import CONF_PATH, DB
        led = Ledger(DB)
        try:
            print(json.dumps(revive_failed(led, cfg=load_config(CONF_PATH))))
        finally:
            led.close()
        return 0
    if not 1 <= args.max_jobs <= 32:
        ap.error("max-jobs must be between 1 and 32")
    if not math.isfinite(args.stop_after) or args.stop_after < 0:
        ap.error("stop-after must be a finite nonnegative number")
    from ledger import Ledger
    from mcs_util import CONF_PATH, DB
    from writer_lock import acquire_run_lock
    led = None
    stop = time.monotonic() + args.stop_after
    totals = {"done": 0, "deferred": 0, "failed": 0, "batches": 0}
    try:
        while time.monotonic() < stop:
            lock_fd = acquire_run_lock()
            if lock_fd is None:
                time.sleep(min(10, max(0.0, stop - time.monotonic())))
                continue
            try:
                cfg = load_config(CONF_PATH)
                if led is None:
                    led = Ledger(DB)
                    if args.revive_failed:
                        totals["revive"] = revive_failed(led, cfg=cfg)
                # The batch must fit one full job budget so a canonical
                # generation can complete. A shorter batch can repeatedly
                # abandon useful work and exhaust the retry allowance of
                # revived jobs without letting the generation finish. Still
                # bounded: the tick waits at most job_budget+30 s.
                try:
                    batch_s = max(
                        120.0, float(runtime_config(cfg)[0]
                                     ["job_budget_seconds"]) + 30.0)
                except Exception:
                    batch_s = 480.0
                result = {"errors": []}
                out = run_due(
                    led, cfg, result,
                    deadline=min(stop, time.monotonic() + batch_s),
                    max_jobs=args.max_jobs, cfg_path=CONF_PATH,
                    run_lock_fd=lock_fd, lane="backlog")
            finally:
                os.close(lock_fd)
            totals["batches"] += 1
            for k in ("done", "deferred", "failed"):
                totals[k] += out.get(k) or 0
            totals["left"] = out.get("left")
            # ts/pid: a window cut short (e.g. gateway restart kills
            # the catchup) is judged later from mcs.log
            print(json.dumps({**out, "batches": totals["batches"],
                              "ts": time.time(), "pid": os.getpid()},
                             ensure_ascii=False, default=str),
                  flush=True)
            if out.get("run_lock_lost"):
                # an update/rollback ran under us: this process holds the
                # old code, so it must not take the lock again
                totals["stopped"] = "run_lock_lost"
                break
            if out.get("left") == 0:
                totals["stopped"] = "queue_empty"
                break
            if not out.get("done"):
                # deferred/failed-only batches mean every claimable job
                # is backed off — hot-looping re-claims the same rows.
                time.sleep(min(10, max(0.0, stop - time.monotonic())))
            else:
                time.sleep(min(1, max(0.0, stop - time.monotonic())))
    finally:
        if led is not None:
            led.close()
    print(json.dumps({**totals, "ts": time.time(), "pid": os.getpid()},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
