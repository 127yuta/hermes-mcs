"""Resume bounded whole-corpus inference reprocessing from scheduler witnesses."""
from __future__ import annotations
import ledger_schema
import mcs_util
import semantic_store
import copy
import json
import math
import sqlite3
import time
from types import SimpleNamespace
from datetime import datetime
from site_time import JST
from inference_version import (CURRENT_VERSION, VERSION_KEY, is_current)
import semantic_runtime as runtime
from semantic_policy import (JOB_KIND, primary_verdicts_consumed, runtime_config)
import semantic_notice
import semantic_transport
import semantic_reprocess_limits as _limits

from semantic_scheduler_state import (
    _reload_job,
    _reservation_sched,
    _sched_state,
    _sched_update,
)
from semantic_store import _REPROCESS_JOB_MAX_BYTES as _REPROCESS_JOB_MAX_BYTES

# scope, then permission (both read as 'excluded'), then paused — the
# patient-state observer's order
_REPROCESS_PATIENT_GATE_ORDER = ("scope", "permission", "paused")


def _reprocess_patient_state(ledger, row, cfg, scfg, witness=None):
    """Inspect patient proofs without replacing a rollup whose freshness is unproved."""
    import patient_context_refresh
    from mcs_queries import paused
    pid = row['project_id']
    import semantic_patient_gate
    # scope and permission collapse into the one 'excluded' outcome here, in
    # the scope-first order the combined condition always evaluated
    if semantic_patient_gate.patient_gate(
            _REPROCESS_PATIENT_GATE_ORDER,
            in_scope=scfg['project_ids'] is None or pid in scfg['project_ids'],
            permission_denied=row['fetch_reason'] in _limits.DENIED_REASONS) is not None:
        return 'excluded'
    import semantic_intake_unstored
    if semantic_intake_unstored.has_unstored(ledger.db, pid):
        return 'held'
    if semantic_patient_gate.patient_gate(
            _REPROCESS_PATIENT_GATE_ORDER, paused=paused(ledger.db, pid)) == "paused":
        return 'paused'
    proof = patient_context_refresh.inference_coverage(ledger.db, pid, cfg)
    if not is_current(proof):
        return 'pending'
    if not proof['complete']:
        dependency = proof.get('dependencies', {}).get('coverage', {})
        if dependency.get('terminal', 0):
            return 'terminal_gap'
        if dependency.get('repairable', 0):
            return 'repair_pending'
        counts = proof['sources']
        if counts['failed']:
            return 'failed'
        if counts['held'] or proof['status'] == 'off':
            return 'held'
        if counts['incomplete'] or proof['status'] in ('unacquired', 'dependency_gap'):
            return 'incomplete'
        return 'pending'
    import rollup_coverage
    proof = rollup_coverage.completion_coverage(ledger.db, pid, cfg)
    if not is_current(proof) or proof.get('current') is not True:
        return 'rollup_unverified'
    if witness is not None:
        witness.update(proof)
    return 'current'


_REPROCESS_PROOF_CONTRACT = 1
_HASH64_GLOB = '[0-9a-f]' * 64


def _reprocess_proof_generation(ledger, cfg, scfg):
    """Bind completion to interpretation and scope, never credentials or spending caps."""
    import patient_context_refresh
    import rollup
    import rollup_coverage
    import cloud_inference
    import local_llm
    cloud = cfg.get('cloud_llm', {})
    cloud = cloud if isinstance(cloud, dict) else {'mode': 'invalid'}
    contract_cfg = dict(cfg)
    contract_cloud = {key: value for key, value in cloud.items()
                      if key not in runtime.CLOUD_OPERATING_LIMITS}
    if contract_cloud:
        contract_cfg['cloud_llm'] = contract_cloud
    else:
        contract_cfg.pop('cloud_llm', None)

    def cloud_contract(**use):
        # Unresolvable cloud settings send nothing, so local work still completes under a
        # fixed mark; the settings' repair then changes the generation and rechecks once.
        try:
            return cloud_inference.cloud_provider_contract(contract_cfg, **use)
        except cloud_inference.CloudFallback:
            return 'cloud_contract_unresolved'
    return mcs_util.payload_hash({
        'contract': _REPROCESS_PROOF_CONTRACT, 'target_classification': 'empty-body-v1',
        'execution': runtime.execution_generation(scfg),
        'semantic': {**{key: scfg.get(key) for key in ('mode', 'summary_mode', 'loop_mode',
                     'extract_qc', 'project_ids')},
                     'runtime_meaning_fingerprint': scfg.get('runtime_meaning_fingerprint',
                                                             scfg.get('candidate_fingerprint'))},
        # Scan and summary contracts keep dependency coverage; the local model
        # only rechecks completion, it never invalidates an artifact.
        'context': {'scan': patient_context_refresh._contract(),
                    'summary': patient_context_refresh._summary_contract(),
                    'local_model': local_llm.resolve(cfg)[1]},
        'context_options': patient_context_refresh.options(cfg),
        'cloud': {key: cloud.get(key) for key in ('mode', 'routes', 'project_ids', 'exclude_project_ids', 'model')},
        'cloud_contract': cloud_contract(),
        'cloud_repair_contract': cloud_contract(route='semantic_backlog', purpose='quality_repair'),
        'rollup': rollup_coverage.config_generation(cfg),
        'dictionary': rollup.generation_signature(ledger.db),
        'references': tuple(ledger.db.execute('SELECT COUNT(*),MAX(artifact_id) FROM artifacts WHERE kind=?',
                                             (rollup.REF_KIND,)).fetchone()),
        'patients': tuple(ledger.db.execute('SELECT COUNT(*),MAX(project_id) FROM patients').fetchone())})


def _reprocess_proof_time_valid(progress, now):
    started, until = progress.get('proof_started_at'), progress.get('proof_valid_until')
    checked = progress.get('proof_checked_at', started)
    return (type(started) in (int, float) and math.isfinite(started) and 0 <= started <= now
            and type(checked) in (int, float) and math.isfinite(checked) and started <= checked <= now
            and (until is None or type(until) in (int, float) and math.isfinite(until) and now < until < 1e12))


def _reprocess_execution_stale(pl, generation):
    """contract=1 payload bound to a different, well-formed execution generation.

    Only int 1 (never True/1.0) and a stored generation that is itself a
    valid hash qualify; anything else is unknown evidence and is kept,
    never auto-repaired."""
    return runtime.execution_marker_state(pl, generation) == 'stale'


def _reprocess_execution_unverifiable(pl):
    """Explicit execution marker that cannot be verified.

    Covers contract=1 with an absent/malformed generation AND every other
    explicit marker fragment (non-int-1 contract, a lone generation):
    unknown evidence — held, never processed and never auto-repaired.
    A payload with neither marker key is legitimate legacy and returns
    False."""
    return runtime.execution_marker_state(pl, None) == 'unverifiable'


def _reprocess_unbound_done(ledger, row, state, pl):
    """Completed marker-less job whose per-post assessment predates the registry.

    Arrival and history seeds write no execution marker, so a done job of
    theirs cannot show which interpretation it was evaluated under. Only a
    registry bump is read from its results: the newest per-post assessment
    (the one without a fact_id) names an older registry. Any other outdated
    result keeps the existing repair_required contract. The pass adopts the
    job once under the current generation; the rebuilt assessment names the
    current registry, so it is not adopted again."""
    if state != 'repair_required' or runtime.execution_marker_state(pl, None) != 'legacy':
        return False
    import semantic_jev
    from semantic_prior_registry import latest_post_assessment
    _, meta = latest_post_assessment(ledger.db, row['project_id'], row['message_id'])
    registry = meta.get('registry') if meta is not None else None
    return type(registry) is str and registry != semantic_jev.REGISTRY_VERSION


def _reprocess_unbound_summary_generation(ledger, row, state, old, pl, scfg):
    """Completed marker-less job whose current summary predates the summary meaning generation.

    Passing/skipped earlier-generation summaries always qualify. A held job
    qualifies only when its current summary is an earlier-generation oversize
    or overlong stub, so unrelated human-review holds stay untouched."""
    if (state not in ('legacy_passed', 'legacy_skipped', 'held')
            or old is None or old['state'] != 'done'
            or runtime.execution_marker_state(pl, None) != 'legacy'
            or scfg.get('summary_mode') == 'off'):
        return False
    import semantic_summary_chunks
    root = row['parent_id'] or row['message_id']
    bundle = semantic_store.thread_bundle(ledger.db, row['project_id'], root, [row['message_id']])
    if bundle is None:
        return False
    scfg = semantic_store.target_policy(ledger.db, bundle, scfg, row['message_id'])
    summary = semantic_store.current_artifact(
        ledger.db, semantic_store.KIND_SUMMARY, row['message_id'],
        bundle['source_fingerprint'], semantic_store.policy_fingerprint(scfg))
    if summary is None or semantic_summary_chunks.row_current(summary['meta']):
        return False
    if state == 'held':
        return bool(summary['meta'].get('output_overlong') or summary['meta'].get('input_oversize'))
    return True


def _job_identity_same(token, current):
    """Full fetch_jobs identity captured before adoption, mirroring
    runtime.job_matches field coverage plus the raw payload."""
    return (token.kind == current.kind
            and token.project_id == current.project_id
            and token.message_id == current.message_id
            and token.state == current.state
            and token.attempts == current.attempts
            and token.payload_digest == current.payload_digest
            and token.generation == current.generation
            and token.source_generation == current.source_generation
            and token.payload_raw == current.payload_raw)


