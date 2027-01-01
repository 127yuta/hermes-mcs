"""Run a claimed patient context unit's lane work: the overview, a source scan or a source audit."""
from contextlib import contextmanager
import json
import os
import cloud_send_admission
import semantic_policy
import patient_context_artifacts as context_artifacts
from mcs_util import safe_error_code
from inference_version import current_meta_pred
import patient_context_plan as context_plan
import patient_context_migration as migration
import patient_context_quota as context_quota
import patient_context_selection as context_selection
import mcs_queries as context_queries
import patient_context_refresh_state
import patient_context_quality_receipts
import patient_context_refresh_sources
import patient_context_refresh_readiness
import patient_context_quality_controller
from patient_context_refresh_selection import _generation_input
from patient_context_refresh_save import _save_daily_scan_wait
from patient_context_refresh_unit import _quality_unavailable_detail


def _quality_detail_field(code, deferred_reason, *, failure, child_wait):
    """The ``quality_detail`` a pass result carries: only for a quality deferral, never for a failure or a child wait."""
    if (code is None or failure or child_wait or not deferred_reason
            or not deferred_reason.startswith((patient_context_refresh_state.SUMMARY_QUALITY,
                                               patient_context_refresh_state.SOURCE_QUALITY))):
        return {}
    return {"quality_detail": patient_context_refresh_state.bounded_quality_detail(code)}


def _work_unit(u):
    """Run the unit's work for its lane; a deferral or a failure of that work is kept on the unit.

    Returns the pass's result when the pass ends without a save, else None."""
    try:
        if u.lane == "A":
            _work_overview(u)
        else:
            stopped = _work_sources(u)
            if stopped is not None:
                return stopped
    except cloud_send_admission.CloudObservationIncomplete:
        # The unit may still own a paid answer. Even creating its provider
        # can encounter unverified history, before there is a send to guard.
        u.deferred_reason = "patient_context_readiness_unverified"
    except patient_context_refresh_state.Deferred as exc:
        u.deferred_reason = str(exc) or "patient_context_waiting"
        if (u.generation_claim is not None and not u.generation_decision['resume'] and not u.generation_quality
                and not u.generation_uncertain and not u.generation_contacted and (u.deferred_reason in (
                    'patient_context_capacity_or_deadline', 'patient_context_admission_deferred', 'patient_context_turn_busy',
                    'patient_context_endpoint_unsent', 'patient_context_local_capacity')
                    or u.deferred_reason.startswith('patient_context_cloud_deferred:'))
                and (u.provider is None or not u.provider.possibly_sent)):
            u.return_generation('unsent', proven_unsent=True)
        u.discard_if_changed()
    except migration.EvidenceLost:
        u.failure = "patient_context_migration_evidence_lost"
    except (ValueError, TypeError, KeyError, TimeoutError) as exc:
        u.failure = safe_error_code(exc)
        if (u.failure == "patient_context_incomplete_response" and u.lane == "B"
                and not u.rescan and u.mode == "off" and not u.cloud_requested):
            # Keep the public code. Only these fixed local causes can reach the retry record.
            reason = getattr(exc, "local_scan_reason", None)
            u.scan_failure_reason = (reason if type(reason) is str and reason in (
                "local_transport", "local_server", "local_protocol", "local_rejected", "local_rate_limit")
                else "local_incomplete")
    if u.result is None and u.failure is None and u.deferred_reason is None:
        return {"status": "deferred", "done": 0}
    if patient_context_refresh_state.time.monotonic() >= u.deadline or not u.admit():
        u.discard_if_changed()
        # the gate of a quality deferral this pass ran into still reports (observation only)
        return {"status": "deferred", "done": 0, **_quality_detail_field(
            u.quality_detail, u.deferred_reason, failure=u.failure, child_wait=u.repair_waits)}
    return None


