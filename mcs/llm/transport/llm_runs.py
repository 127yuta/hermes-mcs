"""What one comparison of several local models keeps on disk, for the program that runs it and the screen.

``~/.mcs-llm-switch/runs/<run>/`` holds the fixed plan, the state, a request to stop, the lock of the
process that carries it out, and the results. This module only reads and writes those files: the order of
the models and the measurements belong to ``scripts/evaluation/local_backend_run.py``, stopping and
starting a model to ``llm_transition``.

The plan, the state and ``status`` carry identifiers, codes and counts only. ``results/`` holds synthetic
inputs' answers and stays inside the folder.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import os
import re
import secrets
import time

import llm_candidates
import llm_operation
import llm_switch as sw
import mcs_util
import safe_io

VERSION = 1
LIMIT = 1024 * 1024
LOCK_WAIT_S = 2                 # ``alive`` holds the lock for an instant
CONDITIONS = ("short", "long")
PHASES = ("planned", "preparing", "measuring", "switching", "restoring", "finished")
OUTCOMES = ("completed", "stopped", "unrestored")
COUNTS = ("completed", "failed", "truncated", "unsupported", "not_run")     # of attempts
_RUN = re.compile(r"[a-z0-9-]{1,40}")
_RESULT = re.compile(r"[a-z]{1,20}")

MESSAGES = {
    "llm_run_cancelled": "比較を中止しました",
    "llm_run_deadline": "比較の時間の上限に達したため、残りを測らずに終えました",
    "llm_run_disabled": "モデルの比較が許可されていません。profile.json の web_switch と web_benchmark を確認してください",
    "llm_run_disk_low": "ディスクの空きが少ないため、残りを測らずに終えました",
    "llm_run_failed": "比較を続けられない問題が起きたため、残りを測らずに終えました",
    "llm_run_finished": "この比較はすでに実行されています。新しい計画を作ってください",
    "llm_run_invalid": "比較の計画を読み取れません。新しい計画を作ってください",
    "llm_run_memory_pressure": "メモリの圧迫が続いたため、残りを測らずに終えました",
    "llm_run_no_response": "モデルが応答しないか、要求を送れなかったため、残りを測らずに終えました",
    "llm_run_not_ready": "選んだ候補に測れないものがあります。登録とファイルを確認し、"
                         "llm_candidates.py fingerprint を実行してから、新しい計画を作ってください",
    "llm_run_plan_failed": "モデルの起動計画を確認できません。登録と Strata の設定を確認してください",
    "llm_run_write_failed": "測定の結果を保存できないため、残りを測らずに終えました",
}


class RunRefused(sw.Refused):
    """Why a comparison did not start, or ended before all of it was measured."""

    def __init__(self, code):
        super().__init__(f"{code}: {MESSAGES[code]}")
        self.code, self.untouched = code, True      # whether no model was stopped for it


def folder(run):
    if not isinstance(run, str) or not _RUN.fullmatch(run):
        raise RunRefused("llm_run_invalid")
    return sw.ROOT / "runs" / run


def _write(path, data):
    safe_io.atomic_write(str(path), lambda stream: json.dump(data, stream, ensure_ascii=False, allow_nan=False),
                         0o600, makedirs=False)


def _read(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            raw = stream.read(LIMIT + 1)
        data = mcs_util.strict_json(raw.decode()) if len(raw) <= LIMIT else None
    except (OSError, ValueError, RecursionError):
        raise RunRefused("llm_run_invalid") from None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise RunRefused("llm_run_invalid")
    return data


# ---- plan and state ----

def create(plan, selection):
    """Keep a plan of ``llm_candidates.plan(selection)`` and return the name of its run. Starts nothing."""
    run = f"{int(time.time())}-{secrets.token_hex(4)}"
    place = folder(run)
    place.parent.mkdir(mode=0o700, exist_ok=True)
    place.mkdir(mode=0o700)
    (place / "results").mkdir(mode=0o700)
    _write(place / "plan.json", {
        "version": VERSION, "run": run, "plan_id": plan.plan_id, "selection": list(selection),
        "tenant_home": mcs_util.HOME, "created": int(time.time()), "plan": plan.public()})
    write_state(run, {
        "phase": "planned", "outcome": None, "code": None, "restored": None, "waiting": None,
        "position": None, "candidates": len(plan.order), "condition": None,
        "condition_done": 0, "condition_planned": 0, "done": 0, "planned": None,
        "counts": dict.fromkeys(COUNTS, 0)})
    return run


def read_plan(run):
    data = _read(folder(run) / "plan.json")
    if (data.get("run") != run or not isinstance(data.get("plan_id"), str)
            or not isinstance(data.get("selection"), list)):
        raise RunRefused("llm_run_invalid")
    return data


def write_state(run, state):
    _write(folder(run) / "state.json", dict(state, version=VERSION, run=run, updated=int(time.time())))


def read_state(run):
    data = _read(folder(run) / "state.json")
    if data.get("run") != run or data.get("phase") not in PHASES:
        raise RunRefused("llm_run_invalid")
    return data


# ---- stopping, and whether it still runs ----

def cancel(run):
    """Ask the run to stop. It works from any process: the run looks for the file before each request."""
    place = folder(run)
    if not (place / "plan.json").exists():
        raise RunRefused("llm_run_invalid")
    os.close(os.open(place / "cancel", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600))


def cancelled(run):
    return os.path.lexists(folder(run) / "cancel")


@contextmanager
def held(run):
    """The lock of the process that carries the run out, from before its first check to its last write."""
    if not (folder(run) / "plan.json").exists():
        raise RunRefused("llm_run_invalid")
    with ExitStack() as stack:
        try:
            stack.enter_context(sw.guard(folder(run) / "lock", wait_s=LOCK_WAIT_S))
        except sw.SwitchBusy:
            raise llm_operation.OperationRefused("llm_operation_busy") from None
        yield


def alive(run):
    path = folder(run) / "lock"
    if not path.exists():
        return False
    try:
        with sw.guard(path, False):
            return False
    except sw.SwitchBusy:
        return True


def status(run):
    """The state as the files and the lock show it now, also after a restart of the screen's server.

    ``interrupted``: the process ended without its last write. ``recovery_required``: this run's recovery
    record is left and nobody is working on it. ``transition``: the step of the change of model."""
    running, state = alive(run), read_state(run)    # in this order: a run that ends in between has written its state
    record = _recovery(run)
    return dict(state, alive=running, cancel_requested=cancelled(run), transition=record,
                interrupted=not running and state["phase"] not in ("planned", "finished"),
                recovery_required=not running and record is not None)


def _recovery(run):
    """The phase in the recovery record when it belongs to this run."""
    try:
        with open(sw.ROOT / "restore.json", "rb") as stream:
            record = json.loads(stream.read(4 * LIMIT))
        return str(record["phase"]) if record["run"] == run else None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


# ---- results ----

def write_result(run, position, name, data):
    """``results/<position>/<name>.json``: position 0 is the original model, then the order of the plan."""
    if type(position) is not int or not 0 <= position <= llm_candidates.LIMIT + 2 or not _RESULT.fullmatch(name):
        raise ValueError("llm_run_invalid")
    place = folder(run) / "results" / str(position)
    place.mkdir(mode=0o700, exist_ok=True)
    _write(place / (name + ".json"), dict(data, version=VERSION, run=run, position=position))


def read_result(run, position, name):
    """One result, or None when that part was not measured."""
    path = folder(run) / "results" / str(int(position)) / (name + ".json")
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            data = json.loads(stream.read())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise RunRefused("llm_run_invalid") from None
    if not isinstance(data, dict) or data.get("version") != VERSION or data.get("run") != run:
        raise RunRefused("llm_run_invalid")
    return data
