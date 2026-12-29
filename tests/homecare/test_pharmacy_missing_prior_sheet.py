"""対象薬の保存行が欠けた処方を、施設の1枚とチャットの経過で安全に扱う。"""
from contextlib import closing, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_facilities as facilities
import homecare_links
from homecare_records import InvalidFields
from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, staff_and_patient
import pharmacy_copy as copying
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


class TestMissingPriorSheet(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        self.actor, self.pid = staff_and_patient(self.db)
        homecare_links.link(self.db, self.pid, 11, actor=self.actor)
        self.facility = facilities.create_facility(self.db, {"name": "合成ホーム"}, actor=self.actor)["facility_id"]
        facilities.start_residency(self.db, {"patient_id": self.pid, "facility_id": self.facility,
                                             "started_on": "2026-01-01"}, actor=self.actor)

    def save(self, day, *, targets=(), **extra):
        rows = [line("合成薬A", days=7), line("合成薬B", drug_code="690000002", days=7)]
        if targets:
            rows.insert(0, line("合成薬X", drug_code="690000003", days=7))
        orders = [{"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
                   "targets": [{"scope": "line", "number": number}], "value": {"method": "one_pack"}}
                  for number in targets]
        values = {"patient_id": self.pid, "institution": "合成診療所", "prescription_kind": "regular",
                  "issued_on": f"2026-12-{day:02}", "lines": rows, "instructions": orders, **extra}
        digest = prescriptions.draft(self.db, values)["digest"]
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)

    def remove_first(self, rx):
        with transaction(self.db):
            self.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                            (rx["prescription_id"],))

    def sheet(self, allowed=None):
        return homecare_api.read(self.db, "facility-sheet", {"facility": str(self.facility), "day": "2026-12-31"},
                                 registry=REGISTRY, allowed={11} if allowed is None else allowed)

    def chat(self, allowed=None):
        rooms = [{"project_id": 11, "patient_name": "合成 患者"}]

        def render(channel, *, review):
            return {"review": {"project_id": channel["project_id"], "sections": []}, "snapshot": {}}

        return homecare_api.read(self.db, "patient-workspace", {"project": "11", "part": "chat"},
                                 registry=REGISTRY, allowed={11} if allowed is None else allowed,
                                 sheet_reader=lambda projects: nullcontext((rooms, render)))

    def test_facility_missing_current_target_never_means_unchanged(self):
        previous = self.save(1)
        current = self.save(8, targets=(1, 3))
        self.remove_first(current)
        item, = self.sheet()["items"][0]["modules"]["pharmacy"]
        self.assertIn("指示", item["value"])
        self.assertIn("原本", item["caution"])
        self.assertIn("比べられません", item["value"])
        self.assertIsNone(item["started_on"])
        self.assertNotIn("変わりはありません", item["value"])
        self.assertEqual([ref["id"] for ref in item["basis"]],
                         [current["prescription_id"], previous["prescription_id"]])

    def test_chat_keeps_good_history_and_skips_voided_only(self):
        first = self.save(1)
        broken = self.save(8, targets=(1,))
        self.remove_first(broken)
        before = self.db.total_changes
        event, old = self.chat()["workspace_modules"]["pharmacy"]["prescription_events"]["items"]
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual((event["prescription_id"], event["version"]), (broken["prescription_id"], broken["version"]))
        self.assertEqual(event["comparison_state"], "unreadable_targets")
        self.assertEqual(event["previous"], copying.reference(first))
        self.assertIn("原本", event["comparison_caution"])
        self.assertEqual((event["differences"], event["difference_count"], event["lines"]), ([], 0, []))
        self.assertIn("合成薬A", old["lines"][0])
        prescriptions.void(self.db, broken["prescription_id"], "entry_error", "",
                           expected_version=broken["version"], actor=self.actor)
        self.assertEqual(self.chat()["workspace_modules"]["pharmacy"]["prescription_events"]["items"], [old])

    def test_unreadable_partner_outside_the_page_is_not_replaced_by_an_older_course(self):
        self.save(1)
        previous = self.save(8, targets=(1, 3))
        current = self.save(15)
        self.remove_first(previous)
        item, = self.sheet()["items"][0]["modules"]["pharmacy"]
        self.assertEqual([ref["id"] for ref in item["basis"]],
                         [current["prescription_id"], previous["prescription_id"]])
        self.assertIn(previous["issued_on"], item["value"])
        self.assertIn("比べられません", item["value"])
        self.assertIn("原本", item["caution"])
        page = copying.timeline_events(self.db, self.pid, limit=1)
        self.assertTrue(page["truncated"])
        self.assertEqual(page["total"], 3)
        event, = page["items"]
        self.assertEqual(event["previous"], copying.reference(previous))
        self.assertEqual(event["comparison_state"], "unreadable_targets")
        self.assertIn(previous["issued_on"], event["comparison_caution"])
        self.assertIn("合成薬B", event["lines"][0])
        self.assertEqual(event["differences"], [])
        self.assertEqual(event, self.chat()["workspace_modules"]["pharmacy"]["prescription_events"]["items"][0])

    def test_missing_target_with_no_partner_stays_in_scope_and_read_only(self):
        broken = self.save(1, targets=(1,))
        self.remove_first(broken)
        item, = self.sheet()["items"][0]["modules"]["pharmacy"]
        self.assertIn("指示", item["caution"])
        event, = self.chat()["workspace_modules"]["pharmacy"]["prescription_events"]["items"]
        self.assertIsNone(event["previous"])
        self.assertIn("指示", event["comparison_caution"])
        self.assertEqual(self.sheet(allowed={12})["items"], [])
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.chat(allowed={12})
        with self.assertRaises(InvalidFields):
            prescriptions.prescription(self.db, broken["prescription_id"])

    def test_sparse_but_resolved_target_still_reaches_the_comparison(self):
        self.save(1)
        current = self.save(8, targets=(3,))
        self.remove_first(current)
        item, = self.sheet()["items"][0]["modules"]["pharmacy"]
        self.assertIn("一包化", item["value"])
        event = self.chat()["workspace_modules"]["pharmacy"]["prescription_events"]["items"][0]
        self.assertEqual(event["comparison_state"], "ok")
        self.assertEqual(event["differences"], [item["value"]])

    def test_missing_group_does_not_break_another_source_or_add_reads(self):
        self.save(1)
        broken = self.save(8, prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1]}])
        self.save(10, institution="合成別医院")
        self.save(17, institution="合成別医院")

        def read():
            queries = []
            self.db.set_trace_callback(lambda statement: queries.append(1))
            try:
                events = self.chat()["workspace_modules"]["pharmacy"]["prescription_events"]
            finally:
                self.db.set_trace_callback(None)
            return len(queries), events["items"]

        count, original = read()
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_prep_members SET position=3 WHERE prescription_id=?",
                            (broken["prescription_id"],))
        actual_count, events = read()
        self.assertEqual(actual_count, count)
        self.assertEqual(events[:2], original[:2])
        self.assertEqual(events[2]["comparison_state"], "unreadable_targets")
        self.assertEqual(events[2]["differences"], [])
        self.assertEqual(events[3], original[3])

    def test_review_mode_never_formats_an_unreadable_direction_as_a_legacy_line(self):
        previous = self.save(1)
        self.save(8)
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?",
                            (previous["prescription_id"],))
        current, broken = self.chat()["workspace_modules"]["pharmacy"]["prescription_events"]["items"]
        self.assertEqual(current["previous"], copying.reference(previous))
        self.assertIn("合成薬A", current["lines"][0])
        self.assertEqual(broken["lines"], [])
        for event in (current, broken):
            self.assertEqual(event["comparison_state"], "unreadable_direction")
            self.assertIn("読めない行", event["comparison_caution"])
            self.assertEqual(event["differences"], [])
