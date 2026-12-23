"""Read-only cloud LLM status for the office. Only counts and fixed choices leave this module."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

import cloud_policy
import external_transfer
import llm_activity
import provider_registry
from stats_math import finite_number

PROVIDERS = provider_registry.CLOUD_PROVIDERS


def destinations(cfg, present, review, now):
    """Describe configuration for new MCS work. This never overrides send-time admission."""
    if cfg is None:
        return None
    keyed = present.__contains__
    settings, errors, held = cloud_policy.select_settings(cfg, keyed, lambda: review)
    if errors or cfg.get("provider_unavailable"):
        return None
    offered = cloud_policy.offered_providers(cfg, keyed, lambda: review)
    mode = settings["mode"]
    scope = settings["project_ids"]
    excluded = set(settings["exclude_project_ids"])
    count = None if scope is None else len(set(scope) - excluded)
    window = cloud_policy.setting_block_reason(settings, now=now)
    active = mode in ("on", "shadow")
    if held:
        state = "review"
    elif mode == "dry_run":
        state = "dry_run"
    elif (cfg.get("cloud_llm") or {}).get("mode") == "off":
        state = "off"
    elif not present:
        state = "no_key"
    elif not offered or not active:
        state = "unavailable"
    elif window:
        state = window
    elif count == 0 or not settings["routes"]:
        state = "no_scope"
    else:
        state = mode
    return {"state": state, "providers": list(offered) if state in ("on", "shadow") else [],
            "scope_count": count, "excluded_count": len(excluded),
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
    return {"at": at, "counts": totals, "providers": providers}


def stops(db):
    """Check administrator and per-provider stops in the copy, without making a reservation."""
    ledger = SimpleNamespace(db=db)
    result = {}
    for name in PROVIDERS:
        reason = cloud_policy.global_block_reason(ledger, model=cloud_policy.PROVIDERS[name])
        if reason:
            result[name] = reason if reason in ("paused", "auth_error", "payment_required", "account_suspected",
                                                 "pricing_unverified") else "circuit_open"
    return result
