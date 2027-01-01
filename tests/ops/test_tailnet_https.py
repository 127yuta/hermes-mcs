"""Synthetic contracts for the opt-in macOS transport. No Tailscale, DNS, non-loopback traffic or staff data."""
from dataclasses import replace
from email.message import Message
import io
import json
from pathlib import Path
import socket
import ssl
import sys
from types import SimpleNamespace

import pytest

import mcs_local_chat as chat
import remote_access_setup as remote
import tailnet_client as client
import tailnet_https as tls

HOST = "demo.example-tailnet.ts.net"
LOGIN = "staff@example.invalid"
V4, V6 = "100.99.7.1", "fd7a:115c:a1e0::1"
LOCAL = client.Device(HOST, LOGIN, 17, "node-a", (V4, V6), 12)


def _no_certificate_material(*args):
    pytest.fail("no certificate material may be loaded")


def test_client_context_requires_tls_1_2_or_newer():
    context = tls.client_context()
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.parametrize("cli", [remote.APP_CLI, *remote.BREW_CLIS])
def test_certificate_hands_the_selected_cli_to_tailscale_within_90_seconds(monkeypatch, cli):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="synthetic certificate material")

    class Context:
        def __init__(self, protocol):
            self.protocol = protocol
            self.minimum_version = None
            self.loaded = []
            self.servername_callback = None

        def load_cert_chain(self, path):
            pem = Path(path)
            self.loaded.append((pem.read_bytes(), pem.stat().st_mode & 0o777))

        def set_servername_callback(self, callback):
            self.servername_callback = callback

    monkeypatch.setattr(client.subprocess, "run", run)
    monkeypatch.setattr(tls.ssl, "SSLContext", Context)
    context = tls.certificate(cli, HOST)
    assert [call[0] for call in calls] == [[
        cli, "cert", "--min-validity=168h", "--cert-file=-", "--key-file=-", HOST,
    ]]
    kwargs = calls[0][1]
    assert kwargs["timeout"] == 90 == tls.CERT_TIMEOUT_S
    assert kwargs["capture_output"] is True and kwargs["text"] is True
    assert kwargs["stdin"] is client.subprocess.DEVNULL
    assert kwargs["env"]["TAILSCALE_BE_CLI"] == "1"
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.loaded == [(b"synthetic certificate material", 0o600)]
    assert context.servername_callback(None, HOST, context) is None
    wrong_host = context.servername_callback(None, "other.example-tailnet.ts.net", context)
    assert wrong_host == ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME


@pytest.mark.parametrize("cli", [remote.APP_CLI, *remote.BREW_CLIS])
@pytest.mark.parametrize("failure", [
    FileNotFoundError("synthetic missing cli"),
    PermissionError(13, "synthetic cli permission denied"),
    client.subprocess.TimeoutExpired("synthetic tailscale cert", 90),
])
def test_certificate_start_failures_keep_the_existing_unavailable_failure(monkeypatch, cli, failure):
    def run(*args, **kwargs):
        raise failure

    monkeypatch.setattr(client.subprocess, "run", run)
    monkeypatch.setattr(tls.ssl, "SSLContext", _no_certificate_material)
    with pytest.raises(ValueError, match="^certificate_unavailable$"):
        tls.certificate(cli, HOST)


@pytest.mark.parametrize("cli", [remote.APP_CLI, *remote.BREW_CLIS])
def test_certificate_refuses_a_nonzero_tailscale_answer(monkeypatch, cli):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr(client.subprocess, "run", run)
    monkeypatch.setattr(tls.ssl, "SSLContext", _no_certificate_material)
    with pytest.raises(ValueError, match="^certificate_unavailable$"):
        tls.certificate(cli, HOST)
    expected = [cli, "cert", "--min-validity=168h", "--cert-file=-", "--key-file=-", HOST]
    assert calls[0][0] == expected
    assert calls[0][1]["timeout"] == 90


@pytest.mark.parametrize("available", [False, True])
def test_listener_bounds_the_wait_before_dispatching_a_worker(monkeypatch, available):
    from unittest.mock import Mock
    server = tls.Listener.__new__(tls.Listener)
    capacity, handled, closed = Mock(), [], []
    capacity.acquire.return_value = available
    server.gateway = SimpleNamespace(capacity=capacity, handle=handled.append)
    server.shutdown_request = closed.append
    # Exercise the same release path deterministically, without a real socket or a timed sleep.
    monkeypatch.setattr(tls.socketserver.ThreadingTCPServer, "process_request", tls.Listener.finish_request)
    server.process_request("synthetic", None)
    capacity.acquire.assert_called_once_with(timeout=0.1)
    assert handled == (["synthetic"] if available else [])
    assert closed == ([] if available else ["synthetic"])
    assert capacity.release.call_count == int(available)


def _answer(value):
    return SimpleNamespace(returncode=0, stdout=json.dumps(value))


@pytest.mark.parametrize("ip", ["", "0.0.0.0", "::", "127.0.0.1", "192.168.1.1", "::ffff:100.99.7.1",
                                "fd7a:115c:a1e0::abcd%utun9", "100.63.255.255", "100.128.0.0", "fd7a:115c:a1e1::1"])
