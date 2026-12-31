"""Report content-free cloud estimates and apply receipted human controls locally."""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import date, datetime
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace
import uuid

import cloud_budget_cli
import cloud_policy as policy
import cloud_profile_contract
import cloud_usage_record
import cloud_usage_tally
import cloud_provider_cli
import failure_scope
import mcs_util
import provider_registry
import semantic_jev as jev

READ_SECONDS = 5.0
FULL_READ_SECONDS = 300.0   # `--full` (plan, estimate, log, outstanding): a read-only snapshot never blocks the writers
READ_ROWS = 100000
READ_BYTES = 16 * 1024 * 1024
# The local-rebuild dry run's month-tally phase only (Astra c2b-M1-design-r5): about twice the
# month-end estimate (~80k accounting rows, ~280 MiB observed bytes, strings x4), rounded up to an
# ordinary unit. An operating capacity, not a proven maximum or a memory bound. Used once per
# preview; over it the tally stays unverified and the preview partial (tally_budget_exceeded),
# never borrowed from another phase. `--full` gives the same capacity to each section of
# the estimate, because several of them read this month's accounting rows.
TALLY_READ_ROWS = 200000
TALLY_READ_BYTES = 640 * 1024 * 1024
# The local-rebuild history phase re-reads only candidate messages, but their retained
# cloud answers can be large. Keep it separately finite at the same operating capacity as
# the tally; it never borrows the tally phase's counters, and the shared small CLI budget
# is not silently stretched.
REBUILD_HISTORY_READ_ROWS = 200000
REBUILD_HISTORY_READ_BYTES = 640 * 1024 * 1024
# The patient-context reset preview reads this route's retained accounting once and the month's
# accounting of every route once (the usage report), so twice the tally phase. Same kind of
# operating capacity; its values may also exceed the observation reader's 2 MiB length cap.
RESET_READ_ROWS = 2 * TALLY_READ_ROWS
RESET_READ_BYTES = 2 * TALLY_READ_BYTES
RESET_VALUE_BYTES = 64 * 1024 * 1024


class _ReaderLimit(ValueError):
    """A shared observation reader limit was reached."""


def pending_key_presence(root=None):
    """Preview only booleans for keys that init will save, never their values."""
    return {"jev": bool(os.environ.get("TYPESAFE_API_KEY") or jev.api_key(root)),
            **{name: bool(os.environ.get(module.KEY_ENV) or policy.provider_key(name, root))
               for name, module in provider_registry.PROVIDER_MODULES.items()}}


def _settings(cfg, root=None):
    return _selection(cfg, root)[:3]


def _selection(cfg, root=None):
    # an unreadable config arrives as {}: fail closed like the runtime, never auto-enable
    return policy.diagnostic_selection(cfg if cfg else {"cloud_llm": {"mode": "off"}}, root)


def _key_diagnostics(provider, available, root):
    """Report registration separately from the switch. Only the runtime reader establishes availability."""
    if available:
        return {"key_present": True, "provider_enabled": True}, None
    name = "TYPESAFE_API_KEY" if provider == "jev" else provider_registry.PROVIDER_MODULES[provider].KEY_ENV
    problem = mcs_util.private_env_problem(name, root, stored=True)
    enabled = mcs_util.provider_enabled(name, root)
    facts = {"key_present": problem is None, "provider_enabled": enabled}
    if problem not in (None, "env_file_missing", "key_missing"):
        facts["key_problem"] = problem
    if enabled is False:
        return facts, "provider_disabled"
    if enabled is None or problem is None:
        # An unreadable file also hides the switch. A changed file cannot reverse the runtime read.
        return facts, mcs_util.private_env_problem(name, root) or "env_file_unreadable"
    return facts, None


@contextmanager
def _reader(root=None, *, seconds=None):
    path = Path(root or mcs_util.HOME) / "data" / "ledger.db"
    if path.is_symlink() or not path.is_file():
        raise ValueError("ledger_unavailable")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
        deadline = time.monotonic() + (READ_SECONDS if seconds is None else seconds)
        # bounded_row.deadline is the one in force: a _reader_phase may narrow it for its own reads

        def bounded_row(cursor, values):
            budget = bounded_row.budget
            budget["rows_used"] += 1
            budget["bytes_used"] += sum(len(value) * 4 if isinstance(value, str) else len(value)
                                        if isinstance(value, bytes) else 8 for value in values)
            if time.monotonic() >= bounded_row.deadline:
                bounded_row.stop_reason = "read_deadline"
                raise _ReaderLimit("read_deadline")
            # the outer budget reads the module limits on every row, as before (None = READ_ROWS/BYTES)
            rows = READ_ROWS if budget["rows"] is None else budget["rows"]
            size = READ_BYTES if budget["bytes"] is None else budget["bytes"]
            if budget["rows_used"] > rows or budget["bytes_used"] > size:
                bounded_row.stop_reason = budget["reason"]
                raise _ReaderLimit(budget["reason"])
            return sqlite3.Row(cursor, values)

        bounded_row.budget = {"rows": None, "bytes": None, "rows_used": 0, "bytes_used": 0,
                              "reason": "observation_budget_exceeded"}

        def interrupt_on_deadline():
            if time.monotonic() >= bounded_row.deadline:
                bounded_row.stop_reason = "read_deadline"
                return 1
            return 0

        bounded_row.deadline = deadline
        bounded_row.stop_reason = None
        db.row_factory = bounded_row
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * 1024 * 1024)
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(interrupt_on_deadline, 1000)
        db.execute("BEGIN")
        yield db, deadline


@contextmanager
def _reader_phase(db, *, rows, size, reason, deadline=None):
    """Count one narrow phase of a _reader against its own finite budget (same connection, same
    snapshot, same deadline); the outer budget and its counters are restored on every exit.

    A phase given its own ``deadline`` is independent: it never runs past the reader's
    deadline, and an earlier phase's stop does not carry over into it."""
    factory = db.row_factory
    outer, outer_deadline = factory.budget, factory.deadline
    if deadline is not None:
        factory.deadline = min(outer_deadline, deadline)
        factory.stop_reason = None
    factory.budget = {"rows": rows, "bytes": size, "rows_used": 0, "bytes_used": 0, "reason": reason}
    try:
        yield
    finally:
        factory.budget, factory.deadline = outer, outer_deadline


def _context_reset_preview(cfg):
    """The patient-context reset preview under its own read budget; a reader limit is reported, never a refusal."""
    import patient_context_reset
    with _reader(seconds=FULL_READ_SECONDS) as (db, _deadline):
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, RESET_VALUE_BYTES)
        try:
            with _reader_phase(db, rows=RESET_READ_ROWS, size=RESET_READ_BYTES, reason="reset_budget_exceeded"):
                found = patient_context_reset.preview(db, cfg=cfg, now=time.time(), stop=(_ReaderLimit,))
        except (_ReaderLimit, sqlite3.Error) as error:
            found = {"stop_reason": _reader_failure_reason(error)}
        # a limit some reader inside the preview absorbed still leaves its mark here
        reason = getattr(db.row_factory, "stop_reason", None) or found.get("stop_reason")
    if reason is not None:
        return {"refusal": "read_incomplete", "stop_reason": reason, "preview_hash": None}
    return found


def _check_reader(db, deadline):
    reason = getattr(db.row_factory, 'stop_reason', None)
    if reason or time.monotonic() >= deadline:
        raise _ReaderLimit(reason or 'read_deadline')


def _raise_reader_interrupt(error):
    if isinstance(error, sqlite3.Error) and getattr(error, 'sqlite_errorcode', None) == sqlite3.SQLITE_INTERRUPT:
        raise error


def _row_limit(db):
    """The row limit of the reader phase in force (READ_ROWS unless the phase names its own)."""
    rows = getattr(db.row_factory, "budget", {}).get("rows")
    return READ_ROWS if rows is None else rows


def _checkpoint(db, deadline, rows=0):
    if time.monotonic() >= deadline or rows > _row_limit(db):
        raise ValueError("observation_budget_exceeded")