def _retired(job):
    """A job a human retired through the receipt path; replay never revives it."""
    return job['state'] == 'failed' and job['reason_code'] == 'semantic_retired'


# Target states whose results a replay redoes. The bulk pass never re-seeds any
# other state; reprocess_job re-binds a pending job without one only to finish it.
_REPAIR_REPLAY_STATES = frozenset({'pending', 'repair_required', 'held', 'failed', 'legacy_passed', 'legacy_skipped'})


def _reprocess_arrival_event(db, project_id, message_ids, state, pl):
    """Live arrival provenance to preserve when re-seeding a pending job."""
    if (state == 'pending' and isinstance(pl, dict) and pl.get('eligible')
            and not pl.get('notification_free')):
        return semantic_notice.origin_event_id(db, project_id, message_ids)
    return None


_REPROCESS_REASON_ORDER = ('initial_adoption', 'stale_public_version',
                           'stale_execution_generation', 'legacy_registry',
                           'legacy_summary_generation',
                           'stale_source_generation', 'target_missing')


def _reprocess_seed_origin(generation, arrival):
    return {'source': 'inference_reprocess', 'notification_free': True,
            'inference_generation': generation, 'arrival_event_id': arrival}


def _reprocess_adopt(ledger, project_id, message_ids, generation, arrival,
                     source_generation, reasons, summary_redo=None):
    """Single adoption path shared by the bulk pass and one-job repair.

    ``summary_redo`` (generation-only replays, see _summary_redo_targets)
    names the posts whose summaries are redone; the seed keeps it only while nothing but the generation moved."""
    ledger.semantic_seed_tx(project_id, message_ids,
                            _reprocess_seed_origin(generation, arrival),
                            _source_generation=source_generation,
                            _reprocess_reasons=reasons,
                            _summary_redo_targets=summary_redo)


def _reprocess_reasons(pl, generation, source_generation, row, *, had_job):
    """Reasons the current adoption re-seeds this target, in stable order."""
    if not had_job:
        return ['initial_adoption']
    found = set()
    if not is_current(pl):
        found.add('stale_public_version')
    if _reprocess_execution_stale(pl, generation):
        found.add('stale_execution_generation')
    if pl.get('source_generation') != source_generation:
        found.add('stale_source_generation')
    if not isinstance(pl.get('targets'), list) or row['message_id'] not in pl['targets']:
        found.add('target_missing')
    return [reason for reason in _REPROCESS_REASON_ORDER if reason in found]


def _reprocess_adoption_fences(ledger, sched, *, old_progress, epochs,
                               version, changes):
    """Writer fence shared by bulk and single-job reprocess adoption."""
    import semantic_intake_hold
    import semantic_intake_unstored
    return (sched.get('inference_reprocess') == old_progress
            and all(sched.get(field, 0) == epochs[field]
                    for field in ('source_epoch', 'analysis_epoch', 'job_state_epoch'))
            and semantic_intake_hold.hold_epoch(ledger.db) == epochs['intake_hold_epoch']
            and semantic_intake_unstored.unstored_epoch(ledger.db) == epochs['intake_unstored_epoch']
            and ledger.db.execute('PRAGMA data_version').fetchone()[0] == version
            and ledger.db.total_changes == changes)


def _reprocess_bookmark_sealed(ledger, old_progress, epochs, version, changes, cfg, scfg, generation):
    """Recheck a cached observation under the same writer fence without rewriting it."""
    import semantic_intake_hold
    import semantic_intake_unstored
    ledger.db.execute('BEGIN IMMEDIATE')
    with ledger.db:
        current, _ = _reservation_sched(ledger)
        return (current.get('inference_reprocess') == old_progress
                and all(current.get(field, 0) == epochs[field]
                        for field in ('source_epoch', 'analysis_epoch', 'job_state_epoch'))
                and semantic_intake_hold.hold_epoch(ledger.db) == epochs['intake_hold_epoch']
                and semantic_intake_unstored.unstored_epoch(ledger.db) == epochs['intake_unstored_epoch']
                and ledger.db.execute('PRAGMA data_version').fetchone()[0] == version
                and ledger.db.total_changes == changes
                and _reprocess_proof_generation(ledger, cfg, scfg) == generation
                and _reprocess_proof_time_valid(old_progress, time.time()))


def _summary_redo_due(row, recent_since):
    """Whether a summary of an earlier meaning generation is redone for this post.

    Only an active (not archived) patient's recent post is: recent is the
    semantic QC window (semantic_qc.QC_REALTIME_MAX_AGE_S, posted_at_ts at or
    after ``recent_since``). Any other post keeps its earlier summary until new
    input changes it; oversize or overlong stubs are held, never kept, so they
    are redone wherever they are (_reprocess_unbound_summary_generation)."""
    posted = row['posted_at_ts']
    return not row['patient_archived'] and posted is not None and posted >= recent_since


def _summary_redo_targets(db, row, old, pl, reasons, recent_since, redo):
    """Posts of this thread whose summaries a generation-only replay redoes, or None for all.

    A finished job re-bound only because the generation moved redoes the posts
    in ``redo`` and every post _summary_redo_due names in its thread (an active
    patient's posts inside the semantic QC window), listed once for the whole
    thread: a sibling met later finds the job already bound and is not
    adopted again. The other targets keep their audited earlier-generation
    pairs (the executor's choice; size stubs are always redone). New posts,
    changed input and every other reason redo the whole thread, as before. A
    waiting job counts as finished while it still carries such a list: any
    other seed since then would have dropped it."""
    if (old is None or not reasons
            or old['state'] != 'done' and not isinstance(pl.get('summary_redo_targets'), list)
            or not set(reasons) <= _limits.GENERATION_ONLY_REASONS):
        return None
    root = row['parent_id'] or row['message_id']
    recent = [] if row['patient_archived'] else [mid for (mid,) in db.execute(
        'SELECT message_id FROM messages WHERE project_id=? AND (message_id=? OR parent_id=?) '
        'AND posted_at_ts>=?', (row['project_id'], root, root, recent_since))]
    return sorted({*redo, *recent})


def _reprocess_row_plan(ledger, row, scfg, cfg, generation, sources, adopt, deadline, recent_since):
    """Evaluate one message and prepare its replay without owning caps or cursor state."""
    extra = {'deadline': deadline} if scfg['summary_mode'] == 'off' and scfg['loop_mode'] != 'off' else {}
    state = semantic_store.reprocess_target_state(
        ledger, row, scfg, cfg=cfg, keep_earlier_summary=not _summary_redo_due(row, recent_since), **extra)
    replay = None
    reasons = []
    if adopt and state in ('current', 'current_skipped', 'legacy_passed', 'legacy_skipped', 'pending', 'repair_required', 'held', 'failed'):
        root = row['parent_id'] or row['message_id']
        key = (row['project_id'], root)
        old = ledger.db.execute('SELECT substr(payload,1,?) AS payload,state,reason_code FROM fetch_jobs '
                                'WHERE kind=? AND project_id=? AND message_id=?',
                                (_REPROCESS_JOB_MAX_BYTES + 1, JOB_KIND, *key)).fetchone()
        if old is not None and _retired(old):
            # counted apart, like current_skipped: a human closed this job
            return (state if state in ('current', 'current_skipped') else 'retired'), None, []
        pl = semantic_store._reprocess_job_payload(ledger, old, *key) if old is not None else {}
        import semantic_intake_hold
        semantic_intake_hold.validate_indexes(ledger.db)
        if semantic_intake_hold.has_held_root(ledger.db, *key):
            return 'held', None, []
        if old is not None and pl is None:
            return 'held', None, []
        if state in ('current', 'current_skipped'):
            return state, None, []
        if key not in sources:
            sources[key] = ledger._semantic_source_generation(*key)
        reasons = _reprocess_reasons(pl, generation, sources[key], row,
                                     had_job=old is not None)
        # An automatic key change alone never grants a fresh attempt budget.
        # Keep the original marker for the drain's per-job checks. Source,
        # target, version and model changes still take the normal replay path.
        block = cfg.get("semantic", {})
        if (reasons == ["stale_execution_generation"] and isinstance(block, dict)
                and "mode" not in block and "judge" not in block):
            alternate = semantic_store.alternate_judge(scfg)
            if alternate and pl["execution_generation"] == runtime.execution_generation(alternate):
                return state, None, []
        if _reprocess_unbound_done(ledger, row, state, pl):
            reasons = [reason for reason in _REPROCESS_REASON_ORDER
                       if reason in set(reasons) | {'legacy_registry'}]
        if _reprocess_unbound_summary_generation(ledger, row, state, old, pl, scfg):
            reasons = [reason for reason in _REPROCESS_REASON_ORDER
                       if reason in set(reasons) | {'legacy_summary_generation'}]
        if reasons:
            arrival = _reprocess_arrival_event(
                ledger.db, row['project_id'], [row['message_id']],
                old['state'] if old is not None else None, pl)
            replay = (sources[key], arrival, reasons,
                      _summary_redo_targets(ledger.db, row, old, pl, reasons, recent_since, [row['message_id']]))
    return state, replay, reasons


