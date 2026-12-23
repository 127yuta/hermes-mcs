"""Deployment wrappers preserve quiesce guards and collect around the clock."""
import json
import os
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "deployment" / "scripts"

def test_drainer_spawn_scripts_guard_quiesce_marker():
    """Any wrapper that can spawn drainer work (extract_llm /
    semantic_drain) must exit on the update-in-progress marker — a
    cron firing mid-quiesce must never respawn what the updater just
    stopped (S8). Plain tick wrappers don't need the guard: they
    serialize on run.lock, which the updater holds."""
    for path in sorted(SCRIPTS.glob("*.sh")):
        body = path.read_text(encoding="utf-8")
        if "extract_llm.py" in body or "semantic_drain.py" in body:
            assert "update_in_progress.marker" in body, path.name




def test_check_runs_around_the_clock(tmp_path):
    """The scheduled tick always runs — no time-of-day thinning."""
    import subprocess
    import sys
    body = (SCRIPTS / "mcs_check.sh").read_text(encoding="utf-8")
    runner = tmp_path / "runner.sh"
    body = body.replace("__DATA__", str(tmp_path)) \
        .replace("__REPO__", str(tmp_path)) \
        .replace("__PYTHON__", str(tmp_path / "py")) \
        .replace("__WATCHDOG_GRACE__", "60")
    (tmp_path / "py").write_text(
        f'#!/bin/sh\n[ "$1" = "-" ] && exec {sys.executable} "$@"\n'
        'echo ran >> "$0.log"\n')
    (tmp_path / "py").chmod(0o755)
    runner.write_text(body)
    subprocess.run(["bash", str(runner)], env={"HOME": str(tmp_path)},
                   capture_output=True, timeout=30)
    assert (tmp_path / "py.log").exists()


def test_check_incomplete_alert_names_its_cause(tmp_path):
    """collection=incomplete names unread gaps and stalled backfills
    separately and never prints an empty project list; ok is silent."""
    import json
    import subprocess
    import sys
    body = (SCRIPTS / "mcs_check.sh").read_text(encoding="utf-8")
    runner = tmp_path / "runner.sh"
    runner.write_text(body.replace("__DATA__", str(tmp_path))
                      .replace("__REPO__", str(tmp_path))
                      .replace("__PYTHON__", str(tmp_path / "py"))
                      .replace("__WATCHDOG_GRACE__", "60"))
    # run_check stub exits 0; the health heredoc runs on a real python
    (tmp_path / "py").write_text(
        f'#!/bin/sh\n[ "$1" = "-" ] && exec {sys.executable} "$@"\nexit 0\n')
    (tmp_path / "py").chmod(0o755)
    bindir = tmp_path / ".local" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "date").write_text(
        "#!/bin/sh\ncase \"$1\" in\n  +%H) echo 12 ;;\n  +%M) echo 00 ;;\n"
        "  *) /bin/date \"$@\" ;;\nesac\n")
    (bindir / "date").chmod(0o755)
    for health, want in (
            ({"collection": "incomplete", "incomplete_projects": [7],
              "coverage_stalled": []},
             "mcs check: collection incomplete — projects 7\n"),
            ({"collection": "incomplete", "incomplete_projects": [],
              "coverage_stalled": [12, 34]},
             "mcs check: collection incomplete — stalled=12,34\n"),
            ({"collection": "ok", "incomplete_projects": [],
              "coverage_stalled": []}, "")):
        (tmp_path / "health.json").write_text(json.dumps(health))
        out = subprocess.run(["bash", str(runner)],
                             env={"HOME": str(tmp_path)},
                             capture_output=True, text=True, timeout=30)
        assert out.returncode == 0 and out.stdout == want, health


