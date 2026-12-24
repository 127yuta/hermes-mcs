"""登録した開発者だけの入口（/developer）。ここにある経路のほかは、開発者のセッションでは何も開けない。

A developer session is a separate cookie that no other route reads, so the patient screens, searches and
notifications stay behind the staff session. Every answer re-reads the registration in config.json."""
from contextlib import closing
import hashlib
import hmac
import os
import sqlite3

import homecare_developers
import homecare_staff_login
import homecare_store
import local_chat_update
import local_chat_homecare as hc
import mcs_util
import update_developers
import update_discovery
from local_chat_assets import ASSETS, PAGE_SCRIPTS

COOKIE = "__Host-mcs_developer_session"
PAGE = "developer"
# The two shared scripts get names of their own: under the staff page's names they would need its session.
FILES = {PAGE: ("developer.html", "text/html; charset=utf-8"),
         **{name: (source, "text/javascript; charset=utf-8") for name, source in PAGE_SCRIPTS["developer.html"]},
         "developer.css": ("developer.css", "text/css; charset=utf-8")}


def _cookie(handler):
    found = [value for name, _, value in (part.strip().partition("=")
                                          for part in (handler._cookie_header() or "").split(";")) if name == COOKIE]
    return found[0] if len(found) == 1 and found[0] else None


def _set_cookie(value, age):
    return (("Set-Cookie", f"{COOKIE}={value}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={age}"),)


def _ledger(server):
    return closing(homecare_store.connect(server.homecare, server.homecare_registry.modules))


def registration(handler):
    """None only for a known refusal. A failed read must not end the session."""
    return update_developers.registration(
        update_developers.require_approval_config(), f"tailscale:{handler.login}",
        login_of=lambda staff_id: homecare_staff_login.verified_staff_login(staff_id, handler.server.homecare))


def _session(handler, entry):
    """The browser session that proves ``entry`` here: the staff member's own, or an update-only one."""
    server, peer = handler.server, handler.verified_peer
    if entry.get("staff_id") is None:
        raw = _cookie(handler)
        with _ledger(server) as db:
            if raw and homecare_developers.active(db, raw, handler.login, peer=peer,
                                                  registered_at=entry.get("registered_at", 0)):
                return raw
            return None
    header = handler._cookie_header()
    raw = hc.session_cookie(header)
    if peer:
        try:
            policy, user = hc.direct_session(server, header, peer)
        except ValueError:
            return None
        if policy.shared:
            return None
    else:
        user = hc.session_user(server, raw, handler.login)
    return raw if user and user["staff_id"] == entry["staff_id"] else None


def _csrf(handler, session):
    scope = f"hermes-mcs/developer/v1/{handler.login}/{hashlib.sha256(session.encode()).hexdigest()}"
    return hmac.digest(handler.server.csrf.encode(), scope.encode(), "sha256").hex()


def _csrf_ok(handler, session):
    values = handler.headers.get_all("X-MCS-CSRF") or []
    return len(values) == 1 and hmac.compare_digest(values[0].encode(), _csrf(handler, session).encode())


def _enroll(handler, body, entry):
    if not isinstance(body, dict) or not isinstance(body.get("token"), str):
        handler._error(400, "bad_request")
        return
    try:
        with _ledger(handler.server) as db:
            session = homecare_developers.redeem(db, body["token"], handler.login, peer=handler.verified_peer,
                                                 registered_at=entry.get("registered_at", 0))
    except ValueError as error:
        handler._denied(handler.login, "enrollment_failed")
        handler._error(403, str(error))
        return
    handler._send(200, b'{"ok": true}', "application/json", _set_cookie(session, homecare_developers.SESSION_TTL))


def _sign_out(handler, session):
    with _ledger(handler.server) as db:
        homecare_developers.sign_out(db, session)
    handler._send(200, b'{"ok": true}', "application/json", _set_cookie("", 0))


def _status(handler, entry, session):
    answer = {"signed_in": session is not None, "staff": entry.get("staff_id") is not None, "login": handler.login}
    if session is not None:
        answer.update(csrf=_csrf(handler, session),
                      version=update_discovery.current_version(checkout=mcs_util.REPO, environment=os.environ)[0])
    # Never compressed: the answer carries a per-session secret.
    handler._json(200, answer, compress=False)


def owns(route) -> bool:
    return route in FILES or route.startswith("api/developer/")


def handle(handler, route, *, write):
    """Answer one developer route. The caller verified the transport, the login and the page's origin."""
    server = handler.server
    if server.homecare is None or getattr(server, "read_only", False):
        handler._send(404)
        return
    try:
        entry = registration(handler)
        if entry is None:
            handler._denied(handler.login, update_developers.NOT_REGISTERED, route)
            handler._error(403, update_developers.NOT_REGISTERED)
            return
        if route in FILES and not write:
            name, mime = FILES[route]
            handler._send(200, (ASSETS / name).read_bytes(), mime)
            return
        if route == "api/developer/session" and not write:
            _status(handler, entry, _session(handler, entry))
            return
        if not write and route == local_chat_update.READ or write and route in local_chat_update.WRITES:
            session = _session(handler, entry)
            if session is None or write and not _csrf_ok(handler, session):
                handler._send(403)
            elif not write:
                local_chat_update.read(handler, _csrf(handler, session))
            elif handler.headers.get_all("Content-Type") != ["application/json"]:
                handler._send(403)
            elif (body := handler.read_json()) is not None:
                local_chat_update.WRITES[route](handler, body)
            return
        if not write or route not in ("api/developer/enroll", "api/developer/signout"):
            handler._send(404)
            return
        body = handler.read_json()
        if body is None:
            return
        if handler.headers.get_all("Content-Type") != ["application/json"]:
            handler._send(403)
        elif route == "api/developer/enroll":
            if entry.get("staff_id") is not None:
                handler._error(403, "enrollment_invalid")
            else:
                _enroll(handler, body, entry)
        else:
            session = _session(handler, entry)
            if session is None or entry.get("staff_id") is not None or not _csrf_ok(handler, session):
                handler._send(403)
            else:
                _sign_out(handler, session)
    except update_developers.RegistrationUnverified:
        handler._error(503, update_developers.UNVERIFIED)
    except (OSError, sqlite3.Error, RuntimeError, update_discovery.DiscoveryError):
        handler._error(503, "storage_unavailable")
