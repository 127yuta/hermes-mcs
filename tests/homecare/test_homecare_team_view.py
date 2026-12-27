"""Synthetic read and write boundaries for a patient's multiple MCS rooms."""
from contextlib import closing, contextmanager
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    import os
    from pathlib import Path
    import sys

    assert os.environ["MCS_TEST_SANDBOX"] == "1"

    def deny(event, args):
        if event.startswith(("socket.", "os.system", "subprocess.")):
            raise AssertionError(event)

    sys.addaudithook(deny)
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "mcs"), str(root / "tests/homecare")]
    import _mcs_path  # noqa: F401

import homecare_api
import homecare_links as links
import homecare_organizations as organizations
import homecare_professionals as professionals
from homecare_store import Conflict, transaction
import homecare_team_review as review
import homecare_team_view as team
import ledger
import patient_channels
import patient_context_view
import project_metadata as metadata
import self_identity
import test_mcs_professionals as fixture


class TeamViewTest(unittest.TestCase):
    def setUp(self):
        self.case = fixture.ProfessionalTest()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.db = self.case.db
        self.source = self.case.source
        self.actor = self.case.actor
        self.pid = self.case.patient
        self.now = time.time() + 1
        self.accessed = []
        self.profile = {}
        with self.source:
            self_identity.record_self_profile(self.source, {"sender_id": 99})
            self.source.execute("INSERT INTO snapshot_meta VALUES(1,'first',?)", (self.now,))

    @contextmanager
    def observe(self, projects, *, directory=None):
        rooms = {r["project_id"]: r for r in patient_channels.rooms(self.source, None)
                 if r["project_id"] in projects}
        self.accessed.append(set(rooms))
        if directory == "team":
            yield sorted(rooms), self.source, rooms, {99}, self.profile
        else:
            yield sorted(rooms), ({**row, "project_id": p} for p in rooms for row in
                                  patient_context_view.participant_posts(self.source, p, source_details=True)), {99}

    def register(self, mid=1, sender=51, **kwargs):
        self.case.post(mid, sender=sender, **kwargs)
        options = professionals.candidates(self.db, self.pid, allowed=None, observe=self.observe)
        choice, = [r for r in options["items"] if r["sender_id"] == str(sender)]
        return professionals.link(self.db, self.pid, choice["revision"], actor=self.actor,
                                  allowed=None, observe=self.observe)["professional_id"]

    def read(self, allowed=None, patients=None, **options):
        return team.read(self.db, patients, allowed=allowed, observe=self.observe, actor=self.actor, **options)

    def write(self, item, action, allowed=None):
        return review.write(self.db, dict(patient=self.pid, actor=self.actor, action=action,
                                          revision=item["revision"]), allowed=allowed, observe=self.observe)

    def test_secondary_source_requires_explicit_confirmation_and_shows_only_its_room(self):
        primary = self.register(name="秘匿元室")
        self.case.post(2, 22, name="別室表示")
        self.assertEqual(self.read({22})["items"], [])
        visible, = professionals.candidates(self.db, self.pid, allowed={22}, observe=self.observe)["items"]
        self.assertEqual(visible["name"], "別室表示")
        with self.assertRaises(Conflict):
            professionals.link(self.db, self.pid, visible["revision"], actor=self.actor,
                               allowed={22}, observe=self.observe)
        item, = [i for i in self.read()["items"] if i["kind"] == "source"]
        self.assertEqual(item["actions"], ["link_source"])
        with self.assertRaises(Conflict):
            self.write(item, "link_source", {22})
        self.write(item, "link_source")
        restricted = self.read({22})
        self.assertEqual(self.accessed[-1], {22})
        only, = restricted["items"]
        self.assertEqual((only["kind"], only["after"]["name"]), ("linked_source", "別室表示"))
        self.assertNotIn("秘匿元室", json.dumps(restricted, ensure_ascii=False))
        self.assertEqual(only["actions"], ["unlink_source"])
        self.assertFalse(only["pending"])
        self.assertEqual(professionals.candidates(self.db, self.pid, allowed={22}, observe=self.observe)["items"], [])
        self.write(only, "unlink_source", {22})
        again, = [i for i in self.read()["items"] if i["kind"] == "source"]
        def proof():
            return self.db.execute(f"SELECT {professionals.source_revision_sql('p')} FROM patient_professionals p "
                                   "WHERE professional_id=?", (primary,)).fetchone()

        prior = professionals.source_revision(proof())
        opened, = [i for i in self.read()["items"] if i["kind"] == "registered"]
        self.write(again, "link_source")
        with self.assertRaises(Conflict):
            self.write(opened, "end")
        current = professionals.source_revision(proof())
        self.assertNotEqual(prior, current)
        with self.assertRaises(Conflict):
            professionals.end(self.db, self.pid, primary, actor=self.actor, allowed={11, 22}, source_revision=prior)
        with self.assertRaises(Conflict):
            professionals.end(self.db, self.pid, primary, actor=self.actor, allowed={11}, source_revision=current)
        self.assertEqual(self.read({22})["items"][0]["kind"], "linked_source")
        professionals.end(self.db, self.pid, primary, actor=self.actor, allowed={11, 22}, source_revision=current)
        self.assertEqual(self.read({22})["items"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM patient_professional_sources "
                                         "WHERE ended_at IS NULL").fetchone()[0], 0)

    def test_post_episode_recurrence_generation_and_patient_counts(self):
        self.register(name="登録")
        self.case.post(2, name="変更", job=None)
        item, = self.read()["items"]
        self.assertEqual(item["proposal"]["profession"], "看護師")
        self.assertEqual(item["fields"], ["name"])
        self.assertEqual(team.member_review(self.db, {self.pid}, allowed={11}, observe=self.observe)[self.pid]["count"], 1)
        with self.source:
            self.source.execute("UPDATE snapshot_meta SET generation_id='second'")
        with self.assertRaises(Conflict):
            self.write(item, "keep")
        second, = self.read()["items"]
        self.assertNotEqual(item["revision"], second["revision"])
        self.write(second, "keep")
        self.case.post(3, name="変更", job=None)
        continued, = self.read()["items"]
        self.assertEqual(continued["change_key"], item["change_key"])
        self.assertFalse(continued["pending"])
        self.case.post(4, name="登録")
        self.case.post(5, name="変更", job=None)
        recurring, = self.read()["items"]
        self.assertNotEqual(recurring["change_key"], item["change_key"])
        self.assertTrue(recurring["pending"])

    def test_only_an_effective_change_advances_a_post_even_after_many_repeats(self):
        self.register(name="原登録")
        self.case.post(2, name="訂正")
        first, = self.read()["items"]
        with self.source:
            for mid in range(3, 70):
                self.case.post(mid, name="訂正")
            self.source.execute("UPDATE messages SET updated_seen=42,body_text='合成本文' WHERE message_id=69")
            self.source.execute("UPDATE messages SET sender_name='古い投稿' WHERE message_id=1")
        latest, = self.read()["items"]
        self.assertEqual(latest["change_key"], first["change_key"])
        self.assertEqual(latest["message_id"], 69)
        with self.source:
            self.source.execute("UPDATE messages SET sender_name='原登録' WHERE message_id=69")
            self.source.execute("UPDATE messages SET sender_name='訂正' WHERE message_id=69")
        corrected, = self.read()["items"]
        self.assertNotEqual(corrected["change_key"], first["change_key"])
        with self.source:
            self.source.execute("UPDATE messages SET body_state='deleted' WHERE message_id=69")
        fallback, = self.read()["items"]
        self.assertEqual(fallback["message_id"], 68)
        self.assertEqual(fallback["change_key"], corrected["change_key"])
        with self.source:
            self.source.execute("UPDATE messages SET sender_name='修正後' WHERE message_id=68")
            self.source.execute("DELETE FROM messages WHERE message_id=68")
        after_delete, = self.read()["items"]
        self.assertNotEqual(after_delete["change_key"], fallback["change_key"])
        self.assertEqual(after_delete["message_id"], 67)
        with self.source:
            self.source.execute("UPDATE messages SET sender_name='再訂正' WHERE message_id=67")
            self.source.execute("UPDATE messages SET project_id=22 WHERE message_id=67")
        moved, = [r for r in self.read()["items"] if r["kind"] == "post"]
        self.assertNotEqual(moved["change_key"], after_delete["change_key"])
        self.assertEqual(moved["message_id"], 66)
        self.case.post(70, project=44)
        self.case.post(71, project=44, name="グループ")
        self.assertIsNone(self.source.execute("SELECT 1 FROM team_post_versions WHERE project_id=44").fetchone())

    def test_coverage_separates_partial_round_and_attempt_span(self):
        rooms = {11: dict(state="failed", last_complete_at=500, attempted_at=1500, attempt_finished_at=1510,
                          waiting=False, carryover=False, round_at=1490, round_seconds=20),
                 22: dict(state="stale", last_complete_at=100, attempted_at=100, attempt_finished_at=104,
                          waiting=True, carryover=True, round_at=1490, round_seconds=20)}
        metrics = team._metrics(rooms, 86400 + 100)
        self.assertEqual((metrics["complete_24h"], metrics["complete_48h"]), (1, 2))
        self.assertEqual(metrics["attempt_span_seconds"], 1410)
        self.assertNotIn("round_seconds", metrics)
        self.assertEqual((metrics["waiting"], metrics["carryover"]), (1, 1))
        rooms[33] = dict(state="unknown")
        metrics = team._metrics(rooms, 86400 + 100)
        self.assertEqual((metrics["carryover_known"], metrics["carryover_unknown"]), (1, 1))
        self.assertIsNone(metrics["carryover"])
        self.assertIsNone(metrics["waiting"])
        self.assertEqual((metrics["waiting_known"], metrics["waiting_unknown"]), (1, 1))
        self.assertIsNone(metrics["attempt_span_seconds"])

    def test_existing_patient_routes_verify_primary_room_before_returning_contacts(self):
        self.register(sender=811, name="合成非表示氏名", org="合成非表示所属")
        self.case.post(2, 22, sender=812, name="合成閲覧可")
        choice, = professionals.candidates(self.db, self.pid, allowed=None, observe=self.observe)["items"]
        professionals.link(self.db, self.pid, choice["revision"], actor=self.actor, allowed=None, observe=self.observe)
        rooms = {r["project_id"]: r for r in patient_channels.rooms(self.source, None)}

        def check(expected, *, allowed=None):
            for route, extra in (("patient-organizations", {"professionals": "1"}),
                                 ("sheet", {}), ("sheet", {"part": "details"}), ("patient", {"register": "1"})):
                with self.subTest(route=route, params=extra, allowed=allowed):
                    calls = []

                    def publication():
                        calls.append(True)
                        return list(rooms.values())

                    result = homecare_api.read(self.db, route, {"patient": str(self.pid), **extra},
                        registry=fixture.REGISTRY, allowed=allowed, mcs_patients=publication)
                    self.assertLessEqual(len(calls), 1)
                    if route == "patient":
                        result = result["register"]["patient-organizations"]["data"]
                    rows = result["professionals"]
                    self.assertEqual({r["sender_id"] for r in rows}, expected)
                    if "811" not in expected:
                        self.assertNotIn("合成非表示", repr(rows))

        check({"811", "812"})
        check({"812"}, allowed={22})
        primary = rooms.pop(11)
        check({"812"})
        for change in ({"fetch_state": "forbidden"}, {"fetch_reason": "access_revoked"},
                       {"is_archived": 1}, {"karte_id": 771}):
            rooms[11] = {**primary, **change}
            check({"812"})
        rooms[11] = primary
        with transaction(self.db):
            self.db.execute("UPDATE mcs_patient_channels SET hold_reason='inactive' WHERE project_id=11")
        check({"812"})
        with transaction(self.db):
            self.db.execute("UPDATE mcs_patient_channels SET hold_reason=NULL WHERE project_id=11")
        check({"811", "812"})
        links.unlink(self.db, self.pid, 11, actor=self.actor)
        links.link(self.db, self.pid, 11, actor=self.actor)
        check(set())
        # Same source, no secondary evidence: replacing one entry must leave the other untouched.
        choice, = professionals.candidates(self.db, self.pid, allowed={11}, observe=self.observe)["items"]
        self.assertTrue(choice["replace_previous"])
        professionals.link(self.db, self.pid, choice["revision"], actor=self.actor, allowed={11},
                           observe=self.observe, replace_previous=True)
        check({"811"})
        self.assertEqual(self.db.execute("SELECT count(*) FROM patient_professionals WHERE ended_at IS NULL")
                         .fetchone()[0], 2)

    def test_relink_requires_fresh_explicit_replacement_of_all_visible_sources(self):
        old = self.register(name="旧登録")
        self.case.post(2, 22, name="旧出典")
        secondary, = [i for i in self.read()["items"] if i["kind"] == "source"]
        self.write(secondary, "link_source")
        links.unlink(self.db, self.pid, 11, actor=self.actor)
        links.link(self.db, self.pid, 11, actor=self.actor)
        self.case.post(3, name="新しい表示")
        self.case.post(4, 22, name="別室の表示")

        def candidate(allowed=None):
            data = homecare_api.read(self.db, "professional-candidates", {"patient": str(self.pid)},
                registry=fixture.REGISTRY, allowed=allowed, professional_posts=self.observe)
            item, = data["items"]
            self.assertNotIn("旧登録", repr(item))
            self.assertNotIn("旧出典", repr(item))
            return item

        def submit(item, allowed=None, **values):
            return homecare_api.write(self.db, "patient-professional.link", {
                "actor": self.actor, "patient": self.pid, "revision": item["revision"], **values},
                registry=fixture.REGISTRY, allowed=allowed, professional_posts=self.observe)["record"]

        original = candidate()
        self.assertIs(original["replace_previous"], True)
        with self.assertRaises(Conflict):
            submit(original)
        with self.assertRaises(ValueError):
            submit(original, replace_previous=1)
        for allowed in ({11}, {22}):
            restricted = candidate(allowed)
            self.assertNotIn("replace_previous", restricted)
            with self.assertRaises(Conflict):
                submit(restricted, allowed, replace_previous=True)
            with self.assertRaises(Conflict):
                submit(original, allowed, replace_previous=True)
            # The old registration is neither disclosed nor ended by a new room's operator.
            with self.assertRaisesRegex(RuntimeError, "separate"):
                with transaction(self.db):
                    created = submit(restricted, allowed)
                    self.assertNotEqual(created["professional_id"], old)
                    self.assertEqual(self.db.execute("SELECT count(*) FROM patient_professionals "
                                                     "WHERE ended_at IS NULL").fetchone()[0], 2)
                    self.assertIsNone(self.db.execute("SELECT ended_at FROM patient_professional_sources").fetchone()[0])
                    raise RuntimeError("separate")
        links.unlink(self.db, self.pid, 11, actor=self.actor)
        links.link(self.db, self.pid, 11, actor=self.actor)
        with self.assertRaises(Conflict):
            submit(original, replace_previous=True)
        current = candidate()
        with patch.object(professionals, "audit", side_effect=[None, RuntimeError("rollback")]):
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                submit(current, replace_previous=True)
        self.assertIsNone(self.db.execute("SELECT ended_at FROM patient_professionals").fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT ended_at FROM patient_professional_sources").fetchone()[0])
        record = submit(current, replace_previous=True)
        self.assertNotEqual(old, record["professional_id"])
        before, after = self.db.execute("SELECT * FROM patient_professionals ORDER BY professional_id")
        self.assertEqual((before["professional_id"], before["ended_by"]), (old, self.actor))
        self.assertEqual((after["name"], after["project_id"], after["ended_at"]), ("別室の表示", 22, None))
        self.assertEqual(self.db.execute("SELECT ended_at FROM patient_professional_sources").fetchone()[0],
                         before["ended_at"])
        with self.assertRaises(Conflict):
            submit(current, replace_previous=True)
        self.assertEqual(professionals.candidates(self.db, self.pid, allowed=None, observe=self.observe)["items"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM patient_professionals WHERE ended_at IS NULL")
                         .fetchone()[0], 1)

    def test_member_counts_open_only_registered_visible_patients_once(self):
        def counts(patients, allowed=None):
            return team.member_review(self.db, patients, allowed=allowed, actor=self.actor, observe=self.observe)

        page = {self.pid, self.case.other}
        statements = []
        self.db.set_trace_callback(statements.append)
        self.addCleanup(self.db.set_trace_callback, None)
        self.assertEqual(counts(page), {})
        self.assertEqual(len(statements), 1)
        self.assertEqual(self.accessed, [])
        self.register()
        self.case.post(2, name="再確認")
        self.accessed.clear()
        self.assertEqual(counts({self.case.other}), {})
        self.assertEqual(counts(page, {22, 33}), {})
        self.assertEqual(counts(set()), {})
        self.assertEqual(self.accessed, [])
        self.assertEqual(counts(page)[self.pid]["count"], 1)
        self.assertEqual(self.accessed, [{11, 22}])
        self.case.post(3, 33, sender=52)
        other, = professionals.candidates(self.db, self.case.other, allowed=None, observe=self.observe)["items"]
        professionals.link(self.db, self.case.other, other["revision"], actor=self.actor,
                           allowed=None, observe=self.observe)
        self.case.post(4, 33, sender=52, name="他室で変更")
        self.accessed.clear()
        statements.clear()
        self.assertEqual(set(counts(page, {11, 33})), page)
        self.assertEqual(self.accessed, [{11, 33}])
        self.assertEqual(sum("max(linked_at)" in sql for sql in statements), 1)
        self.assertEqual(sum("FROM patient_professionals p WHERE patient_id IN" in sql for sql in statements), 1)
        self.assertEqual(set(counts({self.pid})), {self.pid})
        self.assertEqual(self.accessed[-1], {11, 22})
        with transaction(self.db):
            self.db.execute("UPDATE patient_professionals SET linked_at=0 WHERE patient_id=?", (self.pid,))
        self.accessed.clear()
        self.assertEqual(counts({self.pid}), {})
        self.assertEqual(self.accessed, [])

    def test_no_active_registration_skips_counts_but_keeps_patient_phone_warning(self):
        professional = self.register()
        with transaction(self.db):
            org = organizations.create_tx(self.db, {"name": "合成連絡先", "kind": "other", "phone": "000"},
                                          actor=self.actor)["organization_id"]
            link = organizations.link_tx(self.db, {"patient_id": self.pid, "organization_id": org,
                "relation": "other", "started_on": "2020-01-01"}, actor=self.actor)["link_id"]
        item, = self.read(patients={self.pid})["items"]
        review.write(self.db, dict(patient=self.pid, actor=self.actor, action="bind",
                                   link_id=link, revision=item["revision"]), allowed=None, observe=self.observe)
        professionals.end(self.db, self.pid, professional, actor=self.actor, allowed=None)
        self.accessed.clear()
        self.assertEqual(team.member_review(self.db, {self.pid}, allowed=None, observe=self.observe), {})
        self.assertEqual(self.accessed, [])
        self.assertEqual(self.read(patients={self.pid})["phone_warnings"], [{"link_id": link, "contact_id": None}])
        self.assertEqual(self.read({22}, patients={self.pid})["phone_warnings"], [])

    def test_one_batch_for_many_registrations_and_visible_scope(self):
        for key in range(1, 13):
            self.register(mid=key, sender=key+100, org=f"合成 {key}")
        statements = []
        self.source.set_trace_callback(statements.append)
        self.addCleanup(self.source.set_trace_callback, None)
        result = self.read(limit=4, offset=3)
        self.assertEqual((result["total"], result["more"], len(result["items"])), (12, True, 4))
        self.assertEqual(len([s for s in statements if "FROM messages p" in s]), 1)
        self.assertEqual(result["projects"], [11, 22, 33])
        self.assertEqual(self.read(organization="合成 3")["total"], 1)
        self.assertEqual(self.read(patients={self.case.other})["items"], [])
        self.assertEqual(self.accessed[-1], {33})
        self.assertEqual(self.read(set())["projects"], [])

    def collect_directory(self, day, users):
        at = self.now + day * 86400
        client = SimpleNamespace(_get=lambda *a, **kw: {"users": users, "paginate": {
            "has_next": False, "total_entries": len(users)}})
        with patch.object(metadata, "time", SimpleNamespace(time=lambda: at)):
            result = metadata._directory_walk(self.case.store, client, 11, (71, "medical"), lambda: None, account_id=99)
            self.assertIsNotNone(result)
        return self.read({11}, now=at + 1)

    def test_waiting_follows_attempts_even_when_collection_fails(self):
        self.assertEqual(self.read({11}, now=self.now)["metrics"]["waiting"], 1)
        self.collect_directory(0, [{"id": 51, "type": "staff"}])
        failed_at = self.now + 86400
        client = SimpleNamespace(_get=lambda *a, **kw: {"users": [], "paginate": {
            "has_next": False, "total_entries": 1}})
        with patch.object(metadata, "time", SimpleNamespace(time=lambda: failed_at)):
            complete, _ = metadata._directory_walk(self.case.store, client, 11, (71, "medical"),
                                                   lambda: None, account_id=99)
        self.assertFalse(complete)
        for age, waiting, covered in ((3600, 0, 1), (86399, 0, 1), (86400, 1, 0)):
            with self.subTest(age=age):
                metrics = self.read({11}, now=failed_at + age)["metrics"]
                self.assertEqual((metrics["failed"], metrics["waiting"]), (1, waiting))
                self.assertEqual((metrics["complete_24h"], metrics["complete_48h"]), (0, covered))

    def test_restart_keeps_only_the_scheduling_interval_for_the_same_visible_room(self):
        import member_epoch
        from member_observations import account_generation

        self.now = 1798353730  # Fixed away from the separate midnight expiry.
        self.collect_directory(0, [{"id": 51, "type": "staff", "station": {"name": "合成旧事業所"}}])
        for boundary in (86400, 172800):
            active = self.read({11}, now=self.now + boundary - 60)
            self.assertEqual(active["valid_for_seconds"], 60)
        member_epoch.invalidate(self.case.path)
        member_epoch.synchronize(self.source, enabled=False)
        member_epoch.invalidate(self.case.path)
        member_epoch.synchronize(self.source, enabled=True)
        self.assertTrue(member_epoch.matches(self.source, self.case.path))

        def check(age, expected):
            result = self.read({11}, patients={self.pid}, now=self.now + age)
            m = result["metrics"]
            self.assertEqual((m["waiting"], m["waiting_known"], m["waiting_unknown"]),
                             (expected, expected or 0, int(expected is None)))
            self.assertEqual((m["unknown"], m["complete_24h"], m["complete_48h"]), (1, 0, 0))
            room, = result["rooms"]
            self.assertIsNone(room["attempted_at"])
            self.assertIsNone(room["last_success_at"])
            self.assertNotIn("waiting", room)
            self.assertNotIn("_waiting_due", repr(result))
            ttl = min(300, 86400 - age) if expected == 0 else 300
            self.assertEqual(result["valid_for_seconds"], ttl)
            self.assertEqual(result["valid_until"], self.now + age + ttl)
            self.assertEqual(result["items"], [])
            self.assertNotIn("合成旧事業所", repr(result))

        for generation in ("", account_generation(98)):
            self.profile["directory_generation"] = generation
            check(86340, None)
        self.profile["directory_generation"] = account_generation(99)
        anonymous = team.read(self.db, None, allowed={11}, observe=self.observe, now=self.now + 86340)
        self.assertEqual(anonymous["valid_for_seconds"], 300)
        for age in (3600, 86340, 86399, 86400):
            previous = metadata._directory_attempts(self.source, 11)[11][1]
            check(age, int(self.now + age - previous >= metadata.CLINICAL_REFRESH_S))
        other = self.read({22}, now=self.now + 3600)
        self.assertEqual(other["projects"], [22])
        self.assertEqual(other["metrics"]["waiting"], 1)
        with self.source:
            self.source.execute("UPDATE patients SET karte_id=72 WHERE project_id=11")
        # A reassigned room no longer proves the earlier attempt belongs to this patient.
        from member_observations import read_team
        rebound = {11: dict(project_id=11, project_type="medical", karte_id=72)}
        self.assertIsNone(read_team(self.source, rebound, now=self.now + 3600)[11]["waiting"])

    def test_blank_profession_keeps_missing_and_returned_for_one_external_registration(self):
        contact = self.register(kind="user", org="外部甲")
        for mid, uid in enumerate((52, 53, 54), 2):
            self.register(mid=mid, sender=uid, kind="user", org="外部甲")
        self.case.post(5, sender=54, kind="user", org="外部乙")
        post, = [r for r in self.read()["items"] if r["kind"] == "post"]
        self.write(post, "add")
        self.profile["organizations"] = ["内部"]

        def collect(day):
            # Keep a bystander in the room. An abrupt zero would put the whole comparison on hold.
            offices = {51: "外部甲", 52: "外部甲", 53: "内部", 54: "外部丙", 55: "未登録"}
            users = [{"id": uid, "type": "user", "is_self": uid == 52, "station": {"name": org},
                      "specialist_categories": None if day else [{"name": "看護師"}]}
                     for uid, org in offices.items() if day != 2]
            return self.collect_directory(day, [*users, {"id": 56, "type": "staff"}])

        collect(0)
        self.assertEqual(collect(1)["metrics"]["pending"], 0)
        for day, kind in ((2, "missing"), (3, "returned")):
            with self.subTest(kind=kind):
                result = collect(day)
                rows = [r for r in result["items"] if r["source"] == "roster"]
                self.assertEqual([(r["kind"], r["professional_id"]) for r in rows], [(kind, contact)])
                self.assertTrue(rows[0]["pending"])
                self.assertEqual(result["metrics"]["pending"], 1)
                counts = team.member_review(self.db, {self.pid}, allowed={11}, observe=self.observe,
                                            now=self.now + day * 86400 + 1)
                self.assertEqual(counts[self.pid]["count"], 1)

    def test_blank_profession_keeps_only_registered_external_user_facility_change(self):
        contact = self.register(kind="user", org="外部甲")
        self.register(mid=2, sender=52, kind="user", org="外部甲")
        self.register(mid=3, sender=53, kind="user", org="外部甲")
        self.profile["organizations"] = ["内部"]

        def collect(day, org, jobs):
            users = [{"id": uid, "type": "user", "is_self": uid == 52 and day == 2,
                      "station": {"name": "内部" if uid == 53 and day == 2 else org},
                      "specialist_categories": jobs} for uid in (51, 52, 53, 54)]
            return self.collect_directory(day, users)

        collect(0, "外部甲", [{"name": "看護師"}])
        changed = collect(1, "外部乙", [{"name": "看護師"}])
        first, = [r for r in changed["items"] if r["kind"] == "facility" and r["professional_id"] == contact]
        latest = collect(2, "外部乙", None)
        # Neither the self and internal records nor the unregistered user qualify for the exception.
        row, = [r for r in latest["items"] if r["source"] == "roster"]
        self.assertEqual((row["kind"], row["professional_id"], row["fields"]), ("facility", contact, ["organization"]))
        self.assertEqual((row["before"]["organization"], row["after"]["organization"]), ("外部甲", "外部乙"))
        self.assertEqual(row["after"]["profession"], "")
        self.assertEqual(row["change_key"], first["change_key"])
        self.assertTrue(row["continued"])
        self.assertTrue(row["pending"])
        self.assertEqual(latest["metrics"]["pending"], 1)
        counts = team.member_review(self.db, {self.pid}, allowed={11}, observe=self.observe,
                                    now=self.now + 2 * 86400 + 1)
        self.assertEqual(counts[self.pid]["count"], 1)

    def test_directory_changes_only_from_comparable_successes(self):
        self.register(kind="user", org="旧")
        store = self.enterContext(closing(ledger.Ledger(str(self.case.path))))

        def collect(at, org):
            users = [{"id": 51, "type": "user", "station": {"name": org},
                      "specialist_categories": [{"name": "看護師"}]}]
            client = SimpleNamespace(_get=lambda *a, **kw: {"users": users, "paginate": {
                "has_next": False, "total_entries": 1}})
            with patch.object(metadata, "time", SimpleNamespace(time=lambda: at)):
                metadata._directory_walk(store, client, 11, (71, "medical"), lambda: None, account_id=99)

        collect(self.now, "旧")
        baseline = self.read({11}, now=self.now)
        self.assertEqual(baseline["metrics"]["baseline"], 1)
        self.assertEqual(baseline["metrics"]["pending"], 0)
        collect(self.now + 86400, "新")
        current = self.read({11}, now=self.now + 86401)
        change = current["items"][0]
        self.assertEqual((change["kind"], change["after"]["organization"]), ("facility", "新"))
        self.assertTrue(change["pending"])
        self.profile["directory_generation"] = ""
        disabled = self.read({11}, now=self.now + 86401, patients={self.pid})
        self.assertEqual(disabled["metrics"]["unknown"], 1)
        self.assertEqual(disabled["metrics"]["pending"], 0)
        self.assertEqual(disabled["rooms"][0]["state"], "unknown")
        self.assertEqual(disabled["phone_warnings"], [])
        self.profile.clear()
        stale = self.read({11}, now=self.now + 2*86400)
        self.assertEqual(stale["metrics"]["complete_24h"], 0)
        self.assertEqual(stale["metrics"]["complete_48h"], 1)
        self.assertEqual(stale["metrics"]["pending"], 0)
        self.assertEqual(stale["metrics"]["stale"], 1)
        historical, = [r for r in stale["items"] if r["kind"] == "facility"]
        self.assertTrue(historical["historical"])
        self.assertEqual(historical["actions"], [])
        self.assertIsNone(stale["metrics"]["carryover"])


if __name__ == "__main__":
    unittest.main()
