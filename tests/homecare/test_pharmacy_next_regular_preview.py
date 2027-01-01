"""次回定期の参考表示と登録後の前回Doの照合。合成処方と一時DBだけを使う。"""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_change_impact as impact
import pharmacy_next_regular_preview as projection
import pharmacy_onetime_store as store
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _item, _ref, _world
from test_pharmacy_onetime_store import EVENING_APART, FIRST, ONE_PACK, SECOND, THIRD, _lines


class NextRegularPreview(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.first = self.w.create(FIRST, _lines(FIRST), prep_groups=ONE_PACK)
        self.ctx = SimpleNamespace(allowed=None)

    def copy(self, source, day, groups):
        values = self.w.values(day, _lines(day), copied_from=source["prescription_id"], prep_groups=groups)
        return dict(values=values, expected_source_version=source["version"],
                    expected_previous_key=f"source:{source['source_id']}")

    def project(self, body, draft, shown=None):
        shown = shown or {}
        inputs = deepcopy((body, draft, shown))
        count = self.db.total_changes
        result = projection.preview(self.db, body, draft, shown, self.ctx)
        self.assertEqual(self.db.total_changes, count)
        self.assertEqual(inputs, (body, draft, shown))
        return result

    def opened(self, result):
        self.assertTrue(result["expanded"], result)
        self.assertEqual(result["zero_dispense_status"], "ok")
        self.assertEqual(len(result["current"]), len(result["details"]))
        for row, detail in zip(result["current"], result["details"], strict=True):
            for key in ("position", "drug_name", "timing", "source_ref"):
                self.assertEqual(row[key], detail[key])
        return [row["text"] for row in result["current"] if row["timing"] == "evening"]

    def test_stock_disclosure_separates_plans_use_and_shortages(self):
        allocation = dict(status="reserved", used_quantity=0)
        line = dict(allocation=allocation, course_decision=dict(status="selected", action="residual_first",
                                                               course=dict(days=28), supply=dict(days=21)))
        self.assertEqual(projection._stock(line, True), dict(scope="current", status="reserved", days=7))
        allocation.update(used_quantity=2)
        self.assertEqual(projection._stock(line, True), dict(scope="current", status="partial"))
        allocation.update(status="used", used_quantity=7)
        self.assertEqual(projection._stock(line, False), dict(scope="previous", status="used", days=7))
        allocation.update(reason="residual_reserved", status="review")
        self.assertIsNone(projection._stock(line, True))
        self.assertIsNone(projection._stock(dict(active_days=7), False))

    def test_opt_in_does_not_change_save_or_digest(self):
        body = self.copy(self.first, SECOND, EVENING_APART)
        before = self.db.total_changes
        regular = self.w.write("prescription.preview", body)
        opened = self.w.write("prescription.preview", dict(body, next_regular_outlook=True))
        self.assertIn("今回の夕は別包。次回は同じ構成なら別包が候補", self.opened(opened.pop("next_regular_outlook")))
        self.assertEqual(regular, opened)
        self.assertEqual(self.db.total_changes, before)

    def test_preview_and_registered_do(self):
        body = self.copy(self.first, SECOND, EVENING_APART)
        draft = prescriptions.draft(self.db, **body)
        ordinary = self.project(body, draft)
        self.assertIn("今回の夕は別包。次回は同じ構成なら別包が候補", self.opened(ordinary))
        body["onetime"] = {"group_nos": [2, 3]}
        result = self.project(body, draft)
        self.assertIn("今回の夕は別包。次回は同じ構成なら一包化が候補", self.opened(result))
        second = self.w.write("prescription.create", self.w.request(**body))["record"]
        actual = store.carry_proposal(self.db, prescriptions.draft(self.db, **self.copy(second, THIRD, ONE_PACK)))
        self.assertEqual(actual["onetime_carry"]["action"], "restore")
        self.assertEqual(actual["onetime_carry"]["one_pack"], [True, True])

    def test_late_non_delivery_changes_only_its_period_evidence_and_never_copies_the_reduction(self):
        from test_pharmacy_zero_dispense_adjustments import _world as zero_world

        second = self.copy(self.first, SECOND, EVENING_APART)
        second["onetime"] = {"group_nos": [2, 3]}
        saved = self.w.write("prescription.create", self.w.request(**second))["record"]
        body = self.copy(saved, THIRD, ONE_PACK)
        draft = prescriptions.draft(self.db, **body)
        # 印のある処方を写すときは、保存と同じく引継ぎ元の印を読んだことを示す。
        body["onetime"] = {"source_binding": saved["onetime"]["binding"]}
        self.ctx.staff_id = self.w.actor

        def details():
            result = self.project(body, draft)
            self.opened(result)
            return {row["position"]: row for row in result["details"] if row["timing"] == "evening"}

        before = details()
        self.assertNotIn("explicit_non_delivery", before[1]["reasons"])
        with zero_world(self.db) as zero:
            record = zero.save_zero(saved, self.first, outcome="not_dispensed")["record"]
            changed = details()
            self.assertIn("explicit_non_delivery", changed[1]["reasons"])
            self.assertEqual(changed[1]["period_status"], "insufficient")
            self.assertEqual(changed[2], before[2])
            actual = store.carry_proposal(self.db, draft)["onetime_carry"]
            self.assertEqual((actual["action"], actual["one_pack"]), ("restore", [True, True]))
            self.assertEqual([row["days"] for row in draft["lines"]], [28, 28])
            zero.write("zero-dispense.cancel", dict(id=record["adjustment_id"], expected_version=record["version"],
                                                     reason="合成取消", request_key=zero.key()))
            self.assertEqual(details(), before)

    def test_saved_confirmation_echo_and_clear(self):
        body = self.copy(self.first, SECOND, EVENING_APART)
        body.update(onetime={"group_nos": [2, 3]}, confirm_periods=True)
        second = self.w.write("prescription.create", self.w.request(**body))["record"]
        self.assertGreater(second["version"], second["onetime"]["version"])
        values = {"note": "合成の訂正"}
        draft = prescriptions.draft(self.db, values, prescription_id=second["prescription_id"],
                                    expected_version=second["version"])
        request = dict(values=values, onetime={"echo": second["onetime"]})
        kept = self.project(request, draft)
        self.assertIn("今回の夕は別包。次回は同じ構成なら一包化が候補", self.opened(kept))
        self.assertTrue(all(row["period_confirmed"] for row in kept["details"]))
        request["onetime"]["clear"] = True
        self.assertIn("今回の夕は別包。次回は同じ構成なら別包が候補", self.opened(self.project(request, draft)))
        request["onetime"]["echo"] = None
        self.assertEqual(self.project(request, draft)["status"], "failed")
        self.assertEqual(self.project(request, {**draft, "current_version": 1})["status"], "expired")

    def test_edit_keeps_the_saved_mark_scope_and_observes_recovery(self):
        body = self.copy(self.first, SECOND, EVENING_APART)
        second = self.w.write("prescription.create", self.w.request(**body, onetime={"group_nos": [2, 3]}))["record"]
        request = dict(values={"note": "合成の訂正"}, id=second["prescription_id"], expected_version=second["version"],
                       next_regular_outlook=True, onetime={"group_nos": [1]})
        before = self.db.total_changes
        shown = self.w.write("prescription.preview", request)["next_regular_outlook"]
        self.assertEqual((shown["status"], shown["current"]), ("failed", []))
        with patch.object(store, "RECOVERY", True):
            request["onetime"] = {"echo": second["onetime"]}
            shown = self.w.write("prescription.preview", request)["next_regular_outlook"]
            self.assertEqual((shown["status"], shown["current"]), ("disabled", []))
        self.assertEqual(self.db.total_changes, before)

    def test_unconfirmed_and_missing_normal(self):
        body = self.copy(self.first, SECOND, EVENING_APART)
        del body["expected_previous_key"]
        draft = prescriptions.draft(self.db, **body)
        body.update(onetime={"group_nos": [2, 3]}, confirm_periods=True)
        shown = {"period_review": {"periods": [{"origin": "auto"} for _ in draft["lines"]]}}
        result = self.project(body, draft, shown)
        self.assertIn("今回の夕は別包。次回は要確認", self.opened(result))
        for detail in result["details"]:
            self.assertFalse(detail["period_confirmed"])
            self.assertEqual(detail["period_status"], "unconfirmed")
            self.assertIn("consecutive_or_missing_normal", detail["reasons"])

    def test_later_change_blocks_restore_without_ending_the_whole_course(self):
        body = self.copy(self.first, SECOND, EVENING_APART)
        body["onetime"] = {"group_nos": [2, 3]}
        second = self.w.write("prescription.create", self.w.request(**body))["record"]
        day = "2026-11-10"
        change = _item("unknown", start=day, role="unknown", previous=_ref(second, 2),
                       confirmation="pending", pending_reason="relation")
        self.w.create(day, _lines(day, names="C"), kind="temporary", institution="合成別院", changes=[change])
        draft = prescriptions.draft(self.db, {}, prescription_id=second["prescription_id"])
        result = self.project({"onetime": {"echo": second["onetime"]}}, draft)
        self.assertEqual(self.opened(result), ["今回の夕は別包。次回は要確認"] * 2)
        self.assertTrue(all("onetime_expired" in row["reasons"] for row in result["details"]))

    def test_later_stop_without_marker_on_edit_and_copy(self):
        second = self.w.write("prescription.create", self.w.request(**self.copy(self.first, SECOND, ONE_PACK)))["record"]
        day = "2026-11-10"
        self.w.create(day, _lines(day, names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start=day, previous=_ref(second, 2))])
        copied = self.copy(second, THIRD, ONE_PACK)
        for body, draft in (({}, prescriptions.draft(self.db, {}, prescription_id=second["prescription_id"])),
                            (copied, prescriptions.draft(self.db, **copied))):
            result = self.project(body, draft)
            self.assertTrue(self.opened(result))
            self.assertTrue(all("次回は要確認" in r["text"] for r in result["current"] if r["position"] == 2))
            self.assertTrue(any("medication_change_recheck" in r["reasons"] and r["position"] == 2
                                for r in result["details"]))

    def test_unmarked_unique_line_outside_a_later_change_matches_registered_do(self):
        day = "2026-11-10"
        for relation in ("stop", "hold", "switch"):
            with self.subTest(relation=relation):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                first = self.w.create(FIRST, _lines(FIRST), prep_groups=ONE_PACK)
                change = _item(relation, start=day, previous=_ref(first, 2),
                               **({"role": "new"} if relation == "switch" else {}))
                self.w.create(day, _lines(day, names="C"), kind="temporary", institution="合成別院", changes=[change])
                copied = self.copy(first, SECOND, [])
                copied["values"]["lines"] = _lines(SECOND, names="A")
                result = self.project(copied, prescriptions.draft(self.db, **copied))
                self.assertTrue(result["details"])
                self.assertTrue(all("medication_change_recheck" not in row["reasons"] for row in result["details"]))
                second = self.w.write("prescription.create", self.w.request(**copied))["record"]
                third = self.copy(second, THIRD, [])
                third["values"]["lines"] = _lines(THIRD, names="A")
                actual = store.carry_proposal(self.db, prescriptions.draft(self.db, **third))
                self.assertEqual(actual["onetime_carry"]["action"], "carry")

    def test_manually_readded_stopped_line_stays_held(self):
        day = SECOND
        self.w.create(day, _lines(day, names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start=day, previous=_ref(self.first, 2))])
        source, = self.w.regular(day)
        self.assertEqual(source["positions"], [1])
        values = self.w.values(day, _lines(day), copied_from=self.first["prescription_id"], prep_groups=[])
        values["regular_copy"] = {"on": day, "through": day, "revision": source["revision"], "positions": [1, None]}
        body = {"values": values, "expected_source_version": source["version"],
                "expected_previous_key": source["source_key"]}
        result = self.project(body, prescriptions.draft(self.db, **body))
        reasons = {row["position"]: row["reasons"] for row in result["details"]}
        self.assertNotIn("medication_change_recheck", reasons[1])
        self.assertIn("medication_change_recheck", reasons[2])

    def test_unmarked_line_stays_held_when_product_dose_or_strength_is_ambiguous(self):
        day = "2026-11-10"
        cases = ("same_product", "same_name_different_system", "dose_changed", "strength_changed",
                 "out_of_range", "unknown_status", "invalid_version", "same_name_folded", "same_name_lowercase")
        for case in cases:
            with self.subTest(case=case):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                first_lines = _lines(FIRST)
                if case == "same_product":
                    first_lines[1].update(drug_name=first_lines[0]["drug_name"], drug_code=first_lines[0]["drug_code"])
                elif case == "same_name_different_system":
                    first_lines[1].update(drug_name=first_lines[0]["drug_name"], code_system="yj",
                                          drug_code="1234567A1234")
                elif case in ("same_name_folded", "same_name_lowercase"):
                    name = "合成薬　Ａ" if case == "same_name_folded" else "合成薬a"
                    first_lines[1].update(drug_name=name, code_system="yj", drug_code="1234567A1234")
                first = self.w.create(FIRST, first_lines, prep_groups=ONE_PACK)
                change = self.w.create(day, _lines(day, names="C"), kind="temporary", institution="合成別院",
                                       changes=[_item("stop", start=day, previous=_ref(first, 2))])
                if case in ("out_of_range", "unknown_status", "invalid_version"):
                    items = json.loads(self.db.execute(
                        "SELECT medication_changes FROM pharmacy_prescriptions WHERE prescription_id=?",
                        (change["prescription_id"],)).fetchone()[0])
                    if case == "out_of_range":
                        items[0]["previous"]["position"] = 3
                    elif case == "unknown_status":
                        items[0].pop("confirmation")
                    else:
                        items[0]["previous"]["version"] = True
                    self.db.execute("UPDATE pharmacy_prescriptions SET medication_changes=? WHERE prescription_id=?",
                                    (json.dumps(items), change["prescription_id"]))
                copied = self.copy(first, SECOND, [])
                copied_lines = _lines(SECOND, names="A")
                if case == "dose_changed":
                    copied_lines[0]["dosage"] = dict(copied_lines[0]["dosage"], amount="2")
                elif case == "strength_changed":
                    copied_lines[0]["dosage"] = dict(copied_lines[0]["dosage"], potency="2")
                copied["values"]["lines"] = copied_lines
                result = self.project(copied, prescriptions.draft(self.db, **copied))
                self.assertTrue(result["details"])
                self.assertTrue(all("medication_change_recheck" in row["reasons"] for row in result["details"]))

    def test_unmarked_line_stays_held_for_replace_or_uncertain_change(self):
        day = "2026-11-10"
        for case in ("replace", "pending"):
            with self.subTest(case=case):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                first = self.w.create(FIRST, _lines(FIRST), prep_groups=ONE_PACK)
                if case == "replace":
                    change = _item("replace", start=day, ends_on="2026-11-16", role="new", position=1,
                                   previous=_ref(first, 2))
                else:
                    change = _item("unknown", start=day, role="unknown", position=1, previous=_ref(first, 2),
                                   confirmation="pending", pending_reason="relation")
                self.w.create(day, _lines(day, names="C"), kind="temporary", institution="合成別院", changes=[change])
                copied = self.copy(first, SECOND, [])
                copied["values"]["lines"] = _lines(SECOND, names="A")
                result = self.project(copied, prescriptions.draft(self.db, **copied))
                self.assertTrue(result["details"])
                self.assertTrue(all("medication_change_recheck" in row["reasons"] for row in result["details"]))

    def test_two_archived_editions_use_one_history_read(self):
        first = self.first
        for number in (1, 2):
            day = f"2026-11-0{number}"
            self.w.create(day, _lines(day, names="C"), kind="temporary", institution=f"合成別院{number}",
                          changes=[_item("stop", start=day, previous=_ref(first, number))])
            first = self.w.update(first, note=f"合成の訂正{number}")
        before = self.db.total_changes
        with patch.object(impact, "audit_batch", wraps=impact.audit_batch) as reads:
            blocked, protected, invalid = store._previous_impact(self.db, first, (), True)
        self.assertEqual((blocked, protected, invalid), ({1, 2}, set(), False))
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(self.db.total_changes, before)

    def test_missing_prior_edition_holds_every_line(self):
        day = "2026-11-10"
        self.w.create(day, _lines(day, names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start=day, previous=_ref(self.first, 2))])
        updated = self.w.update(self.first, note="合成の訂正")
        copied = self.copy(updated, SECOND, [])
        draft = prescriptions.draft(self.db, **copied)
        with patch.object(impact, "archived_prescriptions", return_value={}):
            result = self.project(copied, draft)
        self.assertTrue(result["details"])
        self.assertTrue(all("medication_change_recheck" in row["reasons"] for row in result["details"]))

    def test_wrong_patient_stale_source_and_failed_read(self):
        body = self.copy(self.first, SECOND, ONE_PACK)
        draft = prescriptions.draft(self.db, **body)
        with patch.object(store, "_read", return_value={**self.first, "patient_id": self.w.pid + 1}):
            self.assertEqual(self.project(body, draft)["status"], "denied")
        with patch.object(store, "_read", return_value={**self.first, "version": self.first["version"] + 1}):
            self.assertEqual(self.project(body, draft)["status"], "expired")
        with patch.object(store, "_read", side_effect=sqlite3.OperationalError):
            result = self.project(body, draft)
        self.assertEqual((result["status"], result["current"], result["details"]), ("failed", [], None))