def _priority_reprocess_rows(db, limit, generation, deadline=None, query=None):
    """Row- and time-bounded replay candidates in priority order.

    ``query`` selects them (default: active patients' stale jobs in context
    priority order; _stub_reprocess_sql: summaries that are no-claims stubs)."""
    import sql_deadline
    query = _priority_reprocess_sql if query is None else query
    if deadline is not None and time.monotonic() >= deadline:
        return [], 'deadline'
    if deadline is None:
        return query(db, limit, generation), None
    if db.in_transaction:
        # shortcut: a mid-transaction caller needs the shared connection's
        # uncommitted state, which cannot take our deadline handler (it may
        # carry a caller-owned one); skipping only loses prioritisation for
        # this pass — the bulk walk in reprocess_step is the backstop.
        return [], 'transaction_active'
    # The shared write connection may carry a caller-owned cancellation
    # handler (same contract as the cloud selection scan): only a separate
    # read-only connection owns our deadline handler.
    import os
    from contextlib import closing
    from pathlib import Path
    try:
        path = db.execute('PRAGMA database_list').fetchone()[2]
        if not path:
            return [], 'unavailable'
        before = os.stat(path)
        reader = sqlite3.connect(Path(path).absolute().as_uri() + '?mode=ro',
                                 uri=True, timeout=0)
    except (sqlite3.OperationalError, OSError):
        return [], 'unavailable'
    with closing(reader):
        try:
            after = os.stat(path)
        except OSError:
            return [], 'unavailable'
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            return [], 'source_changed'
        reader.row_factory = sqlite3.Row
        sql_deadline.stop_at(reader, deadline)
        try:
            return query(reader, limit, generation), None
        except sqlite3.OperationalError as error:
            # Only our own deadline interruption and the zero-timeout
            # reader's busy/locked are a skipped scan; anything else is a
            # real failure and must surface as before.
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if time.monotonic() >= deadline:
                return [], 'deadline'
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return [], 'busy'
            raise


def _plan_row(db, project_id, message_id):
    """The full row of one post a priority read selected by ID."""
    return db.execute(_limits.PLAN_ROW_SQL + 'WHERE m.project_id=? AND m.message_id=?',
                      (project_id, message_id)).fetchone()


def _runnable_scope_sql(project_ids, job='j'):
    """Apply the same project, permission and pause gates before each bounded read.

    Checking only after LIMIT lets the very same paused or inaccessible rows
    take every priority slot, even while a full backlog blocks the bulk walk.
    As in mcs_queries.paused, an unreadable latest control means paused.
    """
    from mcs_queries import SEMANTIC_CONTROL_KIND
    scope = "" if project_ids is None else f"AND {job}.project_id IN (SELECT value FROM json_each(?)) "
    args = [] if project_ids is None else [json.dumps(sorted(project_ids))]
    denied = ','.join('?' for _ in _limits.DENIED_REASONS)
    return (scope + f"AND COALESCE(p.fetch_reason,'') NOT IN ({denied}) "
            "AND COALESCE((SELECT ctl.content IS 'running' FROM artifacts ctl INDEXED BY idx_artifacts_lookup "
            f"WHERE ctl.kind=? AND ctl.project_id={job}.project_id ORDER BY ctl.artifact_id DESC LIMIT 1),1) ",
            (*args, *_limits.DENIED_REASONS, SEMANTIC_CONTROL_KIND))


def _priority_reprocess_sql(db, limit, generation, *, exclude=(), now=None, project_ids=None):
    """The bounded priority candidate query itself.

    It returns post IDs only (message_id, project_id, parent_id); bodies are
    read later, for the rows a pass actually plans. ``exclude`` names patients
    already at their daily cap, and each patient gives at most
    _limits.PRIORITY_ROWS_PER_PATIENT rows, so a capped patient cannot hold the
    slice on every pass. With ``now`` it reads only posts inside the semantic
    QC window (_summary_redo_due): an older post of an active patient keeps an
    earlier-generation summary, so evaluating it here would only refill the slice."""
    import patient_priority
    import semantic_qc
    recent_sql, recent_params = semantic_qc.qc_scope_sql(now) if now is not None else ('1', ())
    scope, params = _runnable_scope_sql(project_ids)
    return db.execute(
        'WITH candidate AS (SELECT m.message_id,m.project_id,m.parent_id,m.posted_at_ts FROM fetch_jobs j '
        'JOIN patients p ON p.project_id=j.project_id AND COALESCE(p.is_archived,0)=0 '
        # unary + drops the column affinity, so SQLite can match the thread
        # expression of idx_messages_thread_time instead of reading every post
        # of the patient for each job (about 3 s on the production ledger)
        'JOIN messages m ON m.project_id=j.project_id AND COALESCE(m.parent_id,m.message_id)=+j.message_id '
        "WHERE j.kind=? AND j.state IN ('pending','done','failed') " + _limits.NOT_RETIRED_SQL +
        "AND j.project_id NOT IN (SELECT value FROM json_each(?)) "
        f"AND {recent_sql} {scope}"
        "AND COALESCE(CASE WHEN json_valid(j.payload) THEN ("
        "(json_type(j.payload,'$.execution_contract')='integer' "
        "AND json_extract(j.payload,'$.execution_contract')=1 "
        "AND json_type(j.payload,'$.execution_generation')='text' "
        "AND length(json_extract(j.payload,'$.execution_generation'))=64 "
        "AND json_extract(j.payload,'$.execution_generation') GLOB ? "
        "AND json_extract(j.payload,'$.execution_generation')!=?) "
        "OR (json_type(j.payload,'$.execution_contract') IS NULL "
        "AND json_type(j.payload,'$.execution_generation') IS NULL "
        "AND (j.state IN ('done','failed') "
        "OR (j.state='pending' "
        "AND COALESCE(json_extract(j.payload,'$.inference_engine_version'),'')!=?)))"
        ") ELSE 0 END, 0) "
        "AND NOT COALESCE(CASE WHEN json_valid(j.payload) THEN "
        "json_extract(j.payload,'$.priority_review.contract')=1 "
        "AND json_extract(j.payload,'$.priority_review.execution_generation')=? "
        "AND json_extract(j.payload,'$.priority_review.job_state')=j.state "
        "ELSE 0 END, 0) "
        "AND (m.body_state IS NULL OR m.body_state='full') "
        "AND m.body_text IS NOT NULL AND m.body_text!=''), "
        'ranked AS (SELECT message_id,project_id,parent_id,posted_at_ts,'
        'ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY posted_at_ts DESC,message_id DESC) AS patient_rank '
        'FROM candidate) '
        'SELECT m.message_id,m.project_id,m.parent_id FROM ranked m WHERE m.patient_rank<=? '
        'ORDER BY ' + patient_priority.latest_activity_sql('m.project_id') + ' DESC,m.project_id ASC,'
        'm.posted_at_ts DESC,m.message_id DESC LIMIT ?',
        (JOB_KIND, json.dumps(list(exclude)), *recent_params, *params, _HASH64_GLOB, generation, CURRENT_VERSION,
         generation, _limits.PRIORITY_ROWS_PER_PATIENT, limit)).fetchall()


def _stub_reprocess_sql(db, limit, generation, *, exclude=(), project_ids=None):
    """Posts whose stored summary is a no-claims stub of an earlier summary meaning
    generation, with their thread job not yet adopted under ``generation``.

    These are the summaries a newer generation can actually fix (output or
    input too large for one request), so they are replayed before any other
    stale job. Once adopted, the job's payload names the current generation
    and the post leaves this shape. The summary condition is the partial
    index's own text, so only stub rows are read, never every summary.
    A post with any later summary is left to the bulk walk: its stub is not what
    readers see, and a kept summary is never adopted, so it would hold a slot
    on every pass. The later row's meta stays unread for the same reason.
    ``exclude`` names patients already at their daily cap."""
    scope, params = _runnable_scope_sql(project_ids)
    return db.execute(
        'SELECT DISTINCT ' + _limits.PLAN_ROW_COLUMNS + ' FROM artifacts a '
        'JOIN messages m ON m.project_id=a.project_id AND m.message_id=a.message_id '
        'JOIN fetch_jobs j ON j.kind=? AND j.project_id=m.project_id '
        'AND j.message_id=COALESCE(m.parent_id,m.message_id) '
        'JOIN patients p ON p.project_id=m.project_id '
        f'WHERE {ledger_schema.summary_stub_where("a.")} '
        "AND NOT EXISTS (SELECT 1 FROM artifacts later WHERE later.kind='semantic_summary' "
        "AND later.project_id=a.project_id AND later.message_id=a.message_id "
        "AND later.artifact_id>a.artifact_id) "
        "AND j.state IN ('pending','done','failed') " + _limits.NOT_RETIRED_SQL +
        f"AND m.project_id NOT IN (SELECT value FROM json_each(?)) {scope}"
        "AND COALESCE(CASE WHEN json_valid(j.payload) THEN "
        "json_extract(j.payload,'$.execution_generation') ELSE NULL END,'')!=? "
        # the same review marker as the active-patient slice: a job this
        # generation already evaluated as needing no replay is not re-read
        "AND NOT COALESCE(CASE WHEN json_valid(j.payload) THEN "
        "json_extract(j.payload,'$.priority_review.contract')=1 "
        "AND json_extract(j.payload,'$.priority_review.execution_generation')=? "
        "AND json_extract(j.payload,'$.priority_review.job_state')=j.state "
        "ELSE 0 END, 0) "
        "AND (m.body_state IS NULL OR m.body_state='full') "
        "AND m.body_text IS NOT NULL AND m.body_text!='' "
        'ORDER BY m.message_id DESC LIMIT ?',
        (JOB_KIND, json.dumps(list(exclude)), *params, generation, generation, limit)).fetchall()


