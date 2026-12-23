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


@pytest.mark.parametrize("trouble", ["held", "restore.json", "link", "folder_link", "shared_folder"])
def test_an_install_during_a_model_operation_changes_nothing(installed_world, trouble):
    """A comparison or switch owns the AI server; without --no-llm the install would stop it."""
    home, hermes_home, stub_root, env = installed_world
    root = home / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    lock = root / "operation"
    if trouble == "link":
        lock.symlink_to(home / "elsewhere")
    elif trouble == "folder_link":
        root.rename(home / "other")
        root.symlink_to(home / "other")
    elif trouble == "shared_folder":
        root.chmod(0o770)
    elif trouble != "held":
        (root / trouble).write_text("{}")
    config = home / ".mcs/config.json"
    agents = home / "Library/LaunchAgents"

    def state():
        return config.read_bytes(), {p.name: p.read_bytes() for p in agents.iterdir()}
    before, done = state(), len(_calls(stub_root))
    with open(os.devnull if trouble in ("link", "folder_link", "shared_folder") else lock, "ab") as holder:
        if trouble == "held":
            fcntl.flock(holder, fcntl.LOCK_EX)
        refused = _run(env, hermes_home)
        assert refused.returncode != 0 and "ローカルAI" in refused.stderr, refused.stdout + refused.stderr
        assert state() == before and not (home / "elsewhere").exists()
        if trouble in ("folder_link", "shared_folder"):
            assert not lock.exists()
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


def _interrupted_comparison(home, *records):
    root = home / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    for name in records:
        (root / name).write_text('{"label": "ai.mcs.llamaserver"}')
    return root


def _files(home):
    """Every file under the synthetic home except the model lock, which each run takes."""
    return {str(path.relative_to(home)): path.read_bytes() for path in home.rglob("*")
            if path.is_file() and path.name != "operation"}


@pytest.mark.parametrize("damage", ["both", "plist", "model"])
def test_repair_llm_restores_only_qwens_files(installed_world, damage):
    """Another model answers on the port meanwhile, so the repair may neither trust nor touch the server."""
    home, hermes_home, stub_root, env = installed_world
    root = _interrupted_comparison(home, "restore.json", "pending")
    plist = home / "Library/LaunchAgents/ai.mcs.llamaserver.plist"
    weights = next((hermes_home / "models").glob("*.gguf"))
    before = _files(home)
    if damage == "both":
        plist.unlink()
        (stub_root / "state/loaded/ai.mcs.llamaserver").unlink()        # port in use, no job of ours
    elif damage == "plist":
        plist.write_text(plist.read_text().replace("49152", "1"))       # still loaded and serving
    if damage != "plist":
        weights.unlink()
    done = len(_calls(stub_root))
    repaired = _run(env, hermes_home, "--repair-llm")
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    assert _files(home) == before           # options, stage journal, reload marker and record included
    assert "recover --use-qwen --confirm-human --reason" in repaired.stdout
    assert (root / "operation").stat().st_mode & 0o777 == 0o600
    calls = _calls(stub_root)[done:]
    assert not [call for call in calls if call.startswith(("brew install", "uv ", "git "))
                or call.startswith("launchctl ") and not call.startswith("launchctl print ")
                or "mcs_setup.py" in call]


@pytest.mark.parametrize("missing", [True, False], ids=["only_in_previous_mode", "already_shared"])
def test_repair_llm_keeps_the_previous_modes_model_path(installed_world, missing):
    home, hermes_home, stub, env = installed_world
    _interrupted_comparison(home, "restore.json")
    weights = next((hermes_home / "models").glob("*.gguf"))
    previous = home / ".mcs/models" / weights.name
    previous.parent.mkdir(exist_ok=True)
    os.link(weights, previous)
    before = _files(home)
    if missing:
        weights.unlink()
    done = len(_calls(stub))
    result = _run(env, hermes_home, "--repair-llm")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _files(home) == before
    assert previous.samefile(weights)
    assert not [line for line in _calls(stub)[done:] if "huggingface.co" in line]


@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_repair_llm_requires_a_regular_recovery_record(installed_world, kind):
    home, hermes_home, _stub, env = installed_world
    root = _interrupted_comparison(home)
    record = root / "restore.json"
    if kind == "directory":
        record.mkdir()
    else:
        (root / "other").write_text("{}")
        record.symlink_to(root / "other")
    (home / "Library/LaunchAgents/ai.mcs.llamaserver.plist").unlink()
    before = _files(home)
    result = _run(env, hermes_home, "--repair-llm")
    assert result.returncode == 1 and "通常のファイル" in result.stderr
    assert _files(home) == before


@pytest.mark.parametrize("case", ["no folder", "no record", "switch only", "busy", "update", "with option", "hermes"])
def test_repair_llm_is_refused_without_changes(installed_world, case):
    home, hermes_home, stub_root, env = installed_world
    root = home / ".mcs-llm-switch"
    if case != "no folder":
        _interrupted_comparison(home, *{"no record": (), "switch only": ("pending",)}.get(case, ("restore.json",)))
        (root / "operation").touch(mode=0o600)
    if case == "hermes":
        (root / "restore.json").write_text('{"label": "ai.hermes.llamacpp"}')
    (home / "Library/LaunchAgents/ai.mcs.llamaserver.plist").unlink()
    before, done = _files(home), len(_calls(stub_root))
    if case == "update":
        refused = _run_reinstall(env, hermes_home, "--repair-llm")
    elif case == "busy":
        with (root / "operation").open("ab") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            refused = _run(env, hermes_home, "--repair-llm")
    else:
        refused = _run(env, hermes_home, "--repair-llm", *(["--no-services"] if case == "with option" else []))
    assert refused.returncode == (2 if case == "with option" else 1), refused.stdout + refused.stderr
    assert {"busy": "進行中", "update": "更新からは使えません", "with option": "同時に指定できません",
            "hermes": "Hermes 管理の AI"}.get(case, "記録がないため") in refused.stderr
    assert _files(home) == before
    assert not [call for call in _calls(stub_root)[done:] if call.startswith("launchctl boot")]


def test_repair_llm_keeps_a_model_it_cannot_verify(installed_world):
    home, hermes_home, _stub_root, env = installed_world
    _interrupted_comparison(home, "restore.json")
    weights = next((hermes_home / "models").glob("*.gguf"))
    weights.write_bytes(b"synthetic other bytes")
    before = _files(home)
    refused = _run(env, hermes_home, "--repair-llm")
    assert refused.returncode == 1 and "--repair-llm を再実行" in refused.stderr, refused.stdout + refused.stderr
    assert _files(home) == before