def _work_overview(u):
    """Lane A: build the patient's overview from the scanned facts, reusing a current one and auditing it when required."""
    ledger, cfg, pid, snapshot, meta, workday_id, now = u.ledger, u.cfg, u.pid, u.snapshot, u.meta, u.workday_id, u.now
    u.progress = patient_context_refresh_readiness._reopened(u.progress, cfg)
    generation_plan, quality_required = u.generation_plan, u.quality_required
    u.cloud_wait_unit = patient_context_refresh_readiness._overview_wait_unit(snapshot, u.frozen_scan_sig)
    u.guard_summary_sources()
    if u.migration:
        _upgrade_publication(u)
        return
    if patient_context_quality_receipts._summary_quality_failure_recorded(ledger.db, pid):
        borrowed = ledger.db.in_transaction
        if not borrowed:
            ledger.db.execute("BEGIN")
        try:
            facts, total, projected, u.summary_input_key = patient_context_refresh_sources._summary_quality_input_keys(
                ledger.db, pid, cfg, snapshot, workday_id)
        finally:
            if not borrowed:
                ledger.db.rollback()
    else:
        facts, total, projected = patient_context_refresh_sources._all_facts(
            ledger.db, pid, snapshot, workday_id, projected=True, cfg=cfg)
        u.summary_input_key = None
    u.facts = facts
    old, old_meta = patient_context_refresh_state._latest(ledger.db, patient_context_refresh_state.KIND, pid)
    overview_bound = patient_context_refresh_readiness._overview_input_matches(ledger.db, pid, cfg, old_meta, snapshot)
    route_consistent = False
    reuse_route = None
    changed = patient_context_refresh_state._facts_sig(facts)
    if generation_plan is None or generation_plan['input_key'] != _generation_input(snapshot, facts):
        raise patient_context_refresh_state.Deferred('patient_context_source_changed')
    summary_scans = patient_context_refresh_sources._current_scans(
        ledger.db, pid, snapshot["sources"], snapshot["route"], cfg=cfg)
    cloud_sources_ready = all(scan.get("_provider_contract") for scan in summary_scans.values())
    # A finished overview (quality-checked, input unchanged) is evidence on its own
    # provenance: a settings-only backend, model or profile change never reprocesses
    # it. The backend comparison still governs unfinished work and local replacement.
    finished_overview = bool(old and old_meta.get("summary_checked") is True
                             and patient_context_refresh_readiness._publication_route(cfg, old_meta) is not None)
    same_backend = (not facts or u.mode != "on" or old_meta.get("local_fallback") is True
                    or old_meta.get("provider") == snapshot["route"]["provider"]
                    or finished_overview
                    or not cloud_sources_ready and not old_meta.get("provider"))
    if old and overview_bound and same_backend:
        route_consistent = patient_context_refresh_readiness._overview_route_consistent(
            ledger.db, pid, cfg, old_meta)
        if route_consistent:
            reuse_route = patient_context_refresh_readiness._snapshot_reuse_route(cfg, old_meta, snapshot)
    same = (reuse_route is not None and patient_context_refresh_sources._reusable_summary(
        ledger.db, pid, old, old_meta, snapshot, changed, scan_sig=u.frozen_scan_sig))
    quality_snapshot = patient_context_refresh_readiness._overview_quality_snapshot(cfg, old_meta, snapshot, same)
    reused_input_key = None
    if quality_snapshot is not snapshot and patient_context_quality_receipts._summary_quality_failure_recorded(ledger.db, pid):
        borrowed = ledger.db.in_transaction
        if not borrowed:
            ledger.db.execute("BEGIN")
        try:
            _, _, _, reused_input_key = patient_context_refresh_sources._summary_quality_input_keys(
                ledger.db, pid, cfg, quality_snapshot, workday_id)
        finally:
            if not borrowed:
                ledger.db.rollback()
    restore_pass = generation_plan.get("restore_pass")
    if (same and restore_pass is None and old_meta.get("provider") is not None and snapshot["route"].get("provider") is None
            and reused_input_key is not None
            and patient_context_quality_receipts._summary_prior_quality_failure(
                ledger.db, pid, reused_input_key)):
        # A mode switch does not reuse an unaudited cloud overview whose own input failed: grow it locally instead.
        same = False
        quality_snapshot = snapshot
    elif reused_input_key is not None:
        u.summary_input_key = reused_input_key
    u.quality_required = patient_context_quality_receipts._summary_quality_required(
        ledger.db, pid, quality_snapshot, u.summary_input_key)
    quality_required = u.quality_required
    if same:
        if old_meta.get('local_fallback') is True:
            payload, _, _, _ = context_selection.summary_input(facts, snapshot['source_sig'])
            # The kept overview is itself the local replacement of its cloud unit.
            kept = u.cloud_stop(("pre_send", "local_pinned"), False, u.cloud_history('summary', None, None))
            u.guard_local_input('summary', None, json.dumps(payload, ensure_ascii=False), allow=kept[2])
        u.saved_route(old_meta)
        meta["source_sig"] = quality_snapshot["source_sig"]
        for key in ("quality_repair_ref", "cloud_receipts"):
            if key in old_meta:
                meta[key] = old_meta[key]
    if restore_pass is not None:
        # A receipt-only claim cannot turn into generation or a fresh question.
        if not same or not quality_required or old_meta.get("quality_audit_key") != restore_pass:
            raise patient_context_refresh_state.Deferred("patient_context_source_changed")
        if "generation_input_key" in old_meta:
            meta["generation_input_key"] = old_meta["generation_input_key"]
    elif facts and not same or quality_required:
        generation_plan['needed'] = True
        if facts and not same:
            u.cloud_wait()
        u.begin_generation()
    if same and quality_required:
        u.generation_quality = True
        try:
            u.quality_route = quality_snapshot["route"]
            quality_status, quality_result = u.quality_step(
                ledger, pid, cfg, workday_id, old, u.deadline, u.generation_admit, base_meta=old_meta,
                quality_route=u.quality_route, **({"restore_pass": restore_pass} if restore_pass is not None else {}))
            repaired = None
            if quality_status == "candidate":
                if quality_result.get("repair_ref") is not None:
                    meta["quality_repair_ref"] = quality_result["repair_ref"]
                by_id = {fact["id"]: fact for fact in quality_result["facts"]}
                chosen = [by_id[fid] for fid in quality_result["fact_ids"]]
                chosen_ids = {fact["id"] for fact in chosen}
                selected_facts = (chosen + [fact for fact in facts if fact["id"] not in chosen_ids])[:context_selection.MAX_FACTS]
                repaired = {**old, "facts": selected_facts, "facts_sig": patient_context_refresh_state._facts_sig(selected_facts),
                    "summary": [{"text": context_selection.summary_text(fact), "fact_ids": [fact["id"]]}
                                for fact in chosen],
                    "temporal_view": {key: quality_result["state"][key] for key in ("groups", "relations")},
                    "facts_total": len(quality_result["facts"]),
                    "truncated": len(quality_result["facts"]) > len(selected_facts)}
                quality_status, quality_result = u.quality_step(
                    ledger, pid, cfg, workday_id, repaired, u.deadline, u.generation_admit, base_doc=old, base_meta=old_meta,
                    quality_route=u.quality_route)
        except (patient_context_refresh_state.Deferred, ValueError, RuntimeError) as exc:
            raise patient_context_refresh_state.Deferred(
                "summary_quality_unavailable:" + (_quality_unavailable_detail(exc) or type(exc).__name__)) from None
        if quality_status not in ("passed", "skipped"):
            transient_unknown = False
            if quality_status == "unknown" and isinstance(quality_result, dict) and "fact_ids" in quality_result:
                import semantic_runtime
                try:
                    transient_unknown = semantic_runtime.patient_summary_request_problem(
                        ledger.db, pid, quality_result, quality_result["fact_ids"]) is None
                except (ValueError, KeyError, TypeError):
                    transient_unknown = False
            u._summary_quality_transient_unknown = transient_unknown
            if patient_context_refresh_state.quality_unsettled(quality_status) and not transient_unknown:
                # Read outside the run lock from the rows this unit read; the save's input recheck
                # proves the scan rows, the overview row and the source signature unchanged. The next
                # selection compares the key on its live route, not on a resumed overview's sender.
                u.summary_quality_key = patient_context_refresh_sources._summary_quality_state_key(
                    cfg, {**snapshot, "source_sig": u.selected_source_sig}, summary_scans, (old, old_meta),
                    quality_status, u.workday_id, db=ledger.db, pid=pid)
            raise patient_context_refresh_state.Deferred("summary_quality_" + quality_status)
        u.quality_keys = quality_result.pop("_keys")
        u.quality_skipped = quality_status == "skipped"
        quality_result.pop("_skip_reason", None)
        u.quality_identity = quality_result
        if repaired is not None:
            facts, total = repaired["facts"], repaired["facts_total"]
            u.facts = facts
            changed = repaired["facts_sig"]
            projected = repaired["temporal_view"]
        quality_policy, problems = semantic_policy.runtime_config(cfg)
        if problems or not patient_context_quality_receipts._quality_scope_allowed(ledger.db, pid, cfg, snapshot["sources"]):
            raise patient_context_refresh_state.Deferred("summary_quality_promotion")
        meta["quality_audit_key"] = u.quality_identity["audit_key"]
        if u.quality_skipped:
            meta["quality_audit_status"] = "SKIPPED"
        else:
            meta.pop("quality_audit_status", None)
        meta["quality_schedule_key"] = patient_context_refresh_state._quality_schedule_key(
            cfg, u.quality_identity["assessment"])
    if not facts:
        u.local_route()
    summary = (repaired["summary"] if same and quality_required and repaired is not None
               else old["summary"] if same else [] if not facts else u.infer(
        lambda backend, reset, metrics=None, comparison=False, local_guard=None: patient_context_quality_controller._summary(
            cfg, facts, u.deadline,
            u.generation_admit if backend else lambda: u.local_admit() and u.generation_admit(),
            source_sig=snapshot["source_sig"], local_guard=local_guard, **({"provider": backend} if backend else {}),
            **({"metrics": metrics} if metrics is not None else {})),
        unit_key="summary"))
    meta["scan_backends"] = sorted({
        (scan.get("_provider_contract") or {}).get("backend", "local")
        for scan in summary_scans.values()})
    u.result = {"version": 1, "facts": facts, "facts_sig": changed, "summary": summary,
                "temporal_view": {key: projected[key] for key in ("groups", "relations")},
                "facts_total": total, "truncated": total > len(facts),
                "as_of": now, "generated_at": old.get("generated_at", now) if same else now,
                "source_sig": quality_snapshot["source_sig"] if same else snapshot["source_sig"],
                "coverage": patient_context_refresh_sources._coverage(
                    ledger.db, pid, snapshot["sources"], snapshot["route"], facts, cfg=cfg)}


