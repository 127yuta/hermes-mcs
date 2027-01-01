"""収集実行の派生段（ルール抽出・リアルタイムLLM抽出・薬剤対応・rollup・signals）を作業期限の内側で進める。"""
import functools
import math
import os
import time

import extract_validation
import maintenance
import writer_lock
from mcs_util import CONF_PATH, HOME, load_config
from run_stage_budget import (RUN_DEADLINE_S, _defer_stage, _lock_window, _require_closed_transaction,
                              _run_stage, _stage_timer)

REALTIME_CARRY_S = 86400      # notified arrivals stay on the realtime slot this long
MED_DERIVE_STATE_KIND = "med_ref_derive_state_v1"
lock_yield_s = 0.5            # one window; waiting writers try the lock every 0.2 s
# A run_check started by the durable drain's schedule polls for the lock for
# run_check.LOCK_WAIT_S (150 s, pinned by a test) after its startup; no window opens
# until this many seconds after that slot.
rival_start_s = 160.0


def _read_med_derive_state(db):
    """(artifact_id, state) of the medication-mapping schedule row.

    input_fingerprint names the inputs a finished walk mapped completely;
    cycle_fingerprint is the input fingerprint taken when the current walk
    started at cursor 0. Either is None when unknown.
    """
    import json
    row = db.execute(
        "SELECT artifact_id,content FROM artifacts WHERE kind=? "
        "ORDER BY artifact_id DESC LIMIT 1", (MED_DERIVE_STATE_KIND,)).fetchone()
    if row is None:
        return None, None
    try:
        state = json.loads(row[1])
    except Exception:
        return row[0], None
    if type(state) is not dict or state.get("v") != 1 or any(
            state.get(key) is not None and type(state[key]) is not str
            for key in ("input_fingerprint", "cycle_fingerprint")):
        return row[0], None
    generation = state.get("generation")
    if generation is not None and not (type(generation) is list and len(generation) == 4):
        return row[0], None
    return row[0], state


def _write_med_derive_state(db, eval_id, generation, *, completed, cycle, now):
    import json
    content = json.dumps({"v": 1, "at": now, "generation": generation,
                          "input_fingerprint": completed,
                          "cycle_fingerprint": cycle})
    if eval_id is None:
        db.execute("INSERT INTO artifacts(kind,content,meta,created_at) VALUES(?,?,?,?)",
                   (MED_DERIVE_STATE_KIND, content, "{}", now))
    else:
        db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                   (content, eval_id))


def _med_derive_generation(dictionary):
    if dictionary is None or not dictionary.approved:
        return None
    import drug_map
    return [dictionary.dict_id, dictionary.sha256, False, drug_map.RESOLVER_VERSION]



def _snapshot_work_deadline(ledger, deadline: float) -> float:
    """Latest monotonic time optional work may run until: the run deadline
    minus the source-size snapshot verification budget and the fixed tail."""
    import snapshots
    source_db = ledger.db.execute("PRAGMA database_list").fetchone()[2]
    return snapshots.snapshot_work_deadline(deadline, source_db)


def _optional_work_deadline(ledger, result, deadline: float,
                            finish_deadline: float | None = None) -> float:
    """Work deadline for derive and realtime semantic. Once per run, when
    the finish publish will be held by SNAPSHOT_MIN_INTERVAL_S anyway, or
    when ``finish_deadline`` (the finish snapshot's own deadline) leaves the
    reserve too short to start a gated publish, the verify reserve goes to
    this work (``snapshot_reserve`` = 'released'); otherwise it stays
    'kept'. A release for the interval skips the finish publish; one for a
    short window ('window_short') leaves the finish to its own window gate,
    so a run that ends early still publishes."""
    import snapshots
    work_deadline = _snapshot_work_deadline(ledger, deadline)
    if "snapshot_reserve" not in result:
        # the finish publish runs about when this run's deadline falls
        finish_at = time.time() + max(0.0, deadline - time.monotonic())
        source_db = ledger.db.execute("PRAGMA database_list").fetchone()[2]
        released = maintenance.snapshot_publish_deferrable(
            source_db, now=finish_at, deadline=min(work_deadline, time.monotonic() + 10))
        # Compared as the sum, the way a caller builds the boundary: the difference
        # rounds below the gate for some clock values and released a reserve that fits.
        if (not released and finish_deadline is not None
                and finish_deadline < work_deadline + snapshots.SNAPSHOT_MIN_WINDOW_GATE_S):
            # Measured from the work deadline, the finish's own deadline
            # falls inside the window a gated publish needs before its copy,
            # so the finish would only defer at the window check: the reserve
            # could never be used.
            released = True
            result["snapshot_reserve_reason"] = "window_short"
        result["snapshot_reserve"] = "released" if released else "kept"
    if result["snapshot_reserve"] == "released":
        return deadline - snapshots.SNAPSHOT_WORK_TAIL_S
    return work_deadline


