"""Optional macOS session switch for a preinstalled local Inkling server."""
from __future__ import annotations

import argparse
import calendar
from contextlib import contextmanager, suppress
from contextvars import ContextVar
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse

from llm_operation import (RECOVER_WAIT_S, ROOT, Refused, check_directory, check_model_lock,
                           open_model_lock, operation)

LABELS = ("ai.mcs.llamaserver", "ai.hermes.llamacpp")
DOMAIN = f"gui/{os.getuid()}"
RESERVE = 5 * 1024**3
MIN_SLOT_CONTEXT = 16384
ENDPOINT = "http://127.0.0.1:8080/v1/chat/completions"
RECOVERY_WAIT_S = 2
RECOVERY_POLL_S = 0.1
STOP_WAIT_S = 300
START_WAIT_S = 150


# During a comparison: the llm_transition.Entity being measured, in the measuring thread only.
evaluation_owner = ContextVar("evaluation_owner", default=False)


class SwitchBusy(BlockingIOError):
    """No HTTP request has been sent."""


@contextmanager
def guard(path, exclusive=True, wait_s=0):
    """One of the locks taken below ``operation``. ``wait_s`` lets a comparison pass a request that
    only looks in and leaves again; everything else answers at once."""
    path = Path(path)
    directory = check_directory(path.parent)
    fd = open_model_lock(path, directory)
    try:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        deadline = time.monotonic() + wait_s if wait_s else None
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if deadline is None or time.monotonic() >= deadline:
                    raise SwitchBusy("backend busy") from exc
                time.sleep(RECOVERY_POLL_S)
        check_model_lock(fd, path, directory)
        yield
    finally:
        os.close(fd)


def read_profile(preset=None):
    """Only local operators can register files. UI selects a fixed identifier."""
    settings = json.loads((ROOT / "profile.json").read_text())
    if not isinstance(settings, dict):
        raise Refused("invalid profile")
    selected = ROOT / "preset"
    if preset is None:
        preset = selected.read_text().strip() if selected.is_file() else "inkling"
    if preset == "inkling":
        return settings
    catalog = settings.get("profiles", {})
    if not isinstance(catalog, dict) or len(catalog) > 16:
        raise Refused("invalid profile catalog")
    seen = {settings.get("qwen"), settings.get("inkling")}
    for key, item in catalog.items():
        if (not re.fullmatch(r"[a-z0-9_-]{1,40}", key) or key in ("qwen", "inkling")
                or not isinstance(item, dict) or set(item) != {"model", "config", "weights", "draft"}
                or not all(isinstance(v, str) and v.strip() for v in item.values())
                or item["model"] in seen):
            raise Refused("invalid profile entry")
        seen.add(item["model"])
    if not isinstance(preset, str) or preset not in catalog:
        raise Refused("unknown profile")
    entry = dict(catalog[preset])
    return dict(settings, inkling=entry.pop("model"), **entry, preset=preset)


def comparison_key(profile):
    """Bind an aggregate to both configured model identities without exposing local paths."""
    models = [profile.get("qwen"), profile.get("inkling")]
    if not all(isinstance(model, str) and model.strip() for model in models) or models[0] == models[1]:
        return None
    return hashlib.sha256(json.dumps(models, ensure_ascii=True).encode()).hexdigest()


def choose_profile(key):
    if any((ROOT / f).exists() for f in ("restore.json", "pending", "active")):
        raise Refused("return to Qwen first")
    settings = read_profile(key)
    if verified_backend() != settings["qwen"]:
        raise Refused("not on Qwen")
    preflight(settings)
    staged = ROOT / "preset.next"
    staged.write_text(key)
    staged.replace(ROOT / "preset")


def manages(endpoint):
    """Whether an endpoint names the switched server. It listens on 127.0.0.1 only
    (``owns_port``), so ``::1`` is another server even on the same port."""
    try:
        parts = urllib.parse.urlsplit(endpoint)
        return (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")
                and parts.port == 8080 and parts.path == urllib.parse.urlsplit(ENDPOINT).path)
    except ValueError:
        return False


def _model_name(model):
    """The model's own name in an id, GGUF file name or path, without the folders before it."""
    tail = re.split(r"[/\\]", model.strip().rstrip("/\\"))[-1]
    tail = re.sub(r"(?:-\d{5}-of-\d{5})?\.gguf$", "", tail, flags=re.I)
    return "".join(c for c in tail if c.isprintable())