def _llama_restart(tmp_path, launchctl_body, *,
                   curl_body="printf '[{\"is_processing\":false}]\\n'\n",
                   extra_env=None, clock_step=900, monotonic_values=None, probe_timeout=False, log_failure=None):
    """Exercise the actual wrapper using only synthetic local command stubs."""
    import subprocess
    import sys
    bindir = tmp_path / "stub"
    bindir.mkdir(exist_ok=True)
    (bindir / "curl").write_text(
        '#!/bin/sh\n' + 'printf "%s\\n" "$@" >> "$0.args"\n' + curl_body)
    (bindir / "launchctl").write_text(
        '#!/bin/sh\n' + 'printf "%s\\n" "$@" >> "$0.args"\n' + launchctl_body)
    for f in (bindir / "curl", bindir / "launchctl"):
        f.chmod(0o755)
    for path in bindir.glob("*.args"):
        path.unlink()
    body = (SCRIPTS / "llamacpp_restart_if_idle.sh").read_text(
        encoding="utf-8")
    # Keep subprocess.wait's clock real; only the wrapper's polling is synthetic.
    clock = (
        "from types import SimpleNamespace\n"
        "_clock = [0]\n"
        "def wall_clock_jump():\n"
        "    raise AssertionError('wall clock must not control the wait')\n"
        "time = SimpleNamespace(monotonic=lambda: _clock[0], time=wall_clock_jump,\n"
        f"    sleep=lambda seconds: _clock.__setitem__(0, _clock[0] + max(seconds, {clock_step})))\n"
    )
    if log_failure:
        clock += (
            "_run = subprocess.run\n"
            "def fail_log(argv, *args, **kwargs):\n"
            "    if len(argv)>3 and argv[3]=='append-stdin':\n"
            + ("        raise OSError('synthetic-private-detail:/private/injected-path')\n"
               if log_failure == "start" else "        return subprocess.CompletedProcess(argv, 1)\n")
            + "    return _run(argv, *args, **kwargs)\n"
            "subprocess.run = fail_log\n"
        )
    if monotonic_values is not None:
        clock += (f"_ticks = iter({monotonic_values!r})\n"
                  f"time.monotonic = lambda: next(_ticks, {monotonic_values[-1]!r})\n")
    if probe_timeout:
        body = body.replace("import selectors\n",
                            "import selectors\n"
                            "selectors.DefaultSelector.select = lambda self, timeout: []\n")
    data = tmp_path / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    runner = tmp_path / "runner.sh"
    runner.write_text(body.replace("/usr/bin/curl", str(bindir / "curl"))
                      .replace("/bin/launchctl", str(bindir / "launchctl"))
                      .replace("__PYTHON__", sys.executable)
                      .replace("__RUN_LOG_HELPER__", str(SCRIPTS.parents[1] / "mcs/core/run_log.py"))
                      .replace("import time\n", "import time\n" + clock)
                      .replace("__DATA__", str(tmp_path / "data")))
    log = tmp_path / "data" / "mcs.log"
    log.unlink(missing_ok=True)
    proc = subprocess.run(["bash", str(runner)],
                          env={"HOME": str(tmp_path),
                               "PATH": "/usr/bin:/bin", **(extra_env or {})},
                          capture_output=True, text=True, timeout=30)
    return proc, log.read_text() if log.exists() else ""


def test_llama_restart_without_agent_is_a_clean_skip(tmp_path):
    """--no-llm / self-managed server does not even query the server."""
    proc, log = _llama_restart(tmp_path, "exit 113\n")
    assert proc.returncode == 0
    assert "restart skipped" in log
    assert not (tmp_path / "stub/curl.args").exists()
    arguments = (tmp_path / "stub/launchctl.args").read_text()
    assert "ai.hermes.llamacpp" in arguments and "ai.mcs.llamaserver" in arguments
    assert "kickstart" not in arguments


def test_llama_restart_reports_failed_kickstart(tmp_path):
    """A failed kickstart preserves its exit status and never reports success."""
    proc, log = _llama_restart(
        tmp_path, '[ "$1" = kickstart ] && exit 5\nexit 0\n')
    assert proc.returncode == 5
    assert "FAILED rc=5" in log and "restarted" not in log
    proc, log = _llama_restart(tmp_path, "exit 0\n")
    assert proc.returncode == 0
    assert "restarted ai.hermes.llamacpp" in log


def test_llama_restart_falls_back_to_loaded_repo_label(tmp_path):
    proc, log = _llama_restart(
        tmp_path, 'case "$2" in */ai.hermes.llamacpp) exit 113;; esac\nexit 0\n')
    assert proc.returncode == 0
    assert "restarted ai.mcs.llamaserver" in log