def test_only_single_tailnet_addresses_can_be_used(ip):
    with pytest.raises(ValueError):
        client.address(ip)
    with pytest.raises(ValueError):
        tls.Listener(SimpleNamespace(local=LOCAL), ip)


def test_both_addresses_must_be_exclusively_owned_by_one_mac_tunnel(monkeypatch):
    config = SimpleNamespace(returncode=0, stdout=f"utun3: flags=8051<UP,POINTOPOINT>\n\tinet {V4} --> {V4}\n"
                                                    f"\tinet6 {V6} prefixlen 48\n")
    monkeypatch.setattr(client.sys, "platform", "darwin")
    monkeypatch.setattr(client, "run", lambda *a, **kw: config)
    monkeypatch.setattr(socket, "if_nametoindex", lambda name: 12 if name == "utun3" else 0)
    assert client.tunnel([V4, V6]) == 12
    config.stdout += f"en0: flags=8863<UP,BROADCAST>\n\tinet {V4} netmask 0xff\n"
    assert client.tunnel([V4, V6]) is None
    config.stdout = config.stdout.replace("utun3", "en1")
    assert client.tunnel([V6]) is None


def test_device_requires_its_certificate_domain_owner_and_both_addresses(monkeypatch):
    node = {"DNSName": HOST + ".", "UserID": 17, "ID": "node-a", "TailscaleIPs": [V4, V6]}
    status = {"BackendState": "Running", "Self": node, "User": {"17": {"ID": 17, "LoginName": LOGIN}},
              "TailscaleIPs": [V4, V6], "CertDomains": [HOST], "MagicDNSSuffix": "example-tailnet.ts.net"}
    monkeypatch.setattr(client, "run", lambda *a, **kw: _answer(status))
    monkeypatch.setattr(client, "tunnel", lambda ips: 12)
    assert client.device("stub", HOST) == LOCAL
    assert replace(LOCAL, interface=7).identity == LOCAL.identity
    assert replace(LOCAL, node_id="another").identity != LOCAL.identity
    assert replace(LOCAL, user_id=18).identity != LOCAL.identity
    assert replace(LOCAL, login="other@example.invalid").identity != LOCAL.identity
    for change in ({"Tags": ["tag:test"]}, {"Expired": True}, {"ShareeNode": True}, {"UserID": 18},
                   {"TailscaleIPs": [V4]}, {"TailscaleIPs": ["127.0.0.1"]}, {"DNSName": "other.ts.net."}):
        status["Self"] = node | change
        assert client.device("stub", HOST) is None
    status.update(Self=node, CertDomains=[])
    assert client.device("stub", HOST) is None


@pytest.mark.parametrize("peer,endpoint", [("100.99.7.9", "100.99.7.9:9911"),
                                          ("fd7a:115c:a1e0::9", "[fd7a:115c:a1e0::9]:9911")])
def test_peer_is_a_real_node_of_the_pinned_owner_and_address(monkeypatch, peer, endpoint):
    calls = []
    member = client.Node("phone.example-tailnet.ts.net", LOGIN, 17, "node-b", "synthetic-key", (peer,))
    local = replace(LOCAL, peers=frozenset({member}))
    node = {"Name": "phone.example-tailnet.ts.net.", "User": 17, "StableID": "node-b", "Key": "synthetic-key",
            "Addresses": [peer + ("/128" if ":" in peer else "/32")]}
    result = {"Node": node, "UserProfile": {"ID": 17, "LoginName": LOGIN.upper()}}

    def whois(*argv, **kwargs):
        calls.append(argv)
        return _answer(result)
    monkeypatch.setattr(client, "run", whois)
    assert client.peer_login("stub", local, (peer, 9911)) == LOGIN
    assert calls == [("stub", "whois", "--json", "--proto=tcp", endpoint)]
    assert client.peer_login("stub", LOCAL, (peer, 9911)) is None
    for change in ({"Tags": ["tag:shared"]}, {"Sharer": 23}, {"Expired": True}, {"MachineAuthorized": False},
                   {"Key": "changed"}, {"Addresses": [peer + "/24"]}, {"User": 18}, {"StableID": "node-a"}, {"Name": "phone.other.ts.net"}):
        result["Node"] = node | change
        assert client.peer_login("stub", local, (peer, 9911)) is None
    result["Node"] = node
    for profile in ({"ID": 17, "LoginName": "other@example.invalid"}, {"ID": 9, "LoginName": LOGIN}, {}):
        result["UserProfile"] = profile
        assert client.peer_login("stub", local, (peer, 9911)) is None
    monkeypatch.setattr(client, "run", lambda *a, **k: None)
    assert client.peer_login("stub", local, (peer, 9911)) is None


def _peer(login):
    return replace(LOCAL.identify(LOCAL.self_node), login=login) if login else None


def _no_session(*args, **kwargs):
    return chat.hc.homecare_devices.Policy("new", None, 0), None


