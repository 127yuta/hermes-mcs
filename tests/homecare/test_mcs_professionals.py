"""MCS professional directory and patient-scoped choices, using synthetic snapshots only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from dataclasses import replace
from datetime import datetime
import json
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from access_log import AccessLogError
import homecare_api
import homecare_catalog
import homecare_identities
import homecare_links as links
import homecare_mcs_import
import homecare_modules
import homecare_records as records
import homecare_store
import homecare_testkit
import ledger
import local_chat_homecare as chat
import patient_channels
import patient_context_view
import self_identity
import mcs_local_chat
from member_observations import account_generation, read_team
import project_metadata
from project_metadata_contract import ARTIFACT_KIND, CARE_TEAM_DIRECTORY_KIND
from project_metadata_view import directory_rosters, get_project_metadata
from site_time import JST


REGISTRY = homecare_catalog.registry(["pharmacy"])


def _member(sender, facility="合成 事業所", professions=("看護師",), kind="medical", **extra):
    return {"id": sender, "type": kind, "facility": facility,
            "professions": None if professions is None else list(professions),
            "is_director": False, "is_self": False, **extra}


class ProfessionalTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "source.db"
        self.store = self.enterContext(closing(ledger.Ledger(str(self.path))))
        self.source = self.store.db
        self.server = SimpleNamespace(homecare=self.root / "data" / "care.db", homecare_registry=REGISTRY,
                                      allowed=None, route_settings=None, tailnet_host=None)
        self.db = self.enterContext(closing(homecare_store.connect(self.server.homecare, REGISTRY.modules)))
        self.actor = records.create(self.db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
        with self.source:
            self.source.executemany("INSERT INTO patients(project_id,karte_id,project_type,patient_name,fetch_state) "
                                    "VALUES(?,?,?,?,'complete')",
                                    [(11, 71, "medical", "合成 あお"), (22, 71, "patient", "合成 あお"),
                                     (33, 72, "medical", "合成 みどり"), (44, None, "group", "合成 グループ")])
        homecare_mcs_import.sync(self.db, patient_channels.rooms(self.source, None),
                                 registry=REGISTRY, generation="synthetic")
        self.patient = links.patient_of(self.db, 11)
        self.other = links.patient_of(self.db, 33)

    def post(self, mid, project=11, sender=51, *, name="合成 みず", org="合成 訪問室", job="看護師",
             kind="staff", state="full", parent=None):
        with self.source:
            self.source.execute(
                "INSERT INTO messages(message_id,project_id,sender_id,sender_type,sender_name,profession,"
                "organization,posted_at_ts,posted_at,body_state,body_text,parent_id,content_hash) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,'本文の固有マーカー',?,?)",
                (mid, project, sender, kind, name, job, org, 1700000000 + mid, f"2026-01-{mid:02d}",
                 state, parent, f"{mid:064x}"))

    def publish(self):
        self.server.snapshot = ledger.publish_snapshot(str(self.path), str(self.root / "snapshots"))

    def read(self, route="professional-candidates", patient=None, extra=""):
        return chat.answer(self.server, "GET", route, query=f"patient={patient or self.patient}{extra}")

    def linked(self, patient=None):
        return self.read("patient-organizations", patient, "&professionals=1")["professionals"]

    def save(self, choice, patient=None, *, record_access=None, **extra):
        body = {"patient": patient or self.patient, "revision": choice["revision"], "actor": self.actor, **extra}
        return chat.answer(self.server, "POST", "patient-professional.link", body=body,
                           record_access=record_access)["record"]

    def end(self, key, patient=None, **extra):
        return chat.answer(self.server, "POST", "patient-professional.end",
                           body={"patient": patient or self.patient, "id": key, "actor": self.actor, **extra})

    def directory(self, query=""):
        return chat.answer(self.server, "GET", "professional-directory", query=query)

    def test_missing_observer_is_an_internal_wiring_error_not_an_empty_directory(self):
        self.publish()
        for route in ("professional-directory", "professional-roles"):
            with self.subTest(route=route):
                with self.assertRaisesRegex(ValueError, "^not_available$") as missing:
                    homecare_api.read(self.db, route, {}, registry=REGISTRY)
                self.assertEqual(homecare_api.error_body(missing.exception), {"error": "not_available"})
                with patch.object(chat, "professional_reader", wraps=chat.professional_reader) as reader:
                    result = chat.answer(self.server, "GET", route, query="")
                reader.assert_called_once()
                self.assertEqual(result["items"], [])

    def test_directory_keeps_one_observation_per_sender_and_type_without_guessing_station_boundaries(self):
        self.post(1, org="合成 旧", name="合成 旧名")
        self.post(2, 22, org="合成 甲, 合成 乙, 合成 甲", job=None)
        self.post(3, 33, org="合成 日時なし")
        self.post(4, org="合成 削除", state="deleted")
        self.post(5, org="　")
        self.post(6, sender=2**61 + 1, org="合成 甲")
        self.post(7, sender=2**61 + 1, org="合成 乙")
        self.post(8, kind="user", org="合成 乙")
        self.post(9, sender=52, name=None)
        self.post(10, sender=None)
        self.post(11, sender=53, kind="user", job=None)
        for mid, kind in enumerate(("family", "patient", "system", "bot", "unknown", None), 12):
            self.post(mid, sender=mid, kind=kind)
        with self.source:
            self.source.execute("UPDATE messages SET posted_at_ts=1700000001 WHERE message_id=2")
            self.source.execute("UPDATE messages SET posted_at_ts=NULL WHERE message_id IN (3,6,7)")
        self.publish()
        rows = self.directory()["items"]
        self.assertEqual([(r["sender_id"], r["sender_type"], r["organization"], r["profession"], r["observed_at"])
                          for r in rows],
                         [(str(2**61 + 1), "staff", "合成 乙", "看護師", None),
                          ("51", "user", "合成 乙", "看護師", 1700000008),
                          ("51", "staff", "合成 甲, 合成 乙, 合成 甲", "", 1700000001)])
        for row in rows:
            self.assertEqual(row["name"], "合成 みず")
            self.assertEqual(set(row), {"sender_id", "sender_type", "organization", "profession", "name", "observed_at"})

    def test_directory_separates_role_evidence_from_affiliation_and_hides_colliding_own_ids(self):
        self.post(1, 33, kind="user", org="合成 旧")
        self.post(2, 11, kind="user", job=None, org="Synthetic Clinic, Inc.")
        self.post(3, 11, sender=52, kind="staff")
        self.post(4, 33, sender=52, kind="user")
        self.post(5, 11, sender=53, kind="user", job=None)
        self.post(6, 11, sender=53, kind="user", state="deleted")
        self.post(7, 11, sender=54, kind="user", job=None)
        self.post(8, 22, sender=54, kind="user", job="合成 職種", org="")
        homecare_identities.create(self.db, self.actor, "mcs_sender", "52", actor=self.actor)
        self.publish()
        result = self.directory()
        self.assertTrue(result["identity_uncertain"])
        self.assertEqual({r["sender_id"]: (r["organization"], r["profession"]) for r in result["items"]},
                         {"51": ("Synthetic Clinic, Inc.", ""), "54": ("合成 訪問室", "")})
        self.assertEqual({r["sender_id"] for r in self.directory(f"scope=person:{self.patient}")["items"]}, {"54"})
        self.server.allowed = {11}
        self.assertEqual(self.directory(), {"projects": [11], "items": [], "identity_uncertain": True})

    def test_directory_scopes_before_ranking_and_includes_only_identified_unlinked_rooms_on_all(self):
        with self.source:
            self.source.executemany("INSERT INTO patients(project_id,karte_id,project_type,patient_name,is_archived) "
                                    "VALUES(?,?,'medical','合成 未連携',?)",
                                    [(55, 75, 0), (66, None, 0), (77, 77, 0), (88, 77, 0), (99, 79, 1)])
        self.post(1, org="合成 先")
        self.post(2, 33, org="合成 後")
        for mid, room in enumerate((44, 55, 66, 77, 88, 99), 3):
            self.post(mid, room, sender=room)
        self.publish()
        self.save(self.read()["items"][0])
        self.assertEqual(self.read()["items"], [])
        result = self.directory()
        self.assertEqual(result["projects"], [11, 22, 33, 55])
        self.assertEqual({r["organization"] for r in result["items"]}, {"合成 後", "合成 訪問室"})
        person = self.directory(f"scope=person:{self.patient}")
        self.assertEqual(person["projects"], [11, 22])
        self.assertEqual([r["organization"] for r in person["items"]], ["合成 先"])
        self.server.allowed = {11, 44}
        self.assertEqual(self.directory(), {**person, "projects": [11]})
        self.assertEqual(self.directory(f"scope=person:{self.other}"),
                         {"projects": [], "items": [], "identity_uncertain": False})
        self.server.allowed = set()
        self.assertEqual(self.directory(), {"projects": [], "items": [], "identity_uncertain": False})
        for query in ("scope=unknown", "scope=mine", "project=11", "actor=x", "scope=all&scope=mine"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.directory(query)

    def test_directory_merges_batches_but_never_rereads_a_held_room_as_unlinked(self):
        with self.source:
            self.source.executemany("INSERT INTO patients(project_id,karte_id,project_type,patient_name,is_archived) "
                                    "VALUES(?,?,'medical','合成 未連携',0)", [(pid, pid) for pid in range(100, 500)])
        with self.db:
            self.db.execute("UPDATE mcs_patient_channels SET hold_reason='inactive' WHERE project_id=33")
        self.post(1, 11, org="合成 旧")
        self.post(2, 499, org="合成 新")
        self.post(3, 33, org="合成 保留")
        self.post(4, 11, org="合成 別", sender=52)
        self.post(5, 499, org="合成 同時", sender=52)
        self.post(6, 499, org=None, sender=53, kind="user")
        self.post(7, 11, org="合成 別の部屋", job="", sender=53, kind="user")
        with self.source:
            self.source.execute("UPDATE messages SET posted_at_ts=1700000004 WHERE message_id=5")
        self.publish()
        result = self.directory()
        self.assertEqual(result["projects"], [11, 22, *range(100, 500)])
        self.assertEqual({r["organization"] for r in result["items"]}, {"合成 新", "合成 同時", "合成 別の部屋"})
        self.assertEqual(links.holds(self.db), {33: "inactive"})

    def test_directory_resident_audits_empty_observations_and_strips_rooms_after_success(self):
        self.post(1, sender=52, kind="family")
        self.post(2, 33, sender=53)
        self.publish()
        with self.db:
            self.db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) "
                            "VALUES(?,?,'pharmacy.lead',0,?)", (self.patient, self.actor, self.actor))
        self.server.tailnet_host = "synthetic.invalid"
        logs, replies, errors = [], [], []
        handler = SimpleNamespace(server=self.server, user={"staff_id": self.actor}, _cookie_header=lambda: "",
                                  _audit=lambda *args, **kwargs: logs.append((args, kwargs)) or True,
                                  _json=lambda *args: replies.append(args), _error=lambda *args: errors.append(args))
        chat.handle(handler, "GET", "professional-directory", "scope=mine&actor=9999")
        self.assertEqual(replies, [(200, {"items": [], "identity_uncertain": False})])
        self.assertEqual(logs, [(("view", "homecare.professional_directory"),
                                 {"outcome": "ok", "project_id": None, "shown": 2, "channel": "scope=mine"})])
        chat.handle(handler, "GET", "professional-directory", f"scope=person:{self.other}")
        self.assertEqual(logs[-1][1]["patients"], [33])
        self.assertEqual(set(replies[-1][1]), {"items", "identity_uncertain"})
        self.assertEqual(replies[-1][1]["items"][0]["sender_id"], "53")
        handler._audit = lambda *args, **kwargs: False
        chat.handle(handler, "GET", "professional-directory", "")
        self.assertEqual(errors, [(503, "access_log_unavailable")])
        self.assertEqual(len(replies), 2)

    def roster(self, project, rows, *, kind=CARE_TEAM_DIRECTORY_KIND, raw=None, **changes):
        room = self.source.execute("SELECT karte_id,project_type FROM patients WHERE project_id=?", (project,)).fetchone()
        record = {"contract": "project-metadata/1", "dataset": "care_team", "scope": "project",
                  "entity_id": project, "item_id": None, "scheduled": True, "attempted_at": time.time() - 60,
                  "karte_id": room[0], "project_type": room[1], "names_retained": False,
                  "complete": True, "reason": None, "rows": rows, "pages": 1,
                  "timestamp": None, "http_status": None, "definition": None, **changes}
        with self.source:
            self.source.execute("INSERT INTO artifacts(kind,project_id,content,meta,created_at) VALUES(?,?,?,'{}',?)",
                                (kind, project, json.dumps(record) if raw is None else raw, time.time()))

    def acquire(self, project, rows, *, attempted_at=None, count=None):
        """Run the automatic path with a matched synthetic execution account and a stubbed GET."""
        if not hasattr(self, "directory_config"):
            self.directory_config = dict(care_team_metadata=True, mcs_account_user_id=50)
            self.enterContext(patch("mcs_util.load_config_checked", return_value=self.directory_config))
            if not self_identity.latest_self_profile(self.source):
                with self.source:
                    self_identity.record_self_profile(self.source, {"sender_id": 50})
        room = self.source.execute("SELECT karte_id,project_type FROM patients WHERE project_id=?", (project,)).fetchone()
        users = [dict(id=r["id"], type=r["type"], is_self=r["is_self"], is_director=r["is_director"],
                      station={"name": r["facility"]}, specialist_categories=None if r["professions"] is None
                      else [{"name": job} for job in r["professions"]]) for r in rows]
        response = dict(users=users, paginate=dict(has_next=False, total_entries=len(users)))
        if count is not None:
            response["count"] = count
        client = SimpleNamespace(_get=lambda *args, **kwargs: response)
        stamp = attempted_at if attempted_at is not None else time.time() - 60
        with patch.object(project_metadata, "time", SimpleNamespace(time=lambda: stamp)):
            outcome = project_metadata._directory_walk(self.store, client, project, tuple(room), lambda: None,
                                                       account_id=50)
            self.assertIsNotNone(outcome)

    def roles(self, query=""):
        return chat.answer(self.server, "GET", "professional-roles", query=query)

    def test_untyped_staff_number_can_hide_a_single_visible_sender_of_another_type(self):
        homecare_identities.create(self.db, self.actor, "mcs_sender", "51", actor=self.actor)
        self.post(1, 11, sender=51, kind="user")
        self.acquire(11, [_member(51, kind="user")])
        self.publish()
        for response in (self.directory(), self.roles()):
            self.assertEqual(response["items"], [])
            self.assertTrue(response["identity_uncertain"])

    def test_roles_use_only_current_anonymous_pairs_and_known_external_members(self):
        now = time.time() - 600
        with self.source:
            self_identity.record_self_profile(self.source, {"sender_id": 50, "organizations": ["合成 自社"],
                                              "stations": [{"id": 1, "name": "合成 支店"}, {"id": 2, "name": "合成 本店"}]})
            self_identity.record_station_staff(self.source, [{"staff_id": 51}])
        homecare_identities.create(self.db, self.actor, "mcs_sender", "52", actor=self.actor)
        self.acquire(11, [_member(n, "非表示") for n in (50, 51, 52, 53)] + [
            _member(54, "合成 自社"), _member(55, "合成 支店"), _member(56, "合成 本店"),
            _member(57, "合成 別室", is_self=True), _member(58, "合成 甲", ("医師", "看護師", "医師", None)),
            _member(59, None, ("薬剤師",), "user"), _member(60, "合成 乙", None, "staff"),
            _member(61, "非表示", None, "user"), _member(62, None, ()),
            *[_member(n, "非表示", kind=k) for n, k in enumerate(("patient", "family", "system", "other", None), 70)]],
            attempted_at=now - 200)
        self.acquire(22, [_member(53, is_self=True), _member(51, kind="staff"), _member(59, "合成 甲", ("医師",))],
                    attempted_at=now)
        self.acquire(33, [], attempted_at=now - 30)
        self.roster(33, [_member(200, "手動", first_name="名前")], kind=ARTIFACT_KIND, names_retained=True)
        self.post(1, 33, sender=59, org="投稿", name="合成 氏名")
        self.publish()
        # The oldest complete room expires first, regardless of how long the fixture takes to publish.
        with patch("time.time", return_value=now + 600):
            result = self.roles()
        self.assertEqual(result["rooms"], {"complete": 2, "empty": 1, "unknown": 0, "stale": 0, "failed": 0})
        self.assertEqual(result["valid_for_seconds"], 86400 - 800)
        self.assertEqual(result["latest_date"], datetime.fromtimestamp(now, JST).date().isoformat())
        self.assertTrue(result["identity_uncertain"])
        self.assertEqual(result["items"], [{"organization": org, "profession": job} for org, job in
                         [("", "薬剤師"), ("合成 乙", ""), ("合成 甲", "医師"), ("合成 甲", "看護師")]])
        self.assertEqual(get_project_metadata(self.source, 11, "care_team")["state"], "unknown")
        self.assertEqual(self.roles(f"scope=person:{self.other}")["items"], [])

    def test_roles_do_not_revive_old_members_after_invalid_incomplete_or_reassigned_observations(self):
        rooms = {11: {"project_id": 11, "karte_id": 71, "project_type": "medical"}}
        now = 1700000000
        self.acquire(11, [_member(1)], attempted_at=now - 86400)
        for offset in (-1, 0, 1):
            with self.subTest(seconds_from_expiry=offset):
                options = dict(generation=account_generation(50), now=now + offset)
                expected = ("complete", now - 86400, [_member(1)]) if offset < 0 else ("stale", None, ())
                self.assertEqual(list(directory_rosters(self.source, rooms, **options)), [expected])
                self.assertEqual(read_team(self.source, rooms, **options)[11]["state"],
                                 "baseline" if offset < 0 else "stale")
        for change in ({"complete": False, "pages": 0, "reason": "fetch_error", "rows": []},
                       {"reason": "snapshot_missing"}, {"http_status": 500}, {"raw": "{"},
                       {"karte_id": 72}, {"project_type": "patient"}, {"entity_id": 33}, {"scheduled": 1},
                       {"attempted_at": now + 1}, {"names_retained": True}, {"rows": [_member(1, last_name="秘密")]},
                       {"rows": [_member(1), _member(1)]}, {"rows": [_member(1, professions=None, is_self=1)]}):
            with self.subTest(change=change):
                self.roster(11, [_member(1)], attempted_at=now - 60)
                self.roster(11, **{"rows": [_member(2)], "attempted_at": now, **change})
                self.assertEqual(list(directory_rosters(self.source, rooms, generation=account_generation(50), now=now)), [("failed", None, ())])

    def test_roles_require_current_account_and_confirmed_counts_even_by_default(self):
        now = time.time() - 60
        self.acquire(11, [_member(1)], attempted_at=now - 86400)
        self.acquire(11, [], attempted_at=now)
        self.acquire(22, [_member(2)], count=2)
        self.acquire(33, [_member(3)])
        self.publish()
        result = self.roles()
        self.assertEqual(result["rooms"], dict(complete=1, empty=0, stale=0, failed=2, unknown=0))
        self.assertEqual(result["items"], [{"organization": "合成 事業所", "profession": "看護師"}])
        with patch("mcs_util.load_config_checked", return_value={"mcs_account_user_id": 50}):
            default = self.roles()
            self.assertEqual(default["items"], result["items"])
            self.assertEqual(default["rooms"], result["rooms"])
        for config in (dict(care_team_metadata=False, mcs_account_user_id=50),
                       dict(care_team_metadata=1, mcs_account_user_id=50),
                       dict(care_team_metadata=True, mcs_account_user_id=99),
                       dict(mcs_account_user_id=99), {}, None):
            with patch("mcs_util.load_config_checked", return_value=config):
                result = self.roles()
                self.assertEqual(result["items"], [])
                self.assertEqual(result["rooms"]["unknown"], 3)

    def test_roles_keep_failure_stale_and_missing_distinct_and_apply_scope_before_reading(self):
        self.acquire(11, [_member(1)], attempted_at=time.time() - 86401)
        self.acquire(22, [_member(2)])
        self.roster(22, [], complete=False, pages=0, reason="fetch_error")
        self.roster(33, [_member(3)], kind=ARTIFACT_KIND)
        self.roster(44, [_member(4)])
        self.publish()
        result = self.roles()
        self.assertEqual(result["rooms"], {"complete": 0, "empty": 0, "unknown": 1, "stale": 1, "failed": 1})
        self.assertIsNone(result["latest_date"])
        self.assertEqual(result["items"], [])
        self.server.allowed = {22, 33, 44}
        self.assertEqual(self.roles(f"scope=person:{self.patient}")["projects"], [22])
        with self.db:
            self.db.execute("UPDATE mcs_patient_channels SET hold_reason='inactive' WHERE project_id=22")
        self.assertEqual(self.roles()["projects"], [33])
        for query in ("scope=mine", "project=22", "scope=home&scope=all", "scope=bad", "actor=bad", "show_names=1"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.roles(query)

    def test_roles_keep_resident_auth_scope_and_audit_even_when_not_fetched(self):
        endpoint = "api/hc/professional-roles"
        self.assertNotIn(endpoint, mcs_local_chat.UNAUTHENTICATED_ROUTES)
        self.assertFalse(mcs_local_chat.reader_route(endpoint, write=False))
        self.acquire(33, [_member(43)])
        self.publish()
        with self.db:
            self.db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) "
                            "VALUES(?,?,'pharmacy.lead',0,?)", (self.patient, self.actor, self.actor))
        self.server.tailnet_host = "synthetic.invalid"
        logs, replies, errors = [], [], []
        handler = SimpleNamespace(server=self.server, user={"staff_id": self.actor}, _cookie_header=lambda: "",
                                  _audit=lambda *args, **kwargs: logs.append((args, kwargs)) or True,
                                  _json=lambda *args: replies.append(args), _error=lambda *args: errors.append(args))
        chat.handle(handler, "GET", "professional-roles", "scope=mine&actor=9999")
        self.assertEqual(logs, [(("view", "homecare.professional_roles"),
                                 {"outcome": "ok", "project_id": None, "shown": 2, "channel": "scope=mine"})])
        self.assertEqual(replies, [(200, {"items": [], "identity_uncertain": False, "latest_date": None, "valid_for_seconds": None,
                                 "rooms": {"complete": 0, "empty": 0, "unknown": 2, "stale": 0, "failed": 0}})])
        chat.handle(handler, "GET", "professional-roles", f"scope=person:{self.other}")
        self.assertEqual(logs[-1][1]["patients"], [33])
        self.assertEqual(set(replies[-1][1]), {"items", "rooms", "identity_uncertain", "latest_date", "valid_for_seconds"})
        self.assertEqual(replies[-1][1]["items"], [{"organization": "合成 事業所", "profession": "看護師"}])
        handler._audit = lambda *args, **kwargs: False
        chat.handle(handler, "GET", "professional-roles", "")
        self.assertEqual(errors, [(503, "access_log_unavailable")])
        self.assertEqual(len(replies), 2)

    def test_recent_activity_counts_each_post_once_even_with_missing_and_multiple_professions(self):
        for mid, job in enumerate(("看護師", "看護師", "看護師, 介護支援専門員", "", None), 1):
            self.post(mid, job=job)
        self.post(6, job="除外", state="deleted")
        self.post(7, project=22, job="別室")
        now = int(time.time()) - 300
        with self.source:
            self.source.execute("UPDATE messages SET posted_at_ts=?", (now,))
        self.post(8, job="期間外")
        self.publish()
        for scope, projects in (({11}, None), (None, [11])):
            row, = chat.mcs_activity(self.server.snapshot, scope, projects, homecare_db=self.db)
            self.assertEqual(row["posts"], 5)
            self.assertEqual(set(row["professions"]), {"看護師", "介護支援専門員"})
            self.assertTrue(row["profession_unknown_posts"])
            self.assertNotIn("本文の固有マーカー", repr(row))

    def test_candidates_use_only_this_patients_visible_chat_metadata(self):
        self.post(1, job="看護助手")
        self.post(2, 22, parent=1)
        self.post(3, sender=52, org="合成 相談室, 合成 在宅室, 合成 相談室", job="介護支援専門員")
        self.post(4, sender=53, state="deleted")
        self.post(5, sender=None)
        self.post(6, sender=55, org="")
        self.post(7, sender=56, kind="family")
        self.post(8, 33, 57, name="合成 別人")
        self.post(9, 44, 58)
        self.post(10, sender=2**61 + 1, job=None)
        self.post(11, 22, org=None, parent=2)
        self.publish()
        result = self.read()
        self.assertEqual(result["projects"], [11, 22])
        self.assertEqual(chat.mcs_subject("GET", "professional-candidates", "", None, result), (None, [11, 22]))
        self.assertNotIn("本文の固有マーカー", repr(result))
        self.assertNotIn("合成 別人", repr(result))
        rows = result["items"]
        self.assertEqual([(r["sender_id"], r["organization"]) for r in rows],
                         [(str(2**61 + 1), "合成 訪問室"), ("52", "合成 在宅室"),
                          ("52", "合成 相談室"), ("51", "合成 訪問室")])
        self.assertEqual((rows[-1]["profession"], rows[-1]["project_id"]), ("看護師", 22))
        self.assertEqual(rows[-1]["observed_at"], 1700000002)
        self.assertEqual(len({r["revision"] for r in rows}), len(rows))
        self.assertEqual(self.linked(), [])
        self.assertEqual(patient_context_view.participants(self.source, 22)["items"][0]["name"], "合成 みず")
        self.server.allowed = {11, 33}
        narrow = self.read()
        self.assertEqual(narrow["projects"], [11])
        self.assertEqual(narrow["items"][-1]["profession"], "看護助手")
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(rows[-1])
        self.server.allowed = {33}
        self.assertEqual(self.read(), {"projects": [], "items": []})
        self.assertEqual(self.read(patient=self.other)["items"][0]["sender_id"], "57")

    def test_selected_contacts_are_patient_specific_and_never_create_staff_or_shared_entries(self):
        self.post(1)
        self.post(2, 22, 52, name="合成 そら")
        self.post(3, 33, 51)
        self.publish()
        first, second = self.read()["items"]
        with self.assertRaisesRegex(ValueError, "actor_required"):
            self.save(first, actor=None)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(first, patient=self.other)
        with self.assertRaises(AccessLogError):
            self.save(first, record_access=lambda _: False)
        self.assertEqual(self.linked(), [])
        accessed = []
        record = self.save(first, record_access=lambda p: accessed.append(p) or True,
                           name="無効な上書き", organization="無効な上書き")
        self.assertEqual(accessed, [11, 22])
        self.assertEqual(record["patient_id"], self.patient)
        self.assertEqual(self.linked()[0]["name"], "合成 そら")
        self.assertEqual(self.linked(self.other), [])
        self.assertEqual(self.read("sheet")["professionals"], self.linked())
        self.assertNotIn("professionals", self.read("patient-organizations"))
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(first)
        choice, = self.read()["items"]
        self.assertEqual(choice["sender_id"], second["sender_id"])
        self.save(choice)
        self.assertEqual(len(self.linked()), 2)
        self.assertEqual(self.read()["items"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM staff").fetchone()[0], 1)
        for table in ("organizations", "organization_contacts", "patient_organizations", "care_team"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        key = record["professional_id"]
        with self.assertRaises(homecare_store.Conflict):
            self.end(key, self.other)
        self.server.allowed = {11}
        self.assertEqual([p["sender_id"] for p in self.linked()], ["51"])
        with self.assertRaises(homecare_store.Conflict):
            self.end(key)
        self.server.allowed = None
        self.assertTrue(self.end(key)["done"])
        with self.assertRaises(homecare_store.Conflict):
            self.end(key)
        with self.assertRaises(homecare_store.Conflict):
            self.save(first)
        refreshed, = self.read()["items"]
        self.assertNotEqual(self.save(refreshed)["professional_id"], key)
        self.assertEqual([r[0] for r in self.db.execute("SELECT kind FROM audit_events WHERE kind LIKE "
                         "'patient_professional.%' ORDER BY rowid")],
                         ["patient_professional.link", "patient_professional.link",
                          "patient_professional.end", "patient_professional.link"])

    def _register_two_sources(self):
        self.post(1, name="合成 旧主室名")
        self.publish()
        key = self.save(self.read()["items"][0])["professional_id"]
        self.post(2, 22, name="合成 旧追加名")
        self.post(3, name="合成 主室変更")
        self.publish()
        item, = [r for r in self.read("team", extra=f"&actor={self.actor}")["items"] if r["kind"] == "source"]
        self.before_source = self.linked()[0]["source_revision"]
        self._review(item, "link_source")
        return key

    def _review(self, item, action):
        return chat.answer(self.server, "POST", "patient-professional.review",
                           body={"actor": self.actor, "patient": self.patient, "revision": item["revision"],
                                 "action": action})

    def test_termination_and_update_require_all_active_sources_and_audit_their_rooms(self):
        key = self._register_two_sources()
        current = self.linked()[0]
        self.assertNotIn("source_proof", current)
        revision = current["source_revision"]
        self.assertNotEqual(revision, self.before_source)
        with self.assertRaises(homecare_store.Conflict):
            self.end(key, source_revision=self.before_source)
        with self.assertRaises(homecare_store.Conflict):
            self.end(key)
        self.server.allowed = {11}
        item, = self.read("team", extra=f"&actor={self.actor}")["items"]
        for action in ("end", "update"):
            with self.subTest(action=action), self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
                self._review(item, action)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.end(key, source_revision=revision)
        self.assertEqual(self.db.execute("SELECT count(*) FROM patient_team_reviews").fetchone()[0], 1)
        self.assertIsNone(self.db.execute("SELECT ended_at FROM patient_professional_sources").fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT ended_at FROM patient_professionals").fetchone()[0])
        self.server.allowed = {11, 22}
        with self.source:
            self.source.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=22")
        self.publish()
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.end(key, source_revision=revision)
        with self.source:
            self.source.execute("UPDATE patients SET fetch_state='complete' WHERE project_id=22")
        self.publish()
        self.assertEqual(self.end(key, source_revision=revision), {"done": True})
        before, = self.db.execute("SELECT before_json FROM audit_events WHERE kind='patient_professional.end'")
        self.assertEqual(json.loads(before[0]), {"patient_id": self.patient, "project_id": 11,
                                               "sources": [{"project_id": 22, "source_id": 1}]})
        self.assertEqual(self.db.execute("SELECT ended_by FROM patient_professional_sources").fetchone()[0], self.actor)

    def test_relink_to_another_room_rechecks_previous_sources_without_returning_their_labels(self):
        key = self._register_two_sources()
        links.unlink(self.db, self.patient, 11, actor=self.actor)
        links.unlink(self.db, self.other, 33, actor=self.actor)
        links.link(self.db, self.patient, 33, actor=self.actor)
        self.post(4, 33, name="合成 現室名")
        self.publish()

        def choice(allowed):
            self.server.allowed = allowed
            result = self.read()
            self.assertEqual(result["projects"], [33])
            self.assertNotIn("合成 旧", repr(result))
            self.assertNotIn("合成 主室変更", repr(result))
            item, = result["items"]
            self.assertEqual((item["project_id"], item["name"]), (33, "合成 現室名"))
            return item

        current = choice({11, 22, 33})
        self.assertIs(current.get("replace_previous"), True)
        with self.assertRaises(homecare_store.Conflict):
            self.save(current)
        for allowed in ({33}, {11, 33}, {22, 33}):
            restricted = choice(allowed)
            self.assertNotIn("replace_previous", restricted)
            with self.assertRaises(homecare_store.Conflict):
                self.save(restricted, replace_previous=True)
            with self.assertRaises(homecare_store.Conflict):
                self.save(current, replace_previous=True)
        with self.source:
            self.source.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=22")
        self.publish()
        self.assertNotIn("replace_previous", choice(None))
        with self.assertRaises(homecare_store.Conflict):
            self.save(current, replace_previous=True)
        with self.source:
            self.source.execute("UPDATE patients SET fetch_state='complete' WHERE project_id=22")
        self.publish()
        saved = self.save(choice(None), replace_previous=True)
        self.assertNotEqual(saved["professional_id"], key)
        self.assertEqual([r["project_id"] for r in self.linked()], [33])
        self.assertEqual(self.db.execute("SELECT ended_by FROM patient_professional_sources").fetchone()[0], self.actor)

    def test_0081_pins_existing_contacts_to_the_original_link_without_ending_them(self):
        older = self.root / "core-66"
        older.mkdir()
        for number, name, sql in homecare_store.migrations(homecare_modules.CORE.migrations):
            if number <= 66:
                (older / name).write_text(sql, encoding="utf-8")
        path = self.root / "older.db"
        with closing(homecare_store.connect(path, [replace(homecare_modules.CORE, migrations=older)])) as db:
            actor = records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
            with homecare_store.transaction(db):
                # Seed the released schema without invoking the current writer, which needs 0077.
                patient = homecare_testkit.old_row(db, "patients", name="合成 患者", phone="000")
                db.execute("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,registered_patient_id,created_at) VALUES(11,71,'medical',?,10)", (patient,))
                db.executemany("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) "
                               "VALUES(?,11,?,?,?)", [(patient, "unlink", actor, 20), (patient, "link", actor, 30)])
                db.executemany("INSERT INTO patient_professionals(patient_id,project_id,sender_id,sender_type,name,"
                               "profession,organization,linked_by,linked_at) VALUES(?,11,?,'staff','合成','職種','所属',?,?)",
                               [(patient, n, actor, at) for n, at in enumerate((5, 15, 25, 35), 1)])
        with closing(homecare_store.connect(path, [homecare_modules.CORE])) as db:
            rows = db.execute("SELECT patient_link_id,ended_at FROM patient_professionals ORDER BY professional_id")
            self.assertEqual([tuple(r) for r in rows], [(0, None), (-patient, None), (0, None), (2, None)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_new_registration_does_not_depend_on_hidden_former_sources_or_end_them(self):
        former = self._register_two_sources()
        old_revision = self.linked()[0]["source_revision"]
        links.unlink(self.db, self.patient, 11, actor=self.actor)
        links.unlink(self.db, self.other, 33, actor=self.actor)
        links.link(self.db, self.patient, 33, actor=self.actor)
        self.post(4, 33, name="合成 現室名")
        self.publish()
        self.server.allowed = {33}
        choice, = self.read()["items"]
        self.assertNotIn("replace_previous", choice)
        saved = self.save(choice)
        self.assertNotEqual(saved["professional_id"], former)
        self.assertEqual([r["name"] for r in self.linked()], ["合成 現室名"])
        self.assertEqual(self.read()["items"], [])
        with self.assertRaises(homecare_store.Conflict):
            self.save(choice)
        self.server.allowed = None
        with self.assertRaises(homecare_store.Conflict):
            self.end(former, source_revision=old_revision)
        self.assertNotIn("合成 旧", repr(self.read("team", extra=f"&actor={self.actor}")))
        self.assertEqual([r["project_id"] for r in self.linked()], [33])

        # Two previous decisions match. A generic confirmation must not retire either one.
        links.unlink(self.db, self.patient, 33, actor=self.actor)
        links.link(self.db, self.patient, 33, actor=self.actor)
        latest, = self.read()["items"]
        self.assertNotIn("replace_previous", latest)
        with self.assertRaises(homecare_store.Conflict):
            self.save(latest, replace_previous=True)
        self.save(latest)
        active = self.db.execute("SELECT patient_link_id FROM patient_professionals WHERE ended_at IS NULL")
        decisions = [row[0] for row in active]
        self.assertEqual(len(set(decisions)), 3)
        self.assertIn(-self.patient, decisions)
        self.assertIsNone(self.db.execute("SELECT ended_at FROM patient_professional_sources").fetchone()[0])
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_events WHERE kind='patient_professional.end'")
                         .fetchone()[0], 0)

    def test_only_external_contacts_are_offered_and_a_group_cannot_identify_a_patient(self):
        for sender in (51, 52, 53, 54):
            self.post(sender - 50, sender=sender)
        self.post(5, 44, 55)
        with self.source:
            self_identity.record_station_staff(self.source, [{"staff_id": 51, "is_self": True}, {"staff_id": 52}])
        homecare_identities.create(self.db, self.actor, "mcs_sender", "53", actor=self.actor)
        self.publish()
        self.assertEqual([row["sender_id"] for row in self.read()["items"]], ["54"])
        self.assertEqual([row["sender_id"] for row in self.directory()["items"]], ["54"])
        shared = records.create(self.db, "patient", {"name": "合成 入居者", "phone": "000"},
                                actor=self.actor, registry=REGISTRY)["patient_id"]
        links.link(self.db, shared, 44, actor=self.actor, kind="facility_group")
        self.assertEqual(self.read(patient=shared), {"projects": [], "items": []})
        with self.assertRaisesRegex(ValueError, "bad_arguments"):
            chat.answer(self.server, "GET", "professional-candidates", query="project=33")
        with self.assertRaises(ValueError) as extra:
            self.read(extra="&project=33")
        self.assertEqual(homecare_api.error_body(extra.exception), {"error": "bad_request"})

    def test_new_duplicate_room_blocks_contacts_and_changed_room_cannot_supply_visit_evidence(self):
        self.post(1)
        self.post(2, 33, sender=72)
        self.publish()
        initial, = self.read()["items"]
        with self.source:
            self.source.execute("INSERT INTO patients(project_id,karte_id,project_type,patient_name,fetch_state) "
                                "VALUES(55,71,'medical','合成 あお','complete')")
            self.source.execute("UPDATE patients SET karte_id=98 WHERE project_id=33")
        self.publish()
        self.assertEqual(self.read()["items"], [])
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(initial)
        self.assertEqual(self.linked(), [])
        read = chat.room_posts_reader(self.db, self.server.snapshot, None)
        self.assertEqual(read(self.other, "2023-11-15", "2023-11-15"), {"state": "missing", "posts": []})
        participation = chat.answer(self.server, "GET", "participation", "")
        self.assertEqual(participation["projects"], [])
        self.assertEqual(self.directory(), {"projects": [], "items": [], "identity_uncertain": False})
        self.assertEqual(self.directory(f"scope=person:{self.patient}"),
                         {"projects": [], "items": [], "identity_uncertain": False})
        self.assertEqual(participation["unmeasured"]["incomplete"], 2)
        self.server.allowed = {11, 22}
        self.assertEqual(self.read()["projects"], [11, 22])
        self.assertEqual(links.holds(self.db), {})

    def test_patient_update_changed_station_or_reused_room_invalidates_a_review(self):
        self.post(1)
        self.publish()
        initial, = self.read()["items"]
        self.post(2, 22, org="合成 新しい所属")
        self.publish()
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(initial)
        new, = self.read()["items"]
        self.assertEqual(new["organization"], "合成 新しい所属")
        records.update(self.db, "patient", self.patient, {"name": "合成 訂正", "phone": "000"},
                       expected_version=1, actor=self.actor, registry=REGISTRY)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(new)
        data = self.read()
        self.assertEqual(data["patient_version"], 2)
        choice, = data["items"]
        links.unlink(self.db, self.patient, 22, actor=self.actor)
        links.link(self.db, self.patient, 11, actor=self.actor)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(choice)
        choice, = self.read()["items"]
        with self.source:
            self.source.execute("UPDATE patients SET karte_id=99 WHERE project_id=22")
        self.publish()
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.save(choice)
        self.assertEqual(self.read()["projects"], [11])
        with self.source:
            self.source.execute("UPDATE patients SET is_archived=1 WHERE project_id=11")
        self.publish()
        self.assertEqual(self.read()["items"], [])
        self.assertEqual(self.linked(), [])

    def test_same_sender_can_be_selected_for_two_stations_and_other_patients_independently(self):
        self.post(1, org="合成 甲, 合成 乙")
        self.post(2, 33, org="合成 甲")
        self.publish()
        self.save(self.read()["items"][0])
        self.save(self.read()["items"][0])
        choice, = self.read(patient=self.other)["items"]
        self.save(choice, self.other)
        self.assertEqual(len(self.linked()), 2)
        self.assertEqual(len(self.linked(self.other)), 1)
        self.assertEqual(chat.mcs_subject("GET", "patient-organizations", "", None,
                                          {"professionals": self.linked()}), (None, [11]))
        self.end(self.linked()[0]["professional_id"])
        self.assertEqual(len(self.linked()), 1)
        self.assertEqual(len(self.linked(self.other)), 1)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_simultaneous_confirmations_save_once(self):
        self.post(1)
        self.publish()
        choice, = self.read()["items"]

        def confirm(_):
            try:
                self.save(choice)
                return "saved"
            except homecare_store.Conflict as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(confirm, range(2))), ["saved", "version_conflict"])
        self.assertEqual(len(self.linked()), 1)
