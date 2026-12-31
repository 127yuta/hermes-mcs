"""合成の K01/K04/K05 を薬局 API で登録し、投与日・追加投与量・比較可否を補わないことを確認する。

PCA 確認の更新(K02/K03/K06)は test_pharmacy_pca_confirmation、体重不明の調剤停止と確認済み登録の拒否も同ファイル、
自己注射の交付量と1回量の分離は test_pharmacy_instructions_complex が扱う。
"""
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase

from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
from rx_testkit import line
import rx_timeline_cases as catalog


def _instruction(kind, number, scope="line", **value):
    return {"kind": kind, "targets": [{"scope": scope, "number": number}], "origin": {"kind": "manual"},
            "status": "confirmed", "value": value}


def _z(rp_no):
    return line("合成内服Z", rp_no, days=28, drug_code="690000009")


class TestInjectionTimelineK(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = connect(Path(temp.name) / "timeline.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.pid = patient(self.db, self.actor)["patient_id"]

    def write(self, op, body):
        return pharmacy_api.write(self.db, op, body, actor=self.actor, staff_id=self.actor,
                                  registry=REGISTRY, allowed=None)

    def read(self, route, **params):
        return pharmacy_api.read(self.db, route, params, registry=REGISTRY, allowed=None)

    def create(self, values):
        preview = self.write("prescription.preview", {"values": values})
        key = f"{int(time.time() * 1000)}-synthetickey{time.monotonic_ns() % 10 ** 12:012d}"
        record = self.write("prescription.create", {"values": values, "expected_digest": preview["digest"],
                                                    "request_key": key})["record"]
        return preview, record

    def values(self, scenario, lines, instructions, *, issued_on=None, pid=None, mixes=()):
        entry = scenario["entry"]
        return {"patient_id": pid or self.pid, "issued_on": issued_on or entry["issued_on"],
                "institution": entry["institution"], "department": entry["department"], "lines": lines,
                "prep_groups": [], "mixes": list(mixes), "instructions": instructions}

    def timeline(self):
        return self.read("drug-timeline", patient=self.pid, **{"from": "2027-01-01", "to": "2027-03-31"})["timeline"]

    def items(self, record):
        found = [item for row in self.timeline()["rows"] for item in row["items"]
                 if item["prescription_id"] == record["prescription_id"]]
        return {item["position"]: item for item in found}

    def instruction_changes(self, record):
        course, = [course for course in self.timeline()["prescriptions"]
                   if course["prescription_id"] == record["prescription_id"]]
        return {entry["kind"]: entry for entry in course.get("instruction_changes", ())}

    def test_k01_pen_count_creates_no_administration_date_or_end(self):
        scenario = catalog.replay("K01")
        detail = scenario["events"][0]["detail"]
        count, unit = detail["quantity"], detail["unit"]
        pen = line("合成自己注射", 1, form="5", amount=str(count), unit=unit, total_quantity=count, total_unit=unit,
                   route="subcutaneous")
        injection = _instruction("injection", 1, route="subcutaneous", technique="self_injection", device="pen",
                                 dispensed_units={"count": count, "unit": unit})
        issued_on = scenario["entry"]["issued_on"]

        other = patient(self.db, self.actor, name="合成 次郎", kana="ゴウセイ ジロウ")["patient_id"]
        preview, _ = self.create(self.values(scenario, [pen], [injection], pid=other))
        self.assertIsNone(preview["expected_next"])
        self.assertIsNone(self.read("expected-next", patient_id=other)["expected"])

        preview, record = self.create(self.values(scenario, [pen, _z(2)], [injection]))
        z_next = (date.fromisoformat(issued_on) + timedelta(days=28)).isoformat()
        self.assertEqual(preview["expected_next"], z_next)
        self.assertEqual(self.read("expected-next", patient_id=self.pid)["expected"]["expected"], z_next)
        self.assertEqual(record["instructions"], [injection])
        saved = record["lines"][0]
        self.assertEqual((saved["total_quantity"], saved["total_unit"]), (count, unit))
        self.assertEqual([saved[key] for key in ("started_on", "days", "ended_on")], [None, None, None])

        items = self.items(record)
        # A point is the issue mark, not an administration date; it has no course or dose schedule.
        self.assertEqual([items[1][key] for key in ("mark", "start", "end", "derivation")],
                         ["point", issued_on, None, None])
        self.assertNotIn("schedules", items[1])
        self.assertNotIn("daily_periods", items[1])
        self.assertEqual((items[2]["mark"], items[2]["start"]), ("period", issued_on))

    def test_k04_pca_bolus_and_separate_rescue_change_independently(self):
        scenario = catalog.replay("K04")
        route = scenario["lines"]["A"]["directions"]["routes"][0]
        times = scenario["lines"][scenario["entry"]["rescue"]]["source_line"][4]
        lines = [
            line("合成麻薬持続注", 1, form="5", amount="1", unit="本", total_quantity=1, total_unit="本",
                 route=route, mix_no=1),
            line("合成希釈液", 1, form="5", amount="1", unit="袋", total_quantity=1, total_unit="袋",
                 route=route, mix_no=1, drug_code="690000002"),
            line("合成レスキュー内服", 2, form="2", times=times, drug_code="690000003"),
            _z(3),
        ]
        pca = _instruction(
            "narcotic_pca", 1, scope="mix", narcotic_status="narcotic", route=route, pca_status="enabled",
            applied_at=scenario["events"][0]["effective"], device_kind="合成ポンプ",
            basal_rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
            concentration={"numerator_amount": "10", "numerator_unit": "mg", "denominator_amount": "1",
                           "denominator_unit": "mL"},
            bolus={"amount": "0.5", "unit": "mL", "basis": "product"}, lockout_minutes=15,
            delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                           "tamper_evident_checked": True, "flow_lock_checked": True},
            confirmation={"status": "confirmed", "evidence_version": "合成原本K04",
                          "evidence_date": scenario["entry"]["issued_on"], "confirmed_by": self.actor})
        rescue = _instruction(
            "schedule", 3, pattern="prn_conditional", condition="合成の突出痛時", min_interval_hours=2,
            quantity={"amount": "1", "unit": "錠", "basis": "product", "meaning": "single"})
        mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]

        def register(issued_on, instructions):
            return self.create(self.values(scenario, lines, instructions, issued_on=issued_on, mixes=mixes))[1]

        first = register("2027-01-04", [pca, rescue])
        self.assertEqual(first["instructions"], [pca, rescue])

        more_rescue = deepcopy(rescue)
        more_rescue["value"]["quantity"]["amount"] = "2"
        second = register("2027-01-11", [pca, more_rescue])
        self.assertEqual(second["instructions"], [pca, more_rescue])
        changes = self.instruction_changes(second)
        self.assertEqual((changes["schedule"]["status"], changes["schedule"]["current_positions"]),
                         ("different", [3]))
        self.assertNotIn("narcotic_pca", [k for k, v in changes.items() if v["status"] != "same"])

        more_bolus = deepcopy(pca)
        more_bolus["value"]["bolus"]["amount"] = "1"
        third = register("2027-01-18", [more_bolus, more_rescue])
        self.assertEqual(third["instructions"], [more_bolus, more_rescue])
        changes = self.instruction_changes(third)
        self.assertEqual((changes["narcotic_pca"]["changed_axes"], changes["narcotic_pca"]["current_positions"]),
                         (["bolus"], [1, 2]))
        self.assertNotIn("schedule", [k for k, v in changes.items() if v["status"] != "same"])
        self.assertEqual([record["lines"][3] for record in (second, third)], [first["lines"][3]] * 2)

    def test_k05_missing_weight_is_uncomparable_without_filling_weight_or_dose(self):
        scenario = catalog.replay("K05")
        missing = scenario["events"][0]["detail"]
        route = scenario["lines"]["A"]["directions"]["routes"][0]
        rows = [line("合成麻薬持続注", 1, form="5", amount="1", unit="袋", total_quantity=1, total_unit="袋",
                     route=route), _z(2)]
        rate = {"amount": "0.01", "numerator_unit": "mg", "time_unit": "hour", "per_kg": True}
        pca = _instruction(
            "narcotic_pca", 1, narcotic_status="narcotic", route=route, pca_status="disabled",
            applied_at=scenario["events"][0]["effective"], basal_rate={**rate, "weight_kg": "50"},
            delivery_form={"container": "tamper_evident_pump", "recipient": "unknown"},
            confirmation={"status": "unconfirmed"})
        self.create(self.values(scenario, rows, [pca], issued_on="2027-01-04"))
        _, record = self.create(self.values(scenario, rows, [pca], issued_on="2027-01-11"))
        self.assertNotIn("basal_rate", self.instruction_changes(record)["narcotic_pca"]["uncomparable_axes"])

        unweighed = deepcopy(pca)
        unweighed["value"]["basal_rate"] = dict(rate)
        self.assertIsNone(missing["weight"])
        request = {"id": record["prescription_id"], "expected_version": record["version"]}
        values = {"instructions": [unweighed]}
        preview = self.write("prescription.preview", {"values": values, **request})
        corrected = self.write("prescription.update", {"values": values, "expected_digest": preview["digest"],
                                                       **request})["record"]

        self.assertEqual(corrected["instructions"], [unweighed])
        self.assertEqual(corrected["instructions"][0]["value"]["basal_rate"], rate)
        self.assertEqual(corrected["issued_on"], record["issued_on"])
        self.assertEqual(corrected["lines"], record["lines"])
        change = self.instruction_changes(corrected)["narcotic_pca"]
        self.assertIn("basal_rate", change["uncomparable_axes"])
        self.assertNotIn("basal_rate", change["changed_axes"])
        self.assertEqual((change["status"], change["changed_axes"]), ("uncomparable", []))
