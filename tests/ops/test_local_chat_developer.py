"""The update-only sign-in opens its own page and nothing that shows a patient. Synthetic nodes and logins only."""
from dataclasses import replace
from email.message import Message
import io
import json
import time
from types import SimpleNamespace

import pytest

import homecare_catalog
import homecare_developers
import homecare_store
import mcs_local_chat as chat
import mcs_util
import tailnet_client as client
import update_discovery

HOST = "demo.example-tailnet.ts.net"
AUTHORITY = f"{HOST}:8443"
OWNER, DEV = "owner@example.invalid", "dev@example.invalid"
LOCAL = client.Device(HOST, OWNER, 17, "node-a", ("100.99.7.1", "fd7a:115c:a1e0::1"), 12)
OWNER_PEER = LOCAL.identify(LOCAL.self_node)
DEV_PEER = replace(OWNER_PEER, key="d" * 64, owner="e" * 64, login=DEV, personal_owner=False)


@pytest.fixture
def board(tmp_path, monkeypatch):
    """A writable direct-TLS care board with a real, empty home-care ledger and one registered developer."""
    registry = homecare_catalog.registry(["pharmacy"])
    path = tmp_path / "homecare.db"
    homecare_store.connect(path, registry.modules).close()
    cfg = {"update": {"mode": "notify", "developers": [{"actor": f"tailscale:{DEV}"}]}}
    monkeypatch.setattr(mcs_util, "load_config", lambda *_a: cfg)
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: cfg)
    monkeypatch.setattr(update_discovery, "current_version", lambda **_k: ("v1.5.2", "a" * 40))
    server = SimpleNamespace(tailnet_host=HOST, server_port=0, https_identity=LOCAL.identity, viewer_login=OWNER,
                             read_only=False, access_log_dir=None, csrf="synthetic-csrf", allowed=None,
                             homecare=path, homecare_registry=registry)

    def request(route, body=None, *, peer=DEV_PEER, cookie=None, csrf=None, site="same-origin", headers=()):
        req = chat.ChatHandler.__new__(chat.ChatHandler)
        req.server, req.path, req.headers = server, "/" + route, Message()
        req.command = "GET" if body is None else "POST"
        req.verified_peer, req.serve_peer = peer, False
        raw = b"" if body is None else json.dumps(body).encode()
        req.rfile = io.BytesIO(raw)
        for name, value in (("Host", AUTHORITY), ("Origin", "https://" + AUTHORITY if body is not None else None),
                            ("Sec-Fetch-Site", site), ("Cookie", cookie), ("X-MCS-CSRF", csrf),
                            ("Content-Type", "application/json" if body is not None else None),
                            ("Content-Length", str(len(raw)) if body is not None else None)):
            if value is not None:
                req.headers[name] = value
        for name, value in headers:
            req.headers[name] = value
        sent = []
        req._send = lambda *args, **_headers: sent.append(args)
        (req.do_GET if body is None else req.do_POST)()
        status, data, *_rest = [*sent[0], b""]
        return status, data, sent[0]

    def link(login=DEV):
        with homecare_store.connect(path, registry.modules) as db:
            return homecare_developers.issue_link(db, login)
    return SimpleNamespace(request=request, link=link, cfg=cfg, path=path, registry=registry, server=server)


def _enter(board):
    status, _data, sent = board.request("api/developer/enroll", {"token": board.link()})
    assert status == 200
    cookie = dict(sent[3])["Set-Cookie"]
    assert cookie.startswith(local := "__Host-mcs_developer_session=") and "HttpOnly; Secure; SameSite=Strict" in cookie
    return local + cookie[len(local):].split(";")[0]


def test_a_developer_signs_in_once_per_link_and_sees_only_the_version(board):
    status, data, _ = board.request("api/developer/session")
    assert status == 200 and json.loads(data) == {"signed_in": False, "staff": False, "login": DEV}
    cookie = _enter(board)
    session = json.loads(board.request("api/developer/session", cookie=cookie)[1])
    assert session["signed_in"] is True and session["version"] == "v1.5.2"
    assert board.request("api/developer/signout", {}, cookie=cookie)[0] == 403          # no CSRF token
    assert board.request("api/developer/signout", {}, cookie=cookie, csrf=session["csrf"])[0] == 200
    assert json.loads(board.request("api/developer/session", cookie=cookie)[1])["signed_in"] is False


@pytest.mark.parametrize("route", [
    "", "api/patients", "api/search-all?q=x", "api/hc/patients", "api/hc/notifications", "api/ops/system.status",
    "api/ops/model.runs", "api/ops/requests-all", "api/mcs-attachment?id=1", "app.js", "workspace.js", "api/hc/file?id=1"])
def test_a_developer_session_opens_no_patient_screen_search_or_notification(board, route):
    cookie = _enter(board)
    for name in (cookie, cookie.replace("__Host-mcs_developer_session", chat.hc.SESSION_COOKIE)):
        assert board.request(route, cookie=name)[0] == 403


def test_every_developer_route_reads_the_registration_again(board):
    cookie = _enter(board)
    board.cfg["update"]["developers"] = []
    for route in ("developer", "developer.js", "api/developer/session"):
        assert board.request(route, cookie=cookie)[0] == 403
    assert board.request("api/developer/enroll", {"token": board.link()})[0] == 403


