"""Installer publication failures and read-only plans, using synthetic commands."""
import fcntl
import os

import pytest

from test_install_sh import ROOT, STOPPED, _bootstraps, _calls, _run, _run_reinstall, _world
from install_sh_testkit import _installed_world_snapshot as _installed_world_snapshot, installed_world as installed_world


@pytest.mark.parametrize("target", ["llama", "llama_cleanup", "repo", "watchdog"])
def test_failed_atomic_publish_stops_and_rerun_converges(installed_world, target):
    home, hermes_home, stub_root, env = installed_world
    agents = home / "Library" / "LaunchAgents"
    paths = {"llama": agents / "ai.mcs.llamaserver.plist",
             "llama_cleanup": agents / "ai.mcs.llamaserver.plist",
             "repo": home / ".mcs-recovery" / "repo_path",
             "watchdog": agents / "org.mcs.recovery.plist"}
    dst = paths[target]
    old = dst.read_text()
    if target != "llama_cleanup":
        dst.write_text(old + "\n")
    prior = dst.read_bytes()
    launches = len(_bootstraps(stub_root, "llamaserver")) + len(
        _bootstraps(stub_root, "org.mcs.recovery"))
    command = "rm" if target == "llama_cleanup" else "mv"
    stub = stub_root / "bin" / command
    stub.write_text('''#!/bin/sh
last=""
for arg in "$@"; do last="$arg"; done
if [ -n "${STUB_FAIL_PUBLISH:-}" ] && [ "$last" = "$STUB_FAIL_PUBLISH" ]; then
    echo "synthetic rename failure" >&2
    exit 73
fi
exec /bin/COMMAND "$@"
'''.replace("COMMAND", command))
    stub.chmod(0o755)
    failed_path = str(dst) + (".tmp" if target == "llama_cleanup" else "")
    failed = _run({**env, "STUB_FAIL_PUBLISH": failed_path}, hermes_home)
    assert failed.returncode != 0, failed.stdout + failed.stderr
    assert STOPPED in failed.stderr and "ソフトの準備が完了しました" not in failed.stdout
    assert dst.read_bytes() == prior
    assert len(_bootstraps(stub_root, "llamaserver")) + len(
        _bootstraps(stub_root, "org.mcs.recovery")) == launches
    if target.startswith("llama"):
        assert "=== 【5/6】" not in failed.stdout
    repaired = _run(env, hermes_home)
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    assert dst.read_text() == old
    assert (home / ".mcs-recovery" / "repo_path").read_text() == str(ROOT) + "\n"


@pytest.mark.parametrize("mode", ["--preflight", "--dry-run"])
def test_explicit_recovery_selection_checked_when_recovery_skipped(tmp_path, mode):
    home, hermes_home, _, env = _world(tmp_path)
    result = _run(env, hermes_home, mode, "--no-recovery",
                  "--recovery-python", "relative-python")
    assert result.returncode != 0, result.stdout + result.stderr
    assert "復旧サービスのテンプレートに問題があります: Python の安全条件を満たさないか、確認できません" in result.stdout
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("trouble", ["held", "restore.json", "link"])
def test_an_install_during_a_model_operation_changes_nothing(installed_world, trouble):
    """A comparison or switch owns the AI server; without --no-llm the install would stop it."""
    home, hermes_home, stub_root, env = installed_world
    root = home / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    lock = root / "operation"
    if trouble == "link":
        lock.symlink_to(home / "elsewhere")
    elif trouble != "held":
        (root / trouble).write_text("{}")
    config = home / ".mcs/config.json"
    agents = home / "Library/LaunchAgents"

    def state():
        return config.read_bytes(), {p.name: p.read_bytes() for p in agents.iterdir()}
    before, done = state(), len(_calls(stub_root))
    with open(os.devnull if trouble == "link" else lock, "ab") as holder:
        if trouble == "held":
            fcntl.flock(holder, fcntl.LOCK_EX)
        refused = _run(env, hermes_home)
        assert refused.returncode != 0 and "ローカルAI" in refused.stderr, refused.stdout + refused.stderr
        assert state() == before and not (home / "elsewhere").exists()
        assert not [call for call in _calls(stub_root)[done:]
                    if call.startswith(("brew ", "uv ", "git clone", "launchctl boot", "launchctl kick"))]
        apart = _run_reinstall(env, hermes_home, "--no-llm", "--no-plugin", "--no-services")
    assert apart.returncode == 0, apart.stdout + apart.stderr      # never reaches the AI server


def test_an_install_repairs_qwen_after_an_interrupted_switch(installed_world):
    """Returning to Qwen needs its launch definition; without one, install.sh is the way to get it back."""
    home, hermes_home, stub_root, env = installed_world
    root = home / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    (root / "pending").touch()
    plist = home / "Library/LaunchAgents/ai.mcs.llamaserver.plist"
    plist.unlink()
    (stub_root / "state/loaded/ai.mcs.llamaserver").unlink()
    (stub_root / "state/llm-serving").unlink()
    started = len(_bootstraps(stub_root, "ai.mcs.llamaserver"))
    done = _run(env, hermes_home)
    assert done.returncode == 0, done.stdout + done.stderr
    assert plist.is_file() and len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == started + 1
    assert "llm_switch.py' qwen" in done.stderr or "llm_switch.py qwen" in done.stderr
    assert (root / "pending").exists()              # only llm_switch.py confirms Qwen and removes it


@pytest.mark.parametrize("handed", [False, True], ids=["own", "handed"])
def test_an_install_holds_the_model_lock(installed_world, handed):
    """Its own lock is made private; the updater's is used as it is, for a second open would lose to it."""
    home, hermes_home, _stub_root, env = installed_world
    root = home / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    lock = root / "operation"
    lock.touch()
    lock.chmod(0o600 if handed else 0o644)
    if not handed:
        done = _run(env, hermes_home)
    else:
        with lock.open("ab") as held, open(home / ".mcs/data/update.lock", "ab") as update:
            for stream in (held, update):
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fds = (update.fileno(), held.fileno())
            done = _run({**env, "MCS_UPDATE_REINSTALL": "1", "MCS_UPDATE_LOCK_FD": str(fds[0]),
                         "MCS_LLM_OPERATION_FD": str(fds[1])}, hermes_home, "--no-services", pass_fds=fds)
    assert done.returncode == 0, done.stdout + done.stderr
    assert lock.stat().st_mode & 0o777 == 0o600