def test_direct_authentication_refuses_headers_wrong_origin_or_unverified_socket(monkeypatch):
    server = SimpleNamespace(tailnet_host=HOST, server_port=0, https_identity=LOCAL.identity,
                             viewer_login=LOGIN, read_only=False, access_log_dir=None)
    monkeypatch.setattr(chat.hc, "direct_session", _no_session)
    authority = f"{HOST}:8443"

    def status(extra=(), login=LOGIN, host=authority, path="/api/session"):
        req = chat.ChatHandler.__new__(chat.ChatHandler)
        req.server, req.path, req.headers = server, path, Message()
        req.verified_peer, req.serve_peer = _peer(login), False
        req.headers["Host"] = host
        for name, value in extra:
            req.headers[name] = value
        sent = []
        req._send = lambda *args: sent.append(args)
        req.do_GET()
        return sent[0]

    ok = status([("Origin", "https://" + authority)])
    assert ok[0] == 200 and json.loads(ok[1]) == {"authenticated": False, "resident": True}
    for bad in (chat.IDENTITY, "Tailscale_User_Login", "Tailscale-User-Name", "Forwarded", "X-Forwarded-For", "X-Real-IP", "Host"):
        assert status([(bad, LOGIN)])[0] == 403
    assert status([("Origin", "https://" + HOST)])[0] == 403
    assert status([("Origin", "https://" + authority)] * 2)[0] == 403
    assert status(host=HOST)[0] == 403
    assert status(login="other@example.invalid")[0] == 403
    assert status(login=None, host=HOST)[0] == 403
    assert status(path="/api/patients")[0] == 403
    assert status(login=None, host=HOST, path="/mcs-setup-probe/personal-https") == (403, chat.UNREGISTERED)
    server.read_only = True  # direct TLS cannot be combined with the Serve read-only configuration
    assert status()[0] == 403


AUTHORITY = f"{HOST}:8443"


def _direct_post(server, path, body, *, login=LOGIN, host=AUTHORITY, origin="https://" + AUTHORITY,
                 cookie="synthetic-session", csrf=..., content_type="application/json"):
    """One POST as the direct TLS gateway hands it over; the first status sent."""
    req = chat.ChatHandler.__new__(chat.ChatHandler)
    req.server, req.path, req.headers = server, path, Message()
    req.verified_peer, req.serve_peer = _peer(login), False
    req.rfile = io.BytesIO(body)
    if csrf is ...:
        csrf = server.browser_csrf
    for name, value in (("Host", host), ("Origin", origin), ("Sec-Fetch-Site", "same-origin"),
                        ("Cookie", f"{chat.hc.SESSION_COOKIE}={cookie}" if cookie else None),
                        ("Content-Type", content_type), ("Content-Length", str(len(body))), ("X-MCS-CSRF", csrf)):
        if value is not None:
            req.headers[name] = value
    sent = []
    req._send = lambda *args: sent.append(args)
    req.do_POST()
    return sent[0][0]


@pytest.fixture
def writable(monkeypatch, tmp_path):
    """A writable personal workspace over direct TLS with one synthetic staff session and wired inboxes."""
    (tmp_path / "cmd").mkdir()
    (tmp_path / "cmd_int").mkdir()
    server = SimpleNamespace(tailnet_host=HOST, server_port=0, https_identity=LOCAL.identity, viewer_login=LOGIN,
                             read_only=False, access_log_dir=None, csrf="synthetic-csrf", allowed=None,
                             command_inbox=tmp_path / "cmd", cmd_int=tmp_path / "cmd_int")
    sessions = {"synthetic-session": {"staff_id": 7, "name": "合成 職員"}}
    policy = chat.hc.homecare_devices.Policy("personal", 7, 1)
    monkeypatch.setattr(chat.hc, "direct_session", lambda _server, header, _peer, **kw:
                        (policy, sessions.get(chat.hc.session_cookie(header))))
    monkeypatch.setattr(chat.local_chat_stamps, "available", lambda _handler: False)
    monkeypatch.setattr(chat.periodic_summary_view, "enabled", lambda: False)
    server.homecare, server.route_settings = tmp_path / "homecare.db", None
    req = chat.ChatHandler.__new__(chat.ChatHandler)
    req.server, req.path, req.headers = server, "/api/session", Message()
    req.verified_peer, req.serve_peer = _peer(LOGIN), False
    req.headers["Host"] = AUTHORITY
    req.headers["Cookie"] = f"{chat.hc.SESSION_COOKIE}=synthetic-session"
    sent = []
    req._send = lambda *args: sent.append(args)
    req.do_GET()
    assert sent[0][0] == 200
    session = json.loads(sent[0][1])
    assert session["personal_viewer"] is True and session["read_only"] is False and session["homecare"] is True
    server.browser_csrf = session["csrf"]
    assert server.browser_csrf and server.browser_csrf != server.csrf
    return server


