"""Infer clinical facts from retained OCR pages without changing their parent chat."""
from __future__ import annotations

from contextlib import nullcontext
import json
import os
import sqlite3
import time

import attachment_ocr
import attachment_extraction
import attachment_inference_checkpoints
import attachment_inference_deferral
from attachment_inference_deferral import PageDefer
import cloud_inference
import cloud_client
import extract_llm
from extract_llm_prompts import _CLOUD_CACHE_HEADS
import local_llm
import original_source_keys
import attachment_feedback
import patient_priority
import upgrade_scope
import writer_lock
from mcs_util import load_config
from mcs_util import payload_hash as payload_hash
from stats_math import finite_number

KIND = attachment_extraction.KIND
SCHEMA = attachment_extraction.SCHEMA
_stored = attachment_extraction.stored


def current(db, pid, source_key, *, cfg=None):
    """Compatibility entry for source-bound results; new readers use attachment_extraction."""
    return attachment_extraction.current(db, pid, source_key, cfg=load_config() if cfg is None else cfg)


_validated = attachment_extraction.validated
_history_snapshot = attachment_extraction.history_snapshot
_input_binding = attachment_extraction.input_binding


def _save(ledger, source, cfg, generation, stage, document, meta, unit=None, local=None, deadline=None,
          write_deadline=None):
    return attachment_extraction.save(ledger, source, cfg, stage, document, meta, unit, local,
        write=lambda fn: _write(ledger, source, cfg, generation, fn, deadline=deadline,
                                write_deadline=write_deadline))


def _local_checkpoints(ledger, source, cfg, generation, deadline=None, retry_failed_before=None,
                       write_deadline=None):
    return attachment_inference_checkpoints.local_checkpoints(ledger, source, cfg,
        retry_failed_before=retry_failed_before,
        write=lambda fn: _write(ledger, source, cfg, generation, fn, deadline=deadline,
                                write_deadline=write_deadline))


def _capture_writer_fence(fn):
    with writer_lock.capture_writer_refusal() as refusal:
        ok = fn()
    if refusal['writer_reason'] != 'writer_refusal_unclassified':
        writer_lock.record_writer_refusal(refusal['writer_reason'], refusal['writer_stage'])
    code = ('writer_refused' if refusal['writer_reason'] != 'writer_refusal_unclassified'
            else attachment_inference_deferral.UNCLASSIFIED)
    return ok, code


def _defer_result(counts, code):
    result = {**counts, 'deferred': 1}
    if code is not None:
        result['defer_reasons'] = {code: 1}
    return result


def _memory_defer_reason():
    import cloud_backlog_pool
    import extract_llm_resident
    if extract_llm._context_memory_available is extract_llm_resident._context_memory_available:
        return attachment_inference_deferral.memory_reason(cloud_backlog_pool.memory_headroom())
    return None if extract_llm._context_memory_available() else attachment_inference_deferral.UNCLASSIFIED


def _guard(ledger, source, cfg, generation):
    live = load_config()

    def _guard_fence():
        state = writer_lock.updater_state()
        if state != generation and not state[0]:
            writer_lock.record_writer_refusal('source_generation_changed', 'generation_fence')
        return state == generation and not generation[0] and extract_llm._writer_current(full=True)

    fence_ok, fence_code = _capture_writer_fence(_guard_fence)
    if not fence_ok:
        raise PageDefer('attachment_inference_source_changed', fence_code)
    free = extract_llm.disk_free_mb(ledger.db)
    disk_code = attachment_inference_deferral.disk_reason(free, extract_llm.disk_floor_mb())
    if disk_code is not None:
        raise PageDefer('attachment_inference_source_changed', disk_code)
    if (attachment_ocr.config_error(live)
            or not live.get('attachment_ocr', {}).get('enabled', False)
            or original_source_keys.binding(ledger.db, source['project_id'], source['source_key'])
            != source['_source_binding']
            or attachment_feedback.revision(ledger.db, source['project_id'], source['source_key'],
                                            source['_source_binding']) != source.get('_feedback_revision', 0)):
        raise ValueError('attachment_inference_source_changed')


_WRITE_LOCK_WAIT_S = 60


