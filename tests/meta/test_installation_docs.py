"""Installation guides match the generated service and the runtime commands."""
import json
import os
import plistlib
import re

from install_sh_testkit import ROOT, _calls, _run, _world


def test_standalone_documented_service_preserves_literal_paths(tmp_path):
    from mcs_standalone.service import render
    import run_log_install
    root = tmp_path / "home & space"
    _, body = render(root, platform="darwin")
    spec = plistlib.loads(body.encode())
    argv = spec["ProgramArguments"]
    assert argv[:2] == [str(root / "venv/bin/python3"), "-I"]
    assert argv[2] == run_log_install.helper_path(root, checkout=ROOT)
    assert argv[3:7] == ["exec", "--data-dir", str(root / "data"), "--"]
    assert argv[7:] == [str(root / "venv/bin/python3"), "-m",
                        "mcs_standalone", "run", "--root", str(root)]
    assert spec["StandardOutPath"] == spec["StandardErrorPath"] == os.devnull
    guide = (ROOT / "docs/guides/INSTALLATION.md").read_text()
    assert "./install.sh --mode standalone" in guide
    assert '"$PY" mcs/ops/mcs_setup.py check' in guide


def test_lineworks_guide_path_b_uses_standalone_venv_python():
    guide = (ROOT / "docs/guides/LINEWORKS.md").read_text()
    assert 'PY="$HOME/.mcs/venv/bin/python3"' in guide
    assert "`PY=python3.14`" not in guide
    assert 'B-1〜B-2' in guide and 'B-1〜B-4' not in guide
    uses = list(re.finditer(r"\$PY", guide))
    assert uses
    assert all(guide[match.start() - 1] == '"' and guide[match.end()] == '"' for match in uses)


def test_hermes_install_routes_lineworks_without_plugin_or_gateway(tmp_path):
    """LINE WORKS uses its own adapter: --no-plugin must not claim every
    interactive transport needs the plugin, and the final guidance names
    the lineworks_adapter steps (no secret values are printed)."""
    home, hermes_home, stub_root, env = _world(tmp_path, configured=True)
    (home / ".mcs/config.json").write_text(json.dumps({
        "runtime_mode": "hermes", "notify": {"interactive": "lineworks"},
        "notify_target": "lineworks:synthetic-room",
    }))
    plan = _run(env, None, "--mode", "hermes", "--dry-run", "--no-plugin", "--no-llm")
    assert "省略（--no-plugin。LINE WORKS では不要）" in plan.stdout
    r = _run(env, hermes_home, "--no-llm", "--no-plugin", "--no-recovery")
    assert r.returncode == 0, r.stderr
    assert "LINE WORKS では不要" in r.stdout
    assert "操作カードにはこのプラグインが必要" not in r.stdout
    for sub in ("init", "check", "service"):
        assert f"cd '{ROOT}' && " in r.stdout.split(f"-m lineworks_adapter {sub}")[0].splitlines()[-1]
    assert r.stdout.index("lineworks_adapter init") < r.stdout.index("lineworks_adapter check")
    assert r.stdout.index("lineworks_adapter check") < r.stdout.index("lineworks_adapter service")
    assert r.stdout.index("lineworks_adapter service") < r.stdout.index("setup postinstall")
    assert "synthetic-room" not in r.stdout + r.stderr
    assert not any("-m lineworks_adapter" in call for call in _calls(stub_root))
    assert "docs/guides/LINEWORKS.md" in r.stdout