def test_direct_writes_need_the_owners_device_a_staff_session_and_the_csrf_header(monkeypatch, writable):
    """A writable personal workspace still refuses every write without the pinned account, a session and CSRF."""
    written = []
    monkeypatch.setattr(chat.hc, "handle", lambda handler, method, route, query=None, body=None:
                        written.append((method, route, body)) or handler._send(200))
    body = json.dumps({"note": "合成"}).encode()

    def post(body=body, **options):
        return _direct_post(writable, "/api/hc/visit.create", body, **options)

    assert post(login=None) == 403             # refused by Host: the pinned authority needs a verified peer
    # the private socket's own authority reaches the unverified-peer branch itself
    assert post(login=None, host=HOST, origin="https://" + HOST) == 403
    assert post(login="other@example.invalid") == 403   # another Tailscale account
    assert post(cookie=None) == 403             # no staff session
    assert post(cookie="revoked") == 403
    assert post(csrf=None) == 403 and post(csrf="other") == 403
    assert post(csrf=writable.csrf) == 403
    assert post(origin=None) == 403 and post(origin="https://" + HOST) == 403
    # A body naming another member is refused (#452).
    assert post(body=json.dumps({"actor": 99, "note": "合成"}).encode()) == 403
    assert written == []
    assert post() == 200
    # Who writes is the session's staff member, never what the page sends.
    assert written == [("POST", "visit.create", {"actor": 7, "note": "合成"})]


@pytest.mark.parametrize("path,body,content_type", [
    ("/api/hc/stamp", b"[]", "application/json"),
    ("/api/hc/file.upload", b"", "application/octet-stream"),
    ("/api/ops/request.confirm", b"[]", "application/json"),
    ("/api/ops/round.confirm", b"[]", "application/json"),
    ("/api/ops/closing.confirm", b"[]", "application/json"),
])
def test_direct_stamp_upload_and_confirm_refuse_a_missing_or_wrong_csrf(writable, path, body, content_type):
    # With the right token each request passes the gate and fails only on its synthetic, invalid body.
    assert _direct_post(writable, path, body, content_type=content_type) == 400
    for csrf in (None, "other"):
        assert _direct_post(writable, path, body, content_type=content_type, csrf=csrf) == 403


def test_writable_personal_https_keeps_the_setup_probe_and_the_code_entry(monkeypatch):
    server = SimpleNamespace(tailnet_host=HOST, server_port=0, https_identity=LOCAL.identity, viewer_login=LOGIN,
                             read_only=False, access_log_dir=None)
    monkeypatch.setattr(chat.hc, "direct_session", _no_session)

    def get(path, login=LOGIN, host=f"{HOST}:8443"):
        req = chat.ChatHandler.__new__(chat.ChatHandler)
        req.server, req.path, req.headers = server, path, Message()
        req.verified_peer, req.serve_peer = _peer(login), False
        req.headers["Host"] = host
        sent = []
        req._send = lambda *args: sent.append(args)
        req.do_GET()
        return sent[0][:2]

    assert get("/mcs-setup-probe/personal-https", login=None, host=HOST) == (403, chat.UNREGISTERED)
    assert get("/mcs-setup-probe/personal", login=None, host=HOST) == (403, b"")
    assert get("/") == (403, chat.DEVICE_PAGES["new"])
    assert get("/api/patients") == (403, chat.UNREGISTERED)


def test_my_devices_without_direct_tls_stays_read_only():
    with pytest.raises(ValueError):
        chat.ChatServer("unused.db", None, tailnet_host=HOST, viewer_login=LOGIN)
    with pytest.raises(SystemExit):
        chat.main(["--snapshot", "unused.db", "--all-patients", "--tailnet-host", HOST, "--my-devices"])


def test_direct_tls_never_bypasses_personal_mode_or_serves_other_apps(monkeypatch):
    server = SimpleNamespace(https_identity=LOCAL.identity, tailnet_host=HOST, read_only=True, viewer_login=LOGIN)
    monkeypatch.setattr(tls, "certificate", lambda *a: pytest.fail("no request for a certificate"))
    for data in (None, {"AllowFunnel": {HOST + ":8443": True}}, {"TCP": {"443": {}}}, {"Web": None}):
        monkeypatch.setattr(client, "run", lambda *a, **kw: _answer(data))
        with pytest.raises(ValueError):
            tls.Gateway("stub", server, LOCAL, None)
    monkeypatch.setattr(client, "run", lambda *a, **kw: _answer({}))
    with pytest.raises(ValueError):
        tls.Gateway("stub", server, replace(LOCAL, node_id="another"), None)
    server.read_only = False
    for login in (None, "other@example.invalid"):
        server.viewer_login = login
        with pytest.raises(ValueError):
            tls.Gateway("stub", server, LOCAL, None)
    # The owner's writable workspace is served: the pinned account, not read-only mode, is the boundary.
    server.viewer_login = LOGIN
    monkeypatch.setattr(tls, "certificate", lambda *a: "synthetic-context")
    assert tls.Gateway("stub", server, LOCAL, None).context == "synthetic-context"