def _mark_priority_reviewed(ledger, key, generation):
    """Mark a terminal job the priority scan evaluated as needing no replay.

    The mark is only an optimisation hint for this exact interpretation and
    terminal job state. Pending jobs are never rewritten; the bulk keyset
    remains the correctness backstop whenever input or evidence changes.
    """
    pid, root = key
    row = ledger.db.execute(
        "SELECT job_id,payload,state FROM fetch_jobs WHERE kind=? "
        "AND project_id=? AND message_id=?", (JOB_KIND, pid, root)).fetchone()
    if row is None or row['state'] not in ('done', 'failed'):
        return False
    pl = mcs_util.loads_dict(row['payload'])
    if pl is None:
        return False
    pl['priority_review'] = {
        'contract': 1,
        'execution_generation': generation,
        'job_state': row['state'],
    }
    raw = json.dumps(pl, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if len(raw.encode('utf-8')) > _REPROCESS_JOB_MAX_BYTES:
        return False
    return ledger.db.execute(
        "UPDATE fetch_jobs SET payload=? WHERE job_id=?", (raw, row['job_id'])).rowcount == 1


def _reprocess_backlog(db, now, project_ids=None):
    """Due reprocess-only jobs the drain can select, counted up to the threshold.

    A legacy job that is not a notifiable arrival is never selected, so it is
    not counted: this pass re-seeds it, and counting it would stop the bulk scan."""
    from semantic_due_selection import _REPROCESS_LAST_SQL, selectable_version_sql
    scope, params = _runnable_scope_sql(project_ids, 'fetch_jobs')
    return db.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM fetch_jobs LEFT JOIN patients p ON p.project_id=fetch_jobs.project_id "
        "WHERE kind=? AND state='pending' "
        f"AND next_try<=? AND ({_REPROCESS_LAST_SQL})=1 AND {selectable_version_sql()} {scope}"
        "LIMIT ?)", (JOB_KIND, now, *params, _limits.REPROCESS_BACKLOG_MAX)).fetchone()[0]


def _reprocess_next_day(now):
    """JST midnight after ``now``, the deterministic cap reset boundary."""
    return semantic_store._jst_day_start(now) + 86400


def _resume_positions(value):
    """Per-patient resume positions as stored: {str(patient ID): first deferred post ID}."""
    return isinstance(value, dict) and all(
        isinstance(key, str) and key.isdigit() and type(mid) is int and mid > 0
        for key, mid in value.items())


def _reprocess_cap_state(progress, now, backlog=None):
    """Mutable per-JST-day adoption counts stored in scheduler progress.

    ``backlog`` (due reprocess-only jobs, from _reprocess_backlog) at or above
    _limits.REPROCESS_BACKLOG_MAX is kept as cap_backlog and stops the bulk walk's
    adoption until the drain brings it below (the priority slice still adopts);
    it is read again on every pass, never waited out.
    A new day resets only the counters. A patient over its daily cap is left
    out of the rest of the seed walk, and only its first deferred post is kept
    (cap_resume, one entry per patient). When the walk reaches its end it goes
    back over those patients alone from their own positions (cap_resume_filter),
    so no deferred post is skipped in this round and nobody else is walked twice."""
    day = datetime.fromtimestamp(now, JST).date().isoformat()
    patients = progress.get("cap_patients")
    valid_patients = isinstance(patients, dict) and all(
        type(key) in (int, str) and str(key).isdigit() and type(value) is int and value >= 0
        for key, value in patients.items())
    # cap_deferred_ids is the list an earlier version kept, one ID per deferred post
    deferred = progress.get("cap_deferred_ids", [])
    valid_deferred = isinstance(deferred, list) and all(type(mid) is int and mid > 0 for mid in deferred)
    resume, resume_filter = progress.get("cap_resume", {}), progress.get("cap_resume_filter")
    valid_resume = _resume_positions(resume) and (resume_filter is None or _resume_positions(resume_filter))
    valid_total = type(progress.get("cap_total")) is int and progress.get("cap_total", -1) >= 0
    wait = progress.get("cap_wait_until")
    valid_wait = wait is None or type(wait) in (int, float) and math.isfinite(wait) and 0 <= wait < 1e12
    if not valid_patients or not valid_deferred or not valid_resume or not valid_total or not valid_wait:
        progress.update(cap_day=day, cap_total=0, cap_patients={}, cap_wait_until=None, cap_resume={})
        progress.pop("cap_resume_filter", None)
        deferred = []
    elif progress.get("cap_day") != day:
        progress.update(cap_day=day, cap_total=0, cap_patients={}, cap_wait_until=None)
    else:
        progress["cap_patients"] = {int(key): value for key, value in patients.items()}
    progress.setdefault("cap_resume", {})
    progress.pop("cap_deferred_ids", None)
    if deferred and progress['phase'] == 'seed':
        # once, for a list an earlier version left: resume from its first post
        restart = min(progress['cursor'], min(deferred) - 1)
        progress.update(cursor=restart, seed_cursor=min(progress['seed_cursor'], restart))
    if type(backlog) is int and backlog >= _limits.REPROCESS_BACKLOG_MAX:
        progress["cap_backlog"] = backlog
    else:
        progress.pop("cap_backlog", None)
    return progress


def _record_idle(ledger, report):
    """Count a stalled pass, or clear the count once a pass moves again.

    The record lives beside the pass progress, never inside it, so the
    progress fences stay exact. A record that cannot be written is skipped:
    it is diagnostic and never changes the pass result."""
    stalled = report.get('processed', 0) == 0 and report.get('status') not in _limits.IDLE_EXPECTED
    try:
        if not stalled and _limits.IDLE_KEY not in _sched_state(ledger):
            return
        with _sched_update(ledger) as sched:
            if not stalled:
                sched.pop(_limits.IDLE_KEY, None)
                return
            now = time.time()
            prior = sched.get(_limits.IDLE_KEY)
            valid = (isinstance(prior, dict) and type(prior.get('passes')) is int
                     and 0 < prior['passes'] < 2**31
                     and type(prior.get('since')) in (int, float) and math.isfinite(prior['since']))
            status = report.get('status')
            sched[_limits.IDLE_KEY] = {'passes': prior['passes'] + 1 if valid else 1,
                               'since': prior['since'] if valid else now,
                               'status': status if isinstance(status, str) else 'unknown',
                               'observed_at': now}
    except (sqlite3.Error, ValueError):
        return


@semantic_transport.with_local_model_scope
def reprocess_step(ledger, cfg, *, limit=32, deadline=None):
    """Advance a finite keyset pass; input races never erase its accepted cursor.

    A pass entered with time left that moves nothing while work may remain is
    counted for health; one entered after its deadline is not."""
    live = deadline is None or time.monotonic() < deadline
    report = _reprocess_pass(ledger, cfg, limit=limit, deadline=deadline, live=live)
    if live:
        _record_idle(ledger, report)
    return report


def _count_map(value, keys=None):
    """Non-negative int64 counters by name, limited to ``keys`` when given."""
    return isinstance(value, dict) and all(
        (isinstance(key, str) if keys is None else key in keys)
        and type(count) is int and 0 <= count < 2**63 for key, count in value.items())


def _reprocess_pass(ledger, cfg, *, limit, deadline, live):
    """One bounded step of the current round: resume a bookmark, prove patients or walk messages."""
    run, report = _open_pass(ledger, cfg, limit)
    if run is None:
        return report
    progress = _load_progress(run)
    if progress is None:
        return {'status': 'invalid_progress', 'complete': False}
    changed = any(progress.get(field, 0) != value for field, value in run.epochs.items())
    proof_changed = progress.get('proof_generation') != run.proof_generation
    proof_expired = not _reprocess_proof_time_valid(progress, run.now)
    _apply_source_changes(run, progress, changed)
    # Finished/waiting rounds are bookmarks, not an instruction to seed the
    # corpus again. Only a real source, adopted proof or job-state change wakes
    # a new bounded round. Operational settings grant no fresh attempt budget.
    if progress['phase'] in ('waiting', 'complete'):
        report = _resume_bookmark(run, progress, changed, proof_changed or proof_expired)
        if report is not None:
            return report
    if progress['phase'] in ('verify', 'verify_patients') and progress.get('proof_generation') != run.proof_generation:
        # Finish the bounded round, but never accept mixed-generation proofs.
        progress.update(dirty=True, complete=False)
    if progress['phase'] == 'verify_patients':
        if proof_expired:
            # Configuration/time changes invalidate accepted patient proofs, not
            # source enumeration or same-input retry rights.
            progress.update(patient_cursor=0, patient_counts={},
                            proof_contract=_REPROCESS_PROOF_CONTRACT, proof_started_at=run.now,
                            proof_checked_at=run.now, proof_valid_until=None, complete=False)
        return _verify_patients(run, progress, limit, deadline)
    return _walk_messages(run, progress, limit, deadline, live)


