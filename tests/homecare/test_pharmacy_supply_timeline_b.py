"""B01〜B06 の正解表を、残薬の記録・残り日数の観測・使用記録の現行 API と照合する。すべて合成。"""
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from homecare_records import InvalidFields
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api as api
import pharmacy_expected as expected
import pharmacy_prescriptions as prescriptions
import rx_timeline_cases as catalog
from rx_testkit import line

CODES = {"A": "690000001", "Z": "690000791"}


def day_before(day):
    """観測の日付は「薬がなくなる最初の日」。正解表の最終日はその前日。"""
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


class SupplyTimelineB(TestCase):
    def fresh(self, case_id, variant=None):
        temp = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(temp) / "synthetic.db")))
        self.actor, self.pid = kit.staff_and_patient(self.db)
        self.case = catalog.replay(case_id, variant)

    def prescribe(self, header, **period):
        # 正解表の Rp 番号は12剤の紙のもの。2剤だけの合成処方は連番にする。
        lines = [line(item["name"], rp, amount=item["daily"], unit=item["unit"], drug_code=CODES[key],
                      days=item["days"], **period) for rp, (key, item) in enumerate(self.case["lines"].items(), 1)]
        values = {"patient_id": self.pid, "prescription_kind": "regular", "lines": lines,
                  **{key: header[key] for key in ("institution", "department", "issued_on")}}
        return prescriptions.create(self.db, values, actor=self.actor,
                                    expected_digest=prescriptions.draft(self.db, values)["digest"])

    def current(self):
        entry = self.case["entry"]
        return self.prescribe(entry, started_on=entry.get("started_on", entry["issued_on"]))

    def visit(self, day):
        return visits.create(self.db, kit.REGISTRY, {
            "patient_id": self.pid, "staff_id": self.actor, "kind": "pharmacy.home_visit", "visit_date": day,
            "status": "done"}, actor=self.actor)

    def write(self, op, body):
        return api.write(self.db, op, body, actor=self.actor, registry=kit.REGISTRY)

    def save(self, quantity, unit="錠", *, old=None, key="A", **values):
        values = {"patient_id": self.pid, "drug_name": self.case["lines"][key]["name"], "quantity": quantity,
                  "unit": unit, "reuse": True, "code_system": "mhlw_medicine", "drug_code": CODES[key], **values}
        target = {"item_key": old["item_key"], "expected_version": old["version"]} if old else {}
        return self.write("residual.save", {"values": values, **target})["record"]

    def use(self, row, record, op="residual.use", **amount):
        return self.write(op, {
            "item_key": row["item_key"], "expected_version": row["version"],
            "prescription": record["prescription_id"], "prescription_version": record["version"], "line_no": 1,
            **amount})

    def items(self):
        return api.read(self.db, "residuals", {"patient": self.pid}, registry=kit.REGISTRY)["items"]

    def on_hand(self):
        return api.read(self.db, "residuals", {"patient": self.pid, "part": "previsit"},
                        registry=kit.REGISTRY)["items"]

    def use_rows(self):
        return self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0]

    def test_b01_counted_quantity_is_not_combined_with_the_patient_report(self):
        self.fresh("B01")
        record, facts = self.current(), self.case["expected"]["facts"]
        report, count = (event["detail"] for event in self.case["events"])
        seen = self.visit(self.case["entry"]["issued_on"])
        # 申告数量の欄はないので、申告は自由記述に残し、数量欄には実測だけを入れる。
        note = f"本人申告{report['quantity']}{report['unit']}"
        self.save(count["quantity"], count["unit"], visit_id=seen["visit_id"], note=note)
        row, = self.items()
        self.assertEqual((row["quantity"], row["remaining"], row["unit"], row["note"], row["uses"]),
                         (facts["measured"], facts["measured"], "錠", note, []))
        # 申告を同じ訪問の別の現物として足すことはできない。
        with self.assertRaisesRegex(ValueError, "residual_duplicate"):
            self.save(report["quantity"], report["unit"], visit_id=seen["visit_id"])
        self.assertEqual(self.items(), [row])
        self.assertEqual(self.use_rows(), 0)
        self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def observe(self, variant, case_id):
        """残り日数を保存し、処方の計算値を変えずに観測から出る日付を返す。"""
        self.fresh(case_id, variant)
        previous, entry = self.case["previous"], self.case["entry"]
        self.prescribe(previous, started_on=previous["started_on"], ended_on=previous["ended_on"])
        record = self.current()
        detail = self.case["events"][0]["detail"]
        seen = self.visit(detail["visit"])
        source, = expected.correctable(self.db, self.pid)
        calculated = source["dates"]
        self.write("supply-observation.save", {
            "expected_version": 0, "expected_basis_version": record["version"], "confirm": detail["verified"],
            "values": {"patient_id": self.pid, "visit_id": seen["visit_id"],
                       "basis_prescription_id": record["prescription_id"],
                       "remaining_days": detail["remaining_days"],
                       "includes_visit_day": entry["includes_visit_day"], "covers": entry["covers"]}})
        source, = expected.correctable(self.db, self.pid)
        self.assertEqual(source["dates"], calculated)
        self.assertEqual(source["dates"]["runout"],
                         {"calculated": (date.fromisoformat(entry["started_on"])
                                         + timedelta(days=entry["course_days"])).isoformat(), "correction": None})
        self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)
        self.assertEqual(source["observed"]["remaining_days"], detail["remaining_days"])
        return source["observed"]["dates"]

    def test_b02_b03_seven_days_left_give_the_tabled_dates(self):
        for case_id in ("B02", "B03"):
            for variant in ("base", "other"):
                with self.subTest(case_id, variant=variant):
                    dates = self.observe(variant, case_id)
                    facts = self.case["expected"]["facts"]
                    self.assertEqual(dates, {"next": facts["next"], "runout": facts["next"]})
                    self.assertEqual(day_before(dates["runout"]), facts["forecast_end"])
                    # 数えた分だけの最終日は、同じ観測を「手元全部」にして製品に計算させる。
                    entry = self.case["entry"]
                    observed, = self.db.execute(
                        "SELECT visit_id,basis_prescription_id,basis_version,version,remaining_days "
                        "FROM pharmacy_supply_observations")
                    self.write("supply-observation.save", {
                        "expected_version": observed["version"], "confirm": True,
                        "expected_basis_version": observed["basis_version"],
                        "values": {"patient_id": self.pid, "visit_id": observed["visit_id"],
                                   "basis_prescription_id": observed["basis_prescription_id"],
                                   "remaining_days": observed["remaining_days"],
                                   "includes_visit_day": entry["includes_visit_day"], "covers": "all"}})
                    source, = expected.correctable(self.db, self.pid)
                    self.assertEqual(day_before(source["observed"]["dates"]["runout"]), facts["counted_end"])

    def test_b04_a_later_count_replaces_the_old_one_before_any_deduction(self):
        for route in ("manual", "correction"):
            with self.subTest(route):
                self.fresh("B04")
                record = self.current()
                first, later = (event["detail"] for event in self.case["events"])
                used = self.case["entry"]["used_quantity"]
                old = self.save(first["quantity"], visit_id=self.visit(first["visit"])["visit_id"])
                if route == "manual":  # 同じ日の後の訪問で別の行として数え直す
                    new = self.save(later["quantity"], visit_id=self.visit(first["visit"])["visit_id"])
                    refused = "residual_recounted"
                else:  # 同じ行を訂正する
                    new = self.save(later["quantity"], old=old, visit_id=old["visit_id"])
                    refused = "version_conflict"
                with self.assertRaisesRegex(ValueError, refused):
                    self.use(old, record, used_quantity=used)
                self.assertEqual(self.use_rows(), 0)
                shown, = self.on_hand()
                self.assertEqual((shown["item_key"], shown["quantity"]), (new["item_key"], later["quantity"]))
                after = self.use(new, record, used_quantity=used)["record"]
                self.assertEqual(after["remaining"], later["quantity"] - used)
                if route == "manual":
                    kept = next(row for row in self.items() if row["item_key"] == old["item_key"])
                    self.assertEqual((kept["quantity"], kept["uses"]), (first["quantity"], []))
                self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def test_b05_moving_one_bag_keeps_one_item(self):
        self.fresh("B05")
        record = self.current()
        located, moved = (event["detail"] for event in self.case["events"])
        stock, = self.case["stock"]
        seen = self.visit(self.case["entry"]["issued_on"])
        row = self.save(stock["amount"], stock["unit"], visit_id=seen["visit_id"], storage=located["location"])
        with self.assertRaisesRegex(ValueError, "residual_duplicate"):
            self.save(stock["amount"], stock["unit"], visit_id=seen["visit_id"], storage=moved["location"])
        after = self.save(stock["amount"], stock["unit"], old=row, visit_id=seen["visit_id"],
                          storage=moved["location"])
        self.assertEqual(after["item_key"], row["item_key"])
        shown, = self.on_hand()
        self.assertEqual((shown["item_key"], shown["quantity"], shown["unit"], shown["storage"]),
                         (row["item_key"], self.case["expected"]["facts"]["packages"], "袋", stock["location"]))
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def test_b06_a_quantity_without_a_unit_is_refused_and_the_old_count_stays(self):
        self.fresh("B06")
        record = self.current()
        brought = self.case["events"][0]["detail"]
        stock, = self.case["stock"]
        unknown = {"code_system": "", "drug_code": ""}
        for unit in (brought["unit"], ""):
            with self.subTest(unit=unit), self.assertRaises(InvalidFields) as refused:
                self.save(stock["amount"], unit, **unknown)
            self.assertEqual(refused.exception.fields, ["quantity", "unit"])
        self.assertEqual(self.items(), [])

        old = self.save(5, **unknown)
        with self.assertRaises(InvalidFields):
            self.save(stock["amount"], brought["unit"], old=old, **unknown)
        kept, = self.items()
        self.assertEqual((kept["quantity"], kept["unit"], kept["version"]), (5, "錠", old["version"]))

        # 単位があっても名称だけの現物は、使用日数から数量への換算をしない。
        for op in ("residual.preview", "residual.use"):
            with self.subTest(op), self.assertRaisesRegex(ValueError, "residual_days_unavailable"):
                self.use(kept, record, op, days=1)
        # 数量を薬剤師が明示した下書きでも、日数案は出さない。
        plan = self.use(kept, record, "residual.preview", used_quantity=1)["plan"]
        self.assertEqual((plan["suggested_days"], plan["suggested_end"]), (None, None))
        self.assertEqual(self.use_rows(), 0)
        self.assertEqual(self.items(), [kept])
        self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def test_b06_a_prescription_line_without_a_unit_is_not_saved(self):
        self.fresh("B06")
        record = self.current()
        old = self.save(5)
        with self.assertRaises(InvalidFields) as refused:
            values = {"patient_id": self.pid, "issued_on": record["issued_on"], "institution": "合成病院",
                      "prescription_kind": "regular",
                      "lines": [line(self.case["lines"]["A"]["name"], unit="", days=28)]}
            prescriptions.create(self.db, values, actor=self.actor,
                                 expected_digest=prescriptions.draft(self.db, values)["digest"])
        self.assertEqual(refused.exception.fields, ["lines.1.dosage.unit"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 1)
        row, = self.items()
        self.assertEqual((row["quantity"], row["unit"], row["version"]), (5, "錠", old["version"]))