def test_dns_may_offer_one_family_but_never_an_alternative_target(monkeypatch):
    choices = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(None,) * 4 + ((ip, 8443),) for ip in choices])
    for values in ([], [V4, "127.0.0.1"], [V6, "100.99.7.9"], ["::1"], ["100.99.7.3"]):
        choices[:] = values
        assert not tls.resolved_addresses(LOCAL)
    for values in ([V4], [V6], [V4, V4, V6]):
        choices[:] = values
        assert tls.resolved_addresses(LOCAL) == tuple(sorted(set(values)))


def test_setup_tls_probe_requires_the_actual_bound_listeners_and_never_supplies_a_login(monkeypatch):
    from contextlib import nullcontext

    server = SimpleNamespace(https_identity=LOCAL.identity, tailnet_host=HOST, read_only=True, viewer_login=LOGIN)
    sent = []
    stream = object()
    context = SimpleNamespace(wrap_socket=lambda raw, server_side: nullcontext(stream) if server_side else None)
    monkeypatch.setattr(tls, "certificate", lambda *a: context)
    monkeypatch.setattr(tls, "dedicated", lambda cli, **kwargs: True)
    monkeypatch.setattr(client, "device", lambda *a, **kwargs: LOCAL)
    gateway = tls.Gateway("stub", server, LOCAL, lambda *args: sent.append(args))
    raw = SimpleNamespace(settimeout=lambda t: None)

    def listener(ip, *, port=8443, active=True, interface=LOCAL.interface):
        s = tls.Listener.__new__(tls.Listener)
        s.gateway = gateway
        s.address_family = socket.AF_INET6 if ":" in ip else socket.AF_INET

        def option(level, opt, *size):
            if level == socket.IPPROTO_TCP:
                assert opt == 0x106 and size == (256,)
                return bytes([int(active)]) + bytes(111)
            assert (level, opt) == tls.BOUND_IF[s.address_family]
            return interface

        s.socket = SimpleNamespace(getsockname=lambda: (ip, port), getsockopt=option)
        return s

    for pair in ((), (listener(V4),), (listener(V4), listener("::")), (listener(V4), listener(V6, active=False)),
                 (listener(V4, port=8080), listener(V6)), (listener(V4, interface=7), listener(V6))):
        gateway.listeners = pair
        gateway.probe(raw, "")
        assert not sent
    unavailable = listener(V4)
    unavailable.socket.getsockopt = lambda *_: b""
    assert not unavailable.listening(V4)

    def refused(*args):
        raise OSError()

    unavailable.socket.getsockopt = refused
    assert not unavailable.listening(V4)
    gateway.listeners = (listener(V4), listener(V6))
    gateway.probe(raw, "")
    assert sent == [(stream, "", server)]
    gateway.stopped.set()
    gateway.probe(raw, "")
    assert len(sent) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="XNU TCP_CONNECTION_INFO is a macOS socket API")