def _verified_generation(u, original, old, meta, facts):
    """Prove the named slot belongs to this edition, before any new model call.

    A local quality turn can finish a previously paid cloud draft. In that
    case only the producer of the slot changes, never the signed source set.
    A repair may have selected a different order after the original claim.
    """
    key = meta.get("generation_input_key")
    if key is None:
        return not old["facts"] and not meta.get("quality_audit_key")
    if not context_quota.completed_input(u.ledger.db, u.pid, key, now=u.now):
        return False
    inputs = [old["facts"]]
    if meta.get("quality_repair_ref"):
        inputs.append(facts)
    if any(key == _generation_input(original, selected) for selected in inputs):
        return True
    if not (original["route"]["provider"] and meta.get("quality_audit_key")):
        return False
    local = patient_context_refresh_sources._on_provider(original, None)
    return any(key == _generation_input(local, selected) for selected in inputs)


def _upgrade_publication(u):
    """Re-derive from the pinned originals. A previous overview is a check, never a model input."""
    db, pid, cfg = u.ledger.db, u.pid, u.cfg
    previous, old, meta = patient_context_refresh_state._shown_row(db, pid)
    if previous != u.generation_plan["previous_id"]:
        raise patient_context_refresh_state.Deferred("patient_context_source_changed")
    pinned = patient_context_refresh_readiness._publication_route(cfg, meta)
    if pinned is None:
        raise patient_context_refresh_state.Deferred("patient_context_readiness_unverified")
    original = patient_context_refresh_sources._snapshot(
        db, pid, cfg, route=pinned, source_keys=meta.get("source_scope"))
    if (original["source_sig"] != meta.get("source_sig")
            or original["_signed"] != u.snapshot["_signed"]
            or not patient_context_refresh_sources._full_coverage(original)
            or not patient_context_refresh_readiness._migration_visible(db, pid, cfg, old, meta)):
        raise patient_context_refresh_state.Deferred("patient_context_readiness_unverified")
    audited = bool(meta.get("quality_audit_key"))
    workday = meta.get("workday_id") or meta.get("night_id")
    facts, total, projection, all_facts, full_projection = patient_context_refresh_sources._all_facts(
        db, pid, original, workday, include_all=True, cfg=cfg)
    if not _verified_generation(u, original, old, meta, facts):
        raise patient_context_refresh_state.Deferred("patient_context_generation_unverified")
    if audited and meta.get("quality_repair_ref"):
        facts, total, projection = all_facts, len(all_facts), full_projection
    # In a repaired summary the approved selection may have its own order. Never
    # substitute an equally sized set or a quote from a different original.
    if total != old.get("facts_total") or (not audited and len(facts) != len(old["facts"])):
        raise migration.EvidenceLost
    verified = migration.projected_facts(old["facts"], facts)
    u.facts = verified
    u.meta = dict(meta)
    if u.generation_plan.get("verified_schedule"):
        u.meta["quality_schedule_key"] = u.generation_plan["verified_schedule"]
    generated = old["generated_at"]
    if u.migration == "regenerate":
        if audited or meta.get("provider") or not u.local_admit():
            raise patient_context_refresh_state.Deferred("patient_context_local_capacity")
        u.begin_generation()
        summary = patient_context_quality_controller._summary(
            cfg, verified, u.deadline, lambda: u.local_admit() and u.generation_admit(),
            source_sig=original["source_sig"],
            local_guard=lambda prompt: u.guard_local_input("summary", None, prompt, allow=False))
        if not migration.retains_citations(old["summary"], summary):
            raise migration.EvidenceLost
        generated = u.now
    else:
        by_id = {fact["id"]: fact for fact in verified}
        summary = [{"text": context_selection.summary_text(by_id[item["fact_ids"][0]]),
                    "fact_ids": item["fact_ids"]} for item in old["summary"]]
    u.result = {**old, "facts": verified, "facts_sig": patient_context_refresh_state._facts_sig(verified),
                "temporal_view": {key: projection[key] for key in ("groups", "relations")},
                "summary": summary, "generated_at": generated,
                "as_of": u.now if u.migration == "regenerate" else old["as_of"]}


