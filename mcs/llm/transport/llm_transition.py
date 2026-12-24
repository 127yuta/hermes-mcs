"""Change the local model one at a time, and return to the original one after any interruption.

``reserve`` writes the recovery record before anything is stopped, ``advance`` replaces the loaded model
with the next one, and ``restore`` brings the original back. All of them, and ``recover`` on the command
line, share one rule: nothing is loaded until the previous process group is gone, the port is free and
memory has settled. Whatever cannot be observed counts as not released, and the record then stays, which
holds back ordinary requests (``llm_switch.wire``), updates and further comparisons.

The caller holds the operation lock (``llm_operation``). ``~/.mcs-llm-switch/lock`` is taken here, only
while the model changes, so that a measurement can send its own requests. The saved selection (``active``,
``preset``, ``inkling.plist``) is never written, except when a person resumes on Qwen instead, and when
``restore`` finds that this or an earlier version left it changed.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import time

import cloud_backlog_pool
import llm_candidates
import llm_operation
import llm_switch as sw
import local_llm
import mcs_util
import safe_io

VERSION = 2
LIMIT = 4 * 1024 * 1024
ORIGIN = -1                     # index of the original model; the others count from 0
LOCK_WAIT_S = 5                 # for requests that only look in; one being answered is never interrupted
IDLE_WAIT_S = 90                # for an evaluation request nobody reads any more
RELEASE_WAIT_S = 300
# Provisional until measured on the target Mac: how often memory is read, how many readings in a row
# must pass, and how far swap may have grown since just before the stop.
RELEASE_POLL_S = 2
RELEASE_STABLE = 3
SWAP_GROWTH = 512 * 1024**2
PRESSURE_CRITICAL = 4

ENTITY_CHANGED = "llm_entity_changed"
ENTITY_UNVERIFIED = "llm_entity_unverified"
MEMORY_UNOBSERVABLE = "llm_memory_unobservable"
ORIGIN_CHANGED = "llm_origin_changed"
RECORD_INVALID = "llm_record_invalid"
RELEASE_TIMEOUT = "llm_release_timeout"
RELEASE_UNVERIFIED = "llm_release_unverified"
RELOAD_PENDING = "llm_reload_pending"
REQUESTS_ACTIVE = "llm_requests_active"
START_FAILED = "llm_start_failed"
UNMANAGED = "llm_service_unmanaged"

MESSAGES = {
    ENTITY_CHANGED: "モデルのファイルか起動設定が、確認した時点から変わっています。元に戻すか、登録を確認してください",
    ENTITY_UNVERIFIED: "モデルのファイルか起動設定を確認できません。保存先の接続とファイルを確認してください",
    MEMORY_UNOBSERVABLE: "メモリの状態を読み取れないため、モデルを切り替えません",
    ORIGIN_CHANGED: "元のモデルのファイルか起動設定が、開始時から変わっています。元に戻してから、もう一度復旧してください",
    RECORD_INVALID: "復旧の記録を読み書きできません。空き容量と ~/.mcs-llm-switch の内容を確認してください",
    RELEASE_TIMEOUT: "前のモデルの終了かメモリの解放が、時間内に終わりませんでした。時間を置いて復旧してください。"
                     "続くときは Mac を再起動してから復旧してください",
    RELEASE_UNVERIFIED: "前のモデルが終わったことを確認できません。時間を置いて、もう一度復旧してください",
    RELOAD_PENDING: "AIサーバーの新しい起動設定がまだ反映されていません。./install.sh を実行して反映してください",
    REQUESTS_ACTIVE: "AIサーバーが処理中です。終わってからやり直してください",
    START_FAILED: "モデルの起動を確認できません。時間を置いて、もう一度復旧してください",
    UNMANAGED: "管理していないAIサーバーか、ポート8080を使う別のプログラムがあります。確認して終了してください",
}
_HOW = "復旧は python3 mcs/llm/transport/llm_switch.py recover で行います"
_RUN = re.compile(r"[a-z0-9-]{1,40}")


class TransitionRefused(sw.Refused):
    """Why a change of model stopped. ``untouched`` means that no model was stopped and no record is left."""

    def __init__(self, code):
        super().__init__(f"{code}: {MESSAGES[code]}")
        self.code, self.untouched = code, False


@dataclass(frozen=True)
class Entity:
    """One model as it was checked at the start, with the job definition that loads it."""
    item: llm_candidates.Candidate
    label: str
    plist: str
    plist_sha256: str

    @property
    def model(self):
        return self.item.model

    @property
    def strata(self):
        return self.item.launch == llm_candidates.LAUNCH_STRATA

    @property
    def place(self):
        return self.label, Path(self.plist)


# ---- errors and small readings ----

@contextmanager
def _coded(record=None):
    """Turn every expected failure into one fixed code and, where a record exists, keep it there."""
    try:
        try:
            yield
        except (TransitionRefused, llm_operation.OperationRefused):
            raise
        except sw.SwitchBusy:
            raise TransitionRefused(REQUESTS_ACTIVE) from None
        except llm_candidates.PlanRefused:
            raise TransitionRefused(ENTITY_UNVERIFIED) from None
        except sw.Refused as exc:
            raise TransitionRefused(UNMANAGED) from exc
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError,
                http.client.HTTPException) as exc:
            full = isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)
            raise TransitionRefused(RECORD_INVALID if full else RELEASE_UNVERIFIED) from exc
    except TransitionRefused as refusal:
        if record is not None and _path().exists():
            _note(record, reason=refusal.code)
        raise


@contextmanager
def _before_a_stop():
    """The same for the part that stops nothing."""
    try:
        with _coded():
            yield
    except TransitionRefused as refusal:
        refusal.untouched = not os.path.lexists(_path())
        raise


def _until(check, seconds):
    """The first true answer within the time, or None. Failed readings are repeated."""
    found = None

    def sample():
        nonlocal found
        found = check()
        return found

    with suppress(sw.Refused):
        sw.wait(sample, seconds)
        return found
    return None


def _generating():
    """Whether the server on the port is working on a request, or None when it does not answer."""
    try:
        slots = sw.probe("/slots")
        return any(slot["is_processing"] is not False for slot in slots) if slots else None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, sw.Refused):
        return None


def observe():
    """Memory pressure (1, 2 or 4), free bytes above the reserve, and swap in use."""
    result = sw.run("/usr/bin/env", "LC_ALL=C", "/usr/sbin/sysctl", "-n",
                    "kern.memorystatus_vm_pressure_level", "vm.swapusage")
    level, _, usage = result.stdout.strip().partition("\n")
    used = re.search(r"used\s*=\s*([0-9]+(?:\.[0-9]+)?)([KMGT])", usage)
    # The shared headroom also answers for a critical level, but an unreadable level only shows here.
    headroom = cloud_backlog_pool.memory_headroom()
    if result.returncode or level not in ("1", "2", "4") or not used or headroom is None:
        raise TransitionRefused(MEMORY_UNOBSERVABLE)
    return {"pressure": int(level), "headroom": headroom,
            "swap": round(float(used[1]) * 1024 ** (" KMGT".index(used[2])))}


def _group(pid):
    """The process group of a job, with the start time that tells it from a later one of the same number."""
    if os.getpgid(pid) != pid:
        raise TransitionRefused(UNMANAGED)
    started = sw.started_at(pid)
    if started is None:
        raise TransitionRefused(RELEASE_UNVERIFIED)
    return {"pgid": pid, "started": started}


def _remains(group):
    if not group:
        return False
    started = sw.started_at(group["pgid"])
    if started is not None and group["started"] and started != group["started"]:
        return False                                # the number belongs to a later process now
    return sw.group_alive(group["pgid"])            # also true for children that outlived the leader


def _left_unnoted(start):
    """Whether a start whose group was never noted left processes behind, its first one being gone.

    ``start`` names the server and the moment. launchd ends such a group itself, but not at once. Anything
    that ran before that moment, or still has its first process, belongs to somebody else."""
    if not start:
        return False
    result = sw.run("/usr/bin/env", "LC_ALL=en_US.UTF-8", "/bin/ps", "-axww", "-o", "pid=,pgid=,etime=,args=")
    found = [row for row in (line.split(None, 3) for line in result.stdout.splitlines()) if len(row) == 4]
    if result.returncode or not found:
        raise TransitionRefused(RELEASE_UNVERIFIED)
    alive, age = {row[0] for row in found}, time.time() - start["at"] + 2       # etime counts whole seconds
    if age < 0:
        raise TransitionRefused(RELEASE_UNVERIFIED)
    try:
        return any(group not in alive and f" {start['server']} " in f" {args} "
                   and llm_candidates._seconds(elapsed) <= age for _pid, group, elapsed, args in found)
    except llm_candidates._Unfit:
        raise TransitionRefused(RELEASE_UNVERIFIED) from None


# ---- the recovery record ----

def _path():
    return sw.ROOT / "restore.json"


def _beside():
    return sw.ROOT / "restore.started.json"


def _save(record):
    """Write the record. One of an earlier version, or one given up for Qwen, is read but never rewritten:
    what the way back started is noted beside it."""
    ours = record["version"] == VERSION
    path, row = (_path(), record) if ours else (_beside(), {name: record.get(name) for name in ("group", "unnoted")})
    try:
        safe_io.atomic_write(str(path), lambda stream: json.dump(row, stream), 0o600, makedirs=False)
        if ours:
            _beside().unlink(missing_ok=True)       # the record tells more now
    except OSError:
        raise TransitionRefused(RECORD_INVALID) from None


def _note(record, **values):
    """Update the record where a failed write must not stop the way back: recovery reads the actual state."""
    record.update(values)
    with suppress(TransitionRefused):
        _save(record)


def _started_since(record):
    """Take over what an interrupted way back noted beside the record. False when there is no such note."""
    try:
        noted = json.loads(_read(_beside()) or "")
    except (ValueError, RecursionError):
        return False
    if not isinstance(noted, dict):
        return False
    record.update(group=_recorded_group(noted), unnoted=_recorded_start(noted))
    return True


def _forget(record):
    """Remove the record, which lets ordinary requests through again, and then this run's job definitions."""
    _beside().unlink(missing_ok=True)               # first: it must never be read beside a later record
    _path().unlink(missing_ok=True)
    with suppress(OSError):
        safe_io.fsync_dir(sw.ROOT)
    if record.get("run"):
        folder = sw.ROOT / "runs" / record["run"]
        with suppress(OSError):
            for plist in folder.glob("[0-9]*.plist"):
                plist.unlink()
            folder.rmdir()                          # stays when the comparison keeps its results there


