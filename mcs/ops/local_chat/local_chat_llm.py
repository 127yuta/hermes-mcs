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


def key_states(root):
    states = {}
    for name, module in provider_registry.PROVIDER_MODULES.items():
        problem = mcs_util.private_env_problem(module.KEY_ENV, root)
        states[name] = ("saved" if problem is None else
                        "missing" if problem in ("env_file_missing", "key_missing") else "invalid")
    return states


def destinations(root, cfg, present, review, now):
    """Only cloud keys can change in a preview. Resolve Jev on the same installation each time."""
    jev_key_present = cfg is not None and semantic_policy.runtime_key_present(cfg, root)
    return cloud_llm_status.destinations(cfg, present, review, now, jev_key_present=jev_key_present)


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
    present = {name for name, state in keys.items() if state == "saved"}
    cfg = mcs_util.load_config_checked(root / "config.json")
    try:
        policy = destinations(root, cfg, present, external_transfer.status(root), now)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        policy = None
    endpoint = llm_availability.recorded_health(llm_availability.health_path(root / "data"))
    report = {"at": now, "local": health.get("local_activity"), "endpoint": endpoint, "keys": keys, "policy": policy,
              "cloud": None, "stops": None}
    try:
        with handler._view() as view:
            report["cloud"] = read_metric(view.db, 2, lambda: cloud_llm_status.activity(view, now))
            report["stops"] = read_metric(view.db, 2, lambda: cloud_llm_status.stops(view.db))
    except (OSError, sqlite3.Error, ValueError):
        pass  # Health and key presence are useful even before the first publication.
    handler._json(200, report)
