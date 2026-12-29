"""Synthetic cooperative-pharmacy posts when MCS changes before the next board import."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_mcs_import
import homecare_modules
import homecare_post_imports
import homecare_records
import homecare_store
from homecare_testkit import old_row
import ledger
import patient_channels
import pharmacy_cooperation as cooperation
import pharmacy_cooperation_import as importing


REGISTRY = homecare_catalog.registry(["pharmacy"])
REQUEST = """患者: 合成 検証 様

■ 依頼の理由（緊急その他やむを得ない事由）
合成の依頼

■ お願いしたい内容
合成の確認

■ 希望日時
1月4日 午前
"""
REPLY = """患者: 合成 検証 様

■ 回答
対応できます

・訪問予定: 1月4日 10時
・訪問者: 合成 職員（薬剤師）
"""


class CooperationChannelsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ledger = self.enterContext(closing(ledger.Ledger(str(root / "source.db")))).db
        self.hc = self.enterContext(closing(homecare_store.connect(root / "care.db", REGISTRY.modules)))
        self.staff = homecare_records.create(self.hc, "staff", {"name": "合成 職員"},
                                             actor=None, registry=REGISTRY)["staff_id"]
        with self.ledger:
            self.ledger.executemany("INSERT INTO patients(project_id,karte_id,project_type,patient_name) "
                                    "VALUES(?,71,?,'合成 検証')", [(11, "medical"), (22, "patient")])

    def sources(self):
        return patient_channels.rooms(self.ledger, None)

    def register(self):
        homecare_mcs_import.sync(self.hc, patient_channels.rooms(self.ledger, None),
                                 registry=REGISTRY, generation="test")
        return homecare_links.patient_of(self.hc, 11)

    def review(self, patient):
        details = homecare_api.read(self.hc, "patient", {"patient": str(patient)},
                                    registry=REGISTRY, mcs_patients=self.sources)
        return {"actor": self.staff, "confirm_current": True, "patient": patient,
                "project": details["mcs"]["project_id"], "expected_room": details["mcs"]["confirm_revision"],
                "expected_history": details["history"][0]["link_id"],
                "expected_patient_version": details["patient"]["version"]}

    def confirm(self, body, *, allowed=None):
        homecare_api.write(self.hc, "link", body, registry=REGISTRY, allowed=allowed, mcs_patients=self.sources)

    def confirmed_patient(self):
        patient = self.register()
        self.confirm(self.review(patient))
        return patient

    def chart(self, chart):
        with self.ledger:
            self.ledger.execute("UPDATE patients SET karte_id=? WHERE project_id=22", (chart,))

    def post(self, mid, project=22, *, body=REQUEST, parent=None, state="full"):
        with self.ledger:
            self.ledger.execute("INSERT INTO messages(message_id,project_id,parent_id,posted_at_ts,body_text,"
                                "body_state,content_hash) VALUES(?,?,?,1700000000,?,?,?)",
                                (mid, project, parent, body, state, f"{mid:064x}"))

    def scan(self):
        return importing.scan_messages(self.ledger, self.hc, REGISTRY, now=1700000000)

    def events(self):
        return [tuple(row) for row in self.hc.execute(
            "SELECT message_id,patient_id,match_state,source_karte_id FROM pharmacy_cooperation_events ORDER BY message_id")]

    def test_post_and_reply_wait_for_staff_confirmation_then_relink_once(self):
        self.post(1)
        self.post(2, body=REPLY, parent=1)
        self.assertEqual(self.scan()["unlinked"], 2)
        patient = self.register()
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(homecare_links.projects_of(self.hc, patient), [11, 22])
        self.assertEqual(homecare_links.confirmed_sources(self.hc), set())
        review = self.review(patient)
        for key in ("expected_history", "expected_patient_version", "expected_room"):
            with self.assertRaises(ValueError):
                self.confirm({k: v for k, v in review.items() if k != key})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.confirm(review, allowed={11})
        self.assertEqual(homecare_links.confirmed_sources(self.hc), set())
        self.confirm(review)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.confirm(review)
        self.assertEqual(homecare_links.confirmed_sources(self.hc), {(patient, 11), (patient, 22)})
        self.assertEqual(self.scan()["relinked"], 2)
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(self.events(), [(1, patient, "linked", 71), (2, patient, "linked", 71)])
        case, = cooperation.list_cases(self.hc, patient_id=patient)
        self.assertEqual(case["status"], "accepted")

    def test_only_a_module_that_declares_it_asks_to_confirm_the_rooms(self):
        patient = self.register()

        def asked(**declared):
            registry = homecare_modules.Registry([homecare_modules.Module("nursing", "合成職種", **declared)])
            details = homecare_api.read(self.hc, "patient", {"patient": str(patient)},
                                        registry=registry, mcs_patients=self.sources)
            return details["mcs"].get("confirm_revision")

        self.assertIsNone(asked())
        self.assertEqual(asked(room_confirmation=True), self.review(patient)["expected_room"])

    def test_later_medical_room_is_visible_but_only_reviewed_rooms_can_update_cases(self):
        with self.ledger:
            self.ledger.execute("DELETE FROM patients WHERE project_id=11")
        self.register()
        patient = homecare_links.patient_of(self.hc, 22)
        first = self.review(patient)
        self.confirm(first)
        self.assertEqual(homecare_links.confirmed_sources(self.hc), {(patient, 22)})
        with self.ledger:
            self.ledger.execute("INSERT INTO patients(project_id,karte_id,project_type,patient_name) "
                                "VALUES(11,71,'medical','合成 検証')")
        self.assertEqual(self.register(), patient)
        self.assertEqual(homecare_links.projects_of(self.hc, patient), [11, 22])
        self.post(1, 11)
        self.post(2, 22)
        self.assertEqual(self.scan()["unlinked"], 1)
        self.assertEqual(self.events(), [(1, None, "unlinked", 71), (2, patient, "linked", 71)])
        both = self.review(patient)
        self.assertEqual(both["project"], 11)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.confirm({**both, "expected_room": first["expected_room"]})
        self.confirm(both)
        self.assertEqual(self.scan()["relinked"], 1)
        self.assertEqual(homecare_links.projects_of(self.hc, patient), [11, 22])
        self.assertEqual([r["project_id"] for r in homecare_links.history(self.hc, patient)], [22, 22, 22])
        self.assertEqual(self.register(), patient)
        self.assertEqual(homecare_links.confirmed_sources(self.hc), {(patient, 11), (patient, 22)})
        homecare_links.unlink(self.hc, patient, 11, actor=self.staff)
        self.assertEqual(homecare_links.projects_of(self.hc, patient), [])
        self.assertEqual(homecare_links.confirmed_sources(self.hc), set())
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append_only"):
            self.hc.execute("DELETE FROM patient_mcs_link_sources")

    def test_other_chart_and_its_replies_cannot_update_the_only_open_case(self):
        patient = self.confirmed_patient()
        self.chart(72)
        self.post(1)
        self.assertEqual(self.scan()["unlinked"], 1)
        self.chart(71)
        self.post(2)
        self.post(3, body=REPLY, parent=1)
        self.assertEqual(self.scan()["unlinked"], 1)
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(self.events(), [(1, None, "unlinked", 72), (2, patient, "linked", 71),
                                         (3, None, "unlinked", 71)])
        case, = cooperation.list_cases(self.hc, patient_id=patient)
        self.assertEqual((case["request_message_id"], case["status"]), (2, "requested"))
        self.post(4, body=REPLY, parent=2)
        self.assertEqual(self.scan()["unlinked"], 0)
        self.assertEqual(cooperation.case(self.hc, case["case_id"])["response_message_id"], 4)
        self.assertEqual(len(cooperation.list_unlinked_events(self.hc, visible_projects={22})), 2)
        self.assertEqual(cooperation.list_unlinked_events(self.hc, visible_projects={11}), [])
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append_only"):
            self.hc.execute("UPDATE pharmacy_cooperation_events SET source_karte_id=71 WHERE message_id=1")

    def test_late_replies_do_not_complete_the_next_case(self):
        self._check_late_replies(relink=False)

    def test_late_replies_stay_unlinked_after_room_confirmation(self):
        self._check_late_replies(relink=True)

    def _check_late_replies(self, *, relink):
        report = "訪問日時: 1月4日 10時\n薬剤服用歴への記載は完了しています\n■ 実施した内容\n合成の報告"
        if not relink:
            patient = self.confirmed_patient()
        self.post(1)
        self.post(2)  # a repost of the same request
        self.post(3, body=REPLY, parent=2)
        self.post(4, body=report, parent=1)
        self.post(5, body=REQUEST.replace("1月4日", "1月5日"))
        for mid, parent in enumerate((1, 2, 3, 4), 6):
            self.post(mid, body=report, parent=parent)
        self.post(10, body=REPLY, parent=1)
        self.post(11, body="急変・異常のご連絡", parent=1)
        self.post(12, body=report, parent=6)  # a reply to a held report must not bypass review
        if relink:
            self.assertEqual(self.scan()["unlinked"], 12)
            patient = self.confirmed_patient()
        self.scan()
        self.assertEqual(self.scan()["relinked"], 0)
        rows = self.hc.execute("SELECT request_message_id,status,report_message_id,version "
                               "FROM pharmacy_cooperation_cases ORDER BY case_id")
        self.assertEqual([tuple(row) for row in rows], [(1, "reported", 4, 3), (5, "requested", None, 1)])
        held = self.hc.execute("SELECT patient_id,case_id,match_state FROM pharmacy_cooperation_events "
                               "WHERE message_id BETWEEN 6 AND 12")
        self.assertEqual([tuple(row) for row in held], [(patient, None, "unlinked")] * 7)
        failures = self.hc.execute("SELECT COUNT(*) FROM audit_events WHERE kind='pharmacy.cooperation.event.apply_failed' "
                                   "AND json_extract(after_json,'$.error')='AmbiguousOpenCase'")
        self.assertEqual(failures.fetchone()[0], 7)
        self.post(13, body=report.replace("1月4日", "1月5日"), parent=5)
        self.assertEqual(self.scan()["unlinked"], 0)
        self.assertEqual(self.hc.execute("SELECT report_message_id FROM pharmacy_cooperation_cases "
                                         "WHERE request_message_id=5").fetchone()[0], 13)

    def test_a_snippet_keeps_its_chart_and_cannot_block_the_next_charts_complete_request(self):
        patient = self.confirmed_patient()
        self.chart(72)
        self.post(1, state="snippet")
        self.assertEqual(self.scan()["pending"], 1)
        self.chart(71)
        self.post(2)
        self.assertEqual(self.scan()["imported"], 1)
        self.assertEqual(self.events(), [(2, patient, "linked", 71)])
        with self.ledger:
            self.ledger.execute("UPDATE messages SET body_state='full' WHERE message_id=1")
        self.assertEqual(self.scan()["unlinked"], 1)
        self.assertEqual(self.events()[0], (1, None, "unlinked", 72))
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(self.hc.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_a_permanent_snippet_does_not_starve_later_completed_bodies(self):
        patient = self.confirmed_patient()
        self.post(1, 11, state="snippet")
        self.post(2, 22, state="snippet")
        self.assertEqual(self.scan()["pending"], 2)
        with self.ledger:
            self.ledger.execute("UPDATE messages SET body_state='full' WHERE message_id=2")
        for now in (1700000001, 1700000002):
            importing.scan_messages(self.ledger, self.hc, REGISTRY, limit=2, now=now)
        self.assertEqual(self.events(), [(2, patient, "linked", 71)])
        self.assertEqual([tuple(row) for row in self.hc.execute(
            "SELECT message_id,source_karte_id FROM pharmacy_cooperation_pending_messages")], [(1, 71)])

    def test_upgrade_preserves_legacy_events_pending_rows_and_reviewed_rooms(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        modules = []
        for module in REGISTRY.modules:
            folder = root / module.name
            folder.mkdir()
            version = {"core": 41, "pharmacy": 17}[module.name]
            for path in sorted(module.migrations.glob("*.sql"))[:version]:
                shutil.copyfile(path, folder / path.name)
            modules.append(replace(module, migrations=folder))
        path = root / "old.db"
        with closing(homecare_store.connect(path, modules)) as old:
            actor = homecare_records.create(old, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
            patient = old_row(old, "patients", name="合成 検証", phone="000")
            homecare_links.link(old, patient, 22, actor=actor)
            old.execute("INSERT INTO pharmacy_cooperation_events(project_id,message_id,template_no,event_kind,"
                        "match_state,body_text,parsed_json,imported_at) VALUES(22,1,2,'request','unlinked',?,?,1)",
                        (REQUEST, json.dumps(importing.parse_message(REQUEST))))
            old.execute("INSERT INTO pharmacy_cooperation_pending_messages VALUES(2,11,1,1)")
        with closing(homecare_store.connect_readonly(path)) as db:
            self.assertEqual(homecare_links.confirmed_sources(db), {(patient, 22)})
        self.post(2, 11)
        for attempt in (1, 2):
            with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
                homecare_mcs_import.sync(db, self.sources(), registry=REGISTRY, generation="test")
                self.assertEqual(homecare_links.projects_of(db, patient), [22] if attempt == 1 else [11, 22])
                self.assertEqual(homecare_links.confirmed_sources(db), {(patient, 22)})
                if attempt == 1:
                    self.assertFalse(homecare_post_imports.patient_rooms(db, self.sources()))
                    held = importing.scan_messages(self.ledger, db, REGISTRY, now=1700000000)
                    self.assertEqual(held["relinked"], 0)
                    details = homecare_api.read(db, "patient", {"patient": str(patient)},
                                                registry=REGISTRY, mcs_patients=self.sources)
                    body = {"actor": actor, "patient": patient, "project": 22, "confirm_current": True,
                            "expected_room": details["mcs"]["confirm_revision"],
                            "expected_history": details["history"][0]["link_id"],
                            "expected_patient_version": details["patient"]["version"]}
                    homecare_api.write(db, "link", body, registry=REGISTRY, allowed=None, mcs_patients=self.sources)
                self.assertEqual(homecare_post_imports.patient_rooms(db, self.sources()), {22: patient})
                outcome = importing.scan_messages(self.ledger, db, REGISTRY, now=1700000000)
                self.assertEqual(outcome["relinked"], int(attempt == 1))
                self.assertEqual([tuple(row) for row in db.execute(
                    "SELECT message_id,patient_id,source_karte_id FROM pharmacy_cooperation_events ORDER BY message_id")],
                    [(1, patient, None), (2, None, 71)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_old_chart_backlog_is_filtered_before_the_batch_limit(self):
        self.chart(72)
        for mid in range(1, importing.RELINK_LIMIT + 2):
            self.post(mid)
        self.assertEqual(self.scan()["unlinked"], importing.RELINK_LIMIT + 1)
        self.chart(71)
        self.post(importing.RELINK_LIMIT + 2)
        self.scan()
        patient = self.confirmed_patient()
        self.assertEqual(self.scan()["relinked"], 1)
        self.assertEqual(self.events()[-1][1:], (patient, "linked", 71))
        self.assertEqual(self.scan()["relinked"], 0)

    def turn_personal_room_into_group(self):
        with self.ledger:
            self.ledger.execute("UPDATE patients SET karte_id=NULL WHERE project_id=22")
        patient = homecare_records.create(self.hc, "patient", {"name": "合成 検証", "phone": "000"},
                                          actor=self.staff, registry=REGISTRY)["patient_id"]
        homecare_links.link(self.hc, patient, 22, actor=self.staff)
        self.assertEqual(homecare_post_imports.patient_rooms(self.hc, self.sources()), {22: patient})
        with self.ledger:
            self.ledger.execute("UPDATE patients SET project_type='group' WHERE project_id=22")
        return patient

    def test_an_unpinned_room_needs_review_of_the_chart_before_attaching_posts(self):
        patient = homecare_records.create(self.hc, "patient", {"name": "合成 検証", "phone": "000"},
                                          actor=self.staff, registry=REGISTRY)["patient_id"]
        homecare_links.link(self.hc, patient, 22, actor=self.staff)
        review = self.review(patient)
        self.chart(72)
        self.post(1)
        self.assertEqual(self.scan()["unlinked"], 1)
        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            self.confirm(review)
        self.chart(71)
        self.confirm(review)
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(homecare_post_imports.patient_rooms(self.hc, self.sources()), {22: patient})
        self.chart(72)
        self.assertFalse(homecare_post_imports.patient_rooms(self.hc, self.sources()))
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(self.events(), [(1, None, "unlinked", 72)])

    def test_personal_room_without_chart_turning_shared_does_not_update_the_patient(self):
        patient = self.turn_personal_room_into_group()
        self.post(1)
        self.assertEqual(self.scan()["unlinked"], 1)
        self.assertEqual(self.events(), [(1, None, "unlinked", None)])
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(cooperation.list_cases(self.hc, patient_id=patient), [])
        self.assertEqual(homecare_links.confirmed_sources(self.hc), {(patient, 22)})

    def test_shared_templates_and_pending_bodies_do_not_follow_the_room_back_to_a_patient(self):
        patient = self.turn_personal_room_into_group()
        self.post(1)
        self.post(2, state="snippet")
        self.assertEqual(self.scan()["pending"], 1)
        with self.ledger:
            self.ledger.execute("UPDATE patients SET project_type='patient' WHERE project_id=22")
        self.post(3, body=REPLY, parent=1)
        self.post(4)
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(self.events(), [(1, None, "unlinked", None), (3, None, "unlinked", None),
                                         (4, patient, "linked", None)])
        with self.ledger:
            self.ledger.execute("UPDATE messages SET body_state='full' WHERE message_id=2")
        self.assertEqual(self.scan()["unlinked"], 1)
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(self.events()[1], (2, None, "unlinked", None))
        self.assertEqual(len(cooperation.list_cases(self.hc, patient_id=patient)), 1)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append_only"):
            self.hc.execute("UPDATE pharmacy_cooperation_events SET source_shared=0 WHERE message_id=1")

    def test_current_collection_supersedes_stale_channel_without_disabling_its_other_side(self):
        patient = self.confirmed_patient()
        self.chart(72)
        self.post(1)
        self.post(2, 11)
        self.assertEqual(self.scan()["unlinked"], 1)
        self.assertEqual(self.events(), [(1, None, "unlinked", 72), (2, patient, "linked", 71)])
        self.assertEqual(homecare_links.projects_of(self.hc, patient), [11, 22])
        self.register()
        self.assertEqual(homecare_links.projects_of(self.hc, patient), [11])
        self.assertEqual(self.scan()["relinked"], 0)

    def test_reply_to_a_previous_patients_request_stays_unresolved_after_a_manual_relink(self):
        first = self.confirmed_patient()
        self.post(1)
        self.scan()
        actor = self.staff
        other = homecare_records.create(self.hc, "patient", {"name": "合成 別人", "phone": "000"},
                                        actor=actor, registry=REGISTRY)["patient_id"]
        homecare_links.unlink(self.hc, first, 22, actor=actor)
        homecare_links.link(self.hc, other, 22, actor=actor)
        self.post(2, body=REPLY, parent=1)
        self.post(3)
        self.scan()
        self.assertEqual(self.scan()["relinked"], 0)
        self.assertEqual(self.events(), [(1, first, "linked", 71), (2, None, "unlinked", 71),
                                         (3, other, "linked", 71)])
        for patient in (first, other):
            case, = cooperation.list_cases(self.hc, patient_id=patient)
            self.assertEqual(case["status"], "requested")
