"""Replicate the hash-chained access log onto an external medium, append-only, and compare the two sides.

The terminal's own chain proves only that each line follows its predecessor: an administrator of the
same machine can delete or rewrite lines and the chain still verifies. The replica on the external
medium is the independent copy reconciliation is measured against (#1196). Replication only ever
appends lines the replica does not have; a line the replica already holds is never rewritten, so
evidence survives even when the terminal side is altered afterwards.
"""
from __future__ import annotations

import json
import os
import re
import time

import access_log

STATE_NAME = "replica-state.json"
_FILE_RE = re.compile(r"access-(\d{4})-(\d{2})\.jsonl")


class ReplicationError(RuntimeError):
    """A fixed failure code; the medium could not take the replica."""


def _complete_lines(path) -> list[bytes]:
    """The newline-terminated lines of one monthly file; a partial tail was never acknowledged."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except FileNotFoundError:
        return []
    return [line + b"\n" for line in data.split(b"\n")[:-1] if line]


def _files(path) -> list[str]:
    try:
        return sorted(name for name in os.listdir(path) if _FILE_RE.fullmatch(name))
    except FileNotFoundError:
        return []


def _require_medium(replica_dir):
    if not os.path.isdir(os.fspath(replica_dir)):
        raise ReplicationError("replica_medium_absent")
    probe = os.path.join(os.fspath(replica_dir), ".write-probe")
    try:
        with open(probe, "wb") as handle:
            handle.write(b"")
        os.remove(probe)
    except OSError as error:
        raise ReplicationError("replica_medium_unwritable") from error


def _compare(terminal_lines, replica_lines):
    """(first differing position or None, lines the terminal lost, lines not yet replicated)."""
    shared = min(len(terminal_lines), len(replica_lines))
    divergence = next((index + 1 for index in range(shared)
                       if terminal_lines[index] != replica_lines[index]), None)
    missing = len(replica_lines) - len(terminal_lines) if len(replica_lines) > len(terminal_lines) else 0
    unreplicated = len(terminal_lines) - len(replica_lines) if divergence is None and len(terminal_lines) > len(replica_lines) else 0
    return divergence, missing, unreplicated


def replicate(data_dir, replica_dir, *, now=None) -> dict:
    """Copy every chained line the replica does not have yet; never rewrite a replicated line.

    A replica line that no longer matches the terminal is evidence of alteration, so the file is
    left exactly as it is and reported as diverged instead of being "repaired" over the evidence.
    """
    _require_medium(replica_dir)
    source = access_log.directory(data_dir)
    copied, diverged, files = 0, [], {}
    for name in _files(source):
        terminal = _complete_lines(os.path.join(source, name))
        replica_path = os.path.join(os.fspath(replica_dir), name)
        held = _complete_lines(replica_path)
        divergence, missing, _unreplicated = _compare(terminal, held)
        if divergence is not None or missing:
            diverged.append(name)
            files[name] = len(held)
            continue
        if len(terminal) > len(held):
            fd = os.open(replica_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, b"".join(terminal[len(held):]))
                os.fsync(fd)
            except OSError as error:
                raise ReplicationError("replica_write_failed") from error
            finally:
                os.close(fd)
            copied += len(terminal) - len(held)
        files[name] = len(terminal)
    state = {"at": round(time.time() if now is None else now, 3), "files": files, "diverged": sorted(diverged)}
    state_path = os.path.join(os.fspath(replica_dir), STATE_NAME)
    tmp = state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, state_path)
    return {"ok": not diverged, "copied": copied, "files": len(files), "diverged": sorted(diverged)}


def reconcile(data_dir, replica_dir) -> dict:
    """Line-by-line comparison; a terminal line missing or altered against the replica is tampering."""
    source = access_log.directory(data_dir)
    names = sorted(set(_files(source)) | set(_files(replica_dir)))
    detail, tampered = [], False
    for name in names:
        if name == STATE_NAME:
            continue
        terminal = _complete_lines(os.path.join(source, name))
        held = _complete_lines(os.path.join(os.fspath(replica_dir), name))
        divergence, missing, unreplicated = _compare(terminal, held)
        altered = divergence is not None
        entry = {"file": name, "terminal_lines": len(terminal), "replica_lines": len(held),
                 "altered_at": divergence, "missing_on_terminal": missing, "unreplicated": unreplicated}
        tampered = tampered or altered or missing > 0
        detail.append(entry)
    return {"ok": not tampered, "tampered": tampered, "files": detail}


def status(data_dir, replica_dir) -> dict:
    """Whether the medium is taking replicas now and when it last did, never claiming what did not happen."""
    if not os.path.isdir(os.fspath(replica_dir)):
        return {"replicating": False, "reason": "replica_medium_absent", "last_replicated_at": None}
    probe = os.path.join(os.fspath(replica_dir), ".write-probe")
    try:
        with open(probe, "wb") as handle:
            handle.write(b"")
        os.remove(probe)
    except OSError:
        return {"replicating": False, "reason": "replica_medium_unwritable", "last_replicated_at": None}
    try:
        with open(os.path.join(os.fspath(replica_dir), STATE_NAME), encoding="utf-8") as handle:
            state = json.load(handle)
    except (FileNotFoundError, ValueError):
        return {"replicating": False, "reason": "never_replicated", "last_replicated_at": None}
    return {"replicating": True, "reason": "", "last_replicated_at": state.get("at"),
            "replica_files": len(state.get("files") or {}), "diverged": state.get("diverged") or []}
