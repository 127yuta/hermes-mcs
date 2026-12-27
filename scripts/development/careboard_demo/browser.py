"""Run the released care board's request handlers in a disposable WebAssembly worker."""
import json
import os
from pathlib import Path
import sys

if sys.platform != "emscripten":
    raise RuntimeError("This entry point only runs inside the static demo worker.")

ROOT = Path("/demo")
ROOT.mkdir(mode=0o700)
os.environ["MCS_ROOT"] = str(ROOT)
sys.path.insert(0, "/app/mcs")

# The platform guard and the in-memory root must precede board imports.
from board_gateway import Gateway  # noqa: E402

_gateway = Gateway(ROOT, Path("/app/fictional.db"), json.loads(Path("/app/operations.json").read_bytes()))
actor, example = _gateway.actor, json.dumps(_gateway.example)


def request(method, target, headers, body):
    return json.dumps(_gateway.request(method, target, json.loads(headers), body), ensure_ascii=False)


def conversation(headers, body):
    return json.dumps(_gateway.conversation(json.loads(headers), body), ensure_ascii=False)


def qr_practice(headers, body):
    return json.dumps(_gateway.qr_practice(json.loads(headers), body), ensure_ascii=False)


def install_map(region):
    _gateway.install_map(json.loads(region), ROOT / "map.sqlite")
