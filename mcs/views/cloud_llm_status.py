"""Read-only cloud LLM status for the office. Only counts and fixed choices leave this module."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

import cloud_policy
import generation_store
import llm_activity
import provider_registry
import semantic_policy
from stats_math import finite_number

PROVIDERS = provider_registry.CLOUD_PROVIDERS


def _scope_count(settings):
    scopes = settings["project_ids"]
    return None if scopes is None else len(set(scopes) - set(settings["exclude_project_ids"]))


def transfer_plan(cfg, settings, key_present, transfer_status, *, semantic, now=None):
    """The same scope, spending and route preview for terminal setup and the office screen."""
    scopes = settings["project_ids"]
    count = _scope_count(settings)
    active = settings["mode"] in ("on", "shadow") and key_present(settings["provider"])
    period = cloud_policy.setting_block_reason(settings, now=now)
    stop = period if period in ("expired", "window_history_unverified") else None
    if not stop and any(settings[key] == 0 for key in
                        ("daily_cost_limit_usd", "monthly_cost_limit_usd", "daily_request_budget", "window_budget_usd")):
        stop = "zero_cap"

    def funded(name):
        caps = settings["provider_budgets"].get(name, {})
        return key_present(name) and all(limit > 0 for limit in caps.values())

    planned = active and not stop and count != 0
    offered = cloud_policy.offered_providers(cfg, funded, transfer_status) if planned else ()
    context = planned and "patient_context" in settings["routes"]
    pinned_providers = []
    # A running unit checks its pin in _UnitGuard. Starting another refresh unit
    # (including a resume) must first pass cloud_route_mode for the current service.
    if not stop and "patient_context" in settings["routes"]:
        for name in PROVIDERS:
            if name in offered or not cloud_policy.provider_permitted(settings, name, funded, transfer_status()):
                continue
            pinned, errors, _ = cloud_policy.select_settings(cfg, funded, transfer_status, pinned=name)
            if not errors and pinned["mode"] == "on" and _scope_count(pinned) != 0:
                pinned_providers.append(name)
                # With an implicit scope the disabled new-work view has an empty project
                # list, even if the enabled pinned view would cover all rooms.
                if not planned:
                    count = _scope_count(pinned)
    semantic_count = count
    if semantic["project_ids"] is not None:
        targets = set(semantic["project_ids"]) - set(settings["exclude_project_ids"])
        semantic_count = len(targets if scopes is None else targets.intersection(scopes))
    backlog = []
    if offered and settings["mode"] == "on":
        if "reextract" in settings["routes"] and cloud_policy.reextract_backlog_window(cfg, now=now):
            backlog.append("reextract")
        if ("semantic_backlog" in settings["routes"] and semantic_policy.primary_verdicts_consumed(semantic)
                and not semantic_policy.local_judge(semantic) and semantic_count != 0
                and cloud_policy.semantic_backlog_window(cfg, now=now)):
            backlog.append("semantic_backlog")
    return {"period": period, "stop": stop, "active": active, "planned": planned, "context": context,
            "offered": offered, "continuing": pinned_providers if context else [],
            "in_flight_only": [] if context else pinned_providers, "backlog": backlog, "count": count,
            "semantic_count": semantic_count if "semantic_backlog" in backlog else None}


def destinations(cfg, present, review, now, *, jev_key_present: bool):
    """Describe configuration for new MCS work. This never overrides send-time admission."""
    if cfg is None:
        return None
    keyed = present.__contains__
    settings, errors, held = cloud_policy.select_settings(cfg, keyed, lambda: review)
    if cloud_policy.blocking_errors(errors) or cfg.get("provider_unavailable"):
        return None
    semantic, _ = semantic_policy.semantic_config(cfg, key_present=jev_key_present, transfer_status=lambda: review)
    plan = transfer_plan(cfg, settings, keyed, lambda: review, semantic=semantic, now=now)
    mode = settings["mode"]
    excluded = set(settings["exclude_project_ids"])
    routes = (["patient_context"] if plan["context"] else []) + plan["backlog"]
    # Homecare is opt-in and never a shadow route. Individual purposes and
    # their approvals remain separate from this provider-level preview.
    if (plan["offered"] and mode == "on" and "homecare" in settings["routes"]
            and (cfg.get("cloud_llm") or {}).get("mode") == "on"):
        routes.append("homecare")
    if cloud_policy.COST_LIMIT_REQUIRED in errors:
        state = "cost_limit_required"
    elif held:
        state = "review"
    elif mode == "dry_run":
        state = "dry_run"
    elif (cfg.get("cloud_llm") or {}).get("mode") == "off":
        state = "off"
    elif not present:
        state = "no_key"
    elif not plan["active"]:
        state = "unavailable"
    elif plan["stop"]:
        state = plan["stop"]
    elif not routes:
        state = "no_scope"
    elif not plan["offered"]:
        state = "unavailable"
    elif plan["period"] == "not_started":
        state = "not_started"
    else:
        state = mode
    return {"state": state, "providers": list(plan["offered"]) if routes else [],
            "continuing": plan["continuing"], "in_flight_only": plan["in_flight_only"],
            "routes": routes, "provider_budgets": settings["provider_budgets"],
            "scope_count": plan["count"], "excluded_count": len(excluded),
            "semantic_count": plan["semantic_count"],
            "daily_usd": settings["daily_cost_limit_usd"], "monthly_usd": settings["monthly_cost_limit_usd"],
            "window_usd": settings["window_budget_usd"], "daily_requests": settings["daily_request_budget"]}


def _outcome(raw):
    try:
        meta = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return "unknown"
    code = meta.get("http_class") if isinstance(meta, dict) else None
    if code == "http_200":
        return "responded"
    if code == "not_sent":
        return "not_sent"
    if code in ("transport", "timeout") or isinstance(code, str) and re.fullmatch(r"http_[1-5][0-9]{2}", code):
        return "failed"
    return "unknown"


def activity(view, now):
    """Count recorded responses, including unsuccessful ones, in the published copy's day."""
    at = view.meta["generated_at"]
    if not finite_number(at) or not 0 < at <= now:
        return None
    # The end of this window is fixed by the published copy. Never reuse live
    # policy, provider stops or key state along with these anonymous counts.
    generation = view.meta.get("generation_id")
    if generation:
        key = ("cloud-activity", view.path, at)
        cached = generation_store.get(generation, key)
        if cached is not None:
            return cached
    totals = llm_activity.empty()
    providers = {name: llm_activity.empty() for name in PROVIDERS}
    sql = """SELECT model, meta, created_at FROM artifacts
             WHERE kind='cloud_usage_result' AND created_at BETWEEN ? AND ?"""
    for model, raw, when in view.db.execute(sql, (at - llm_activity.WINDOW, at)):
        if not finite_number(when) or when <= 0:
            return None
        outcome = _outcome(raw)
        llm_activity.record(totals, outcome, when)
        name = cloud_policy.model_provider(model)
        if name in providers:
            llm_activity.record(providers[name], outcome, when)
    result = {"at": at, "counts": totals, "providers": providers}
    if generation:
        generation_store.set_bounded(generation, key, result, group=key[0], limit=2)
    return result


def stops(db):
    """Check administrator and per-provider stops in the copy, without making a reservation."""
    ledger = SimpleNamespace(db=db)
    result = {}
    for name in PROVIDERS:
        reason = cloud_policy.global_block_reason(ledger, model=cloud_policy.PROVIDERS[name])
        if reason:
            if reason == "paused":
                result["jev"] = reason
            result[name] = reason if reason in ("paused", "auth_error", "payment_required", "account_suspected",
                                                 "pricing_unverified") else "circuit_open"
    return result