def model_label(model):
    """Shorten names only for display, never to identify the model."""
    return _model_name(model)[:80]


_QUANT = r"I?Q[0-9]+(?:_[0-9A-Z]+)*|B?F16|F32|[0-9]+bit"
_PACKAGING = re.compile(rf"(?:[-_.:](?:UD|GGUF|MLX|latest|{_QUANT}))++$", re.I)


def same_model(configured, served):
    """Whether a served id can mean the configured model: it contains that name. A quantization
    only one side states is no difference: install.sh names some models without it."""
    def split(model):
        label = _model_name(model).lower()
        # Only look for packaging suffixes in a file name's worth of text, even for a very long served id.
        stem = label[:-255] + _PACKAGING.sub("", label[-255:])
        return stem, re.findall(_QUANT, label[len(stem):], re.I)
    (stem, quant), (other, other_quant) = split(configured), split(served)
    return (re.search(rf"(?<![0-9a-z]){re.escape(stem)}(?![0-9a-z])", other) is not None
            and (not quant or not other_quant or quant == other_quant))


def _expected(default):
    """The model the managed server must be serving, and whether Strata serves it. A comparison
    answers with the entity it measures; the saved selection stays as it was before it."""
    owner = evaluation_owner.get()
    if owner:
        return owner.model, owner.strata
    try:
        model = (ROOT / "active").read_text().strip()
    except FileNotFoundError:
        return default, False
    if not model:
        raise Refused("empty model marker")
    return model, True


def selected_model(endpoint, default):
    """Resolve the model for fingerprints, extraction and transport together."""
    return _expected(default)[0] if manages(endpoint) else default


def verified_backend(*, require_idle=True):
    owner = evaluation_owner.get()
    if owner:
        label, path, model = owner.label, Path(owner.plist), owner.model
        selected = model
    else:
        profile = read_profile()
        label = profile["label"]
        selected, strata = _expected(profile["qwen"])
        path = ROOT / "inkling.plist" if strata else Path.home() / "Library/LaunchAgents" / (label + ".plist")
        model = profile["inkling" if strata else "qwen"]
    service = current()
    if not service or service[0] != label or not service[2] or not owns_port(service[2]):
        raise Refused("unverified service")
    if (service[1] != path or selected != model
            or not (idle(model) if require_idle else model_matches(model))):
        raise Refused("stale or busy backend")
    return model


@contextmanager
def wire(endpoint, body):
    """Never silently retarget a request admitted for a different model."""
    if not manages(endpoint) or not os.path.lexists(ROOT):
        yield body
        return
    with guard(ROOT / "lock", False):
        owner = evaluation_owner.get()
        if os.path.lexists(ROOT / "restore.json") and not owner:
            raise SwitchBusy("synthetic evaluation reserved")
        if os.path.lexists(ROOT / "pending"):
            raise SwitchBusy("switch incomplete")
        if not owner and not (ROOT / "profile.json").exists():
            if (ROOT / "active").exists():
                raise SwitchBusy("missing profile")
            yield body
            return
        model, strata = _expected(None if owner else read_profile()["qwen"])
        if body.get("model") != model:
            raise SwitchBusy("stale model")
        if not strata:
            yield body
            return
        with guard(ROOT / "serial"):
            if verified_backend() != body["model"]:
                raise SwitchBusy("stale Inkling name")
            adapted = dict(body, reasoning_effort="low")
            adapted.pop("id_slot", None)
            adapted.pop("chat_template_kwargs", None)
            try:
                yield adapted
            except OSError as error:
                # The server may still be generating the answer nobody reads any more.
                _await_idle(error, body["model"])
                raise


def _await_idle(error, model):
    """Hold the serial lock a moment longer after a sent request broke off, so that the next
    request or a switch does not meet a server that is still working. Never raises: the
    caller re-raises ``error``. A request that was never sent leaves nothing to wait for."""
    with suppress(Exception):
        from bounded_http import NotSentTimeout
        if (isinstance(error, (SwitchBusy, NotSentTimeout))
                or isinstance(getattr(error, "reason", error), ConnectionRefusedError)):
            return
    deadline = time.monotonic() + RECOVERY_WAIT_S
    while True:
        with suppress(Exception):
            if idle(model):
                return
        if time.monotonic() >= deadline:
            return
        time.sleep(RECOVERY_POLL_S)


