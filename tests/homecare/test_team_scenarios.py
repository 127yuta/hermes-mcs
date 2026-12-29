"""Cross the collection, comparison and staff-decision boundaries using synthetic data only."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Barrier
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homecare_organizations as organizations
import homecare_records as records
import homecare_store
import homecare_team_review as review
import homecare_team_view as team
import ledger
import local_backup
import local_chat_homecare
import member_observations
import patient_channels
import project_metadata
from project_metadata_contract import ARTIFACT_KIND
import snapshots
import test_homecare_team_view as fixture


DAY = 86400


def person(uid=51, org="甲", jobs=("看護師",), kind="user"):
    return {"id": uid, "type": kind, "station": {"name": org},
            "specialist_categories": None if jobs is None else [{"name": name} for name in jobs]}


class TeamScenarios(unittest.TestCase):
    """Counts compare intended decisions with displayed ones, not roster row counts."""

    def setUp(self):
        self.f = fixture.TeamViewTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.db, self.source = self.f.db, self.f.source
        self.actor, self.pid = self.f.actor, self.f.pid
        self.contact = self.f.register(name="合成 花子", org="甲", kind="user")
        self.store = self.enterContext(closing(ledger.Ledger(str(self.f.case.path))))
        self.now = self.f.now + 2
        self.clock = SimpleNamespace(time=lambda: self.now)
        self.enterContext(patch.object(project_metadata, "time", self.clock))
        self.enterContext(patch.object(team, "time", self.clock))
        self.metrics = Counter()

    def collect(self, *users, room=11, total=None, advance=DAY):
        self.now += advance

        def get(*args, **kwargs):
            self.assertEqual(kwargs, dict(extend_session=False, retries=0, cached_only=True))
            return {"users": list(users), "paginate": {"has_next": False,
                    "total_entries": len(users) if total is None else total}}

        result = project_metadata._directory_walk(self.store, SimpleNamespace(_get=get), room,
                                                   (71, "medical" if room == 11 else "patient"),
                                                   lambda: None, account_id=99)
        self.assertIsNotNone(result)

    def check(self, *pending, allowed=None, observe=None, actor=None):
        """A second person in the same office must never consume the first person's decision."""
        view = team.read(self.db, {self.pid}, allowed=allowed, observe=observe or self.f.observe,
                         actor=actor or self.actor, now=self.now)
        rows = view["items"]
        wrong = [row for row in rows if row["patient_id"] != self.pid or
                 (allowed is not None and row["project_id"] not in allowed) or
                 (row["professional_id"] is not None and row["professional_id"] != self.contact) or
                 (row["kind"] == "added" and row["professional_id"] is not None)]
        actual = Counter((r["project_id"], r["professional_id"], r["kind"]) for r in rows if r["pending"])
        expected = Counter((11, self.contact, kind) for kind in pending)
        self.metrics.update(checks=1, wrong_links=len(wrong), missed=sum((expected-actual).values()),
                            unnecessary=sum((actual-expected).values()), expected=sum(expected.values()))
        self.assertFalse(wrong)
        self.assertEqual(actual, expected)
        self.assertEqual(view["metrics"]["pending"], len(pending))
        summary = team.member_review(self.db, {self.pid}, allowed=allowed, observe=observe or self.f.observe,
                                     actor=actor or self.actor, now=self.now)
        self.assertEqual({key: item["count"] for key, item in summary.items()},
                         {self.pid: len(pending)} if pending else {})
        return view

    def post(self, mid=2, name="合成 新名", room=11, sender=51):
        self.f.case.post(mid, room, sender, name=name, kind="user", org="甲")

    def write(self, row, action, *, actor=None, allowed=None, **extra):
        return review.write(self.db, dict(patient=self.pid, actor=actor or self.actor,
                                          action=action, revision=row["revision"], **extra),
                            allowed=allowed, observe=self.f.observe)

    def test_01_identical_labels_do_not_join_two_ids(self):
        self.post(2, name="合成 花子", sender=52)
        self.collect(person())
        self.collect(person(52))
        items = self.check("missing")["items"]
        added, = [row for row in items if row["kind"] == "added"]
        self.assertIsNone(added["professional_id"])
        self.assertFalse(added["actions"])

    def test_02_reused_id_with_different_kind_is_held(self):
        self.collect(person())
        self.collect(person(kind="medical"))
        self.assertEqual(self.check()["metrics"]["held"], 1)

    def test_03_missing_from_only_one_room(self):
        self.collect(person(), person(52))
        self.collect(person(), room=22, advance=0)
        self.collect(person(52))
        self.collect(person(), room=22, advance=0)
        self.check("missing")
        self.assertEqual(self.check(allowed={22})["items"], [])

    def test_04_primary_access_lost_keeps_only_explicit_secondary(self):
        self.post(room=22)
        row, = [r for r in self.check()["items"] if r["kind"] == "source"]
        self.write(row, "link_source")
        remaining = self.check(allowed={22})["items"]
        self.assertEqual([r["kind"] for r in remaining], ["linked_source"])
        self.assertNotIn("合成 花子", json.dumps(remaining, ensure_ascii=False))

    def test_05_contradictory_zero_is_not_departure(self):
        self.collect(person())
        self.collect(total=1)
        self.assertEqual(self.check()["metrics"]["failed"], 1)

    def test_06_null_professions_are_unknown(self):
        self.collect(person())
        last_known = self.now
        self.collect(person(jobs=None))
        self.check()
        self.collect(person(jobs=("薬剤師",)))
        item, = [r for r in self.check("professions")["items"] if r["pending"]]
        self.assertEqual(item["previous_at"], last_known)
        with patch.object(team, "_patients", wraps=team._patients) as people:
            records = people(self.db, {self.pid}, self.now)
            records[self.pid]["linked_at"] = last_known + 1
            people.return_value = records
            self.check()

    def test_07_same_change_three_days_one_decision(self):
        self.collect(person())
        self.collect(person(org="乙"))
        first, = [r for r in self.check("facility")["items"] if r["pending"]]
        self.write(first, "keep")
        for _ in range(2):
            self.collect(person(org="乙"))
            continued, = [r for r in self.check()["items"] if r["kind"] == "facility"]
            self.assertTrue(continued["continued"])
            self.assertEqual(first["change_key"], continued["change_key"])

    def test_08_return_before_decision_retires_absence(self):
        self.collect(person(), person(52))
        self.collect(person(52))
        absent, = [r for r in self.check("missing")["items"] if r["pending"]]
        self.collect(person(), person(52))
        self.check("returned")
        with self.assertRaises(homecare_store.Conflict):
            self.write(absent, "end")

    def test_09_recurrence_requires_new_decision(self):
        self.collect(person())
        self.collect(person(org="乙"))
        first, = [r for r in self.check("facility")["items"] if r["pending"]]
        self.write(first, "keep")
        self.collect(person())
        self.check()
        self.collect(person(org="乙"))
        second, = [r for r in self.check("facility")["items"] if r["pending"]]
        self.assertNotEqual(first["change_key"], second["change_key"])

    def test_10_thirty_days_missing_keeps_last_seen(self):
        self.collect(person(), person(52))
        last = self.now
        for _ in range(30):
            self.collect(person(52))
        row, = [r for r in self.check("missing")["items"] if r["pending"]]
        self.assertEqual((row["last_seen_at"], row["occurred_at"]), (last, last + DAY))
        self.assertTrue(row["continued"])

    def test_11_expired_while_waiting_for_collection(self):
        self.collect(person())
        self.collect(person(org="乙"))
        self.check("facility")
        self.now += DAY + 1
        view = self.check()
        self.assertEqual(view["metrics"]["stale"], 1)
        old, = [r for r in view["items"] if r["kind"] == "facility"]
        self.assertTrue(old["historical"])
        self.assertFalse(old["actions"])

    def test_12_manual_roster_does_not_advance_automatic_basis(self):
        self.collect(person())
        basis = self.now
        with self.store.db:
            self.store.artifact_add_tx(ARTIFACT_KIND, json.dumps({"dataset": "care_team"}), project_id=11)
        self.check()
        self.collect(person(org="乙"))
        change, = [r for r in self.check("facility")["items"] if r["pending"]]
        self.assertEqual(change["previous_at"], basis)

    def test_13_scope_revoked_between_display_and_confirmation(self):
        self.post()
        row, = self.check("post")["items"]
        with self.assertRaises(homecare_store.Conflict):
            self.write(row, "update", allowed={22})
        self.assertEqual(self.check(allowed={22})["items"], [])
        self.check("post")

    def test_14_two_staff_confirming_same_display_only_one_wins(self):
        other = records.create(self.db, "staff", {"name": "合成 職員乙"}, actor=self.actor,
                               registry=self.f.case.server.homecare_registry)["staff_id"]
        self.post()
        first, = self.check("post")["items"]
        second, = self.check("post", actor=other)["items"]
        barrier = Barrier(2, timeout=10)

        @contextmanager
        def observe(projects, *, directory):
            with closing(homecare_store.connect_readonly(self.f.case.path)) as source:
                rooms = {r["project_id"]: r for r in patient_channels.rooms(source, projects)}
                yield sorted(rooms), source, rooms, {99}, {}

        def save(actor, row):
            server = self.f.case.server
            with closing(homecare_store.connect(server.homecare, server.homecare_registry.modules)) as db:
                barrier.wait()
                try:
                    review.write(db, dict(patient=self.pid, actor=actor, action="keep", revision=row["revision"]),
                                 allowed=None, observe=observe)
                except homecare_store.Conflict:
                    return "conflict"
                return "saved"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, (self.actor, other), (first, second)))
        self.assertCountEqual(results, ["saved", "conflict"])
        self.check(actor=other)
        self.assertEqual(self.db.execute("SELECT count(*) FROM patient_team_reviews").fetchone()[0], 1)

    def test_15_new_roster_invalidates_open_review(self):
        self.collect(person())
        self.collect(person(org="乙"))
        row, = [r for r in self.check("facility")["items"] if r["pending"]]
        self.collect(person(org="丙"))
        with self.assertRaises(homecare_store.Conflict):
            self.write(row, "keep")
        self.check("facility")

    def test_16_publication_failure_keeps_one_expiring_snapshot(self):
        self.collect(person())
        self.collect(person(org="乙"))
        self.enterContext(patch.object(local_chat_homecare, "_directory_generation",
                                       return_value=member_observations.account_generation(99)))
        self.f.case.publish()
        published = self.f.case.server.snapshot
        observe = local_chat_homecare.professional_reader(self.db, published, {11})
        old, = [r for r in self.check("facility", allowed={11}, observe=observe)["items"] if r["pending"]]
        self.collect(person(org="丙"))
        with patch.object(snapshots, "_valid_snapshot_candidate", return_value=False):
            result = ledger.publish_snapshot(str(self.f.case.path), str(self.f.case.root / "snapshots"))
        self.assertIsNone(result)
        stale = self.check(allowed={11}, observe=observe)
        self.assertEqual(stale["metrics"]["stale"], 1)
        self.assertNotIn("丙", json.dumps(stale, ensure_ascii=False))
        with self.assertRaises(homecare_store.Conflict):
            review.write(self.db, dict(patient=self.pid, actor=self.actor, action="keep", revision=old["revision"]),
                         allowed={11}, observe=observe)
        self.f.case.publish()
        refreshed = self.check("facility", allowed={11}, observe=observe)
        self.assertEqual(refreshed["items"][0]["after"]["organization"], "丙")

    def bind_phone(self):
        with homecare_store.transaction(self.db):
            org = organizations.create_tx(self.db, dict(name="合成事業所", kind="other", phone="000"), actor=self.actor)
            oid = org["organization_id"]
            contact = organizations.add_contact_tx(self.db, dict(organization_id=oid, name="合成 花子", phone="111"),
                                                   actor=self.actor)["contact_id"]
            link = organizations.link_tx(self.db, dict(patient_id=self.pid, organization_id=oid, contact_id=contact,
                                                       relation="other", started_on="2020-01-01"),
                                         actor=self.actor)["link_id"]
        self.write(self.check()["items"][0], "bind", link_id=link, contact_id=contact)
        self.write(self.check()["items"][0], "verify_phone")
        self.assertTrue(self.check()["items"][0]["phone"]["verified"])
        return link, contact

    def test_17_person_change_does_not_verify_the_old_number(self):
        link, contact = self.bind_phone()
        self.post()
        view = self.check("post")
        phone = view["items"][0]["phone"]
        self.assertEqual((phone["phone"], phone["person_verified"], phone["verified"]), ("111", False, False))
        self.assertEqual(view["phone_warnings"], [dict(link_id=link, contact_id=contact)])

    def test_18_number_change_does_not_change_person(self):
        link, contact = self.bind_phone()
        with homecare_store.transaction(self.db):
            organizations.update_contact_tx(self.db, contact, {"phone": "222"}, expected_version=1, actor=self.actor)
        view = self.check()
        phone = view["items"][0]["phone"]
        self.assertEqual((phone["phone"], phone["person_verified"], phone["verified"]), ("222", True, False))
        self.assertEqual(view["phone_warnings"], [dict(link_id=link, contact_id=contact)])

    def test_19_source_deleted_then_corrected(self):
        self.post()
        row, = self.check("post")["items"]
        with self.source:
            self.source.execute("UPDATE messages SET body_state='deleted' WHERE message_id=2")
        self.check()
        with self.assertRaises(homecare_store.Conflict):
            self.write(row, "update")
        with self.source:
            self.source.execute("UPDATE messages SET sender_name='合成 訂正',body_state='full' WHERE message_id=2")
        corrected, = self.check("post")["items"]
        self.assertEqual(corrected["after"]["name"], "合成 訂正")
        self.assertNotEqual(row["revision"], corrected["revision"])

    def test_20_one_year_uses_indexed_heads(self):
        def steps():
            calls = []
            self.source.set_progress_handler(lambda: calls.append(1), 1)
            try:
                self.check("facility")
            finally:
                self.source.set_progress_handler(None, 0)
            return len(calls)

        self.collect(person())
        self.collect(person(org="乙"))
        short = steps()
        for _ in range(363):
            self.collect(person(org="乙"))
        long = steps()
        self.metrics.update(steps_day2=short, steps_day365=long)
        self.assertLess(long, short * 2)

    def test_21_restore_retains_decisions_and_manual_contacts(self):
        self.bind_phone()
        self.post()
        self.write(self.check("post")["items"][0], "keep")
        backup, restored = (self.f.case.root / p for p in ("backup.db", "restored.db"))
        local_backup._copy_backup(str(self.f.case.server.homecare), str(backup), None)
        self.assertTrue(local_backup.valid_homecare_copy(str(backup)))
        local_backup._copy_backup(str(backup), str(restored), None)
        self.db = self.enterContext(closing(homecare_store.connect_readonly(restored)))
        row, = self.check()["items"]
        self.assertEqual((row["review"]["action"], row["phone"]["phone"]), ("keep", "111"))
        self.assertIsNone(self.db.execute("PRAGMA foreign_key_check").fetchone())

    def test_22_disable_preserves_professional_and_manual_entry(self):
        self.bind_phone()
        self.collect(person())
        self.collect(person(org="乙"))
        self.check("facility")
        with self.source:
            self.assertTrue(member_observations.disable_team(self.source))
        remaining, = self.check()["items"]
        self.assertEqual(remaining["professional_id"], self.contact)
        self.assertEqual(remaining["phone"]["phone"], "111")
