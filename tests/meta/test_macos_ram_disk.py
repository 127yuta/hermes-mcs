"""Exercise macOS CI scratch-volume setup without exposing any real disk tools."""
from pathlib import Path
import re
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/development/macos_ram_disk.sh"
HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "macOS", "RUNNER_ENVIRONMENT": "github-hosted"}


def _run(**env):
    # No inherited PATH, even on a developer's Mac. The probe gets an isolated
    # directory and uses the same Python that runs the test suite.
    return subprocess.run(["/bin/bash", str(SCRIPT)], env={"PATH": "/nonexistent", **env},
                          capture_output=True, text=True, timeout=15, check=True)


@pytest.mark.parametrize("env", [
    {},
    {**HOSTED, "RUNNER_OS": "Linux"},
    {**HOSTED, "RUNNER_ENVIRONMENT": "self-hosted"},
])
def test_noop_outside_github_hosted_macos(env):
    result = _run(**env)
    assert "leaving MCS_TEST_TMPDIR unset" in result.stdout
    assert "::warning::" not in result.stdout


def test_missing_github_env_degrades_without_touching_disks():
    result = _run(**HOSTED)
    assert "::warning::" in result.stdout
    assert "GITHUB_ENV" in result.stdout


def _setup(tmp_path, failure=""):
    calls = tmp_path / "calls"
    github_env = tmp_path / "github-env"
    github_env.touch()
    mount = tmp_path / "volume"
    tools = tmp_path / "bin"
    tools.mkdir()

    def stub(name, body):
        path = tools / name
        path.write_text(f'#!/bin/sh\nset -eu\necho "{name} $*" >> "$CALLS"\n' + body)
        path.chmod(0o700)

    stub("hdiutil", """
        if [ "$1" = attach ]; then
            if [ "$FAIL" = device ]; then echo /dev/disk7s1; exit 0; fi
            printf '/dev/disk12345   \\t\\n'
            if [ "$FAIL" = attach ]; then exit 1; fi
        fi
    """)
    stub("diskutil", """
        if [ "$1" = eraseDisk ] && [ "$FAIL" = format ]; then exit 1; fi
    """)
    # Run the actual write, execute and mtime probe. An absent directory
    # models a volume that did not mount after formatting.
    stub("python3", 'exec "$PYTHON" -I - "$VOLUME"\n')
    if failure != "probe":
        mount.mkdir()
    # A directory satisfies -w but cannot be opened for appending.
    target = tmp_path if failure == "write" else github_env
    result = _run(**HOSTED, PATH=str(tools), CALLS=str(calls), FAIL=failure, VOLUME=str(mount),
                  PYTHON=sys.executable, GITHUB_ENV=str(target))
    return result.stdout, github_env.read_text(), calls.read_text().splitlines()


def test_success_exports_only_the_probed_volume(tmp_path):
    output, exported, calls = _setup(tmp_path)
    assert "::warning::" not in output
    match = re.fullmatch(r"MCS_TEST_TMPDIR=(/Volumes/(mcs-tests-\d+))\n", exported)
    assert match, output
    assert calls == ["hdiutil attach -nomount ram://16777216",
                     f"diskutil eraseDisk APFS {match[2]} GPT /dev/disk12345",
                     f"python3 -I - {match[1]}"]


@pytest.mark.parametrize("failure", ["attach", "device", "format", "probe", "write"])
def test_setup_failures_keep_plain_disk_and_release_attached_device(tmp_path, failure):
    output, exported, calls = _setup(tmp_path, failure)
    assert "::warning::" in output
    assert "MCS_TEST_TMPDIR=" not in output
    assert not exported
    if failure in ("attach", "device"):
        assert calls == ["hdiutil attach -nomount ram://16777216"]
    else:
        assert calls[-2:] == ["diskutil unmountDisk /dev/disk12345", "hdiutil detach /dev/disk12345 -quiet"]
        assert any(call.startswith("python3 ") for call in calls) == (failure != "format")
        if failure == "write":
            assert "GITHUB_ENV" in output
