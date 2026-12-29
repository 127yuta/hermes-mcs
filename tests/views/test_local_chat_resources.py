"""Repeated screen reads on a synthetic snapshot, without binding or connecting a socket."""
from contextlib import contextmanager
import gc
from io import BytesIO
import os
from queue import SimpleQueue
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch
import warnings
import weakref

import generation_store
import mcs_local_chat as chat
from test_local_chat import snapshot as snapshot  # noqa: F401 - shared synthetic snapshot fixture


@contextmanager
def _measure_warnings(record):
    """Count both kinds in JUnit, forwarding the original reports to pytest."""
    gc.collect()  # Exclude garbage left by earlier tests from this measurement.
    show, unraisable = warnings.showwarning, sys.unraisablehook
    counts = {"local_chat_resource_warnings": 0, "local_chat_unraisable": 0}

    def observe_warning(message, category, *args, **kwargs):
        if issubclass(category, ResourceWarning):
            counts["local_chat_resource_warnings"] += 1
        show(message, category, *args, **kwargs)

    def observe_exception(args):
        counts["local_chat_unraisable"] += 1
        unraisable(args)

    with (warnings.catch_warnings(), patch.object(warnings, "showwarning", observe_warning),
          patch.object(sys, "unraisablehook", observe_exception)):
        warnings.simplefilter("always", ResourceWarning)
        try:
            yield
        finally:
            gc.collect()
            for name, count in counts.items():
                record(name, count)


def _memory_listener(server, address, handler):
    server.socket = BytesIO()
    server.server_port = address[1]
    server.RequestHandlerClass = handler


def _get(server, route, status):
    raw = BytesIO((f"GET /{server.token}/api/{route} HTTP/1.1\r\n"
                   f"Host: 127.0.0.1:{server.server_port}\r\n\r\n").encode())
    response, finished = bytearray(), SimpleQueue()
    request = SimpleNamespace(makefile=lambda *_: raw, sendall=response.extend, settimeout=lambda _: None,
                              shutdown=lambda _: None, close=lambda: finished.put(threading.current_thread()))
    server.process_request(request, ("127.0.0.1", 0))
    worker = finished.get(timeout=10)
    worker.join(2)
    assert not worker.is_alive() and raw.closed
    assert response.startswith(f"HTTP/1.1 {status} ".encode())
    assert server._active_requests == 0 and not chat._FLIGHTS


def _open_and_read(snapshot):
    with chat.ChatServer(snapshot, {1}, port=8765) as server:
        service = server.start_service_thread()
        assert server.start_service_thread() is service
        assert chat.hc.mcs_patients(snapshot, server.allowed)
        for index in range(3):
            _get(server, "generation", 200)
            _get(server, "patients", 200)
            _get(server, f"patients?cursor=invalid{index}", 400)
    assert not service.is_alive() and server.socket.closed
    return weakref.ref(server)


def _cache_sizes():
    return (len(chat._GEN_CACHE), len(chat.hc._PATIENTS_CACHE), len(generation_store._CACHE),
            sum(map(len, generation_store._CACHE.values())))


def test_repeated_screen_reads_release_workers_files_and_requests(snapshot, monkeypatch, record_testsuite_property):
    monkeypatch.setattr(chat.ThreadingHTTPServer, "__init__", _memory_listener)
    monkeypatch.setattr(chat.local_chat_models, "sample_host", lambda _: None)
    monkeypatch.setattr(chat, "_GEN_CACHE", {})
    monkeypatch.setattr(chat.hc, "_PATIENTS_CACHE", {})
    monkeypatch.setattr(generation_store, "_CACHE", {})
    with _measure_warnings(record_testsuite_property):
        workers = set(threading.enumerate())
        files = len(os.listdir("/dev/fd"))
        servers = [_open_and_read(snapshot)]
        warm = _cache_sizes()
        assert all(warm)
        for _ in range(4):
            servers.append(_open_and_read(snapshot))
            assert len(os.listdir("/dev/fd")) <= files
            assert set(threading.enumerate()) <= workers
            assert _cache_sizes() == warm
    assert all(ref() is None for ref in servers)