@pytest.mark.parametrize("pending", [False, True], ids=["restart", "not_loaded"])
@pytest.mark.parametrize("trouble", ["held", "restore.json", "pending", "operation", "folder_link", "shared_folder"])
def test_llama_restart_leaves_a_model_operation_alone(tmp_path, trouble, pending):
    """A comparison owns the server from its first check until the first model is back."""
    import fcntl
    root = tmp_path / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    lock = root / "operation"
    if trouble == "operation":                  # not a file this script may lock
        lock.symlink_to(tmp_path / "elsewhere")
    elif trouble == "folder_link":
        root.rename(tmp_path / "other")
        root.symlink_to(tmp_path / "other")
    elif trouble == "shared_folder":
        root.chmod(0o770)
    elif trouble != "held":
        (root / trouble).write_text("{}")
    launchctl = "exit 0\n"
    if pending:                                 # a definition waits and nothing is loaded
        _reload_marker(tmp_path).write_bytes(b"synthetic-model")
        _published_plist(tmp_path)
        launchctl = "exit 113\n"
    with open(os.devnull if trouble in ("operation", "folder_link", "shared_folder") else lock, "ab") as holder:
        if trouble == "held":
            fcntl.flock(holder, fcntl.LOCK_EX)
        proc, log = _llama_restart(tmp_path, launchctl)
    assert proc.returncode == 0, proc.stderr
    assert ("not loaded this time" if pending else "restart skipped") in log
    arguments = (tmp_path / "stub/launchctl.args").read_text()
    assert not {"kickstart", "bootout", "bootstrap"} & set(arguments.split())
    assert not (tmp_path / "elsewhere").exists()
    if trouble in ("folder_link", "shared_folder"):
        assert not lock.exists()


def test_llama_restart_takes_the_model_lock_and_leaves_it_free(tmp_path):
    import fcntl
    root = tmp_path / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    lock = root / "operation"
    lock.touch()
    lock.chmod(0o644)                           # as earlier versions created it
    proc, log = _llama_restart(tmp_path, "exit 0\n")
    assert proc.returncode == 0 and "restarted ai.hermes.llamacpp" in log
    assert lock.stat().st_mode & 0o777 == 0o600
    with lock.open("ab") as free:
        fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("second", ["[{\"is_processing\":true}]", "{}"], ids=["busy", "unknown"])
def test_llama_restart_waits_on_when_a_request_slips_in(tmp_path, second):
    """Busy again right after the lock was taken: the rest of the 15 minutes is still used."""
    import fcntl
    root = tmp_path / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    curl = (f"echo x >> '{tmp_path}/probes'\n"
            f"if [ $(wc -l < '{tmp_path}/probes') -eq 2 ]; then printf '%s\\n' '{second}'\n"
            "else printf '[{\"is_processing\":false}]\\n'; fi\n")
    proc, log = _llama_restart(tmp_path, "exit 0\n", curl_body=curl, clock_step=10)
    assert proc.returncode == 0, proc.stderr
    assert "restarted ai.hermes.llamacpp" in log and "skipped" not in log
    assert len((tmp_path / "probes").read_text().splitlines()) == 4
    assert (tmp_path / "stub/launchctl.args").read_text().split().count("kickstart") == 1
    with (root / "operation").open("ab") as free:
        fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)


_MCS_LABEL_ONLY = 'case "$2" in */ai.hermes.llamacpp) exit 113;; esac\n'


def _reload_marker(tmp_path, mode=0o600):
    data = tmp_path / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    marker = data / ".llama-reload-pending"
    marker.write_bytes(b"")
    marker.chmod(mode)
    return marker


