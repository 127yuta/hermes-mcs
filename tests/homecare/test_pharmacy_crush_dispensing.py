"""紙と手入力の粉砕指示を、薬剤師の確認と調剤工程まで合成処方で照合する。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_settings
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import pharmacy_api
import pharmacy_copy
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_origin_cases as origin
from techo_testkit import encode
from test_pharmacy_read_quantities import HEAD


class CrushDispensing(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(products, "_lookup", origin.lookup))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", lambda: None))
        self.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        self.enterContext(patch.object(session, "STORE", session.Store()))
        self.db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        self.pharmacist = first_staff(self.db)["staff_id"]
        self.clerk = staff(self.db, self.pharmacist)["staff_id"]
        self.pid = patient(self.db, self.pharmacist, birth_date="1955-01-01")["patient_id"]
        with transaction(self.db):
            homecare_settings.update_tx(self.db, REGISTRY, self.pharmacist, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0},
            ], reason="合成試験", admin=True, resident=True)

    def tearDown(self):
        session.STORE.discard_staff(self.clerk)
        if timer := session.STORE._timer:
            timer.cancel()
            timer.join()

    def write(self, op, **body):
        return pharmacy_api.write(self.db, op, body, actor=self.clerk, staff_id=self.clerk, registry=REGISTRY)

    def register(self, mark, *, transfer=False, days=14, usage=origin.USAGE, count=2):
        rows = [*HEAD, *(["81,1,2,合成備考"] if mark == 81 else []),
                f"101,1,1,,{days}", f"111,1,1,,{usage},{count}", *(["181,1,1,4,粉砕,,"] if mark == 181 else []),
                "201,1,1,1,2,690000011,合成先発錠５ｍｇ,2,1,錠", *(["281,1,1,1,2,粉砕,"] if mark == 281 else [])]
        draft, = self.write("prescription.scan", patient_id=self.pid, symbols=[(encode(rows, eof=True), None)])["drafts"]
        record = draft["record"]
        self.assertTrue(any(c.get("reason") == "processing_unconfirmed" for c in draft["checks"]))
        values = {k: record[k] for k in prescriptions.FIELDS if k in record}
        values["patient_id"] = self.pid
        if transfer:
            draft_item, = record["instruction_drafts"]
            values["instructions"] = [{**draft_item, "targets": [{"scope": "group", "number": 1}]}]
        body = {"values": values, "read": {"id": draft["read_id"], "row_ids": [1]}}
        preview = self.write("prescription.preview", **body)
        saved = self.write("prescription.create", **body, expected_digest=preview["digest"],
                           request_key=f"{int(time.time() * 1000)}-synthetickey0001")["record"]
        self.assertEqual(saved["paper_origin"]["lines"][0]["amount"], "2")
        self.assertEqual(saved["prep_groups"][0]["positions"], [1])
        self.assertEqual(saved["prep_groups"][0]["kind"], "crush")
        order, = pharmacy_api.read(self.db, "dispensing.board", {})["items"]
        self.assertEqual(order["step"], "packaging")
        self.assertFalse(order["ready"])
        self.assertEqual(len(order["blocked_reasons"]), 1)
        self.assertEqual(order["blocked_reasons"][0]["reason"], "processing_unconfirmed")
        for action in ("start", "done", "not_applicable"):
            with self.assertRaisesRegex(Conflict, "unconfirmed_instruction"):
                self.write("dispensing.step", id=order["order_id"], expected_version=order["version"],
                           step=order["step"], action=action, reason="合成理由")
        detail = pharmacy_api.read(self.db, "dispensing.order", {"id": order["order_id"]})["record"]
        self.assertEqual(detail["blocked_reasons"], order["blocked_reasons"])
        self.assertEqual([e["step"] for e in detail["events"]], ["input"])
        return saved

    def test_legacy_note_group_only(self):
        saved = self.register(81)
        self.assertEqual(saved["paper_origin"]["note_prep"], [{"seq": 1, "kind": "crush"}])
        self.assertFalse(saved.get("instructions"))

    def test_legacy_rp_group_only(self):
        self.assertFalse(self.register(181).get("instructions"))

    def test_legacy_drug_group_only(self):
        self.assertFalse(self.register(281).get("instructions"))

    def test_clerk_transfer_does_not_confirm_or_duplicate_the_warning(self):
        saved = self.register(281, transfer=True)
        item, = saved["instructions"]
        self.assertEqual(item["value"]["confirmation"], {"status": "unconfirmed"})
        item["value"]["confirmation"] = {"status": "confirmed", "confirmed_by": self.pharmacist,
                                         "evidence_version": "合成版", "evidence_date": "2026-12-28"}
        body = {"id": saved["prescription_id"], "expected_version": 1, "values": {"instructions": [item]}}
        preview = self.write("prescription.preview", **body)
        body["expected_digest"] = preview["digest"]
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.update", **body)
        pharmacy_api.write(self.db, "prescription.update", body, actor=self.pharmacist, registry=REGISTRY)
        order, = pharmacy_api.read(self.db, "dispensing.board", {})["items"]
        self.assertEqual(order["blocked_reasons"], [])
        self.assertEqual(order["step"], "packaging")
        advanced = self.write("dispensing.step", id=order["order_id"], expected_version=order["version"],
                              step=order["step"], action="done")["record"]
        self.assertEqual(advanced["step"], "audit")

    def test_explicit_whole_course_allows_the_confirmed_group_to_proceed(self):
        saved = self.register(281, transfer=True, days=7, usage="１日１回朝食後　服用", count=1)
        item, = saved["instructions"]
        item.update(starts_on="2026-12-17", ends_on="2026-12-23", timings=["morning"])
        item["value"].update(
            confirmation={"status": "confirmed", "confirmed_by": self.pharmacist,
                          "evidence_version": "合成版", "evidence_date": "2026-12-28"},
            quantity={"amount": "2", "unit": "錠", "basis": "product", "meaning": "day"})
        not_applicable_schedule = {
            "kind": "schedule", "status": "not_applicable", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": 1}],
        }
        body = {"id": saved["prescription_id"], "expected_version": 1,
                "values": {"instructions": [item, not_applicable_schedule]}}
        body["expected_digest"] = self.write("prescription.preview", **body)["digest"]
        pharmacy_api.write(self.db, "prescription.update", body, actor=self.pharmacist, registry=REGISTRY)
        order, = pharmacy_api.read(self.db, "dispensing.board", {})["items"]
        self.assertEqual(order["blocked_reasons"], [])
        detail = pharmacy_api.read(self.db, "dispensing.order", {"id": order["order_id"]})["record"]
        self.assertEqual(detail["blocked_reasons"], [])
        advanced = self.write("dispensing.step", id=order["order_id"], expected_version=order["version"],
                              step="packaging", action="done")["record"]
        self.assertEqual(advanced["step"], "audit")

    def test_reversed_period_and_unmatched_split_still_block(self):
        rx = self.register(281, transfer=True, days=7, usage="１日１回朝食後　服用", count=1)
        item, = rx["instructions"]
        item["value"]["confirmation"] = {"status": "confirmed"}
        # Reversed period: started_on omitted, ended_on earlier than issued_on (2026-12-17).
        reversed_line = {**rx["lines"][0], "started_on": None, "ended_on": "2026-12-16"}
        reversed_item = {**item, "ends_on": "2026-12-16"}
        self.assertEqual(
            dispensing._uncovered_crush_lines({**rx, "lines": [reversed_line], "instructions": [reversed_item]}),
            [1],
        )
        # Unmatched split: per_day omitted, two portions, only one timing on the line.
        split_line = {
            **rx["lines"][0],
            "per_day": None,
            "timings": ["morning"],
            "dosage": {**rx["lines"][0]["dosage"], "portions": ["0.5", "1.5"]},
        }
        morning_only = {**item, "timings": ["morning"]}
        self.assertEqual(
            dispensing._uncovered_crush_lines({**rx, "lines": [split_line], "instructions": [morning_only]}),
            [1],
        )
        # Single-dose mismatch without per_day: daily 2 tablets, single 1 tablet, only one timing.
        single_line = {
            **rx["lines"][0],
            "per_day": None,
            "timings": ["morning"],
            "dosage": {**rx["lines"][0]["dosage"], "amount": "2", "single": "1", "portions": []},
        }
        self.assertEqual(
            dispensing._uncovered_crush_lines({**rx, "lines": [single_line], "instructions": [morning_only]}),
            [1],
        )
        # Dummy-code oral lines without an explicit per_day must never treat a single timing
        # as the whole day even when supplements or usage text imply multiple daily doses.
        base_dummy = {
            **rx["lines"][0],
            "per_day": None,
            "timings": ["morning"],
            "dosage": {**rx["lines"][0]["dosage"], "amount": "2", "single": "", "portions": []},
        }
        dummy_dir = {**(rx["lines"][0].get("direction") or {}), "form": "1", "code": "0X0XXXXXXXXX0000"}
        for label, extra in (
            ("supplement_count", {"direction": {**dummy_dir, "supplements": [{"kind": "5", "text": "1日2回"}]}}),
            ("supplement_single", {"direction": {**dummy_dir, "supplements": [{"kind": "7", "text": "1錠"}]}}),
            ("usage_name", {"direction": {**dummy_dir, "supplements": []}, "usage": "1日2回朝夕食後"}),
        ):
            with self.subTest(dummy=label):
                case_line = {**base_dummy, **extra}
                self.assertEqual(
                    dispensing._uncovered_crush_lines({**rx, "lines": [case_line], "instructions": [morning_only]}),
                    [1],
                )
        # Active schedule still blocks whole-quantity auto-coverage, while status="none" does not.
        none_schedule = {"kind": "schedule", "status": "none",
                         "targets": [{"scope": "line", "number": 1}]}
        active_schedule = {"kind": "schedule", "status": "confirmed",
                           "targets": [{"scope": "line", "number": 1}], "value": {"pattern": "alternate_day"}}
        full_qty = {**item, "value": {**item["value"],
                                      "quantity": {"amount": "2", "unit": "錠", "basis": "product", "meaning": "day"}}}
        self.assertEqual(dispensing._uncovered_crush_lines({**rx, "instructions": [full_qty, none_schedule]}), [])
        self.assertEqual(dispensing._uncovered_crush_lines({**rx, "instructions": [full_qty, active_schedule]}), [1])

    def test_incomplete_dates_times_and_amounts_still_block_the_whole_group(self):
        rx = self.register(281, transfer=True)
        item, = rx["instructions"]
        item["value"]["confirmation"] = {"status": "confirmed"}
        item.update(starts_on="2026-12-17", ends_on="2026-12-30", timings=["morning", "evening"])
        self.assertEqual(dispensing._instruction_blockers(rx), [])
        for field, partial in (("starts_on", "2026-12-18"), ("ends_on", "2026-12-29"), ("timings", ["evening"])):
            with self.subTest(field=field):
                other = {**item, field: partial}
                self.assertEqual(dispensing._uncovered_crush_lines({**rx, "instructions": [other]}), [1])
        item["value"]["quantity"] = {"meaning": "single", "amount": "1", "basis": "product", "unit": "錠"}
        self.assertEqual(dispensing._uncovered_crush_lines(rx), [1])
        dosage = rx["lines"][0]["dosage"]
        dosage["portions"] = ["0.5", "1.5"]
        self.assertEqual(dispensing._uncovered_crush_lines(rx), [1])
        dosage["portions"] = []
        dosage["single"] = "1"
        for meaning, amount in (("total", "28"), ("single", "1"), ("day", "2")):
            full = {"meaning": meaning, "amount": amount, "basis": "product", "unit": "錠"}
            item["value"]["quantity"] = full
            self.assertEqual(dispensing._uncovered_crush_lines(rx), [])
            for field, wrong in (("basis", "potency"), ("unit", "mg"), ("amount", "1/2")):
                item["value"]["quantity"] = {**full, field: wrong}
                self.assertEqual(dispensing._uncovered_crush_lines(rx), [1])

    def test_only_the_matching_method_members_and_time_are_covered(self):
        rx = {"lines": [{"rp_no": 1}, {"rp_no": 2}], "prep_groups": [
            {"kind": "crush", "group_no": 1, "positions": [1, 2], "timings": ["evening"]}]}
        item = {"kind": "processing", "status": "confirmed", "targets": [{"scope": "rp", "number": 1}],
                "value": {"method": "divide", "confirmation": {"status": "confirmed"}}}
        rx["instructions"] = [item]

        def missing():
            return [t["number"] for b in dispensing._instruction_blockers(rx) for t in b["targets"]]

        self.assertEqual(missing(), [1, 2])
        item["value"]["method"] = "crush"
        item["timings"] = ["morning"]
        self.assertEqual(missing(), [1, 2])
        item["timings"] = ["evening"]
        self.assertEqual(missing(), [2])
        item["targets"] = [{"scope": "group", "number": 1}]
        self.assertEqual(missing(), [])
        item["starts_on"] = "2026-12-29"
        self.assertEqual(missing(), [1, 2])
        del item["starts_on"]
        item["targets"] = [{"scope": "line", "number": 1}]
        item["value"]["quantity"] = {"amount": "1/2", "unit": "錠", "basis": "product", "meaning": "single"}
        self.assertEqual(missing(), [1, 2])
        rx["prep_groups"][0]["kind"] = "one_pack"
        rx["instructions"] = []
        self.assertEqual(missing(), [])
