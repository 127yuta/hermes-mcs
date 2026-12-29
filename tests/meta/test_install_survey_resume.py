"""Keep the original survey options when a leftover Hermes AI registration requires a rerun."""
import shlex

import pytest

from install_sh_testkit import ROOT, _run, _world


@pytest.mark.parametrize("loaded", [True, False])
@pytest.mark.parametrize("deferred", [True, False])
def test_hermes_ai_rerun_preserves_survey_setup_and_exclusions(tmp_path, loaded, deferred):
    home, _, stub, env = _world(tmp_path)
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "ai.hermes.llamacpp.plist").write_text("<plist/>")
    if loaded:
        active = stub / "state" / "loaded"
        active.mkdir(exist_ok=True)
        (active / "ai.hermes.llamacpp").touch()

    flags = ["--mode", "standalone", "--without-tailscale", "--without-yomitoku", "--no-services", "--no-recovery"]
    if deferred:
        flags.append("--defer-setup")
    result = _run(env, None, *flags)
    assert result.returncode == 0, result.stdout + result.stderr
    steps = result.stdout.split("次にすること（上から順に）", 1)[1]
    assert ("launchctl bootout" in steps) is loaded
    commands = [shlex.split(line) for line in steps.splitlines() if line.strip().startswith(("rm ", "sh "))]
    expected = [["rm", str(agents / "ai.hermes.llamacpp.plist")]]
    if deferred:
        assert steps.index("同じ引数で再実行") < steps.index("setup init --sections")
        assert "--defer-setup" in steps and "除外オプション" in steps
        assert "install.sh を再実行" not in steps
    else:
        assert "install.sh を再実行" in steps and "--defer-setup" not in steps
        expected.append(["sh", str(ROOT / "scripts" / "mcs"), "install"])
    assert commands == expected
