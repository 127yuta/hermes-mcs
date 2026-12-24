"""在宅台帳からローカル推論を一度だけ依頼し、検査済みの値か理由を返す。"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

import homecare_inference_contract as contract
import local_llm
from mcs_util import canonical, payload_hash, strict_json
from owned_process import run_owned

WORKER = Path(__file__).with_name("homecare_inference_worker.py")
FAILURES = ("busy", "unavailable", "timeout", "invalid", "too_long")


def _environment(root):
    env = {key: os.environ[key] for key in ("HOME", "PATH", "MCS_LLM_ADMISSION") if key in os.environ}
    env.update(MCS_ROOT=str(root), MCS_LLM_SCHEDULE_DIR=str(root / "data"), MCS_LLM_WORK_CLASS="BACKLOG",
               MCS_LLM_RESERVE_REALTIME="1")
    return env


def ask(db, registry, code, material, cfg, *, root):
    """Blocking call for a background worker only. No ledger writes or transaction while waiting."""
    root = Path(root).resolve()
    try:
        if contract.readiness(db, registry, code, cfg, root=root) != "ready":
            return "unavailable", None
        purpose = registry.inferences[code]
        data = contract.project(purpose, material)
        prompt = purpose.prompt_text(data)
        floor = local_llm.wire_floor(purpose.system + prompt, purpose.max_tokens)
        if len(prompt) > purpose.max_chars or floor + contract.WAIT > contract.LIMIT:
            return "too_long", None
        deadline = time.monotonic() + contract.WAIT + floor
        request = canonical(dict(code=code, contract=purpose.digest(), data=data,
                                 target=payload_hash(local_llm.resolve(cfg)), remaining=deadline - time.monotonic()))
        if len(request) > 16384:
            return "too_long", None
    except (TypeError, ValueError, RecursionError):
        return "invalid", None
    try:
        result = run_owned([sys.executable, "-I", "-B", str(WORKER)], contract.LIMIT + 30,
                           _environment(root), input_text=request.decode(), deadline=deadline + 30)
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
