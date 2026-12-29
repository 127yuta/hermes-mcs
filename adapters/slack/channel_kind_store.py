"""Persist Slack channel-kind observations without message or channel content."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager, suppress

from adapters.common import mcs_api
from adapters.common.paths import atomic_write, fsync_dir

FILE_NAME = "channel_kinds.json"
_MAX_BYTES = 65536
KINDS = {"public", "private", "dm", "external_shared", "unverified"}
_CHANNEL_ID = re.compile(r"^[CGD][A-Z0-9_]+$")
# Only for observations that could not be published even as an empty file.
# Use the same incoming / saving generations as the on-disk markers.
_UNPUBLISHED: dict[str, tuple[float, object]] = {}


def is_channel_id(value) -> bool:
    """Whether ``value`` is an opaque Slack channel ID (never a channel name)."""
    return isinstance(value, str) and _CHANNEL_ID.fullmatch(value) is not None


def _read(path):
    mcs_api.bootstrap()
    from safe_io import read_json_nofollow

    try:
        record = read_json_nofollow(path, _MAX_BYTES)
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
            # Older channel records have no generation. Their first new
            # observation must be distinct even if the wall clock repeats.
            generation = item.get("hold_generation")
            if kind == "external_shared" and isinstance(generation, str) and re.fullmatch("[0-9a-f]{32}", generation):
                channels[cid]["hold_generation"] = generation
    return channels


def _marker(path, cid, *, saving=False):
    """A failed snapshot must also stop text senders in other processes."""
    suffix = ".saving.hold" if saving else ".hold"
    return path + "." + hashlib.sha256(cid.encode()).hexdigest() + suffix


def _pending_holds(path, ids, *, claim=False):
    """Only the snapshot writer may claim a marker. Readers check both names."""
    pending = {}
    for cid in ids:
        if not is_channel_id(cid):
            continue
        new = _marker(path, cid)
        saving = _marker(path, cid, saving=True)
        if claim:
            # Move just this generation under the lock. A later observation
            # published while this snapshot is being saved stays at 'new'.
            with suppress(FileNotFoundError):
                os.replace(new, saving)
            memory = _UNPUBLISHED.pop(new, None)
            if memory is not None:
                _UNPUBLISHED[saving] = memory
        # Compare the two sources separately. A future-dated in-memory
        # hold must not hide a new file from another process (or vice versa).
        # Incoming replaces saving independently for each source on claim.
        memory = disk = None
        for name in (saving,) if claim else (saving, new):
            memory = _UNPUBLISHED.get(name, memory)
            with suppress(FileNotFoundError):
                info = os.lstat(name)
                disk = (info.st_mtime, info.st_dev, info.st_ino, info.st_mtime_ns)
        if memory or disk:
            pending[cid] = (memory, disk)
    return pending


def read_channel_snapshot(path, ids, read):
    """Read markers and JSON together. Writers hold this lock only for local I/O."""
    def sample():
        try:
            record = read(path)
        except FileNotFoundError:
            record = None
        return _pending_holds(path, ids), record

    lock = path + ".lock"
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(lock, flags)
    except FileNotFoundError:
        # A reader never creates a file. If the first writer arrived during
        # the read, discard the provisional result and read under its lock.
        initial = sample()
        try:
            fd = os.open(lock, flags)
        except FileNotFoundError:
            return initial
    try:
        # Observers may still add incoming holds. Only a writer, under the
        # exclusive lock, can move or retire one or replace the snapshot.
        # Contention on a different destination is not evidence of a share.
        fcntl.flock(fd, fcntl.LOCK_SH)
        return sample()
    finally:
        os.close(fd)


def _mark_shared(path, ids):
    """Persist no payload. A subsequent successful observation retires the marker."""
    directory = os.path.dirname(path)
    for cid in ids:
        # Publish a new inode atomically. Touching an existing one could
        # update a marker already claimed by an older writer.
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".channel-", suffix=".tmp")
        try:
            os.close(fd)
            os.replace(tmp, _marker(path, cid))
        except OSError:
            with suppress(OSError):
                os.unlink(tmp)
            raise
    fsync_dir(directory)


def _publish_shared(root, ids):
    try:
        _mark_shared(_state_path(root), ids)
    except OSError:
        # Staging or renaming may fail even when a new empty marker fits.
        # Never touch an existing inode: a previous writer may be retiring it.
        path = os.path.join(root, "slack_state", FILE_NAME)
        for cid in ids:
            name = _marker(path, cid)
            try:
                os.close(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
                fsync_dir(os.path.dirname(path))
            except OSError:
                _UNPUBLISHED[name] = (time.time(), object())


def _observation(kind, stamp):
    """Distinguish repeated holds even if two writes have the same timestamp."""
    entry = {"kind": kind, "observed_at": stamp}
    if kind == "external_shared":
        entry["hold_generation"] = os.urandom(16).hex()
    return entry


def _hold_versions(pending, entries):
    """Keep both observations: a marker may supersede an older saved hold."""
    saved = {cid: (item["observed_at"], item.get("hold_generation"))
             for cid, item in entries.items() if item["kind"] == "external_shared"}
    return {cid: (saved.get(cid), pending.get(cid)) for cid in saved.keys() | pending.keys()}


def hold_versions(root, ids):
    """Capture the holds a lookup can confirm or release, without holding a lock over HTTP."""
    if not isinstance(root, str) or not root.strip() or "\x00" in root:
        return {}
    path = os.path.join(root, "slack_state", FILE_NAME)
    return _hold_versions(*read_channel_snapshot(path, ids, _read))


def known_holds(root, ids):
    """Use the last atomic snapshot if a fresh observation cannot be saved."""
    ids = set(ids)
    try:
        return ids.intersection(hold_versions(root, ids))
    except OSError:
        return ids  # cannot establish whether a local hold exists


def send_held(root, cid, *, live_kind=None, on_hold=None):
    """Only a lookup for this send can stand in for an unavailable shared store."""
    if live_kind == "external_shared" or cid in known_holds(root, (cid,)):
        if on_hold is not None:
            on_hold(cid)
        return True
    if not root or live_kind in ("private", "public", "dm"):
        return False
    # Another process may have been unable to publish even an empty marker.
    # Do not latch a storage outage as a confirmed share on the card worker.
    state = os.path.join(root, "slack_state")
    try:
        if not os.access(state, os.W_OK | os.X_OK):
            return True
        space = os.statvfs(state)
        return space.f_bavail == 0 or (space.f_files > 0 and space.f_favail == 0)
    except OSError:
        return True


def _state_path(root):
    mcs_api.bootstrap()
    state = os.path.join(root, "slack_state")
    os.makedirs(state, mode=0o700, exist_ok=True)
    return os.path.join(state, FILE_NAME)


@contextmanager
def _locked(root, suffix, *, wait=True):
    path = _state_path(root)
    from safe_io import open_lock_file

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


def write_channel_kinds(root, kinds, *, configured=None, started=None, only_missing=False, before=None) -> set[str]:
    """Merge observations under lock. A failed lookup cannot clear a known hold."""
    if not isinstance(root, str) or not root.strip() or "\x00" in root:
        return set()
    kinds = {cid: kind for cid, kind in (kinds or {}).items() if is_channel_id(cid) and kind in KINDS}
    shared = {cid for cid, kind in kinds.items() if kind == "external_shared"}
    if shared:
        # Publish the hold before the writer lock or the snapshot read can
        # fail. If the marker itself fails, still try the regular snapshot.
        _publish_shared(root, shared)
    with _locked(root, ".lock") as path:
        original = _read(path)
        pending = _pending_holds(path, kinds, claim=True)
        holds = _hold_versions(pending, original)
        now = time.time()

        def keep_observation(cid, stamp):
            # A partial rollback can leave a concurrent hold dated in the
            # future. Only a hold seen before the lookup may be released.
            if before is not None and cid in holds and holds[cid] != before.get(cid):
                return True
            return started is not None and (now < started or started < stamp <= now)

        channels = {cid: item for cid, item in original.items()
                    if configured is None or cid in configured
                    or keep_observation(cid, item["observed_at"])}
        held = set()
        for cid, kind in kinds.items():
            previous = channels.get(cid)
            if cid in pending:
                stamp = max(source[0] for source in pending[cid] if source)
                previous = _observation("external_shared", stamp)
                channels[cid] = previous
            if previous:
                # A background probe has no authority to lift a hold, even
                # if a different sender observed it just before this lookup.
                if kind != "external_shared" and (
                        (only_missing and previous["kind"] != "unverified")
                        or keep_observation(cid, previous["observed_at"])):
                    if previous["kind"] == "external_shared":
                        held.add(cid)
                    continue
                if kind == "unverified" and previous["kind"] == "external_shared":
                    held.add(cid)
                    continue
            channels[cid] = _observation(kind, now)
        if channels == original and not pending:
            return held
        raw = json.dumps({"version": 1, "updated_at": now, "channels": channels},
                         separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > _MAX_BYTES:
            # Leave both the readable snapshot and claimed holds in place.
            raise OSError("channel_kinds_too_large")
        try:
            atomic_write(path, raw, mode=0o600)
        except OSError:
            if not shared:
                raise
            # Resolve a possible post-rename failure under the same lock.
            if _read(path) == channels:
                fsync_dir(os.path.dirname(path))
            else:
                atomic_write(path, raw, mode=0o600)
        for cid in pending:
            saving = _marker(path, cid, saving=True)
            with suppress(FileNotFoundError):
                os.unlink(saving)
            _UNPUBLISHED.pop(saving, None)
        return held
