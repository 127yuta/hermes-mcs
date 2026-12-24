#!/bin/bash
# Daily restart only after a valid, idle /slots observation within 15 minutes.
exec __PYTHON__ - __DATA__ __RUN_LOG_HELPER__ <<'PY'
import datetime
import fcntl
import json
import os
import plistlib
import selectors
import stat
import subprocess
import sys
import time
from contextlib import suppress
from xml.parsers.expat import ExpatError

DATA, HELPER = sys.argv[1:3]
MAX_RESPONSE = 65536
# install.sh leaves this marker (empty) when it published a changed ai.mcs.llamaserver
# plist but kept the serving model running; kickstart would reuse the old one.
# This job writes the model name it confirmed into the marker before its own bootout,
# so a later run can tell its unfinished reload from install.sh's unconfirmed one.
RELOAD_PENDING = os.path.join(DATA, ".llama-reload-pending")
LLAMA_PLIST = os.path.expanduser("~/Library/LaunchAgents/ai.mcs.llamaserver.plist")
HERMES_PLIST = os.path.expanduser("~/Library/LaunchAgents/ai.hermes.llamacpp.plist")
BOOTSTRAP_ATTEMPTS = 3
MODEL_NAME_MAX = 512
# bootout cannot be withdrawn: giving up early only leaves the job unloaded
# once launchd finishes. launchd SIGKILLs after ExitTimeOut (20 s by default),
# but releasing a large mmapped model can hold the teardown well past that.
UNLOAD_WAIT = 300
# The model-operation lock of mcs/llm/transport/llm_operation.py, repeated here because this script
# runs without the checkout's import paths.
MODEL_DIR = os.path.expanduser("~/.mcs-llm-switch")
OPERATION_WAIT = 5


