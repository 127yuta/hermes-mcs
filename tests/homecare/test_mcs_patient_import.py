"""Synthetic chart registration, channel identity and corrections across published generations."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import dataclasses
from pathlib import Path
import shutil
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homecare_api
import homecare_catalog
import homecare_facilities
import homecare_links as links
import homecare_mcs_context
import homecare_mcs_import
import homecare_modules
import homecare_notifications
import homecare_participation
import homecare_records as records
import homecare_scope
import homecare_store
import homecare_visits
from homecare_testkit import old_row
import ledger
import local_chat_homecare
import patient_channels


REGISTRY = homecare_catalog.registry(["pharmacy"])


def room(project_id, kind="medical", chart=90, name="合成 花子", **kw):
    return {"project_id": project_id, "project_type": kind, "karte_id": chart,
            "patient_name": name, "is_archived": 0, **kw}


class PatientImportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "data" / "homecare.db"
        self.db = homecare_store.connect(self.path, REGISTRY.modules)
        self.addCleanup(self.db.close)

    def sync(self, *rows):
        return homecare_mcs_import.sync(self.db, rows, registry=REGISTRY, generation="synthetic")

    def staff(self):
        return records.create(self.db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]

    def manual(self, staff, name):
        return records.create(self.db, "patient", {"name": name, "phone": "000"},
                              actor=staff, registry=REGISTRY)["patient_id"]

    def test_same_chart_has_one_patient_without_staff_or_invented_fields(self):
        rows = [room(1, "patient"), room(2)]
        self.assertEqual(self.sync(*rows), {"created": 1, "rooms": 2, "deferred": 0})
        self.assertEqual(self.sync(*reversed(rows)), {"created": 0, "rooms": 0, "deferred": 0})
        self.assertEqual(self.db.execute("SELECT count(*) FROM staff").fetchone()[0], 0)
        patient, = records.patient_list(self.db)
        self.assertEqual((patient["name"], patient["phone"], patient["birth_date"]), ("合成 花子", "", None))
        pid = patient["patient_id"]
        self.assertEqual(links.current(self.db), {pid: 2})
        self.assertEqual(links.projects_of(self.db, pid), [2, 1])
        self.assertEqual(links.patient_of(self.db, 1), pid)
        self.assertEqual(links.patient_of(self.db, 2), pid)
        self.assertEqual(homecare_scope.scope_projects(self.db, f"person:{pid}")["projects"], {1, 2})
        self.assertEqual(homecare_scope.scope_projects(self.db, "all", mcs_projects={1, 2})["unlinked_mcs"], 0)
        for project in (1, 2):
            self.assertEqual(homecare_notifications.resolve_patient_and_project(self.db, pid, project), (pid, project))
            self.assertEqual(homecare_notifications.resolve_patient_and_project(self.db, pid, None, {project}), (pid, project))
        events = list(self.db.execute("SELECT * FROM audit_events"))
        self.assertEqual(len(events), 3)
        self.assertTrue(all(row["actor_staff_id"] is None and row["system_code"] == "core.import"
                            and "synthetic" in row["source_json"] for row in events))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_link_header_reads_only_a_visible_name_or_a_resident_count(self):
        rooms = [room(11), room(22, "patient"), room(33, "group", chart=None)]
        self.sync(*rooms)
        staff = self.staff()
        a, b = [self.manual(staff, name) for name in ("合成 一", "合成 二")]
        for patient in (a, b):
            links.link(self.db, patient, 33, actor=staff, kind="facility_group")
        pid = links.patient_of(self.db, 11)

        def read(project, allowed=None, **params):
            return homecare_api.read(self.db, "linked", {"project": str(project), **params},
                                     registry=REGISTRY, mcs_patients=lambda: rooms, allowed=allowed)

        self.assertEqual([row["phone"] for row in read(33)["patients"]], ["000", "000"])
        self.assertEqual(read(11)["patient"], read(22)["patients"][0])
        with patch.object(records, "get", side_effect=AssertionError("header read a full patient record")):
            self.assertEqual(read(22, {22}, header="1"),
                             {"kind": "patient_room", "patient": {"patient_id": pid, "name": "合成 花子"}})
            self.assertIsNone(read(11, header="1", scope=f"person:{a}")["patient"])
            self.assertEqual(read(33, header="1"), {"kind": "facility_group", "residents": 2})
            self.assertEqual(read(33, header="1", scope=f"person:{a}"), {"kind": "facility_group", "residents": 1})
            self.assertEqual(read(33, header="1", scope=f"person:{pid}")["residents"], 0)
            rooms[0]["karte_id"] = 91
            self.assertIsNone(read(11, header="1")["patient"])
            self.assertEqual(read(22, header="1")["patient"]["patient_id"], pid)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            read(33, {11}, header="1")
        with self.assertRaisesRegex(ValueError, "bad_arguments"):
            read(22, header="1", preview="1")

    def test_later_medical_room_preserves_local_edits_and_disconnection(self):
        self.sync(room(1, "patient"))
        staff = self.staff()
        pid = links.patient_of(self.db, 1)

        def edit(version, **fields):
            return records.update(self.db, "patient", pid, fields, expected_version=version,
                                  actor=staff, registry=REGISTRY)

        self.assertTrue(records.get(self.db, "patient", pid)["awaiting_phone"])
        changed = edit(1, name="合成 修正", status="suspended")
        self.assertTrue(changed["awaiting_phone"])
        self.assertEqual(changed["phone"], "")
        self.assertNotIn("awaiting_phone", edit(2, phone="000-0000"))
        with self.assertRaises(records.InvalidFields):
            edit(3, phone="")
        with self.assertRaises(records.InvalidFields):
            records.create(self.db, "patient", {"name": "合成 入力"}, actor=staff, registry=REGISTRY)
        self.sync(room(2), room(1, "patient"))
        patient, = records.patient_list(self.db)
        self.assertEqual((patient["name"], patient["status"], patient["phone"], patient["version"]),
                         ("合成 修正", "suspended", "000-0000", 3))
        self.assertEqual(links.projects_of(self.db, pid), [2, 1])
        reviewed = links.history(self.db, pid)[0]["link_id"]
        links.check_history(self.db, pid, reviewed)
        links.unlink(self.db, pid, 2, actor=staff)
        with self.assertRaises(homecare_store.Conflict):
            links.check_history(self.db, pid, reviewed)
        self.sync(room(2), room(1, "patient"))
        self.assertEqual(links.current_rows(self.db), [])
        self.assertEqual(len(records.patient_list(self.db)), 1)
        links.link(self.db, pid, 1, actor=staff)
        self.assertEqual(links.patient_of(self.db, 2), pid)
        self.assertEqual([row["action"] for row in links.history(self.db, pid)], ["link", "unlink", "link"])

    def test_legacy_staff_choice_is_preserved_and_names_never_join_charts(self):
        staff = self.staff()
        existing = self.manual(staff, "合成 花子")
        self.assertEqual(self.sync(room(1))["deferred"], 1)
        self.assertIsNone(links.patient_of(self.db, 1))
        links.link(self.db, existing, 1, actor=staff)
        self.sync(room(1), room(2, "patient"), room(3, chart=91), room(4, chart=92))
        self.assertEqual(links.patient_of(self.db, 2), existing)
        self.assertEqual(len(records.patient_list(self.db)), 3)
        self.assertNotEqual(links.patient_of(self.db, 3), links.patient_of(self.db, 4))
        self.assertEqual(links.candidates(self.db, existing, [room(2, "patient")]), [])
        with self.assertRaises(homecare_store.Conflict):
            links.link(self.db, self.manual(staff, "合成 別人"), 2, actor=staff)

    def test_manual_unlink_keeps_same_name_candidates_without_reconnecting_the_room(self):
        actor = self.staff()
        patients = [self.manual(actor, "合成 花子") for _ in range(2)]
        rows = [room(11), room(22, "patient"), room(31, "group", chart=None)]
        self.assertEqual(self.sync(*rows)["deferred"], 1)
        for pid in patients:
            links.link(self.db, pid, 31, actor=actor, kind="facility_group")
            links.unlink(self.db, pid, 31, actor=actor)
        history = [links.history(self.db, pid) for pid in patients]
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 0, "deferred": 1})
        self.assertEqual([links.history(self.db, pid) for pid in patients], history)
        self.assertEqual(len(records.patient_list(self.db)), 2)
        candidates = homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
        self.assertEqual([(p["patient_id"], p["candidates"][0]["project_ids"]) for p in candidates["patients"]],
                         [(pid, [11, 22]) for pid in patients])
        links.link(self.db, patients[0], 22, actor=actor)
        links.unlink(self.db, patients[0], 11, actor=actor)
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 0, "deferred": 0})
        self.assertEqual(links.current_rows(self.db), [])

    def test_deferred_name_has_one_candidate_and_a_decision_reserves_both_rooms(self):
        actor = self.staff()
        first = self.manual(actor, "合成 花子")
        other = self.manual(actor, "合成 他人")
        rows = [room(11, "patient"), room(22)]
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 2, "deferred": 1})
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 0, "deferred": 1})

        def read(route, allowed=None, **params):
            return homecare_api.read(self.db, route, params, registry=REGISTRY, allowed=allowed,
                                     mcs_patients=lambda: [r for r in rows if allowed is None or r["project_id"] in allowed])

        detail = read("patient", patient=str(first))
        candidate, = detail["candidates"]
        self.assertEqual((candidate["project_id"], candidate["project_ids"]), (22, [22, 11]))
        choices = read("link-candidates")
        self.assertEqual(len(choices["rooms"]), 1)
        self.assertEqual(choices["patients"][0]["candidates"][0]["project_ids"], [22, 11])
        preview = read("linked", project="11", preview="1")
        for route, result in (("patient", detail), ("link-candidates", choices), ("linked", preview)):
            subject = local_chat_homecare.mcs_subject("GET", route, "project=11", None, result)
            self.assertEqual(subject, (None, [22, 11]))
        server = SimpleNamespace(homecare=self.path, tailnet_host="test.synthetic.ts.net", allowed=None)
        self.assertEqual(local_chat_homecare._link_subject(server, (11, [11])), (None, [22, 11]))
        server.allowed = {11}
        self.assertEqual(local_chat_homecare._link_subject(server, (11, [11])), (11, [11]))
        self.assertEqual(read("link-candidates", {11})["rooms"], [])
        self.assertEqual(read("patient", {11}, patient=str(first))["candidates"], [])
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            read("linked", {11}, project="11", preview="1")

        def write(route, **values):
            return homecare_api.write(self.db, route, {"actor": actor, **values}, registry=REGISTRY,
                                      allowed=None, mcs_patients=lambda: rows)

        rows[1]["patient_name"] = "合成 再確認"
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            write("link", project=11, patient=first, expected_room=preview["revision"])
        decision = {"patient": first, "project": 22, "expected_room": choices["rooms"][0]["revision"]}
        self.assertEqual(write("link.bulk", rows=[decision])["results"][0]["error"], "version_conflict")
        self.assertEqual(links.current_rows(self.db), [])
        rows[1]["patient_name"] = "合成 花子"
        result = write("link.bulk", rows=[decision, {"patient": other, "project": 11}])
        self.assertEqual(result["linked"], 1)
        self.assertEqual(result["results"][1]["error"], "already_linked")
        self.assertEqual(links.projects_of(self.db, first), [22, 11])
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 0, "deferred": 0})
        write("unlink", patient=first, project=11)
        self.assertEqual(self.sync(*rows)["created"], 0)
        self.assertEqual(links.current_rows(self.db), [])

    def test_bulk_decisions_pin_person_history_and_chart_and_keep_unaffected_rows(self):
        actor = self.staff()
        patients = [self.manual(actor, f"合成 試験{i}") for i in range(4)]
        rooms = [room(i + 10, chart=90 + i, name=f"合成 試験{i}") for i in range(4)]
        self.sync(*rooms)

        def choices():
            return homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rooms)

        form = choices()
        self.assertNotIn("karte_id", repr(form))
        decisions = [{"patient": r["patient_id"], "project": r["candidates"][0]["project_id"],
                      "expected_room": r["candidates"][0]["revision"], "expected_history": r["expected_history"],
                      "expected_patient_version": r["expected_patient_version"]} for r in form["patients"]]
        records.update(self.db, "patient", patients[0], {"name": "合成 変更", "phone": "000"},
                       expected_version=1, actor=actor, registry=REGISTRY)
        links.link(self.db, patients[1], 11, actor=actor)
        links.unlink(self.db, patients[1], 11, actor=actor)
        rooms[2]["karte_id"] = 211
        result = homecare_api.write(self.db, "link.bulk", {"rows": decisions, "actor": actor},
                                    registry=REGISTRY, mcs_patients=lambda: rooms, allowed=None)
        self.assertEqual(result["linked"], 1)
        self.assertEqual([r.get("error") for r in result["results"]], ["version_conflict"] * 3 + [None])
        self.assertEqual(links.current(self.db), {patients[3]: 13})
        refreshed = choices()
        self.assertEqual({r["project_id"] for r in refreshed["rooms"]}, {10, 11})
        updated = {r["patient_id"]: r for r in refreshed["patients"]}
        self.assertEqual(updated[patients[0]]["expected_patient_version"], 2)
        self.assertEqual(updated[patients[1]]["expected_history"], links.history(self.db, patients[1])[0]["link_id"])
        self.assertEqual(updated[patients[2]]["candidates"], [])

    def test_display_and_staff_decisions_check_a_publication_newer_than_the_import(self):
        rows = [room(11), room(22, "patient")]
        self.sync(*rows)
        actor = self.staff()
        pid = links.patient_of(self.db, 11)

        def read(route, **params):
            return homecare_api.read(self.db, route, params, registry=REGISTRY, mcs_patients=lambda: rows)

        preview = read("linked", project="11", preview="1")
        rows[0]["karte_id"] = 91
        self.assertEqual(read("scope", scope=f"person:{pid}")["projects"], [22])
        self.assertEqual(set(read("mcs-context", projects="11,22")["projects"]), {22})
        self.assertIsNone(read("linked", project="11")["patient"])
        self.assertEqual(read("patients")["items"][0]["project_id"], 22)
        for route in ("patient", "sheet"):
            data = read(route, patient=str(pid))["mcs"]
            self.assertEqual(data["project_id"], 22)
            self.assertTrue(data["on_hold"])
            self.assertNotIn("confirm_revision", data)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            homecare_api.write(self.db, "link", {"patient": pid, "actor": actor, "project": 11,
                               "confirm_current": True, "expected_history": -pid, "expected_patient_version": 1,
                               "expected_room": preview["revision"]}, registry=REGISTRY, allowed=None,
                               mcs_patients=lambda: rows)
        self.assertFalse(links.confirmed_sources(self.db))
        self.assertEqual(links.holds(self.db), {})
        rows[1]["fetch_reason"] = "access_revoked"
        self.assertEqual(read("patients")["items"][0]["mcs_state"], "on_hold")
        rows.extend([room(33, chart=93, is_archived=1), room(44, "group", fetch_state="forbidden")])
        self.assertFalse(read("link-candidates")["rooms"])
        for project in (33, 44):
            with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
                read("linked", project=str(project), preview="1")

        def missing():
            raise OSError("no publication")

        directory = homecare_api.read(self.db, "patients", {}, registry=REGISTRY, mcs_patients=missing)
        self.assertTrue(directory["mcs_unavailable"])
        self.assertNotIn("mcs_state", directory["items"][0])
        self.assertEqual(directory["items"][0]["patient_id"], pid)

    def test_later_disambiguation_registers_once_even_when_no_room_is_new(self):
        staff = self.staff()
        manual = self.manual(staff, "合成 花子")
        rows = [room(1), room(2, "patient")]
        self.assertEqual(self.sync(*rows)["deferred"], 1)
        for row in rows:
            row["patient_name"] = "合成 別人"
        self.assertEqual(self.sync(*rows), {"created": 1, "rooms": 0, "deferred": 0})
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 0, "deferred": 0})
        patient = links.patient_of(self.db, 1)
        self.assertNotEqual(patient, manual)
        self.assertEqual(links.projects_of(self.db, patient), [1, 2])
        self.assertEqual(len(records.patient_list(self.db)), 2)
        self.assertEqual(links.projects_of(self.db, manual), [])

    def test_manual_link_pins_only_the_selected_room_before_first_import(self):
        actor = self.staff()
        for project, op in ((11, "link"), (22, "link.bulk")):
            patient = self.manual(actor, f"合成 {project}")
            item = {"patient": patient, "project": project}
            rows = [room(project, chart=project), room(project + 1, "patient", chart=project)]
            body = item if op == "link" else {"rows": [item]}
            homecare_api.write(self.db, op, {"actor": actor, **body}, registry=REGISTRY,
                               allowed=None, mcs_patients=lambda: rows)
            self.assertEqual(links.projects_of(self.db, patient), [project])
            saved = self.db.execute("SELECT karte_id,project_type,registered_patient_id "
                                    "FROM mcs_patient_channels WHERE project_id=?", (project,)).fetchone()
            self.assertEqual(tuple(saved), (project, "medical", None))
            moved = room(project, chart=project + 100)
            self.assertIn(project, links.unavailable_sources(self.db, rooms=[moved], allowed={project}))
            self.assertEqual(self.sync(moved)["deferred"], 1)
            self.assertEqual(links.holds(self.db)[project], "identity_changed")
            self.assertIsNone(links.patient_of(self.db, project))

    def test_unregistered_dispute_cannot_expand_a_standalone_decision(self):
        actor = self.staff()
        patient = self.manual(actor, "合成 花子")
        # A pre-existing decision has no saved chart identity.
        links.link(self.db, patient, 11, actor=actor)
        rows = [room(11), room(22, "patient", name="合成 別人")]
        self.assertEqual(self.sync(*rows)["deferred"], 1)
        self.assertEqual(links.projects_of(self.db, patient), [])
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            homecare_api.write(self.db, "link", {"actor": actor, "patient": patient, "project": 11},
                               registry=REGISTRY, allowed=None, mcs_patients=lambda: rows)
        moved = room(11, chart=91)
        for snapshot in ([moved], [moved, room(33, "patient", chart=91)]):
            self.assertEqual(self.sync(*snapshot)["deferred"], 1)
            self.assertEqual(links.projects_of(self.db, patient), [11])
            self.assertIsNone(links.patient_of(self.db, 33))

    def test_unregistered_pair_requires_both_names_to_be_checked_together(self):
        self.sync(room(11, name=None), room(22, "patient", name=None))
        rows = [room(11), room(22, "patient", name="合成 別人")]
        for project in (11, 22):
            result = homecare_mcs_import.sync(self.db, rows, registry=REGISTRY, generation="partial",
                                              allowed={project})
            self.assertEqual(result, {"created": 0, "rooms": 0, "deferred": 1})
        self.assertEqual(self.sync(*rows)["deferred"], 1)
        self.assertEqual(records.patient_list(self.db), [])

    def test_unnamed_pair_waits_for_a_name_on_either_side(self):
        rows = [room(1, name=" "), room(2, "patient", name=None)]
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 2, "deferred": 1})
        self.assertEqual(links.channel_projects(self.db, 2), [1, 2])
        self.assertEqual(records.patient_list(self.db), [])
        rows[1]["patient_name"] = "合成 名前"
        self.assertEqual(self.sync(*rows), {"created": 1, "rooms": 0, "deferred": 0})
        patient, = records.patient_list(self.db)
        self.assertEqual(patient["name"], "合成 名前")
        self.assertEqual(links.projects_of(self.db, patient["patient_id"]), [1, 2])
        preview = homecare_api.read(self.db, "linked", {"project": "1", "preview": "1"},
                                    registry=REGISTRY, mcs_patients=lambda: rows)
        self.assertEqual(preview["patient_name"], patient["name"])
        for route in ("patient", "sheet"):
            answer = homecare_api.read(self.db, route, {"patient": str(patient["patient_id"])},
                                       registry=REGISTRY, mcs_patients=lambda: rows)
            self.assertEqual(answer["mcs"]["patient_name"], patient["name"])
            limited = homecare_api.read(self.db, route, {"patient": str(patient["patient_id"])},
                                        registry=REGISTRY, mcs_patients=lambda: rows, allowed={1})
            self.assertFalse(limited["mcs"]["patient_name"].strip())

    def test_unusable_ambiguous_and_archived_rooms_are_not_new_active_patients(self):
        result = self.sync(room(1, "group"), room(2, "other"), room(3, chart=0), room(4, chart=None),
                           room(5, chart=1, is_archived=1), room(6, chart=2, name=" "), room(7, chart=3, name="仮" * 61),
                           room(8, chart=4), room(9, chart=4), room(10, chart=5), room(11, "patient", 5, "合成 別人"),
                           room(12, chart=6, fetch_reason="access_revoked"), room(13, chart=7, fetch_state="forbidden"))
        # Two valid chart IDs establish channel membership even while the names are unusable.
        self.assertEqual(result, {"created": 0, "rooms": 2, "deferred": 6})
        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT project_id,registered_patient_id FROM mcs_patient_channels ORDER BY project_id")],
                         [(6, None), (7, None)])
        self.assertEqual(links.current_rows(self.db), [])
        self.assertEqual(records.patient_list(self.db), [])
        self.sync(room(1), room(2, "patient"))
        self.assertEqual(self.sync(room(1, chart=91))["deferred"], 1)
        self.assertEqual(len(records.patient_list(self.db)), 1)

    def test_shared_room_turning_personal_is_withheld_from_both_facilities(self):
        actor = self.staff()
        people = [self.manual(actor, "合成 同名") for _ in range(2)]
        rooms = [room(31, "group", chart=None, name="合成施設")]
        for number, pid in enumerate(people):
            facility = homecare_facilities.create_facility(self.db, {"name": f"合成施設{number}"}, actor=actor)
            homecare_facilities.start_residency(self.db, {"patient_id": pid, "facility_id": facility["facility_id"],
                                                          "started_on": "2000-01-01"}, actor=actor)
            links.link(self.db, pid, 31, actor=actor, kind="facility_group")

        def read(route, allowed=None, **params):
            return homecare_api.read(self.db, route, params, registry=REGISTRY, allowed=allowed, mcs_patients=lambda: rooms)

        history = [links.history(self.db, pid) for pid in people]
        rooms[:] = [room(31, "medical", name="合成 別人")]
        self.sync(*rooms)
        self.assertEqual(links.snapshot_channels(self.db, rooms, allowed={31})[:2], ([], set(people)))
        self.assertEqual(links.directory_links(self.db, allowed={31}, rooms=rooms)[1], set(people))
        for pid in people:
            data = read("patient", patient=str(pid))
            self.assertIsNone(data["mcs"]["project_id"])
            self.assertTrue(data["mcs"]["on_hold"])
            self.assertEqual(data["mcs"]["decision_projects"], [31])
            self.assertTrue(read("sheet", patient=str(pid))["mcs"]["on_hold"])
            self.assertTrue(read("patient", set(), patient=str(pid))["mcs"]["out_of_scope"])
            fid = data["patient"]["current_residency"]["facility_id"]
            self.assertEqual(read("scope", scope=f"facility:{fid}")["projects"], [])
        self.assertEqual([links.history(self.db, pid) for pid in people], history)
        self.assertEqual(read("linked", project="31")["patients"], [])
        homecare_api.write(self.db, "unlink", {"actor": actor, "patient": people[0], "project": 31,
                                              "expected_projects": [31], "expected_history": history[0][0]["link_id"]},
                           registry=REGISTRY, allowed={31}, mcs_patients=lambda: rooms)
        self.assertEqual(links.current_rows(self.db, rooms=rooms), [])
        rooms[:] = [room(31, "group", chart=None, name="合成施設")]
        self.assertEqual(read("linked", project="31", header="1")["residents"], 1)
        self.assertEqual([r["patient_id"] for r in links.current_rows(self.db, rooms=rooms)], people[1:])

    def test_changed_chart_suspends_only_that_source_and_keeps_the_original_decision(self):
        rows = [room(11), room(22, "patient"), room(33, chart=91, name="合成 別人")]
        self.sync(*rows)
        first, other = (links.patient_of(self.db, project) for project in (11, 33))
        original = links.history(self.db, first)
        changed = [rows[0], room(22, "patient", 91, "合成 別人"), rows[2]]
        self.assertEqual(self.sync(*changed), {"created": 0, "rooms": 0, "deferred": 1})
        self.sync(*changed)
        self.assertEqual(links.holds(self.db), {22: "identity_changed"})
        self.assertEqual(links.projects_of(self.db, first), [11])
        self.assertEqual(links.projects_of(self.db, other), [33])
        self.assertIsNone(links.patient_of(self.db, 22))
        self.assertEqual(homecare_mcs_context.projects(self.db, [22], on_date="2026-01-01"), {})
        self.assertEqual(homecare_scope.scope_projects(self.db, f"person:{first}")["projects"], {11})
        measured = [{**changed[0], "fetch_state": "complete", "history_floor": -1, "posts": 3,
                     "professions": ["合成 職種"]}]
        activity = homecare_participation.participation(self.db, measured, today="2026-01-01")
        self.assertEqual(activity["narrow"], [])
        self.assertEqual(activity["unmeasured"]["incomplete"], 1)
        self.assertEqual(homecare_notifications.resolve_patient_and_project(self.db, None, 22), (None, 22))
        with self.assertRaises(records.InvalidFields):
            homecare_notifications.resolve_patient_and_project(self.db, first, 22)

        def read(route, allowed=None, **params):
            return homecare_api.read(self.db, route, params, registry=REGISTRY, allowed=allowed,
                                     mcs_patients=lambda: changed)

        self.assertIsNone(read("linked", project="22")["patient"])
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            read("linked", project="22", preview="1")
        channel = read("patient", patient=str(first))["mcs"]
        self.assertEqual((channel["project_id"], channel["decision_projects"]), (11, [11, 22]))
        self.assertTrue(channel["on_hold"])
        self.assertNotIn("project_ids", channel)
        for route in ("sheet", "patient"):
            channel = read(route, {11}, patient=str(first))["mcs"]
            self.assertEqual(channel["project_id"], 11)
            self.assertTrue(channel["restricted"])
            self.assertNotIn("on_hold", channel)
            self.assertNotIn("decision_projects", channel)
        limited = read("patient", {22}, patient=str(first))["mcs"]
        self.assertIsNone(limited["project_id"])
        self.assertTrue(limited["restricted"] and limited["on_hold"])
        self.assertNotIn("decision_projects", limited)
        self.assertTrue(read("patient", set(), patient=str(first))["mcs"]["out_of_scope"])
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 0, "deferred": 0})
        self.assertEqual(links.holds(self.db), {})
        self.assertEqual(links.history(self.db, first), original)
        self.assertEqual(links.patient_of(self.db, 22), first)
        self.assertEqual(len(records.patient_list(self.db)), 2)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM audit_events WHERE kind='import.mcs_channel.review'").fetchone()[0], 2)

    def test_inactive_missing_or_changed_only_source_is_reserved_until_recovery_or_manual_unlink(self):
        self.sync(room(1))
        pid = links.patient_of(self.db, 1)
        actor = self.staff()
        other = self.manual(actor, "合成 別人")
        for rows in ([], [room(1, is_archived=1)], [room(1, fetch_state="forbidden")],
                     [room(1, fetch_reason="access_revoked")], [room(1, "patient")], [room(1, chart=None)]):
            with self.subTest(rows=rows):
                self.sync(*rows)
                self.assertEqual(links.current(self.db), {pid: None})
                self.assertEqual(links.current_rows(self.db), [])
                self.assertEqual(links.available_rooms(self.db, rows, set()), [])
                with self.assertRaises(homecare_store.Conflict):
                    links.link(self.db, other, 1, actor=actor)
                with self.assertRaises(homecare_store.Conflict):
                    links.link(self.db, pid, 2, actor=actor)
                self.assertEqual(self.sync(room(1))["created"], 0)
                self.assertEqual(links.patient_of(self.db, 1), pid)
        self.sync(room(1, "group"))
        reply = homecare_api.read(self.db, "patient", {"patient": str(pid)}, registry=REGISTRY,
                                  mcs_patients=lambda: [room(1, "group")])
        self.assertTrue(reply["mcs"]["on_hold"])
        self.assertIsNone(reply["mcs"]["project_id"])
        self.assertEqual(reply["candidates"], [])
        links.unlink(self.db, pid, 1, actor=actor)
        self.sync(room(1))
        self.assertIsNone(links.patient_of(self.db, 1))
        self.assertEqual(len(records.patient_list(self.db)), 2)

    def test_a_restricted_snapshot_cannot_clear_a_name_conflict_or_retire_hidden_rooms(self):
        rows = [room(1), room(2, "patient")]
        self.sync(*rows)
        pid = links.patient_of(self.db, 1)

        def restricted():
            return homecare_mcs_import.sync(self.db, rows[:1], registry=REGISTRY, generation="partial", allowed={1})

        restricted()
        self.assertEqual(links.projects_of(self.db, pid), [1, 2])
        self.sync(rows[0], room(2, "patient", name="合成 別人"))
        self.assertEqual(links.holds(self.db), {1: "ambiguous", 2: "ambiguous"})
        self.assertEqual(restricted()["deferred"], 1)
        self.assertEqual(links.projects_of(self.db, pid), [])
        result = homecare_mcs_import.sync(self.db, rows, registry=REGISTRY, generation="both", allowed={1, 2})
        self.assertEqual(result, {"created": 0, "rooms": 0, "deferred": 0})
        self.assertEqual(links.projects_of(self.db, pid), [1, 2])
        # A duplicate of the same room type may never have been registered.
        self.sync(*rows, room(3))
        homecare_mcs_import.sync(self.db, rows, registry=REGISTRY, generation="pair", allowed={1, 2})
        self.assertEqual(links.projects_of(self.db, pid), [])
        self.sync(*rows)
        self.assertEqual(links.projects_of(self.db, pid), [1, 2])

    def test_migration_never_overrides_a_second_staff_decision_or_an_independent_unlink(self):
        staff = self.staff()
        first, second = self.manual(staff, "合成 あお"), self.manual(staff, "合成 あか")
        links.link(self.db, first, 11, actor=staff)
        links.link(self.db, second, 22, actor=staff)
        rows = [room(11), room(22, "patient")]
        for expected in (second, None):
            if expected is None:
                links.unlink(self.db, second, 22, actor=staff)
            self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 0, "deferred": 1})
            self.assertEqual(links.patient_of(self.db, 11), first)
            self.assertEqual(links.patient_of(self.db, 22), expected)
            self.assertIn(11, links.separate_projects(self.db))
        links.unlink(self.db, first, 11, actor=staff)
        self.assertEqual(self.sync(*rows), {"created": 0, "rooms": 2, "deferred": 0})
        self.assertEqual(links.current_rows(self.db), [])
        links.link(self.db, first, 22, actor=staff)
        self.assertEqual(links.projects_of(self.db, first), [11, 22])

    def test_replacing_a_disputed_medical_room_cannot_regroup_the_patient_room(self):
        self.sync(room(11), room(22, "patient"))
        pid = links.patient_of(self.db, 11)
        self.sync(room(11, chart=91), room(22, "patient"), room(33))
        self.assertEqual(links.projects_of(self.db, pid), [22])
        self.assertTrue({11, 22}.issubset(links.separate_projects(self.db)))
        self.assertIsNone(links.patient_of(self.db, 33))

    def test_unlink_rejects_a_new_room_added_after_staff_review(self):
        self.sync(room(22, "patient"))
        actor = self.staff()
        pid = links.patient_of(self.db, 22)
        old = links.history(self.db, pid)[0]["link_id"]
        self.sync(room(11), room(22, "patient"))

        def unlink(ids):
            return homecare_api.write(self.db, "unlink", {"patient": pid, "actor": actor, "project": 22,
                                      "expected_projects": ids, "expected_history": old},
                                      registry=REGISTRY, allowed=None, mcs_patients=list)
        for stale in ([22], [22, 11], [11.0, 22], None):
            with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
                unlink(stale)
        self.assertEqual(links.projects_of(self.db, pid), [11, 22])
        self.assertTrue(unlink([11, 22])["ok"])
        self.assertEqual(links.projects_of(self.db, pid), [])

    def test_sheet_participation_and_manual_changes_respect_both_sources_and_launch_scope(self):
        rows = [room(1), room(2, "patient")]
        self.sync(*rows)
        staff = self.staff()
        pid = links.patient_of(self.db, 1)
        for visible in (rows, rows[1:]):
            for route in ("patient", "sheet"):
                answer = homecare_api.read(self.db, route, {"patient": str(pid)}, registry=REGISTRY,
                                           mcs_patients=lambda: visible)
                self.assertEqual(answer["mcs"]["project_id"], visible[0]["project_id"])
                self.assertEqual(answer["mcs"].get("project_ids"), [1, 2] if len(visible) == 2 else None)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            homecare_api.write(self.db, "unlink", {"actor": staff, "patient": pid, "project": 2},
                               registry=REGISTRY, allowed={2}, mcs_patients=lambda: rows[1:])
        measured = [{**r, "fetch_state": "complete", "history_floor": -1, "posts": 1, "professions": ["合成 職種"]}
                    for r in rows]
        answer = homecare_participation.participation(self.db, measured, today="2026-01-01")
        self.assertEqual(answer["projects"], [1, 2])
        self.assertEqual(answer["narrow"][0]["posts"], 2)
        measured[1]["professions"] = ["合成 他職種"]
        self.assertFalse(homecare_participation.participation(self.db, measured, today="2026-01-01")["narrow"])

    def test_concurrent_imports_are_atomic(self):
        def run(_):
            with closing(homecare_store.connect(self.path, REGISTRY.modules)) as db:
                return homecare_mcs_import.sync(db, [room(1), room(2, "patient")], registry=REGISTRY, generation="test")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, range(2)))
        self.assertEqual(sum(r["created"] for r in results), 1)
        self.assertEqual(len(records.patient_list(self.db)), 1)
        self.db.execute("""CREATE TEMP TRIGGER reject_room BEFORE INSERT ON mcs_patient_channels
                        WHEN NEW.project_id=4 BEGIN SELECT RAISE(ABORT, 'synthetic'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sync(room(3, chart=91), room(4, "patient", 91))
        self.assertEqual(len(records.patient_list(self.db)), 1)
        self.assertEqual(len(links.current_rows(self.db)), 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_events").fetchone()[0], 3)

    def test_history_and_directory_do_not_expose_a_restricted_room(self):
        rows = [room(11), room(22, "patient")]
        self.sync(*rows)
        pid = links.patient_of(self.db, 22)

        def read(route, allowed, **params):
            return homecare_api.read(self.db, route, params, registry=REGISTRY, allowed=allowed, mcs_patients=lambda: rows)

        for allowed, visible in (({22}, 22), (set(), None)):
            answer = read("patient", allowed, patient=str(pid))
            self.assertEqual(answer["mcs"]["project_id"], visible)
            self.assertNotIn("project_ids", answer["mcs"])
            self.assertEqual(answer["history"], [{"link_id": -pid}])
            self.assertEqual(answer["candidates"], [])
            logged = local_chat_homecare.mcs_subject("GET", "patient", "", None, answer)
            self.assertEqual(logged, (22, [22]) if visible else None)
            self.assertEqual(read("sheet", allowed, patient=str(pid))["mcs"]["project_id"], visible)
            patient, = read("patients", allowed)["items"]
            self.assertEqual(patient["project_id"], visible)
            self.assertEqual(read("patients", allowed, link="unlinked")["items"], [])
        self.assertEqual(links.history(self.db, pid)[0]["project_id"], 11)
        self.assertEqual(read("patients", set())["items"][0]["mcs_state"], "out_of_scope")

    def test_visit_suggestions_use_each_original_source_and_require_a_visible_staff_decision(self):
        self.sync(room(11), room(22, "patient"))
        actor = records.create(self.db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                               actor=None, registry=REGISTRY)["staff_id"]
        pid = links.patient_of(self.db, 11)
        day = "2026-01-01"
        with homecare_store.transaction(self.db):
            visit = homecare_visits.create_tx(self.db, REGISTRY, {"patient_id": pid, "visit_date": day,
                                               "kind": "pharmacy.home_visit", "staff_id": actor}, actor=actor)
        posts = [{"project_id": project, "date": day, "text": "合成 薬剤師が訪問し実施", "id": mid}
                 for mid, project in enumerate((11, 22, 33, None), 1)]

        def write(route, allowed=None, **fields):
            return homecare_api.write(self.db, route, {"actor": actor, **fields}, registry=REGISTRY, allowed=allowed,
                                      mcs_patients=list, room_posts=lambda *_: {"state": "ok", "posts": posts})

        def read(allowed):
            return homecare_api.read(self.db, "suggestions", {}, registry=REGISTRY, allowed=allowed,
                                     mcs_patients=list)["items"]

        self.assertEqual(write("visit-suggestions.generate", upto_day="2026-01-02")["made"], 2)
        self.assertEqual(write("visit-suggestions.generate", upto_day="2026-01-02")["made"], 0)
        self.assertEqual(read(set()), [])
        self.assertEqual({row["evidence"]["project_id"] for row in read(None)}, {11, 22})
        item, = read({22})
        self.assertTrue(item["source_current"])
        self.assertEqual((item["evidence"]["project_id"], item["evidence"]["post_id"]), (22, 2))
        params = {"id": item["suggestion_id"], "expected_version": item["version"]}
        for op in ("suggestion.accept", "suggestion.reject"):
            with self.assertRaises(homecare_store.Conflict):
                write(op, {11}, reason="other", **params)
        self.assertEqual(homecare_visits.visit(self.db, visit["visit_id"])["status"], "planned")
        write("suggestion.accept", {22}, **params)
        self.assertEqual(homecare_visits.visit(self.db, visit["visit_id"])["status"], "done")

    def test_old_database_retains_the_latest_staff_decision(self):
        folder = self.root / "old"
        folder.mkdir()
        for path in sorted(homecare_modules.CORE.migrations.glob("*.sql"))[:41]:
            shutil.copyfile(path, folder / path.name)
        db_path = self.root / "legacy.db"
        old = dataclasses.replace(homecare_modules.CORE, migrations=folder)
        with closing(homecare_store.connect(db_path, [old])) as db:
            actor = records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
            for project in (1, 2):
                patient = old_row(db, "patients", name="合成 既存", phone="000")
                links.link(db, patient, project, actor=actor)
            links.unlink(db, 2, 2, actor=actor)
            self.assertEqual(links.current_rows(db, rooms=[room(1, "group", chart=None)]), [])
            self.assertEqual(links.current_rows(db, rooms=[{"project_id": 1}]), links.reserved_rows(db))
            before = [tuple(row) for row in db.execute("SELECT * FROM patient_mcs_links")]
        with closing(homecare_store.connect(db_path, REGISTRY.modules)) as db:
            homecare_mcs_import.sync(db, [room(1), room(2, chart=91), room(3, "patient")],
                                     registry=REGISTRY, generation="next")
            self.assertEqual([tuple(row) for row in db.execute("SELECT * FROM patient_mcs_links")], before)
            self.assertEqual(links.patient_of(db, 1), 1)
            self.assertIsNone(links.patient_of(db, 3))
            self.assertIsNone(links.patient_of(db, 2))
            self.assertEqual(len(records.patient_list(db)), 2)

    def test_previous_channel_schema_keeps_an_automatic_patient_and_their_history(self):
        folder = self.root / "before_holds"
        folder.mkdir()
        for path in sorted(homecare_modules.CORE.migrations.glob("*.sql"))[:42]:
            shutil.copyfile(path, folder / path.name)
        path = self.root / "previous.db"
        old = dataclasses.replace(homecare_modules.CORE, migrations=folder)
        with closing(homecare_store.connect(path, [old])) as db:
            pid = old_row(db, "patients", name="合成 花子", phone="000")
            db.executemany("INSERT INTO mcs_patient_channels VALUES(?,90,?,?,1.0)",
                           [(1, "medical", pid), (2, "patient", None)])
            before = links.history(db, pid)
        with closing(homecare_store.connect_readonly(path)) as db:
            self.assertEqual(links.projects_of(db, pid), [1, 2])
            self.assertEqual(links.separate_projects(db), set())
        with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
            self.assertEqual(links.holds(db), {})
            self.assertEqual(links.history(db, pid), before)
            self.assertEqual(links.projects_of(db, pid), [1, 2])
            homecare_mcs_import.sync(db, [room(1, chart=91), room(2, "patient")],
                                     registry=REGISTRY, generation="after")
            self.assertEqual(links.projects_of(db, pid), [2])
            self.assertEqual(links.history(db, pid), before)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_patient_and_project_lookups_match_all_active_decisions_after_secondary_unlink(self):
        staff = self.staff()
        self.sync(room(11, "patient"), room(31, chart=92), room(41, chart=93))
        first = links.patient_of(self.db, 11)
        self.sync(room(11, "patient"), room(12), room(31, chart=92), room(41, chart=93))
        two = [self.manual(staff, f"合成 入居{i}") for i in (1, 2)]
        for resident in two:
            links.link(self.db, resident, 51, actor=staff, kind="facility_group")

        def compare():
            current = links.current_rows(self.db)
            for pid in [first, *two, links.patient_of(self.db, 31), None, 9999]:
                expected = [row for row in current if row["patient_id"] == pid]
                self.assertEqual(links.current_rows(self.db, patient_id=pid), expected)
                self.assertEqual(links.projects_of(self.db, pid), [row["project_id"] for row in expected])
                self.assertEqual(next(iter(links.projects_of(self.db, pid)), None), links.current(self.db).get(pid))
                for project in (11, 12, 31, 41, 51):
                    self.assertEqual(links.reserved_rows(self.db, project=project, patient_id=pid),
                                     [row for row in expected if row["project_id"] == project])

        compare()
        self.assertEqual(links.projects_of(self.db, first), [12, 11])
        with self.assertRaises(homecare_store.Conflict):
            links.link(self.db, two[0], 11, actor=staff)
        with self.assertRaises(homecare_store.Conflict):
            links.unlink(self.db, None, 11, actor=staff)
        links.unlink(self.db, first, 12, actor=staff)
        links.unlink(self.db, two[0], 51, actor=staff)
        self.assertIsNone(links.patient_of(self.db, 11))
        self.assertEqual(links.residents_of(self.db, 51), two[1:])
        compare()

    def test_intake_creates_and_links_once_or_rolls_back_both(self):
        actor = self.staff()
        rows = [room(11, chart=None)]
        original = homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
        intake = {"project": 11, "expected_room": original["rooms"][0]["revision"],
                  "expected_intake": original["rooms"][0]["intake_revision"], "reason": "合成確認"}
        request = {"actor": actor, "request_key": "synthetic-intake-key",
                   "values": {"name": "合成 花子", "phone": "000", "intake_room": intake}}

        def submit(body=request, allowed=None):
            return homecare_api.write(self.db, "patient.create", body, registry=REGISTRY,
                                      allowed=allowed, mcs_patients=lambda: rows)

        self.assertEqual(local_chat_homecare.mcs_subject("POST", "patient.create", "", request, None), (11, [11]))
        self.assertIsNone(local_chat_homecare.mcs_subject("POST", "patient.create", "", {"values": {}}, None))
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            submit(allowed=set())
        for changed in (room(11, "group", chart=None), room(11, name="合成 別人", chart=None),
                        {**room(11, chart=None), "is_archived": 1}):
            rows[0] = changed
            with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
                submit()
        rows[0] = room(11, chart=None)
        with patch.object(links, "link_tx", side_effect=homecare_store.Conflict("already_linked")):
            with self.assertRaisesRegex(homecare_store.Conflict, "already_linked"):
                submit()
        self.assertEqual(records.patient_list(self.db), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM write_requests").fetchone()[0], 0)
        answer = submit()
        self.assertEqual(answer["linked_project"], 11)
        patient = answer["record"]["patient_id"]
        self.assertEqual(links.patient_of(self.db, 11), patient)
        self.assertEqual(submit(), answer)
        second = {**request, "request_key": "synthetic-second-key"}
        with self.assertRaises(homecare_store.Conflict):
            submit(second)
        links.unlink(self.db, patient, 11, actor=actor)
        for stale in (request, second):
            with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
                submit(stale)
        self.assertIsNone(links.patient_of(self.db, 11))
        self.assertEqual(len(records.patient_list(self.db)), 1)

    def test_intake_pins_reason_and_candidate_set_independently_of_the_room(self):
        actor = self.staff()
        rows = [room(11)]
        first = self.manual(actor, "合成 花子")
        self.sync(*rows)

        def preview():
            form = homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
            return form["rooms"][0]

        def submit(seen):
            intake = {"project": 11, "expected_room": seen["revision"], "expected_intake": seen["intake_revision"]}
            values = {"name": "合成 新規", "phone": "000", "intake_room": intake}
            with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
                homecare_api.write(self.db, "patient.create", {"actor": actor, "values": values}, registry=REGISTRY,
                                   allowed=None, mcs_patients=lambda: rows)
            result = homecare_api.write(self.db, "link.bulk", {"actor": actor, "rows": [{**intake, "patient": first}]},
                                        registry=REGISTRY, allowed=None, mcs_patients=lambda: rows)
            self.assertEqual(result["results"][0]["error"], "version_conflict")
            self.assertIsNone(links.patient_of(self.db, 11))

        seen = preview()
        self.assertEqual(seen["reason"], "same_name")
        self.manual(actor, "合成 花子")
        self.assertEqual(preview()["revision"], seen["revision"])
        submit(seen)
        seen = preview()
        with patch.object(homecare_mcs_import, "deferrals", return_value=[{"project_ids": [11], "reason": "no_name"}]):
            submit(seen)
        self.assertEqual(len(records.patient_list(self.db)), 2)

    def test_intake_checks_both_rooms_and_rolls_back_if_publication_changes(self):
        actor = self.staff()
        self.manual(actor, "合成 花子")
        rows = [room(11, "patient"), room(22)]
        self.sync(*rows)
        form = homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
        intake = {"project": 22, "expected_room": form["rooms"][0]["revision"],
                  "expected_intake": form["rooms"][0]["intake_revision"]}
        body = {"actor": actor, "values": {"name": "合成 別人", "phone": "000", "intake_room": intake}}
        server = SimpleNamespace(homecare=self.path, homecare_registry=REGISTRY, snapshot=self.path, allowed={22},
                                 read_only=False, route_settings=None, tailnet_host="synthetic")
        with patch.object(local_chat_homecare, "mcs_patients", return_value=rows):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                local_chat_homecare.answer(server, "POST", "patient.create", body=body)
            server.allowed = None
            self.assertEqual(local_chat_homecare._link_subject(server, (22, [22])), (None, [22, 11]))
            with patch.object(local_chat_homecare, "_snapshot_signature", side_effect=["first", "second"]):
                with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
                    local_chat_homecare.answer(server, "POST", "patient.create", body=body)
            self.assertEqual(len(records.patient_list(self.db)), 1)
            self.assertIsNone(links.patient_of(self.db, 22))
            with patch.object(local_chat_homecare, "_snapshot_signature", return_value="stable"):
                answer = local_chat_homecare.answer(server, "POST", "patient.create", body=body)
            self.assertEqual(links.projects_of(self.db, answer["record"]["patient_id"]), [22, 11])

    def test_link_candidates_keep_review_order_visible_fields_and_audit_rooms(self):
        staff = self.staff()
        other = self.manual(staff, "合成 別人")
        values = {"name": "合成 青", "kana": "ゴウセイ アオ", "birth_date": "2001-02-03", "phone": "000"}
        same = [records.create(self.db, "patient", {**values, "status": status}, actor=staff,
                               registry=REGISTRY)["patient_id"] for status in ("ended", "active")]
        links.link(self.db, same[1], 12, actor=staff)
        links.unlink(self.db, same[1], 12, actor=staff)
        history = links.history(self.db, same[1])[0]["link_id"]
        rows = [room(31, name="ごうせい あお"), room(12, chart=91, name="合成 青"),
                room(50, chart=92, name="合成 候補なし"), room(88, "group", chart=None, name="合成 青")]

        for allowed, shown, matched in ((None, [31, 12, 50], [31, 12]), ({31, 50}, [31, 50], [31]), (set(), [], [])):
            with self.subTest(allowed=allowed):
                result = homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY,
                                           allowed=allowed, mcs_patients=lambda: rows)
                self.assertEqual([r["project_id"] for r in result["rooms"]], shown)
                subject = local_chat_homecare.mcs_subject("GET", "link-candidates", "", None, result)
                self.assertEqual(subject, (None, shown) if shown else None)
                patients = result["patients"]
                self.assertEqual([p["patient_id"] for p in patients], [*same, other] if matched else [other, *same])
                for patient in patients:
                    pid = patient["patient_id"]
                    expected = {"patient_id", "name", "kana", "birth_date", "expected_patient_version",
                                "expected_history", "candidates"}
                    if allowed is None:
                        expected.add("team")
                        self.assertEqual(patient["team"], [])
                    self.assertEqual(set(patient), expected)
                    self.assertEqual(patient["birth_date"], values["birth_date"] if allowed is None and pid in same else None)
                    self.assertEqual(patient["expected_patient_version"], 1)
                    self.assertEqual(patient["expected_history"], history if pid == same[1] else 0)
                    self.assertEqual([r["project_id"] for r in patient["candidates"]], matched if pid in same else [])

    def test_intake_reads_only_current_teams_once_without_showing_them_in_a_limited_launch(self):
        import homecare_team

        staff = records.create(self.db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                               actor=None, registry=REGISTRY)["staff_id"]
        patients = [self.manual(staff, "合成 同名") for _ in range(3)]
        assignment = homecare_team.assign(self.db, REGISTRY, patients[0], staff, "pharmacy.primary_pharmacist",
                                          expected_assignments=[], actor=staff)
        rows = [room(31, name="合成 同名")]

        def read(allowed):
            statements = []
            self.db.set_trace_callback(statements.append)
            try:
                result = homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY, allowed=allowed,
                                           mcs_patients=lambda: rows)
            finally:
                self.db.set_trace_callback(None)
            self.assertEqual(sum("FROM care_team t" in sql for sql in statements), int(allowed is None))
            return {p["patient_id"]: p for p in result["patients"]}

        full = read(None)
        self.assertEqual(full[patients[0]]["team"], [{"staff_id": staff, "staff_name": "合成 職員",
                                                      "assignment_id": assignment, "role": "pharmacy.primary_pharmacist"}])
        self.assertEqual(full[patients[1]]["team"], [])
        self.assertTrue(all("team" not in person for person in read({31}).values()))
        homecare_team.end(self.db, REGISTRY, assignment, actor=staff)
        self.assertEqual(read(None)[patients[0]]["team"], [])

    def test_link_candidates_read_even_a_later_linked_note_before_matching(self):
        staff = self.staff()
        first = self.manual(staff, "合成 01")
        linked = self.manual(staff, "合成 02")
        links.link(self.db, linked, 22, actor=staff)
        rows = [room(11, name="合成 01"), room(22, chart=91, name="合成 02")]

        def read(allowed=None):
            return homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY,
                                     allowed=allowed, mcs_patients=lambda: rows)

        self.db.execute("UPDATE patients SET caution_note=CAST(x'80' AS TEXT) WHERE patient_id=?", (linked,))
        with patch.object(links, "matching_rooms", wraps=links.matching_rooms) as match:
            for allowed in (None, {11}, set()):
                with self.subTest(allowed=allowed), self.assertRaises(sqlite3.OperationalError):
                    read(allowed)
                self.assertFalse(self.db.in_transaction)
            match.assert_not_called()
            self.db.execute("UPDATE patients SET caution_note='' WHERE patient_id=?", (linked,))
            patient, = read()["patients"]
            self.assertEqual((patient["patient_id"], [r["project_id"] for r in patient["candidates"]]), (first, [11]))
            match.assert_called_once()
            self.assertEqual(set(match.call_args.args[0]), {"patient_id", "name", "kana", "version", "birth_date"})

    def test_bulk_name_index_preserves_collisions_kana_and_order_without_repeating_same_room(self):
        staff = self.staff()
        manual = records.create(self.db, "patient", {"name": "合成 青", "kana": "ゴウセイ アオ", "phone": "000"},
                                actor=staff, registry=REGISTRY)["patient_id"]
        rows = [room(31, name="ごうせい あお"), room(12, name="合成 青"), room(78, name="ゴウセイ アオ"),
                room(88, "group", name="合成 青"), room(90, name="合成 青")]
        links.link(self.db, self.manual(staff, "合成 別人"), 90, actor=staff)
        answer = homecare_api.read(self.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
        candidate, = answer["patients"]
        self.assertEqual(candidate["patient_id"], manual)
        self.assertEqual([row["project_id"] for row in candidate["candidates"]], [31, 12, 78])
        self.assertEqual(links.matching_rooms({"name": "合成 青", "kana": "合成 青"},
                                              links.candidate_index(rows, {90})), [{"patient_name": "合成 青", "project_id": 12}])

    def test_indexed_checks_keep_new_ambiguous_peers_without_adding_hidden_rooms(self):
        pair = [room(11), room(22, "patient")]
        self.sync(*pair)
        staff, pid = self.staff(), links.patient_of(self.db, 11)
        rows = [*pair, room(33), room(44, chart=99)]
        scope = {row["project_id"]: row for row in rows}
        for index in (None, patient_channels.chart_index(rows)):
            self.assertEqual(set(row["project_id"] for row in patient_channels.related(scope, [11], index=index)),
                             {11, 22, 33})
        for route in ("patient", "sheet"):
            def read(allowed):
                return homecare_api.read(self.db, route, {"patient": str(pid)}, allowed=allowed,
                                         registry=REGISTRY, mcs_patients=lambda: rows)["mcs"]
            self.assertTrue(read(None)["on_hold"])
            self.assertIsNone(read(None)["project_id"])
            self.assertEqual(read({11, 22})["project_ids"], [11, 22])
        links.unlink(self.db, pid, 11, actor=staff)
        bulk = homecare_api.write(self.db, "link.bulk", {"actor": staff, "rows": [{"patient": pid, "project": 11}]},
                                  registry=REGISTRY, mcs_patients=lambda: rows, allowed=None)
        self.assertEqual(bulk["results"][0]["error"], "version_conflict")
        self.assertFalse(links.projects_of(self.db, pid))

    def test_published_generation_is_imported_without_a_browser_and_failure_is_retried(self):
        source = self.root / "ledger.db"
        destination = self.root / "snapshots"
        server = SimpleNamespace(snapshot=destination / "ledger-snapshot.db", allowed={1, 3}, homecare=self.path,
                                 homecare_registry=REGISTRY, read_only=False)
        watcher = local_chat_homecare.PatientImport(server)

        def tick():
            watcher.next_check = 0
            watcher.refresh()

        tick()
        self.assertEqual(watcher.state["state"], "unavailable")
        with closing(ledger.Ledger(str(source))) as store:
            with store.db:
                for project in (1, 2):
                    store.db.execute("""INSERT INTO patients(project_id,karte_id,project_type,patient_name)
                                     VALUES(?,?,'medical','合成 新規')""", (project, project))
            ledger.publish_snapshot(str(source), str(destination))
            server.read_only = True
            tick()
            self.assertEqual(records.patient_list(self.db), [])
            server.read_only = False
            tick()
            self.assertEqual(watcher.state["created"], 1)
            self.assertIsNone(links.patient_of(self.db, 2))
            with patch.object(local_chat_homecare, "View", side_effect=AssertionError("already prepared")):
                warmed = local_chat_homecare.mcs_patients(server.snapshot, server.allowed)
                self.assertEqual([r["project_id"] for r in warmed], [1])
                warmed[0]["karte_id"] = 808
                self.assertEqual(local_chat_homecare.mcs_patients(server.snapshot, server.allowed)[0]["karte_id"], 1)
            other = local_chat_homecare.mcs_patients(server.snapshot, {2})
            self.assertEqual([r["project_id"] for r in other], [2])
            with store.db:
                store.db.execute("""INSERT INTO patients(project_id,karte_id,project_type,patient_name)
                                 VALUES(3,1,'patient','合成 新規')""")
            ledger.publish_snapshot(str(source), str(destination))
            tick()
            self.assertEqual(watcher.state, {"state": "ready", "created": 0, "rooms": 1, "deferred": 0})
            self.assertEqual(links.patient_of(self.db, 1), links.patient_of(self.db, 3))
            self.assertEqual([r["project_id"] for r in local_chat_homecare.mcs_patients(server.snapshot, {1, 3})],
                             [1, 3])
            with store.db:
                store.db.execute("UPDATE patients SET karte_id=4 WHERE project_id=3")
            ledger.publish_snapshot(str(source), str(destination))
            # A request issued before the five-second tick cannot use the superseded link.
            server.patient_import = watcher
            local_chat_homecare.refresh_import(server)
            self.assertIsNone(links.patient_of(self.db, 3))
            self.assertEqual(links.holds(self.db), {3: "identity_changed"})
            self.assertEqual(local_chat_homecare.mcs_patients(server.snapshot, server.allowed)[1]["karte_id"], 4)