def probe(path):
    # Fixed loopback only. HTTPConnection follows neither proxies nor redirects.
    client = http.client.HTTPConnection("127.0.0.1", 8080, timeout=2)
    try:
        client.request("GET", path, headers={"Connection": "close"})
        response = client.getresponse()
        data = response.read(65537)
        if response.status != 200 or len(data) > 65536:
            raise Refused("probe failed")
        return json.loads(data)
    finally:
        client.close()


def model_matches(model):
    data = probe("/v1/models")["data"]
    return len(data) == 1 and data[0]["id"] == model


def sufficient_context(n_ctx):
    """Share the token limit between the managed server check and its diagnostics."""
    return type(n_ctx) is int and n_ctx >= MIN_SLOT_CONTEXT


def idle(model):
    if not model_matches(model):
        return False
    slots = probe("/slots")
    return (isinstance(slots, list) and bool(slots)
            and all(isinstance(s, dict) and s.get("is_processing") is False
                    and sufficient_context(s.get("n_ctx")) for s in slots))


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=20, check=False)


def current():
    found = []
    for label in LABELS:
        result = run("/bin/launchctl", "print", f"{DOMAIN}/{label}")
        if result.returncode:
            if result.returncode != 113 and "Could not find service" not in result.stderr:
                raise Refused("launchctl print failed")
            continue
        path = re.search(r"(?m)^([ \t]*)path = (.+)$", result.stdout)
        if not path:
            raise Refused("unknown service path")
        # Nested launchd coalitions have a state of their own. Only the
        # service fields at the same depth as its plist describe the job.
        indent = re.escape(path[1])
        pids = re.findall(rf"(?m)^{indent}pid[ \t]*=[ \t]*(.*)$", result.stdout)
        states = re.findall(rf"(?m)^{indent}state = (.+)$", result.stdout)
        if not pids and states != ["not running"]:
            raise Refused("unknown service state")
        if pids and (len(pids) != 1 or not re.fullmatch("[1-9][0-9]*", pids[0])
                     or "not running" in states):
            raise Refused("invalid service pid")
        found.append((label, Path(path[2]), int(pids[0]) if pids else None))
    if len(found) > 1:
        raise Refused("multiple registered services")
    return found[0] if found else None


def vacant():
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", 8080))
        except OSError:
            return False
    return True


def group_alive(group):
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    return True