# launchd as the reload sees it: bootout unloads the job after one more
# `print` (teardown in progress), and bootstrap is refused until it is gone.
_LAUNCHD = """case "$1" in
  print)
    case "$2" in */ai.hermes.llamacpp) exit 113;; esac
    if [ -f "$0.tearing" ]; then rm -f "$0.tearing"; touch "$0.unloaded"; exit 0; fi
    [ -f "$0.unloaded" ] && exit 113
    exit 0;;
  bootout) touch "$0.tearing"; exit 0;;
  bootstrap)
    BOOTSTRAP_RESULT
    [ -f "$0.unloaded" ] || exit 37
    rm -f "$0.unloaded"; exit 0;;
esac
exit 0
"""
_SERVING = ("case \"$*\" in */v1/models) printf '{\"data\":[{\"id\":\"%s\"}]}\\n' "
            "\"${STUB_LIVE_MODEL:-synthetic-model}\";;\n"
            "*) printf '[{\"is_processing\":false}]\\n';; esac\n")


def _launchd(bootstrap_result=":"):
    return _LAUNCHD.replace("BOOTSTRAP_RESULT", bootstrap_result)


def _published_plist(tmp_path, alias="synthetic-model"):
    import plistlib
    agents = tmp_path / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    plist = agents / "ai.mcs.llamaserver.plist"
    plist.write_bytes(plistlib.dumps({
        "Label": "ai.mcs.llamaserver",
        "ProgramArguments": ["/synthetic/llama-server", "-m", "/synthetic/model.gguf",
                             "--alias", alias]}))
    return plist


def test_llama_restart_loads_a_pending_plist_instead_of_kickstarting(tmp_path):
    """install.sh left a changed plist unloaded while serving; the idle restart
    loads it (bootout/bootstrap) because kickstart keeps the old definition."""
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    proc, log = _llama_restart(tmp_path, _launchd(), curl_body=_SERVING)
    assert proc.returncode == 0, proc.stdout
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert "kickstart" not in arguments
    assert arguments.index("bootout") < arguments.index("bootstrap")
    # bootstrap waits for the old job to leave instead of burning its retries
    assert arguments.count("bootstrap") == 1
    assert arguments[arguments.index("bootstrap") + 2] == str(
        tmp_path / "Library/LaunchAgents/ai.mcs.llamaserver.plist")
    assert "reloaded ai.mcs.llamaserver" in log
    assert not marker.exists()


def test_llama_restart_asks_again_when_the_model_name_is_unanswered(tmp_path):
    """One failed /v1/models after the lock is not a changed model: the reload still happens this run."""
    (tmp_path / ".mcs-llm-switch").mkdir(mode=0o700)
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    models = tmp_path / "models"
    curl = (f"case \"$*\" in */v1/models) echo x >> '{models}'\n"
            f"[ $(wc -l < '{models}') -eq 2 ] && exit 28;; esac\n" + _SERVING)
    proc, log = _llama_restart(tmp_path, _launchd(), curl_body=curl, clock_step=10)
    assert proc.returncode == 0, proc.stdout
    assert "reloaded ai.mcs.llamaserver" in log and "skipped" not in log
    assert len(models.read_text().splitlines()) == 3
    assert not marker.exists()


def test_llama_restart_spares_a_request_that_starts_during_the_model_check(tmp_path):
    """The idle check is the last question before the server is unloaded."""
    (tmp_path / ".mcs-llm-switch").mkdir(mode=0o700)
    _reload_marker(tmp_path)
    _published_plist(tmp_path)
    models, busy = tmp_path / "models", tmp_path / "busy"
    curl = (f"case \"$*\" in */v1/models) echo x >> '{models}'\n"
            f"[ $(wc -l < '{models}') -eq 2 ] && touch '{busy}';;\n"
            f"*) if [ -f '{busy}' ]; then rm '{busy}'; echo x >> '{busy}.seen'\n"
            "printf '[{\"is_processing\":true}]\\n'; exit 0; fi;; esac\n" + _SERVING)
    proc, log = _llama_restart(tmp_path, _launchd(), curl_body=curl, clock_step=10)
    assert proc.returncode == 0, proc.stdout
    assert (tmp_path / "busy.seen").exists() and not busy.exists()      # noticed before the unload
    assert len(models.read_text().splitlines()) == 3                    # and waited for another turn
    assert "reloaded ai.mcs.llamaserver" in log and "skipped" not in log