@pytest.mark.parametrize("family,ip", [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")])
def test_macos_listener_state_before_and_after_listen(monkeypatch, family, ip):
    # Exercise the kernel ABI on a local ephemeral socket; no tunnel or Tailscale installation is needed.
    index = socket.if_nametoindex("lo0")
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(*tls.BOUND_IF[family], index)
        sock.bind((ip, 0))
        monkeypatch.setattr(tls, "PORT", sock.getsockname()[1])
        server = tls.Listener.__new__(tls.Listener)
        server.gateway = SimpleNamespace(local=replace(LOCAL, interface=index))
        server.address_family, server.socket = family, sock
        assert not server.listening(ip)
        sock.listen(1)
        assert server.listening(ip)
        assert not server.listening(V4)
        server.gateway.local = replace(LOCAL, interface=index + 1)
        assert not server.listening(ip)
        server.gateway.local = replace(LOCAL, interface=index)
    assert not server.listening(ip)


def _status(**self_changes):
    node = {"DNSName": HOST + ".", "UserID": 17, "ID": "node-a", "TailscaleIPs": [V4, V6]} | self_changes
    return {"BackendState": "Running", "Self": node, "User": {"17": {"ID": 17, "LoginName": LOGIN}},
            "TailscaleIPs": [V4, V6], "CertDomains": [HOST], "MagicDNSSuffix": "example-tailnet.ts.net"}


@pytest.mark.parametrize("answer,stops", [
    (_answer(_status()), False),                                           # unchanged: served
    (None, False),                                                         # time limit or failed start
    (SimpleNamespace(returncode=1, stdout=""), False),                    # tailscaled not answering
    (SimpleNamespace(returncode=0, stdout="not json"), False),
    (_answer(_status() | {"BackendState": "Starting"}), False),
    (_answer(_status() | {"BackendState": "NeedsLogin"}), True),           # signed out
    (_answer(_status(Expired=True)), True),                                # node key expired
    (_answer(_status(Tags=["tag:server"])), True),
    (_answer(_status() | {"CertDomains": []}), True),
    (_answer(_status(TailscaleIPs=[V4])), True),
    (_answer(_status() | {"TailscaleIPs": [V4, "100.99.7.2"]}), True),
])
def test_only_an_answered_change_of_this_mac_stops_the_listeners(monkeypatch, answer, stops):
    """A Tailscale answer that this Mac is no longer the pinned device stops serving, so launchd resolves it
    again. A missing answer refuses only the connection at hand and keeps the listeners."""
    server = SimpleNamespace(https_identity=LOCAL.identity, tailnet_host=HOST, read_only=False, viewer_login=LOGIN)
    monkeypatch.setattr(tls, "certificate", lambda *a: "synthetic-context")
    monkeypatch.setattr(client, "tunnel", lambda ips: 12)
    status = [answer]
    monkeypatch.setattr(client, "run", lambda cli, *argv, **kw: status[0] if argv[0] == "status" else _answer({}))
    clock = [1000.0]
    monkeypatch.setattr(tls.time, "monotonic", lambda: clock[0])
    gateway = tls.Gateway("stub", server, LOCAL, None)
    served = gateway.current()
    assert gateway.stopped.is_set() is stops
    assert served is (answer == _answer(_status()))
    if not stops:
        # once the burst window passes, the next check asks again and serves when the pinned device answers
        status[0] = _answer(_status())
        clock[0] += 3
        assert gateway.current() and not gateway.stopped.is_set()


def test_unreadable_interfaces_are_unconfirmed_and_setup_still_sees_none(monkeypatch):
    monkeypatch.setattr(client.sys, "platform", "darwin")
    monkeypatch.setattr(client, "run", lambda cli, *argv, **kw: _answer(_status()) if argv[0] == "status" else None)
    with pytest.raises(client.Unconfirmed):
        client.current_device("stub", HOST)
    assert client.device("stub", HOST) is None
    monkeypatch.setattr(client, "run", lambda *a, **kw: None)
    with pytest.raises(client.Unconfirmed):
        client.current_device("stub", HOST)
    assert client.device("stub", HOST) is None


def test_a_link_in_another_site_opens_only_the_login_page(monkeypatch):
    """A browser chat app's link is a cross-site navigation. It gets the patient-free login page, never a session."""
    server = SimpleNamespace(tailnet_host=HOST, server_port=0, https_identity=LOCAL.identity,
                             viewer_login=LOGIN, read_only=False, access_log_dir=None)
    seen = []

    def session(_server, header, _peer, **kw):
        seen.append(header)
        return chat.hc.homecare_devices.Policy("personal", 7, 1), {"staff_id": 7, "name": "合成 職員"} if header else None

    monkeypatch.setattr(chat.hc, "direct_session", session)
    navigation = [("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document")]

    def request(path="/", extra=(), method="GET", login=LOGIN, replace_rows=None):
        req = chat.ChatHandler.__new__(chat.ChatHandler)
        req.server, req.path, req.headers, req.command = server, path, Message(), method
        req.verified_peer, req.serve_peer = _peer(login), False
        req.rfile = io.BytesIO(b"")
        rows = replace_rows if replace_rows is not None else navigation
        for name, value in [("Host", AUTHORITY), ("Cookie", f"{chat.hc.SESSION_COOKIE}=synthetic-session"),
                            *rows, *extra]:
            req.headers[name] = value
        sent = []
        req._send = lambda *args: sent.append(args)
        req.do_POST() if method == "POST" else req.do_GET()
        return sent[0]

    for path in ("/", "/enroll", "/?t=synthetic-code"):
        answer = request(path)
        assert answer[0] == 200 and answer[1] is chat.DEVICE_PAGES["personal"]
    # The cookie a browser may still attach is never resolved or refreshed by the landing.
    assert seen == [None, None, None]
    refused = [request("/api/session"), request("/workspace.js"), request("/api/patients"),
               request(method="POST", extra=[("Origin", "https://" + AUTHORITY), ("Content-Length", "0")]),
               request(extra=[("Origin", "https://evil.invalid")]),
               request(login="other@example.invalid"), request(login=None),
               request(replace_rows=[navigation[0], navigation[1], ("Sec-Fetch-Dest", "iframe")]),
               request(replace_rows=[navigation[0], ("Sec-Fetch-Mode", "cors"), navigation[2]]),
               request(replace_rows=[navigation[0], navigation[2]]),
               request(replace_rows=[*navigation, navigation[0]]),
               request(replace_rows=[("Sec-Fetch-Site", "same-site"), *navigation[1:]])]
    assert [answer[0] for answer in refused] == [403] * len(refused)
    assert not any(page in answer for answer in refused for page in (chat.ENROLL_PAGE, *chat.DEVICE_PAGES.values()))
    # A same-origin navigation still resolves the session as before.
    seen.clear()
    assert request("/enroll", replace_rows=[("Sec-Fetch-Site", "same-origin")])[0] == 200
    assert seen == [f"{chat.hc.SESSION_COOKIE}=synthetic-session"]


def test_device_tells_an_unanswered_service_from_another_device(monkeypatch):
    node = {"DNSName": HOST + ".", "UserID": 17, "ID": "node-a", "TailscaleIPs": [V4, V6]}
    status = {"BackendState": "Running", "Self": node, "User": {"17": {"ID": 17, "LoginName": LOGIN}},
              "TailscaleIPs": [V4, V6], "CertDomains": [HOST], "MagicDNSSuffix": "example-tailnet.ts.net"}
    for silent in (None, SimpleNamespace(returncode=1, stdout=""), SimpleNamespace(returncode=0, stdout="{")):
        monkeypatch.setattr(client, "run", lambda *a, **kw: silent)
        assert client.device("stub", HOST) is None                        # setup keeps its single answer
        assert client.device("stub", HOST, unanswered="unanswered") == "unanswered"
    monkeypatch.setattr(client.sys, "platform", "darwin")
    monkeypatch.setattr(client, "run", lambda cli, *argv, **kw: None if cli == "/sbin/ifconfig" else _answer(status))
    assert client.device("stub", HOST, unanswered="unanswered") == "unanswered"
    # An answer that names another state is a change, never "unanswered".
    monkeypatch.setattr(client, "run", lambda *a, **kw: _answer({**status, "BackendState": "Stopped"}))
    assert client.device("stub", HOST, unanswered="unanswered") is None
    monkeypatch.setattr(client, "run", lambda *a, **kw: _answer({"Web": {}}))
    assert tls.dedicated("stub", unanswered="unanswered") is False
    monkeypatch.setattr(client, "run", lambda *a, **kw: None)
    assert tls.dedicated("stub") is False and tls.dedicated("stub", unanswered="unanswered") == "unanswered"


@pytest.fixture
def gateway(monkeypatch):
    server = SimpleNamespace(https_identity=LOCAL.identity, tailnet_host=HOST, read_only=True, viewer_login=LOGIN)
    monkeypatch.setattr(tls, "certificate", lambda *a: "synthetic-context")
    monkeypatch.setattr(tls, "dedicated", lambda cli, **kwargs: True)
    gateway = tls.Gateway("stub", server, LOCAL, None)
    clock = [1000.0]
    monkeypatch.setattr(tls, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    answers = {"device": LOCAL, "serve": True}
    checks = []

    def device(cli, host, *, unanswered=None):
        checks.append(clock[0])
        return unanswered if answers["device"] == "silent" else answers["device"]

    def dedicated(cli, *, unanswered=False):
        return unanswered if answers["serve"] == "silent" else answers["serve"]
    monkeypatch.setattr(client, "device", device)
    monkeypatch.setattr(tls, "dedicated", dedicated)
    return SimpleNamespace(gateway=gateway, clock=clock, answers=answers, checks=checks)


@pytest.mark.parametrize("silent", ["device", "serve"])
def test_an_unanswered_check_refuses_the_connection_but_keeps_serving(gateway, silent):
    g, clock = gateway.gateway, gateway.clock
    assert g.current()
    gateway.answers[silent] = "silent"
    clock[0] += 3
    assert not g.current() and not g.stopped.is_set()
    # The burst after it is refused without asking again, never served on the last answer.
    assert not g.current() and len(gateway.checks) == 2
    gateway.answers[silent] = {"device": LOCAL, "serve": True}[silent]
    clock[0] += 3
    assert g.current() and g.stop_reason is None
    # Unanswered checks close the listeners only when they continue over the span.
    gateway.answers[silent] = "silent"
    for _ in range(tls.UNANSWERED_CHECKS + 2):
        clock[0] += 3
        assert not g.current()
    assert not g.stopped.is_set()
    clock[0] += tls.UNANSWERED_SPAN_S
    assert not g.current()
    assert g.stopped.is_set() and g.stop_reason == tls.STOP_UNANSWERED


@pytest.mark.parametrize("change,reason", [
    ({"device": replace(LOCAL, node_id="another")}, tls.STOP_DEVICE_CHANGED),
    ({"device": None}, tls.STOP_DEVICE_CHANGED),
    ({"serve": False}, tls.STOP_SERVE_CONFIGURED)])
def test_a_changed_device_or_serve_configuration_stops_at_once(gateway, change, reason):
    g = gateway.gateway
    assert g.current()
    gateway.answers.update(change)
    gateway.clock[0] += 3
    assert not g.current()
    assert g.stopped.is_set() and g.stop_reason == reason
    gateway.answers.update(device=LOCAL, serve=True)
    gateway.clock[0] += 3
    assert not g.current()                                               # a stop is final for this launch


def test_maintenance_keeps_serving_through_an_unanswered_check(gateway, monkeypatch):
    g = gateway.gateway
    ticks = []

    def wait(timeout=None):
        ticks.append(timeout)
        gateway.clock[0] += timeout
        return g.stopped.is_set() or len(ticks) > 2
    monkeypatch.setattr(g.stopped, "wait", wait)
    gateway.answers["device"] = "silent"
    g.maintain()
    assert len(ticks) == 3 and len(gateway.checks) == 2 and g.stop_reason is None
    ticks.clear()
    gateway.answers["device"] = replace(LOCAL, node_id="another")
    g.maintain()
    assert len(ticks) == 1 and g.stop_reason == tls.STOP_DEVICE_CHANGED


def test_the_exit_record_is_one_json_line_with_a_fixed_code(capsys):
    chat.exit_record(tls.STOP_UNANSWERED)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert [json.loads(line) for line in captured.err.splitlines()] == [
        {"event": "local_chat_exit", "reason": "tailnet_unanswered"}]


def test_transient_tunnel_glitches_are_unconfirmed_not_device_changes(monkeypatch):
    monkeypatch.setattr(client.sys, "platform", "darwin")
    # Missing utun entry (e.g. immediately after wake) -> Unconfirmed, not None
    monkeypatch.setattr(client, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="lo0: flags=8049<UP>\n"))
    with pytest.raises(client.Unconfirmed):
        client.tunnel([V4, V6])
    # utun exists but is not yet UP -> Unconfirmed
    down = f"utun3: flags=8050<POINTOPOINT>\n\tinet {V4} --> {V4}\n\tinet6 {V6} prefixlen 48\n"
    monkeypatch.setattr(client, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=down))
    with pytest.raises(client.Unconfirmed):
        client.tunnel([V4, V6])
    # utun disappears before if_nametoindex resolves -> Unconfirmed
    up = f"utun3: flags=8051<UP,POINTOPOINT>\n\tinet {V4} --> {V4}\n\tinet6 {V6} prefixlen 48\n"
    monkeypatch.setattr(client, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=up))
    monkeypatch.setattr(socket, "if_nametoindex", lambda _name: (_ for _ in ()).throw(OSError("gone")))
    with pytest.raises(client.Unconfirmed):
        client.tunnel([V4, V6])