def started_at(pid):
    """When a process started (Unix seconds), or None when it is gone or cannot be read."""
    result = run("/usr/bin/env", "LC_ALL=C", "TZ=UTC", "/bin/ps", "-o", "lstart=", "-p", str(pid))
    try:
        return calendar.timegm(time.strptime(result.stdout.strip(), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def wait(check, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if check():
                return
        except (OSError, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError, http.client.HTTPException, Refused):
            pass
        time.sleep(0.5)
    raise Refused("service did not reach expected state")


def owns_port(pid):
    result = run("/usr/sbin/lsof", "-nP", "-a", "-iTCP:8080", "-sTCP:LISTEN", "-Fpn")
    lines = result.stdout.splitlines()
    pids = [int(line[1:]) for line in lines if line.startswith("p")]
    names = [line[1:] for line in lines if line.startswith("n")]
    for owner in pids:
        try:
            if os.getpgid(owner) != pid:
                return False
        except ProcessLookupError:
            return False
    return not result.returncode and bool(pids) and set(names) == {"127.0.0.1:8080"}


def retiring_group():
    """The process group an interrupted stop left behind, while it still runs. Otherwise None."""
    path = ROOT / "retiring"
    try:
        text, written = path.read_text().strip(), path.stat().st_mtime
    except FileNotFoundError:
        return None
    if not text:
        return None                     # an earlier version on a full disk; it then stopped nothing
    try:
        group = int(text)
    except ValueError:
        raise Refused("invalid retiring group") from None
    if group <= 1:
        raise Refused("invalid retiring group")
    # Older than the record: the group it names. Younger: another process got the number since.
    if (started_at(group) or 0) > written + 1:
        return None
    return group if group_alive(group) else None


def unload(service, *, recorded=False):
    """Unload a job the caller has identified, without waiting. Returns its process group, or None
    when it had no process. The number stays in ``retiring`` until the caller has seen it end.
    ``recorded``: the recovery record on disk names the group too, so a full disk does not stop this."""
    label, _path, pid = service
    group = os.getpgid(pid) if pid else None
    if group and group != pid:
        raise Refused("not an isolated launchd process group")
    if not vacant() and (not pid or not owns_port(pid)):
        raise Refused("unexpected listener; not stopping")
    if group:
        try:
            staged = ROOT / "retiring.next"
            staged.write_text(str(group))
            staged.replace(ROOT / "retiring")
        except OSError:
            if not recorded:
                raise
    if run("/bin/launchctl", "bootout", f"{DOMAIN}/{label}").returncode:
        raise Refused("bootout failed")
    return group


def stop(label, path, *, stopped=None):
    service = current()
    if stopped is not None and service != stopped:
        raise Refused("stopped service changed")
    if not service:
        if not vacant():
            raise Refused("port occupied")
        return
    if service[:2] != (label, path):
        raise Refused("unexpected service; not stopping")
    group = unload(service)
    wait(lambda: not current() and (not group or not group_alive(group)) and vacant(), STOP_WAIT_S)
    (ROOT / "retiring").unlink(missing_ok=True)


def load(path):
    if current() or not vacant():
        raise Refused("service or port still active")
    if run("/bin/launchctl", "bootstrap", DOMAIN, str(path)).returncode:
        raise Refused("bootstrap failed")


def serving(label, path, model):
    """Whether exactly this job answers on the port with this model and no request."""
    service = current()
    return (service and service[:2] == (label, path) and service[2]
            and owns_port(service[2]) and idle(model))


def start(label, path, model):
    load(path)
    wait(lambda: serving(label, path, model), START_WAIT_S)


def strata_plist(label, args, folder):
    """The job definition of a Strata model. Login never starts it: it lies outside LaunchAgents."""
    return plistlib.dumps(dict(Label=label, ProgramArguments=args, RunAtLoad=True, KeepAlive=False,
                               WorkingDirectory=folder, EnvironmentVariables={"STRATA_BIND": "127.0.0.1"}))


def preflight(profile):
    binary = Path(profile["strata"])
    config = Path(profile["config"])
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        raise Refused("missing Strata executable")
    if not config.is_absolute() or not config.is_file():
        raise Refused("missing Strata run config")
    settings = json.loads(config.read_text())
    if settings.get("api_monitor") or settings.get("open_browser") or settings.get("lazy_load"):
        raise Refused("turn off request monitoring, browser and lazy load")
    if profile.get("preset"):
        if Path(profile["weights"]).name not in json.dumps(settings):
            raise Refused("profile weights mismatch")
    elif "inkling" not in json.dumps(settings).lower() or "sq-10" not in json.dumps(settings).lower():
        raise Refused("expected an Inkling SQ-10 run profile")
    for key, minimum in (("weights", 10_000_000_000), ("draft", 500_000_000)):
        if profile.get("preset"):
            minimum = 1
        path = Path(profile[key])
        if (not path.is_absolute() or not path.is_file() or path.stat().st_size < minimum
                or not os.access(path, os.R_OK)):
            raise Refused(f"missing or incomplete {key}")
        if shutil.disk_usage(path.parent).free < RESERVE:
            raise Refused("model volume below 5 GiB reserve")
    if shutil.disk_usage(ROOT).free < RESERVE:
        raise Refused("home volume below 5 GiB reserve")
    args = [str(binary), "serve", "--profile", str(config),
            "--port", "8080"]
    if run(*args, "--plan", "--output", "json").returncode:
        raise Refused("Strata profile plan failed")
    return args


def switch(target, profile, *, stopped=None):
    label = profile["label"]
    if label not in LABELS:
        raise Refused("unsupported launch agent")
    original = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    other = ROOT / "inkling.plist"
    pending = ROOT / "pending"
    if plistlib.loads(original.read_bytes())["Label"] != label:
        raise Refused("original plist mismatch")
    service = current()
    if service and (service[0] != label or service[1] not in (original, other)):
        raise Refused("unmanaged service")
    if stopped is not None and (target != "qwen" or service != stopped
                                or service[2] is not None or not vacant()):
        raise Refused("cannot recover stopped service")
    old_group = retiring_group()
    if old_group and (not service or old_group != service[2]):
        raise Refused("previous process group still active")
    (ROOT / "retiring").unlink(missing_ok=True)
    prior = "inkling" if service and service[1] == other else "qwen"
    models = {key: profile[key] for key in ("inkling", "qwen")}
    if not all(isinstance(v, str) and v.strip() for v in models.values()) or models["qwen"] == models["inkling"]:
        raise Refused("invalid model IDs")
    if stopped is not None and not pending.exists() and (
            (ROOT / "active").exists() != (prior == "inkling")
            or selected_model(ENDPOINT, models["qwen"]) != models[prior]):
        raise Refused("stopped service profile mismatch")
    if target == "inkling":
        args = preflight(profile)
        if pending.exists() or not service:
            raise Refused("recover with qwen first")
    if service and service[2] and (not owns_port(service[2]) or not idle(models[prior])):
        raise Refused("model mismatch, busy or incompatible slots")
    if service and not service[2] and prior == target and stopped is None:
        raise Refused("job not running")
    if service and prior == target and service[2]:
        publish(target, models[target])
        return
    if target == "inkling":
        other.write_bytes(strata_plist(label, args, str(Path(profile["config"]).parent)))
    paths = {"inkling": other, "qwen": original}
    pending.touch()
    try:
        stop(label, paths[prior], stopped=stopped)
    except (Exception, KeyboardInterrupt):
        if current() == service and service and service[2] and owns_port(service[2]) and idle(models[prior]):
            publish(prior, models[prior])
        raise
    try:
        start(label, paths[target], models[target])
    except (Exception, KeyboardInterrupt):
        if target == "inkling":
            stop(label, other)
            start(label, original, models["qwen"])
            publish("qwen", models["qwen"])
            raise Refused("Inkling failed; Qwen restored") from None
        raise
    publish(target, models[target])


def publish(target, model):
    marker = ROOT / "active"
    if target == "inkling":
        staged = ROOT / "active.next"
        staged.write_text(model)
        staged.replace(marker)
    else:
        marker.unlink(missing_ok=True)
    (ROOT / "pending").unlink(missing_ok=True)


def storage_plan(directory):
    # Model, vision and draft plus one temporary copy of the largest file.
    needed = 11_700_000_000 + 10_500_000_000 + RESERVE
    free = shutil.disk_usage(directory).free
    print(f"Initial download estimate incl. reserve: {needed / 1024**3:.1f} GiB")
    if free < needed or shutil.disk_usage(Path.home()).free < RESERVE:
        raise Refused("insufficient space; use another volume or defer download")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--volume", type=Path, default=Path.home())
    parser.add_argument("action", choices=["plan", "status", "check", "inkling", "qwen", "recover"])
    parser.add_argument("--use-qwen", action="store_true",
                        help="recover: 元のモデルに戻せないとき、Qwen で再開する")
    parser.add_argument("--confirm-human", action="store_true", help="--use-qwen: 内容を確認した本人が指定する（必須）")
    parser.add_argument("--reason", default="", help="--use-qwen: 元のモデルに戻さない理由（必須）")
    args = parser.parse_args()
    action = args.action
    human = args.use_qwen, args.confirm_human, bool(args.reason.strip())
    if any(human) and (action != "recover" or not all(human)):
        parser.error("Qwen で再開するには recover --use-qwen --confirm-human --reason 理由 の全部を指定してください")
    if sys.platform != "darwin":
        raise Refused("macOS only")
    free = shutil.disk_usage(Path.home()).free
    print(f"Home free: {free / 1024**3:.1f} GiB; reserve: 5 GiB")
    if action == "plan":
        storage_plan(args.volume)
        return
    if action == "status":
        service = current()
        print("job:", service and service[1].name, "pending:", (ROOT / "pending").exists())
        return
    if action == "check":
        preflight(read_profile())
        print("local files ready")
        return
    with operation(ROOT, wait_s=RECOVER_WAIT_S if action == "recover" else 0):
        if action == "recover":
            recover_model(args.use_qwen, args.reason.strip())
        else:
            change_model(action)


def recover_model(use_qwen=False, reason=""):
    """The command line's way back after an interrupted comparison, with the operation lock held.
    It needs neither profile.json nor the care board's permission to switch."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import _mcs_path  # noqa: F401
    import llm_transition
    from llm_operation import ocr_paused
    with ocr_paused(required=False):
        print(llm_transition.recover(use_qwen=use_qwen, reason=reason))


def change_model(action):
    """The command line's switch, with the operation lock held. Returning to Qwen stays possible
    while an update is unfinished; leaving it does not."""
    if action == "inkling":
        # The update state lives outside this folder. Only this branch needs the other import roots.
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        import _mcs_path  # noqa: F401
        from llm_operation import require_no_update
        require_no_update()
    with guard(ROOT / "lock"):
        if os.path.lexists(ROOT / "restore.json"):
            raise Refused("recover the benchmark first")
        switch(action, read_profile())
        print("ready:", action)


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError,
            http.client.HTTPException) as exc:
        sys.exit(f"switch refused ({type(exc).__name__}); check status and recover with qwen")
