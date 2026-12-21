"""Own the one production decision to reopen the shared LLM admission epoch.

The health watch calls ``run`` while it holds ``health_watch.lock``; no other
process opens the epoch. The epoch reopens only when the AI server that listens
on the configured endpoint started after the epoch closed: a request accepted
before the closure died with the earlier server process. Idle ``/slots`` samples
never prove that alone; they are only a second condition. Every probe that fails
or answers ambiguously leaves the epoch closed until the next watch.
"""
from __future__ import annotations

import os
import subprocess
import time
import urllib.parse

import bounded_http
import llm_admission

LSOF_TIMEOUT_S = 5
SLOTS_TIMEOUT_S = 5


def _listener_pids(endpoint: str) -> set[int]:
    """Processes listening on the endpoint's port; empty when that is unknown."""
    lsof = next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof")
                 if os.access(p, os.X_OK)), None)
    if lsof is None:
        return set()
    try:
        port = urllib.parse.urlsplit(endpoint).port or 80
        listing = subprocess.run(
            [lsof, "-nP", "-a", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"],
            capture_output=True, text=True, timeout=LSOF_TIMEOUT_S, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return set()
    if listing.returncode != 0:
        return set()
    return {int(line[1:]) for line in listing.stdout.splitlines()
            if line[:1] == "p" and line[1:].isdigit()}


def _unproven(broker, endpoint: str) -> str | None:
    """Fixed reason why the backend is not proven empty, or None when it is."""
    import environment_diagnostics
    import local_llm
    fenced_until = broker.fenced_until()
    if fenced_until is None:
        return "closed_at_unknown"
    if not bounded_http.loopback_endpoint_allowed(endpoint):
        return "endpoint_not_loopback"
    pids = _listener_pids(endpoint)
    if not pids:
        return "server_not_observed"
    for pid in sorted(pids):
        # ps truncates to whole seconds, so a tie is not proof of a later start.
        started = environment_diagnostics.process_started_at(pid)
        if started is None:
            return "server_start_unknown"
        if started > time.time():
            return "clock_unverified"
        if started <= fenced_until:
            return "server_not_restarted"
    if not local_llm._slots_idle(endpoint, time.monotonic() + SLOTS_TIMEOUT_S):
        return "server_busy"
    return None


def _suspend() -> None:
    """While admission is off, stop an existing epoch from being continued later."""
    import local_llm
    import mcs_util
    path = os.environ.get("MCS_LLM_ADMISSION") or ""
    if path in ("", "0", "1"):
        path = os.path.join(mcs_util.HOME, "data", "llm_admission.db")
    if llm_admission.recorded_state(path) in (None, "dirty"):
        return
    broker = llm_admission.Broker(path, slots=local_llm.SLOT_COUNT)
    try:
        broker.suspend()
    finally:
        broker.close()


def run(cfg: dict) -> dict | None:
    """Reopen a closed epoch once the backend is proven empty.

    Returns None while admission is off (an existing epoch is then marked as
    not continuable), otherwise the epoch state and, unless
    it was already open, a fixed reason code."""
    import local_llm
    if not local_llm.admission_setting(cfg)[0]:
        _suspend()
        return None
    path = local_llm._admission_db_path()
    if not path:
        return {"state": "unknown", "reason": "path_unset"}
    if llm_admission.recorded_state(path) == "open":
        return {"state": "open"}
    endpoint, _model = local_llm.resolve(cfg)
    broker = llm_admission.Broker(path, slots=local_llm.SLOT_COUNT)
    try:
        broker.resume()
        if broker.is_open():
            return {"state": "open"}
        reason = None

        def verify_empty() -> bool:
            nonlocal reason
            reason = _unproven(broker, endpoint)
            return reason is None

        if broker.open_epoch(verify_empty):
            return {"state": "open", "reason": "reopened"}
        return {"state": "closed", "reason": reason or "epoch_changed"}
    finally:
        broker.close()
