"""Synthetic, process-only autosave: authority, competing tabs, lost responses and finite lifetime."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import homecare_devices
import homecare_links
import homecare_sessions
import homecare_team
import homecare_testkit as kit
import local_chat_drafts as drafts
import local_chat_homecare as hc
import mcs_local_chat as chat


class Drafts(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "synthetic.db"
        self.db = kit.connect(path)
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        self.other = self.db.execute("INSERT INTO staff(name,created_at,updated_at) VALUES('合成 乙',1,1)").lastrowid
        self.server = SimpleNamespace(homecare=path, homecare_registry=kit.REGISTRY, allowed=None, read_only=False,
                                      tailnet_host=None, token="synthetic-launch", csrf="synthetic-csrf")
        self.handler = Mock(server=self.server, user=None, verified_peer=None, device_policy=None, login="test.example")
        self.now = 100
        self.store = drafts.Store(clock=lambda: self.now)
        self.override(drafts, "STORE", self.store)
        self.timer = Mock()
        # Patch only this module's view: timers left by other tests re-arm through the shared threading.Timer.
        self.override(drafts, "threading", SimpleNamespace(Lock=threading.Lock, Timer=self.timer))

    def override(self, obj, name, value):
        change = patch.object(obj, name, value)
        change.start()
        self.addCleanup(change.stop)

    def call(self, op="read", version="", *, status=200, **data):
        self.handler.reset_mock()
        level = "clinical_confirm" if self.server.tailnet_host else "nonclinical_write"
        drafts.handle(self.handler, {"actor": self.actor, "key": "a" * 64, "op": op, "version": version,
                                     "write_level": level, **data})
        if status != 200:
            self.handler._json.assert_not_called()
            self.handler._error.assert_called_once()
            self.assertEqual(self.handler._error.call_args.args[0], status)
            return self.handler._error.call_args.args[1]
        self.handler._error.assert_not_called()
        self.handler._json.assert_called_once()
        result = self.handler._json.call_args.args[1]
        self.handler._json.assert_called_with(200, result, compress=False)
        self.assertEqual(set(result), {"value", "version"})
        self.assertRegex(result["version"], "^[0-9a-f]{64}$")
        return result

    def save(self, value='{"note":"合成の下書き"}', **data):
        version = self.call(**data)["version"]
        return self.call("save", version, value=value, **data)

    def sign_in(self):
        self.server.tailnet_host = "synthetic.example"
        self.db.execute("UPDATE staff SET tailscale_login=? WHERE staff_id=?", (self.handler.login, self.actor))
        cookie = homecare_sessions.create_session(self.db, self.actor, self.handler.login)
        self.handler.user = homecare_sessions.resolve(self.db, cookie, self.handler.login)
        self.handler._cookie_header.return_value = f"{hc.SESSION_COOKIE}={cookie}"
        return cookie

    def test_staff_replacement_invalidates_communication_only(self):
        normal = self.save()
        saved = self.save(audience=True)
        self.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (self.other,))
        self.db.execute("INSERT INTO staff(name,created_at,updated_at) VALUES('合成 乙',2,2)")
        self.call("read", saved["version"], audience=True, status=409)
        self.call("save", saved["version"], audience=True, value="[1]", status=409)
        self.assertIsNone(self.call(audience=True)["value"])
        self.assertIsNone(self.call("drop", saved["version"], audience=True)["value"])
        self.call("drop", saved["version"], audience=True, status=409)
        self.assertEqual(self.call()["version"], normal["version"])
        self.call(audience=1, status=400)

    def test_directory_change_allows_only_exact_communication_retirement(self):
        saved = self.save(audience=True)
        version = saved["version"]
        self.db.execute("INSERT INTO staff(name,created_at,updated_at) VALUES('合成 追加',2,2)")
        self.call("read", version, audience=True, status=409)
        self.call("save", version, value="[]", audience=True, status=409)
        newer = self.save("[2]", audience=True)
        self.call("drop", version, status=409)
        self.call("drop", version, actor=self.other, audience=True, status=409)
        self.call("drop", version, key="b" * 64, audience=True, status=409)
        self.server.allowed = frozenset({1})
        self.call("drop", version, audience=True, status=409)
        self.server.allowed = None
        retired = self.call("drop", version, audience=True)
        self.assertIsNone(retired["value"])
        self.assertNotEqual(retired["version"], version)
        self.call("drop", version, audience=True, status=409)
        self.call("save", retired["version"], value="[3]", audience=True, status=409)
        self.assertEqual(self.call(audience=True), newer)

    def test_directory_change_cannot_retire_superseded_or_expired_revisions(self):
        first = self.save(audience=True)
        second = self.call("save", first["version"], value="[2]", audience=True)
        self.db.execute("UPDATE staff SET name='合成 新名' WHERE staff_id=?", (self.other,))
        self.call("drop", first["version"], audience=True, status=409)
        self.now += drafts.TTL
        self.call("drop", second["version"], audience=True, status=409)

    def test_two_tabs_cannot_both_retire_the_same_communication(self):
        first = self.save(audience=True)
        second = self.call(audience=True)
        self.assertEqual(first, second)
        self.call("drop", first["version"], audience=True)
        self.call("drop", second["version"], audience=True, status=409)
        self.assertIsNone(self.call(audience=True)["value"])

    def test_same_retry_only_and_no_late_resurrection(self):
        before = list(self.db.iterdump())
        first = self.call()
        self.assertIsNone(first["value"])
        self.assertEqual(first, self.call())
        old = first["version"]
        value = '{"note":"合成入力"}'
        self.call("save", "", value=value, status=409)
        saved = self.call("save", old, value=value)
        self.assertEqual(self.call("save", old, value=value), saved)
        self.call("save", old, value="{}", status=409)
        self.call("drop", old, status=409)
        self.call("read", old, status=409)
        self.assertEqual(self.call(), saved)
        removed = self.call("drop", saved["version"])
        self.assertIsNone(removed["value"])
        self.assertEqual(self.call("drop", saved["version"]), removed)
        self.call("save", old, value=value, status=409)
        self.call("save", saved["version"], value=value, status=409)
        new = self.call("save", removed["version"], value=value)
        self.call("drop", saved["version"], status=409)
        self.assertEqual(self.call(), new)
        self.assertEqual(before, list(self.db.iterdump()))

    def test_two_tabs_can_never_publish_two_different_values_for_one_version(self):
        ready = threading.Barrier(2)

        def send(value):
            ready.wait(timeout=5)
            try:
                return self.store.apply(1, "scope", "key", "save", version, value)
            except drafts._Conflict:
                return None

        version = self.store.apply(1, "scope", "key", "read", "", None)["version"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(send, (b"[1]", b"[2]")))
        self.assertEqual(answers.count(None), 1)
        self.assertIn(self.store.apply(1, "scope", "key", "read", "", None), answers)

    def test_expiry_is_not_extended_by_reads_or_retries_and_timer_releases_data(self):
        old = self.call()["version"]
        self.now += 30
        saved = self.call("save", old, value="[1]")
        self.now += drafts.TTL - 1
        self.assertEqual(saved, self.call())
        self.assertEqual(saved, self.call("save", old, value="[1]"))
        self.timer.call_args.args[1]()
        self.assertEqual(self.timer.call_args.args[0], 1)
        self.now += 1
        self.timer.call_args.args[1]()
        self.assertFalse(self.store._entries)
        self.assertFalse(self.store._sizes)
        self.assertEqual(self.store._total, 0)
        self.assertIsNone(self.call()["value"])
        self.call("save", saved["version"], value="[2]", status=409)

    def test_per_staff_and_global_caps_never_discard_a_live_value(self):
        self.override(drafts, "STAFF_BYTES", 5)
        self.override(drafts, "TOTAL_BYTES", 7)
        first = self.save('"薬"')
        other = self.call(key="b" * 64)
        self.call("save", other["version"], key="b" * 64, value="[]", status=429)
        self.save("[]", actor=self.other)
        self.call("save", self.call(actor=self.other)["version"], actor=self.other, value="[1]", status=429)
        self.assertEqual(self.call(), first)
        self.call("drop", first["version"])
        self.call("save", other["version"], key="b" * 64, value="[]")
        self.assertEqual(self.store._total, 4)

    def test_key_limits_reclaim_empty_versions_only_and_reject_late_saves(self):
        self.override(drafts, "STAFF_KEYS", 1)
        self.override(drafts, "TOTAL_KEYS", 2)
        old = self.call()["version"]
        other = self.save(key="b" * 64)
        self.call("save", old, value="[]", status=409)
        self.call(status=429)
        self.save(actor=self.other)
        self.assertEqual(other, self.call(key="b" * 64))
        with self.assertRaises(drafts._Full):
            self.store.apply(3, "scope", "key", "read", "", None)

    def test_local_actor_launch_authority_and_scope_are_independent(self):
        def assign():
            return homecare_team.assign(self.db, kit.REGISTRY, self.patient, self.actor,
                                        "pharmacy.primary_pharmacist", expected_assignments=[], actor=self.actor)

        assignment = assign()
        saved = self.save()
        self.assertIsNone(self.call(actor=self.other)["value"])
        self.assertIsNone(self.call(key="b" * 64)["value"])
        self.server.read_only = True
        self.call(status=403)
        self.server.read_only = False
        self.server.allowed = frozenset({1})
        self.assertIsNone(self.call()["value"])
        self.server.allowed = None
        self.server.token = "different-launch"
        self.assertIsNone(self.call()["value"])
        self.server.token = "synthetic-launch"
        homecare_team.end(self.db, kit.REGISTRY, assignment, actor=self.actor)
        self.assertIsNone(self.call()["value"])
        assign()
        self.assertIsNone(self.call()["value"])
        self.call("save", saved["version"], value="[]", status=409)
        self.save()
        self.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (self.actor,))
        self.assertIsNone(self.call()["value"])
        self.save()
        self.db.execute("UPDATE staff SET version=version+1 WHERE staff_id=?", (self.actor,))
        self.assertIsNone(self.call()["value"])
        self.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (self.actor,))
        self.call(status=403)

    def test_unlink_relink_and_import_review_each_invalidate_a_draft(self):
        homecare_links.link(self.db, self.patient, 1, actor=self.actor)
        self.server.allowed = frozenset({1})
        original = self.save()
        homecare_links.unlink(self.db, self.patient, 1, actor=self.actor)
        self.assertIsNone(self.call()["value"])
        homecare_links.link(self.db, self.patient, 1, actor=self.actor)
        self.assertIsNone(self.call()["value"])
        self.call("save", original["version"], value="[]", status=409)
        self.save()
        self.db.execute("INSERT INTO audit_events(at,kind,entity_id) VALUES(1,'import.mcs_channel.review',1)")
        self.assertIsNone(self.call()["value"])

    def test_local_write_level_is_checked_on_every_operation(self):
        saved = self.save()
        self.db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) "
                        "VALUES('core.security.normal_mode_write_level','core',?,1,1)", ('"read_only"',))
        for op, fields in (("read", {}), ("save", {"value": "{}"}), ("drop", {})):
            self.call(op, saved["version"], status=403, **fields)

    def test_write_level_is_mandatory_and_must_match_even_before_the_first_read(self):
        for op, fields in (("read", {}), ("save", {"value": "{}"}), ("drop", {})):
            self.handler.reset_mock()
            drafts.handle(self.handler, {"actor": self.actor, "key": "b" * 64, "op": op, "version": "", **fields})
            self.handler._error.assert_called_once_with(400, "bad_request")
            self.call(op, write_level="clinical_draft", status=403, **fields)
            self.call(op, write_level="clinical_confirm", status=403, **fields)
        self.assertFalse(self.store._entries)
        self.db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) "
                        "VALUES('core.security.normal_mode_write_level','core',?,1,1)", ('"clinical_draft"',))
        self.call(status=403)
        saved = self.save(write_level="clinical_draft")
        for op, fields in (("read", {}), ("save", {"value": "{}"}), ("drop", {})):
            self.call(op, saved["version"], status=403, **fields)
        self.assertEqual(self.call(write_level="clinical_draft"), saved)
        self.sign_in()
        self.call(write_level="clinical_draft", status=403)
        self.call(write_level="nonclinical_write", status=403)
        self.assertIsNone(self.call()["value"])

    def test_recheck_before_returning_recovered_text(self):
        self.save()
        original = self.store.apply

        def switched(*args, **kwargs):
            result = original(*args, **kwargs)
            self.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (self.actor,))
            return result

        with patch.object(self.store, "apply", switched):
            self.call(status=403)

    def test_real_session_isolated_from_other_signins_and_revocation(self):
        self.save()
        cookie = self.sign_in()
        self.assertIsNone(self.call()["value"])
        before = list(self.db.iterdump())
        saved = self.save()
        self.assertEqual(saved, self.call())
        self.assertEqual(before, list(self.db.iterdump()))
        self.call(actor=self.other, status=403)
        self.sign_in()
        self.assertIsNone(self.call()["value"])
        self.handler._cookie_header.return_value = f"{hc.SESSION_COOKIE}={cookie}"
        homecare_sessions.revoke_session(self.db, cookie)
        self.call(status=403)
        self.call("save", saved["version"], value="[]", status=403)

    def test_shared_screen_lock_and_passkey_revocation(self):
        self.server.tailnet_host = "synthetic.example"
        peer = SimpleNamespace(key="a" * 64, owner="b" * 64, login=self.handler.login, label="合成端末")
        homecare_devices.approve(self.db, peer, shared=True)
        self.db.execute("INSERT INTO staff_passkeys(credential_hash,staff_id,rp_id,user_handle,public_key,"
                        "sign_count,backup_eligible,created_at) VALUES(?,?,?,?,?,0,0,1)",
                        ("c" * 64, self.actor, self.server.tailnet_host, "test", bytes(65)))
        cookie = homecare_sessions.create_session(self.db, self.actor, peer.login, peer=peer, passkey_hash="c" * 64)
        self.handler.verified_peer = peer
        self.handler.device_policy = homecare_devices.policy(self.db, peer)
        self.handler.user = homecare_sessions.resolve(self.db, cookie, peer.login, peer=peer)
        header = f"{hc.SESSION_COOKIE}={cookie}"
        unlocked = header + "; " + hc.shared_unlock_header(cookie).split(";")[0]
        self.handler._cookie_header.return_value = unlocked
        saved = self.save()
        self.handler._cookie_header.return_value = header
        self.call(status=403)
        self.handler._cookie_header.return_value = unlocked
        self.assertEqual(saved, self.call())
        self.db.execute("UPDATE staff_passkeys SET revoked_at=2")
        self.call(status=403)

    def test_dispatch_requires_csrf_and_does_not_replace_a_stale_actor(self):
        self.sign_in()
        self.handler._route.return_value = (drafts.ROUTE, "")
        self.handler._read_json.return_value = dict(op="read", key="b" * 64, version="", actor=self.other,
                                                    write_level="clinical_confirm")
        self.handler._csrf_ok.return_value = False
        chat.ChatHandler.do_POST(self.handler)
        self.handler._send.assert_called_once_with(403)
        self.handler._csrf_ok.return_value = True
        chat.ChatHandler.do_POST(self.handler)
        self.handler._error.assert_called_once_with(403, "auth_required")
        self.assertFalse(self.store._entries)
        self.handler._read_json.return_value["actor"] = self.actor
        chat.ChatHandler.do_POST(self.handler)
        self.handler._json.assert_called_once()
        self.assertEqual(self.handler._json.call_args.args[0], 200)
        self.handler._audit.assert_not_called()

    def test_invalid_input_never_creates_a_slot_or_echoes_any_content(self):
        for bad in ({"actor": True}, {"actor": 0}, {"write_level": None}, {"write_level": "other"}, {"key": "A" * 64}, {"key": "x"}, {"version": None},
                    {"op": "other"}, {"op": "drop", "value": "{}"}, {"op": "save"}, {"value": "[]"}):
            self.call(status=400, **bad)
        for value in (None, 3, {}, "[", "[NaN]", '{"a":1,"a":2}', "\ud800"):
            self.assertEqual(self.call("save", value=value, status=400), "bad_request")
        self.call("save", value='"' + "あ" * (drafts.MAX_VALUE // 3) + '"', status=413)
        self.assertFalse(self.store._entries)
