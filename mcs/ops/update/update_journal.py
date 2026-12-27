"""Read and atomically publish the updater journal without loading its lifecycle CLI."""
from __future__ import annotations

import errno
import json
import hashlib
import os
import re
import secrets

from safe_io import fdopen_owned, read_json_nofollow


def valid_release_ref(value):
    """Causal journal data only; a saved reference never creates execution authority."""
    fields = {'schema_version', 'root_fingerprint', 'repo_fingerprint', 'operation_id', 'grant_id',
              'plan_sha256', 'release_id', 'target_code_seq', 'target_commit', 'artifact_sha256',
              'lock_sha256', 'target_schema', 'start_receipt_id', 'started_at'}
    if type(value) is not dict or set(value) != fields or value['schema_version'] != 'mcs.release-reference.v1':
        return False
    for key in ('root_fingerprint', 'repo_fingerprint', 'plan_sha256', 'release_id', 'artifact_sha256', 'lock_sha256'):
        if type(value[key]) is not str or re.fullmatch('[0-9a-f]{64}', value[key]) is None:
            return False
    if type(value['target_commit']) is not str or re.fullmatch('[0-9a-f]{40}', value['target_commit']) is None:
        return False
    for key in ('operation_id', 'grant_id', 'start_receipt_id'):
        if type(value[key]) is not str or re.fullmatch(
                '[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}', value[key]) is None:
            return False
    return all(type(value[key]) is int and lower <= value[key] <= 2**53 - 1
               for key, lower in (('target_code_seq', 1), ('target_schema', 1), ('started_at', 0)))

def default_state() -> dict:
    return {"v": 1, "stages": [], "applied": [], "attempts": {},
            "executed": {}, "applying": None}


def record_reverted(state, applied, now):
    """Retire only the confirmed rollback's pending check, preserving both command receipts."""
    reverted = applied[-1]
    state["applied"] = applied[:-1]
    state.setdefault("attempts", {})[reverted.get("tag") or "?"] = {"result": "rolled_back", "at": now}
    cid = reverted.get("command_id")
    if not reverted.get("sha") or not isinstance(cid, str) or not cid:
        return
    receipt = state.get("executed", {}).get(cid)
    if isinstance(receipt, dict) and receipt.get("result") == "applied" and receipt.get("postcheck") == "pending":
        receipt["postcheck"] = "rolled_back"