def _open_pass(ledger, cfg, limit):
    """The inputs one pass is fenced on, or the report that ends it before its progress is read."""
    if type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError('inference_reprocess_limit')
    if ledger.db.in_transaction:
        raise ValueError('inference_reprocess_transaction_active')
    # A pass entered with time left (live) always moves the bulk cursor by at
    # least one row; one entered after its deadline changes nothing, as before.
    cfg = copy.deepcopy(cfg)
    scfg, errors = runtime_config(cfg)
    if errors or scfg['mode'] == 'off':
        return None, {'status': 'off', 'complete': False}
    generation = runtime.execution_generation(scfg)
    scope_generation = mcs_util.payload_hash(scfg['project_ids'])
    proof_generation = _reprocess_proof_generation(ledger, cfg, scfg)
    now = time.time()
    version = ledger.db.execute('PRAGMA data_version').fetchone()[0]
    changes = ledger.db.total_changes
    original = _sched_state(ledger)
    fields = ('source_epoch', 'analysis_epoch', 'job_state_epoch')
    epochs = {field: original.get(field, 0) for field in fields}
    import semantic_intake_hold
    import semantic_intake_unstored
    try:
        epochs['intake_hold_epoch'] = semantic_intake_hold.hold_epoch(ledger.db)
        epochs['intake_unstored_epoch'] = semantic_intake_unstored.unstored_epoch(ledger.db)
    except sqlite3.Error:
        return None, {'status': 'intake_hold_unverified', 'complete': False}
    if any(original.get(field + '_invalid') or type(value) is not int
           or not 0 <= value < 2**63 for field, value in epochs.items()):
        return None, {'status': 'invalid_source_epoch', 'complete': False}
    return SimpleNamespace(
        ledger=ledger, cfg=cfg, scfg=scfg, generation=generation, scope_generation=scope_generation,
        proof_generation=proof_generation, now=now, version=version, changes=changes,
        old_progress=original.get('inference_reprocess'), fields=fields, epochs=epochs), None


def _load_progress(run):
    """A private copy of the saved round, or a new one. None when the saved shape is unusable."""
    progress = run.old_progress
    live_upper = run.ledger.db.execute('SELECT COALESCE(MAX(message_id),0) FROM messages').fetchone()[0]
    if (not isinstance(progress, dict) or not is_current(progress)
            or progress.get('execution_generation') != run.generation
            or progress.get('scope_generation') != run.scope_generation):
        progress = {VERSION_KEY: CURRENT_VERSION, 'execution_generation': run.generation,
                    'scope_generation': run.scope_generation, **run.epochs,
                    'upper': live_upper,
                    'cursor': 0, 'seed_cursor': 0, 'phase': 'seed', 'counts': {}}
    counters = {'current', 'current_skipped', 'legacy_passed', 'legacy_skipped', 'pending',
                'repair_required', 'held', 'failed', 'permission',
                'scope', 'paused', 'deleted', 'body_unavailable', 'empty_body', 'cap_deferred',
                'retired', 'legacy_kept'}
    if (progress.get('phase') not in ('seed', 'verify', 'verify_patients', 'waiting', 'complete')
            or any(type(progress.get(key)) is not int or not 0 <= progress[key] < 2**63
                   for key in ('cursor', 'upper'))
            or progress['cursor'] > progress['upper']
            or not _count_map(progress.get('counts'), counters)):
        return None
    progress = copy.deepcopy(progress)
    progress.setdefault('seed_cursor', progress['cursor'] if progress['phase'] == 'seed' else progress['upper'])
    if type(progress['seed_cursor']) is not int or not 0 <= progress['seed_cursor'] < 2**63:
        return None
    progress.update(future_upper=live_upper, tail_pending=live_upper > progress['seed_cursor'])
    return progress


def _apply_source_changes(run, progress, changed):
    """Carry the live epochs into the round, and reopen what a past version or change left open."""
    progress.update(run.epochs)
    if changed:
        progress.update(dirty=True, complete=False)
    # Older versions could seal a verification that skipped a capped patient
    # without saving the post to revisit. Rebuild those positions once through
    # the normal bounded verification, retaining the day's adoption counts.
    coverage = progress.get('coverage')
    observed = coverage.get('counts') if isinstance(coverage, dict) else None
    if (progress['phase'] in ('verify_patients', 'waiting', 'complete')
            and isinstance(observed, dict) and observed.get('cap_deferred')):
        progress.update(phase='verify', cursor=0, counts={}, complete=False,
                        verify_epochs=dict(run.epochs), proof_generation=run.proof_generation)


def reprocess_reuse_summary(counts: dict | None) -> dict:
    """Separate reused passed-result counts from items requiring re-evaluation (#899)."""
    counts = counts if isinstance(counts, dict) else {}
    reused_states = ('current', 'current_skipped', 'legacy_passed', 'legacy_skipped', 'legacy_kept')
    reeval_states = ('pending', 'repair_required', 'failed')
    return {
        'reused_count': sum(counts.get(key, 0) for key in reused_states if type(counts.get(key, 0)) is int),
        'reeval_required_count': sum(counts.get(key, 0) for key in reeval_states if type(counts.get(key, 0)) is int),
    }


def _with_reuse_counts(report: dict, progress: dict | None = None) -> dict:
    """Attach separated reused_count and reeval_required_count to a reprocess report."""
    source = progress if isinstance(progress, dict) else report
    counts = source.get('counts')
    if not counts and isinstance(source.get('coverage'), dict):
        counts = source['coverage'].get('counts')
    return {**report, **reprocess_reuse_summary(counts)}


def _resume_bookmark(run, progress, changed, proof_stale):
    """Answer from a finished or waiting round; None after starting a new round in ``progress``."""
    patient_counts = progress.get('patient_counts')
    proof_contract = progress.get('proof_contract')
    if (not _count_map(patient_counts)
            or proof_contract is not None and (type(proof_contract) is not int
                or proof_contract != _REPROCESS_PROOF_CONTRACT)):
        return {'status': 'invalid_progress', 'complete': False}
    if not changed and not progress['tail_pending'] and not proof_stale \
            and progress.get('proof_contract') == _REPROCESS_PROOF_CONTRACT \
            and ((progress['phase'] == 'waiting' and progress.get('complete') is False
                  and progress.get('proof_status') in ('incomplete', 'rollup_freshness_unverified'))
                 or (progress['phase'] == 'complete' and progress.get('complete') is True
                     and progress.get('proof_status') == 'current' and patient_counts.get('current', 0) > 0
                     and progress.get('proof_valid_until') is not None)):
        if not _reprocess_bookmark_sealed(run.ledger, run.old_progress, run.epochs, run.version, run.changes,
                                          run.cfg, run.scfg, run.proof_generation):
            return {'status': 'source_changed', 'complete': False, 'processed': 0}
        return _with_reuse_counts({'status': progress['phase'], 'processed': 0, **progress}, progress)
    if not changed and not progress['tail_pending'] and progress.get('proof_contract') != _REPROCESS_PROOF_CONTRACT:
        return _downgrade_unproven(run, progress)
    upper = run.ledger.db.execute('SELECT COALESCE(MAX(message_id),0) FROM messages').fetchone()[0]
    tail = upper > progress['seed_cursor']
    progress.update(phase='seed' if tail else 'verify',
                    cursor=progress['seed_cursor'] if tail else 0, upper=upper,
                    counts={}, dirty=False, verify_epochs=dict(run.epochs), complete=False,
                    proof_generation=run.proof_generation)
    return None


def _downgrade_unproven(run, progress):
    """A bookmark sealed without the current proof contract waits; its observations count as unverified."""
    counts = progress.get('patient_counts')
    if counts is not None and not _count_map(counts):
        return {'status': 'invalid_progress', 'complete': False}
    if isinstance(counts, dict) and counts.get('current', 0):
        current, unverified = counts['current'], counts.get('rollup_unverified', 0)
        if current + unverified >= 2**63:
            return {'status': 'invalid_progress', 'complete': False}
        counts = dict(counts)
        counts['rollup_unverified'] = current + unverified
        counts.pop('current')
        progress['patient_counts'] = counts
    reasons = progress.get('waiting_reasons')
    if reasons is not None and not isinstance(reasons, dict):
        return {'status': 'invalid_progress', 'complete': False}
    if isinstance(counts, dict) and counts.get('rollup_unverified', 0):
        reasons = dict(reasons or {})
        patients = reasons.get('patients')
        if patients is not None and not _count_map(patients):
            return {'status': 'invalid_progress', 'complete': False}
        patients = dict(patients or {})
        patients['rollup_unverified'] = counts['rollup_unverified']
        reasons['patients'] = patients
        progress['waiting_reasons'] = reasons
    stages = progress.get('remaining_stages')
    stages = list(stages) if isinstance(stages, list) else []
    if 'rollup_freshness_witness' not in stages:
        stages.append('rollup_freshness_witness')
    progress.update(phase='waiting', complete=False,
                    proof_status='rollup_freshness_unverified',
                    proof_reason='患者集約の現行性を確認できません',
                    remaining_stages=stages)
    # Keep old observations as unverified; the next call evaluates
    # this same corpus without resetting a job's attempt generation.
    progress['proof_contract'] = _REPROCESS_PROOF_CONTRACT
    progress['proof_generation'] = None
    if progress != run.old_progress:
        import semantic_intake_hold
        import semantic_intake_unstored
        ledger, epochs = run.ledger, run.epochs
        with _sched_update(ledger) as sched:
            if (sched.get('inference_reprocess') != run.old_progress
                    or any(sched.get(field, 0) != epochs[field] for field in run.fields)
                    or semantic_intake_hold.hold_epoch(ledger.db) != epochs['intake_hold_epoch']
                    or semantic_intake_unstored.unstored_epoch(ledger.db) != epochs['intake_unstored_epoch']
                    or ledger.db.execute('PRAGMA data_version').fetchone()[0] != run.version
                    or ledger.db.total_changes != run.changes):
                return {'status': 'source_changed', 'complete': False, 'processed': 0}
            sched['inference_reprocess'] = progress
    return {'status': progress['phase'], 'processed': 0, **progress}