def _new_rescan_checkpoint(active, cfg):
    """The first hidden checkpoint of a rescan, bound to the active scan it tries to improve."""
    return {"cursor": 0, "complete": False, "audited": False, "rescan_state": "scanning",
            "base_chunks_sig": active.get("_chunks_sig"),
            "base_dropped": patient_context_refresh_sources._scan_dropped(active),
            "source_occurrence_version": 1, "source_occurrence": active.get("source_occurrence"),
            "checks": patient_context_refresh_state._checks(),
            "retry_generation": patient_context_refresh_state.RETRY_GENERATION,
            "retry_model": patient_context_refresh_state.local_llm.resolve(cfg)[1]}


def _work_sources(u):
    """Lanes B/C: choose the first source due for the lane and bind the unit to it, then scan or audit it.

    Returns the pass's result when the chosen source is gone, else None."""
    ledger, cfg, pid, lane, snapshot, meta = u.ledger, u.cfg, u.pid, u.lane, u.snapshot, u.meta
    scans = patient_context_refresh_sources._current_scans(ledger.db, pid, snapshot["sources"], snapshot["route"], cfg=cfg)
    usable_sources = [candidate for candidate in snapshot["sources"] if context_plan.source_usable(candidate)]
    rescan_targets = snapshot.get("_rescan_targets") or {}
    # Sources whose request was refused before sending and still waits: the next one is taken instead.
    waiting = snapshot.get("_cloud_waiting") or frozenset()
    entries = []
    for index, candidate in enumerate(usable_sources):
        key = context_plan.source_key(candidate)
        stored = scans.get(key, {})
        if lane == "C":
            ordinary = patient_context_refresh_readiness._audit_due(snapshot, key, stored, u.now, cfg)
        else:
            cloud_pending = patient_context_refresh_readiness._needs_cloud_scan(stored, u.mode == "on")
            ordinary = ((not stored.get("complete") or cloud_pending) and key not in waiting
                        and patient_context_refresh_readiness._ready({} if cloud_pending else stored, u.now, cfg))
        reopened = bool(stored.get("failure") and patient_context_refresh_readiness._retry_signal_changed(stored, cfg))
        if lane != 'B':
            source_order = index
        elif candidate.get('source') == 'karte_summary':
            source_order = (1, 0, index)
        else:
            source_order = (0, -(candidate.get('parent_message_id') or candidate.get('message_id') or 0), index)
        if ordinary:
            entries.append((0 if reopened else 1, source_order, candidate, stored, None))
            continue
        due = rescan_targets.get(key)
        if due is not None and due["lane"] == lane:
            entries.append((2, source_order, candidate, stored, due))
    for _, _, candidate, stored, due in sorted(entries):
        meta["source_sig"] = context_plan.source_signature(candidate)
        meta["original_source_sig"] = context_plan.original_source_signature(candidate)
        meta["source_key"] = context_plan.source_key(candidate)
        # Bind the candidate and its stored row before the hydrate: a failure
        # reading the body still backs off this source (the save needs both).
        u.saved, u.source = patient_context_refresh_readiness._reopened(stored, cfg), candidate
        u.source = next(context_queries.patient_context_sources(
            ledger.db, pid, mid=context_plan.source_key(candidate), cfg=cfg), None)
        if u.source is None:
            return {"status": "source_changed", "done": 0}
        # The request and its checkpoint name the hydrated input actually scanned. A
        # summary proof can become visible between the shallow selection read and this
        # row's hydrate; signing the shallow row would make the paid request and the
        # checkpoint of the same prompt disagree.
        meta["source_sig"] = context_plan.source_signature(u.source)
        u.selected_source = u.source
        u.selected_occurrence = patient_context_refresh_sources._source_occurrence(ledger.db, pid, u.source)
        u.cloud_wait_unit = patient_context_refresh_readiness._scan_wait_unit(candidate, rescan=due is not None)
        if due is not None:
            hidden = due.get("hidden")
            u.frozen_rescan_sig = patient_context_refresh_sources._rescan_sig(
                ledger.db, pid, context_plan.source_key(candidate))
            # A hold or a change to hidden chunks between selection and this
            # save fence is invisible to the active scan signature.
            if hidden and hidden.get("rescan_state") == "failed":
                if (hidden.get("source_occurrence") != u.selected_occurrence
                        or patient_context_refresh_readiness._rescan_due(
                            ledger.db, pid, cfg, u.source, stored, snapshot["route"], now=u.now) != due):
                    return {"status": "source_changed", "done": 0}
            u.rescan = True
            u.rescan_restart = due.get("restart") is True
            u.rescan_signal_key = patient_context_refresh_state._rescan_signal(cfg)
            u.saved = (_new_rescan_checkpoint(stored, cfg) if hidden is None or u.rescan_restart
                       else {key: value for key, value in hidden.items() if key != "_artifact_id"})
        if lane == "B":
            return _work_scan(u)
        _work_audit(u)
        break
    return None