def _dryrun_report(db, deadline, now, provider=provider_registry.DEFAULT_PROVIDER):
    fields = ("requests", "input_chars", "estimated_input_tokens", "estimated_output_tokens")
    start = now - 62 * 86400
    days = {}
    for n, row in enumerate(db.execute(
            "SELECT created_at,model,meta FROM artifacts WHERE kind='cloud_usage_dryrun' "
            "AND created_at>=? ORDER BY artifact_id LIMIT ?",
            (start, _row_limit(db) + 1)), 1):
        _checkpoint(db, deadline, n)
        meta = mcs_util.loads_dict(row["meta"])
        if not isinstance(meta, dict):
            raise ValueError("dryrun_observation_invalid")
        try:
            definition = policy._price_definition(row["model"], meta.get("price_version"))
        except policy.AnthropicError:
            raise ValueError("dryrun_observation_invalid") from None
        if (meta.get("route") not in policy.ROUTES
                or type(row["created_at"]) not in (int, float)
                or not math.isfinite(row["created_at"]) or not start <= row["created_at"] <= now
                or any(type(meta.get(k)) is not int or not 0 <= meta[k] <= 2**53 for k in fields)):
            raise ValueError("dryrun_observation_invalid")
        if definition["provider"] != provider:
            continue
        day = datetime.fromtimestamp(row["created_at"], policy.JST).date().isoformat()
        item = days.setdefault(day, {"day": day, "units": 0, **dict.fromkeys(fields, 0)})
        item["units"] += 1
        for field in fields:
            item[field] += meta[field]
    _checkpoint(db, deadline)
    return {"observed_at": now, "since": start, "timezone": "Asia/Tokyo",
            "input_estimate_basis": "character_proxy", "output_estimate_basis": "request_ceiling",
            "days": [days[day] for day in sorted(days)]}


def stop_reason(model, root=None):
    """The ledger's global cloud stop (paused, circuit, pricing) or None, read within the
    observation reader's time limit; "unknown" when the ledger cannot be read."""
    try:
        with _reader(root) as (db, _deadline):
            return policy.global_block_reason(SimpleNamespace(db=db), model=model)
    except (OSError, ValueError, sqlite3.Error):
        return "unknown"


def diagnostics(cfg, *, root=None, probe=False):
    """Return effective modes, key registration, send switches, budgets and optional safe accounting."""
    cloud, errors, key, held = _selection(cfg, root)
    status_key = cloud["provider"] if cloud["provider"] in provider_registry.CLOUD_PROVIDERS else provider_registry.DEFAULT_PROVIDER
    cloud_facts, cloud_stop = _key_diagnostics(status_key, key, root)
    from semantic_policy import jev_lane_cap, local_judge, runtime_config
    semantic, sem_errors = runtime_config(cfg, root=root)
    jev_key = bool(jev.api_key(root))
    jev_facts, jev_stop = _key_diagnostics("jev", jev_key, root)
    out = {
        "jev": {"mode": semantic["mode"], "judge": semantic["judge"], **jev_facts,
                "status": "invalid" if sem_errors or jev_stop == "provider_switch_invalid" else "local" if (
                    not jev_key or semantic["mode"] == "off" or semantic["jev_held"]) else "configured",
                "daily_request_budget": semantic["daily_request_budget"],
                "scope": "all" if semantic["project_ids"] is None else "none" if not semantic["project_ids"] else "selected",
                "backlog_budget": None},
        # The cloud entry is named after the selected provider ("auto" keeps the default's name).
        status_key: {"mode": cloud["mode"], **cloud_facts,
                "status": "invalid" if policy.blocking_errors(errors) or cloud_stop == "provider_switch_invalid"
                else "local" if not key or cloud["mode"] in ("off", "dry_run") else "configured",
                "daily_request_budget": cloud["daily_request_budget"],
                "daily_cost_limit_usd": cloud["daily_cost_limit_usd"],
                "monthly_cost_limit_usd": cloud["monthly_cost_limit_usd"],
                "scope": "all" if cloud["project_ids"] is None else "none" if not cloud["project_ids"] else "selected",
                **cloud_profile_contract.earliest_price_info(cfg, cloud, root), "model": cloud["model"],
                "provider_budgets": cloud["provider_budgets"],
                "accounting": None, "dry_run": None,
                "block_reason": "cost_limit_required" if errors and not policy.blocking_errors(errors) else cloud_stop}}
    import external_transfer
    from semantic_policy import runtime_review_held
    if held:
        out[status_key]["block_reason"] = external_transfer.HOLD_CODE
    if cfg and runtime_review_held(cfg, root=root):
        out["jev"]["block_reason"] = external_transfer.HOLD_CODE
    elif jev_stop:
        out["jev"]["block_reason"] = jev_stop
    eligible_scope = cloud["project_ids"] is None or bool(set(cloud["project_ids"]) - set(cloud["exclude_project_ids"]))
    window_reason = policy.setting_block_reason(cloud) if not errors else None
    if key and cloud["mode"] in ("on", "shadow") and window_reason:
        out[status_key].update(status="local", block_reason=window_reason)
    if (not errors and not key and not cloud_stop and cloud["mode"] in ("on", "shadow")
            and cloud["routes"] and eligible_scope):
        # A plain doctor cannot observe the persisted pause without opening DB.
        out[status_key].update(status="warning" if probe else "local",
                               block_reason=cloud_facts.get("key_problem", "no_api_key"))
    if probe:
        unknown = {"state": "unknown", "used_today": None, "backlog_limit": None,
                   "realtime_reserve": None, "daily_remaining": None, "reason": None, "effect": None}
        out["jev"]["backlog_budget"] = unknown
        if not sem_errors:
            try:
                from semantic_store import jev_usage_today
                with _reader(root) as (db, _deadline):
                    borrowed = SimpleNamespace(db=db)
                    used = jev_usage_today(borrowed)
                    if (jev_key and not local_judge(semantic) and not out["jev"].get("block_reason")
                            and policy.stopped(borrowed)):
                        out["jev"].update(status="local", block_reason="paused")
                limit = semantic["daily_request_budget"]
                backlog_limit = jev_lane_cap(limit, "backlog")
                reserved = limit - backlog_limit
                reason = None
                if jev_key and semantic["mode"] != "off":
                    if used >= limit:
                        reason = "daily_budget_exhausted"
                    elif used >= backlog_limit:
                        reason = "backlog_budget_reserved"
                if local_judge(semantic):
                    out["jev"]["backlog_budget"] = None
                else:
                    out["jev"]["backlog_budget"] = {
                        "state": "recorded", "used_today": used, "backlog_limit": backlog_limit,
                        "realtime_reserve": reserved, "daily_remaining": max(0, limit - used), "reason": reason,
                        "effect": "jev_skipped_if_eligible" if semantic["mode"] != "off" and (reason or not jev_key) else None}
            except (OSError, ValueError, sqlite3.Error):
                pass
        try:
            with _reader(root) as (db, deadline):
                borrowed = SimpleNamespace(db=db)
                out[status_key]["accounting"] = cloud_usage_tally.usage_report(borrowed)
                out[status_key]["dry_run"] = _dryrun_report(db, deadline, time.time(), cloud["provider"])
                reason = policy.global_block_reason(borrowed, model=cloud["model"]) or policy.budget_block_reason(borrowed, cloud)
                if reason and held:
                    # the review hold stays the reason shown; the probe's own reason is kept beside it
                    out[status_key]["also_block_reason"] = reason
                elif reason == "paused":
                    out[status_key].update(status="local", block_reason=reason)
                elif reason:
                    out[status_key].update(status="blocked", block_reason=reason)
                    if reason in policy.FAILOVER_STOPS:
                        # The configured provider is stopped; new work may already go to another.
                        out[status_key]["serving_provider"] = cloud_profile_contract.serving_provider(
                            cfg, borrowed, root)
        except (OSError, ValueError, sqlite3.Error):
            out[status_key]["status"] = "unknown"
    return out


def _source_scope(settings, alias="m"):
    sql, params = "", []
    for key, exclude in (("project_ids", False), ("exclude_project_ids", True)):
        ids = settings[key]
        if ids is None or (exclude and not ids):
            continue
        if not ids:
            return " AND 0", []
        sql += f" AND {alias}.project_id {'NOT IN' if exclude else 'IN'} ({','.join('?' for _ in ids)})"
        params += ids
    return sql, params


