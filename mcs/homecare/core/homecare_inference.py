"""在宅台帳から順に推論を依頼し、全体の検査済みの値か理由を返す。"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
import subprocess
import sys
import time

import homecare_inference_contract as contract
import local_llm
from mcs_util import canonical, payload_hash, strict_json
from owned_process import run_owned

WORKER = Path(__file__).with_name("homecare_inference_worker.py")
MAX_PARTS = 32
WORKER_GRACE = 30
LONG_RUN_STREAK = 3
FAILURES = ("busy", "unavailable", "timeout", "invalid", "too_long")


class StaleRequest(Exception):
    """The request changed before the worker could start."""


def _environment(root):
    env = {key: os.environ[key] for key in ("HOME", "PATH", "MCS_LLM_ADMISSION") if key in os.environ}
    env.update(MCS_ROOT=str(root), MCS_LLM_SCHEDULE_DIR=str(root / "data"), MCS_LLM_WORK_CLASS="BACKLOG",
               MCS_LLM_RESERVE_REALTIME="1")
    return env


def call_budget(purpose, prompt):
    """One unsplit local call, including queueing and the worker's retirement allowance."""
    return local_llm.wire_floor(purpose.system + prompt, purpose.max_tokens) + contract.WAIT + WORKER_GRACE


def ask(db, registry, code, material, cfg, *, root, source=None, checkpoint=None, spawn_guard=None, cache=None):
    """Blocking call for a background worker only. No transaction is held while waiting.

    The only ledger writes are the per-part results of a ``long_run`` purpose, through ``cache``."""
    root = Path(root).resolve()
    try:
        if contract.readiness(db, registry, code, cfg, root=root) != "ready":
            return "unavailable", None
        purpose = registry.inferences[code]
        data = contract.project(purpose, material)
        if contract.uses_cloud(db, registry, code) != (source is not None):
            return "unavailable", None
        if source is not None:
            from homecare_inference_cloud import verified
            if material != data or verified(db, purpose, source) != data:
                return "invalid", None
        target = contract.resolve(db, registry, code, cfg, root)
        deadline = time.monotonic() + contract.LIMIT
        if purpose.split is None:
            if checkpoint is not None and not checkpoint(0, 0):
                return "stale", None
            return _one(code, purpose, data, target, root, source, deadline, spawn_guard)
        # Cloud workers reload the whole source row. Never substitute that row for a part.
        if source is not None or checkpoint is None:
            return "unavailable", None
        parts = purpose.split(data)
        if not isinstance(parts, list) or not parts:
            return "invalid", None
        if len(parts) > MAX_PARTS:
            return "too_long", None
        parts = [contract.project(purpose, part) for part in parts]
        if any(len(purpose.prompt_text(part)) > purpose.max_chars for part in parts):
            return "too_long", None
        if getattr(purpose, "long_run", False):
            return _long_run(code, purpose, parts, target, root, checkpoint, spawn_guard, cache)
        accepted = []
        for index in range(len(parts) + 1):
            if not checkpoint(index, len(parts)):
                return "stale", None
            if time.monotonic() >= deadline:
                return "timeout", None
            if index == len(parts):
                break
            state, value = _one(code, purpose, parts[index], target, root, None, deadline, spawn_guard)
            if state != "done":
                return state, None
            accepted.append(value)
        value = purpose.merge(accepted)
        return ("done", value) if value is not None else ("invalid", None)
    except (sqlite3.Error, OSError):
        return "unavailable", None
    except (TypeError, ValueError, KeyError, IndexError, RecursionError):
        return "invalid", None


def _long_run(code, purpose, parts, target, root, checkpoint, spawn_guard, cache):
    """A purpose that declares ``long_run`` gets one LIMIT window per part instead of one for the whole run.

    A part that fails is kept as a gap and the run goes on; a finished part is saved through ``cache`` so
    that the next run asks only for the parts still missing. Three failures in a row end the run, because
    the engine is then busy or gone and waiting through every remaining part would only hold a job slot."""
    accepted, failures, streak, last = [], 0, 0, "unavailable"
    model = payload_hash(target)
    for index, part in enumerate(parts):
        if not checkpoint(index, len(parts)):
            return "stale", None
        key = payload_hash([purpose.digest(), model, part])
        value = cache.get(key) if cache is not None else None
        if value is None:
            state, value = _one(code, purpose, part, target, root, None, time.monotonic() + contract.LIMIT,
                                spawn_guard)
            if state == "stale":
                return "stale", None
            if state != "done":
                failures, streak, last = failures + 1, streak + 1, state
                if streak >= LONG_RUN_STREAK:
                    return state, None
                accepted.append(purpose.part_failed(part, state))
                continue
            if cache is not None:
                cache.put(key, value)
        streak = 0
        accepted.append(value)
    if not checkpoint(len(parts), len(parts)):
        return "stale", None
    if failures == len(parts):
        return last, None
    value = purpose.merge(accepted)
    return ("done", value) if value is not None else ("invalid", None)


def _one(code, purpose, data, target, root, source, deadline, spawn_guard):
    prompt = purpose.prompt_text(data)
    floor = local_llm.wire_floor(purpose.system + prompt, purpose.max_tokens)
    if len(prompt) > purpose.max_chars or floor + contract.WAIT > contract.LIMIT:
        return "too_long", None
    now = time.monotonic()
    deadline = min(deadline, now + contract.WAIT + floor)
    if now + floor >= deadline:
        return "timeout", None
    payload = {"data": data} if source is None else {"source": source}
    if spawn_guard is not None:
        payload["deadline"] = deadline
    request = canonical(dict(code=code, contract=purpose.digest(), **payload,
                             target=payload_hash(target), remaining=deadline - now))
    if len(request) > 16384:
        return "too_long", None
    try:
        options = {} if spawn_guard is None else {"spawn_guard": spawn_guard(deadline - floor)}
        result = run_owned([sys.executable, "-I", "-B", str(WORKER)], contract.LIMIT + WORKER_GRACE,
                           _environment(root), input_text=request.decode(), deadline=deadline + WORKER_GRACE, **options)
    except StaleRequest:
        return "stale", None
    except subprocess.TimeoutExpired:
        return "timeout", None
    except (OSError, ValueError):
        return "unavailable", None
    if result.returncode:
        return "unavailable", None
    try:
        response = strict_json(result.stdout)
        if type(response) is dict and response.get("state") in FAILURES:
            return response["state"], None
        if (type(response) is not dict or response.get("state") != "answered"
                or type(response.get("answer")) is not dict):
            return "invalid", None
        if time.monotonic() >= deadline:
            return "timeout", None
        value = purpose.accept(data, response["answer"])
        return ("done", value) if value is not None else ("invalid", None)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        return "invalid", None