def _write(ledger, source, cfg, generation, fn, *, result=False, deadline=None, write_deadline=None):
    """Run one guarded write under the run lock.

    ``deadline`` ends the model call. A later ``write_deadline`` lets a page keep its answer until then,
    without holding the model."""
    root = attachment_ocr._data_root(ledger)
    wait_s = _WRITE_LOCK_WAIT_S
    if write_deadline is not None and deadline is not None and write_deadline > deadline:
        wait_s = max(write_deadline - time.monotonic() - 1.0, 0.0)
    elif deadline is not None:
        wait_s = min(wait_s, max(deadline - time.monotonic() - 1.0, 0.0))
    fd = None

    def _lock():
        nonlocal fd
        fd = writer_lock.wait_run_lock(str(root / 'run.lock'), wait_s=wait_s,
            expected_code_stamp=generation[1], marker_path=str(root / writer_lock.UPDATE_MARKER_NAME))
        return fd is not None

    locked, lock_code = _capture_writer_fence(_lock)
    if not locked:
        raise PageDefer('attachment_inference_writer_busy', lock_code)
    try:
        def _post_lock_fence():
            state = writer_lock.updater_state()
            if state != generation and not state[0]:
                writer_lock.record_writer_refusal('source_generation_changed', 'generation_fence')
            return state == generation and not generation[0]

        fence_ok, fence_code = _capture_writer_fence(_post_lock_fence)
        if not fence_ok:
            raise PageDefer('attachment_inference_writer_changed', fence_code)
        if not result:
            _guard(ledger, source, cfg, generation)
        return fn()
    finally:
        os.close(fd)


def _dispatcher(ledger, source, cfg, generation, deadline=None):
    # Shared response recovery recursively dispatches commit guards on this same owner thread.
    depth = 0

    def dispatch(fn, *, result=False):
        nonlocal depth
        def call():
            nonlocal depth
            if not result:
                _guard(ledger, source, cfg, generation)
            depth += 1
            try:
                return fn()
            finally:
                depth -= 1
        return call() if depth else _write(ledger, source, cfg, generation, call, result=result,
                                           deadline=deadline)
    return dispatch


def _journal_unit(unit, source, cfg):
    """Keep paid response bytes durable even when the accounting writer is busy."""
    import attachment_paid_results as journal
    root = attachment_ocr._data_root(unit.ledger)
    local = _stored(unit.ledger.db, source['project_id'], source['source_key'], 'local', cfg)
    if local is None or local['artifact_id'] != unit.owner['local_artifact_id']:
        raise ValueError('attachment_paid_source_binding_invalid')
    origin = {'project_id': source['project_id'], 'source_key': source['source_key'],
              'source_binding': source['_source_binding'], 'contract': local['contract'],
              'input_binding': unit._input_binding(), 'selection': dict(unit.selection),
              # The scope the unit sends under: a stand-in provider's unit is pinned to its contract.
              'scope': unit.scope,
              'purpose': unit.purpose}
    record = unit.result

    def result(reservation, metadata, *, answer=None):
        path = journal.preserve(root, origin, reservation, metadata, answer)
        record(reservation, metadata, answer=answer)
        journal.remove(path)
    unit.result = result
    spawn = unit.spawn_quality_repair
    unit.spawn_quality_repair = lambda: _journal_unit(spawn(), source, cfg)
    return unit