def test_llama_restart_keeps_the_pending_marker_when_bootstrap_fails(tmp_path):
    """A failed bootstrap leaves the job unloaded; the next daily run loads it."""
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    proc, log = _llama_restart(tmp_path, _launchd("exit 5"), curl_body=_SERVING)
    assert proc.returncode == 5
    assert "bootstrap ai.mcs.llamaserver failed" in proc.stdout
    assert "FAILED rc=5" in log and "reloaded" not in log
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert arguments.count("bootstrap") == 3 and "kickstart" not in arguments
    assert marker.exists()

    proc, log = _llama_restart(tmp_path, _launchd(), curl_body=_SERVING)
    assert proc.returncode == 0, proc.stdout
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert arguments.count("bootstrap") == 1
    assert "bootout" not in arguments and "kickstart" not in arguments
    assert "reloaded ai.mcs.llamaserver" in log and "restart skipped" not in log
    assert not marker.exists()


# The old job leaves launchd only after a slow teardown: SLOW_PRINTS more `print`s after bootout.
_SLOW_LAUNCHD = """case "$1" in
  print)
    case "$2" in */ai.hermes.llamacpp) exit 113;; esac
    [ -f "$0.unloaded" ] && exit 113
    if [ -f "$0.tearing" ]; then
      n=$(($(cat "$0.tearing") + 1)); echo "$n" > "$0.tearing"
      if [ "$n" -gt "$SLOW_PRINTS" ]; then touch "$0.unloaded"; exit 113; fi
    fi
    exit 0;;
  bootout) echo 0 > "$0.tearing"; exit 0;;
  bootstrap) [ -f "$0.unloaded" ] || exit 37; rm -f "$0.unloaded" "$0.tearing"; exit 0;;
esac
exit 0
"""


def test_llama_restart_waits_out_a_slow_teardown_before_loading(tmp_path):
    """bootout cannot be withdrawn, so a teardown past a minute must still end in bootstrap."""
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    proc, log = _llama_restart(tmp_path, _SLOW_LAUNCHD, curl_body=_SERVING, clock_step=1,
                               extra_env={"SLOW_PRINTS": "120"})
    assert proc.returncode == 0, proc.stdout
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert arguments.count("bootstrap") == 1 and "kickstart" not in arguments
    assert "reloaded ai.mcs.llamaserver" in log
    assert not marker.exists()


def test_llama_restart_unfinished_bootout_reports_a_possibly_stopped_server(tmp_path):
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    proc, log = _llama_restart(tmp_path, _SLOW_LAUNCHD, curl_body=_SERVING,
                               extra_env={"SLOW_PRINTS": "1000"})
    assert proc.returncode == 1
    assert "may stay stopped until the next daily run" in proc.stdout
    assert "reload still pending" in log and "reloaded" not in log
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert "bootstrap" not in arguments and "kickstart" not in arguments
    assert marker.exists()


