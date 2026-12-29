"""Atomic team decisions with a synthetic observation source and the real core-only ledger."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import homecare_auth
import homecare_catalog
import homecare_links as links
from homecare_modules import Registry
import homecare_organizations as organizations
import homecare_professionals as professionals
import homecare_records as records
from homecare_store import Conflict, connect, transaction
import homecare_team_review as review
from mcs_util import payload_hash


class TeamReviewTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        registry = Registry([], bundled=homecare_catalog.AVAILABLE.values())
        self.db = self.enterContext(closing(connect(root / "care.db", registry.modules)))

        def create(kind, name, actor=None):
            values = {"name": name, **({"phone": "000"} if kind == "patient" else {})}
            return records.create(self.db, kind, values, actor=actor, registry=registry)[kind + "_id"]

        self.actor = create("staff", "合成 甲")
        self.second = create("staff", "合成 乙", self.actor)
        self.patient = create("patient", "合成 患者", self.actor)
        self.other = create("patient", "合成 他患者", self.actor)
        links.link(self.db, self.patient, 11, actor=self.actor)
        links.link(self.db, self.other, 22, actor=self.actor)
        with transaction(self.db):
            self.original = self.db.execute(
                "INSERT INTO patient_professionals(patient_id,project_id,sender_id,sender_type,name,profession,"
                "organization,linked_by,linked_at,patient_link_id) VALUES(?,11,123,'staff','合成 旧名','看護師','合成 旧所属',?,?,1)",
                (self.patient, self.actor, time.time())).lastrowid
            self.org = organizations.create_tx(self.db, {"name": "合成 手入力", "kind": "other", "phone": "000"},
                                               actor=self.actor)["organization_id"]
            self.contact = organizations.add_contact_tx(
                self.db, {"organization_id": self.org, "name": "合成 手入力担当", "phone": "111"}, actor=self.actor
            )["contact_id"]

            def attach(patient):
                return organizations.link_tx(self.db, {"patient_id": patient, "organization_id": self.org,
                    "contact_id": self.contact, "relation": "other", "started_on": "2020-01-01"},
                    actor=self.actor)["link_id"]

            self.link = attach(self.patient)
            self.unrelated = attach(self.other)
        self.visit = self.source_kind = None
        self.kind = "post"
        self.episode = "change-1"
        self.proposal = {"name": "合成 新名", "profession": "薬剤師", "organization": "合成 新所属"}
        self.enterContext(patch("homecare_team_view.read", self.sample, create=True))

    def sample(self, db, patients, *, actor, allowed, observe, limit, binding_risks):
        self.assertIsNone(limit)
        self.assertTrue(db.in_transaction)
        self.assertEqual(patients, {self.patient})
        return {"items": self.items(actor, binding_risks)}

    def items(self, actor=None, binding_risks=None):
        rows = []
        for row in self.db.execute("SELECT * FROM patient_professionals WHERE ended_at IS NULL ORDER BY professional_id"):
            data = dict(row)
            rows.append({"patient_id": self.patient, "professional_id": row["professional_id"], "project_id": 11,
                         "kind": self.kind, "patient_version": 1, "link_id": 1, "linked_at": 0,
                         "change_key": self.episode,
                         "proposal": self.proposal, "revision": payload_hash([data, self.proposal, self.episode]),
                         "actions": ["keep", "hold", "later", "spelling", "update", "add", "end"]})
        for row in rows:
            row["next_visit"] = self.visit
            if self.source_kind:
                row.update(kind=self.source_kind, project_id=33, message_id=104, observed_at=100,
                           after={"name": "合成 別室名", "organization": "合成 別室所属", "profession": ""},
                           actions=["link_source", "unlink_source", "verify_phone"], source_id=1)
        review.decorate(self.db, actor or self.actor, rows, owners={11: self.patient}, binding_risks=binding_risks)
        return rows

    def save(self, action, *, actor=None, revision=None, allowed=None, **extra):
        body = {"actor": actor or self.actor, "patient": self.patient, "action": action,
                "revision": revision or self.items(actor)[0]["revision"], **extra}
        return review.write(self.db, body, allowed=allowed, observe=object())

    def test_shared_review_private_deferral_and_recurrence(self):
        other_revision = self.items(self.second)[0]["revision"]
        self.save("later")
        self.assertTrue(self.items()[0]["deferred"])
        self.assertFalse(self.items(self.second)[0]["deferred"])
        self.assertEqual(self.items(self.second)[0]["history"], [])
        self.save("hold", actor=self.second, revision=other_revision)
        self.assertFalse(self.items()[0]["deferred"])
        self.assertEqual(self.items()[0]["review"]["action"], "hold")
        stale = self.items(self.second)[0]["revision"]
        self.save("keep")
        self.assertEqual(self.items(self.second)[0]["review"]["action"], "keep")
        with self.assertRaises(Conflict):
            self.save("spelling", actor=self.second, revision=stale)
        self.episode = "returned-after-resolution"
        self.assertIsNone(self.items()[0]["review"])
        self.save("spelling")
        self.assertEqual(self.items(self.second)[0]["review"]["action"], "spelling")
        with self.assertRaises(sqlite3.IntegrityError), transaction(self.db):
            self.db.execute("DELETE FROM patient_team_reviews")

    def test_person_and_phone_confirmation_are_independent_and_versioned(self):
        with self.assertRaises(Conflict):
            self.save("bind", link_id=self.unrelated, contact_id=self.contact)
        with self.assertRaises(Conflict):
            self.save("verify_phone")
        self.save("bind", link_id=self.link, contact_id=self.contact)
        self.assertTrue(self.items()[0]["phone"]["person_verified"])
        self.assertFalse(self.items()[0]["phone"]["verified"])
        self.save("verify_phone", actor=self.second)
        self.assertTrue(self.items()[0]["phone"]["verified"])
        old = self.items()[0]["revision"]
        with transaction(self.db):
            organizations.update_contact_tx(self.db, self.contact, {"phone": "222"}, expected_version=1, actor=self.actor)
        self.assertFalse(self.items()[0]["phone"]["verified"])
        self.assertTrue(self.items()[0]["phone"]["person_verified"])
        with self.assertRaises(Conflict):
            self.save("verify_phone", revision=old)
        self.save("verify_phone")
        with transaction(self.db):
            organizations.update_contact_tx(self.db, self.contact, {"name": "合成 改名"}, expected_version=2, actor=self.actor)
        self.assertFalse(self.items()[0]["phone"]["person_verified"])
        with self.assertRaises(Conflict):
            self.save("verify_phone")
        self.save("bind", link_id=self.link, contact_id=None)
        self.assertEqual(self.items()[0]["phone"]["phone"], "000")
        self.save("verify_phone")
        self.save("unbind")
        self.assertIsNone(self.items()[0]["phone"])

    def test_replace_rolls_back_with_audit_failure_and_keeps_manual_phone_unconfirmed(self):
        self.save("bind", link_id=self.link, contact_id=self.contact)
        self.save("verify_phone")
        before = self.items()[0]
        with patch.object(review, "audit", side_effect=[None, sqlite3.OperationalError("synthetic")]):
            with self.assertRaises(sqlite3.OperationalError):
                self.save("update")
        self.assertEqual(self.items()[0], before)
        result = self.save("update", name="無視", organization="無視")
        self.assertNotEqual(result["professional_id"], self.original)
        old, new = self.db.execute("SELECT * FROM patient_professionals ORDER BY professional_id")
        self.assertEqual(old["ended_by"], self.actor)
        self.assertEqual(new["name"], "合成 新名")
        self.assertEqual(new["organization"], "合成 新所属")
        self.assertFalse(self.items()[0]["phone"]["verified"])
        self.assertFalse(self.items()[0]["phone"]["person_verified"])
        self.assertEqual(self.items()[0]["history"][0]["action"], "update")
        self.assertEqual(self.db.execute("SELECT name FROM organization_contacts").fetchone()[0], "合成 手入力担当")
        self.assertEqual(self.db.execute("SELECT count(*) FROM patient_organizations").fetchone()[0], 2)
        with self.assertRaises(Conflict):
            self.save("update", revision=before["revision"])

    def test_parallel_affiliation_duplicate_and_end(self):
        self.save("add")
        self.assertEqual(len(self.items()), 2)
        for action in ("add", "update"):
            with self.assertRaises(Conflict):
                self.save(action)
        self.save("end")
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM patient_team_reviews").fetchone()[0], 2)

    def test_scope_rights_and_changed_source_refuse_before_mutation(self):
        old = self.items()[0]["revision"]
        with homecare_auth.bounded("read_only"), self.assertRaisesRegex(ValueError, "auth_required"):
            self.save("update")
        with self.assertRaisesRegex(ValueError, "actor_required"):
            self.save("keep", actor=999)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.save("keep", allowed={22})
        with self.assertRaises(Conflict):
            self.save("keep", actor=self.second, revision=old)
        self.proposal["profession"] = "合成 別職種"
        with self.assertRaises(Conflict):
            self.save("update", revision=old)
        links.unlink(self.db, self.patient, 11, actor=self.actor)
        with self.assertRaises(Conflict):
            self.save("update")
        self.assertFalse(self.db.execute("SELECT 1 FROM patient_team_reviews").fetchone())

    def test_other_room_can_only_remove_its_own_explicit_source_without_private_history(self):
        self.save("keep")
        self.save("bind", link_id=self.link, contact_id=self.contact)
        self.source_kind = "source"
        self.assertEqual(self.items()[0]["actions"], ["link_source"])
        rooms = [{"kind": "patient_room", "patient_id": self.patient, "project_id": pid} for pid in (11, 33)]
        with patch.object(links, "current_rows", return_value=rooms):
            with self.assertRaises(Conflict):
                self.save("link_source", allowed={33})
            self.save("link_source", allowed={11, 33})
            with self.assertRaises(Conflict):
                self.save("link_source", allowed={11, 33})
            source = self.db.execute("SELECT * FROM patient_professional_sources").fetchone()
            self.assertEqual((source["name"], source["message_id"]), ("合成 別室名", 104))
            self.source_kind = "linked_source"
            secondary = self.items(self.second)[0]
            self.assertEqual(secondary["history"], [])
            self.assertIsNone(secondary["review"])
            self.assertIsNone(secondary["phone"])
            self.assertEqual(secondary["contacts"], [])
            self.assertEqual(secondary["actions"], ["unlink_source"])
            with self.assertRaises(Conflict):
                self.save("unlink_source", allowed={11})
            self.save("unlink_source", actor=self.second, allowed={33})
            self.assertEqual(self.db.execute("SELECT ended_by FROM patient_professional_sources").fetchone()[0],
                             self.second)
            self.source_kind = None
            self.assertEqual(self.items()[0]["phone"]["phone"], "111")
            self.assertEqual(self.items()[0]["review"]["action"], "keep")

    def test_count_only_decisions_do_not_revive_older_holds_or_read_contact_details(self):
        from homecare_team_view import _pending

        def pending(actor, expected):
            statements = []
            full = self.items(actor)[0]
            item = {key: full[key] for key in ("professional_id", "project_id", "patient_id", "kind",
                                                "change_key", "link_id", "next_visit")}
            item["historical"] = full["historical"] = False
            other = dict(item, change_key="unrelated")
            self.db.set_trace_callback(statements.append)
            try:
                review.apply_count_decisions(self.db, actor, [item, other])
            finally:
                self.db.set_trace_callback(None)
            self.assertEqual(_pending(item), expected)
            self.assertEqual(_pending(full), expected)
            self.assertTrue(_pending(other))
            self.assertEqual(sum("WITH wanted" in s for s in statements), 1)
            self.assertNotRegex(" ".join(statements), r"(?i)organization_contacts|JOIN staff|phone_digest|LIMIT 12")

        with patch.object(review, "site_today", return_value="2030-03-10"):
            self.save("later", until="2030-03-15")
            pending(self.actor, False)
            pending(self.second, True)
            self.save("later")
            pending(self.actor, True)
            self.save("later", until="2030-03-15")
            self.save("hold", actor=self.second, until="2030-03-12")
            for n in range(15):
                self.episode = "other-" + str(n)
                self.save("keep")
            self.episode = "change-1"
            pending(self.actor, False)
            pending(None, False)
        with patch.object(review, "site_today", return_value="2030-03-12"):
            pending(self.actor, True)
            pending(None, True)

    def test_expiry_and_latest_state_survive_history_limit(self):
        with patch.object(review, "site_today", return_value="2030-03-10"):
            self.save("bind", link_id=self.link, contact_id=None)
            self.save("verify_phone")
            self.save("later")
            self.assertEqual(self.items()[0]["deferred_until"], "2030-03-11")
            self.save("later")
            self.assertFalse(self.items()[0]["deferred"])
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.save("hold", until="2030-03-09")
            self.visit = "2030-03-13"
            self.save("hold", until="2030-03-15")
            self.assertEqual(self.items(self.second)[0]["review"]["until"], self.visit)
            for n in range(15):
                self.episode = str(n)
                self.save("keep")
            self.episode = "change-1"
            current = self.items()[0]
            self.assertEqual(len(current["history"]), 12)
            self.assertTrue(current["phone"]["verified"])
            self.assertEqual(current["review"]["action"], "hold")
            self.save("later", until="2030-03-12")
            self.assertTrue(self.items()[0]["deferred"])
        with patch.object(review, "site_today", return_value="2030-03-13"):
            self.assertIsNone(self.items()[0]["review"])
            self.assertFalse(self.items()[0]["deferred"])
            self.assertNotIn("later", self.items()[0]["actions"])
            self.assertNotIn("hold", self.items()[0]["actions"])


    def warnings(self):
        return review.phone_warnings(self.db, {11: self.patient}, self.items())

    def test_old_termination_keeps_only_the_visible_explicit_direct_number_under_review(self):
        self.save("bind", link_id=self.link, contact_id=self.contact)
        warning = [{"link_id": self.link, "contact_id": self.contact}]
        self.assertEqual(self.warnings(), warning)
        self.save("verify_phone")
        self.assertEqual(self.warnings(), [])
        with transaction(self.db):
            organizations.update_contact_tx(self.db, self.contact, {"phone": "333"}, expected_version=1, actor=self.actor)
        self.assertEqual(self.warnings(), warning)
        self.save("verify_phone")
        self.assertEqual(self.warnings(), [])
        self.save("add")
        professionals.end(self.db, self.patient, self.original, actor=self.actor, allowed={11})
        self.assertEqual(self.warnings(), warning)
        self.assertEqual(review.phone_warnings(self.db, {33: self.patient}, self.items()), [])
        self.save("bind", link_id=self.link, contact_id=self.contact)
        self.assertEqual(self.warnings(), warning)
        self.save("verify_phone")
        self.assertEqual(self.warnings(), [])
        self.save("end")
        self.assertEqual(self.warnings(), warning)

    def test_unbinding_or_switching_a_direct_line_never_confirms_the_remaining_number(self):
        direct = {"link_id": self.link, "contact_id": self.contact}
        main = {"link_id": self.link, "contact_id": None}
        self.save("bind", **direct)
        self.save("unbind")
        self.assertIsNone(self.items()[0]["phone"])
        self.assertEqual(self.warnings(), [direct])
        self.save("bind", **direct)
        self.save("verify_phone")
        self.assertEqual(self.warnings(), [])
        self.save("bind", **main)
        self.assertEqual(self.warnings(), [main, direct])
        self.save("verify_phone")
        self.assertEqual(self.warnings(), [direct])
        self.save("unbind")
        self.assertEqual(self.warnings(), [main, direct])
        self.assertEqual(review.phone_warnings(self.db, {33: self.patient}, self.items()), [])

    def test_unconfirmed_change_and_update_cannot_reuse_old_verification(self):
        warning = [{"link_id": self.link, "contact_id": None}]
        self.save("bind", link_id=self.link)
        self.save("verify_phone")
        for kind in ("missing", "facility"):
            self.kind = kind
            self.assertEqual(self.warnings(), warning)
            self.assertFalse(self.items()[0]["phone"]["person_verified"])
            self.save("bind", link_id=self.link)
            self.save("verify_phone")
            self.assertEqual(self.warnings(), warning)
            self.save("keep")
            self.assertEqual(self.warnings(), [])
        self.kind = "post"
        self.save("update")
        self.assertEqual(self.warnings(), warning)
        self.save("bind", link_id=self.link)
        self.assertEqual(self.warnings(), warning)
        self.save("verify_phone")
        self.assertEqual(self.warnings(), [])


class TeamSourceIntegrationTest(unittest.TestCase):
    def test_explicit_secondary_source_cannot_expose_primary_or_reuse_an_old_selection(self):
        from test_mcs_professionals import ProfessionalTest, chat

        world = ProfessionalTest()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.post(1, 11)
        world.publish()
        world.save(world.read()["items"][0])
        world.post(2, 22, name="合成 別室名")
        world.post(3, 11, name="合成 主室名")
        world.publish()

        def read():
            result = world.read("team", extra=f"&actor={world.actor}")
            return {i["kind"]: i for i in result["items"]}

        def save(item, action):
            body = {"patient": world.patient, "actor": world.actor, "revision": item["revision"], "action": action}
            return chat.answer(world.server, "POST", "patient-professional.review", body=body)

        save(read()["post"], "hold")
        choice = read()["source"]
        self.assertTrue(save(choice, "link_source")["done"])
        world.server.allowed = {22}
        visible = read()
        self.assertEqual(set(visible), {"linked_source"})
        self.assertNotIn("合成 主室名", str(visible))
        self.assertNotIn("合成 みず", str(visible))
        self.assertTrue(save(visible["linked_source"], "unlink_source")["done"])
        self.assertEqual(read(), {})
        world.server.allowed = None
        self.assertNotEqual(choice["revision"], read()["source"]["revision"])
        self.assertTrue(save(read()["post"], "update")["done"])
        self.assertIn("registered", read())

    def test_shared_number_requires_a_new_verification_after_release(self):
        self._shared_number(11)

    def test_shared_number_checks_other_visible_room_even_after_last_registration_ends(self):
        self._shared_number(22)

    def _shared_number(self, room):
        from test_team_scenarios import TeamScenarios

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        link, direct = world.bind_phone()
        first = world.contact
        world.f.case.post(2, room, sender=52, name="合成 二", org="乙", kind="user")
        choice, = professionals.candidates(world.db, world.pid, allowed=None, observe=world.f.observe)["items"]
        second = professionals.link(world.db, world.pid, choice["revision"], actor=world.actor,
                                    allowed=None, observe=world.f.observe)["professional_id"]
        main = {"link_id": link, "contact_id": None}

        def view(allowed=None):
            return world.f.read(patients={world.pid}, allowed=allowed)

        def item(pid):
            return next(i for i in view()["items"] if i["professional_id"] == pid)

        def confirm(person):
            world.write(item(person), "bind", **main)
            world.write(item(person), "verify_phone")

        for action in ("unbind", "switch", "end", "legacy_end"):
            with self.subTest(action=action):
                if action == "legacy_end":
                    first = world.f.register(3, sender=53, name="合成 三", org="丙", kind="user")
                confirm(first)
                confirm(second)
                self.assertNotIn(main, view()["phone_warnings"])
                restricted = view({22}) if room == 22 else None
                if action == "switch":
                    world.write(item(first), "bind", link_id=link, contact_id=direct)
                elif action == "legacy_end":
                    professionals.end(world.db, world.pid, first, actor=world.actor, allowed=None)
                else:
                    world.write(item(first), action)
                    if action == "unbind":
                        self.assertIsNone(item(first)["phone"])
                if restricted:
                    updated = view({22})
                    for key in ("items", "phone_warnings", "phone_versions", "page_revision"):
                        self.assertEqual(updated[key], restricted[key])
                    self.assertNotIn(main, updated["phone_warnings"])
                self.assertIn(main, view()["phone_warnings"])
                current = item(second)
                self.assertTrue(current["phone"]["person_verified"])
                self.assertFalse(current["phone"]["verified"])
                self.assertIn("verify_phone", current["actions"])
                world.write(current, "verify_phone")
                self.assertNotIn(main, view()["phone_warnings"])
                self.assertIn({"link_id": link, "contact_id": direct}, view()["phone_warnings"])

        organization, = organizations.list_all(world.db)
        organizations.update(world.db, organization["organization_id"], {"phone": "222"},
                             expected_version=organization["version"], actor=world.actor)
        self.assertIn(main, view()["phone_warnings"])
        self.assertEqual(item(second)["phone"]["phone"], "222")
        world.write(item(second), "verify_phone")
        self.assertNotIn(main, view()["phone_warnings"])

    def test_missing_affiliation_or_failed_read_does_not_revive_a_number(self):
        from test_team_scenarios import TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.collect(person())
        link, contact = world.bind_phone()
        world.collect(person())
        self.assertEqual(world.check()["phone_warnings"], [])
        world.collect(person(org="乙"))
        warning = [{"link_id": link, "contact_id": contact}]
        self.assertEqual(world.check("facility")["phone_warnings"], warning)
        world.collect(person(org=None))
        for failed in (False, True):
            if failed:
                world.collect(total=1)
            result = world.check()
            self.assertEqual(result["phone_warnings"], warning)
            row, = result["items"]
            self.assertFalse(row["phone"]["verified"])
            self.assertFalse(row["phone"]["person_verified"])
            self.assertNotIn("bind", row["actions"])
            self.assertNotIn("verify_phone", row["actions"])
            self.assertNotIn("_phone_basis", row)
            self.assertNotIn("_phone_unavailable", row)
            self.assertNotIn("suspended_changes", str(result))
            self.assertNotIn("乙", str(result))
        world.collect(person(org="乙"))
        self.assertEqual(world.check("facility")["phone_warnings"], warning)

    def test_relink_keeps_manual_number_warning_until_fresh_phone_verification(self):
        from test_team_scenarios import TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.collect(person())
        link, contact = world.bind_phone()
        warning = [{"link_id": link, "contact_id": contact}]
        self.assertEqual(world.check()["phone_warnings"], [])
        world.post()
        self.assertEqual(world.check("post")["phone_warnings"], warning)

        links.unlink(world.db, world.pid, 11, actor=world.actor)
        links.link(world.db, world.pid, 11, actor=world.actor)
        for _ in range(2):
            world.collect(person())
            world.collect(person(52), room=22, advance=0)
        current = world.check()
        self.assertGreater(current["metrics"]["rooms"], 0)
        self.assertEqual(current["metrics"]["compared"], current["metrics"]["rooms"])
        self.assertEqual(current["phone_warnings"], warning)

        choice, = professionals.candidates(world.db, world.pid, allowed=None, observe=world.f.observe)["items"]
        record = professionals.link(world.db, world.pid, choice["revision"], actor=world.actor,
                                    allowed=None, observe=world.f.observe, replace_previous=True)
        self.assertNotEqual(record["professional_id"], world.contact)
        world.contact = record["professional_id"]
        registered = world.check()
        self.assertEqual(registered["phone_warnings"], warning)
        world.write(registered["items"][0], "bind", link_id=link, contact_id=contact)
        bound = world.check()
        self.assertEqual(bound["phone_warnings"], warning)
        self.assertEqual(bound["items"][0]["phone"]["phone"], "111")
        world.write(bound["items"][0], "verify_phone")
        self.assertEqual(world.check()["phone_warnings"], [])

    def test_new_room_cannot_clear_a_manual_phone_warning_from_a_former_room(self):
        from test_team_scenarios import TeamScenarios

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        link, contact = world.bind_phone()
        world.post(name="合成 旧室の表示")
        self.assertTrue(world.check("post")["phone_warnings"])
        links.unlink(world.db, world.pid, 11, actor=world.actor)
        links.unlink(world.db, world.f.case.other, 33, actor=world.actor)
        links.link(world.db, world.pid, 33, actor=world.actor)
        world.post(3, name="合成 新室", room=33)
        allowed = {33}

        def displayed():
            result = world.check(allowed=allowed)
            self.assertEqual(result["projects"], [33])
            self.assertNotIn("合成 旧室の表示", repr(result["items"]))
            return {(r["link_id"], r["contact_id"]) for r in result["phone_versions"]}

        self.assertEqual(displayed(), set())
        choice, = professionals.candidates(world.db, world.pid, allowed=allowed, observe=world.f.observe)["items"]
        record = professionals.link(world.db, world.pid, choice["revision"], actor=world.actor,
                                    allowed=allowed, observe=world.f.observe)
        world.contact = record["professional_id"]
        world.write(world.check(allowed=allowed)["items"][0], "bind", allowed=allowed, link_id=link, contact_id=contact)
        self.assertEqual(displayed(), set())
        world.write(world.check(allowed=allowed)["items"][0], "verify_phone", allowed=allowed)
        self.assertEqual(displayed(), {(link, contact)})

    def test_restarted_comparison_after_access_loss_requires_fresh_confirmation(self):
        from types import SimpleNamespace
        from mcs_contract import MCSError
        import project_metadata
        from test_team_scenarios import DAY, TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.collect(person())
        link, contact = world.bind_phone()

        def refused(*args, **kwargs):
            raise MCSError("session_expired", status=403)

        world.now += DAY
        project_metadata._directory_walk(world.store, SimpleNamespace(_get=refused), 11,
                                         (71, "medical"), lambda: None, account_id=99)
        self.assertEqual(world.check()["phone_warnings"], [{"link_id": link, "contact_id": contact}])
        world.collect(person())
        current = world.check()
        self.assertEqual(current["phone_warnings"], [{"link_id": link, "contact_id": contact}])
        self.assertFalse(current["items"][0]["phone"]["person_verified"])
        world.write(current["items"][0], "bind", link_id=link, contact_id=contact)
        self.assertTrue(world.check()["phone_warnings"])
        world.write(world.check()["items"][0], "verify_phone")
        self.assertEqual(world.check()["phone_warnings"], [])

    def test_opt_out_before_sync_cannot_reuse_confirmation_from_before_first_roster(self):
        self._opt_out_phone(initially_enabled=True)

    def test_directory_opt_out_does_not_restore_a_pre_opt_in_phone(self):
        self._opt_out_phone(initially_enabled=False)

    def _opt_out_phone(self, *, initially_enabled):
        import local_chat_homecare
        import mcs_util
        import member_epoch
        from test_team_scenarios import TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        case = world.f.case
        cfg = {"care_team_metadata": False, "mcs_account_user_id": 99}
        self.enterContext(patch.object(mcs_util, "DB", str(case.path)))
        self.enterContext(patch.object(mcs_util, "load_config_checked", return_value=cfg))

        def publish():
            case.publish()
            world.f.observe = local_chat_homecare.professional_reader(world.db, case.server.snapshot, None)

        def enable():
            member_epoch.invalidate(case.path)
            if initially_enabled:
                cfg.pop("care_team_metadata")  # Use the default until the explicit opt-out.
            else:
                cfg["care_team_metadata"] = True
            member_epoch.synchronize(world.store.db, enabled=True)

        if initially_enabled:
            enable()
        publish()
        link, contact = world.bind_phone()
        warning = [{"link_id": link, "contact_id": contact}]
        publish()
        self.assertEqual(world.check()["phone_warnings"], [])  # A new snapshot alone changes nothing.

        if not initially_enabled:
            enable()
        world.collect(person())
        world.collect(person(org="乙"))
        publish()
        self.assertEqual(world.check("facility")["phone_warnings"], warning)

        cfg["care_team_metadata"] = False
        # The UI masks the roster immediately, before the collector sees the setting.
        self.assertEqual(world.check()["phone_warnings"], warning)
        member_epoch.synchronize(world.store.db, enabled=False)
        self.assertEqual(world.check()["phone_warnings"], warning)  # Still the previous publication.
        publish()
        result = world.check()
        self.assertEqual(result["phone_warnings"], warning)
        row, = result["items"]
        self.assertEqual(row["phone"]["phone"], "111")
        self.assertFalse(row["phone"]["person_verified"])
        self.assertFalse(row["phone"]["verified"])
        self.assertNotIn("verify_phone", row["actions"])
        world.write(row, "bind", link_id=link, contact_id=contact)
        self.assertEqual(world.check()["phone_warnings"], warning)
        world.write(world.check()["items"][0], "verify_phone")
        publish()
        self.assertEqual(world.check()["phone_warnings"], [])

    def test_repeated_absence_after_incomplete_return_does_not_restore_phone(self):
        from test_team_scenarios import TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.collect(person(), person(52))
        link, contact = world.bind_phone()
        warning = [{"link_id": link, "contact_id": contact}]
        world.collect(person(52))
        world.collect(person(jobs=None), person(52))
        self.assertEqual(world.check("returned")["phone_warnings"], warning)
        world.collect(person(52))
        self.assertEqual(world.check("missing")["phone_warnings"], warning)

    def test_resolved_station_change_requires_new_phone_confirmation(self):
        from test_team_scenarios import TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.collect(person())
        link, contact = world.bind_phone()
        world.collect(person(org="乙"))
        world.collect(person())
        self.assertEqual(world.check()["phone_warnings"], [{"link_id": link, "contact_id": contact}])
        world.write(world.check()["items"][0], "bind", link_id=link, contact_id=contact)
        world.write(world.check()["items"][0], "verify_phone")
        world.collect(person())
        self.assertEqual(world.check()["phone_warnings"], [])

    def test_return_after_absence_needs_fresh_person_and_number_confirmation(self):
        from test_team_scenarios import TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.collect(person(), person(52))
        link, contact = world.bind_phone()
        warning = [{"link_id": link, "contact_id": contact}]
        self.assertEqual(world.check()["items"][0]["phone"]["relation"], "other")
        for org in ("乙", "乙"):
            world.collect(person(52))
            self.assertEqual(world.check("missing")["phone_warnings"], warning)
            world.collect(person(org=org), person(52))
            result = world.check("returned")
            self.assertEqual(result["phone_warnings"], warning)
            self.assertTrue(all(not item["phone"]["person_verified"] for item in result["items"]))
            change, = [r for r in result["items"] if r["kind"] == "returned"]
            self.assertNotIn("verify_phone", change["actions"])
            world.write(change, "keep")
            self.assertEqual(world.check()["phone_warnings"], warning)
            world.write(world.check()["items"][0], "bind", link_id=link, contact_id=contact)
            self.assertEqual(world.check()["phone_warnings"], warning)
            world.write(world.check()["items"][0], "verify_phone")
            self.assertEqual(world.check()["phone_warnings"], [])
            world.collect(person(org=org), person(52))
            self.assertEqual(world.check()["phone_warnings"], [])

    def test_incomplete_or_deleted_post_cannot_restore_pre_change_confirmation(self):
        from test_team_scenarios import TeamScenarios

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        link, contact = world.bind_phone()
        warning = [{"link_id": link, "contact_id": contact}]
        world.f.case.post(2, name="合成 花子", org="乙", kind="user")
        self.assertEqual(world.check("post")["phone_warnings"], warning)
        world.f.case.post(3, name="合成 花子", org=None, kind="user")
        self.assertEqual(world.check()["phone_warnings"], warning)
        self.assertFalse(world.check()["items"][0]["phone"]["person_verified"])
        with world.source:
            world.source.execute("UPDATE messages SET body_state='deleted'")
        self.assertEqual(world.check()["phone_warnings"], warning)
        world.f.case.post(4, name="合成 花子", org="甲", kind="user")
        self.assertEqual(world.check()["phone_warnings"], warning)
        world.write(world.check()["items"][0], "bind", link_id=link, contact_id=contact)
        world.write(world.check()["items"][0], "verify_phone")
        world.f.case.post(5, name="合成 花子", org="甲", kind="user")
        self.assertEqual(world.check()["phone_warnings"], [])

    def test_ambiguous_return_invalidates_each_affiliation_separately(self):
        from test_team_scenarios import TeamScenarios, person

        world = TeamScenarios()
        self.addCleanup(world.doCleanups)
        world.setUp()
        world.collect(person(), person(52))
        link, contact = world.bind_phone()
        world.f.case.post(2, name="合成 花子", org="乙", kind="user")
        world.write(world.check("post")["items"][0], "add")

        def registrations():
            return [i for i in world.f.read(patients={world.pid})["items"] if i["kind"] == "registered"]

        def confirm(index):
            world.write(registrations()[index], "bind", link_id=link, contact_id=contact)
            world.write(registrations()[index], "verify_phone")

        self.assertEqual(len(registrations()), 2)
        confirm(0)
        confirm(1)
        self.assertTrue(all(row["phone"]["verified"] for row in registrations()))
        world.collect(person(52))
        world.collect(person(org="丙"), person(52))
        self.assertTrue(all(not row["phone"]["person_verified"] for row in registrations()))
        confirm(0)
        self.assertFalse(registrations()[1]["phone"]["verified"])
        confirm(1)
        self.assertTrue(all(row["phone"]["verified"] for row in registrations()))
