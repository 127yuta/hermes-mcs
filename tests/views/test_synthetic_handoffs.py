"""Run the synthetic handoffs in a separate DOM, including the full pharmacy module."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_synthetic_handoffs():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is optional; the synthetic DOM exercises require it")
    script = Path(__file__).with_name("synthetic_handoffs.test.cjs")
    subprocess.run([node, "--test", str(script)], check=True, timeout=120)