def log(message):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = subprocess.run([sys.executable, "-I", HELPER, "append-stdin", "--data-dir", DATA],
                            input=f"{stamp} {message}\n".encode())
    if result.returncode:
        raise OSError("mcs_log_append_failed")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def probe_json(path, deadline):
    """Return the server's bounded JSON answer for path, or None when unknown."""
    request_deadline = min(deadline, time.monotonic() + 5)
    proc = subprocess.Popen(
        ["/usr/bin/curl", "--disable", "--noproxy", "*", "--max-redirs", "0", "--fail",
         "--silent", "--max-time", "5", f"http://127.0.0.1:8080{path}"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    try:
        data = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = request_deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    return None
                chunk = os.read(proc.stdout.fileno(), MAX_RESPONSE + 1 - len(data))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > MAX_RESPONSE:
                    return None
        remaining = request_deadline - time.monotonic()
        if remaining <= 0 or proc.wait(timeout=remaining) != 0:
            return None
        return json.loads(data, object_pairs_hook=unique_keys)
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        return None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()


def busy_slots(deadline):
    """Return a strict busy count, or None when the observation is unknown."""
    slots = probe_json("/slots", deadline)
    if not isinstance(slots, list) or not slots:
        return None
    if any(not isinstance(slot, dict) or type(slot.get("is_processing")) is not bool
           for slot in slots):
        return None
    return sum(slot["is_processing"] for slot in slots)


def reload_pending():
    """Trust only the owner's single-link, non-writable-by-others marker (as install.sh does)."""
    try:
        st = os.lstat(RELOAD_PENDING)
    except FileNotFoundError:
        return False
    return (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
            and not st.st_mode & 0o022)


def recorded_model():
    """The model name this job confirmed before its bootout, or None (install.sh's empty marker)."""
    if not reload_pending():
        return None
    try:
        fd = os.open(RELOAD_PENDING, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(MODEL_NAME_MAX + 1)
    except OSError:
        return None
    try:
        name = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    return name if 0 < len(raw) <= MODEL_NAME_MAX and name else None


def record_model(name):
    """Write the confirmed model name into the trusted marker; False when it cannot."""
    if not reload_pending():
        return False
    try:
        fd = os.open(RELOAD_PENDING, os.O_WRONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "wb") as handle:
            st = os.fstat(handle.fileno())
            if not (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1):
                return False
            handle.truncate(0)
            handle.write(name.encode("utf-8"))
    except OSError:
        return False
    return True


def published_model_name():
    """The --alias of the published plist, or None when it cannot be read."""
    try:
        st = os.lstat(LLAMA_PLIST)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return None
        with open(LLAMA_PLIST, "rb") as handle:
            args = plistlib.load(handle).get("ProgramArguments")
    except (OSError, ValueError, ExpatError):
        return None
    if not isinstance(args, list):
        return None
    for flag, value in zip(args, args[1:]):
        if flag == "--alias" and isinstance(value, str) and value.strip():
            return value
    return None


def same_model_after_reload(deadline):
    """The published model's name when the running server already answers as it, else None.

    install.sh records the served model name as local_llm.model only when it
    reloads the server itself, so this job applies only definition changes
    that keep the model; a model change waits for install.sh.
    """
    name = published_model_name()
    models = probe_json("/v1/models", deadline)
    rows = models.get("data") if isinstance(models, dict) else None
    if name is None or not isinstance(rows, list):
        return None
    return name if any(isinstance(row, dict) and row.get("id") == name for row in rows) else None


def loaded(label):
    return subprocess.run(
        ["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
    ).returncode == 0


def load_definition(label, model):
    """bootstrap the published plist while it still serves ``model``; a later run retries while the marker stays."""
    domain = f"gui/{os.getuid()}"
    rc = 1
    for attempt in range(BOOTSTRAP_ATTEMPTS):
        if attempt:
            time.sleep(2)
        if published_model_name() != model:
            # install.sh rewrote the plist meanwhile (or it is unreadable): its model was never confirmed.
            log(f"published {label} no longer serves the confirmed model — not loaded; "
                "rerun install.sh to load the AI server and record its model")
            print(f"llamacpp restart: the published {label} definition changed its model; "
                  "rerun install.sh to load the AI server")
            return 1
        try:
            rc = subprocess.run(["/bin/launchctl", "bootstrap", domain, LLAMA_PLIST],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=30).returncode
        except subprocess.TimeoutExpired:
            rc = 124
        if rc != 0:
            # The job was confirmed unloaded first, so a loaded job is this definition.
            try:
                rc = 0 if loaded(label) else rc
            except subprocess.TimeoutExpired:
                pass
        if rc == 0:
            break
    if rc != 0:
        log(f"bootstrap {label} FAILED rc={rc} — reload still pending; the next run retries")
        print(f"llamacpp restart: bootstrap {label} failed (rc={rc}); the next daily run "
              "retries it, or rerun install.sh to load the AI server now")
        return rc
    if reload_pending():
        with suppress(FileNotFoundError):
            os.remove(RELOAD_PENDING)
    log(f"reloaded {label} with its updated definition (bootstrap)")
    return 0


def reload_definition(label, model):
    """Load the published plist: bootout/bootstrap, the way install.sh applies a change."""
    with suppress(subprocess.TimeoutExpired):
        subprocess.run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/{label}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    # bootstrap is refused while launchd still tears the old job down.
    unload_deadline = time.monotonic() + UNLOAD_WAIT
    while True:
        try:
            if not loaded(label):
                break
        except subprocess.TimeoutExpired:
            pass  # unknown: keep waiting within the limit
        if time.monotonic() >= unload_deadline:
            # launchd may still finish the unload: the job ends up stopped, not on its old definition.
            log(f"bootout {label} did not finish within {UNLOAD_WAIT}s — the AI server may stop "
                "until the next run loads it; reload still pending")
            print(f"llamacpp restart: {label} was still unloading after {UNLOAD_WAIT}s; the AI server "
                  "may stay stopped until the next daily run loads it, or rerun install.sh to load it now")
            return 1
        time.sleep(1)
    return load_definition(label, model)


def own_lock_file(fd, path):
    check_model_directory()
    held, named = os.fstat(fd), os.stat(path, follow_symlinks=False)
    if (not stat.S_ISREG(held.st_mode) or held.st_uid != os.getuid() or held.st_nlink != 1
            or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino)):
        raise OSError("model_operation_lock_unverifiable")


def check_model_directory():
    directory = os.stat(MODEL_DIR, follow_symlinks=False)
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o022:
        raise OSError("model_operation_lock_unverifiable")
    return directory


def model_operation():
    """Keep model comparisons, switches and updates out until the descriptor is closed or this process ends.

    Returns the descriptor (None on a host without the model switch) and why the restart is skipped
    this time, or None. The commands started here do not get the descriptor."""
    path = os.path.join(MODEL_DIR, "operation")
    fd = None
    try:
        try:
            directory = check_model_directory()
        except FileNotFoundError:
            return None, None
        parent = os.open(MODEL_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(directory, os.fstat(parent)):
                raise OSError("model_operation_lock_unverifiable")
            fd = os.open("operation", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                         0o600, dir_fd=parent)
        finally:
            os.close(parent)
        own_lock_file(fd, path)
        for attempt in range(OPERATION_WAIT + 1):
            if attempt:
                time.sleep(1)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                pass
        else:
            return fd, "a model comparison, a model switch or an update is running"
        os.fchmod(fd, 0o600)
        own_lock_file(fd, path)
    except OSError:
        if fd is not None:
            os.close(fd)
        return None, "the model-operation lock cannot be verified"
    for name in ("restore.json", "pending"):
        if os.path.lexists(os.path.join(MODEL_DIR, name)):
            return fd, "a model comparison or switch was left unfinished"
    return fd, None


def main():
    log("checking loaded llamacpp agent before idle wait")
    # Preserve loaded-label precedence; --no-llm needs no slot probe.
    label = ""
    for candidate in ("ai.hermes.llamacpp", "ai.mcs.llamaserver"):
        if loaded(candidate):
            label = candidate
            break
    if not label:
        # A reload this job began (bootout done, bootstrap failed) is finished
        # here; Hermes' own agent is never second-guessed.
        if reload_pending() and os.path.isfile(LLAMA_PLIST) and not os.path.exists(HERMES_PLIST):
            model = recorded_model()
            if model is not None:
                held, skipped = model_operation()
                if held is not None and not skipped and (loaded("ai.hermes.llamacpp") or loaded("ai.mcs.llamaserver")):
                    skipped = "the AI server was started meanwhile"
                if skipped:
                    log(f"{skipped} — not loaded this time")
                    return 0
                return load_definition("ai.mcs.llamaserver", model)
            # install.sh's own record: no running server confirmed that model.
            log("no llamacpp launchd agent loaded; the pending definition's model was never "
                "confirmed — not loaded; rerun install.sh to load the AI server")
            return 0
        log("no llamacpp launchd agent loaded — restart skipped")
        return 0

    deadline = time.monotonic() + 900
    reload = label == "ai.mcs.llamaserver" and reload_pending()
    model = same_model_after_reload(deadline) if reload else None
    if reload and model is None:
        # kickstart keeps the loaded definition, so the served model and the
        # saved local_llm.model stay in step until install.sh applies the change.
        reload = False
        log("updated definition changes the served model (or it is unknown) — "
            "load it by hand (bootout/bootstrap) when idle, then rerun install.sh; "
            "restarting the current one")
    elif reload and not record_model(model):
        reload = False
        log("could not record the confirmed model in the reload marker — restarting the current one")
    while time.monotonic() < deadline:
        busy = busy_slots(deadline)
        if busy == 0 and time.monotonic() < deadline:
            # Taken only now: the wait above may last 15 minutes and must not block anyone.
            held, skipped = model_operation()
            # An operation that ended while this job waited may have changed the server or left it working.
            again = False
            if held is not None and not skipped:
                if not loaded(label):
                    skipped = "the AI server changed meanwhile"
                elif reload and same_model_after_reload(deadline) != model:
                    if published_model_name() == model:   # no usable answer this time: ask again
                        again = True
                    else:
                        skipped = "the published AI server definition changed meanwhile"
                elif busy_slots(deadline) != 0:     # asked last: a request may start during the checks above
                    again = True
            if skipped:
                log(f"{skipped} — restart skipped")
                return 0
            if again:                   # busy or unknown again: let others have the lock and keep waiting
                os.close(held)
                time.sleep(max(0, min(10, deadline - time.monotonic())))
                continue
            # The server has no atomic idle-and-restart API; keep this check next to kickstart.
            if reload and reload_pending():
                if published_model_name() == model:
                    return reload_definition(label, model)
                # install.sh published another model during the wait: unloading now would leave
                # neither model running, so keep the loaded definition and leave the change to it.
                log("published definition changed its model during the idle wait — not unloaded; "
                    "restarting the current one; rerun install.sh to load the new model")
            result = subprocess.run(
                ["/bin/launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}"],
                timeout=5,
            )
            if result.returncode == 0:
                log(f"idle — restarted {label} (kickstart -k)")
            else:
                log(f"kickstart -k {label} FAILED rc={result.returncode}")
                print(f"llamacpp restart: kickstart -k {label} failed (rc={result.returncode})")
            return result.returncode
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(10, remaining))
    log("slots busy or unknown after 15m — restart skipped")
    return 0


try:
    sys.exit(main())
except (OSError, subprocess.TimeoutExpired) as exc:
    with suppress(OSError):
        log(f"restart FAILED ({type(exc).__name__})")
    print(f"llamacpp restart: failed ({type(exc).__name__})")
    sys.exit(1)
PY