def release_ref_digest(reference):
    if not valid_release_ref(reference):
        raise ValueError('invalid_release_reference')
    return hashlib.sha256(json.dumps(reference, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode('utf-8')).hexdigest()


def valid_release_child(value, reference):
    if (type(value) is not dict or set(value) != {
            'schema_version', 'purpose', 'release_ref_sha256', 'ticket_sha256', 'phase'}
            or value['schema_version'] != 'mcs.release-child.v1'
            or value['purpose'] != 'post-merge.v1'
            or value['phase'] not in ('issued', 'consumed')
            or not valid_release_ref(reference)):
        return False
    return (value['release_ref_sha256'] == release_ref_digest(reference)
            and type(value['ticket_sha256']) is str
            and re.fullmatch('[0-9a-f]{64}', value['ticket_sha256']) is not None)


def valid_state(state):
    """Check journal shapes before any recovery decision or mutation."""
    if not isinstance(state, dict) or type(state.get("v")) is not int \
            or state["v"] != 1:
        return False
    if 'release_child' in state:
        return False  # A child receipt belongs to its reference-bearing stage only.
    for key in ("stages", "applied"):
        if not isinstance(state.get(key, []), list) \
                or any(not isinstance(row, dict) for row in state.get(key, [])):
            return False
    if state.get("applying") is not None and not isinstance(state["applying"], dict):
        return False
    for key in ("attempts", "executed", "restore_consent"):
        if key in state and not isinstance(state[key], dict):
            return False
    records = [*state.get("stages", []), *state.get("applied", []),
               state.get("applying") or {}]
    references = [row['release_ref'] for row in [state, *records] if 'release_ref' in row]
    if not all(valid_release_ref(reference) for reference in references):
        return False
    operations = {}
    for reference in references:
        prior = operations.setdefault(reference['operation_id'], reference)
        if prior != reference:
            return False
    if 'release_ref' in state and 'release_ref' in (state.get('applying') or {}):
        if state['release_ref'] != state['applying']['release_ref']:
            return False
    for row in records:
        if 'release_child' in row and not valid_release_child(
                row['release_child'], row.get('release_ref')):
            return False
        stamp = row.get("at", 0)
        if type(stamp) not in (int, float) or not 0 <= stamp < 1e12:
            return False
    return all(isinstance(row.get("stage"), str)
               for row in state.get("stages", []))


def direction_clear(applying):
    """An operation tag, when present, must agree with the direction. A missing flag means update."""
    tag, rollback = applying.get("tag"), applying.get("rollback", False)
    if type(rollback) is not bool:
        return False
    return "tag" not in applying or (isinstance(tag, str) and tag.startswith("rollback:") == rollback)


def read_control_json(path):
    """Read a regular local control file without following links or waiting on FIFOs."""
    return read_json_nofollow(path, 16 * 1024 * 1024)


def load_state(path, *, retry_eio=False) -> dict:
    """Lock-free read — writers publish atomically so a torn read never
    happens. Unparsable state is 'corrupt': callers must escalate and
    touch nothing (S17/S24)."""
    try:
        state = read_control_json(path)
    except FileNotFoundError:
        return {"_corrupt": True} if os.path.lexists(path) else default_state()
    except OSError as error:
        if retry_eio and error.errno == errno.EIO:
            return load_state(path)
        return {"_corrupt": True}
    except (ValueError, RecursionError):
        return {"_corrupt": True}
    if not valid_state(state):
        return {"_corrupt": True}
    return {**default_state(), **state}


def has_release_ref(state):
    """A release owner may have taken over any part of the legacy journal."""
    records = [state, state.get("applying") or {}, *state.get("applied", []), *state.get("stages", [])]
    return any("release_ref" in row for row in records)


def completion_digest(state, *, done=False, stage_count=None):
    """Bind immutable facts on both sides of the child, without copying private contents."""
    operation = state["applied"][-1] if done else state["applying"]
    history = state["applied"][:-1] if done else state["applied"]
    fields = ("tag", "sha", "prev_sha", "command_id", "plugin_changed", "release_ref")
    facts = [{key: operation.get(key) for key in fields}, history, state["executed"],
             state["stages"][:stage_count], state.get("release_ref")]
    raw = json.dumps(facts, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


class RollbackAttempt:
    """One invocation, including the interval between its last read and receipt settlement."""

    def __init__(self, started=None):
        self.started = started

    @staticmethod
    def _identity(start, latest):
        # Staging and set-aside records are written by restore callbacks. Preserve
        # their fresh values. Compare holds against the latest verified restore.
        operation = {k: v for k, v in start["applying"].items()
                     if k not in ("restore_staging", "homecare_set_aside", "restore_incomplete")}
        holds = {key: row[key] for row, key in ((latest, "restore_consent"),
                                               (latest["applying"], "restore_incomplete")) if key in row}
        # A resumed migration may already have a failed receipt. Never replace
        # one which appeared or changed while this invocation was running.
        cid = operation.get("command_id")
        receipt = [start["executed"][cid]] if cid and cid in start["executed"] else []
        applied = start["applied"]
        return json.dumps([operation, start["stages"], len(applied), applied[-1:], holds, receipt],
                          sort_keys=True, allow_nan=False, separators=(",", ":"))

    def terminal_state(self, path, latest):
        """Only finalize the same operation and receipt while both locks are held."""
        fresh = load_state(path, retry_eio=True)
        if (fresh.get("_corrupt") or not fresh.get("applying") or "standalone_restart" in fresh
                or has_release_ref(fresh) or self.started is None):
            return None
        try:
            if self._identity(self.started, latest) == self._identity(fresh, fresh):
                return fresh
        except (TypeError, ValueError, RecursionError):
            pass
        return None


def save_state(path, state: dict) -> None:
    """tmp -> fsync -> os.replace -> dir fsync (R13). Caller holds
    update.lock (or is the --locks-held post-merge child)."""
    path = os.fspath(path)
    parent, name = os.path.dirname(path) or '.', os.path.basename(path)
    os.makedirs(parent, exist_ok=True)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    tmp, identity = None, None
    try:
        held = os.fstat(directory)
        def verify_parent():
            current = os.stat(parent)
            if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
                raise OSError('journal_directory_changed')
        verify_parent()
        for _ in range(32):
            candidate = '.update_state.' + secrets.token_hex(16) + '.tmp'
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=directory)
                try:
                    identity = os.fstat(fd)
                except BaseException:
                    os.close(fd)
                    raise
                tmp = candidate
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError('journal_temporary_name_exhausted')
        with fdopen_owned(fd, 'w', encoding='utf-8') as stream:
            json.dump(state, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        verify_parent()
        current = os.stat(tmp, dir_fd=directory, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
            raise OSError('journal_temporary_changed')
        os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
        tmp = None
        os.fsync(directory)
        verify_parent()
    finally:
        if tmp is not None:
            try:
                current = os.stat(tmp, dir_fd=directory, follow_symlinks=False)
                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                    os.unlink(tmp, dir_fd=directory)
            except OSError:
                pass
        os.close(directory)
