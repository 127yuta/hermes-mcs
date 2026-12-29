"""Collect short-lived I/O workers without letting inherited pipes extend deadlines."""
import subprocess
from contextlib import suppress

REAP_TIMEOUT_S = 5.0


def close_worker_pipes(process) -> None:
    """Release our pipe ends without reading more output or waiting for a child."""
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None:
            with suppress(OSError):
                stream.close()


def reap_worker(process, *, discard_timeout=None) -> None:
    """Drain a stopped worker within a bound, then close pipes still held elsewhere.

    communicate() after kill waits for EOF, which never comes while a
    descendant still holds a pipe. Killing the worker remains with its caller.
    For byte-limited streams, discard_timeout skips the drain and bounds the
    wait alone. The caller decides how to handle a wait timeout.
    """
    if discard_timeout is not None:
        close_worker_pipes(process)
        if process.returncode is None:
            process.wait(timeout=discard_timeout)
        return
    try:
        process.communicate(timeout=REAP_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        close_worker_pipes(process)
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=0.1)