def test_gateway_capacity_and_certificate_renewal_status(gateway, monkeypatch):
    g = gateway.gateway
    assert tls.MAX_CONNECTIONS == 64
    assert tls.Listener.request_queue_size == 64
    assert g.capacity._value == 64
    writes = []
    g.workspace.write_status = lambda *, force=False: writes.append(force)
    # Trigger renewal failure
    monkeypatch.setattr(tls, "certificate", lambda *a: (_ for _ in ()).throw(ValueError("certificate_unavailable")))
    g._record_cert_renewal(error="certificate_unavailable")
    st = g.tls_status()
    assert st["state"] == "renewal_failed" and st["last_error"] == "certificate_unavailable"
    assert st["consecutive_failures"] == 1 and writes == [True]
    # Recovery resets failure state
    g._record_cert_renewal(context="synthetic-context-2")
    st2 = g.tls_status()
    assert st2["state"] == "ok" and st2["last_error"] is None and st2["consecutive_failures"] == 0
    assert writes == [True, True]


def test_multiple_cookie_headers_are_joined_consistently(writable):
    req = chat.ChatHandler.__new__(chat.ChatHandler)
    req.server, req.path, req.headers = writable, "/api/session", Message()
    req.verified_peer, req.serve_peer = _peer(LOGIN), False
    req.headers["Host"] = AUTHORITY
    req.headers["Cookie"] = "other=1"
    req.headers["Cookie"] = f"{chat.hc.SESSION_COOKIE}=synthetic-session"
    sent = []
    req._send = lambda *args: sent.append(args)
    req.do_GET()
    assert sent[0][0] == 200
    payload = json.loads(sent[0][1])
    assert payload["authenticated"] if "authenticated" in payload else payload["user"]["staff_id"] == 7
    assert payload["csrf"] == writable.browser_csrf


