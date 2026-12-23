"""Office-scoped LLM observations. Never connect to an inference service or open a live ledger."""
from pathlib import Path
import sqlite3
import time

import cloud_llm_status
import external_transfer
import homecare_store
import llm_availability
import local_chat_models
import mcs_util
import operational_status
import provider_registry
from llm_activity import read_metric


def office(handler):
    """Bind the board to this installation before reading its health, settings or key presence."""
    if not local_chat_models.allowed(handler):
        return None
    server = handler.server
    try:
        root = Path(mcs_util.HOME).resolve()
        data = root / "data"
        if (data.resolve() != data or Path(server.homecare).resolve() != homecare_store.default_path(root)
                or Path(server.snapshot).resolve() != data / "snapshots" / "ledger-snapshot.db"
                or server.tailnet_host and Path(server.access_log_dir).resolve() != data):
            return None
        return root
    except (OSError, ValueError, RuntimeError, TypeError):
        return None


def key_states(root):
    states = {}
    for name, module in provider_registry.PROVIDER_MODULES.items():
        problem = mcs_util.private_env_problem(module.KEY_ENV, root)
        states[name] = ("saved" if problem is None else
                        "missing" if problem in ("env_file_missing", "key_missing") else "invalid")
    return states


def status(handler, query):
    root = office(handler)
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
        policy = cloud_llm_status.destinations(cfg, present, external_transfer.status(root), now)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        policy = None
    endpoint = llm_availability.recorded_health(root / "data" / llm_availability.HEALTH_FILE)
    report = {"at": now, "local": health.get("local_activity"), "endpoint": endpoint, "keys": keys, "policy": policy,
              "cloud": None, "stops": None}
    try:
        with handler._view() as view:
            report["cloud"] = read_metric(view.db, 2, lambda: cloud_llm_status.activity(view, now))
            report["stops"] = read_metric(view.db, 2, lambda: cloud_llm_status.stops(view.db))
    except (OSError, sqlite3.Error, ValueError):
        pass  # Health and key presence are useful even before the first publication.
    handler._json(200, report)