def _derive_realtime_llm(ledger, result, deadline, work_deadline, cfg, llm_budget_cap, run_lock_fd):
    """Give this tick's realtime arrivals the bounded local LLM slice."""
    try:
        import extract_llm
        remain = work_deadline - time.monotonic()
        budget = min(llm_budget_cap, max(0, remain) / 2)
        if budget < extract_llm._MIN_CALL_S:
            # Keep a complete call viable while reserving clinical follow-up time.
            budget = min(llm_budget_cap, extract_llm._MIN_CALL_S, max(0, remain) * 0.9)
        idle = {"done": 0, "failed": 0, "left": -1, "pids": []}
        # This tick's arrivals plus earlier notified arrivals a busy or
        # one-call tick left behind — the realtime slot reaches them
        # without waiting for a background lane to free up.
        realtime = set(result.get("realtime_ids", [])) | {
            r[0] for r in ledger.db.execute(
                "SELECT message_id FROM messages WHERE notified_at >= ?",
                (time.time() - REALTIME_CARRY_S,))}
        with extract_llm.local_llm.scheduling_scope(os.path.join(HOME, "data"), realtime=True):
            if budget < extract_llm._MIN_CALL_S or not realtime:
                result["extract_llm"] = idle
            elif extract_llm.pinned_slot_busy(time.monotonic() + budget):
                result["extract_llm"] = {**idle, "skipped_busy": True}
            else:
                # T18: under the v4 engine (fact_source=canonical) the legacy
                # v3 extractor admits NOTHING new; one helper with the drainer,
                # fail-closed on an errored semantic config. No cfg (direct
                # callers) keeps the per-key defaults, as before.
                admitted = extract_llm.legacy_admissions(ledger, cfg or {})
                # A fragmented batch can contain one row and retry it as a single.
                per_row_budget = (extract_llm._batch_need_s(1) + extract_llm._MIN_CALL_S
                                 if extract_llm._BATCH_K >= 2 else extract_llm._MIN_CALL_S)
                result["extract_llm"] = extract_llm.run_pending(
                    ledger, limit=max(1, int(budget // per_row_budget)),
                    budget_s=budget, admitted_ids=(
                        realtime if admitted is None else realtime & admitted),
                    # Only realtime arrivals use this slot, newest first.
                    # Existing claim leases exclude in-flight work.
                    oldest_first=False, batch_k=extract_llm._BATCH_K, allow_cloud=False,
                    vital_policy=extract_validation.vital_threshold_policy(cfg), run_lock_fd=run_lock_fd,
                    lock_deadline=work_deadline,
                    lock_window=functools.partial(_lock_window, result, deadline))
                if result["extract_llm"].get("gc_error") == "extract_stale_gc_failed":
                    result["errors"].append("extract_llm: extract_stale_gc_failed")
    except Exception as e:
        result["errors"].append(f"extract_llm: {type(e).__name__}")


def _homecare_cooperation_target(cfg):
    """``(path, names, skip_reason)`` for the imports the enabled home-care modules declare (#1019)."""
    import homecare_catalog
    import homecare_store
    names = homecare_catalog.configured(cfg or {})
    if not homecare_catalog.registry(names).importers:
        # The historical reason: until #1019 only the pharmacy module could declare an import.
        return None, names, "pharmacy_module_disabled"
    path = homecare_store.default_path(HOME)
    if not path.exists():
        return None, names, "homecare_not_initialized"
    return path, names, None


def _run_homecare_importer(ledger, work_deadline, path, registry, code):
    """Run one declared import on its own connection, within its even share of the posts read per run."""
    db = None
    try:
        import homecare_store
        module = next(module for module in registry.modules if code in module.importers)
        db = homecare_store.connect(path, registry.modules)
        # Template parsing is deterministic and small; the fixed batch keeps a long
        # initial history from crowding out signals and follow-up derivation.
        # The time left only shrinks, so the shares add up to at most one importer's batch, unless more
        # importers are enabled than the batch has posts: each still reads one.
        batch = min(200, max(20, int((work_deadline - time.monotonic()) * 20)))
        return module.api.run_importer(
            code, ledger.db, db, registry, limit=max(1, batch // len(registry.importers)))
    finally:
        if db is not None:
            db.close()


def _derive_homecare_cooperation(ledger, result, work_deadline, path, names):
    """Run every import the enabled modules declare into an initialized home-care ledger (#1019 stage 3).

    Each import is a stage of its own with an even share of the time left, so one that fails or uses its time
    up stops no other; what an import leaves unused goes to those after it. A single import
    keeps the historical result, stage and error; with several, each of them carries the import's code."""
    import homecare_catalog
    registry = homecare_catalog.registry(names)
    several = len(registry.importers) > 1
    for left, code in zip(range(len(registry.importers), 0, -1), registry.importers):
        _require_closed_transaction(ledger, result)
        now = time.monotonic()
        share_deadline = work_deadline if left == 1 else now + (work_deadline - now) / left
        try:
            outcome = _run_stage(
                result, "derive_homecare_cooperation" + (f".{code}" if several else ""), share_deadline,
                _run_homecare_importer, ledger, work_deadline, path, registry, code, stop_sql=ledger.db,
                timer_deadline=work_deadline)
        except Exception as e:
            result["errors"].append(f"homecare_cooperation: {f'{code}: ' if several else ''}{type(e).__name__}")
            continue
        if outcome is None:
            continue
        if several:
            result.setdefault("homecare_cooperation", {})[code] = outcome
        else:
            result["homecare_cooperation"] = outcome


def _sync_derived_view(db, result, work_deadline, name, sync, *args):
    """Report the sync only after commit. A successful sync must return a
    non-None result because _run_stage reserves None for deferred work.
    """
    stage = "derive_" + name
    with db:
        outcome = _run_stage(result, stage, work_deadline, sync, db, *args, stop_sql=db)
        # _run_stage consumes deadline interrupts. Roll back any earlier writes
        # before the context exits, including when short statements missed the
        # SQLite progress callback and the budget expired before commit.
        if outcome is None or time.monotonic() >= work_deadline:
            db.rollback()
            if outcome is not None:
                _defer_stage(result, stage)
            return
    result[name] = outcome


def _derive_rollups(ledger, result, work_deadline, cfg):
    """Scan for changed patients and rebuild their rollups within this substage's share."""
    # rebuild rollups for patients whose underlying data changed —
    # union of touched-this-run + dirty detection (Oracle B23)
    rollup_timing = {}
    try:
        import rollup
        import rollup_scan
        touched = set(result.get("extracted_pids", []))
        touched |= set(result.get("extract_llm", {}).get("pids", []))
        touched |= set(result.get("drug_map", {}).get("pids", []))
        # An import that stored no new post changed nothing a rebuild reads:
        # edited bodies reach it through re-extraction and the dirty scan.
        for k in ("cmd_imports", "trickle_imports"):
            touched |= {c["pid"] for c in result.get(k, []) if c.get("new")}
        scan_start = time.monotonic()
        # Rollups yield before the remaining signal evaluation slice.
        rollup_deadline = scan_start + max(0, work_deadline - scan_start) * 2 / 3
        scan_deadline = scan_start + max(0, rollup_deadline - scan_start) / 2
        try:
            scan = rollup_scan.scan_fair_dirty_projects(ledger, cfg=cfg, deadline=scan_deadline,
                                                   commit_deadline=rollup_deadline)
        finally:
            try:
                elapsed = time.monotonic() - scan_start
                if math.isfinite(elapsed):
                    rollup_timing["scan_s"] = round(max(0, elapsed), 3)
            except Exception:
                pass  # Observation must not replace a scan failure.
        touched.difference_update(scan.unknown)
        result["rollup_scan"] = {"state": "unknown" if scan.incomplete else "checked",
                                 "unknown_observed": len(scan.unknown),
                                 "unknown_reasons": dict(scan.unknown_reasons),
                                 "rechecked": scan.rechecked,
                                 "scanned": scan.scanned, "hashed": scan.hashed}
        if scan.incomplete:
            if scan.unknown and dict(scan.unknown_reasons) == {"deadline": len(scan.unknown)}:
                _defer_stage(result, "rollup_scan")
            else:
                result["errors"].append("rollup: scan_unknown")

        def select_missing_stats():
            import patient_list_stats
            return patient_list_stats.projects_missing_current_rows(
                ledger.db, patient_list_stats.settings_digest(cfg))

        missing_stats = _run_stage(
            result, "derive_rollup_selection", rollup_deadline, select_missing_stats,
            stop_sql=ledger.db, timer_deadline=work_deadline)
        # An interrupted selection is retried from the proofs next run. Keep
        # confirmed work in the normal rebuild deadline accounting.
        rebuild_ids = list(dict.fromkeys([*scan.dirty, *sorted(touched), *(missing_stats or ())]))
        source_changed = []
        source_unknown = []
        source_unknown_reasons = {}
        rebuild_start = None
        try:
            rebuild_start = time.monotonic()
            budget = rollup_deadline - rebuild_start
            if math.isfinite(budget):
                rollup_timing["rebuild_budget_s"] = round(max(0, budget), 3)
        except Exception:
            pass
        try:
            result["rollups"] = rollup.rebuild_many(
                ledger, rebuild_ids, deadline=rollup_deadline, source_changed=source_changed,
                source_unknown=source_unknown, source_unknown_reasons=source_unknown_reasons,
                cfg=cfg, timings=rollup_timing)
        finally:
            try:
                elapsed = time.monotonic() - rebuild_start
                if math.isfinite(elapsed):
                    rollup_timing["rebuild_s"] = round(max(0, elapsed), 3)
            except Exception:
                pass  # Keep the partial counts and the original rebuild outcome.
        if source_changed:
            result["rollup_source_changed"] = len(source_changed)
            result["errors"].append("rollup_source_changed")
        if source_unknown:
            result["rollup_source_unknown"] = len(source_unknown)
            if (not set(source_unknown_reasons) <= {"deadline", "source_unverified"}
                    or any(type(count) is not int or count <= 0
                           for count in source_unknown_reasons.values())
                    or sum(source_unknown_reasons.values()) != len(source_unknown)):
                source_unknown_reasons = {"source_unverified": len(source_unknown)}
            result["rollup_source_unknown_reasons"] = source_unknown_reasons
            if source_unknown_reasons == {"deadline": len(source_unknown)}:
                _defer_stage(result, "rollup_rebuild")
            else:
                result["errors"].append("rollup: source_unknown")
    except Exception as e:
        result["errors"].append(f"rollup: {type(e).__name__}")
    finally:
        if rollup_timing:
            result["rollup_timing"] = rollup_timing


def _drain_may_wait(now, localtime=time.localtime) -> bool:
    """Whether wall-clock ``now`` is within ``rival_start_s`` of a durable drain slot.

    The slots come from scheduled_jobs; a missing job or a schedule it cannot place
    on the clock raises. This looks only at scheduled times. The standalone host
    can also start a drain later after an overrun or while catching up a slot
    deferred for a collection."""
    import scheduled_jobs
    [schedule] = [cron for name, cron, _script in scheduled_jobs.CRON_JOBS if name == "MCS durable drain"]
    entries = scheduled_jobs.calendar_entries(schedule)
    if not entries or not all(0 <= entry.get("Hour", 0) < 24 and 0 <= entry.get("Minute", 0) < 60
                              for entry in entries):
        raise ValueError("drain_schedule_invalid")
    slot = scheduled_jobs.latest_calendar_slots(
        [("drain", entries)], int(now // 60), int(rival_start_s // 60), localtime).get("drain")
    return slot is not None and now - slot <= rival_start_s


def _rival_may_wait(deadline) -> bool:
    """Whether a run_check started with this run may still be waiting for the lock."""
    try:
        return _drain_may_wait(time.time())
    except Exception:
        # Unknown slots: assume one started together with this run.
        return time.monotonic() - (deadline - RUN_DEADLINE_S) < rival_start_s


def _yield_run_lock(ledger, result, run_lock_fd, deadline, work_deadline) -> bool:
    """Let waiting writers save between two derive substages; True when the lock was released.

    Losing the lock ends the run without delivery or health, so a window opens only when
    another holder is unlikely to cost it: a jobs-only run_check started by its schedule
    has given up waiting, and the whole bounded reacquire still fits before the work
    deadline. A holder that keeps the lock past that bound (a drain started off its
    schedule, say) still ends this run, as in the model-call and snapshot windows.
    RunLockLost passes to run_check unchanged. The caller reads anything that must
    match the ledger after this returns."""
    if (run_lock_fd is None or _rival_may_wait(deadline)
            or work_deadline - time.monotonic() < lock_yield_s + writer_lock.RUN_LOCK_REACQUIRE_S):
        return False
    with _lock_window(result, deadline, ledger.db, run_lock_fd, deadline=work_deadline, voluntary=True):
        time.sleep(lock_yield_s)
    return True


def stage_derive(ledger, result, deadline, cfg=None,
                 llm_budget_cap: float = 90, run_lock_fd=None, finish_deadline=None):
    """Run bounded rule/LLM extraction, medication mapping, rollups and signals.

    The rule pass supplies pattern-based hints before LLM extraction.
    Each phase leaves time for downstream clinical work. Medication
    mapping walks the ledger by a resumable cursor before rollups and signals.
    The LLM pass also mints extract_v1 when the rule pass has not.
    With ``run_lock_fd`` the run lock is yielded briefly between substages,
    never between an input fingerprint and the reads it certifies."""
    def transaction_pending():
        _require_closed_transaction(ledger, result)

    transaction_pending()
    # Keep the existing run cap and verification policy. Derived work yields
    # early enough for size-based snapshot validation (unless this run's
    # publish is held by the interval) and the existing tail.
    with _stage_timer(result, "derive_work_deadline", deadline):
        work_deadline = _optional_work_deadline(ledger, result, deadline, finish_deadline)
    try:
        import extract
        import upgrade_scope
        # Leave a fair share for medication mapping, rollups and signals.
        rule_deadline = time.monotonic() + max(0, work_deadline - time.monotonic()) / 2
        # The host extract.upgrade_scope, read as the LLM selection reads it,
        # keeps a closed scope's earlier rule versions; open passes "" (query unchanged).
        with _stage_timer(result, "derive_rule_scope", work_deadline):
            rule_scope = upgrade_scope.selection_sql(upgrade_scope.live(), "rule")
        ex = _run_stage(result, "derive_rules", work_deadline,
                        lambda: extract.run_pending(ledger, deadline=rule_deadline, scope_sql=rule_scope),
                        required=True)
        result["extracted"] = ex["done"]
        result["extracted_pids"] = ex["pids"]
        if ex.get("reconcile_error") is not None:
            result["errors"].append("intervention_reconcile_failed")
    except Exception as e:
        result["errors"].append(f"extract: {type(e).__name__}")

    transaction_pending()
    _yield_run_lock(ledger, result, run_lock_fd, deadline, work_deadline)
    with _stage_timer(result, "derive_llm", work_deadline):
        _derive_realtime_llm(ledger, result, deadline, work_deadline, cfg, llm_budget_cap, run_lock_fd)

    transaction_pending()
    import derive_inputs
    with _stage_timer(result, "derive_input_fingerprint", work_deadline):
        input_fingerprint = derive_inputs.fingerprint(ledger.db)
    try:
        import drug_map
        with _stage_timer(result, "derive_medication_setup", work_deadline):
            dictionary, error = drug_map.configured(cfg)
            invalid = error is not None
            if invalid:
                result["errors"].append(f"drug_map: {error}")
            generation = _med_derive_generation(dictionary)
            progress = drug_map.read_annotation_progress(ledger.db)
            state_id, med_state = _read_med_derive_state(ledger.db)
            progress_complete = progress is None or (
                not progress.get("invalid") and progress.get("cursor") == 0
                and progress.get("dictionary") == generation)
            med_state_valid = (
                med_state is not None and progress_complete
                and med_state.get("generation") == generation
                and med_state.get("input_fingerprint") == input_fingerprint)
            # A resumed walk can only certify the input at the start of its cycle.
            starts_cycle = drug_map.resume_cursor(progress, generation) == 0
            cycle_fingerprint = (
                input_fingerprint if starts_cycle else
                med_state.get("cycle_fingerprint")
                if med_state is not None and med_state.get("generation") == generation
                else None)
        map_start = time.monotonic()
        map_budget = max(0, work_deadline - map_start) / 3

        def derive_medications():
            if med_state_valid:
                return {"status": ("invalid" if invalid else
                                   "ok" if generation is not None else "unavailable"),
                        "done": 0, "pids": [], "skipped": "unchanged"}
            derived = drug_map.derive(
                ledger, dictionary, deadline=map_start + map_budget)
            status = derived.get("status")
            if generation is not None and (
                    status == "ok" or (status == "partial" and starts_cycle)):
                with ledger.db:
                    _write_med_derive_state(
                        ledger.db, state_id, generation,
                        completed=cycle_fingerprint if status == "ok" else None,
                        cycle=None if status == "ok" else cycle_fingerprint,
                        now=time.time())
            return derived

        result["drug_map"] = _run_stage(
            result, "derive_medications", work_deadline,
            derive_medications, required=True)
        if invalid:
            result["drug_map"]["status"] = "invalid"
        elif result["drug_map"]["status"] == "partial":
            # A cursor stall requires time allocated to this scan.
            if map_budget == 0 or result["drug_map"].get("progressed"):
                _defer_stage(result, "derive_medications")
            else:
                result["errors"].append("drug_map: no_progress")
    except Exception as e:
        result["errors"].append(f"drug_map: {type(e).__name__}")

    transaction_pending()
    yielded = _yield_run_lock(ledger, result, run_lock_fd, deadline, work_deadline)
    with _stage_timer(result, "derive_rollup", work_deadline):
        _derive_rollups(ledger, result, work_deadline, cfg)

    transaction_pending()
    yielded = _yield_run_lock(ledger, result, run_lock_fd, deadline, work_deadline) or yielded
    # prospective review candidates — lifecycle-persisted signal_v1
    # artifacts; notify intents only when config signals.notify is set
    try:
        import mcs_signals
        with _stage_timer(result, "derive_signals", work_deadline):
            # After a window the evaluation takes its own fingerprint, of the inputs it
            # reads: the older one would make the next run evaluate them all again.
            result["signals"] = mcs_signals.evaluate(
                ledger, cfg or load_config(CONF_PATH), deadline=work_deadline,
                scheduled=True, input_fingerprint=None if yielded else input_fingerprint)
        result["errors"].extend(
            f"signals: {e}" for e in result["signals"].get("errors") or [])
        if result["signals"].get("detectors_deferred"):
            _defer_stage(result, "signals")
    except Exception as e:
        result["errors"].append(f"signals: {type(e).__name__}")
    transaction_pending()
    _yield_run_lock(ledger, result, run_lock_fd, deadline, work_deadline)
    try:
        import followup_items
        _sync_derived_view(ledger.db, result, work_deadline, "followup_items", followup_items.sync, cfg or {})
    except Exception as e:
        result["errors"].append(f"followup_items: {type(e).__name__}")
    transaction_pending()
    try:
        import patient_day_marks
        _sync_derived_view(ledger.db, result, work_deadline, "patient_day_marks", patient_day_marks.sync)
    except Exception as e:
        result["errors"].append(f"patient_day_marks: {type(e).__name__}")
    transaction_pending()
    try:
        path, names, skipped = _homecare_cooperation_target(cfg or {})
        if skipped:
            result["homecare_cooperation"] = {"skipped": skipped}
        else:
            _derive_homecare_cooperation(ledger, result, work_deadline, path, names)
    except Exception as e:
        result["errors"].append(f"homecare_cooperation: {type(e).__name__}")
    transaction_pending()
