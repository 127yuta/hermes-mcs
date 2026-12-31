"""#1735 J03・J05。貼付と外用混合を、薬剤師のAPI操作で保存・再読・訂正しても取り違えないこと。

期待値は `rx_timeline_cases` の正解表を手掛かりにここへ直接書く。重複させない既存の検査:
混合指示の形と量の整合は `test_pharmacy_instructions_complex.py`・`test_pharmacy_mixture_quantities.py`、
Doの部位・基剤の変更は `test_topical_do_keeps_site_base_and_dispensed_containers_separate`、
紙と電子お薬手帳のQR文字列は `test_pharmacy_rx_complex_cases.py`（実物の読取りは測っていない）。

製品にない欄は検査しない: 貼付の適用・除去・交換の時点（備考の本文だけ）、容器の識別名（個数・量・種類だけ）。
混合指示の量と薬の行の量は、処方の訂正で条件に当たる場合だけ照合される(docs/specs/pharmacy-topical-recheck.md)。
食い違う保存を正しい期待値にはしていない。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_links
import homecare_testkit as kit
import pharmacy_copy
from rx_testkit import line
from test_pharmacy_medication_changes import _world

DAY = "2027-01-04"
NOTE = "1月4日8時貼付、20時除去。1月5日交換"
MIXES = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]


def _oral():
    """対象外の薬Z。"""
    return line("合成薬Z", 2, amount="1", days=14, started_on=DAY, timings=["morning"], per_day=1,
                usage="1日1回朝食後", drug_code="690000009")


def _patch(site):
    return line("合成patch", 1, form="3", amount="1", unit="枚", total_quantity=1, total_unit="枚",
                drug_code="690000001", usage="合成貼付用法", comment=NOTE, supplements=[{"kind": "6", "text": site}])


def _ointment(name, amount, number):
    return line("合成軟膏" + name, 1, form="3", amount=amount, unit="g", total_quantity=int(amount), total_unit="g",
                mix_no=1, drug_code=f"69000002{number}")


def _quantity(amount, meaning="preparation"):
    return {"amount": amount, "unit": "g", "basis": "product", "meaning": meaning}


def _mix(amounts, finished, site="合成部位1"):
    """amounts は処方行の順の原料量。"""
    return {"kind": "topical_mix", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "mix", "number": 1}], "value": {
                "method": "compound",
                "components": [{"line_no": n, "quantity": _quantity(amount)} for n, amount in enumerate(amounts, 1)],
                "finish_quantity": _quantity(finished), "site": {"location": site},
                "containers": {"count": 1, "per_container": _quantity(finished, "container"), "kind": "jar"}}}


def _amounts(record):
    return [(row["drug_name"], row["total_quantity"], row["total_unit"], row["mix_no"]) for row in record["lines"][:2]]


class TopicalTimelineJ(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "topical_j.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        homecare_links.link(self.db, self.w.pid, 11, actor=self.w.actor)

    def api(self, route, allowed, **params):
        return homecare_api.read(self.db, "pharmacy/" + route, {"patient": self.w.pid, **params},
                                 registry=kit.REGISTRY, allowed=allowed)

    def reread(self, record):
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.api("prescriptions", {12}, id=record["prescription_id"])
        item, = self.api("prescriptions", {11}, id=record["prescription_id"])["items"]
        return item

    def timeline(self):
        data = self.api("drug-timeline", {11}, **{"from": "2026-12-01", "to": "2027-02-28"})["timeline"]
        return {item["position"]: (item["mark"], item["start"], item["end"], item.get("schedules"))
                for row in data["rows"] for item in row["items"]}

    def batch_days(self, values, positions):
        body = {"values": values, "schedule_preview": {
            "operation": {"kind": "days", "targets": {"positions": positions}},
            "changes": [{"position": n, "days": 14} for n in positions]}}
        shown = self.w.write("prescription.preview", body, allowed={11})["schedule_preview"]
        return [(row["position"], row["decision"], row["before"]["planned_doses"], row["after"]["planned_doses"])
                for row in shown["lines"]]

    def audit_of_last_update(self, record):
        return self.db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='pharmacy.prescription.update' "
                               "AND entity_id=? ORDER BY event_id DESC", (record["prescription_id"],)).fetchone()

    def test_j03_patch_removal_is_not_counted_as_another_application(self):
        drugs = [_patch("合成部位1"), _oral()]
        values = self.w.values(DAY, drugs)
        self.assertEqual(self.w.write("prescription.preview", {"values": values})["expected_next"], "2027-01-18")
        self.assertEqual(self.batch_days(values, [1, 2]), [(1, "excluded", None, None), (2, "eligible", 14, 14)])
        saved = self.w.create(DAY, drugs)
        stored = self.reread(saved)
        patch_row, oral_row = stored["lines"]
        self.assertEqual((patch_row["line_kind"], patch_row["total_quantity"], patch_row["total_unit"],
                          patch_row["comment"], patch_row["days"], patch_row["started_on"]),
                         ("topical", 1, "枚", NOTE, None, None))
        self.assertEqual(patch_row["direction"]["supplements"], [{"kind": "6", "text": "合成部位1"}])
        # 備考の除去・交換は本文のまま。服用期間も回数も作らない。
        marks = {1: ("point", DAY, None, None), 2: ("period", DAY, "2027-01-17", None)}
        self.assertEqual(self.timeline(), marks)

        self.w.update(saved, lines=[_patch("合成部位2"), _oral()], prep_groups=[], mixes=[])
        corrected = self.reread(saved)
        self.assertEqual(corrected["version"], 2)
        self.assertEqual(corrected["lines"][0]["direction"]["supplements"], [{"kind": "6", "text": "合成部位2"}])
        self.assertEqual((corrected["lines"][0]["total_quantity"], corrected["lines"][0]["comment"]), (1, NOTE))
        self.assertEqual(corrected["lines"][1], oral_row)
        self.assertEqual(self.timeline(), marks)
        audit = self.audit_of_last_update(saved)
        self.assertIn("合成部位1", audit["before_json"])
        self.assertIn("合成部位2", audit["after_json"])
        text = pharmacy_copy.full_text(self.w.saved_course(corrected))
        self.assertIn("合成patch 総量 1枚／外用 合成貼付用法 部位 合成部位2", text)
        self.assertNotIn("合成部位1", text)

    def save_mix(self):
        drugs = [_ointment("A", "10", 1), _ointment("B", "20", 2), _oral()]
        instruction = _mix(("10", "20"), "30")
        return drugs, instruction, self.w.create(DAY, drugs, mixes=MIXES, instructions=[instruction])

    def test_j05_mixture_keeps_site_container_and_each_ingredient_amount(self):
        drugs, instruction, saved = self.save_mix()
        stored = self.reread(saved)
        self.assertEqual(_amounts(stored), [("合成軟膏A", 10, "g", 1), ("合成軟膏B", 20, "g", 1)])
        self.assertEqual((stored["mixes"], stored["instructions"]), (MIXES, [instruction]))
        self.assertEqual((stored["lines"][2]["mix_no"], stored["lines"][2]["days"]), (None, 14))
        self.assertEqual(self.timeline(), {1: ("point", DAY, None, None), 2: ("point", DAY, None, None),
                                          3: ("period", DAY, "2027-01-17", None)})
        values = self.w.values(DAY, drugs, mixes=MIXES, instructions=[instruction])
        self.assertEqual(self.batch_days(values, [1, 2, 3]),
                         [(1, "excluded", None, None), (2, "excluded", None, None), (3, "eligible", 14, 14)])
        self.assertIn("混合: 混1 合成軟膏A＋合成軟膏B", pharmacy_copy.full_text(self.w.saved_course(stored)))

    def test_j05_corrections_keep_the_mixture_attached_to_the_right_ingredients(self):
        _, instruction, saved = self.save_mix()
        oral = self.reread(saved)["lines"][2]

        record = self.w.update(saved, note="合成の訂正")
        stored = self.reread(record)
        self.assertEqual((stored["version"], stored["instructions"], stored["mixes"]), (2, [instruction], MIXES))

        changed = [_ointment("A", "10", 1), _ointment("B", "25", 2), _oral()]
        before = self.db.total_changes
        with self.assertRaisesRegex(ValueError, "stale_client"):
            self.w.update(record, lines=changed, mixes=MIXES, prep_groups=[])
        self.assertEqual(self.db.total_changes, before)

        revised = _mix(("10", "25"), "35")
        record = self.w.update(record, lines=changed, mixes=MIXES, prep_groups=[], instructions=[revised])
        stored = self.reread(record)
        self.assertEqual(_amounts(stored), [("合成軟膏A", 10, "g", 1), ("合成軟膏B", 25, "g", 1)])
        self.assertEqual(stored["instructions"], [revised])

        # 行を並べ替える訂正では、成分の行番号も送り直す。
        swapped = _mix(("25", "10"), "35")
        record = self.w.update(record, lines=[changed[1], changed[0], changed[2]], mixes=MIXES, prep_groups=[],
                               instructions=[swapped])
        stored = self.reread(record)
        self.assertEqual(_amounts(stored), [("合成軟膏B", 25, "g", 1), ("合成軟膏A", 10, "g", 1)])
        self.assertEqual(stored["instructions"], [swapped])

        moved = _mix(("25", "10"), "35", "合成部位2")
        record = self.w.update(record, instructions=[moved])
        stored = self.reread(record)
        self.assertEqual((stored["instructions"], stored["mixes"], stored["lines"][2]), ([moved], MIXES, oral))
        audit = self.audit_of_last_update(record)
        self.assertIn("合成部位1", audit["before_json"])
        self.assertNotIn("合成部位2", audit["before_json"])
        self.assertIn("合成部位2", audit["after_json"])