def _route_counts(db, cfg, settings, deadline, *, root=None):
    out = {route: {"targets": 0, "requests_estimate": 0, "input_chars": 0,
                   "basic_requests_estimate": 0, "chunk_extra_requests_estimate": 0, "invalid_rows": 0}
           for route in policy.ROUTES}
    if "patient_context" in settings["routes"]:
        import patient_context_refresh as context
        import cloud_inference
        # Resolve the accepted route without consulting installation credentials.
        context_route = context._route({**cfg, "cloud_llm": {"mode": "off"}})
        if settings["mode"] == "on":
            context_route["provider"] = cloud_inference.cloud_provider_contract({"cloud_llm": settings})
        scope, params = _source_scope(settings, "p")
        rows = db.execute("SELECT p.project_id FROM patients p WHERE COALESCE(p.is_archived,0)=0"
                          + scope + " ORDER BY p.project_id", params)
        for count, row in enumerate(rows, 1):
            _checkpoint(db, deadline, count)
            item = out["patient_context"]
            pending = context.pending_estimate(db, row["project_id"], cfg, now=time.time(), route=context_route)
            item["invalid_rows"] += pending["invalid"]
            item["targets"] += pending["targets"]
            item["input_chars"] += pending["input_chars"]
            basic = pending["summary_units"] + pending["scan_sources"]
            chunks = pending["scan_chunks_estimate"]
            item["basic_requests_estimate"] += basic
            item["chunk_extra_requests_estimate"] += max(0, chunks - pending["scan_sources"])
            item["requests_estimate"] += pending["summary_units"] + chunks
    if "reextract" in settings["routes"] and policy.reextract_planned(settings):
        import extract_llm as extract
        selection, errors = cloud_profile_contract.profile_for_settings(cfg, settings, route="reextract", purpose="backlog")
        if errors or selection is None:
            raise ValueError("cloud_profile_unverified")
        scope, params = _source_scope(settings)
        now = time.time()
        lane_sql, lane_params = extract.cloud_lane_sql(now)
        scope += lane_sql + " AND " + policy.history_scope_target_sql('m.message_id')
        params = (*params, *lane_params)
        # Only the selected column (the first occurrence) is shortened; the
        # claim filter's source binding still reads the full body.
        query = extract._selection_sql(db, "DESC", scope, cloud_followup=True).replace(
            "m.body_text,", "length(m.body_text) AS body_length,", 1)
        rows = db.execute(query, (*params, None, None, None, now, now, _row_limit(db) + 1))
        with policy.history_selection_check(db) as receipt_check:
            for count, row in enumerate(rows, 1):
                _checkpoint(db, deadline, count)
                if (not policy.history_target_ready(db, row["project_id"], row["message_id"])
                        or not receipt_check(row["project_id"], row["message_id"])):
                    continue
                # Keep the broad scan metadata-only; read one bounded source
                # only when strict completion needs its original clinical text.
                source = db.execute("SELECT * FROM messages WHERE project_id=? AND message_id=?",
                                    (row["project_id"], row["message_id"])).fetchone()
                completion = extract.cloud_completion_any(db, source)[0] if source is not None else None
                _check_reader(db, deadline)  # proof readers may catch a bounded-row interruption
                if completion in ("complete", "attention"):
                    continue
                item = out["reextract"]
                item["targets"] += 1
                item["input_chars"] += row["body_length"] or 0
                requests = max(1, math.ceil((row["body_length"] or 0) / extract._CHUNK_SIZE))
                item["basic_requests_estimate"] += 1
                item["chunk_extra_requests_estimate"] += requests - 1
                item["requests_estimate"] += requests
    # Neither a stopped pipeline nor a local judge scans the queue. Preserve
    # the reason so an estimate of zero is distinct from an empty scan.
    planned = policy.semantic_planned(cfg)
    if planned and cloud_budget_cli.semantic_explicitly_off(cfg):
        out["semantic_backlog"]["estimate_basis"] = "semantic_off"
    elif planned and policy.semantic_kept_local(cfg, root=root):
        out["semantic_backlog"]["estimate_basis"] = (
            cloud_budget_cli.semantic_judge_condition(cfg) or "semantic_judge_local")
    elif planned:
        scope, params = _source_scope(settings, "j")
        rows = db.execute(
            "SELECT j.project_id,j.message_id,length(m.body_text) AS body_length FROM fetch_jobs j "
            "JOIN messages m ON m.project_id=j.project_id AND m.message_id=j.message_id "
            "WHERE j.kind='semantic' AND j.state='pending' AND json_valid(j.payload) " + scope, params)
        item = out["semantic_backlog"]
        for count, row in enumerate(rows, 1):
            _checkpoint(db, deadline, count)
            if (not policy.history_target_ready(db, row["project_id"], row["message_id"])
                    or not policy.history_thread_allowed(db, row["project_id"], row["message_id"])):
                continue
            item["targets"] += 1
            item["input_chars"] += row["body_length"] or 0
        # Planning only: cache reuse, shadow extraction, repairs and thread context vary.
        item["requests_estimate"] = item["basic_requests_estimate"] = 2 * item["targets"]
        item["estimate_basis"] = "two_calls_per_pending_job_before_cache_repairs_and_thread_context"
    _check_reader(db, deadline)
    return out