def _recover_paid_results(ledger, generation, deadline=None):
    """Replay bounded accounting journals before any new inference dispatch."""
    import attachment_paid_results as journal
    try:
        paths = journal.pending(attachment_ocr._data_root(ledger))
        if not paths:
            return True
        _write(ledger, None, None, generation, lambda: journal.replay(ledger, paths, load_config()),
               result=True, deadline=deadline)
        return True
    except (cloud_client.CloudError, OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return False


_CHECKPOINT_KIND = attachment_inference_checkpoints.KIND
_CHECKPOINT_SCHEMA = attachment_inference_checkpoints.SCHEMA


def _local_deferral(ledger, source, cfg, generation, result, meta, deadline, write_deadline=None):
    """An unfinished call is not a failed repair, even if it left a candidate."""
    reason = getattr(extract_llm._CALL_NOTES, 'defer_reason', None)
    if result is extract_llm._DEFERRED:
        return attachment_inference_deferral.llm_reason(reason) or attachment_inference_deferral.UNCLASSIFIED
    if isinstance(result, dict) and meta.get('_quality_hold'):
        return 'quality_hold'
    if reason is None and attachment_inference_checkpoints.record_unresolved(
            ledger, source, cfg, result, meta,
            write=lambda fn: _write(ledger, source, cfg, generation, fn, deadline=deadline,
                                    write_deadline=write_deadline)):
        return 'quality_unresolved'
    return 'save_deferred' if isinstance(result, dict) else attachment_inference_deferral.UNCLASSIFIED


def _lane_keys(lane):
    """The cursor keys that hold a lane's position and the last page started there."""
    return {'priority': ('offset', 'priority_page'), 'history': ('after', 'page'),
            'arrival': ('recent', 'recent_page')}[lane]


def _load_cursor(db, path, *, arrivals):
    """Read the lane positions. An unusable arrival position restarts after the newest OCR result
    on record, so results that were already waiting then stay with the other two lanes."""
    from safe_io import read_json_nofollow
    keys = ('after', 'page', 'offset', 'priority_page', 'turn')
    try:
        saved = read_json_nofollow(path, 1024)
    except (OSError, ValueError):
        saved = None
    saved = saved if isinstance(saved, dict) else {}
    cursor = {key: saved.get(key, 0) for key in keys}
    if any(type(item) is not int or not 0 <= item < 2**63 for item in cursor.values()):
        cursor = dict.fromkeys(keys, 0)
    if arrivals:
        attachment_ocr.restore_history_end(cursor, saved)
        recent = [saved.get(key) for key in _lane_keys('arrival')]
        if any(type(item) is not int or not 0 <= item < 2**63 for item in recent):
            recent = db.execute('SELECT COALESCE(MAX(artifact_id),0)+1,0 FROM artifacts WHERE kind=?',
                                (attachment_ocr.KIND,)).fetchone()
        cursor['recent'], cursor['recent_page'] = recent
    return cursor


def _lane_rows(db, cursor, lane, limit=64):
    """One bounded page of a lane. Only the priority and history lanes wrap around at the end."""
    at, at_page = _lane_keys(lane)
    if lane == 'priority':
        rows = db.execute("SELECT a.artifact_id,a.project_id,CASE WHEN typeof(a.meta)='text' AND length(a.meta)<=32768 "
            "AND json_valid(a.meta) THEN json_extract(a.meta,'$.attachment_id') END AS attachment_id FROM artifacts a "
            'JOIN messages m ON m.message_id=a.message_id LEFT JOIN patients p ON p.project_id=m.project_id '
            'WHERE a.kind=? ORDER BY COALESCE(p.is_archived,0), '
            + patient_priority.activity_order_sql('m.project_id')
            + ', m.posted_at_ts DESC, a.artifact_id DESC LIMIT 64 OFFSET ?',
            (attachment_ocr.KIND, cursor[at])).fetchall()
    else:
        end = cursor.get('history_end') if lane == 'history' else None
        rows = db.execute("SELECT artifact_id,project_id,CASE WHEN typeof(meta)='text' AND length(meta)<=32768 "
            "AND json_valid(meta) THEN json_extract(meta,'$.attachment_id') END AS attachment_id FROM artifacts WHERE kind=? "
            'AND artifact_id BETWEEN ? AND ? ORDER BY artifact_id LIMIT ?',
            (attachment_ocr.KIND, cursor[at], end or 2**63 - 1, limit)).fetchall()
    if not rows and lane != 'arrival':
        cursor[at], cursor[at_page] = 0, 0
    return rows


def run_pending(ledger, cfg, *, stage='local', deadline=None, limit=1, retry_failed_before=None,
                write_deadline=None):
    """Process bounded OCR pages through the existing admission and paid-response recovery.

    ``deadline`` ends model calls and page admission. The local stage may wait until a later
    ``write_deadline`` for the run lock, so an answer already received is not asked for again."""
    counts = {'done': 0, 'deferred': 0}
    if (stage not in ('local', 'cloud') or type(limit) is not int or not 1 <= limit <= 30
            or retry_failed_before is not None and (stage != 'local'
                or not finite_number(retry_failed_before) or retry_failed_before < 0)
            or write_deadline is not None and (stage != 'local' or not finite_number(write_deadline))):
        raise ValueError('attachment_inference_args')
    if attachment_ocr.config_error(cfg) or not cfg.get('attachment_ocr', {}).get('enabled', False):
        return counts
    deadline = min(deadline or time.monotonic() + 120, time.monotonic() + 900)
    if ledger.db.in_transaction:
        return _defer_result(counts, attachment_inference_deferral.UNCLASSIFIED if stage == 'local' else None)
    generation = None

    def _admit_writer():
        nonlocal generation
        generation = writer_lock.updater_state()
        return not generation[0] and extract_llm._writer_current(full=True)

    writer_ok, writer_code = _capture_writer_fence(_admit_writer)
    if not writer_ok:
        return _defer_result(counts, writer_code if stage == 'local' else None)
    if stage == 'local':
        with writer_lock.capture_writer_refusal():
            recovered = _recover_paid_results(ledger, generation, deadline=deadline)
    else:
        recovered = _recover_paid_results(ledger, generation, deadline=deadline)
    if not recovered:
        if stage == 'cloud':
            return {**counts, 'deferred': 1}
        counts['paid_recovery_pending'] = True
    free = extract_llm.disk_free_mb(ledger.db)
    disk_code = attachment_inference_deferral.disk_reason(free, extract_llm.disk_floor_mb())
    if disk_code is not None:
        return _defer_result(counts, disk_code if stage == 'local' else None)
    memory_code = _memory_defer_reason()
    if memory_code is not None:
        return _defer_result(counts, memory_code if stage == 'local' else None)
    root = attachment_ocr._data_root(ledger)
    scope = upgrade_scope.intersect(upgrade_scope.resolve(cfg), upgrade_scope.live())
    fd = writer_lock.acquire_run_lock(str(root / ('attachment_inference_' + stage + '.lock')))
    if fd is None:
        return _defer_result(counts, 'inference_lock_busy' if stage == 'local' else None)
    try:
        from safe_io import atomic_write
        cursor_path = str(root / ('attachment_inference_' + stage + '_cursor.json'))
        cursor = _load_cursor(ledger.db, cursor_path, arrivals=stage == 'local')
        used = 0

        def candidates():
            # Alternate recent active patients with a keyset history lane. Only the local stage
            # adds newly saved OCR results.
            for lane in attachment_ocr.lane_order(cursor['turn']):
                if lane == 'arrival' and stage != 'local':
                    continue
                rows = _lane_rows(ledger.db, cursor, lane)
                for row in rows:
                    yield lane, row
                remaining = 64 - len(rows)
                if not used and attachment_ocr.wrap_history(cursor, lane, remaining):
                    for row in _lane_rows(ledger.db, cursor, lane, remaining):
                        yield lane, row
                if used:
                    return

        checked = set()
        defer_reasons = {}
        for lane, row in candidates():
            at, at_page = _lane_keys(lane)
            position = cursor[at] if lane == 'priority' else row['artifact_id']
            if time.monotonic() >= deadline or used >= limit:
                break
            doc = attachment_ocr.current(ledger.db, row['attachment_id'], project_id=row['project_id'])
            if doc is None or doc['artifact_id'] != row['artifact_id']:
                cursor[at], cursor[at_page] = position + 1, 0
                continue
            finished = True
            for page in doc['pages']:
                if position == cursor[at] and page['page'] <= cursor[at_page]:
                    continue
                if not page['text'].strip():
                    continue
                key = f"attachment_ocr:{row['artifact_id']}:{page['page']}"
                if key in checked:
                    continue  # the first lane of this run already judged and counted it
                checked.add(key)
                source = original_source_keys.source(ledger.db, row['project_id'], key)
                if source is None or _stored(ledger.db, row['project_id'], key, stage, cfg) is not None:
                    continue
                if stage == 'local' and _stored(ledger.db, row['project_id'], key, 'cloud', cfg) is not None:
                    continue  # a current cloud result does not depend on the local model
                source['_feedback_revision'] = attachment_feedback.revision(
                    ledger.db, row['project_id'], key, source['_source_binding'])
                if not upgrade_scope.attachment_admitted(ledger.db, scope, row['project_id'], key,
                        source['_source_binding'], attachment_extraction.contract(), source['_feedback_revision']):
                    continue  # a closed upgrade scope keeps this earlier-contract page
                if used >= limit or time.monotonic() >= deadline:
                    finished = False
                    break
                if stage == 'local' and attachment_inference_checkpoints.repair_paused(
                        ledger.db, source, cfg, retry_failed_before=retry_failed_before):
                    # This page is still incomplete. Spend the call slot on a different page.
                    counts['deferred'] += 1
                    defer_reasons['quality_paused'] = defer_reasons.get('quality_paused', 0) + 1
                    continue
                local = _stored(ledger.db, row['project_id'], key, 'local', cfg) if stage == 'cloud' else None
                if stage == 'cloud' and local is None:
                    continue
                # A closed send route retires new sends, never the unit a prior
                # reservation created: owned pages still reach recovery or hold
                # unless the config itself declares the scope revoked.
                if stage == 'cloud' and not (
                        attachment_extraction.owned_cloud_unit(ledger.db, cfg, row['project_id'], key)):
                    continue
                history = _history_snapshot(ledger.db, source) if stage == 'cloud' else None
                if stage == 'cloud' and history is None:
                    counts['deferred'] += 1
                    continue
                used += 1
                cursor[at], cursor[at_page] = position, page['page']
                unit = None
                try:
                    if stage == 'cloud':
                        unit = cloud_inference.CloudInferenceUnit(ledger, cfg, route='reextract', purpose='backlog',
                            project_id=row['project_id'], unit_key=key + ':cloud', deadline=deadline,
                            current=lambda: original_source_keys.binding(ledger.db, row['project_id'], key)
                                == source['_source_binding'],
                            dispatch_current=lambda: _history_snapshot(ledger.db, source, require_ready=True) == history,
                            dispatch=_dispatcher(ledger, source, cfg, generation, deadline=deadline),
                            cache_heads=_CLOUD_CACHE_HEADS,
                            input_binding=_input_binding(source, local),
                            owner={'source_type': 'attachment_ocr', 'source_key': key,
                                   'local_artifact_id': local['artifact_id']})
                        _journal_unit(unit, source, cfg)
                    meta = {}
                    checkpoints = (_local_checkpoints(ledger, source, cfg, generation, deadline=deadline,
                                                      retry_failed_before=retry_failed_before,
                                                      write_deadline=write_deadline)
                                   if stage == 'local' else {})
                    routing = local_llm.background_scope(root) if stage == 'local' else nullcontext()
                    # Only the reason this page call leaves behind may explain its own deferral.
                    extract_llm._CALL_NOTES.defer_reason = None
                    with routing, extract_llm.pin_target(local_llm.resolve(cfg)), local_llm.call_route("ocr"):
                        result = extract_llm.llm_extract(source['body_text'], deadline=deadline, meta_out=meta,
                                                       posted_at=None, provider=unit,
                                                       feedback=attachment_feedback.notes(ledger.db, source), **checkpoints)
                    if (not isinstance(result, dict) or meta.get('_quality_hold')
                            or not _save(ledger, source, cfg, generation, stage, result, meta, unit, local,
                                     deadline=deadline, write_deadline=write_deadline)):
                        if stage == 'local':
                            code = _local_deferral(ledger, source, cfg, generation, result, meta, deadline,
                                                   write_deadline)
                            defer_reasons[code] = defer_reasons.get(code, 0) + 1
                        counts['deferred'] += 1
                    else:
                        counts['done'] += 1
                    if stage == 'local' and isinstance(result, dict) and attachment_inference_checkpoints.replayed(meta):
                        used -= 1  # no model call was needed: the slot is still free for the next page
                except (cloud_inference.CloudFallback, cloud_client.CloudNotSent, OSError, ValueError, sqlite3.Error) as err:
                    # Paid response uncertainty is retained by the shared unit; never local-fallback or discard.
                    # A permanent cloud loss may instead receipt the page's paid request as
                    # locally replaced. The local OCR artifact already exists, so the next
                    # readiness check can use it once ownership is released by that receipt.
                    if stage == 'cloud' and unit is not None:
                        cloud_inference.supersede_refused(unit)
                    counts['deferred'] += 1
                    if stage == 'local':
                        code = getattr(err, 'defer_reason', attachment_inference_deferral.UNCLASSIFIED)
                        defer_reasons[code] = defer_reasons.get(code, 0) + 1
            if finished:
                cursor[at], cursor[at_page] = position + 1, 0
        if stage == 'local':
            attachment_ocr.bound_history(ledger.db, cursor, pages=True)
        cursor['turn'] += 1
        atomic_write(cursor_path, lambda stream: json.dump(cursor, stream), mode=0o600)
        if stage == 'local' and counts['deferred'] > 0:
            counts['defer_reasons'] = attachment_inference_deferral.normalize(
                defer_reasons, counts['deferred'])
        return counts
    finally:
        os.close(fd)