def _verify_patients(run, progress, limit, deadline):
    """Prove one batch of patients read-only, then adopt the cursor if nothing moved meanwhile."""
    ledger, epochs = run.ledger, run.epochs
    states = {'current', 'pending', 'held', 'paused', 'failed', 'incomplete', 'excluded',
              'terminal_gap', 'repair_pending', 'rollup_unverified'}
    if (any(type(progress.get(key)) is not int or progress[key] < 0
            for key in ('patient_cursor', 'patient_upper'))
            or not isinstance(progress.get('patient_counts'), dict)
            or any(key not in states or type(value) is not int or value < 0
                   for key, value in progress['patient_counts'].items())):
        return {'status': 'invalid_progress', 'complete': False}
    rows = ledger.db.execute('SELECT project_id,fetch_reason FROM patients '
                             'WHERE project_id>? AND project_id<=? ORDER BY project_id LIMIT ?',
                             (progress['patient_cursor'], progress['patient_upper'], limit)).fetchall()
    counts = dict(progress['patient_counts'])
    processed = _prove_patients(run, progress, rows, counts, deadline)
    import semantic_intake_hold
    import semantic_intake_unstored
    with _sched_update(ledger) as sched:
        # Patient proofs are read-only. No local or external writer may
        # change their inputs before this batch's cursor is adopted.
        if (sched.get('inference_reprocess') != run.old_progress
                or any(sched.get(field, 0) != epochs[field] for field in run.fields)
                or ledger.db.execute('PRAGMA data_version').fetchone()[0] != run.version
                or ledger.db.total_changes != run.changes
                or _reprocess_proof_generation(ledger, run.cfg, run.scfg) != run.proof_generation):
            return {'status': 'source_changed', 'complete': False, 'processed': 0}
        actual = {field: sched.get(field, 0) for field in run.fields}
        actual['intake_hold_epoch'] = semantic_intake_hold.hold_epoch(ledger.db)
        actual['intake_unstored_epoch'] = semantic_intake_unstored.unstored_epoch(ledger.db)
        if any(sched.get(field + '_invalid') or type(value) is not int or not 0 <= value < 2**63
               for field, value in actual.items()):
            return {'status': 'invalid_source_epoch', 'complete': False, 'processed': 0}
        progress['dirty'] = progress.get('dirty', False) or actual != epochs
        progress.update(actual)
        progress['patient_counts'] = counts
        if processed == len(rows) and (len(rows) < limit or progress['patient_cursor'] >= progress['patient_upper']):
            _close_round(run, progress, counts, actual)
        sched['inference_reprocess'] = progress
    return {'status': progress['phase'], 'processed': processed, **progress}


def _prove_patients(run, progress, rows, counts, deadline):
    """Count each patient's proof state and advance the patient cursor. Returns how many were read."""
    processed = 0
    for row in rows:
        if deadline is not None and time.monotonic() >= deadline:
            break
        witness = {}
        state = _reprocess_patient_state(run.ledger, row, run.cfg, run.scfg, witness)
        if state == 'current':
            until = witness.get('valid_until')
            checked = witness.get('checked_at')
            if (type(until) not in (int, float) or not math.isfinite(until) or not run.now < until < 1e12
                    or type(checked) not in (int, float) or not math.isfinite(checked)
                    or not run.now <= checked < until):
                state = 'rollup_unverified'
            else:
                prior = progress.get('proof_valid_until')
                progress['proof_valid_until'] = until if prior is None else min(prior, until)
                progress['proof_checked_at'] = max(progress.get('proof_checked_at', run.now), checked)
        counts[state] = counts.get(state, 0) + 1
        progress['patient_cursor'] = row['project_id']
        processed += 1
    return processed


def _close_round(run, progress, counts, actual):
    """Judge the finished round: complete, waiting on named reasons, or start again for what arrived."""
    messages = progress.get('coverage', {}).get('counts', {})
    blocked_messages = {key: value for key, value in messages.items()
        if value and key in ('pending', 'repair_required', 'held', 'failed', 'paused',
                             'body_unavailable', 'empty_body', 'legacy_passed', 'legacy_skipped')}
    blocked_patients = {key: value for key, value in counts.items() if value and key not in ('current', 'excluded')}
    upper = run.ledger.db.execute('SELECT COALESCE(MAX(message_id),0) FROM messages').fetchone()[0]
    tail = upper > progress['seed_cursor']
    progress.update(future_upper=upper, tail_pending=tail)
    dirty = progress.get('dirty', False) or progress.get('verify_epochs', actual) != actual
    proof_time_valid = _reprocess_proof_time_valid(progress, time.time())
    progress['complete'] = bool((counts.get('current', 0) + counts.get('current_skipped', 0))
        and not blocked_messages and not blocked_patients
        and not tail and not dirty and not actual['intake_unstored_epoch'] and proof_time_valid
        and progress.get('proof_valid_until') is not None
        and progress.get('proof_generation') == run.proof_generation)
    progress['waiting_reasons'] = {'messages': blocked_messages, 'patients': blocked_patients}
    if actual['intake_unstored_epoch']:
        progress['waiting_reasons']['intake_unstored'] = 'present'
    progress['remaining_stages'] = (['source_or_patient_proof']
        if blocked_messages or blocked_patients or tail or dirty else [])
    unverified = bool(counts.get('rollup_unverified') or not counts or not proof_time_valid)
    progress['proof_status'] = ('current' if progress['complete'] else
        'rollup_freshness_unverified' if unverified else 'incomplete')
    if unverified:
        progress['proof_reason'] = '患者集約の現行性を確認できません'
        progress['remaining_stages'].append('rollup_freshness_witness')
    else:
        progress.pop('proof_reason', None)
    progress['verified_at'] = time.time()
    if tail or dirty:
        progress.update(phase='seed' if tail else 'verify',
            cursor=progress['seed_cursor'] if tail else 0, upper=upper,
            counts={}, dirty=False, verify_epochs=dict(actual),
            proof_generation=run.proof_generation)
    else:
        progress['phase'] = 'complete' if progress['complete'] else 'waiting'


