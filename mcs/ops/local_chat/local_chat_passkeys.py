"""Same-origin passkey ceremonies on a verified, approved direct-TLS device only."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import secrets
import sqlite3
import threading
import time

import homecare_devices as devices
import homecare_passkeys as keys
import homecare_sessions as sessions
import homecare_store
import local_chat_homecare as hc
import local_chat_webauthn as webauthn

BEGIN, FINISH = "api/hc/passkey.begin", "api/hc/passkey.finish"
ROUTES = frozenset({BEGIN, FINISH})
ACTIVITY = "api/hc/session.activity"
# Only the server-side phase is recorded. Never log request data or an exception.
_DENIAL_KIND = {BEGIN: "passkey_begin_failed", FINISH: "passkey_finish_failed", ACTIVITY: "session_activity_failed"}
_COOKIE = "__Host-mcs_ceremony"
_TTL = 120
_LIMIT = 256
_PER_DEVICE = 8


@dataclass(frozen=True, repr=False)
class Ceremony:
    challenge: str
    expires: float
    device_key: str
    policy: devices.Policy
    staff_id: int | None = None
    handle: str | None = None
    invitation: str | None = None
    session: bytes | None = None


class Ceremonies:
    """One in-flight exchange per browser. Bounded, single-use and discarded on restart."""
    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()

    def begin(self, exchange, previous):
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.pending.pop(previous, None)
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v.expires > now}
            if (len(self.pending) >= _LIMIT or
                    sum(item.device_key == exchange.device_key for item in self.pending.values()) >= _PER_DEVICE):
                raise ValueError("passkey_busy")
            self.pending[token] = exchange
        return token

    def take(self, token, peer, policy):
        with self.lock:
            exchange = self.pending.pop(token, None)
        if (not exchange or exchange.expires <= time.monotonic() or exchange.device_key != peer.key
                or exchange.policy != policy):
            raise ValueError("passkey_expired")
        return exchange


def _ceremony_cookie(handler):
    values = [part.strip().partition("=")[2] for header in handler.headers.get_all("Cookie", [])
              for part in header.split(";") if part.strip().partition("=")[0] == _COOKIE]
    return values[0] if len(values) == 1 else None


def _begin(db, handler, policy, body, cookie):
    action = body.get("action")
    # A stale login page may now send a valid personal session with this same-origin POST.
    # Do not start a ceremony, renew the cookie or treat it as a failed assertion.
    if action == "login" and handler.user is not None:
        if policy.mode != "personal" or handler.user["staff_id"] != policy.staff_id:
            raise ValueError("passkey_invalid")
        handler._error(403, "screen_changed")
        return
    server, peer = handler.server, handler.verified_peer
    rp = server.tailnet_host
    challenge = secrets.token_urlsafe(32)
    opts = {"challenge": challenge, "timeout": _TTL * 1000}
    info = {}
    if policy.shared:
        opts["hints"] = ["hybrid", "security-key"]
    if action == "login":
        # Discoverable credentials avoid exposing a list of staff members or credential IDs.
        opts.update(rpId=rp, userVerification="required")
    elif action == "register":
        invitation = None
        if policy.shared:
            token = body.get("code")
            if handler.user or not isinstance(token, str) or not 1 <= len(token) <= 128:
                raise ValueError("enrollment_invalid")
            invitation = hashlib.sha256(token.encode()).hexdigest()
        elif not handler.user or not handler._csrf_ok():
            raise ValueError("passkey_invalid")
        staff_id = keys.registration_member(db, peer, policy, cookie, invitation)
        handle = keys.for_member(db, staff_id, rp)
        info = {"staff_id": staff_id, "handle": handle, "invitation": invitation,
                "session": None if policy.shared else hashlib.sha256(cookie.encode()).digest()}
        select = {"residentKey": "required", "requireResidentKey": True, "userVerification": "required"}
        if policy.shared:
            select["authenticatorAttachment"] = "cross-platform"
        label = f"ケアボード 職員 {staff_id}"
        opts.update(rp={"id": rp, "name": "ケアボード"}, user={"id": handle, "name": label, "displayName": label},
                    pubKeyCredParams=[{"type": "public-key", "alg": -7}],
                    excludeCredentials=keys.exclusions(db, staff_id, rp),
                    authenticatorSelection=select, attestation="none")
    else:
        raise ValueError("passkey_invalid")
    exchange = Ceremony(challenge, time.monotonic() + _TTL, peer.key, policy, **info)
    token = server.ceremonies.begin(exchange, _ceremony_cookie(handler))
    header = f"{_COOKIE}={token}; Path=/; Max-Age={_TTL}; HttpOnly; Secure; SameSite=Strict"
    handler._json(200, {"publicKey": opts}, (("Set-Cookie", header),))


def _finish(db, handler, policy, body, cookie):
    server, peer = handler.server, handler.verified_peer
    exchange = server.ceremonies.take(_ceremony_cookie(handler), peer, policy)
    rp = server.tailnet_host
    response = body.get("credential")
    if not isinstance(response, dict):
        raise ValueError("passkey_invalid")
    # On a shared workstation require an external authenticator in the browser UI.
    # This is a convenience/safety constraint, not a claim of hardware attestation.
    if policy.shared and response.get("attachment") != "cross-platform":
        raise ValueError("passkey_external")
    args = response, exchange.challenge, server.url.rstrip("/"), rp
    if exchange.staff_id is not None:
        if exchange.session and (not cookie or hashlib.sha256(cookie.encode()).digest() != exchange.session
                                 or not handler._csrf_ok()):
            raise ValueError("passkey_invalid")
        if policy.shared and handler.user:
            raise ValueError("passkey_invalid")
        key = webauthn.register(*args)
        keys.register(db, peer, policy, cookie, exchange.invitation, exchange.staff_id, rp, exchange.handle, key)
        # A registration response is not an assertion. In particular, do not sign in a shared PC.
        handler._json(200, {"ok": True, "registered": True})
    else:
        if handler.user:
            raise ValueError("passkey_invalid")
        stored = keys.credential(db, webauthn.credential_hash(response), rp)
        count = webauthn.authenticate(*args, stored)
        session, staff_id = keys.authenticate(db, peer, policy, stored, count, response["id"])
        keep = not policy.shared and body.get("remember") is True
        headers = [("Set-Cookie", hc.session_header(session, remember=keep))]
        if policy.shared:
            headers.append(("Set-Cookie", hc.shared_unlock_header(session)))
        handler._json(200, {"ok": True, "user": {"staff_id": staff_id}}, headers)


def handle(handler, route, body):
    """Host, Origin, verified transport, request size and strict JSON were checked before dispatch."""
    peer, server = handler.verified_peer, handler.server
    if (not peer or not server.https_identity or server.read_only or not isinstance(body, dict)
            or handler.headers.get_all("Content-Type") != ["application/json"]):
        handler._error(403, "passkey_invalid")
        return
    cookie = hc.session_cookie(handler.headers.get("Cookie"))
    try:
        with closing(homecare_store.connect(server.homecare, server.homecare_registry.modules)) as db:
            policy = devices.policy(db, peer)
            if route == ACTIVITY:
                if not (policy.shared and handler.user and handler._csrf_ok()):
                    raise ValueError("passkey_invalid")
                user = sessions.resolve(db, cookie, peer.login, peer=peer, activity=True,
                                        delay_ms=body.get("delay_ms", 0))
                if not user or user["staff_id"] != handler.user["staff_id"]:
                    raise ValueError("passkey_invalid")
                handler._json(200, {"idle_seconds": user["idle_seconds"]})
            elif policy.mode == "new":
                raise ValueError("device_not_approved")
            elif route == BEGIN:
                _begin(db, handler, policy, body, cookie)
            elif route == FINISH:
                _finish(db, handler, policy, body, cookie)
            else:
                raise ValueError("passkey_invalid")
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        handler._denied(handler.login, _DENIAL_KIND.get(route, "passkey_failed"))
        known = {"device_not_approved", "passkey_expired", "passkey_busy", "passkey_recent_login", "passkey_limit",
                 "passkey_external", "enrollment_expired", "enrollment_invalid", "enrollment_login_mismatch"}
        handler._error(403, str(exc) if str(exc) in known else "passkey_invalid")
    except (sqlite3.Error, OSError, RuntimeError):
        handler._error(503, "passkey_unavailable")