def _bind_occurrence(saved, occurrence):
    """The scan checkpoint ``saved`` bound to the source occurrence it continues.

    A legacy partial checkpoint starts the new storage occurrence at zero; retained legacy
    chunks are not lost."""
    if saved.get("source_occurrence_version") != 1:
        saved = {key:value for key,value in saved.items()
                 if key.startswith("_") or key in ("checks", "retry_generation", "retry_model")}
    saved.update(source_occurrence_version=1, source_occurrence=occurrence)
    return saved


def _next_unit_plan(u, source, saved, occurrence):
    """The span, key and locality of the unit a scan of ``source`` from checkpoint ``saved`` writes next.

    That is the route's fresh unit, or the local unit of a source that already continues
    locally under a cloud route (its replaced cloud units keep their own keys)."""
    route = u.snapshot["route"]
    planned, planned_cursor, _, _ = context_plan.scan_plan(source, saved)
    planned_span = [sum(map(len, planned[:planned_cursor])), sum(map(len, planned[:planned_cursor + 1]))]
    local_unit = not route["provider"] or saved.get("_source_meta", {}).get("local_fallback") is True
    unit_key = patient_context_refresh_state._unit_key(u.meta["source_sig"], planned_span, u.meta["contract"],
        route["provider"], route["local_model"] if local_unit else None, occurrence)
    return planned_span, unit_key, local_unit


