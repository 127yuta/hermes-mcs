"""Persist Slack channel-kind observations without message or channel content."""
from __future__ import annotations

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager

from adapters.common import mcs_api
from adapters.common.paths import atomic_write

FILE_NAME = "channel_kinds.json"
KINDS = {"public", "private", "dm", "external_shared", "unverified"}
_CHANNEL_ID = re.compile(r"^[CGD][A-Z0-9_]+$")


def is_channel_id(value) -> bool:
    """Whether ``value`` is an opaque Slack channel ID (never a channel name)."""
    return isinstance(value, str) and _CHANNEL_ID.fullmatch(value) is not None


def _read(path):
    mcs_api.bootstrap()
    from safe_io import read_json_nofollow

    try:
        record = read_json_nofollow(path, 65536)
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    entries = record.get("channels") if isinstance(record, dict) else None
    if not isinstance(entries, dict) or record.get("version") != 1:
        return {}
    channels = {}
    for cid, item in entries.items():
        if not is_channel_id(cid) or not isinstance(item, dict):
            continue
        kind, stamp = item.get("kind"), item.get("observed_at")
        if (isinstance(kind, str) and kind in KINDS and type(stamp) in (int, float)
                and 0 < stamp < float("inf")):
            # A clock step must not erase a previously observed share or
            # indefinitely postpone a failed lookup. Never trust a future
            # "private" observation as a reason to skip a probe.
            if stamp > time.time() and kind != "external_shared":
                continue
            channels[cid] = {"kind": kind, "observed_at": stamp}
    return channels


def known_holds(root, ids):
    """Use the last atomic snapshot if a fresh observation cannot be saved."""
    if not isinstance(root, str) or not root.strip() or "\x00" in root:
        return set()
    try:
        entries = _read(os.path.join(root, "slack_state", FILE_NAME))
    except OSError:
        return set()
    return {cid for cid in ids if entries.get(cid, {}).get("kind") == "external_shared"}


@contextmanager
def _locked(root, suffix, *, wait=True):
    mcs_api.bootstrap()
    from safe_io import open_lock_file

    state = os.path.join(root, "slack_state")
    os.makedirs(state, mode=0o700, exist_ok=True)
    path = os.path.join(state, FILE_NAME)
    fd = open_lock_file(path + suffix)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield path
    finally:
        os.close(fd)


@contextmanager
def pending_channels(root, ids):
    """Only one optional probe at once. Never hold the writer lock over HTTP."""
    with _locked(root, ".probe.lock", wait=False) as path:
        known = _read(path)
        now = time.time()
        pending = [cid for cid in ids if is_channel_id(cid) and (cid not in known or (
            known[cid]["kind"] == "unverified" and now - known[cid]["observed_at"] >= 60))]
        pending.sort(key=lambda cid: (known.get(cid, {}).get("observed_at", 0), cid))
        yield pending, {cid: known[cid]["kind"] for cid in ids if cid in known}


def write_channel_kinds(root, kinds, *, configured=None, started=None, only_missing=False) -> set[str]:
    """Merge observations under lock. A failed lookup cannot clear a known hold."""
    if not isinstance(root, str) or not root.strip() or "\x00" in root:
        return set()
    with _locked(root, ".lock") as path:
        original = _read(path)
        now = time.time()
        channels = {cid: item for cid, item in original.items()
                    if configured is None or cid in configured
                    or (started is not None and started < item["observed_at"] <= now)}
        held = set()
        for cid, kind in (kinds or {}).items():
            if not is_channel_id(cid) or kind not in KINDS:
                continue
            previous = channels.get(cid)
            if previous:
                # A background probe has no authority to lift a hold, even
                # if a different sender observed it just before this lookup.
                if kind != "external_shared" and (
                        (only_missing and previous["kind"] != "unverified")
                        or (started is not None and started < previous["observed_at"] <= now)):
                    if previous["kind"] == "external_shared":
                        held.add(cid)
                    continue
                if kind == "unverified" and previous["kind"] == "external_shared":
                    held.add(cid)
                    continue
            channels[cid] = {"kind": kind, "observed_at": now}
        if channels == original:
            return held
        raw = json.dumps({"version": 1, "updated_at": now, "channels": channels},
                         separators=(",", ":"), allow_nan=False).encode()
        try:
            atomic_write(path, raw, mode=0o600)
        except OSError:
            if not held:
                raise
            # A failure saving another channel cannot undo a known hold.
        return held