def _walk_messages(run, progress, limit, deadline, live):
    """Seed or verify the next posts, under the daily and per-patient adoption caps."""
    ledger, scfg = run.ledger, run.scfg
    now = run.now
    adopt = primary_verdicts_consumed(scfg)
    cap_state = _reprocess_cap_state(
        progress, now, _reprocess_backlog(ledger.db, now, scfg['project_ids']) if adopt else None)
    backlog_full = 'cap_backlog' in cap_state
    wait_until = cap_state.get('cap_wait_until')
    window_wait = type(wait_until) in (int, float) and now < wait_until
    # A full drain backlog stops only the bulk walk (seed and verify alike: every
    # outdated post it met would only wait, and it resumes at the same cursor).
    # The priority slice below keeps adopting active patients' recent posts and
    # stubs under the same daily and per-patient caps, so a backlog of archived
    # patients' replays cannot hold back the posts people are reading now.
    if window_wait:
        progress['remaining_stages'] = ['reprocess_cap_window']
        with _sched_update(ledger) as sched:
            if not _reprocess_adoption_fences(ledger, sched, old_progress=run.old_progress,
                                              epochs=run.epochs, version=run.version, changes=run.changes):
                return {'status': 'source_changed', 'complete': False, 'processed': 0}
            sched['inference_reprocess'] = progress
        return {'status': 'cap_waiting', 'processed': 0, **progress}
    if type(wait_until) in (int, float) and now >= wait_until:
        cap_state['cap_wait_until'] = None

    priority = _plan_priority(run, cap_state, adopt, limit, deadline)
    bulk_limit = 0 if backlog_full else limit - (limit // 2 if priority.planned else 0)
    resume_filter = cap_state.get('cap_resume_filter')
    rows = [] if backlog_full else ledger.db.execute(
        _limits.PLAN_ROW_SQL + 'WHERE m.message_id>? AND m.message_id<=? '
        # a resume walk reads only the deferred patients, each from its own post
        + ('AND EXISTS (SELECT 1 FROM json_each(?) r WHERE r.key=CAST(m.project_id AS TEXT) '
           'AND m.message_id>=r.value) ' if resume_filter is not None else '')
        + 'ORDER BY m.message_id LIMIT ?',
        (progress['cursor'], progress['upper'],
         *([json.dumps(resume_filter)] if resume_filter is not None else []), bulk_limit)).fetchall()
    planned, cap_stopped = _plan_walk(run, progress['phase'], rows, cap_state, priority.states,
                                      adopt, deadline, live)
    with _sched_update(ledger) as sched:
        if not _reprocess_adoption_fences(ledger, sched, old_progress=run.old_progress,
                                          epochs=run.epochs, version=run.version, changes=run.changes):
            return {'status': 'source_changed', 'complete': False, 'processed': 0}
        priority_reviewed = 0
        for key in priority.review_keys:
            priority_reviewed += int(_mark_priority_reviewed(ledger, key, run.generation))
        _record_adoptions(run, progress, cap_state, priority.planned, planned)
        if (not backlog_full and not cap_stopped and len(planned) == len(rows)
                and (len(rows) < bulk_limit or progress['cursor'] >= progress['upper'])):
            _finish_walk(run, progress, cap_state)
        progress['complete'] = False
        progress['tail_pending'] = progress['future_upper'] > progress['seed_cursor']
        progress['priority_scan'] = _priority_scan(priority, priority_reviewed)
        progress['remaining_stages'] = (['reprocess_backlog'] if backlog_full
                                        else ['reprocess_cap_window'] if cap_state.get('cap_wait_until')
                                        else ['patient_context', 'rollup', 'karte'])
        sched['inference_reprocess'] = progress
    processed_keys = {(row['project_id'], row['message_id']) for row, _state, _replay in planned}
    processed_keys.update((row['project_id'], row['message_id']) for row, _replay in priority.planned)
    report = _with_reuse_counts(
        {'status': 'cap_waiting' if backlog_full or cap_state.get('cap_wait_until') else progress['phase'],
         'processed': len(processed_keys), **progress},
        progress)
    if priority.planned:
        report['priority_processed'] = len(priority.planned)
    return report


def _plan_priority(run, cap_state, adopt, limit, deadline):
    """Choose the replays that go ahead of the bulk walk, without writing anything.

    Active patients' newest stale semantic jobs are evaluated before the
    bulk keyset, but the priority slice may use at most half of this pass's
    frame. Adoption removes them from this candidate shape, so no persistent
    priority queue is needed; the bulk walk remains the completeness
    backstop for archived patients and anything this bounded slice did not reach.
    Summaries a newer summary meaning generation can fix (no-claims stubs)
    take this slice first, then active patients' newest jobs."""
    ledger, cfg, scfg, generation, now = run.ledger, run.cfg, run.scfg, run.generation, run.now
    priority_limit = limit // 2
    priority_deadline = deadline
    if deadline is not None:
        started = time.monotonic()
        priority_deadline = started + max(0.0, deadline - started) * (1 - _limits.REPROCESS_BULK_RESERVE)
    # A summary of an earlier meaning generation is redone only for an active
    # patient's post inside the semantic QC window, or when it is a stub.
    import semantic_qc
    recent_since = now - semantic_qc.QC_REALTIME_MAX_AGE_S
    patient_limit = scfg.get('reprocess_patient_daily_limit', 0)
    # patients already at their daily cap are not read by either priority query
    capped = sorted(pid for pid, count in cap_state['cap_patients'].items()
                    if patient_limit and count >= patient_limit)
    stub_rows, stub_scan_skip = (_priority_reprocess_rows(
        ledger.db, min(priority_limit, 32), generation, priority_deadline,
        query=lambda db, size, gen: _stub_reprocess_sql(
            db, size, gen, exclude=capped, project_ids=scfg['project_ids']))
        if adopt and priority_limit else ([], None))
    # Active patients keep their whole read slice: a stub row this pass cannot
    # plan (patient cap, hold) must not take their place on every pass; the
    # planned replays of both together stay within the priority half.
    priority_rows, priority_scan_skip = (_priority_reprocess_rows(
        ledger.db, min(priority_limit, 32), generation, priority_deadline,
        query=lambda db, size, gen: _priority_reprocess_sql(
            db, size, gen, exclude=capped, now=now, project_ids=scfg['project_ids']))
        if adopt and priority_limit else ([], None))
    priority_rows = [*stub_rows, *priority_rows]
    planned, sources, seen, review_keys = [], {}, set(), []
    states = {}
    for row in priority_rows:
        if priority_deadline is not None and time.monotonic() >= priority_deadline:
            break
        if len(planned) >= priority_limit:
            break
        key = (row['project_id'], row['parent_id'] or row['message_id'])
        if key in seen:
            continue
        seen.add(key)
        if 'body_text' not in row.keys():
            # the active-patient query returns IDs; read this post's body now
            row = _plan_row(ledger.db, row['project_id'], row['message_id'])
            if row is None:
                continue
        _state, replay, reasons = _reprocess_row_plan(
            ledger, row, scfg, cfg, generation, sources, adopt, priority_deadline,
            recent_since)
        # A deadline may itself yield 'held' with reasons from an older job.
        # Leave that candidate untouched until it can be evaluated in full.
        if priority_deadline is not None and time.monotonic() >= priority_deadline:
            priority_scan_skip = 'deadline'
            break
        if not reasons:
            # repair_required/failed rows are unresolved evidence, not scan noise.
            # A kept summary selected by another member of the thread also
            # needs no replay. Superseded stubs are excluded by the query.
            if _state in ('current', 'current_skipped', 'legacy_passed',
                          'legacy_skipped', 'legacy_kept'):
                review_keys.append(
                    (row['project_id'], row['parent_id'] or row['message_id']))
            continue
        daily_limit = scfg.get('reprocess_daily_job_limit', 0)
        patient_count = cap_state['cap_patients'].get(row['project_id'], 0)
        if daily_limit and cap_state['cap_total'] >= daily_limit:
            cap_state['cap_wait_until'] = _reprocess_next_day(now)
            break
        if patient_limit and patient_count >= patient_limit:
            continue
        planned.append((row, replay))
        states[row["message_id"]] = _state
        cap_state['cap_total'] += 1
        cap_state['cap_patients'][row['project_id']] = patient_count + 1
    return SimpleNamespace(planned=planned, states=states, review_keys=review_keys, candidates=len(priority_rows),
                           skip=priority_scan_skip, stub_candidates=len(stub_rows), stub_skip=stub_scan_skip)


def _plan_walk(run, phase, rows, cap_state, priority_states, adopt, deadline, live):
    """Classify the walk's posts in order. Returns (planned, stopped at the daily cap)."""
    ledger, scfg = run.ledger, run.scfg
    import semantic_qc
    recent_since = run.now - semantic_qc.QC_REALTIME_MAX_AGE_S
    patient_limit = scfg.get('reprocess_patient_daily_limit', 0)
    planned, sources = [], {}
    # Without a reader of the job results the pass still observes coverage
    # but queues nothing; enabling one changes the proof generation and the
    # next round seeds what it then finds outdated.
    for row in rows:
        row_deadline = deadline
        if deadline is not None and time.monotonic() >= deadline:
            if planned or not live:
                break
            row_deadline = time.monotonic() + _limits.REPROCESS_FLOOR_ROW_S
        # Priority may just have spent the patient's last slot on this very
        # post. Advance the cursor with that observation, never defer it again.
        if row['message_id'] in priority_states:
            planned.append((row, priority_states[row['message_id']], None))
            continue
        if (phase == 'seed' and patient_limit
                and cap_state['cap_patients'].get(row['project_id'], 0) >= patient_limit):
            planned.append((row, 'cap_deferred', None))
            continue
        state, replay, reasons = _reprocess_row_plan(
            ledger, row, scfg, run.cfg, run.generation, sources, adopt, row_deadline, recent_since)
        if reasons:
            daily_limit = scfg.get('reprocess_daily_job_limit', 0)
            patient_count = cap_state['cap_patients'].get(row['project_id'], 0)
            if daily_limit and cap_state['cap_total'] >= daily_limit:
                cap_state['cap_wait_until'] = _reprocess_next_day(run.now)
                return planned, True
            if patient_limit and patient_count >= patient_limit:
                planned.append((row, 'cap_deferred', None))
                continue
            cap_state['cap_total'] += 1
            cap_state['cap_patients'][row['project_id']] = patient_count + 1
        planned.append((row, state, replay))
    return planned, False


def _record_adoptions(run, progress, cap_state, priority_planned, planned):
    """Queue the chosen replays and move the walk cursor. The caller holds the fenced scheduler write."""
    ledger, generation = run.ledger, run.generation
    for row, replay in priority_planned:
        _reprocess_adopt(ledger, row['project_id'], [row['message_id']],
                         generation, replay[1], replay[0], replay[2], replay[3])
    for row, state, replay in planned:
        if state == 'cap_deferred':
            # Verification can find new work after seeding. Both walks
            # must keep the first deferred post of each patient.
            key = str(row['project_id'])
            resume = cap_state['cap_resume']
            resume[key] = min(resume.get(key, row['message_id']), row['message_id'])
        if replay is not None:
            _reprocess_adopt(ledger, row['project_id'], [row['message_id']],
                             generation, replay[1], replay[0], replay[2], replay[3])
        progress['counts'][state] = progress['counts'].get(state, 0) + 1
        progress['cursor'] = row['message_id']
        if progress['phase'] == 'seed':
            progress['seed_cursor'] = row['message_id']


def _finish_walk(run, progress, cap_state):
    """At the end of a walk: go back for deferred patients, verify what was seeded, or prove patients."""
    patient_limit = run.scfg.get('reprocess_patient_daily_limit', 0)
    resume = cap_state['cap_resume']
    if resume:
        restart = max(0, min(resume.values()) - 1)
        progress.update(phase='seed', cursor=restart, seed_cursor=restart,
                        cap_resume_filter=resume, cap_resume={})
        if patient_limit and all(cap_state['cap_patients'].get(int(key), 0) >= patient_limit
                                 for key in resume):
            # nobody deferred can move before the next JST day
            progress['cap_wait_until'] = _reprocess_next_day(run.now)
    elif progress['phase'] == 'seed':
        progress.pop('cap_resume_filter', None)
        progress['seed_cursor'] = max(progress['seed_cursor'], progress['upper'])
        progress.update(phase='verify', cursor=0, counts={}, dirty=False, verify_epochs=dict(run.epochs),
                        proof_generation=run.proof_generation)
    else:
        progress['coverage'] = {'counts': progress['counts'], 'observed_at': time.time(),
                               'upper': progress['upper'], **run.epochs}
        progress.update(phase='verify_patients', counts={}, patient_cursor=0, patient_counts={},
            proof_contract=_REPROCESS_PROOF_CONTRACT,
            proof_started_at=time.time(), proof_checked_at=time.time(), proof_valid_until=None,
            patient_upper=run.ledger.db.execute('SELECT COALESCE(MAX(project_id),0) FROM patients').fetchone()[0])


def _priority_scan(priority, reviewed):
    """What the priority slice saw this pass, for health."""
    scan = {'status': priority.skip or 'ok', 'candidates': priority.candidates, 'observed_at': time.time()}
    if priority.stub_candidates or priority.stub_skip:
        scan['stub_candidates'] = priority.stub_candidates
        if priority.stub_skip:
            scan['stub_status'] = priority.stub_skip
    if reviewed:
        scan['reviewed'] = reviewed
    return scan


@semantic_transport.with_local_model_scope
def reprocess_job(ledger, cfg, job, *, deadline=None, cfg_path=None):
    """Repair one stale-execution job through the shared reprocess contract.

    The drain calls this under the per-job lock before token, model or paid
    reservations. Only a pending contract=1 job whose stored execution
    generation is certainly outdated is re-seeded — classified per target
    through the same reprocess_target_state and summary window the bulk pass
    uses — through the same fenced adoption. A job whose targets need no redo is re-bound
    too: its stored results are reused. cfg_path, when given, is re-read inside the
    adoption transaction so a mid-run config flip is honoured. Every other
    outcome returns a fixed status; the caller re-reads the fresh row.
    """
    if ledger.db.in_transaction:
        raise ValueError('inference_reprocess_transaction_active')
    if deadline is not None and time.monotonic() >= deadline:
        return {'status': 'deadline', 'complete': False}
    if cfg_path is not None:
        cfg = mcs_util.load_config(cfg_path)
    cfg = copy.deepcopy(cfg)
    scfg, errors = runtime_config(cfg)
    if errors or not primary_verdicts_consumed(scfg):
        return {'status': 'off', 'complete': False}
    generation = runtime.execution_generation(scfg)
    pid, root, job_id = job['project_id'], job['message_id'], job['job_id']
    row = ledger.db.execute(
        'SELECT substr(payload,1,?) AS payload,state,attempts FROM fetch_jobs '
        'WHERE job_id=? AND kind=? AND project_id=? AND message_id=?',
        (_REPROCESS_JOB_MAX_BYTES + 1, job_id, JOB_KIND, pid, root)).fetchone()
    if row is None or row['state'] != 'pending':
        return {'status': 'not_stale', 'complete': False, 'generation': generation}
    pl = semantic_store._reprocess_job_payload(ledger, row, pid, root)
    if pl is None:
        return {'status': 'unverified', 'complete': False, 'generation': generation}
    if not is_current(pl) or not _reprocess_execution_stale(pl, generation):
        return {'status': 'not_stale', 'complete': False, 'generation': generation}
    targets = pl.get('targets')
    if (not isinstance(targets, list) or not targets
            or any(type(mid) is not int or not 0 < mid < 2**63 for mid in targets)):
        return {'status': 'unverified', 'complete': False, 'generation': generation}
    want = runtime.JobToken.from_row(job)
    import semantic_intake_hold
    import semantic_intake_unstored
    from mcs_queries import paused
    original = _sched_state(ledger)
    old_progress = original.get('inference_reprocess')
    epochs = {field: original.get(field, 0)
              for field in ('source_epoch', 'analysis_epoch', 'job_state_epoch')}
    try:
        epochs['intake_hold_epoch'] = semantic_intake_hold.hold_epoch(ledger.db)
        epochs['intake_unstored_epoch'] = semantic_intake_unstored.unstored_epoch(ledger.db)
    except sqlite3.Error:
        return {'status': 'intake_hold_unverified', 'complete': False,
                'generation': generation}
    if any(original.get(field + '_invalid') or type(value) is not int
           or not 0 <= value < 2**63 for field, value in epochs.items()):
        return {'status': 'invalid_source_epoch', 'complete': False,
                'generation': generation}
    version = ledger.db.execute('PRAGMA data_version').fetchone()[0]
    changes = ledger.db.total_changes
    source_generation = ledger._semantic_source_generation(pid, root)
    if deadline is not None and time.monotonic() >= deadline:
        return {'status': 'deadline', 'complete': False, 'generation': generation}
    ledger.db.execute('BEGIN IMMEDIATE')
    with ledger.db:
        if deadline is not None and time.monotonic() >= deadline:
            return {'status': 'deadline', 'complete': False, 'generation': generation}
        try:
            sched, _ = _reservation_sched(ledger)
        except ValueError:
            return {'status': 'invalid_source_epoch', 'complete': False,
                    'generation': generation}
        if not _reprocess_adoption_fences(ledger, sched,
                old_progress=old_progress, epochs=epochs,
                version=version, changes=changes):
            return {'status': 'source_changed', 'complete': False,
                    'processed': 0, 'generation': generation}
        current = _reload_job(ledger, job_id)
        if (current is None
                or not _job_identity_same(want, runtime.JobToken.from_row(current))):
            return {'status': 'source_changed', 'complete': False,
                    'processed': 0, 'generation': generation}
        live_cfg, live_scfg, live_generation = cfg, scfg, generation
        if cfg_path is not None:
            live_cfg = mcs_util.load_config(cfg_path)
            live_scfg, live_errors = runtime_config(live_cfg)
            if live_errors or live_scfg['mode'] == 'off':
                return {'status': 'off', 'complete': False,
                        'generation': generation}
            live_generation = runtime.execution_generation(live_scfg)
            if pl.get('execution_generation') == live_generation:
                return {'status': 'not_stale', 'complete': False,
                        'generation': live_generation}
        if (live_scfg['project_ids'] is not None
                and pid not in live_scfg['project_ids']):
            return {'status': 'excluded', 'complete': False,
                    'generation': live_generation}
        patient = ledger.db.execute(
            'SELECT fetch_reason FROM patients WHERE project_id=?', (pid,)).fetchone()
        if patient is not None and patient['fetch_reason'] in _limits.DENIED_REASONS:
            return {'status': 'excluded', 'complete': False,
                    'generation': live_generation}
        if paused(ledger.db, pid):
            return {'status': 'paused', 'complete': False,
                    'generation': live_generation}
        if (semantic_intake_unstored.has_unstored(ledger.db, pid)
                or semantic_intake_hold.has_held_root(ledger.db, pid, root)):
            return {'status': 'held', 'complete': False,
                    'generation': live_generation}
        extra = ({'deadline': deadline}
                 if live_scfg['summary_mode'] == 'off'
                 and live_scfg['loop_mode'] != 'off' else {})
        reasons = ['stale_execution_generation']
        if pl.get('source_generation') != source_generation:
            reasons.append('stale_source_generation')
        import semantic_qc
        recent_since = time.time() - semantic_qc.QC_REALTIME_MAX_AGE_S
        replay = []
        for mid in targets:
            trow = _plan_row(ledger.db, pid, mid)
            if trow is None:
                return {'status': 'unverified', 'complete': False,
                        'generation': live_generation}
            if deadline is not None and time.monotonic() >= deadline:
                return {'status': 'deadline', 'complete': False,
                        'generation': live_generation}
            tstate = semantic_store.reprocess_target_state(
                ledger, trow, live_scfg, cfg=live_cfg,
                keep_earlier_summary=not _summary_redo_due(trow, recent_since), **extra)
            if tstate in _REPAIR_REPLAY_STATES:
                replay.append(mid)
        summary_redo = _summary_redo_targets(ledger.db, trow, row, pl, reasons, recent_since, replay)
        # Nothing to redo (the host returned to an earlier model, or the bodies
        # are gone): still re-bind the job, so the drain reuses the stored
        # results and finishes it instead of holding it due for good.
        replay = replay or targets
        if deadline is not None and time.monotonic() >= deadline:
            return {'status': 'deadline', 'complete': False,
                    'generation': live_generation}
        for mid in replay:
            if deadline is not None and time.monotonic() >= deadline:
                # Adoption is all-or-nothing: a partial re-seed would leave
                # the job bound to the live generation with mixed target
                # freshness, so expire before committing any of it.
                ledger.db.rollback()
                return {'status': 'deadline', 'complete': False,
                        'generation': live_generation}
            arrival = _reprocess_arrival_event(ledger.db, pid, [mid],
                                               'pending', pl)
            _reprocess_adopt(ledger, pid, [mid], live_generation, arrival,
                             source_generation, reasons, summary_redo)
        after = ledger.db.execute(
            'SELECT substr(payload,1,?) AS payload,state FROM fetch_jobs WHERE job_id=?',
            (_REPROCESS_JOB_MAX_BYTES + 1, job_id)).fetchone()
        pl_after = (semantic_store._reprocess_job_payload(ledger, after, pid, root)
                    if after is not None else None)
        if (after is not None and after['state'] == 'pending'
                and isinstance(pl_after, dict) and is_current(pl_after)
                and type(pl_after.get('execution_contract')) is int
                and pl_after.get('execution_contract') == 1
                and pl_after.get('execution_generation') == live_generation):
            return {'status': 'repaired', 'complete': False, 'processed': 1,
                    'generation': live_generation, 'adopted': True}
        if semantic_intake_hold.has_held_root(ledger.db, pid, root):
            # A legitimate intake-hold record written by semantic_seed_tx
            # commits with this transaction per the existing seed contract.
            return {'status': 'held', 'complete': False,
                    'generation': live_generation, 'adopted': True}
        ledger.db.rollback()
        return {'status': 'unverified', 'complete': False,
                'generation': live_generation}


_REALTIME_ORDER = ("CASE WHEN next_try<=updated_at THEN updated_at "
                   "ELSE created_at END DESC, job_id DESC")


_REALTIME_KEY = "CASE WHEN next_try<=updated_at THEN updated_at ELSE created_at END"


LONG_FREE_DEFER_CAP = 24


_LONG_DEFERS_MAX = 500


_LONG_DEFERS_SCAN_BYTES = 8 * 1024 * 1024
