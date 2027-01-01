"""患者シートの在宅協力薬局の要約。急変連絡・変更共有と代行案件を、件数の上限で黙って落とさない。すべて合成。"""
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_records
import homecare_store
import pharmacy_api
import pharmacy_cooperation as cooperation


REGISTRY = homecare_catalog.registry(["pharmacy"])


class CooperationSheetTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.enterContext(closing(homecare_store.connect(root / "care.db", REGISTRY.modules)))
        self.staff = homecare_records.create(self.db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
        self.patient, self.other = (homecare_records.create(self.db, "patient", {"name": name, "phone": "000-0000-0000"}, actor=self.staff,
                                                            registry=REGISTRY)["patient_id"] for name in ("合成 一", "合成 二"))
        self.messages = 0

    def event(self, kind, hour=None, *, patient=None, case=None):
        """取込みは呼んだ順。hour は投稿時刻で、None は時刻不明。"""
        self.messages += 1
        posted = "" if hour is None else f"2028-01-03T{hour:02d}:00:00+09:00"
        with self.db:
            return self.db.execute(
                "INSERT INTO pharmacy_cooperation_events(case_id,patient_id,project_id,message_id,template_no,event_kind,"
                "match_state,posted_at,posted_at_ts,body_text,parsed_json,imported_at) VALUES(?,?,11,?,1,?,'linked',?,?,?,?,1)",
                (case, patient or self.patient, self.messages, kind, posted,
                 None if hour is None else 1830384000 + hour * 3600, "合成の本文", "{}")).lastrowid

    def case(self, status, reason="合成の依頼"):
        return cooperation.create_case(self.db, {"patient_id": self.patient, "status": status, "reason": reason},
                                       actor=self.staff)["case_id"]

    def sheet(self):
        return pharmacy_api.sheet(self.db, self.patient)

    def shown(self):
        return [row["event_id"] for row in self.sheet()["cooperation_events"]]

    def test_an_urgent_post_stays_whatever_else_was_imported_after_it(self):
        case = self.case("requested")
        urgent = self.event("urgent", 20)
        for count in range(1, 9):
            self.event("report", 9, case=case if count % 2 else None)
            with self.subTest(others=count):
                self.assertEqual(self.shown(), [urgent])
        self.assertEqual(self.sheet()["cooperation_events_more"], {"urgent": 0, "plan_change": 0})

    def test_only_this_patients_urgent_and_plan_changes_without_a_case_are_summarised(self):
        self.assertEqual(self.shown(), [])
        self.event("urgent", 9, patient=self.other)
        self.event("urgent", 9, case=self.case("requested"))
        self.event("direct_contact", 9)
        self.assertEqual(self.shown(), [])
        self.assertEqual(self.sheet()["cooperation_events_more"], {"urgent": 0, "plan_change": 0})

    def test_posts_follow_the_posted_time_then_the_import_and_unknown_times_come_last(self):
        unknown = self.event("urgent")
        latest = self.event("urgent", 12)
        first, second = self.event("plan_change", 10), self.event("urgent", 10)
        early = self.event("plan_change", 8)
        self.assertEqual(self.shown(), [latest, second, first, early, unknown])

    def test_a_time_kept_only_as_text_is_not_an_unknown_time(self):
        self.messages += 1
        with self.db:
            textual = self.db.execute(
                "INSERT INTO pharmacy_cooperation_events(patient_id,project_id,message_id,template_no,event_kind,match_state,"
                "posted_at,body_text,parsed_json,imported_at) VALUES(?,11,?,1,'urgent','linked','2028-01-03T09:00:00+09:00','','{}',1)",
                (self.patient, self.messages)).lastrowid
        early = self.event("urgent", 8)
        self.assertEqual(self.shown(), [textual, early])

    def test_posts_past_the_summary_are_counted_by_kind_and_reachable_in_the_register(self):
        hidden = [self.event("urgent"), self.event("urgent", 1), self.event("plan_change", 2)]
        for hour in range(10, 15):
            self.event("plan_change", hour)
        for _ in range(20):
            self.event("report", 20)
        part = self.sheet()
        self.assertEqual(len(part["cooperation_events"]), 5)
        self.assertEqual(part["cooperation_events_more"], {"urgent": 2, "plan_change": 1})
        found, offset = [], 0
        while True:  # 登録画面の履歴は、案件や種別で絞らない件数のまま続きを読む
            page = homecare_api.read(self.db, "pharmacy/cooperation/events",
                                     {"patient": str(self.patient), "offset": str(offset)}, registry=REGISTRY)
            found += [row["event_id"] for row in page["items"]]
            offset += len(page["items"])
            if not page["more"]:
                break
        self.assertEqual(len(found), 28)
        self.assertLessEqual(set(hidden), set(found))

    def test_open_cases_are_read_together_and_the_rest_is_counted_by_status(self):
        self.assertEqual(self.sheet()["cooperation_cases"], [])
        accepted = self.case("accepted")
        requested = [self.case("requested") for _ in range(6)]
        self.case("reported")
        part = self.sheet()
        self.assertEqual([row["case_id"] for row in part["cooperation_cases"]], requested[:0:-1])
        self.assertEqual(part["cooperation_cases_more"], {"requested": 1, "accepted": 1})
        cooperation.update_case(self.db, requested[5], {"status": "cancelled"}, expected_version=1, actor=self.staff)
        cooperation.update_case(self.db, requested[4], {"status": "cancelled"}, expected_version=1, actor=self.staff)
        part = self.sheet()
        self.assertEqual([row["case_id"] for row in part["cooperation_cases"]], [*requested[3::-1], accepted])
        self.assertEqual(part["cooperation_cases_more"], {"requested": 0, "accepted": 0})

    def test_office_queues_share_a_revision_across_states_and_pages_within_scope(self):
        homecare_links.link(self.db, self.patient, 11, actor=self.staff)

        def queue(status, offset=0):
            return homecare_api.read(self.db, "pharmacy/cooperation/cases", {"status": status, "offset": str(offset)},
                                     registry=REGISTRY, allowed={11})

        cases = [self.case("requested") for _ in range(51)]
        accepted = queue("accepted")
        first = queue("requested")
        self.assertEqual(accepted["items"], [])
        self.assertEqual(first["history_revision"], accepted["history_revision"])
        self.assertTrue(first["more"])
        self.assertEqual([row["case_id"] for row in first["items"]], cases[:0:-1])
        cooperation.create_case(self.db, {"patient_id": self.other, "status": "accepted", "reason": "合成の範囲外"},
                                actor=self.staff)
        self.assertEqual(queue("accepted"), accepted)
        cooperation.update_case(self.db, cases[-1], {"status": "accepted"}, expected_version=1, actor=self.staff)
        beyond = queue("requested", 50)
        self.assertEqual(beyond["items"], [])
        self.assertNotEqual(beyond["history_revision"], first["history_revision"])
        requested, accepted = queue("requested"), queue("accepted")
        self.assertEqual(requested["history_revision"], accepted["history_revision"])
        self.assertEqual(beyond["history_revision"], accepted["history_revision"])
        self.assertEqual([row["case_id"] for row in requested["items"]], cases[-2::-1])
        self.assertEqual([row["case_id"] for row in accepted["items"]], [cases[-1]])

    def test_a_restricted_launch_reads_the_summary_only_for_patients_in_its_rooms(self):
        homecare_links.link(self.db, self.patient, 11, actor=self.staff)
        urgent = self.event("urgent", 9)

        def read(allowed):
            return homecare_api.sheet(self.db, self.patient, registry=REGISTRY, allowed=allowed, part="details",
                                      mcs_patients=lambda: [{"project_id": 11, "patient_name": "合成 一"}])
        for allowed in (None, {11}):
            part = read(allowed)["modules"]["pharmacy"]
            self.assertEqual([row["event_id"] for row in part["cooperation_events"]], [urgent])
        outside = read({22})
        self.assertTrue(outside["clinical_restricted"])
        self.assertNotIn("modules", outside)


if __name__ == "__main__":
    unittest.main()
