"""Synthetic contracts for the opt-in macOS transport. No Tailscale, DNS, live interfaces or staff data."""
from dataclasses import replace
from email.message import Message
import json
import socket
from types import SimpleNamespace

import pytest

import mcs_local_chat as chat
import tailnet_client as client
import tailnet_https as tls

HOST = "demo.example-tailnet.ts.net"
LOGIN = "staff@example.invalid"
V4, V6 = "100.99.7.1", "fd7a:115c:a1e0::1"
LOCAL = client.Device(HOST, LOGIN, 17, "node-a", (V4, V6), 12)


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
    local = replace(LOCAL, peers=frozenset({(peer, "node-b", "synthetic-key")}))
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


def test_direct_authentication_refuses_headers_wrong_origin_or_unverified_socket(monkeypatch):
    server = SimpleNamespace(tailnet_host=HOST, server_port=0, https_identity=LOCAL.identity,
                             viewer_login=LOGIN, read_only=True, access_log_dir=None)
    monkeypatch.setattr(chat.hc, "session_user", lambda *a: None)
    authority = f"{HOST}:8443"

    def status(extra=(), login=LOGIN, host=authority, path="/api/session"):
        req = chat.ChatHandler.__new__(chat.ChatHandler)
        req.server, req.path, req.headers = server, path, Message()
        req.verified_login, req.serve_peer = login, False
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
    with pytest.raises(ValueError):
        tls.Gateway("stub", server, LOCAL, None)
