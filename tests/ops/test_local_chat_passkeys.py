"""Synthetic WebAuthn and device lifecycle through the real resident request handlers and migrations."""
import argparse
import base64
from contextlib import redirect_stdout
from dataclasses import replace
from email.message import Message
from hashlib import sha256
import io
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homecare_catalog
import homecare_devices as devices
import homecare_modules
import homecare_sessions as sessions
import homecare_store as store
import local_chat_passkeys as auth
import local_chat_webauthn as webauthn
import mcs_local_chat as chat
import remote_access_setup as setup
import tailnet_client as client

RP = "test.example-tailnet.ts.net"
ORIGIN = f"https://{RP}:8443"
OWNER = "owner@example.invalid"
NODE = client.Node("pc.example-tailnet.ts.net", "device@example.invalid", 2, "node-2", "test-key", ("100.99.7.9",))
SERVER = client.Device(RP, OWNER, 1, "node-1", ("100.99.7.8",), 5, frozenset({NODE}))
PERSONAL, SHARED = SERVER.identify(SERVER.self_node), SERVER.identify(NODE)
BEGIN, FINISH = ("/api/hc/passkey." + name for name in ("begin", "finish"))


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def openssl(*args, data=b""):
    return subprocess.run(["/usr/bin/openssl", *args], check=True, capture_output=True, input=data,
                          env={"OPENSSL_CONF": "/dev/null", "LC_ALL": "C"}).stdout


class Authenticator:
    """Generate ephemeral test-only P-256 keys and authenticator data, independent of the verifier."""
    def __init__(self, tmp):
        self.path = tmp / secrets.token_hex(8)
        self.path.write_bytes(openssl("ecparam", "-genkey", "-name", "prime256v1", "-noout"))
        self.point = openssl("ec", "-pubout", "-outform", "DER", "-in", str(self.path))[-65:]
        self.raw_id = secrets.token_bytes(32)
        self.handle = None

    def respond(self, options, *, origin=ORIGIN, flags=5, rp=RP, count=0, **changes):
        create = "user" in options
        data = {"type": "webauthn.create" if create else "webauthn.get", "challenge": options["challenge"],
                "origin": origin, "crossOrigin": False, **changes}
        raw = json.dumps(data).encode()
        result = {"id": b64(self.raw_id), "type": "public-key", "clientDataJSON": b64(raw),
                  "attachment": "cross-platform"}
        header = sha256(rp.encode()).digest() + bytes([flags | (64 if create else 0)]) + count.to_bytes(4, "big")
        if create:
            self.handle = options["user"]["id"]
            cose = b"\xa5\x01\x02\x03\x26\x20\x01\x21\x58\x20" + self.point[1:33] + b"\x22\x58\x20" + self.point[33:]
            auth_data = header + bytes(16) + b"\x00\x20" + self.raw_id + cose
            obj = b"\xa3\x63fmtdnone\x67attStmt\xa0\x68authData\x58" + bytes([len(auth_data)]) + auth_data
            result["attestationObject"] = b64(obj)
        else:
            sig = openssl("dgst", "-sha256", "-sign", str(self.path), data=header + sha256(raw).digest())
            result.update(authenticatorData=b64(header), signature=b64(sig), userHandle=self.handle)
        return result


class Browser:
    def __init__(self, server, peer):
        self.server, self.peer, self.cookies = server, peer, {}

    def request(self, path, body=None, *, csrf=None, origin=ORIGIN, expect=200, extra=()):
        handler = chat.ChatHandler.__new__(chat.ChatHandler)
        handler.server, handler.path = self.server, path
        handler.verified_peer, handler.serve_peer = self.peer, False
        handler.headers = Message()
        handler.headers["Host"] = ORIGIN[8:]
        handler.headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if csrf:
            handler.headers["X-MCS-CSRF"] = csrf
        for key, value in extra:
            handler.headers[key] = value
        sent = []
        handler._send = lambda status, data=b"", mime="", headers=(): sent.append((status, data, mime, headers))
        if body is None:
            handler.do_GET()
        else:
            raw = json.dumps(body).encode()
            handler.rfile = io.BytesIO(raw)
            handler.headers["Origin"] = origin
            handler.headers["Content-Type"] = "application/json"
            handler.headers["Content-Length"] = str(len(raw))
            handler.do_POST()
        (status, data, mime, self.headers), = sent
        if status != expect:
            raise AssertionError(f"{path}: expected {expect}, received {status}")
        for key, value in self.headers:
            if key == "Set-Cookie":
                name, token = value.partition(";")[0].split("=", 1)
                self.cookies[name] = token
        return json.loads(data) if mime.startswith("application/json") else data

    def login(self, key, *, expect=200, remember=False, **kwargs):
        options = self.request(BEGIN, {"action": "login"})["publicKey"]
        return self.request(FINISH, {"credential": key.respond(options, **kwargs), "remember": remember}, expect=expect)