def _stale_local_chunk_ids(db, pid, source, saved, route, occurrence, planned_span, unit_key):
    """Live local CHUNK artifact ids that cannot belong to the valid prefix before ``planned_span``.

    Includes any row of ``unit_key`` as well as stale local chunks for the same source,
    signature, contract, occurrence and local backend binding that overlap/lie past the
    checkpoint or belong to a malformed/incomplete shard set. Paid cloud chunks
    (``provider`` present) are never selected."""
    key = context_plan.source_key(source)
    source_sig = context_plan.source_signature(source)
    body_size = source.get("body_length", 0)
    expected_binding = saved.get("_binding")
    if expected_binding is None:
        local_prov = {"backend": "local", "model": route["local_model"], "profile": None}
        expected_binding = context_artifacts.backend_binding({
            "contract": route["contract"],
            "provider": None,
            "route_provider": route["provider"] if saved.get("_source_meta", {}).get("local_fallback") is True else None,
            "provenance": local_prov,
        })
    occ_digest = patient_context_refresh_state._digest(occurrence)
    stale = set()
    units = {}
    rows = db.execute(
        "SELECT artifact_id,content,meta FROM artifacts WHERE kind=? AND project_id=? AND "
        + current_meta_pred("meta", target=patient_context_refresh_state.CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_type(meta,'$.provider') IS NULL "
        "AND COALESCE(json_extract(meta,'$.invalidated'),0)=0 ELSE 0 END ORDER BY artifact_id",
        (patient_context_refresh_state.CHUNK, pid)).fetchall()
    for artifact_id, raw_content, raw_meta in rows:
        row_meta = patient_context_refresh_state.loads_dict(raw_meta) or {}
        if row_meta.get("unit_key") == unit_key:
            stale.add(artifact_id)
            continue
        if (row_meta.get("source_key") != key or row_meta.get("source_sig") != source_sig
                or row_meta.get("contract") != route["contract"]
                or context_artifacts.backend_binding(row_meta) != expected_binding
                or row_meta.get("source_occurrence_version") != 1
                or patient_context_refresh_state._digest(row_meta.get("source_occurrence")) != occ_digest):
            continue
        doc = patient_context_refresh_state.loads_dict(raw_content)
        span = doc.get("chunk_span") if isinstance(doc, dict) else None
        part = doc.get("part") if isinstance(doc, dict) else None
        count = doc.get("parts") if isinstance(doc, dict) else None
        row_unit = row_meta.get("unit_key")
        valid_span = (isinstance(span, list) and len(span) == 2
                      and all(type(n) is int for n in span) and 0 <= span[0] < span[1] <= body_size)
        valid_part = (isinstance(row_unit, str) and type(part) is int and type(count) is int
                      and 0 <= part < count <= max(1, body_size))
        if not valid_span or not valid_part or span[1] > planned_span[0]:
            stale.add(artifact_id)
            continue
        unit = units.setdefault(row_unit, {"span": span, "count": count, "seen": set(), "ids": [], "valid": True})
        unit["valid"] &= unit["span"] == span and unit["count"] == count and part not in unit["seen"]
        unit["seen"].add(part)
        unit["ids"].append(artifact_id)
    for unit in units.values():
        if not unit["valid"] or len(unit["seen"]) != unit["count"]:
            stale.update(unit["ids"])
    return sorted(stale)


def _retire_stray_local_unit(u, unit_key):
    """Take stale local chunks at or past the checkpoint out of every selection.

    An interrupted fallback that replaced cloud work cannot repeat a stored unit.
    Recheck the checkpoint and cloud reservations under the same lock and transaction
    as retirement. A purely local scan can then resume at its checkpoint."""
    import cloud_request_guard
    ledger, cfg, pid, route = u.ledger, u.cfg, u.pid, u.snapshot["route"]
    if ledger.db.in_transaction:
        return {"status": "deferred", "done": 0, "reason": "transaction_active"}
    fd = patient_context_refresh_state.acquire_run_lock()
    if fd is None:
        return {"status": "deferred", "done": 0, "reason": "run_lock"}
    try:
        ledger.db.execute("BEGIN IMMEDIATE")
        try:
            source = next(context_queries.patient_context_sources(
                ledger.db, pid, mid=context_plan.source_key(u.source), cfg=cfg), None)
            if source is None or context_plan.source_signature(source) != context_plan.source_signature(u.source):
                ledger.db.rollback()
                return {"status": "source_changed", "done": 0}
            stored = patient_context_refresh_sources._current_scans(ledger.db, pid, [source], route, cfg=cfg).get(
                context_plan.source_key(source), {})
            occurrence = patient_context_refresh_sources._source_occurrence(ledger.db, pid, source)
            saved = _bind_occurrence(dict(patient_context_refresh_readiness._reopened(stored, cfg)), occurrence)
            planned_span, current_unit, local_unit = _next_unit_plan(u, source, saved, occurrence)
            if local_unit and current_unit == unit_key:
                stale_ids = _stale_local_chunk_ids(
                    ledger.db, pid, source, saved, route, occurrence, planned_span, unit_key)
                if stale_ids:
                    prior_meta = saved.get("_source_meta", {})
                    if prior_meta.get("local_fallback") is True and cloud_request_guard.unit_reserved(
                            ledger, route="patient_context", project_id=pid, message_id=source["message_id"] or None,
                            unit_key="scan:" + str(context_plan.source_key(source)), source_sig=u.scan_input,
                            sent_only=True):
                        # Keep the hold on the same fallback route so a later pass cannot start over.
                        u.saved_route(prior_meta)
                        raise ValueError("patient_context_original_unit_unverified")
                    placeholders = ",".join("?" for _ in stale_ids)
                    scope = (
                        f"WHERE artifact_id IN ({placeholders}) AND kind=? AND project_id=? AND "
                        + current_meta_pred("meta", target=patient_context_refresh_state.CURRENT_VERSION)
                        + " AND CASE WHEN json_valid(meta) THEN json_type(meta,'$.provider') IS NULL "
                        "AND json_extract(meta,'$.invalidated') IS NOT 1 ELSE 0 END")
                    patient_context_refresh_state._retire_source_tx(
                        ledger.db, pid, scope, (*stale_ids, patient_context_refresh_state.CHUNK, pid))
            ledger.db.commit()
        except BaseException:
            ledger.db.rollback()
            raise
    finally:
        os.close(fd)
    return {"status": "source_changed", "done": 0}


def _retire_stray_rescan_unit(u, unit_key):
    """Retire only hidden rows of a rescan unit whose hidden checkpoint stops before it."""
    ledger, pid = u.ledger, u.pid
    if ledger.db.in_transaction:
        return {"status": "deferred", "done": 0, "reason": "transaction_active"}
    fd = patient_context_refresh_state.acquire_run_lock()
    if fd is None:
        return {"status": "deferred", "done": 0, "reason": "run_lock"}
    try:
        ledger.db.execute("BEGIN IMMEDIATE")
        try:
            ledger.db.execute(
                "UPDATE artifacts SET meta=json_set(meta,'$.invalidated',json('true')) "
                "WHERE kind=? AND project_id=? AND "
                + current_meta_pred("meta", target=patient_context_refresh_state.CURRENT_VERSION)
                + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.unit_key')=? "
                "AND COALESCE(json_extract(meta,'$.rescan_signal_key'),'')=? "
                "AND json_extract(meta,'$.invalidated') IS NOT 1 ELSE 0 END",
                (patient_context_refresh_state.CHUNK_RESCAN, pid, unit_key, u.rescan_signal_key))
            ledger.db.commit()
        except BaseException:
            ledger.db.rollback()
            raise
    finally:
        os.close(fd)
    return {"status": "source_changed", "done": 0}


def _work_scan(u):
    """Lane B: scan the chosen source's next chunk, through the cloud or locally.

    Returns the pass's result when the pass ends before the scan, else None."""
    ledger, cfg, pid, snapshot, meta, workday_id = u.ledger, u.cfg, u.pid, u.snapshot, u.meta, u.workday_id
    source = u.source
    saved = u.saved = _bind_occurrence(u.saved, u.selected_occurrence)
    meta.update(source_occurrence_version=1, source_occurrence=u.selected_occurrence,
                source_binding=u.selected_occurrence["source_binding"])
    u.scan_input = patient_context_refresh_state._cloud_scan_binding(
        meta["source_sig"], meta["contract"], None, u.selected_occurrence)
    planned_span, prior_unit, local_unit = _next_unit_plan(u, source, saved, u.selected_occurrence)
    if u.rescan:
        if ledger.db.execute("SELECT 1 FROM artifacts WHERE kind=? AND project_id=? AND "
                + current_meta_pred("meta", target=patient_context_refresh_state.CURRENT_VERSION)
                + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.unit_key')=? "
                " AND COALESCE(json_extract(meta,'$.rescan_signal_key'),'')=? "
                " AND COALESCE(json_extract(meta,'$.invalidated'),0)=0 END LIMIT 1",
                (patient_context_refresh_state.CHUNK_RESCAN, pid, prior_unit, u.rescan_signal_key)).fetchone():
            return _retire_stray_rescan_unit(u, prior_unit)
    elif local_unit:
        if _stale_local_chunk_ids(
                ledger.db, pid, source, saved, snapshot["route"], u.selected_occurrence, planned_span, prior_unit):
            return _retire_stray_local_unit(u, prior_unit)
    elif ledger.db.execute("SELECT 1 FROM artifacts WHERE kind=? AND project_id=? AND "
            + current_meta_pred("meta", target=patient_context_refresh_state.CURRENT_VERSION)
            + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.unit_key')=? "
            " AND COALESCE(json_extract(meta,'$.invalidated'),0)=0 END LIMIT 1",
            (patient_context_refresh_state.CHUNK, pid, prior_unit)).fetchone():
        # A past equal input is not a new dispatch right. A
        # lost checkpoint cannot infer a completed cursor.
        raise ValueError("patient_context_original_unit_unverified")
    if (not u.rescan and u.mode == "off" and not u.cloud_requested
            and patient_context_refresh_readiness._daily_local_scan_retry(saved, cfg)):
        stopped = _save_daily_scan_wait(u)
        if stopped is not None:
            return stopped
    u.result = u.infer(lambda backend, reset, metrics=None, comparison=False, local_guard=None: patient_context_quality_controller._scan(
        cfg, source, {} if reset else {**saved, "facts": []} if comparison else saved, workday_id, u.deadline,
        u.admit if backend else u.local_admit, local_guard=local_guard, comparison=comparison,
        **({"provider": backend} if backend else {}),
        **({"metrics": metrics} if metrics is not None else {})),
        unit_key="scan:" + str(context_plan.source_key(source)), mid=source["message_id"] or None, saved=saved)
    u.result.update(source_occurrence_version=1, source_occurrence=u.selected_occurrence)
    return None


@contextmanager
def _audit_read(u):
    """A stored row that changes while the audit reads it defers the audit; any other refusal stays its failure."""
    try:
        yield
    except ValueError as exc:
        if str(exc) != "patient_context_artifact_changed":
            raise
        u.result = None
        raise patient_context_refresh_state.Deferred("patient_context_source_changed") from None


def _work_audit(u):
    """Lane C: audit the chosen source's completed scan against its quotations, and its quality when required."""
    ledger, cfg, pid, snapshot, meta, workday_id = u.ledger, u.cfg, u.pid, u.snapshot, u.meta, u.workday_id
    source, saved = u.source, u.saved
    if isinstance(saved.get('_source_meta'), dict):
        prior_meta = saved['_source_meta']
        u.saved_route(prior_meta)
        for key in ('source_binding', 'source_occurrence', 'source_occurrence_version', 'cloud_receipts'):
            if key in prior_meta:
                meta[key] = prior_meta[key]
            else:
                meta.pop(key, None)
    # The audit keeps the scan's own backend identity (copied above).
    result = u.result = {**saved, "audited": True, "audited_chunks_sig": saved["_chunks_sig"]}
    # Reconstruct all quotations, refusing stored polarity or
    # subject rewrites; confidence scores are not evidence.
    audited_ids, rescan_spans = [], []
    with _audit_read(u):
        chunk_rows = (patient_context_refresh_sources._rescan_chunks(ledger.db, pid, source, saved) if u.rescan
                      else patient_context_refresh_sources._source_chunks(ledger.db, pid, source, snapshot["route"], saved))
        for part in chunk_rows:
            if len(context_plan.validated_source_facts(source, part.get("facts"))) != len(part.get("facts", [])):
                raise ValueError("patient_context_audit_mismatch")
            audited_ids.append(part["_artifact_id"])
            if u.rescan:
                rescan_spans.append(part.get("chunk_span"))
        if u.rescan and saved.get("complete") is True and (
                audited_ids != list(saved["_rescan_units"])
                or not context_plan.ranges_complete(rescan_spans, source["body_length"])):
            raise ValueError("patient_context_chunk_proof_invalid")
    result["_audited_chunk_ids"] = audited_ids
    if not (u.cloud_requested or patient_context_quality_receipts._has_prior_quality_failure(ledger.db, pid, purpose='source')):
        for key in ("source_quality_state", "quality_state", "quality_hold_key",
                    "quality_repeats", "quality_reask_at", "quality_refused_sig"):
            result.pop(key, None)
        return
    rescan_key = u.rescan_signal_key if u.rescan else None
    try:
        quality_status, quality_result = u.quality_step(
            ledger, pid, cfg, workday_id, {}, u.deadline, u.admit, source=source,
            source_rescan_key=rescan_key)
        if quality_status == "source_candidate":
            quality_status, quality_result = u.quality_step(
                ledger, pid, cfg, workday_id, {}, u.deadline, u.admit, source=source,
                source_candidate_ref=quality_result, source_rescan_key=rescan_key)
    except (patient_context_refresh_state.Deferred, ValueError, RuntimeError) as exc:
        u.result = None
        raise patient_context_refresh_state.Deferred(
            "source_quality_unavailable:" + (_quality_unavailable_detail(exc) or type(exc).__name__)) from None
    if quality_status not in ("passed", "skipped"):
        u.result = None
        if quality_status in ("unknown", "deferred") and "repair_stopped" in (quality_result or {}):
            # The begun repair cannot be sent and no retry changes that: it waits for a changed
            # input or setting, or for the next day, when a cap or a stop may have ended.
            u.cloud_refusal = quality_result["repair_stopped"] or u.cloud_refusal
            u.source_quality_unknown_held = True
            u.source_quality_reask_at = patient_context_refresh_state.workday_window(
                patient_context_refresh_state.time.time())[1]
        elif quality_status == "unknown" and quality_result is not None:
            import semantic_runtime
            # A competing check already saw an unanswered request. Read its reask time once:
            # the owner can replace the reservation at any point. Without a time, only the
            # owner may hold indefinitely; the competitor must recheck for a late answer.
            try:
                unclaimed = quality_result.get("_unclaimed", False)
                unresolved = unclaimed or semantic_runtime.patient_summary_request_problem(
                    ledger.db, pid, quality_result, quality_result["fact_ids"],
                    purpose="source") is not None
                u.source_quality_reask_at = (semantic_runtime.patient_source_reask_at(
                    ledger.db, pid, quality_result, quality_result["fact_ids"])
                    if unresolved else None)
                u.source_quality_unknown_held = unresolved and (not unclaimed or u.source_quality_reask_at is not None)
                u._source_quality_transient_unknown = not unresolved
            except (ValueError, KeyError, TypeError):
                u.source_quality_unknown_held = False
                u._source_quality_transient_unknown = False
        raise patient_context_refresh_state.Deferred("source_quality_" + quality_status)
    u.source_quality_keys = quality_result.pop("_keys")
    u.source_quality_skipped = quality_status == "skipped"
    quality_result.pop("_skip_reason", None)
    accepted = quality_result.pop("_candidate_ref", None)
    result["audited_chunks_sig"] = quality_result.pop("_source_chunks_sig")
    if accepted is not None:
        result["accepted_candidate_ref"] = accepted
        result["source_occurrence_version"] = 1
        result["source_occurrence"] = patient_context_refresh_sources._source_occurrence(ledger.db, pid, source)
        with _audit_read(u):
            staged = patient_context_refresh_sources._source_repair_chunks(
                ledger.db, pid, source, context_artifacts.quality_binding(saved.get("_source_meta") or snapshot["route"]),
                accepted)
        result["_audited_chunk_ids"] = [part["_artifact_id"] for part in staged]
        result["facts"] = [fact for part in staged for fact in part["facts"]][:context_plan.MAX_SOURCE_FACTS]
        result["_chunks_sig"] = accepted["chunks_sig"]
    u.source_quality_identity = quality_result
    result["source_quality_audit_key"] = u.source_quality_identity["audit_key"]
    if u.source_quality_skipped:
        result["audited"] = False
        result["source_quality_state"] = "skipped"
    else:
        result.pop("source_quality_state", None)
    result.pop("quality_state", None)
    result.pop("quality_hold_key", None)
    result.pop("quality_repeats", None)
    result.pop("quality_reask_at", None)
    result.pop("quality_refused_sig", None)
