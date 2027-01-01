"""Office-scoped LLM observations. Never connect to an inference service or open a live ledger."""
import sqlite3
import time

import cloud_llm_status
import external_transfer
import llm_availability
import local_chat_models
import mcs_util
import operational_status
import provider_registry
import semantic_policy
from llm_activity import read_metric


KEYS = {name: module.KEY_ENV for name, module in provider_registry.PROVIDER_MODULES.items()}
KEYS["jev"] = "TYPESAFE_API_KEY"


def key_states(root):
    states = {}
    for name, key in KEYS.items():
        problem = mcs_util.stored_provider_key_problem(key, root)
        states[name] = ("saved" if problem is None else
                        "missing" if problem in ("env_file_missing", "key_missing") else "invalid")
    return states


def switches(root, keys):
    """Separate explicit opt-in from keys still available to other uses, such as semantic checks."""
    values, other_uses = {}, {}
    for name, key in KEYS.items():
        enabled = mcs_util.provider_enabled(key, root, require_explicit=True)
        values[name] = enabled if keys[name] == "saved" or enabled is None else False
        if (values[name] is False and keys[name] != "missing"
                and mcs_util.private_env_problem(key, root) is None):
            other_uses[name] = "unspecified" if keys[name] == "saved" else "invalid_key"
    return values, other_uses


def active_cloud_keys(keys, enabled):
    return frozenset(name for name in provider_registry.CLOUD_PROVIDERS if enabled[name] and keys[name] == "saved")


def _jev_plan(cfg, present, review, now):
    """Report configured eligibility only. Never count switching on as a successful Jev response."""
    scfg, errors = semantic_policy.semantic_config(cfg, key_present=present, transfer_status=lambda: review)
    scope = scfg["project_ids"]
    if errors:
        return {"state": "invalid"}
    if scfg["mode"] == "off":
        state = "off"
    elif semantic_policy.local_judge(scfg):
        state = "local"
    elif not present:
        state = "inactive"
    elif scfg["jev_held"]:
        state = "review"
    elif not scfg["daily_request_budget"]:
        state = "limit"
    elif scope == []:
        state = "no_scope"
    elif scfg["until"] and mcs_util.until_epoch(scfg["until"]) <= now:
        state = "expired"
    else:
        state = "eligible"
    return {"state": state, "daily_requests": scfg["daily_request_budget"],
            "scope_count": None if scope is None else len(scope), "until": scfg["until"]}


def destinations(root, cfg, present, review, now, *, jev_override=None):
    """Use the proposed Jev setting for a change, and the live one for other providers."""
    jev_key_present = jev_override
    if jev_key_present is None:
        # This plan describes ordinary semantic checks. Patient quality checks require explicit opt-in.
        jev_key_present = cfg is not None and semantic_policy.runtime_key_present(cfg, root)
    plan = cloud_llm_status.destinations(cfg, present, review, now, jev_key_present=jev_key_present)
    if plan is not None:
        plan["jev"] = _jev_plan(cfg, jev_key_present, review, now)
    return plan


def status(handler, query):
    root = local_chat_models.office(handler)
    if root is None:
        return handler._send(403)
    if query:
        return handler._error(400, "bad_request")
    if handler.server.tailnet_host and not handler._audit("view", "system_status", outcome="ok"):
        return handler._send(503)
    now = time.time()
    health = operational_status.stored_status(root, {}, now=now, include_local_llm=True)
    keys = key_states(root)
    enabled, other_uses = switches(root, keys)
    present = active_cloud_keys(keys, enabled)
    cfg = mcs_util.load_config_checked(root / "config.json")
    try:
        policy = destinations(root, cfg, present, external_transfer.status(root), now)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        policy = None
    endpoint = llm_availability.recorded_health(llm_availability.health_path(root / "data"))
    report = {"at": now, "local": health.get("local_activity"), "endpoint": endpoint, "keys": keys, "policy": policy,
              "enabled": enabled, "other_uses": other_uses, "cloud": None, "stops": None}
    try:
        with handler._view() as view:
            report["cloud"] = read_metric(view.db, 2, lambda: cloud_llm_status.activity(view, now))
            report["stops"] = read_metric(view.db, 2, lambda: cloud_llm_status.stops(view.db))
    except (OSError, sqlite3.Error, ValueError):
        pass  # Health and key presence are useful even before the first publication.
    handler._json(200, report)