class PeerTests(unittest.TestCase):
    def test_other_account_must_match_the_live_tailnet_and_is_never_the_owner_probe(self):
        ip = NODE.ips[0]
        row = {"DNSName": NODE.name + ".", "UserID": NODE.user_id, "ID": NODE.node_id,
               "PublicKey": NODE.public_key, "TailscaleIPs": [ip]}
        owner = {"ID": NODE.user_id, "LoginName": NODE.login.upper()}

        def candidates(**change):
            data = {"Peer": {"pc": row | change}, "User": {str(NODE.user_id): owner}}
            return client._members(data, "example-tailnet.ts.net")

        self.assertEqual(candidates(), SERVER.peers)
        for change in ({"Tags": ["tag:test"]}, {"ShareeNode": True}, {"Sharer": 1}, {"Expired": True},
                       {"MachineAuthorized": False}, {"DNSName": "pc.outside.ts.net."}, {"UserID": 7},
                       {"UnsignedPeerAPIOnly": True}, {"TailscaleIPs": ["127.0.0.1"]}):
            self.assertFalse(candidates(**change))
        node = {"Name": NODE.name + ".", "User": NODE.user_id, "StableID": NODE.node_id,
                "Key": NODE.public_key, "Addresses": [ip + "/32"]}
        endpoint = ip, 9333
        with patch.object(client, "run") as lookup:
            def answer(update=None, user=owner):
                lookup.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(
                    {"Node": node | (update or {}), "UserProfile": user}))
            answer()
            self.assertEqual(client.verified_peer("stub", SERVER, endpoint), SHARED)
            self.assertFalse(SHARED.personal_owner)
            self.assertIsNone(client.peer_login("stub", SERVER, endpoint))
            self.assertEqual(SERVER.named_peer("pc"), SHARED)
            for change in ({"User": 1}, {"Key": "different"}, {"StableID": "renamed"}, {"Tags": ["tag:test"]},
                           {"Sharer": 1}, {"ShareeNode": True}, {"Addresses": [ip + "/24"]}):
                answer(change)
                self.assertIsNone(client.verified_peer("stub", SERVER, endpoint))
            answer(user={"ID": NODE.user_id, "LoginName": OWNER})
            self.assertIsNone(client.verified_peer("stub", SERVER, endpoint))
            answer()
            duplicate = replace(NODE, node_id="new", name="duplicate.example-tailnet.ts.net")
            self.assertIsNone(client.verified_peer("stub", replace(SERVER, peers={NODE, duplicate}), endpoint))
        # Key/IP rotation preserves an approval only for the same stable node and owner.
        self.assertEqual(SERVER.identify(replace(NODE, public_key="new", ips=("100.99.7.11",))), SHARED)
        self.assertNotEqual(SERVER.identify(replace(NODE, user_id=3)).owner, SHARED.owner)


class PasskeyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.path = self.root / "synthetic.db"
        self.registry = homecare_catalog.registry(["pharmacy"])
        self.db = store.connect(self.path, self.registry.modules)
        self.addCleanup(self.db.close)
        self.server = SimpleNamespace(https_identity=SERVER.identity, viewer_login=OWNER, server_port=0,
                                      homecare=self.path, homecare_registry=self.registry, allowed=None,
                                      tailnet_host=RP, url=ORIGIN + "/", read_only=False, csrf="synthetic",
                                      route_settings=None, snapshot=self.root / "demo.db", access_log_dir=None, ceremonies=auth.Ceremonies(),
                                      resume_marks={}, _resume_lock=threading.Lock())
        for module, attr in [(chat.local_chat_stamps, "available"), (chat.periodic_summary_view, "enabled")]:
            mock = patch.object(module, attr, return_value=False)
            mock.start()
            self.addCleanup(mock.stop)
        self.personal, self.shared = Browser(self.server, PERSONAL), Browser(self.server, SHARED)
        token = sessions.issue_enrollment(self.db, first_admin=True, login=OWNER)
        self.personal.request("/api/hc/enroll", {"token": token, "name": "合成 管理者"})
        self.db.execute("INSERT INTO staff(name,active,admin,version,created_at,updated_at) VALUES('合成 職員',1,0,1,1,1)")

    def pair(self, staff=2):
        devices.approve(self.db, SHARED, shared=True)
        return sessions.issue_enrollment(self.db, staff_id=staff, peer=SHARED)

    def register(self, browser, *, code=None):
        csrf = None if code else browser.request("/api/session")["csrf"]
        key = Authenticator(self.root)
        begin = browser.request(BEGIN, {"action": "register", "code": code}, csrf=csrf)["publicKey"]
        self.assertEqual(begin["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual(begin["authenticatorSelection"]["residentKey"], "required")
        self.assertEqual(begin["rp"]["id"], RP)
        self.assertEqual(begin["rp"]["name"], "ケアボード")
        self.assertRegex(begin["user"]["displayName"], r"^ケアボード 職員 [1-9][0-9]*$")
        answer = browser.request(FINISH, {"credential": key.respond(begin)}, csrf=csrf)
        self.assertEqual(answer, {"ok": True, "registered": True})
        return key

    def test_legacy_upgrade_and_service_restart_preserve_only_valid_sessions(self):
        folder = self.root / "old"
        folder.mkdir()
        core = homecare_modules.CORE
        for migration in sorted(core.migrations.glob("*.sql"))[:35]:
            shutil.copy(migration, folder)
        old = self.root / "old.db"
        db = store.connect(old, [replace(core, migrations=folder)])
        db.execute("INSERT INTO staff(name,tailscale_login,active,admin,version,created_at,updated_at) "
                   "VALUES('合成',?,1,1,1,1,1)", (OWNER,))
        end = time.time() + 600
        for token, expires, revoked in [("live", end, None), ("expired", 1, None), ("ended", end, 1)]:
            db.execute("INSERT INTO staff_sessions VALUES(?,1,?,1,?,NULL,?)",
                       (sha256(token.encode()).hexdigest(), OWNER, expires, revoked))
        db.close()
        db = store.connect(old, self.registry.modules)
        self.addCleanup(db.close)
        self.assertEqual(sessions.resolve(db, "live", OWNER, peer=PERSONAL)["staff_id"], 1)
        for cookie in ("expired", "ended"):
            self.assertIsNone(sessions.resolve(db, cookie, OWNER, peer=PERSONAL))
        self.assertIsNone(sessions.resolve(db, "live", OWNER, peer=replace(PERSONAL, key="0"*64)))
        self.assertIsNone(sessions.resolve(db, "live", OWNER, peer=PERSONAL, now=end))
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        before = self.personal.request("/api/session")
        self.server.csrf, self.server.ceremonies = "after restart", auth.Ceremonies()
        after = self.personal.request("/api/session")
        self.assertEqual(before["device"], after["device"])
        self.assertNotEqual(before["csrf"], after["csrf"])
        self.personal.request("/api/hc/meta", csrf=before["csrf"], expect=403)

    def test_the_marked_reopen_check_is_throttled_per_session_and_minute(self):
        # The plain session answer never carries the verdict nor records an attempt.
        self.assertNotIn("resume", self.personal.request("/api/session"))
        first = self.personal.request("/api/session?resume")
        self.assertIs(first["resume"], True)
        # A page the reopen bounce brings straight back is told to stay on the login form.
        self.assertIs(self.personal.request("/api/session?resume")["resume"], False)
        # Plain checks in between neither consume nor extend the window.
        self.assertNotIn("resume", self.personal.request("/api/session"))
        self.assertIs(self.personal.request("/api/session?resume")["resume"], False)
        # Once the minute has passed the session may reopen again, exactly once.
        key = next(iter(self.server.resume_marks))
        self.server.resume_marks[key] -= chat.RESUME_GAP_SECONDS
        self.assertIs(self.personal.request("/api/session?resume")["resume"], True)
        self.assertIs(self.personal.request("/api/session?resume")["resume"], False)

    def test_the_reopen_verdict_stays_off_shared_expired_and_unknown_sessions(self):
        # No session cookie at all: the pre-authentication answer carries no signal.
        self.assertNotIn("resume", Browser(self.server, PERSONAL).request("/api/session?resume"))
        # A shared browser never reopens without a sign-in, even with a live session.
        key = self.register(self.shared, code=self.pair())
        self.shared.login(key)
        state = self.shared.request("/api/session")
        self.assertEqual(state["device"]["mode"], "shared")
        self.assertEqual(state["user"]["staff_id"], 2)
        self.assertNotIn("resume", self.shared.request("/api/session?resume"))
        self.assertEqual(self.server.resume_marks, {})

    def test_approval_uses_owner_and_node_and_refuses_forwarded_headers(self):
        self.shared.request("/enroll", expect=403)
        self.shared.request("/api/session", expect=403)
        self.pair()
        self.assertIn(b'data-device="shared"', self.shared.request("/", expect=403))
        self.shared.request(BEGIN, {"action": "login"}, origin="https://wrong.invalid", expect=403)
        self.shared.request(BEGIN, {"action": "login"}, extra=[("X-Real-Ip", "test")], expect=403)
        self.shared.request(BEGIN, {"action": "login"}, extra=[("Content-Type", "text/plain")], expect=403)
        for peer in (replace(SHARED, owner="0"*64), replace(SHARED, key="0"*64)):
            Browser(self.server, peer).request("/enroll", expect=403)
        self.shared.request("/api/hc/patients", expect=403)
        self.shared.request("/workspace.js", expect=403)

    def test_personal_passkey_persists_and_is_scoped_to_approved_device(self):
        self.personal.request(BEGIN, {"action": "register"}, expect=403)
        self.assertFalse(self.personal.request("/api/session")["device"]["has_passkey"])
        key = self.register(self.personal)
        self.assertTrue(self.personal.request("/api/session")["device"]["has_passkey"])
        second = Browser(self.server, replace(PERSONAL, key="0"*64))
        second.request(BEGIN, {"action": "login"}, expect=403)
        self.server.ceremonies = auth.Ceremonies()
        self.personal.cookies.clear()
        self.personal.login(key, remember=True)
        self.assertIn("Max-Age=1209600", dict(self.personal.headers)["Set-Cookie"])
        other = Browser(self.server, SHARED)
        other.cookies = self.personal.cookies.copy()
        devices.approve(self.db, SHARED, shared=True)
        self.assertFalse(other.request("/api/session")["authenticated"])
        self.assertEqual(self.personal.request("/api/session")["user"]["staff_id"], 1)
        devices.revoke(self.db, PERSONAL.key)
        self.personal.request("/api/session", expect=403)
        devices.approve(self.db, PERSONAL, shared=False)
        self.assertFalse(self.personal.request("/api/session")["authenticated"])

    def test_refusal_audit_uses_the_fixed_phase_without_input_or_error_detail(self):
        tab = Browser(self.server, PERSONAL)
        with patch.object(chat.ChatHandler, "_denied") as denied:
            tab.request(BEGIN, {"action": "synthetic-invalid-action"}, expect=403)
            denied.assert_called_once_with(OWNER, "passkey_begin_failed")
            denied.reset_mock()
            tab.request(FINISH, {}, expect=403)
            denied.assert_called_once_with(OWNER, "passkey_finish_failed")
            denied.reset_mock()
            self.personal.request("/" + auth.ACTIVITY, {}, expect=403)
            denied.assert_called_once_with(OWNER, "session_activity_failed")

    def test_personal_login_form_with_a_live_session_does_not_start_or_renew_a_login(self):
        # A navigation can show the login page before same-origin requests include the cookie.
        tab = Browser(self.server, PERSONAL)
        self.assertIn(b'data-device="personal"', tab.request("/", expect=403, extra=[("Accept", "text/html")]))
        tab.cookies = self.personal.cookies.copy()
        before = tab.request("/api/session")["device"]
        expiry = self.db.execute("SELECT expires_at FROM staff_sessions").fetchall()
        with patch.object(chat.ChatHandler, "_denied") as denied:
            self.assertEqual(tab.request(BEGIN, {"action": "login"}, expect=403), {"error": "screen_changed"})
            denied.assert_not_called()
        self.assertFalse(tab.headers)
        self.assertFalse(self.server.ceremonies.pending)
        self.assertEqual(tab.request("/api/session")["device"], before)
        self.assertEqual(self.db.execute("SELECT expires_at FROM staff_sessions").fetchall(), expiry)
        self.assertIn(b"workspace.js", tab.request("/"))
        self.db.execute("UPDATE staff_sessions SET expires_at=1")
        self.assertIn(b'data-device="personal"', tab.request("/", expect=403, extra=[("Accept", "text/html")]))
        self.assertIn("publicKey", tab.request(BEGIN, {"action": "login"}))

    def test_registration_excludes_only_the_members_live_keys_and_backfills_old_ids(self):
        key = self.register(self.personal)
        self.register(self.shared, code=self.pair())
        csrf = self.personal.request("/api/session")["csrf"]

        def excluded():
            return self.personal.request(BEGIN, {"action": "register"}, csrf=csrf)["publicKey"]["excludeCredentials"]

        ids = [{"id": b64(key.raw_id), "type": "public-key"}]
        self.assertEqual(excluded(), ids)
        self.db.execute("UPDATE staff_passkeys SET credential_id=NULL WHERE staff_id=1")
        self.assertEqual(excluded(), [])
        self.personal.cookies.clear()
        public = self.personal.request(BEGIN, {"action": "login"})["publicKey"]
        self.assertNotIn("excludeCredentials", public)
        self.assertNotIn("allowCredentials", public)
        self.personal.request(FINISH, {"credential": key.respond(public)})
        csrf = self.personal.request("/api/session")["csrf"]
        self.assertEqual(excluded(), ids)
        self.db.execute("UPDATE staff_passkeys SET revoked_at=1 WHERE staff_id=1")
        token = self.pair(staff=1)
        opts = self.shared.request(BEGIN, {"action": "register", "code": token})["publicKey"]
        self.assertEqual(opts["excludeCredentials"], [])

    def test_pending_limit_is_per_device_and_expired_challenges_release_capacity(self):
        self.pair()
        body = {"action": "login"}
        for _ in range(auth._PER_DEVICE):
            Browser(self.server, SHARED).request(BEGIN, body)
        self.assertEqual(self.shared.request(BEGIN, body, expect=403)["error"], "passkey_busy")
        Browser(self.server, PERSONAL).request(BEGIN, body)
        with patch.object(auth.time, "monotonic", return_value=time.monotonic() + auth._TTL + 1):
            self.shared.request(BEGIN, body)
        self.assertEqual(len(self.server.ceremonies.pending), 1)

    def test_shared_switch_does_not_change_other_devices(self):
        first = self.register(self.shared, code=self.pair(1))
        second = self.register(self.shared, code=self.pair(2))
        self.shared.login(first, remember=True)
        self.assertTrue(all("Max-Age" not in value for _, value in self.shared.headers))
        self.assertEqual(self.shared.request(BEGIN, {"action": "login"}, expect=403), {"error": "passkey_invalid"})
        before = self.shared.request("/api/session")
        self.assertTrue(before["staff_admin"])
        self.assertLessEqual(before["device"]["idle_seconds"], 300)
        self.assertFalse(before["device"]["can_register"])
        self.shared.request("/" + auth.ACTIVITY, {}, expect=403)
        self.shared.request("/" + auth.ACTIVITY, {}, csrf=before["csrf"])
        other = Browser(self.server, SHARED)
        other.login(second)
        self.assertFalse(self.shared.request("/api/session")["authenticated"])
        after = other.request("/api/session")
        self.assertFalse(after["staff_admin"])
        self.assertEqual(after["user"]["staff_id"], 2)
        other.request("/api/hc/meta", csrf=before["csrf"], expect=403)
        self.assertTrue(self.personal.request("/api/session")["staff_admin"])
        other.request("/api/hc/session.signout", {}, csrf=after["csrf"])
        self.assertFalse(other.request("/api/session")["authenticated"])
        other.login(second)
        sessions.revoke_staff(self.db, 2)
        self.assertFalse(other.request("/api/session")["authenticated"])
        other.login(second, expect=403)

    def test_shared_actions_use_the_authenticated_member_and_full_reset_retires_pending_codes(self):
        other = self.register(self.shared, code=self.pair())
        unused = self.pair()
        self.shared.login(other)
        state = self.shared.request("/api/session")
        self.assertEqual(state["login"], "shared")
        action = "/api/hc/session.revoke_staff"
        payload = {"actor": 1, "staff_id": 2, "expected_version": 1}
        # A client-supplied administrator ID must have no effect on authorization.
        refused = self.shared.request(action, payload, csrf=state["csrf"], expect=403)
        self.assertEqual(refused["error"], "actor_mismatch")
        own = {key: value for key, value in payload.items() if key != "actor"}
        rejected = self.shared.request(action, own, csrf=state["csrf"], expect=400)
        self.assertEqual(rejected["error"], "admin_required")
        self.assertEqual(self.shared.request("/api/session")["user"]["staff_id"], 2)
        with patch.object(chat.access_log, "record") as record:
            def audited(handler, *args, **kwargs):
                self.assertTrue(handler._audit("view", "homecare.meta"))
                handler._json(200, {"ok": True})
            with patch.object(chat.hc, "handle", audited):
                self.shared.request("/api/hc/meta", csrf=state["csrf"])
            self.assertEqual(record.call_args.kwargs["actor"], "staff:2")
        admin = self.personal.request("/api/session")
        self.personal.request(action, payload, csrf=admin["csrf"])
        self.assertFalse(self.shared.request("/api/session")["authenticated"])
        self.shared.login(other, expect=403)
        self.shared.request(BEGIN, {"action": "register", "code": unused}, expect=403)
        self.assertTrue(self.personal.request("/api/session")["staff_admin"])

    def test_named_personal_device_and_change_to_shared_invalidate_prior_sessions_and_codes(self):
        with self.assertRaises(ValueError):
            devices.approve(self.db, SHARED, shared=False)
        self.db.execute("UPDATE staff SET tailscale_login=? WHERE staff_id=2", (SHARED.login,))
        devices.approve(self.db, SHARED, shared=False)
        with self.assertRaises(ValueError):
            sessions.issue_enrollment(self.db, staff_id=1, peer=SHARED)
        token = sessions.issue_enrollment(self.db, staff_id=2, peer=SHARED)
        self.shared.request("/api/hc/enroll", {"token": token})
        state = self.shared.request("/api/session")
        self.assertFalse(state["personal_viewer"])
        self.assertEqual(state["device"]["mode"], "personal")
        key = self.register(self.shared)
        self.shared.cookies.clear()
        self.shared.login(self.register(self.personal), expect=403)
        self.shared.login(key)
        outstanding = sessions.issue_enrollment(self.db, staff_id=2, peer=SHARED)
        devices.approve(self.db, SHARED, shared=True)
        self.assertFalse(self.shared.request("/api/session")["authenticated"])
        self.shared.request(BEGIN, {"action": "register", "code": outstanding}, expect=403)
        self.shared.login(key)
        self.assertEqual(self.shared.request("/api/session")["device"]["mode"], "shared")

    def test_reapproving_renamed_device_keeps_the_session_and_updates_the_operator_list(self):
        old = devices.policy(self.db, PERSONAL)
        renamed = replace(PERSONAL, label="renamed")
        devices.approve(self.db, renamed, shared=False)
        self.assertEqual(devices.policy(self.db, renamed), old)
        self.assertEqual([d["label"] for d in devices.list_devices(self.db)], ["renamed"])
        detail = devices.list_devices_detail(self.db)
        self.assertTrue(detail)
        self.assertTrue(all(len(row["device_key"]) == 16 and row["device_key"] != renamed.key for row in detail))
        self.assertEqual(self.personal.request("/api/session")["user"]["staff_id"], 1)

    def test_local_lock_rejects_even_a_live_session_when_signout_is_offline(self):
        key = self.register(self.shared, code=self.pair())
        self.shared.login(key)
        state = self.shared.request("/api/session")
        unlocked = self.shared.cookies.pop(chat.hc.UNLOCK_COOKIE)
        self.assertFalse(self.shared.request("/api/session")["authenticated"])
        self.shared.request("/api/hc/meta", csrf=state["csrf"], expect=403)
        self.shared.request("/api/hc/session.signout", {}, csrf=state["csrf"])
        self.shared.cookies[chat.hc.UNLOCK_COOKIE] = unlocked
        self.assertFalse(self.shared.request("/api/session")["authenticated"])
        self.shared.login(key)
        self.shared.cookies[chat.hc.UNLOCK_COOKIE] = unlocked
        self.assertFalse(self.shared.request("/api/session")["authenticated"])

    def test_idle_clock_ignores_polling_and_expired_sessions_cannot_extend_it(self):
        key = self.register(self.shared, code=self.pair())
        self.shared.login(key)
        def get():
            return self.db.execute("SELECT idle_deadline FROM staff_sessions WHERE staff_id=2").fetchone()[0]
        deadline = get()
        with patch.object(sessions.time, "time", return_value=deadline-1):
            for _ in range(2):
                state = self.shared.request("/api/session")
                self.assertEqual(state["device"]["idle_seconds"], 1)
            self.assertEqual(get(), deadline)
        with patch.object(sessions.time, "time", return_value=deadline):
            self.shared.request("/" + auth.ACTIVITY, {}, csrf=state["csrf"], expect=403)
            self.assertFalse(self.shared.request("/api/session")["authenticated"])

    def test_delayed_input_extends_only_from_last_action_and_never_beyond_eight_hours(self):
        key = self.register(self.shared, code=self.pair())
        self.shared.login(key)
        csrf = self.shared.request("/api/session")["csrf"]
        route = "/" + auth.ACTIVITY
        start, end, idle = self.db.execute(
            "SELECT created_at,expires_at,idle_deadline FROM staff_sessions WHERE staff_id=2").fetchone()
        self.assertEqual(end - start, 8 * 3600)
        self.assertEqual(idle - start, 300)
        with patch.object(sessions.time, "time", return_value=start + 10):
            for delay in (-1, 301000, True, "1"):
                self.shared.request(route, {"delay_ms": delay}, csrf=csrf, expect=403)
            self.assertEqual(self.shared.request(route, {"delay_ms": 9000}, csrf=csrf)["idle_seconds"], 291)
            self.assertEqual(self.shared.request("/api/session")["device"]["idle_seconds"], 291)
        self.db.execute("UPDATE staff_sessions SET idle_deadline=? WHERE staff_id=2", (end,))
        with patch.object(sessions.time, "time", return_value=end - 2):
            self.assertEqual(self.shared.request(route, {}, csrf=csrf)["idle_seconds"], 2)
        with patch.object(sessions.time, "time", return_value=end):
            self.shared.request(route, {}, csrf=csrf, expect=403)
            self.assertFalse(self.shared.request("/api/session")["authenticated"])

    def test_overlapping_activity_from_another_tab_never_shortens_the_idle_deadline(self):
        key = self.register(self.shared, code=self.pair())
        self.shared.login(key)
        raw = self.shared.cookies[chat.hc.SESSION_COOKIE]
        start = self.db.execute("SELECT created_at FROM staff_sessions WHERE staff_id=2").fetchone()[0]
        now = start + 10
        # The concurrent tab writes a later deadline after this resolve read its row but before its UPDATE.
        pushed = now + devices.SHARED_IDLE + 120
        original = sessions._load_session
        interposed = []
        def racing_load(db, digest, login, at):
            row = original(db, digest, login, at)
            if row is not None and row["idle_deadline"] is not None and not interposed:
                interposed.append(True)
                db.execute("UPDATE staff_sessions SET idle_deadline=? WHERE session_hash=?",
                           (pushed, row["session_hash"]))
            return row
        with patch.object(sessions.time, "time", return_value=now), \
                patch.object(sessions, "_load_session", racing_load):
            answer = sessions.resolve(self.db, raw, SHARED.login, peer=SHARED, activity=True, delay_ms=0)
        self.assertIsNotNone(answer)
        self.assertTrue(interposed, "the race hook must have fired")
        stored = self.db.execute("SELECT idle_deadline FROM staff_sessions WHERE staff_id=2").fetchone()[0]
        self.assertEqual(stored, pushed, "a stale overlapping write must not shorten the deadline")

    def test_invitation_cannot_be_redeemed_as_a_cookie_or_on_another_pc(self):
        token = self.pair()
        self.shared.request("/api/hc/enroll", {"token": token}, expect=403)
        self.personal.request("/api/hc/enroll", {"token": token}, expect=403)
        self.register(self.shared, code=token)
        self.shared.request(BEGIN, {"action": "register", "code": token}, expect=403)
        self.assertFalse(self.shared.request("/api/session")["authenticated"])

    def test_registration_requires_uv_and_fresh_consent_and_rejects_replay(self):
        token = self.pair()
        key = Authenticator(self.root)
        for flags in (0, 1, 4, 21):
            options = self.shared.request(BEGIN, {"action": "register", "code": token})["publicKey"]
            self.shared.request(FINISH, {"credential": key.respond(options, flags=flags)}, expect=403)
        options = self.shared.request(BEGIN, {"action": "register", "code": token})["publicKey"]
        response = key.respond(options)
        self.shared.request(FINISH, {"credential": {**response, "attachment": "platform"}}, expect=403)
        options = self.shared.request(BEGIN, {"action": "register", "code": token})["publicKey"]
        response = key.respond(options)
        devices.revoke(self.db, SHARED.key)
        devices.approve(self.db, SHARED, shared=True)
        self.shared.request(FINISH, {"credential": response}, expect=403)
        self.assertEqual(self.db.execute("SELECT count(*) FROM staff_passkeys").fetchone()[0], 0)
        self.db.execute("UPDATE staff_sessions SET created_at=1")
        self.personal.request(BEGIN, {"action": "register"}, csrf=self.personal.request("/api/session")["csrf"], expect=403)

    def test_assertion_rejects_wrong_origin_rp_challenge_credential_flags_counter_and_handle(self):
        key = self.register(self.shared, code=self.pair())
        for change in ({"origin": "https://" + RP}, {"rp": "wrong.example-tailnet.ts.net"},
                       {"challenge": "unrelated"}, {"crossOrigin": True}, {"type": "webauthn.create"},
                       {"flags": 1}, {"flags": 4}, {"flags": 13}):
            self.shared.login(key, expect=403, **change)
        for field in ("userHandle", "signature", "id", "clientDataJSON", "authenticatorData"):
            opts = self.shared.request(BEGIN, {"action": "login"})["publicKey"]
            response = key.respond(opts)
            self.shared.request(FINISH, {"credential": {**response, field: "AAAA"}}, expect=403)
            self.shared.request(FINISH, {"credential": response}, expect=403)
        opts = self.shared.request(BEGIN, {"action": "login"})["publicKey"]
        body = {"credential": key.respond(opts)}
        Browser(self.server, SHARED).request(FINISH, body, expect=403)
        with patch.object(auth.time, "monotonic", return_value=time.monotonic()+121):
            self.shared.request(FINISH, body, expect=403)
        self.shared.login(key, count=1)
        self.shared.cookies.clear()
        self.shared.login(key, count=1, expect=403)
        self.shared.login(key, count=2)

    def test_malformed_attestation_and_bad_signature_are_refused(self):
        key = Authenticator(self.root)
        opts = {"challenge": secrets.token_urlsafe(32), "user": {"id": "handle"}}
        cred = key.respond(opts)
        for raw in (b"", b"\xa1", b"\xa1\x61a\xff", b"\xa2\x01\x02\x01\x02", b"\xbf",
                    b"\xa1\x01"*100 + b"\x00", b"\x5a\xff\xff\xff\xff"):
            with self.assertRaises(ValueError):
                webauthn.register({**cred, "attestationObject": b64(raw)}, opts["challenge"], ORIGIN, RP)
        with self.assertRaises(ValueError):
            webauthn.register({**cred, "id": b64(b"wrong")}, opts["challenge"], ORIGIN, RP)
        test = self.register(self.shared, code=self.pair())
        test.path = key.path
        self.shared.login(test, expect=403)

    def test_local_provisioning_and_offline_revocation(self):
        parser = argparse.ArgumentParser()
        setup.add_parser(parser.add_subparsers(), None)
        context = self.path, ("pharmacy",), {"tailnet_host": RP, "viewer": "personal", "https_identity": SERVER.identity}
        with patch.object(setup, "_registration_context", return_value=context), \
                patch.object(setup, "_direct_ready", return_value=SERVER) as ready, \
                patch.object(setup, "tailscale_cli", return_value="stub"), redirect_stdout(io.StringIO()):
            def run(args):
                opts = parser.parse_args(args.split())
                return opts.fn(opts)

            self.assertEqual(run("remote-device --shared pc"), 0)
            self.assertEqual(run("remote-device --list"), 0)
            self.assertEqual(run("remote-device --personal pc"), 1)
            self.assertEqual(run("remote-enroll --device pc --staff-id 2"), 0)
            self.assertEqual(run("remote-enroll --device missing --staff-id 2"), 1)
            self.assertEqual(run("remote-enroll --device pc --me"), 1)
            ready.reset_mock()
            self.assertEqual(run("remote-device --revoke pc"), 0)
            ready.assert_not_called()
        self.assertEqual([d["mode"] for d in devices.list_devices(self.db)], ["personal"])
        self.shared.request("/enroll", expect=403)