def _entity(record, index):
    row = record["origin"]["entity"] if index == ORIGIN else record["entities"][index]
    return Entity(**dict(row, item=llm_candidates.Candidate(**row["item"])))


def loaded(record):
    """The entity that is loaded and confirmed, for ``llm_switch.evaluation_owner``."""
    return _entity(record, record["current"])


def _read(path=None):
    """The record, or the note beside it, as text; None when it cannot be read."""
    try:
        with os.fdopen(os.open(path or _path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            data = stream.read(LIMIT + 1)
        return data.decode() if len(data) <= LIMIT else None
    except (OSError, ValueError):
        return None


def _recorded_entity(row, label, strata_plist):
    """The recorded launch method, slot and job path must describe the same job."""
    item = row.item
    if item.launch == llm_candidates.LAUNCH_STRATA:
        slot, path = "inkling", strata_plist
    elif item.launch == llm_candidates.LAUNCH_LLAMA:
        slot, path = "qwen", _original(label)
    else:
        return False
    return (row.label == label and item.slot == slot and row.plist == str(path)
            and isinstance(item.files, list) and item.files
            and all(isinstance(part, list) and len(part) == 3 and isinstance(part[1], str) for part in item.files)
            and isinstance(item.stamps, list) and len(item.stamps) == len(item.files)
            and all(isinstance(stamp, list) and len(stamp) == 4 for stamp in item.stamps))


def _parse(text):
    """The checked record of this or an earlier version. It names files to load, so nothing is assumed."""
    try:
        record = mcs_util.strict_json(text or "")
        if set(record) == {"original", "model"}:
            return _legacy(record)
        run, origin = record["run"], _entity(record, ORIGIN)
        entities = [_entity(record, index) for index in range(len(record["entities"]))]
        group, start = record["group"], record["unnoted"]
        phase, label = record["phase"], record["label"]
        if (record["version"] != VERSION or not _RUN.fullmatch(run) or label not in sw.LABELS
                or phase not in ("reserved", "measuring", "stopping", "releasing", "starting", "verifying", "restoring")
                or phase == "reserved" and (record["current"] != ORIGIN or record["next"] is not None
                                             or record["before_stop"] is not None or start is not None)
                or record["origin"]["slot"] != origin.item.slot
                or not _recorded_entity(origin, label, sw.ROOT / "inkling.plist")
                or any(not _recorded_entity(row, label, sw.ROOT / "runs" / run / f"{index}.plist")
                       for index, row in enumerate(entities))
                or group is not None and not (type(group["pgid"]) is int and group["pgid"] > 1
                                              and type(group["started"]) is int)
                or start is not None and not (isinstance(start["server"], str) and start["server"]
                                              and type(start["at"]) is int)):
            raise ValueError("invalid record")
        return record
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise TransitionRefused(RECORD_INVALID) from None


def _legacy(row):
    """An earlier version recorded only a name and changed the saved selection as it went."""
    try:
        settings = sw.read_profile()
        key = {"qwen": "qwen", "inkling": settings.get("preset", "inkling")}[row["original"]]
    except (OSError, ValueError, KeyError, TypeError, sw.Refused):
        raise TransitionRefused(RECORD_INVALID) from None
    if settings.get(row["original"]) != row["model"]:
        raise TransitionRefused(ORIGIN_CHANGED)
    if (sw.ROOT / "active").exists() and sw.selected_model(sw.ENDPOINT, None) != settings.get("inkling"):
        raise TransitionRefused(RECORD_INVALID)
    origin = _define(registered(key), settings.get("label"),
                     sw.ROOT / "inkling.plist" if row["original"] == "inkling" else None)
    return {"version": 1, "run": None, "phase": "measuring", "label": origin.label, "group": None,
            "origin": {"slot": row["original"], "entity": asdict(origin)}, "entities": []}


# ---- entities ----

def _original(label):
    return Path.home() / "Library/LaunchAgents" / (label + ".plist")


def _despite_full_volume(item):
    """Little free space keeps a model out of a new plan. Here nothing is written beside it, the comparison
    checks the space itself, and a full volume must not close the way back."""
    if item.reasons == ("model_volume_space",):
        return replace(item, status=llm_candidates.READY, reasons=())
    return item


def registered(key):
    """The registration with this key. Hashes may be missing: the two-model comparison never needed them."""
    with _before_a_stop():
        for item in llm_candidates.inventory(baseline=False).candidates:
            if item.key == key:
                return _despite_full_volume(item)
        raise TransitionRefused(ENTITY_UNVERIFIED)


def _define(item, label, plist=None):
    """Bind a registration to the job definition that loads it. Qwen keeps its own LaunchAgent."""
    if label not in sw.LABELS:
        raise TransitionRefused(UNMANAGED)
    command = llm_candidates.launch_spec(item)["argv"]
    path = plist or _original(label)
    try:
        body = path.read_bytes()
        data = plistlib.loads(body)
        digest = hashlib.sha256(body).hexdigest()
        same = data["Label"] == label and (data["ProgramArguments"] == command
                                           if item.launch == llm_candidates.LAUNCH_STRATA
                                           else item.config == str(path) and item.config_sha256 == digest)
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        raise TransitionRefused(ENTITY_UNVERIFIED) from None
    if not same:
        raise TransitionRefused(ENTITY_CHANGED)
    return Entity(item, label, str(path), digest)


def _stamps(entity):
    rows = []
    for path in (entity.plist, entity.item.config, *(row[1] for row in entity.item.files)):
        info = os.stat(path)
        rows.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    # The launch command uses the registered paths. Their targets may move while
    # the old files themselves remain unchanged.
    return rows, tuple(os.path.realpath(path, strict=True) for path in entity.item.paths)


def _unchanged(entity, *, rehash=False):
    """Refuse unless the files are those that were checked. Returns their state, for ``_confirm``."""
    try:
        stamps = _stamps(entity)
        body = Path(entity.plist).read_bytes()
    except OSError:
        raise TransitionRefused(ENTITY_UNVERIFIED) from None
    code = llm_candidates.verify(entity.item, rehash=rehash)
    if code is None and hashlib.sha256(body).hexdigest() != entity.plist_sha256:
        code = ENTITY_CHANGED
    if code is not None:
        raise TransitionRefused(code)
    return stamps


def _confirm(entity, pid, stamps):
    """The running process is this entity: its arguments and files, not only the name it answers with."""
    if os.getpgid(pid) != pid:
        raise TransitionRefused(UNMANAGED)
    code, notes = llm_candidates.running_matches(entity.item, pid)
    if code is None and _stamps(entity) != stamps:
        code = ENTITY_CHANGED
    if code is not None:
        raise TransitionRefused(code)
    return list(notes)


# ---- one step ----

def released(record, *, relative=False):
    """Whether the last model is gone and memory allows the next: (None or a fixed code, swap in use).

    ``relative`` also compares with the readings just before the stop. The way back does not: swap that
    grew meanwhile need not shrink again, and pressure from other programs must not lock the original out."""
    try:
        # The record may name another group than the one a stop was interrupted on.
        if sw.current() is not None or _remains(record["group"]) or sw.retiring_group() \
                or _left_unnoted(record.get("unnoted")):
            return RELEASE_TIMEOUT, None
        if not sw.vacant():
            return UNMANAGED, None
        now = observe()
    except (OSError, ValueError, subprocess.SubprocessError, sw.Refused):
        return RELEASE_UNVERIFIED, None
    before = record["before_stop"] if relative else None
    held = (now["pressure"] >= PRESSURE_CRITICAL or now["headroom"] < 0
            or before and (now["pressure"] > before["pressure"] or now["swap"] > before["swap"] + SWAP_GROWTH))
    return RELEASE_TIMEOUT if held else None, now["swap"]


def _release(record, *, relative=False):
    """Wait until RELEASE_STABLE readings in a row pass and swap did not grow between them."""
    began, stable, last = time.monotonic(), 0, None
    while True:
        code, swap = released(record, relative=relative)
        # A rise starts a new window with this reading.
        stable = 0 if code else stable + 1 if last is None or swap <= last else 1
        last = swap
        waited = time.monotonic() - began
        if stable >= RELEASE_STABLE:
            (sw.ROOT / "retiring").unlink(missing_ok=True)
            record["unnoted"] = None
            # Which processes use the GPU is not read: the ended group and settled memory stand for it.
            return {"release_seconds": round(waited, 1), "gpu": "unobserved"}
        if waited >= RELEASE_WAIT_S:
            raise TransitionRefused(code or RELEASE_TIMEOUT)
        time.sleep(RELEASE_POLL_S)


def _unload(service, group):
    """Unload a job whose group the disk names, so that a later run still waits for it to end."""
    with suppress(ValueError, KeyError, TypeError, RecursionError):
        if json.loads(_read(_beside()) or _read() or "")["group"] == group:     # the one a later run goes by
            return sw.unload(service, recorded=True)
    return sw.unload(service)


def _serving_group(entity):
    """Return the group only if the same process served the probe and is still registered."""
    service = sw.current()
    if not service or service[:2] != entity.place or not service[2]:
        return None
    group = _group(service[2])
    if (sw.serving(*entity.place, entity.model) and sw.current() == service
            and _group(service[2]) == group):
        return group
    return None


def _load(record, entity, stamps, save):
    """Start one entity after ``_release`` and return the process that serves it."""
    if sw.current() is not None or not sw.vacant():
        raise TransitionRefused(UNMANAGED)
    record.update(phase="starting", group=None,
                  unnoted={"server": llm_candidates.launch_spec(entity.item)["argv"][0], "at": int(time.time())})
    save(record)
    try:
        # Releasing the previous model can take minutes. Check again before
        # launchd reads these files, including on the way back.
        unchanged = _stamps(entity) == stamps
    except OSError:
        raise TransitionRefused(ENTITY_UNVERIFIED) from None
    if not unchanged:
        raise TransitionRefused(ORIGIN_CHANGED if record.get("next") == ORIGIN else ENTITY_CHANGED)
    try:
        sw.load(Path(entity.plist))
    except (sw.Refused, subprocess.SubprocessError):
        raise TransitionRefused(START_FAILED) from None

    def group():
        service = sw.current()
        return service and service[:2] == entity.place and service[2] and _group(service[2])
    record.update(phase="verifying", group=_until(group, sw.START_WAIT_S))
    if record["group"] is None:
        raise TransitionRefused(START_FAILED)
    record["unnoted"] = None
    save(record)
    now = _until(lambda: _serving_group(entity), sw.START_WAIT_S)
    if not now:                                     # it ended just now: its children may still be there
        raise TransitionRefused(START_FAILED)
    if now != record["group"]:                      # launchd started it a second time meanwhile
        record["group"] = now
        save(record)
    return now["pgid"]


# ---- the three moves and recovery ----

def reserve(run, origin, targets):
    """Write the recovery record and make sure that ``origin`` is what runs now. Stops nothing.

    ``origin`` and ``targets`` are ``llm_candidates.Candidate``. A refusal leaves no record."""
    if not _RUN.fullmatch(run):
        raise ValueError("invalid run name")
    with _before_a_stop():
        return _reserve(run, origin, targets)


def _reserve(run, origin, targets):
    if os.path.lexists(_path()):
        raise llm_operation.OperationRefused("llm_recovery_required")
    if os.path.lexists(os.path.join(mcs_util.HOME, "data", ".llama-reload-pending")):
        raise TransitionRefused(RELOAD_PENDING)
    observe()                                       # everything a release needs must be readable beforehand
    settings = sw.read_profile()
    label = settings["label"]
    first = _define(origin, label, sw.ROOT / "inkling.plist" if origin.slot != "qwen" else None)
    folder = sw.ROOT / "runs" / run
    for path in (folder.parent, folder):
        path.mkdir(mode=0o700, exist_ok=True)
    record = {"version": VERSION, "run": run, "phase": "reserved", "label": label, "tenant_home": mcs_util.HOME,
              "started": int(time.time()),
              "origin": {"slot": origin.slot, "preset": settings.get("preset", "inkling"),
                         "active": sw.selected_model(sw.ENDPOINT, None), "entity": asdict(first)},
              "entities": [], "current": ORIGIN, "next": None, "group": None, "unnoted": None,
              "before_stop": None, "reason": None}
    try:
        for index, item in enumerate(targets):
            plist = None
            if item.launch == llm_candidates.LAUNCH_STRATA:
                spec, plist = llm_candidates.launch_spec(item), folder / f"{index}.plist"
                body = sw.strata_plist(label, spec["argv"], spec["cwd"])
                safe_io.atomic_write(str(plist), lambda stream, body=body: stream.write(body), 0o600, binary=True)
            record["entities"].append(asdict(_define(item, label, plist)))
        _save(record)
        with sw.guard(sw.ROOT / "lock", wait_s=LOCK_WAIT_S):
            if os.path.lexists(sw.ROOT / "pending"):
                raise llm_operation.OperationRefused("llm_switch_incomplete")
            if sw.verified_backend(require_idle=False) != first.model:
                raise TransitionRefused(UNMANAGED)
            if not sw.idle(first.model):
                raise TransitionRefused(REQUESTS_ACTIVE)
            service = sw.current()
            if service is None or service[:2] != first.place or not service[2]:
                raise TransitionRefused(UNMANAGED)
            _confirm(first, service[2], _unchanged(first))
            record.update(phase="measuring", group=_group(service[2]))
            _save(record)
    except (Exception, KeyboardInterrupt):          # nothing was stopped yet, so nothing needs recovery
        _forget(record)
        raise
    return record


def advance(record, index, *, stop=lambda _release_seconds: False):
    """Stop the loaded model and load ``entities[index]``. Returns what was observed on the way.

    Before the stop a refusal changes nothing; after it nothing is loaded. Either way ``restore`` is next.
    So it is after None: ``stop`` said, once the memory was free, that the next model is not wanted any more.
    It is given the seconds from the stop until then, which are known even when the next model fails."""
    with _coded(record), sw.guard(sw.ROOT / "lock", wait_s=LOCK_WAIT_S):
        now, target = loaded(record), _entity(record, index)
        stamps = _unchanged(target)
        if record["current"] == ORIGIN:
            _unchanged(now)                         # what could not be restored is not stopped
        service = sw.current()
        if service is None or service[:2] != now.place or not service[2]:
            raise TransitionRefused(UNMANAGED)
        record.update(phase="stopping", next=index, group=_group(service[2]), before_stop=observe())
        try:
            _save(record)
            if not sw.idle(now.model):
                raise TransitionRefused(REQUESTS_ACTIVE)
        except BaseException:
            record.update(phase="measuring", next=None)     # nothing was stopped
            raise
        stopped = time.monotonic()
        _unload(service, record["group"])
        record["phase"] = "releasing"
        _save(record)
        seen = _release(record, relative=True)
        started = time.monotonic()
        seen["release_seconds"] = round(started - stopped, 1)       # from the stop itself
        if stop(seen["release_seconds"]):
            return None
        pid = _load(record, target, stamps, _save)
        seen["start_seconds"] = round(time.monotonic() - started, 1)
        notes = _confirm(target, pid, stamps)
        record.update(phase="measuring", current=index, next=None)
        _save(record)
        return dict(seen, notes=notes)


def still_loaded(record):
    """Refuse unless the process that was confirmed still serves the same entity. Reads only.

    A server that launchd started again meanwhile is refused too: what it had kept in memory is gone."""
    with _coded(record):
        now, service = loaded(record), sw.current()
        if service is None or service[:2] != now.place or not service[2] or _group(service[2]) != record["group"]:
            raise TransitionRefused(UNMANAGED)
        return _confirm(now, service[2], _unchanged(now))


def restore(record):
    """Bring the original model back, confirm it and only then remove the record.

    It goes by what is loaded now, not by the recorded phase, so it may run any number of times."""
    with _coded(record), sw.guard(sw.ROOT / "lock", wait_s=LOCK_WAIT_S):
        if _started_since(record):
            if record["phase"] == "reserved":
                record["phase"] = "restoring"       # resuming on Qwen stopped the original meanwhile
            if record["version"] == VERSION:
                _note(record)                       # it moves into the record, or stays while the disk is full
        if record["phase"] == "reserved":           # nothing was stopped yet
            _forget(record)
            return {}
        origin, seen = _entity(record, ORIGIN), {}
        try:
            stamps = _unchanged(origin, rehash=True)
        except TransitionRefused as refusal:
            raise TransitionRefused(ORIGIN_CHANGED if refusal.code == ENTITY_CHANGED else refusal.code) from None
        service, pid = sw.current(), None
        if service and service[:2] == origin.place and service[2]:
            ready = _until(lambda: _serving_group(origin), sw.START_WAIT_S)
            if not ready:
                raise TransitionRefused(REQUESTS_ACTIVE if _generating() else START_FAILED)
            pid = ready["pgid"]
            if llm_candidates.running_matches(origin.item, pid)[0] == ENTITY_CHANGED:
                pid = None                          # the same contents were put back; it still holds the old files
        if pid is None:
            stopped = time.monotonic()
            if service := sw.current():
                _clear(record, service)
            _note(record, phase="restoring", next=ORIGIN)
            seen = _release(record)
            started = time.monotonic()
            seen["release_seconds"] = round(started - stopped, 1)
            pid = _load(record, origin, stamps, _note)
            seen["start_seconds"] = round(time.monotonic() - started, 1)
        seen["notes"] = _confirm(origin, pid, stamps)
        _settle(record["origin"]["slot"], origin.model)
        _forget(record)
        return seen


def _clear(record, service):
    """Unload the job that is in the original model's place, if it is one of ours."""
    label, path, pid = service
    group = None
    login = path == _original(record["label"])      # Qwen: measured by this run, or started by a new login
    evaluation = path in [Path(row["plist"]) for row in record["entities"]] if record["version"] == VERSION \
        else path == sw.ROOT / "inkling.plist"
    if label != record["label"] or not (login or evaluation or service[:2] == _entity(record, ORIGIN).place):
        raise TransitionRefused(UNMANAGED)
    if pid:
        group = _group(pid)
        if login and group != record["group"]:
            # Not started by this run: only an idle server is stopped.
            if not _until(lambda: sw.owns_port(pid) and _generating() is False, sw.START_WAIT_S):
                raise TransitionRefused(REQUESTS_ACTIVE if _generating() else START_FAILED)
        else:
            _until(lambda: not _generating(), IDLE_WAIT_S)
        _note(record, phase="stopping", group=group)
    _unload(service, group)


def _settle(slot, model):
    """Bring the selection in line with the model that was confirmed. An earlier version changed it as it
    went, and so does resuming on Qwen, which may have been interrupted before it put the record aside."""
    if (os.path.lexists(sw.ROOT / "pending")
            or sw.selected_model(sw.ENDPOINT, None) != (model if slot == "inkling" else None)):
        sw.publish(slot, model)


def recover(*, use_qwen=False, reason=""):
    """Finish what an interrupted comparison left, and say in one line what was done.

    ``use_qwen`` gives the original model up; the command line asks a person to confirm it."""
    if not os.path.lexists(_path()):
        return "復旧の必要はありません。比較が途中で止まった記録はありません"
    try:
        if use_qwen:
            with _coded(), sw.guard(sw.ROOT / "lock", wait_s=LOCK_WAIT_S):
                kept, model = _resume_on_qwen(reason)
            return f"Qwen で再開しました。元のモデルには戻していません。記録: {kept}{_differing_name(model)}"
        with _coded():
            record = _parse(_read())
        restore(record)
    except TransitionRefused as refusal:
        refusal.args = (f"{refusal}\n{_HOW}。元のモデルに戻せないときは docs/guides/INKLING_SWITCH.md の"
                        "「元のモデルに戻せないとき」を確認してください",)
        raise
    return "元のモデルに復旧しました。通常のAI処理を再開できます"


def _resume_on_qwen(reason):
    """Load Qwen from its current LaunchAgent, select it, and only then put the record aside.

    The order makes a repeated call finish an interrupted one."""
    if not reason:
        raise ValueError("a reason is required")
    text = _read()
    try:
        record = json.loads(text or "")
    except (ValueError, RecursionError):
        record = None
    qwen = _current_qwen(record if isinstance(record, dict) else {})
    stamps = _unchanged(qwen)
    state = {"version": None, "group": _recorded_group(record), "unnoted": _recorded_start(record), "entities": []}
    _started_since(state)
    service, pid = sw.current(), None
    if (service and service[:2] == qwen.place and service[2]
            and (ready := _until(lambda: _serving_group(qwen), sw.START_WAIT_S))):
        pid = ready["pgid"]
        if llm_candidates.running_matches(qwen.item, pid)[0] is not None:
            pid = None                              # still the definition or files from before a repair
    if pid is None:
        if service := sw.current():
            if service[0] != qwen.label or not (service[1] in (Path(qwen.plist), sw.ROOT / "inkling.plist")
                                                or service[1].parent.parent == sw.ROOT / "runs"):
                raise TransitionRefused(UNMANAGED)
            if service[2]:
                _until(lambda: not _generating(), IDLE_WAIT_S)
                state["group"] = _group(service[2])
            _note(state)
            _unload(service, state["group"])
        _release(state)
        pid = _load(state, qwen, stamps, _note)
    _confirm(qwen, pid, stamps)
    sw.publish("qwen", qwen.model)
    folder = sw.ROOT / "abandoned"
    folder.mkdir(mode=0o700, exist_ok=True)
    kept = folder / f"{int(time.time())}.json"
    receipt = {"confirmed_by": "human", "reason": reason, "at": int(time.time()), "model": qwen.model, "record": text}
    safe_io.atomic_write(str(kept), lambda stream: json.dump(receipt, stream, ensure_ascii=False), 0o600)
    run = record.get("run") if isinstance(record, dict) else None
    _forget({"run": run if isinstance(run, str) and _RUN.fullmatch(run) else None})
    return kept, qwen.model


def _recorded_group(record):
    """The group from a record that may be damaged, or None. ``released`` also reads ``retiring``."""
    with suppress(KeyError, TypeError, ValueError):
        group = {name: int(record["group"][name]) for name in ("pgid", "started")}
        if group["pgid"] > 1:
            return group
    return None


def _recorded_start(record):
    """The start without a noted group from a record that may be damaged, or None."""
    with suppress(KeyError, TypeError, ValueError):
        start = record["unnoted"]
        return {"server": str(start["server"]), "at": int(start["at"])}
    return None


def _differing_name(served):
    """A sentence for the person when ordinary requests still ask for another model than ``served``.

    The setting is not changed here: approvals of the semantic analysis are bound to that name, and
    install.sh is the one place that knows when it may follow the server."""
    config, state = mcs_util.config_read_state(os.path.join(mcs_util.HOME, "config.json"))
    endpoint, asked = local_llm.resolve(config)
    if state == "unreadable" or not sw.manages(endpoint) or asked == served:
        return ""
    return (f"\n設定の AI モデル名（{asked}）が、起動した {served} と違うため、通常のAI処理はまだ再開しません。"
            f"./install.sh を実行して設定を合わせてください。合わせられなかったときは、その表示に従ってください")


def _current_qwen(record):
    """Qwen as its LaunchAgent defines it now. The name comes from profile.json or, when that cannot be
    read, from the record."""
    try:
        settings = sw.read_profile("inkling")
        label, model = settings["label"], settings["qwen"]
    except (OSError, ValueError, KeyError, TypeError, sw.Refused):
        try:
            rows = [record["origin"]["entity"], *record["entities"]]
            label, model = record["label"], next(row["item"]["model"] for row in rows if row["item"]["slot"] == "qwen")
        except (KeyError, TypeError, StopIteration):
            raise TransitionRefused(RECORD_INVALID) from None
    item = _despite_full_volume(llm_candidates._llama({"label": label, "qwen": model}, llm_candidates._digests()))
    entity = _define(item, label)
    if "--alias" in item.argv[:-1] and item.argv[item.argv.index("--alias") + 1] != model:
        raise TransitionRefused(ENTITY_CHANGED)     # it would answer with another name than profile.json expects
    return entity