def test_llama_restart_never_loads_a_pending_plist_beside_hermes(tmp_path):
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    (tmp_path / "Library/LaunchAgents/ai.hermes.llamacpp.plist").write_text("<plist/>")
    proc, log = _llama_restart(tmp_path, "exit 113\n")
    assert proc.returncode == 0
    assert "restart skipped" in log
    assert "bootstrap" not in (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert marker.exists()


@pytest.mark.parametrize("live", ["synthetic-other-model", None])
def test_llama_restart_leaves_a_model_change_to_install_sh(tmp_path, live):
    """Only install.sh records the served model as local_llm.model, so a pending
    plist that serves another (or an unconfirmed) model is not loaded here."""
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    if live is None:
        proc, log = _llama_restart(tmp_path, _launchd())
    else:
        proc, log = _llama_restart(tmp_path, _launchd(), curl_body=_SERVING,
                                   extra_env={"STUB_LIVE_MODEL": live})
    assert proc.returncode == 0, proc.stdout
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert "kickstart" in arguments
    assert "bootout" not in arguments and "bootstrap" not in arguments
    assert "changes the served model" in log and "restarted ai.mcs.llamaserver" in log
    assert marker.exists()


def test_llama_restart_never_loads_an_unconfirmed_pending_plist_while_unloaded(tmp_path):
    """install.sh's own (empty) marker may stand for a model change: with no server
    running, nothing confirmed its model, so the job leaves the load to install.sh."""
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path, alias="synthetic-other-model")
    proc, log = _llama_restart(tmp_path, "exit 113\n")
    assert proc.returncode == 0, proc.stdout
    assert "bootstrap" not in (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert "never confirmed" in log
    assert marker.exists()


def test_llama_restart_does_not_finish_a_reload_whose_plist_changed_model(tmp_path):
    """The job's own unfinished reload names the model it confirmed; a plist that
    install.sh rewrote to another model since is not loaded by the job."""
    marker = _reload_marker(tmp_path)
    marker.write_text("synthetic-model")
    _published_plist(tmp_path, alias="synthetic-other-model")
    proc, log = _llama_restart(tmp_path, "exit 113\n")
    assert proc.returncode == 1
    assert "changed its model" in proc.stdout
    assert "bootstrap" not in (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert marker.exists()


def test_llama_restart_rechecks_the_model_after_waiting_for_the_unload(tmp_path):
    """install.sh may rewrite the plist while the job waits for bootout: the
    bootstrap right after the wait checks the published model again."""
    import plistlib
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    (tmp_path / "other.plist").write_bytes(plistlib.dumps({
        "Label": "ai.mcs.llamaserver",
        "ProgramArguments": ["/synthetic/llama-server", "--alias", "synthetic-other-model"]}))
    launchd = _launchd().replace(
        'bootout) touch "$0.tearing"; exit 0;;',
        'bootout) touch "$0.tearing"; cp "$HOME/other.plist" '
        '"$HOME/Library/LaunchAgents/ai.mcs.llamaserver.plist"; exit 0;;')
    proc, log = _llama_restart(tmp_path, launchd, curl_body=_SERVING)
    assert proc.returncode == 1
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert "bootout" in arguments
    assert "bootstrap" not in arguments and "kickstart" not in arguments
    assert "no longer serves the confirmed model" in log and "reloaded" not in log
    assert marker.read_text() == "synthetic-model"


def test_llama_restart_keeps_the_running_server_when_the_plist_changes_model_during_the_wait(tmp_path):
    """install.sh may publish another model while the job waits for idle slots: the
    job checks again right before bootout and restarts the loaded definition instead."""
    import plistlib
    marker = _reload_marker(tmp_path)
    _published_plist(tmp_path)
    (tmp_path / "other.plist").write_bytes(plistlib.dumps({
        "Label": "ai.mcs.llamaserver",
        "ProgramArguments": ["/synthetic/llama-server", "--alias", "synthetic-other-model"]}))
    curl = _SERVING.replace(
        "*) printf",
        '*) cp "$HOME/other.plist" "$HOME/Library/LaunchAgents/ai.mcs.llamaserver.plist"; printf')
    proc, log = _llama_restart(tmp_path, _launchd(), curl_body=curl)
    assert proc.returncode == 0, proc.stdout
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert "bootout" not in arguments and "bootstrap" not in arguments
    assert "kickstart" in arguments
    assert "changed its model during the idle wait" in log
    assert marker.exists()


@pytest.mark.parametrize("untrusted", ["group_writable", "symlink"])
def test_llama_restart_ignores_an_untrusted_reload_marker(tmp_path, untrusted):
    if untrusted == "group_writable":
        marker = _reload_marker(tmp_path, 0o620)
    else:
        target = tmp_path / "elsewhere"
        target.write_bytes(b"")
        target.chmod(0o600)
        (tmp_path / "data").mkdir(mode=0o700)
        marker = tmp_path / "data/.llama-reload-pending"
        marker.symlink_to(target)
    proc, log = _llama_restart(tmp_path, _MCS_LABEL_ONLY + "exit 0\n")
    assert proc.returncode == 0
    arguments = (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert "kickstart" in arguments and "bootstrap" not in arguments
    assert marker.is_symlink() or marker.exists()


def test_llama_restart_marker_never_reloads_the_hermes_label(tmp_path):
    marker = _reload_marker(tmp_path)
    proc, log = _llama_restart(tmp_path, "exit 0\n")
    assert proc.returncode == 0
    assert "restarted ai.hermes.llamacpp" in log
    assert "bootstrap" not in (tmp_path / "stub/launchctl.args").read_text().splitlines()
    assert marker.exists()


def test_llama_restart_waits_for_probe_exit_after_stdout_closes(tmp_path):
    proc, log = _llama_restart(
        tmp_path, "exit 0\n",
        curl_body="printf '[{\"is_processing\":false}]\\n'\nexec 1>&-\nsleep 0.1\n")
    assert proc.returncode == 0
    assert "restarted ai.hermes.llamacpp" in log
    assert (tmp_path / "stub/launchctl.args").read_text().splitlines().count("kickstart") == 1


def test_llama_slot_probe_bypasses_inherited_proxy(tmp_path):
    """The loopback probe has no proxy, redirect, or unbounded request."""
    proc, log = _llama_restart(
        tmp_path, "exit 0\n",
        extra_env={"http_proxy": "http://synthetic-proxy.invalid:8080",
                   "ALL_PROXY": "http://synthetic-proxy.invalid:8080"})
    assert proc.returncode == 0 and "idle" in log
    arguments = (tmp_path / "stub/curl.args").read_text().splitlines()
    assert arguments[0] == "--disable"
    assert arguments[arguments.index("--noproxy") + 1] == "*"
    assert arguments[arguments.index("--max-redirs") + 1] == "0"
    assert arguments[arguments.index("--max-time") + 1] == "5"
    assert "--fail" in arguments
    assert "-L" not in arguments and "--location" not in arguments
    assert arguments[-1] == "http://127.0.0.1:8080/slots"


def test_llama_restart_waits_until_busy_becomes_idle(tmp_path):
    curl = (
        'if [ -f "$0.count" ]; then\n'
        "  printf '[{\"is_processing\":false},{\"is_processing\":false}]\\n'\n"
        'else\n'
        '  touch "$0.count"\n'
        "  printf '[{\"is_processing\":true},{\"is_processing\":false}]\\n'\n"
        'fi\n'
    )
    proc, log = _llama_restart(tmp_path, "exit 0\n", curl_body=curl, clock_step=0)
    assert proc.returncode == 0 and "restarted" in log
    probes = (tmp_path / "stub/curl.args").read_text().splitlines()
    assert probes.count("http://127.0.0.1:8080/slots") == 2
    assert (tmp_path / "stub/launchctl.args").read_text().splitlines().count("kickstart") == 1


@pytest.mark.parametrize("payload", [
    '[{"is_processing":true}]',
    '', 'not-json', 'null', '{}', '[]', '[false]', '[{}]',
    '[{"processing":false}]',
    '[{"is_processing":true,"is_processing":false}]',
    '[{"is_processing":false,"is_processing":true}]',
    '[{"is_processing":false,"id":0,"id":1}]',
    '[{"is_processing":false},{}]',
    *[json.dumps([{"is_processing": value}]) for value in (None, 0, 1, "false", [], {})],
])
def test_llama_restart_skips_busy_or_unknown_at_deadline(tmp_path, payload):
    # The payload file and command are wholly synthetic; no real curl executes.
    (tmp_path / "slots.json").write_text(payload)
    proc, log = _llama_restart(
        tmp_path, "exit 0\n", curl_body='cat "$HOME/slots.json"\n')
    assert proc.returncode == 0 and "after 15m — restart skipped" in log
    assert "kickstart" not in (tmp_path / "stub/launchctl.args").read_text()


@pytest.mark.parametrize("curl_body", [
    "exit 7\n",
    "printf '[{\"is_processing\":false}]'; exit 22\n",
])
def test_llama_restart_skips_failed_probe(tmp_path, curl_body):
    proc, log = _llama_restart(tmp_path, "exit 0\n", curl_body=curl_body)
    assert proc.returncode == 0 and "restart skipped" in log
    assert "kickstart" not in (tmp_path / "stub/launchctl.args").read_text()


def test_llama_restart_does_not_use_wall_clock_or_restart_after_deadline(tmp_path):
    proc, log = _llama_restart(
        tmp_path, "exit 0\n", monotonic_values=[0, 0, 0, 0, 0, 0, 900])
    assert proc.returncode == 0 and "restart skipped" in log
    assert "kickstart" not in (tmp_path / "stub/launchctl.args").read_text()


def test_llama_restart_skips_probe_timeout(tmp_path):
    proc, log = _llama_restart(tmp_path, "exit 0\n", probe_timeout=True)
    assert proc.returncode == 0 and "restart skipped" in log
    assert "kickstart" not in (tmp_path / "stub/launchctl.args").read_text()


def test_llama_restart_rejects_oversized_valid_idle_json(tmp_path):
    (tmp_path / "slots.json").write_text('[{"is_processing":false}]' + " " * 65536)
    proc, log = _llama_restart(
        tmp_path, "exit 0\n", curl_body='cat "$HOME/slots.json"\n')
    assert proc.returncode == 0 and "restart skipped" in log
    assert "kickstart" not in (tmp_path / "stub/launchctl.args").read_text()


@pytest.mark.parametrize("failure", ["start", "append"])
def test_llama_restart_log_failure_has_no_private_traceback(tmp_path, failure):
    proc, log = _llama_restart(
        tmp_path, "exit 0\n", log_failure=failure)
    assert proc.returncode == 1
    assert proc.stdout == "llamacpp restart: failed (OSError)\n"
    assert proc.stderr == ""
    assert "synthetic-private-detail" not in proc.stdout + proc.stderr + log
    assert "/private/injected-path" not in proc.stdout + proc.stderr + log
    trace = tmp_path / "stub/launchctl.args"
    assert not trace.exists() or "kickstart" not in trace.read_text()


def test_llama_restart_log_path_survives_the_rendered_quoting():
    """The installer substitutes __DATA__ already shell-quoted (service_contract.render_script);
    a second pair of quotes around it would keep the quote characters in the log path."""
    import shlex

    import service_contract

    data = "/synthetic/da ta 'x"
    path = Path(__file__).resolve().parents[2] / "deployment/scripts/llamacpp_restart_if_idle.sh"
    rendered = service_contract.render_script(path.read_text(), {"DATA": data, "PYTHON": "/synthetic/python", "RUN_LOG_HELPER": "/synthetic/helper.py"})
    exec_line = next(line for line in rendered.splitlines() if line.startswith("exec "))
    assert shlex.split(exec_line.split(" <<", 1)[0]) == [
        "exec", "/synthetic/python", "-", data, "/synthetic/helper.py"]


def test_independent_ocr_schedule_is_not_gated_by_collection_success():
    import scheduled_jobs

    assert ('MCS attachment OCR', '* * * * *', 'mcs_ocr.sh') in scheduled_jobs.CRON_JOBS
    for name in ('mcs_check.sh', 'mcs_deep.sh'):
        assert 'mcs_ocr.py' not in (SCRIPTS / name).read_text()
    assert 'mcs/ops/mcs_ocr.py --run' in (SCRIPTS / 'mcs_ocr.sh').read_text()


def test_independent_ocr_wrapper_uses_the_shared_logged_entry(tmp_path):
    import subprocess
    import sys
    import service_contract

    record = tmp_path / 'argv.json'
    python = tmp_path / 'synthetic python'
    python.write_text(f'#!{sys.executable}\nimport json,sys\n'
                      f'from pathlib import Path\nPath({str(record)!r}).write_text(json.dumps(sys.argv[1:]))\n')
    python.chmod(0o700)
    target = tmp_path / 'ocr.sh'
    target.write_text(service_contract.render_script((SCRIPTS / 'mcs_ocr.sh').read_text(), {
        'PYTHON': str(python), 'DATA': str(tmp_path / 'private data'),
        'REPO': str(tmp_path / 'synthetic repo'), 'RUN_LOG_HELPER': str(tmp_path / 'helper.py')}))
    result = subprocess.run(['/bin/bash', str(target)], capture_output=True, text=True,
                            env={'HOME': str(tmp_path)}, timeout=5)
    assert result.returncode == 0 and not result.stdout and not result.stderr
    argv = json.loads(record.read_text())
    assert argv == ['-I', str(tmp_path / 'helper.py'), 'exec', '--data-dir', str(tmp_path / 'private data'),
                    '--', str(python), str(tmp_path / 'synthetic repo/mcs/ops/mcs_ocr.py'), '--run']
