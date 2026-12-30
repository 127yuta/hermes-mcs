"""合成の I02/I03/I05 を薬局 API で登録し、時点・今回限り・仕上がり量の範囲を広げないことを確認する。

時点別の包装と加工の併存は test_pharmacy_instructions、粉砕の未確認停止の対象照合は test_pharmacy_crush_dispensing、
今回限りの印の保存と前回Doの復元判定は test_pharmacy_onetime_store、包装案の判定は test_pharmacy_next_regular_outlook、
原料量・原薬量・賦形剤の分離と仕上がり量の矛盾拒否は test_pharmacy_instructions_complex が扱う。
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import homecare_testkit as kit
import pharmacy_api
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
import rx_timeline_cases as catalog
from test_pharmacy_medication_changes import _world


def _instruction(kind, targets, value, **extra):
    return {"kind": kind, "targets": targets, "origin": {"kind": "manual"}, "status": "confirmed",
            "value": value, **extra}


def _line_target(number):
    return [{"scope": "line", "number": number}]


def _z(rp_no, **fields):
    return line("合成薬Z", rp_no, drug_code="690000009", days=28, **fields)


def _group(number, kind, timings, *positions):
    return {"group_no": number, "kind": kind, "timings": list(timings), "positions": list(positions),
            "label": "", "note": ""}


class TestPreparationTimelineI(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = kit.connect(Path(folder) / "preparation.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def create(self, day, drugs, **extra):
        return self.w.write("prescription.create", self.w.request(self.w.values(day, drugs, **extra)))["record"]

    def update(self, record, **fields):
        return self.w.write("prescription.update", self.w.request(fields, editing=record))["record"]

    def read(self, route, **params):
        return pharmacy_api.read(self.db, route, params, registry=kit.REGISTRY, allowed=None)

    def order(self, record):
        """登録で自動作成された指図を読む。"""
        order, = [order for order in self.read("dispensing.board")["items"]
                  if order["prescription_id"] == record["prescription_id"]]
        return order

    def saved(self, record):
        return prescriptions.prescription(self.db, record["prescription_id"])

    def instruction_changes(self, record):
        timeline = self.read("drug-timeline", patient=self.w.pid, **{"from": "2027-01-01", "to": "2027-03-31"})
        course, = [course for course in timeline["timeline"]["prescriptions"]
                   if course["prescription_id"] == record["prescription_id"]]
        return {entry["kind"]: entry for entry in course.get("instruction_changes", ())}

    def test_i02_morning_crush_never_reaches_the_evening_line(self):
        scenario = catalog.replay("I02")
        crush_time, apart_time = (event["detail"]["timing"] for event in scenario["events"])
        morning, evening = scenario["lines"]["A"], scenario["lines"]["E"]
        self.assertEqual(morning["source_line"][2], evening["product"])
        rows = [line("合成錠A", 1, days=evening["days"], timings=[crush_time]),
                line("合成錠A", evening["rp"], days=evening["days"], timings=[apart_time]),
                _z(3, timings=["morning"])]
        crush = _instruction("processing", _line_target(1),
                             {"method": "crush", "confirmation": {"status": "unconfirmed"}}, timings=[crush_time])
        apart = _instruction("packing", _line_target(2), {"method": "separate", "reason": "timing"},
                             timings=[apart_time])
        record = self.create(scenario["entry"]["issued_on"], rows, instructions=[crush, apart])
        self.assertEqual(record["instructions"], [crush, apart])
        self.assertEqual([row["timings"] for row in record["lines"]], [[crush_time], [apart_time], ["morning"]])

        order = self.order(record)
        self.assertEqual(order["blocked_reasons"], [
            {"kind": "processing", "reason": "processing_unconfirmed", "targets": _line_target(1)}])
        self.assertEqual(self.saved(record)["lines"], record["lines"])

        confirmed = deepcopy(crush)
        confirmed["value"]["confirmation"] = {"status": "confirmed", "evidence_version": "合成原本I02",
                                              "evidence_date": "2027-01-04", "confirmed_by": self.w.actor}
        updated = self.update(record, instructions=[confirmed, apart])
        self.assertEqual(updated["instructions"], [confirmed, apart])
        self.assertEqual(updated["lines"], record["lines"])
        current = self.read("dispensing.order", id=order["order_id"])["record"]
        self.assertEqual(current["blocked_reasons"], [])

    def test_i03_once_exclusion_restores_only_on_the_next_do(self):
        scenario = catalog.replay("I03")
        drug = scenario["lines"]["A"]
        once, = (event["detail"] for event in scenario["events"])
        self.assertEqual((once["pack"], once["valid_for"]), ("excluded", "once"))

        def rows(day, exclusion=""):
            usage = {"usage": "１日１回朝食後　服用", "code": "1011000400000000"}
            return [line("合成薬A", 1, days=drug["days"], timings=drug["timings"], started_on=day,
                         pack_exclusion=exclusion, one_pack=None, **usage),
                    _z(2, timings=["morning"], started_on=day, pack_exclusion="", one_pack=None, **usage)]

        normal = [_group(1, "one_pack", ["morning"], 1), _group(2, "separate", ["morning"], 2)]
        apart = [_group(1, "separate", ["morning"], 2)]

        def draft(source, day, lines, groups, **params):
            values = self.w.values(day, lines, copied_from=source["prescription_id"], prep_groups=groups)
            return values, {"expected_source_version": source["version"],
                            "expected_previous_key": f"source:{source['source_id']}", **params}

        def register(values, params):
            return self.w.write("prescription.create", self.w.request(values, **params))["record"]

        def defaults():
            return self.read("prep-defaults", patient_id=self.w.pid)["items"]

        first = self.saved(self.create("2026-11-09", rows("2026-11-09"), prep_groups=normal))
        self.assertEqual(defaults(), [])
        values, params = draft(first, "2026-12-07", rows("2026-12-07", "preference"), apart,
                               onetime={"exclusion_positions": [1]})
        outlook = self.w.write("prescription.preview",
                               {"values": values, **params, "next_regular_outlook": True})
        shown = outlook["next_regular_outlook"]
        # Only the next-time half is asserted. The wording for this time's row exclusion is not endorsed here.
        self.assertEqual([(row["position"], row["text"].split("。")[1]) for row in shown["current"]],
                         [(1, "次回は同じ構成なら一包化が候補"), (2, "次回は同じ構成なら別包が候補")])
        self.assertEqual([("onetime_restore_if_same_composition" in row["reasons"]) for row in shown["details"]],
                         [True, False])
        # The next-time plan does not rewrite this time's draft and registers nothing.
        self.assertEqual([row["pack_exclusion"] for row in outlook["lines"]], ["preference", ""])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], 1)

        second = register(values, params)
        self.assertEqual([row["pack_exclusion"] for row in second["lines"]], ["preference", ""])
        self.assertEqual([entry["position"] for entry in second["onetime"]["exclusions"]], [1])
        second = self.saved(second)

        # A previous Do copies the excluded row and the separate groups before the screen applies the carry answer.
        values, params = draft(second, scenario["entry"]["issued_on"],
                               rows(scenario["entry"]["issued_on"], "preference"), apart)
        carry = self.w.write("prescription.preview", {"values": values, **params})["onetime_carry"]
        self.assertEqual((carry["action"], carry["clear_exclusion_positions"]), ("restore", [1]))
        values["prep_groups"] = carry["prep_groups"]
        for position in carry["clear_exclusion_positions"]:
            values["lines"][position - 1]["pack_exclusion"] = ""
        third = register(values, {**params, "onetime": {"source_binding": second["onetime"]["binding"]}})
        self.assertEqual([row["pack_exclusion"] for row in third["lines"]], ["", ""])
        self.assertEqual({(group["kind"], tuple(group["positions"])) for group in third["prep_groups"]},
                         {("one_pack", (1,)), ("separate", (2,))})
        self.assertIsNone(third.get("onetime"))
        self.assertEqual([row["days"] for row in third["lines"]], [drug["days"], 28])
        self.assertEqual(defaults(), [])
        self.assertEqual(self.saved(first), first)
        self.assertEqual(self.saved(second), second)

    def test_i05_component_sum_is_not_filled_in_as_the_finished_amount(self):
        scenario = catalog.replay("I05")
        a, b = scenario["lines"]["A"], scenario["lines"]["B"]
        amounts = [a["source_line"][3], b["source_line"][3]]
        days = a["source_line"][4]
        ratio = scenario["events"][0]["detail"]["ratio"]
        self.assertIsNone(scenario["entry"]["product_total"])
        rows = [line("合成散剤甲", 1, amount=amounts[0], unit="g", days=days, mix_no=1),
                line("合成散剤乙", 1, amount=amounts[1], unit="g", days=days, mix_no=1, drug_code="690000002"),
                _z(2)]
        mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": ratio, "note": ""}]
        unfinished = _instruction("powder_liquid_mix", [{"scope": "mix", "number": 1}], {
            "dosage_form": "powder", "method": "compound", "components": [
                {"line_no": number, "product_quantity": {
                    "amount": amount, "unit": "g", "basis": "product", "meaning": "day"}}
                for number, amount in enumerate(amounts, 1)]})
        finished = deepcopy(unfinished)
        # An explicitly recorded value, equal to the component sum, is the contrast for the missing one.
        finished["value"]["finish_quantity"] = {"amount": "0.9", "unit": "g", "basis": "product", "meaning": "day"}

        self.create("2027-01-04", rows, mixes=mixes, instructions=[finished])
        record = self.create("2027-01-11", rows, mixes=mixes, instructions=[finished])
        self.assertNotIn("powder_liquid_mix", self.instruction_changes(record))

        corrected = self.update(record, instructions=[unfinished])
        self.assertEqual(corrected["instructions"], [unfinished])
        self.assertEqual(self.saved(corrected)["instructions"], [unfinished])
        self.assertEqual(corrected["lines"], record["lines"])
        self.assertEqual(corrected["mixes"], record["mixes"])
        change = self.instruction_changes(corrected)["powder_liquid_mix"]
        self.assertEqual((change["status"], change["changed_axes"], change["uncomparable_axes"]),
                         ("uncomparable", [], ["finish_quantity"]))
        # The finished amount is optional: omitting it is not a contradiction. Other blockers are not fixed here.
        self.assertNotIn("status_conflict",
                         [blocker["reason"] for blocker in self.order(corrected)["blocked_reasons"]])