def _calibration(db, since):
    total_chars, total_tokens, output_tokens, samples = 0, 0, 0, 0
    reserves, seen = {}, set()
    for n, row in enumerate(db.execute("SELECT kind,meta,model,project_id,message_id FROM artifacts WHERE kind IN "
            "('cloud_usage_reserve','cloud_usage_result') AND created_at>=? ORDER BY artifact_id LIMIT ?",
            (since, _row_limit(db) + 1)), 1):
        if n > _row_limit(db):
            raise ValueError("observation_budget_exceeded")
        meta = mcs_util.loads_dict(row["meta"])
        if not isinstance(meta, dict) or not isinstance(meta.get("reservation_id"), str):
            return None
        rid = meta["reservation_id"]
        if row["kind"] == "cloud_usage_reserve":
            if rid in reserves:
                return None
            policy._reserve_valid(meta, row)
            reserves[rid] = meta
        else:
            if rid in seen:
                return None
            seen.add(rid)
            reserve = reserves.get(rid)
            usage = meta.get("usage")
            if not reserve or usage is None:
                continue
            if (policy._binding(reserve) != policy._binding(meta)
                    or row["model"] != reserve["model"] or row["project_id"] != reserve["project_id"]
                    or row["message_id"] != reserve.get("message_id")):
                return None
            definition = policy._price_definition(reserve["model"], reserve["price_version"])
            usage = definition["validate_usage"](usage)
            cost = policy.usage_cost(usage, model=reserve["model"], price_version=reserve["price_version"])
            if (cost != policy._decimal(meta.get("cost_usd"))
                    or cost > policy._decimal(reserve["max_cost_usd"])):
                return None
            chars = reserve.get("input_chars")
            if type(chars) is int and 0 < chars <= 2**53:
                total_chars += chars
                total_tokens += usage["input_tokens"] + usage.get("cache_creation_input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
                output_tokens += usage["output_tokens"]
                samples += 1
    return {"settled_requests_with_characters": samples, "input_chars": total_chars,
            "input_tokens": total_tokens, "output_tokens": output_tokens,
            "tokens_per_char": Decimal(total_tokens) / total_chars if total_chars else None,
            "output_tokens_per_request": Decimal(output_tokens) / samples if samples else None}


def _costs(item, ratio, fx=None, *, output_limit=policy.ORIGINAL_MAX_TOKENS, output_per_request=None, model=policy.MODEL):
    definition = policy._price_definition(model)
    prices = definition["prices"]
    high_input = prices[provider_registry.PROVIDER_MODULES[definition["provider"]].HIGH_INPUT_PRICE]
    tokens = int((Decimal(item["input_chars"]) * ratio).to_integral_value(rounding="ROUND_CEILING"))
    ceiling = item["requests_estimate"] * output_limit
    output = (min(ceiling, math.ceil(item["requests_estimate"] * output_per_request))
              if output_per_request is not None else None)
    low_output, high_output = (output, output) if output is not None else (0, ceiling)
    item.update(estimated_input_tokens=tokens, estimated_output_tokens=output,
        output_token_request_ceiling=ceiling,
        output_estimate_basis="observed_usage_mean" if output is not None else "unmeasured",
        estimated_cost_low_usd=str((tokens * Decimal(prices["input"]) + low_output * Decimal(prices["output"])) / 1000000),
        estimated_cost_high_usd=str((tokens * Decimal(high_input) + high_output * Decimal(prices["long_output"])) / 1000000))
    if fx is not None:
        for bound in ("low", "high"):
            item[f"estimated_cost_{bound}_jpy"] = str(Decimal(item[f"estimated_cost_{bound}_usd"]) * Decimal(str(fx)))
    return item


_DISPOSITIONS = ("discarded_scope", "discarded_workday", cloud_usage_record.SUPERSEDED_LOCAL)


def _safe_log(row, meta):
    result = {"kind": row["kind"], "at": row["created_at"]}
    if row["kind"] == "cloud_usage_disposition":
        if meta.get("disposition") in _DISPOSITIONS:
            result["disposition"] = meta["disposition"]
        if meta.get("supersede_reason") in cloud_usage_record.SUPERSEDE_REASONS:
            result["supersede_reason"] = meta["supersede_reason"]
        return result
    for key, allowed in (("route", policy.accounted_routes()), ("model", tuple({model for model, _ in policy.PRICE_DEFINITIONS})),
                         ("disposition", _DISPOSITIONS)):
        if meta.get(key) in allowed:
            result[key] = meta[key]
    kinds = {"auth_error", "payment_required", "pricing_unverified", "budget_exceeded", "no_api_key",
             "rate_limited", "transport", "timeout", "contract_error", "protocol_error", "model_mismatch",
             "response_too_large", "response_failed"}
    if isinstance(meta.get("error_kind"), str) and meta["error_kind"] in kinds:
        result["error_kind"] = meta["error_kind"]
    if (row["kind"] == "cloud_usage_result"
            and row["model"] == meta.get("model")
            and policy._confirmed_openai_quota(meta, row["model"])):
        result["openai_error_code"] = meta["openai_error_code"]
    if (row["kind"] == "cloud_usage_result"
            and row["model"] == meta.get("model")
            and policy._confirmed_openai_rate_diagnostic(meta, row["model"])):
        result["openai_429_diagnostic"] = meta["openai_429_diagnostic"]
    if (row["kind"] == "cloud_usage_result" and row["model"] == meta.get("model")
            and failure_scope.record_error(meta) is None):
        result.update({key: meta[key] for key in failure_scope.RECORD_KEYS if key in meta})
    http = meta.get("http_class")
    if http in ("transport", "timeout") or (isinstance(http, str) and len(http) == 8
                                              and http.startswith("http_") and http[5:].isdigit()):
        result["http_class"] = http
    for key in ("cost_usd", "max_cost_usd"):
        if key in meta:
            result[key] = str(policy._decimal(meta[key]))
    if isinstance(meta.get("usage"), dict):
        if "price_version" in meta:
            try:
                validator = policy._price_definition(meta.get("model"), meta["price_version"])["validate_usage"]
            except policy.AnthropicError:
                validator = None
        else:
            validator = (policy.openai_client.validate_usage
                         if meta.get("model") == policy.openai_client.MODEL else policy.validate_usage)
        if validator is not None:
            result["usage"] = validator(meta["usage"])
    for key in ("requests", "input_chars", "estimated_input_tokens", "estimated_output_tokens",
                "local_facts", "cloud_facts", "matched", "rejected", "held", "repairs",
                "version", "units", "validated", "validated_units", "rejected_units",
                "rejection_observations", "held_observations", "repaired_units", "repair_observations"):
        value = meta.get(key)
        if type(value) is int and 0 <= value <= 2**53:
            result[key] = value
    return result


def _comparison_report(log):
    fields = ("local_facts", "cloud_facts", "matched", "validated", "rejected", "held", "repairs")
    totals = dict.fromkeys(fields, 0)
    observed = dict.fromkeys(fields, 0)
    units = validated_units = legacy = matched_local = matched_cloud = matched_total = 0
    rates = {key: [0, 0] for key in ("rejection", "held", "repair")}
    for row in log:
        if row["kind"] != "cloud_compare_v1":
            continue
        for key in fields:
            if key in row:
                totals[key] += row[key]
                observed[key] += 1
        if all(key in row for key in ("local_facts", "cloud_facts", "matched")):
            if row["matched"] > min(row["local_facts"], row["cloud_facts"]):
                raise ValueError("comparison_invalid")
            matched_local += row["local_facts"]
            matched_cloud += row["cloud_facts"]
            matched_total += row["matched"]
        if row.get("version") != 2:
            legacy += 1
            continue
        if row.get("units") != 1 or row.get("validated_units") not in (0, 1):
            raise ValueError("comparison_invalid")
        units += 1
        validated_units += row["validated_units"]
        for label, numerator, denominator in (("rejection", "rejected_units", "rejection_observations"),
                ("held", "held", "held_observations"), ("repair", "repaired_units", "repair_observations")):
            count = row.get(denominator)
            value = row.get(numerator)
            if count not in (0, 1) or (count and value not in (0, 1)):
                raise ValueError("comparison_invalid")
            rates[label][1] += count
            if count:
                rates[label][0] += value
    return {**{key: totals[key] if observed[key] else None for key in fields},
            "units": units, "validated_units": validated_units, "unvalidated_units": units - validated_units,
            "legacy_records_without_unit_denominators": legacy,
            "metric_records_observed": observed,
            "local_recall": matched_total / matched_local if matched_local else None,
            "local_recall_fact_denominator": matched_local,
            "cloud_only": matched_cloud - matched_total if observed["matched"] else None,
            **{label + "_rate": numerator / denominator if denominator else None
               for label, (numerator, denominator) in rates.items()},
            "rate_denominators": {label: pair[1] for label, pair in rates.items()},
            "rate_numerators": {label: pair[0] for label, pair in rates.items()}}


def _observed_log(row, meta):
    """The observation log entry of one usage artifact row.

    Explicit projection: IDs, hashes, owner data and content never leave this query.
    Provider facts stay only while the stored accounting meta itself is valid."""
    safe = _safe_log(row, meta)
    provider_facts = ("openai_error_code", "openai_429_diagnostic", *failure_scope.RECORD_KEYS)
    if any(key in safe for key in provider_facts):
        try:
            policy._accounting_meta(row["meta"])
        except policy.AnthropicError:
            for key in provider_facts:
                safe.pop(key, None)
    return safe


def observe(cfg, *, root=None, days=14, since=None, project=None, evidence_holds_wanted=False, full=False):
    """Compute a single bounded read snapshot without sending or persisting anything.

    Each section reads under its own limits, so one that stops leaves only itself unverified.
    ``full`` widens those limits; the whole observation stays finite either way."""
    if type(days) is not int or not 1 <= days <= 62:
        raise ValueError("days_invalid")
    settings, errors, key = _settings(cfg, root)
    if policy.blocking_errors(errors):
        raise ValueError("cloud_config_invalid")
    key_facts, key_stop = _key_diagnostics(settings["provider"], key, root)
    # Keyless planning can still estimate the scope that auto mode would enable.
    # Estimate the scope that auto mode would enable once a cap is set; whether it may send now is send_decision.
    planning = policy.cloud_config(cfg, key_present=True, require_cost_limit=False)[0]
    planning["provider"], planning["model"] = settings["provider"], settings["model"]
    now = time.time()
    start = now - days * 86400
    if since is not None:
        start = datetime.combine(date.fromisoformat(since), datetime.min.time(), policy.JST).timestamp()
    if project is not None:
        if type(project) is not int or project <= 0:
            raise ValueError("project_invalid")
    serving = None
    accounting = period = reason = calibration = routes = counts = log = None
    evidence_holds = retained_observation = None
    completed, stopped = [], {}   # stopped: section -> fixed reason code, in reading order
    with _reader(root, seconds=FULL_READ_SECONDS if full else READ_SECONDS * len(_SECTION_ORDER)) as (db, end):
        borrowed = SimpleNamespace(db=db)

        @contextmanager
        def section(name):
            """Read one section; a stop marks it alone. Time it leaves unused passes on, and
            every later section keeps at least READ_SECONDS."""
            later = len(_SECTION_ORDER) - _SECTION_ORDER.index(name) - 1
            deadline = end - READ_SECONDS * later
            try:
                with _reader_phase(db, rows=TALLY_READ_ROWS if full else None, size=TALLY_READ_BYTES if full else None,
                                   reason="observation_budget_exceeded", deadline=deadline):
                    yield deadline
            except (ValueError, sqlite3.Error, policy.AnthropicError) as error:
                stopped[name] = _reader_failure_reason(error)

        with section("accounting") as deadline:
            accounting = cloud_usage_tally.usage_report(borrowed)
            _check_reader(db, deadline)
            if accounting and not accounting.get("pricing_unverified"):
                completed.append("accounting")
        with section("period_budget") as deadline:
            if settings["window_budget_usd"] is not None:
                try:
                    # rows maintenance already pruned from the period cannot be counted: unknown, not a smaller sum
                    # judged apart from the run window: an expired period can still be too old to count
                    pruned = policy.window_history_pruned(borrowed, settings)
                    _check_reader(db, deadline)
                    spent = (None if pruned or time.time() - mcs_util.until_epoch(settings["window_start"]) > policy.WINDOW_HISTORY_S
                             else str(policy.window_spend(borrowed, settings)))
                    _check_reader(db, deadline)
                except (policy.AnthropicError, ValueError, ArithmeticError):
                    _check_reader(db, deadline)
                    spent = None   # an unverifiable tally is shown as unknown, never as 0
                period = {"start": settings["window_start"], "budget_usd": settings["window_budget_usd"],
                          "spent_or_reserved_usd": spent}
                if spent is not None:
                    completed.append("period_budget")
        with section("block_reason") as deadline:
            try:
                reason = policy.global_block_reason(borrowed, model=settings["model"])
                _check_reader(db, deadline)
                if reason in policy.FAILOVER_STOPS:
                    # The configured provider is stopped; new work may already go to another.
                    serving = cloud_profile_contract.serving_provider(cfg, borrowed, root)
                    _check_reader(db, deadline)
                if not reason:
                    reason = policy.budget_block_reason(borrowed, settings)
                    _check_reader(db, deadline)
            except (sqlite3.Error, ValueError, policy.AnthropicError) as error:
                _raise_reader_interrupt(error)
                _check_reader(db, deadline)
                # A bounded read that stops here stays blocked, not a generic error or an implicit eligible.
                reason = "block_reason_unverified"
            else:
                completed.append("block_reason")
        with section("usage_calibration"):
            calibration = _calibration(db, now - 62 * 86400) if "accounting" in completed else None
            if calibration is not None:
                completed.append("usage_calibration")
        with section("routes") as deadline:
            routes = _route_counts(db, cfg, planning, deadline, root=root)
            completed.append("routes")
        with section("history_days") as deadline:
            counts = {}
            scope, params = _source_scope(planning)
            for n, row in enumerate(db.execute("SELECT CAST((m.posted_at_ts+32400)/86400 AS INTEGER) AS day,"
                "COUNT(*) AS posts,COUNT(DISTINCT m.project_id) AS patients,COALESCE(SUM(length(m.body_text)),0) AS chars,"
                "COALESCE(SUM(MAX(1,(COALESCE(length(m.body_text),0)+2999)/3000)),0) AS scan_requests "
                "FROM messages m WHERE m.posted_at_ts>=? AND m.posted_at_ts<=?" + scope + " GROUP BY day",
                (start, now, *params)), 1):
                _checkpoint(db, deadline, n)
                counts[row["day"]] = dict(row)
            completed.append("history_days")
        with section("artifact_log") as deadline:
            log = []
            sql, args = "created_at>=?", [start]
            if project is not None:
                sql += " AND project_id=?"
                args.append(project)
            for n, row in enumerate(db.execute("SELECT kind,created_at,model,meta FROM artifacts WHERE kind IN "
                    "('cloud_usage_reserve','cloud_usage_result','cloud_usage_dryrun','cloud_usage_disposition','cloud_compare_v1') AND "
                    + sql + " ORDER BY artifact_id LIMIT ?", (*args, _row_limit(db) + 1)), 1):
                _checkpoint(db, deadline, n)
                meta = mcs_util.loads_dict(row["meta"])
                if not isinstance(meta, dict):
                    continue
                log.append(_observed_log(row, meta))
            _checkpoint(db, deadline)
            completed.append("artifact_log")
        with section("source_repair_evidence_holds") as deadline:
            if evidence_holds_wanted:
                # A deadline or size stop leaves it unknown instead of failing the estimate it accompanies.
                try:
                    evidence_holds = cloud_usage_tally.evidence_hold_counts(
                        db, now=now, **({"scan_limit": TALLY_READ_ROWS} if full else {}))
                    _check_reader(db, deadline)
                except ValueError:   # the reader's row/byte budget
                    _check_reader(db, deadline)
                    evidence_holds = {"unknown": "observation_budget_exceeded"}
                    raise
                except sqlite3.Error as error:
                    _raise_reader_interrupt(error)
                    _check_reader(db, deadline)
                    code = getattr(error, "sqlite_errorcode", None)
                    evidence_holds = {"unknown": "deadline" if code == sqlite3.SQLITE_INTERRUPT
                                      else "value_too_large" if code == sqlite3.SQLITE_TOOBIG
                                      else "read_failed"}
                    raise   # the section records the stop; its data keeps the item's own code
                if "unknown" not in evidence_holds and evidence_holds.get("unattributable_accounting_rows") is not None:
                    completed.append("source_repair_evidence_holds")
        with section("retained_records") as deadline:
            holds_unverified = evidence_holds is not None and "source_repair_evidence_holds" not in completed
            if stopped or reason == "block_reason_unverified" or accounting["pricing_unverified"] or holds_unverified:
                # Same bounded snapshot: cause and prefix coverage, never a guessed total.
                import cloud_observation
                try:
                    retained_observation = cloud_observation.observe(
                        db, now=now, limits=(TALLY_READ_ROWS, TALLY_READ_BYTES) if full else None)
                except (ValueError, sqlite3.Error) as error:
                    retained_observation = cloud_observation.unknown("observation_unavailable")
                    _raise_reader_interrupt(error)
                _check_reader(db, deadline)
                if retained_observation.get('state') == 'unknown' and retained_observation.get('reason') == 'read_deadline':
                    raise _ReaderLimit('read_deadline')
                if retained_observation.get("state") == "complete":
                    completed.append("retained_records")
    if stopped:
        # Verified sections keep their data; every other section is named with its reason.
        return _incomplete_report(settings, planning, cfg=cfg, key_facts=key_facts, stopped=stopped,
                                  completed=completed, accounting=accounting,
                                  evidence_holds=evidence_holds, log=log,
                                  holds_wanted=evidence_holds_wanted,
                                  retained=retained_observation, days=days, period=period,
                                  reason=reason, calibration=calibration, routes=routes, counts=counts)
    estimate = _estimate_report(settings, planning, days, routes=routes, counts=counts, calibration=calibration)
    calibrated = estimate["input_estimate_basis"] == "usage_calibrated_character_proxy"
    decision = ("cost_limit_required" if errors else "off" if settings["mode"] == "off" else "dry_run" if settings["mode"] == "dry_run"
                else (key_stop or key_facts.get("key_problem", "no_api_key")) if not key else reason or
                ("eligible" if any(item["targets"] for item in routes.values()) else "no_targets"))
    return {"mode": settings["mode"], **key_facts, "send_decision": decision, **estimate,
        "serving_provider": serving,
        "new_posts_daily_estimate": sum(row["posts"] for row in counts.values()) / days,
        "additional_runtime_checks": "source_claim_deadline_and_current_config",
        "daily_request_budget": settings["daily_request_budget"],
        "daily_cost_limit_usd": settings["daily_cost_limit_usd"],
        "monthly_cost_limit_usd": settings["monthly_cost_limit_usd"],
        "max_concurrency_per_process": settings["max_concurrency"], "accounting": accounting,
        "max_concurrency": settings["max_concurrency"], "concurrency_scope": "all_processes",
        **({"source_repair_evidence_holds": evidence_holds} if evidence_holds_wanted else {}),
        **({"retained_records_observation": retained_observation} if retained_observation is not None else {}),
        "period_budget": period, "until": settings["until"],
        **cloud_budget_cli.backlog_diagnostics(settings, cfg),
        "days": days, "history_days_observed": len(counts),
        "new_posts": sum(row["posts"] for row in counts.values()),
        "daily_patient_context_requests_estimate": sum(row["patients"] for row in counts.values()) / days,
        "monthly_patient_context_requests_estimate": sum(row["patients"] for row in counts.values()) * 30 / days,
        "patient_context_basis": "runtime_pending_source_contract",
        "recurring_basis": "stored_message_timestamp_proxy",
        "historical_collection_coverage": "unverified",
        "historical_average_denominator_days": days,
        "input_character_unit": "unicode_characters_not_tokens",
        "usage_calibration": {**{key: value for key, value in (calibration or {}).items()
            if key not in ("tokens_per_char", "output_tokens_per_request")},
            "status": "measured" if calibrated else "unmeasured",
            "scope": "pooled_routes_last_62_days",
            "tokens_per_character": str(calibration["tokens_per_char"]) if calibrated else None,
            "output_tokens_per_request": (str(calibration["output_tokens_per_request"])
                if calibration and calibration["output_tokens_per_request"] is not None else None)},
        "shadow_comparison": _comparison_report(log),
        "reservation_input_upper_bound_tokens": policy.INPUT_RESERVATION_BOUND,
        **cloud_profile_contract.earliest_price_info(cfg, settings, root),
        "provider": settings["provider"], "model": settings["model"],
        "provider_budgets": settings["provider_budgets"],
        "usd_jpy": settings["usd_jpy"], "log": log}


def _estimate_report(settings, planning, days, *, routes, counts, calibration):
    """Reference costs of the current backlog (``routes``) and of recurring work (``counts``).

    Each half is None while its own section is unverified; without a usage calibration
    both keep the character-proxy range."""
    calibrated = bool(calibration and calibration["tokens_per_char"] is not None)
    ratio = calibration["tokens_per_char"] if calibrated else Decimal(1) / 3
    output_mean = calibration["output_tokens_per_request"] if calibration else None
    recurring = None
    if routes is not None:
        import extract_llm as extract
        for route, item in routes.items():
            _costs(item, ratio, settings["usd_jpy"], output_limit=(extract.MAX_TOKENS if route == "reextract"
                   else 8192 if route == "semantic_backlog" else policy.ORIGINAL_MAX_TOKENS),
                   output_per_request=output_mean, model=settings["model"])
    if counts is not None:
        total_chars = sum(row["chars"] for row in counts.values())
        total_requests = sum(row["patients"] + row["scan_requests"] for row in counts.values())
        total_basic = sum(row["patients"] + row["posts"] for row in counts.values())
        if "patient_context" not in planning["routes"]:
            total_chars, total_requests, total_basic = 0, 0, 0
        recurring = {}
        for label, multiplier in (("daily", Decimal(1) / days), ("monthly_30_days", Decimal(30) / days)):
            recurring[label] = _costs({"input_chars": math.ceil(total_chars * multiplier),
                "requests_estimate": math.ceil(total_requests * multiplier),
                "basic_requests_estimate": math.ceil(total_basic * multiplier),
                "chunk_extra_requests_estimate": math.ceil(total_requests * multiplier) - math.ceil(total_basic * multiplier)},
                ratio, settings["usd_jpy"],
                output_per_request=output_mean, model=settings["model"])
    recommended = None
    if routes is not None and counts is not None:
        peak = max(max((row["patients"] + row["scan_requests"] for row in counts.values()), default=0),
                   routes["reextract"]["requests_estimate"])
        recommended = math.ceil(peak * 1.2)
    shadow = settings["mode"] == "shadow"
    return {"routes": routes,
        "patient_context_recurring_estimate": recurring,
        "reextract_backlog_once": None if routes is None else routes["reextract"],
        "recommended_daily_request_budget": recommended,
        "input_estimate_basis": "usage_calibrated_character_proxy" if calibrated else "character_proxy",
        "estimate_components": {
            "current_backlog": routes,
            "recurring": recurring,
            "chunk_repair_retry_additions": {
                "chunk_requests_current": (None if routes is None else
                                           sum(item["chunk_extra_requests_estimate"] for item in routes.values())),
                "chunk_requests_recurring": (None if recurring is None else
                                             {period: item["chunk_extra_requests_estimate"]
                                              for period, item in recurring.items()}),
                "chunk_counts_included_in_current_and_recurring": True,
                "repair_requests_estimate": None, "retry_requests_estimate": None,
                "basis": "chunk_character_proxy_repair_retry_unmeasured"},
            "shadow_additions": {"enabled": shadow,
                "cloud_work_current": routes if shadow else None,
                "cloud_work_recurring": recurring if shadow else None,
                "basis": "additional_to_local_execution" if shadow else "disabled"}},
        "estimate_excludes": ["unmeasured_repair_retry", "prompt_overhead_and_added_context"],
        "cost_basis": "reference_range_not_budget_reservation_or_invoice"}


_SECTION_ORDER = ("accounting", "period_budget", "block_reason", "usage_calibration", "routes",
                  "history_days", "artifact_log", "source_repair_evidence_holds", "retained_records")


def _reader_failure_reason(error):
    if isinstance(error, _ReaderLimit):
        return str(error) if str(error) in ('read_deadline', 'observation_budget_exceeded') else 'read_failure'
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", None)
        return ("read_deadline" if code == sqlite3.SQLITE_INTERRUPT
                else "value_too_large" if code == sqlite3.SQLITE_TOOBIG else "read_failure")
    if isinstance(error, ValueError):
        return "observation_budget_exceeded" if "observation_budget" in str(error) else "read_failure"
    return getattr(error, "kind", None) or "policy_unverified"


def _unverified_reasons(stopped, completed, *, period, evidence_holds, retained):
    """A fixed code for every section the partial report leaves unverified."""
    if evidence_holds is None:
        holds = "not_requested"
    else:
        holds = evidence_holds.get("unknown") or "scan_limit"
    reasons = {
        "accounting": "pricing_unverified",
        "period_budget": "not_configured" if period is None else "spend_unverified",
        "block_reason": "block_reason_unverified",
        "usage_calibration": "records_unverified" if "accounting" in completed else "accounting_unverified",
        "source_repair_evidence_holds": holds,
        "retained_records": (retained or {}).get("reason") or "records_unverified",
        **stopped}
    return {section: reasons[section] for section in _SECTION_ORDER if section not in completed}


def _incomplete_report(settings, planning, *, cfg, key_facts, stopped, completed, accounting,
                       evidence_holds, log, holds_wanted, retained, days, period, reason, calibration, routes, counts):
    """Honest partial report once a section's bounded read stops: verified sections keep their
    data, every other section is named unknown with its reason, nothing is guessed."""
    interrupted, stop = next(iter(stopped.items()))   # the first one; section_reasons names them all
    reasons = _unverified_reasons(stopped, completed, period=period,
                                  evidence_holds=evidence_holds, retained=retained)
    report = {"mode": settings["mode"], **key_facts,
              "send_decision": "observation_incomplete",
              "state": "partial", "incomplete_reason": stop,
              "interrupted_section": interrupted,
              "sections_verified": list(completed),
              "sections_unverified": list(reasons),
              "section_reasons": reasons,
              "provider": settings["provider"], "model": settings["model"],
              "usd_jpy": settings["usd_jpy"], "days": days, "until": settings["until"],
              "accounting": accounting or {"daily_requests": None, "monthly_cost_usd": None,
                  "settled_cost_usd": None, "max_reserved_cost_usd": None,
                  "unresolved_requests": None, "pricing_unverified": True},
              "period_budget": period if 'period_budget' in completed else None,
              **cloud_budget_cli.backlog_diagnostics(settings, cfg),
              "block_reason": reason if 'block_reason' in completed else None,
              "usage_calibration": ({key: str(value) if isinstance(value, Decimal) else value
                                     for key, value in calibration.items()}
                                    if 'usage_calibration' in completed else None),
              # estimates need no accounting total; each half needs only its own verified section
              **_estimate_report(settings, planning, days,
                                 routes=routes if 'routes' in completed else None,
                                 counts=counts if 'history_days' in completed else None,
                                 calibration=calibration if 'usage_calibration' in completed else None),
              "history_days": list(counts.values()) if 'history_days' in completed else None,
              "retained_records_observation": retained,
              "log": log if "artifact_log" in completed else [],
              "additional_runtime_checks": "source_claim_deadline_and_current_config"}
    if holds_wanted:
        report["source_repair_evidence_holds"] = (
            evidence_holds if isinstance(evidence_holds, dict) else {"unknown": "observation_incomplete"})
    return report



def _outstanding_next_actions(result):
    """Operator-safe next steps for verified unresolved cloud accounting."""
    actions = []
    unsettled = result.get("unsettled_results")
    if type(unsettled) is int and unsettled:
        actions.append({"action": "recheck_outstanding",
                        "command": "mcs cloud-llm outstanding",
                        "reason": "結果記録を精算できない送信があります"})
    if result.get("carried_unresolved_requests"):
        actions.append({"action": "review_context_reset_carryover",
                        "command": "mcs cloud-llm outstanding --full",
                        "reason": "患者コンテキスト消去時に引き継いだ未精算件数があります"})
    return actions


def apply_control_tx(db, req, now):
    """Write global control/circuit and its receipt in the caller's existing transaction."""
    try:
        cfg = mcs_util._load_config(str(Path(mcs_util.HOME) / "config.json"))
    except (OSError, ValueError, UnicodeError, RecursionError, mcs_util.ProviderSettingsUnreadable):
        # stop must stay recordable when settings cannot be read; resume needs a valid config
        if req["cmd"] == "ops.cloud_resume":
            return "cloud_config_invalid", {}
        cfg = None
    if req["cmd"] == "ops.cloud_resume":
        from mcs_config import validate_config
        try:
            if not isinstance(cfg, dict):
                raise ValueError
            errors, _ = validate_config(cfg)
        except (OSError, ValueError, UnicodeError, RecursionError):
            return "cloud_config_invalid", {}
        key = policy.selected_key(cfg=cfg)
        settings, cloud_errors = policy.resolve_settings(cfg)
        if errors or policy.blocking_errors(cloud_errors):
            return "cloud_config_invalid", {}
        if not key:
            # Jev-only installations share the standing stop. A disabled
            # or unreadable cloud key must not bypass the usual resume checks.
            if (not policy.stopped(SimpleNamespace(db=db)) or not jev.api_key()
                    or any(mcs_util.private_env_problem(module.KEY_ENV, stored=True) != "key_missing"
                           for module in provider_registry.PROVIDER_MODULES.values())):
                return "no_api_key", {}
        if (not all(policy.pricing_valid(model=model) for model in cloud_profile_contract.configured_models(cfg, settings))
                or cloud_usage_tally.usage_report(SimpleNamespace(db=db))["pricing_unverified"]):
            return "pricing_unverified", {}
        if key:
            # Jev has no cloud history scope and cannot clear a provider's billing stop.
            policy.capture_history_tx(db, req["command_id"], now, continuous=True)
            from cloud_circuit import reset_cloud_circuits_tx
            reset_cloud_circuits_tx(db, policy.PROVIDERS, now)
    content = "paused" if req["cmd"] == "ops.cloud_stop" else "running"
    meta = {"command_id": req["command_id"], "actor": req["actor"], "reason": req["reason"]}
    db.execute("INSERT INTO artifacts(kind,content,model,meta,created_at) VALUES(?,?,?,?,?)",
        ("cloud_control", content, "", json.dumps(meta, ensure_ascii=False), now))
    return None, {"reason": req["reason"], "control": content}


def command(args):
    action = args.cloud_action
    try:
        try:
            cfg = mcs_util._load_config(str(Path(mcs_util.HOME) / "config.json")) or {}
        except mcs_util.ProviderSettingsUnreadable:
            if action != "stop":  # stop stays recordable without readable settings
                raise
            cfg = {}
        except (OSError, ValueError, TypeError, RecursionError):
            cfg = {}
        if action == "local-rebuild-plan":
            import extract_llm_local_rebuild as local_rebuild
            with _reader(seconds=FULL_READ_SECONDS) as (db, _deadline):
                tally_budget = []

                @contextmanager
                def tally_reader():
                    with _reader_phase(db, rows=TALLY_READ_ROWS, size=TALLY_READ_BYTES,
                                       reason="tally_budget_exceeded"):
                        tally_budget.append(db.row_factory.budget)
                        yield
                try:
                    with _reader_phase(db, rows=REBUILD_HISTORY_READ_ROWS, size=REBUILD_HISTORY_READ_BYTES,
                                       reason="local_rebuild_history_budget_exceeded"):
                        result = local_rebuild.preview(SimpleNamespace(db=db), limit=args.limit, after=args.after,
                                                       stop=(_ReaderLimit,), tally_reader=tally_reader)
                finally:
                    stopped = getattr(db.row_factory, 'stop_reason', None)
                # the tally phase's measured use against its own limits (counts only)
                result['tally_read'] = ({'rows': tally_budget[0]['rows_used'], 'bytes': tally_budget[0]['bytes_used'],
                                         'rows_limit': TALLY_READ_ROWS, 'bytes_limit': TALLY_READ_BYTES}
                                        if tally_budget else None)
                result['stop_reason'] = stopped if stopped in (
                    'read_deadline', 'observation_budget_exceeded', 'tally_budget_exceeded',
                    'local_rebuild_history_budget_exceeded') else (
                    None if result['state'] != 'partial' else 'read_interrupted')
            if args.out is not None and result["plan"] is not None:
                from safe_io import atomic_write
                atomic_write(str(args.out), lambda f: json.dump(result["plan"], f, ensure_ascii=False), mode=0o600)
            print(json.dumps({k: v for k, v in result.items() if k != "plan"}
                             | {"planned": len(result["plan"]["units"]) if result["plan"] else 0},
                             ensure_ascii=False, indent=2))
            return 0 if result["state"] in ("complete", "bundle_full") else 1
        if action == "context-reset-plan":
            result = _context_reset_preview(cfg)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["refusal"] is None else 1
        if action in ("stop", "resume", "local-rebuild-approve", "context-reset"):
            from writer_lock import code_stamp
            expected_code = code_stamp()
            if not args.confirm_human or not mcs_util.valid_text(args.reason, 2000):
                print("--confirm-human と --reason による人の確認が必要です")
                return 1
            from ledger import Ledger
            import mcs_requests
            import notify_spool
            req = {"version": 1, "cmd": "ops.cloud_" + action,
                "command_id": args.command_id or str(uuid.uuid4()), "actor": args.actor,
                "human_confirmed": True, "project_id": None, "reason": args.reason}
            if action == "context-reset":
                import patient_context_reset
                req["cmd"] = "ops.patient_context_reset"
                req["preview_hash"] = args.preview_hash
                # replaced by the real copy under the run lock; the envelope is validated before that
                req["backup"] = {"name": patient_context_reset.BACKUP_PREFIX + "pending.db", "bytes": 1,
                                 "sha256": "0" * 64}
                # Refuse before copying the database: a refused or replayed reset leaves no backup behind.
                if args.command_id:
                    with _reader() as (db, _deadline):
                        old = db.execute("SELECT receipt_json FROM command_receipts WHERE command_id=?",
                                         (args.command_id,)).fetchone()
                    if old is not None:
                        receipt = json.loads(old["receipt_json"])
                        if receipt.get("outcome") == "applied" and "erased" not in receipt:
                            # another operation's id: the shared receipt contract calls this a conflict
                            receipt = {"command_id": args.command_id, "outcome": "rejected",
                                       "error": "command_id_conflict"}
                        print(json.dumps({k: receipt.get(k) for k in ("command_id", "outcome", "error", "backup",
                                                                      "erased", "carryover") if k in receipt},
                                         ensure_ascii=False))
                        return 0 if receipt.get("outcome") == "applied" else 1
                found = _context_reset_preview(cfg)
                if found["refusal"] is not None or found["preview_hash"] != args.preview_hash:
                    print(json.dumps({"outcome": "rejected", "error": found["refusal"] or "preview_changed"}
                                     | ({"stop_reason": found["stop_reason"]} if "stop_reason" in found else {}),
                                     ensure_ascii=False))
                    return 1
            if action == "local-rebuild-approve":
                # One bundle per human confirmation; the plan file comes from local-rebuild-plan.
                from safe_io import read_regular_nofollow
                req["cmd"] = "ops.cloud_local_rebuild_approve"
                req["plan"] = mcs_util.strict_json(read_regular_nofollow(str(args.plan), 65536, ValueError))
            # Validate before opening a writer; malformed CLI input never creates a ledger.
            error = mcs_requests.validate(req)
            if error:
                print("クラウド操作: 指定を確認してください（" + error + "）")
                return 1
            path = Path(mcs_util.HOME) / "data" / "ledger.db"
            if path.is_symlink() or not path.is_file():
                raise ValueError("ledger_unavailable")
            import locked_command
            lock_fd = locked_command.wait_writer(str(path.parent / "run.lock"),
                                                 str(path.parent / "update_in_progress.marker"), expected_code)
            if lock_fd is None:
                print("クラウド操作: ほかの保存処理が終わってから再試行してください")
                return 3
            copy = None
            try:
                if (path.parent / "update_in_progress.marker").exists() or code_stamp() != expected_code:
                    raise ValueError("update_in_progress")
                if notify_spool.restore_writer_hold(str(path.parent)) is not None:
                    raise ValueError("restore_in_progress")
                if action == "context-reset":
                    # The owner's order: back up under the run lock, before the erasing transaction.
                    import hashlib
                    import local_backup
                    try:
                        copy = local_backup.reset_backup(str(path))
                    except local_backup.MaintenanceError as error:
                        print(json.dumps({"outcome": "rejected", "error": str(error)}, ensure_ascii=False))
                        return 1
                    digest = hashlib.sha256()
                    with open(copy, "rb") as stream:
                        for block in iter(lambda: stream.read(1 << 20), b""):
                            digest.update(block)
                    req["backup"] = {"name": os.path.basename(copy), "bytes": os.path.getsize(copy),
                                     "sha256": digest.hexdigest()}
                with closing(Ledger(str(path))) as ledger:
                    receipt = mcs_requests.apply_command(ledger, req)
                if action == "context-reset" and receipt.get("outcome") != "applied":
                    # Nothing was erased, so the copy restores nothing; an exception keeps it (below).
                    os.unlink(copy)
            except BaseException:
                if copy is not None:
                    print(json.dumps({"backup_kept": os.path.basename(copy)}, ensure_ascii=False))
                raise
            finally:
                os.close(lock_fd)
            print(json.dumps({k: receipt.get(k) for k in ("command_id", "outcome", "error", "control", "approved",
                                                          "backup", "erased", "carryover") if k in receipt},
                             ensure_ascii=False))
            return 0 if receipt["outcome"] == "applied" else 1
        if action == "outstanding":
            import cloud_observation
            try:
                full = getattr(args, "full", False) is True
                with _reader(seconds=FULL_READ_SECONDS if full else None) as (db, _deadline):
                    result = cloud_observation.observe(db, full=full)
            except (OSError, ValueError, sqlite3.Error):
                result = cloud_observation.unknown("observation_unavailable")
            actions = _outstanding_next_actions(result)
            if actions:
                result = {**result, "next_actions": actions}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["state"] == "complete" else 1
        report = observe(cfg, days=getattr(args, "days", 14), since=getattr(args, "since", None), project=getattr(args, "project", None),
                         evidence_holds_wanted=action in ("plan", "estimate"),
                         full=getattr(args, "full", False) is True)
        log_verified = "artifact_log" in report.get("sections_verified", ("artifact_log",))
        if action == "log":
            result = {"entries": report["log"] if log_verified else None}
        elif action == "compare":
            result = _comparison_report(report["log"]) if log_verified else {"comparisons": None}
        else:
            result = {k: v for k, v in report.items() if k != "log"}
        if action in ("log", "compare") and report.get("state") == "partial":
            result["observation"] = {key: report[key]
                                     for key in ("state", "incomplete_reason", "interrupted_section")}
            if not log_verified:
                result["observation"]["log_reason"] = report["section_reasons"]["artifact_log"]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print("件数・文字数からの試算です。Unicode文字数は実トークン数ではなく、修復・再試行・追加文脈の量は確定していません。")
        return 0
    except (OSError, ValueError, sqlite3.Error, policy.AnthropicError, mcs_util.ProviderSettingsUnreadable):
        print("クラウド処理: 設定または保存記録を確認できません。本文や認証情報は表示していません")
        return 1


def add_parsers(sub):
    p = sub.add_parser(
        "cloud-llm", prog="mcs cloud-llm", help="外部AIの利用量・予算を確認し、費用を試算します",
        description="外部AIの利用状況と費用を確認します。試算で外部AIへの送信は行いません。\n"
                    "予算の確認と設定は mcs cloud-llm budget --help を参照してください。")
    actions = p.add_subparsers(dest="cloud_action", required=True, metavar="操作")
    for action, label in (("plan", "保存済みの情報から件数と費用を試算する"),
                          ("estimate", "件数と費用を試算する（plan と同じ結果）"),
                          ("log", "利用履歴を表示する"),
                          ("compare", "ローカルAIと外部AIの比較結果を集計する")):
        q = actions.add_parser(action, help=label, description=label)
        q.add_argument("--days", type=int, default=14, help="集計する日数（既定14日）")
        q.add_argument("--since", help="集計の開始日（日本時間の YYYY-MM-DD）")
        if action != "compare":
            q.add_argument("--full", action="store_true",
                           help="既定の上限（全体で最長45秒、項目ごとに10万件・16MiB）では確認しきれないとき、上限を広げて確認（最長5分）")
        if action == "log":
            q.add_argument("--project", type=int, help="対象を絞り込むMCSプロジェクトID")
        q.set_defaults(fn=command)
    q = actions.add_parser("outstanding", help="未精算の外部AI利用記録を確認（送信しない）")
    q.add_argument("--full", action="store_true",
                   help="既定の上限（5秒・10万件・16MiB）で確認しきれないとき、5分・200万件・8GiBまで広げて照合")
    q.set_defaults(fn=command, cloud_action="outstanding")
    q = actions.add_parser("providers", help="AI利用先・優先順位・API別予算を表示・設定します")
    q.add_argument("--provider", choices=(*provider_registry.CLOUD_PROVIDERS, "auto"))
    q.add_argument("--priority", choices=(",".join(provider_registry.CLOUD_PROVIDERS),
                                          ",".join(reversed(provider_registry.CLOUD_PROVIDERS))))
    for provider in policy.PROVIDERS:
        q.add_argument(f"--{provider}-daily-usd")
        q.add_argument(f"--{provider}-monthly-usd")
    for provider, module in provider_registry.PROVIDER_MODULES.items():
        for purpose in sorted(module.PROFILE_PURPOSES):
            label = purpose.replace("_", "-")
            # The older unprefixed flags keep naming the legacy profiles provider.
            flags = ([f"--{label}-profile"] if provider == provider_registry.LEGACY_PROFILES_PROVIDER else []
                     ) + [f"--{provider}-{label}-profile"]
            q.add_argument(*flags, dest=f"{provider}_{purpose}_profile",
                           choices=sorted(module.PROFILE_DEFINITIONS), help=f"{provider} の {purpose} 用profile")
    q.set_defaults(fn=cloud_provider_cli.providers_command, cloud_action="providers")
    q = actions.add_parser("budget", help="外部AI合計の費用上限（1日・1か月・期間、ドル）と送信の終了日時を表示・設定します")
    q.add_argument("--daily-usd", dest="daily_usd",
                   help=f"1日の合計上限（ドル、設定省略時{policy.DEFAULT_DAILY_COST_LIMIT_USD}）。none でこの上限を解除")
    q.add_argument("--monthly-usd", dest="monthly_usd",
                   help=f"1か月の合計上限（ドル、設定省略時{policy.DEFAULT_MONTHLY_COST_LIMIT_USD}）。none でこの上限を解除")
    q.add_argument("--period-usd", dest="period_usd",
                   help="期間全体の上限（ドル）。開始は --from、未指定なら今。none で解除")
    q.add_argument("--from", dest="window_from", help="期間の開始（2026-10-28 または時差付きISO時刻）")
    q.add_argument("--until", help="送信の終了（2026-10-30 はその日の23:59:59）。AnthropicとOpenAIに設定。Jevの期限は変更しません。none で解除")
    q.add_argument("--reextract-backlog-until", dest="reextract_backlog_until",
                   help="保存済み投稿の再抽出のクラウド送信をこの日時までにする。未設定の既定は、期間上限か全体と提供元別の日額・月額上限がある間は期限なしで送信。none で停止")
    q.add_argument("--semantic-backlog-until", dest="semantic_backlog_until",
                   help="意味解析の未処理分のクラウド送信をこの日時までにする。未設定の既定と費用上限の条件は再抽出と同じ。none で停止")
    q.add_argument("--history", type=int, metavar="N",
                   help=f"上限の変更記録を新しい順にN件（1〜{cloud_budget_cli._LIMIT_HISTORY_MAX}）表示。記録はこの版以降の分割形式の保存だけ")
    q.set_defaults(fn=cloud_budget_cli.budget_command, cloud_action="budget")
    for action in ("stop", "resume"):
        title = "外部AIへの送信を" + ("停止" if action == "stop" else "再開")
        notice = "停止の操作には本人の確認と理由の記録が必要です。" if action == "stop" else (
            "再開後は送信と費用が発生する場合があります。\n"
            "DB復元後は同じ内容を再送する可能性があります。先に提供元の利用明細を確認してください。")
        q = actions.add_parser(action, help=title + "（本人の確認と記録が必要）",
                               description=title + "します。\n" + notice)
        q.add_argument("--confirm-human", action="store_true", help="内容を確認した本人が実行時に指定します（必須）")
        q.add_argument("--reason", required=True, help="実際に確認した理由。患者情報や認証情報は含めないでください")
        q.add_argument("--actor", default="local-human", help="確認者の識別子（既定 local-human）")
        q.add_argument("--command-id", help="同じ操作を再試行する場合の承認記録UUID")
        q.set_defaults(fn=command, cloud_action=action)
    q = actions.add_parser("local-rebuild-plan", help="支払い済みで回答が保存されていない再抽出のうち、ローカルで作り直せる束を確認（送信・変更しない）")
    q.add_argument("--limit", type=int, default=20, help="1束の件数（20以下）")
    q.add_argument("--after", type=int, help="前回の出力の next_after。この message_id より古い候補から確かめる")
    q.add_argument("--out", type=Path, help="承認に使う束の計画を書き出すファイル")
    q.set_defaults(fn=command, cloud_action="local-rebuild-plan")
    q = actions.add_parser("context-reset-plan", help="患者コンテキストの消去で消える件数・引き継ぐ使用額・実行できない理由を確認（変更しない）")
    q.set_defaults(fn=command, cloud_action="context-reset-plan")
    q = actions.add_parser("context-reset", help="人の確認と記録を伴い、バックアップを取ってから患者コンテキストの結果とその外部AI記録を消去")
    q.add_argument("--preview-hash", required=True, help="context-reset-plan が表示した preview_hash")
    q.add_argument("--confirm-human", action="store_true")
    q.add_argument("--reason", required=True)
    q.add_argument("--actor", default="local-human")
    q.add_argument("--command-id", help="結果が不明だった同じ消去を確かめる場合の承認記録UUID")
    q.set_defaults(fn=command, cloud_action="context-reset")
    q = actions.add_parser("local-rebuild-approve", help="人の確認と記録を伴い、確認した1束のローカルでの作り直しを承認")
    q.add_argument("--plan", type=Path, required=True)
    q.add_argument("--confirm-human", action="store_true")
    q.add_argument("--reason", required=True)
    q.add_argument("--actor", default="local-human")
    q.add_argument("--command-id", help="結果が不明だった同じ承認を確かめる場合の承認記録UUID。拒否された束は計画を作り直し、新しいUUIDで承認")
    q.set_defaults(fn=command, cloud_action="local-rebuild-approve")
