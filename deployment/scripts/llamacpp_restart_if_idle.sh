#!/bin/bash
# Daily restart only after a valid, idle /slots observation within 15 minutes.
exec __PYTHON__ - __DATA__ __RUN_LOG_HELPER__ <<'PY'
import datetime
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
# install.sh leaves this marker when it published a changed ai.mcs.llamaserver
# plist but kept the serving model running; kickstart would reuse the old one.
RELOAD_PENDING = os.path.join(DATA, ".llama-reload-pending")
LLAMA_PLIST = os.path.expanduser("~/Library/LaunchAgents/ai.mcs.llamaserver.plist")
HERMES_PLIST = os.path.expanduser("~/Library/LaunchAgents/ai.hermes.llamacpp.plist")
BOOTSTRAP_ATTEMPTS = 3
# bootout cannot be withdrawn: giving up early only leaves the job unloaded
# once launchd finishes. launchd SIGKILLs after ExitTimeOut (20 s by default),
# but releasing a large mmapped model can hold the teardown well past that.
UNLOAD_WAIT = 300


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
    """True only when the running server already answers as the published model.

    install.sh records the served model name as local_llm.model only when it
    reloads the server itself, so this job applies only definition changes
    that keep the model; a model change waits for install.sh.
    """
    name = published_model_name()
    models = probe_json("/v1/models", deadline)
    rows = models.get("data") if isinstance(models, dict) else None
    if name is None or not isinstance(rows, list):
        return False
    return any(isinstance(row, dict) and row.get("id") == name for row in rows)


def loaded(label):
    return subprocess.run(
        ["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
    ).returncode == 0


def load_definition(label):
    """bootstrap the published plist; a later run retries while the marker stays."""
    domain = f"gui/{os.getuid()}"
    rc = 1
    for attempt in range(BOOTSTRAP_ATTEMPTS):
        if attempt:
            time.sleep(2)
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


def reload_definition(label):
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
    return load_definition(label)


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
            return load_definition("ai.mcs.llamaserver")
        log("no llamacpp launchd agent loaded — restart skipped")
        return 0

    deadline = time.monotonic() + 900
    reload = label == "ai.mcs.llamaserver" and reload_pending()
    if reload and not same_model_after_reload(deadline):
        # kickstart keeps the loaded definition, so the served model and the
        # saved local_llm.model stay in step until install.sh applies the change.
        reload = False
        log("updated definition changes the served model (or it is unknown) — "
            "load it by hand (bootout/bootstrap) when idle, then rerun install.sh; "
            "restarting the current one")
    while time.monotonic() < deadline:
        busy = busy_slots(deadline)
        if busy == 0 and time.monotonic() < deadline:
            # The server has no atomic idle-and-restart API; keep this check next to kickstart.
            if reload and reload_pending():
                return reload_definition(label)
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
