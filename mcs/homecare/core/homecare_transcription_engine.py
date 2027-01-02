"""承認した実行物とモデルだけを隔離し、標準入出力の量と実行時間を制限する。"""
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import time

import homecare_audio_probe as audio_probe
import homecare_inference_contract as contract
from mcs_util import payload_hash, strict_json
import worker_process

CODE = "core.visit_transcription"
SANDBOX = "/usr/bin/sandbox-exec"
OUTPUT_LIMIT = 2 * 1024 * 1024
TIMEOUT = 1800


class Protocol:
    @staticmethod
    def digest():
        return payload_hash({"version": 1, "pcm": "s16le/16000/1", "output": OUTPUT_LIMIT,
                             "seconds": TIMEOUT, "isolation": "deny-default-v1"})


def approved(root):
    folder = Path(root).resolve() / "data/homecare_transcription"
    try:
        manifest = contract._report(folder / "manifest.json")
        if (type(manifest) is not dict or manifest.keys() != {"engine", "model"}
                or any(not re.fullmatch("[a-f0-9]{64}", value) for value in manifest.values())):
            return None
        if contract.report_readiness(CODE, Protocol, root=root, resolve=lambda: (None, manifest)) == "ready":
            return manifest
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return None


def command(root, manifest):
    if sys.platform != "darwin" or not os.access(SANDBOX, os.X_OK):
        raise ValueError("invalid_fields")
    folder = Path(root).resolve() / "data/homecare_transcription"
    if folder.resolve() != folder or folder.stat().st_mode & 0o077 or folder.stat().st_uid != os.getuid():
        raise ValueError("invalid_fields")
    for name in ("engine", "model"):
        path = folder / name
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                    or hashlib.file_digest(stream, "sha256").hexdigest() != manifest[name]):
                raise ValueError("invalid_fields")
    engine, model = str(folder / "engine"), str(folder / "model")
    profile = ('(version 1)(deny default)(deny network*)' + audio_probe.ROOT_DIRECTORY_READ_RULE +
               '(allow file-read* (subpath "/System/Library") (subpath "/usr/lib")'
               f' (literal {json.dumps(engine, ensure_ascii=False)}) (literal {json.dumps(model, ensure_ascii=False)}))'
               f'(allow process-exec (literal {json.dumps(engine, ensure_ascii=False)}))'
               '(allow sysctl-read)')
    return [SANDBOX, "-p", profile, engine, model]


def validate(rows, samples):
    if type(rows) is not list or not rows:
        raise ValueError("invalid_fields")
    end = 0
    for n, row in enumerate(rows):
        if (type(row) is not dict or row.keys() != {"n", "start_sample", "end_sample", "text"}
                or any(type(row[k]) is not int for k in ("n", "start_sample", "end_sample"))
                or row["n"] != n or not end <= row["start_sample"] < row["end_sample"] <= samples
                or type(row["text"]) is not str or not row["text"].strip() or "\x00" in row["text"]):
            raise ValueError("invalid_fields")
        end = row["end_sample"]
    return rows


def _exchange(child, pcm, deadline, current):
    output = bytearray()
    next_check = 0
    with selectors.DefaultSelector() as selector:
        for pipe, events in ((child.stdin, selectors.EVENT_WRITE), (child.stdout, selectors.EVENT_READ)):
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, events)
        while selector.get_map() or child.poll() is None:
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError
            if now >= next_check:
                if not current():
                    raise TimeoutError
                next_check = now + 0.25
            for key, _ in selector.select(min(0.25, deadline - now)):
                if key.fileobj is child.stdin:
                    pcm = pcm[os.write(key.fd, pcm[:65536]):]
                    if not pcm:
                        selector.unregister(child.stdin)
                        child.stdin.close()
                else:
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(child.stdout)
                    output.extend(block)
                    if len(output) > OUTPUT_LIMIT:
                        raise ValueError("invalid_fields")
    if child.returncode or time.monotonic() >= deadline:
        raise ValueError("invalid_fields")
    return strict_json(output.decode())


def transcribe(pcm, argv, deadline, current, *, launch_guard):
    if not pcm or len(pcm) % 2 or time.monotonic() >= deadline or not current():
        raise ValueError("invalid_fields")
    if not any(pcm):
        return []
    child = None
    try:
        with launch_guard():
            if not current() or time.monotonic() >= deadline:
                raise TimeoutError
            child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     cwd="/", env={}, close_fds=True, start_new_session=True, bufsize=0)
        rows = _exchange(child, memoryview(pcm), deadline, current)
    finally:
        if child is not None:
            try:
                if child.returncode is None:
                    os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                worker_process.reap_worker(child, discard_timeout=3)
    validate(rows, len(pcm) // 2)
    for row in rows:
        if not any(memoryview(pcm)[2 * row["start_sample"]:2 * row["end_sample"]]):
            raise ValueError("invalid_fields")
    return rows