def test_build_hash_changes_when_html_css_or_js_changes(monkeypatch):
    import local_chat_assets
    base = {"": (b"<html>1</html>", b""), "workspace.css": (b"body{}", b""), "workspace.js": (b"1;", b"")}
    monkeypatch.setattr(local_chat_assets, "resident_page", lambda: base)
    h0 = local_chat_assets.build_hash()
    for key, val in (("", b"<html>2</html>"), ("workspace.css", b"body{color:red}"), ("workspace.js", b"2;")):
        mutated = {**base, key: (val, b"")}
        monkeypatch.setattr(local_chat_assets, "resident_page", lambda m=mutated: m)
        assert local_chat_assets.build_hash() != h0


def test_health_watch_local_chat_status_integration(tmp_path):
    import health_watch
    obs = {"status": "ok", "state_reasons": []}
    # Absent file: no warning in environments without care-board
    health_watch._apply_local_chat(obs, str(tmp_path), now=1000.0)
    assert obs["status"] == "ok" and obs["state_reasons"] == []
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    status_file = data_dir / "local_chat_status.json"
    status_file.write_text(json.dumps({
        "version": 1,
        # Only a fresh heartbeat makes the recorded states current evidence.
        "heartbeat_at": 995.0,
        "tls": {"state": "renewal_failed", "last_error": "certificate_unavailable"},
        "patient_import": {"state": "unavailable", "consecutive_failures": 3, "failing_since": 600.0},
    }))
    health_watch._apply_local_chat(obs, str(tmp_path), now=1000.0)
    assert obs["status"] == "degraded"
    assert "local_chat_tls_renewal_failed" in obs["state_reasons"]
    assert "local_chat_patient_import_failed" in obs["state_reasons"]
