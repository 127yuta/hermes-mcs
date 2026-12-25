"""scripts/development/macos_ram_disk.sh degrades to a warning everywhere and
only ever wires a RAM-backed scratch volume on a GitHub-hosted macOS runner."""
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/development/macos_ram_disk.sh"


def _run(env, extra=()):
    merged = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}
    return subprocess.run(["bash", str(SCRIPT), *extra], env=merged,
                          capture_output=True, text=True, timeout=60)


def test_noop_outside_github_actions(tmp_path):
    result = _run({})
    assert result.returncode == 0, result.stderr
    assert "leaving MCS_TEST_TMPDIR unset" in result.stdout
    assert "::warning::" not in result.stdout


@pytest.mark.parametrize("env", [
    {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Linux", "RUNNER_ENVIRONMENT": "github-hosted"},
    {"GITHUB_ACTIONS": "true", "RUNNER_OS": "macOS", "RUNNER_ENVIRONMENT": "self-hosted"},
])
def test_noop_away_from_github_hosted_macos(env):
    result = _run(env)
    assert result.returncode == 0, result.stderr
    assert "leaving MCS_TEST_TMPDIR unset" in result.stdout


def test_unwritable_github_env_degrades_without_touching_disks(tmp_path):
    # GITHUB_ENV is checked before any disk command, so no volume is created anywhere.
    result = _run({"GITHUB_ACTIONS": "true", "RUNNER_OS": "macOS",
                   "RUNNER_ENVIRONMENT": "github-hosted"})
    assert result.returncode == 0, result.stderr
    assert "::warning::" in result.stdout
    assert "GITHUB_ENV" in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="hdiutil exists on macOS only")
def test_small_volume_is_wired_and_usable(tmp_path):
    github_env = tmp_path / "github-env"
    github_env.touch()
    result = _run({"GITHUB_ACTIONS": "true", "RUNNER_OS": "macOS",
                   "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_ENV": str(github_env),
                   "MCS_RAM_DISK_SECTORS": "1048576"})   # 512 MiB: the creation path, not the CI size
    assert result.returncode == 0, result.stderr
    match = re.search(r"MCS_TEST_TMPDIR=(/Volumes/mcs-tests-\d+) on (/dev/disk\d+)", result.stdout)
    assert match, result.stdout + result.stderr
    mount, disk = match.groups()
    try:
        assert f"MCS_TEST_TMPDIR={mount}" in github_env.read_text()
        probe = Path(mount) / "probe"
        probe.write_text("synthetic")
        assert probe.read_text() == "synthetic"
    finally:
        # a mounted volume refuses hdiutil detach, so unmount first
        subprocess.run(["diskutil", "unmount", mount], capture_output=True)
        subprocess.run(["hdiutil", "detach", disk, "-quiet"], capture_output=True)
    assert "::warning::" not in result.stdout
