"""Exercise common HTTP headers and enrollment refusals with synthetic in-memory handlers."""
from contextlib import nullcontext
from email.parser import BytesParser
from io import BytesIO
from types import SimpleNamespace

import pytest

import local_chat_developer as developer
import local_chat_homecare as hc
from mcs_local_chat import ChatHandler


@pytest.mark.parametrize("command", ["GET", "HEAD"])
def test_standard_errors_use_the_application_policy_once(command):
    def response(standard):
        handler = ChatHandler.__new__(ChatHandler)
        handler.server = SimpleNamespace()
        handler.command = command
        handler.requestline = f"{command} / HTTP/1.1"
        handler.request_version = "HTTP/1.1"
        handler.wfile = BytesIO()
        handler._answered = False
        if standard:
            handler.send_error(501)
        else:
            handler._send(501)
        status, _, raw = handler.wfile.getvalue().partition(b"\r\n")
        headers = BytesParser().parsebytes(raw)
        assert status.startswith(b"HTTP/1.1 501 ") and headers["Connection"] == "close"
        if command == "HEAD":
            assert not headers.get_payload()
        return headers

    app, standard = response(False), response(True)
    for name in ("Cache-Control", "Referrer-Policy", "X-Content-Type-Options", "X-Frame-Options",
                 "Permissions-Policy", "Content-Security-Policy"):
        assert app[name] and app.get_all(name) == standard.get_all(name) == [app[name]]


@pytest.mark.parametrize("source,staff_code,developer_code", [
    ("enrollment_expired", "enrollment_expired", "enrollment_expired"),
    ("device_not_approved", "device_not_approved", "device_not_approved"),
    ("passkey_required", "passkey_required", "enrollment_invalid"),
    ("developer_login_invalid", "enrollment_invalid", "developer_login_invalid"),
    ("synthetic_internal_detail", "enrollment_invalid", "enrollment_invalid"),
])
def test_enrollment_routes_expose_only_their_own_codes(monkeypatch, source, staff_code, developer_code):
    def refuse(*args, **kwargs):
        raise ValueError(source)

    events = []
    server = SimpleNamespace(homecare=None, homecare_registry=SimpleNamespace(modules=()))
    handler = SimpleNamespace(server=server, login="staff", verified_peer=None,
                              _denied=lambda *args: events.append(args), _error=lambda *args: events.append(args))
    monkeypatch.setattr(hc.homecare_store, "connect", lambda *args: SimpleNamespace(close=lambda: events.append("closed")))
    monkeypatch.setattr(hc.homecare_sessions, "redeem", refuse)
    monkeypatch.setattr(developer, "_ledger", lambda server: nullcontext())
    monkeypatch.setattr(developer.homecare_developers, "redeem", refuse)
    hc.enroll(handler, {"token": "synthetic"})
    assert events == [("staff", "enrollment_failed"), (403, staff_code), "closed"]
    events.clear()
    developer._enroll(handler, {"token": "synthetic"}, {})
    assert events == [("staff", "enrollment_failed"), (403, developer_code)]
