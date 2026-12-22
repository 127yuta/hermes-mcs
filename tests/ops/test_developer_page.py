"""The update page keeps watching through a restart and stops when its session ends. Synthetic answers only."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_the_update_page_survives_a_restart_and_an_ended_session():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is optional; the page check requires it")
    run = subprocess.run([node, str(Path(__file__).with_name("developer_page_checks.cjs"))],
                         cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr[-20000:] or run.stdout[-2000:]