@pytest.mark.parametrize("problem", ["settings", "providers", "staff"])
def test_unreadable_registration_denies_access_without_reporting_removal(board, monkeypatch, problem):
    cookie = _enter(board)
    session = json.loads(board.request("api/developer/session", cookie=cookie)[1])

    def unavailable():
        if problem == "providers":
            raise mcs_util.ProviderSettingsUnreadable("synthetic")
        return mcs_util.UnreadableConfig()

    with monkeypatch.context() as patch:
        if problem == "staff":
            patch.setitem(board.cfg["update"]["developers"][0], "staff_id", 1)
            patch.setattr(board.server, "homecare", board.path.with_name("missing.db"))
        else:
            patch.setattr(mcs_util, "load_config_marked", unavailable)
            patch.setattr(mcs_util, "load_config", unavailable if problem == "providers" else lambda: {})
        for route, body in [("developer", None), ("api/developer/session", None), ("api/developer/update", None),
                            ("api/developer/update/confirm", {}), ("api/developer/signout", {})]:
            status, data, _ = board.request(route, body, cookie=cookie, csrf=session["csrf"])
            assert status == 503 and json.loads(data) == {"error": "developer_unverified"}
    assert json.loads(board.request("api/developer/session", cookie=cookie)[1]) == session
    board.cfg["update"]["developers"].clear()
    status, data, _ = board.request("api/developer/session", cookie=cookie)
    assert status == 403 and json.loads(data) == {"error": "developer_not_registered"}


def test_a_new_registration_does_not_resume_an_earlier_sign_in_or_link(board, monkeypatch):
    # Removal committed in the configuration, but clearing the ledger was interrupted.
    now = 1000.0
    monkeypatch.setattr(homecare_developers, "time", SimpleNamespace(time=lambda: now))
    cookie, token = _enter(board), board.link()
    board.cfg["update"]["developers"] = []
    assert board.request("api/developer/session", cookie=cookie)[0] == 403
    now += 5
    board.cfg["update"]["developers"] = [{"actor": f"tailscale:{DEV}", "registered_at": now}]
    assert json.loads(board.request("api/developer/session", cookie=cookie)[1])["signed_in"] is False
    status, data, _ = board.request("api/developer/enroll", {"token": token})
    assert status == 403 and json.loads(data)["error"] == "enrollment_invalid"
    fresh = _enter(board)
    assert json.loads(board.request("api/developer/session", cookie=fresh)[1])["signed_in"] is True


def test_a_link_serves_only_its_login_device_and_lifetime(board):
    raw = board.link("someone@example.invalid")
    status, data, _ = board.request("api/developer/enroll", {"token": raw})
    assert status == 403 and json.loads(data)["error"] == "enrollment_login_mismatch"
    first, second = board.link(), board.link()
    assert board.request("api/developer/enroll", {"token": first})[0] == 403             # replaced by the second
    assert board.request("api/developer/enroll", {"token": second})[0] == 200
    assert board.request("api/developer/enroll", {"token": second})[0] == 403            # single use
    cookie = _enter(board)
    other = replace(DEV_PEER, key="synthetic-other-node")
    assert json.loads(board.request("api/developer/session", cookie=cookie, peer=other)[1])["signed_in"] is False
    with homecare_store.connect(board.path, board.registry.modules) as db:
        token = homecare_developers.issue_link(db, DEV, now=time.time() - homecare_developers.LINK_TTL - 1)
        with pytest.raises(ValueError, match="enrollment_expired"):
            homecare_developers.redeem(db, token, DEV)


@pytest.mark.parametrize("mode", ["shared", "revoked"])
def test_a_shared_or_revoked_device_never_becomes_a_developer(board, mode):
    with homecare_store.connect(board.path, board.registry.modules) as db:
        db.execute("INSERT INTO staff_devices(device_key,owner_key,label,mode,staff_id,changed_at) VALUES(?,?,?,?,NULL,0)",
                   (DEV_PEER.key, DEV_PEER.owner, "synthetic", mode))
    status, data, _ = board.request("api/developer/enroll", {"token": board.link()})
    assert status == 403 and json.loads(data)["error"] == "device_not_approved"


def test_a_staff_developer_uses_the_staff_session_and_cannot_redeem_a_link(board, monkeypatch):
    with homecare_store.connect(board.path, board.registry.modules) as db:
        db.execute("INSERT INTO staff(name,tailscale_login,admin,active,version,created_at,updated_at)"
                   " VALUES('合成 開発',?,0,1,1,0,0)", (DEV,))
    board.cfg["update"]["developers"] = [{"actor": f"tailscale:{DEV}", "staff_id": 1}]
    policy = chat.hc.homecare_devices.Policy("personal", 1, 1)
    who = {"staff_id": 1, "name": "合成 開発"}
    monkeypatch.setattr(chat.hc, "direct_session", lambda *_a, **_k: (policy, who))
    cookie = f"{chat.hc.SESSION_COOKIE}=synthetic"
    assert json.loads(board.request("api/developer/session", cookie=cookie)[1])["signed_in"] is True
    assert board.request("api/developer/enroll", {"token": board.link()}, cookie=cookie)[0] == 403
    who["staff_id"] = 2
    assert json.loads(board.request("api/developer/session", cookie=cookie)[1])["signed_in"] is False
    who["staff_id"], policy = 1, chat.hc.homecare_devices.Policy("shared", None, 1)
    assert json.loads(board.request("api/developer/session", cookie=cookie)[1])["signed_in"] is False


def test_cross_site_requests_reach_only_the_static_page(board):
    assert board.request("api/developer/session", site="cross-site")[0] == 403
    assert board.request("api/developer/enroll", {"token": "x"}, site="cross-site")[0] == 403


def test_the_read_only_viewer_has_no_developer_page(board):
    board.server.read_only, board.server.https_identity = True, None
    assert board.request("developer")[0] == 403 or board.request("developer")[0] == 404
