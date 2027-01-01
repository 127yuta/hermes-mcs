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
        # 申告数量の欄はなく、申告と実測を項目として併記できない。ここで入れる自由記述は計算に使われないことだけを確かめる。
        note = f"本人申告{report['quantity']}{report['unit']}"
        self.save(count["quantity"], count["unit"], visit_id=seen["visit_id"], note=note)
        row, = self.items()
        self.assertEqual((row["quantity"], row["remaining"], row["unit"], row["note"], row["uses"]),
                         (facts["measured"], facts["measured"], "錠", note, []))
        # 同じ訪問・同じ薬の2行目を拒否する制約で、申告と実測を区別する処理ではない。別の訪問なら2行目が入る（B04）。
        with self.assertRaisesRegex(ValueError, "residual_duplicate"):
            self.save(report["quantity"], report["unit"], visit_id=seen["visit_id"])
        self.assertEqual(self.items(), [row])
        self.assertEqual(self.use_rows(), 0)
        self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def save_count(self, record, visit_id, version, *, covers, confirm):
        detail = self.case["events"][0]["detail"]
        self.write("supply-observation.save", {
            "expected_version": version, "expected_basis_version": record["version"], "confirm": confirm,
            "values": {"patient_id": self.pid, "visit_id": visit_id,
                       "basis_prescription_id": record["prescription_id"],
                       "remaining_days": detail["remaining_days"],
                       "includes_visit_day": self.case["entry"]["includes_visit_day"], "covers": covers}})
        source, = expected.correctable(self.db, self.pid)
        return source

    def test_b02_b03_only_a_confirmed_count_gives_the_tabled_dates(self):
        # 同じ訪問で数えた残り日数は処方元ごとに記録し、薬ごとには保存できない。正解表の「A だけが対象」は確かめられない。
        for case_id in ("B02", "B03"):
            for variant in ("base", "other"):
                with self.subTest(case_id, variant=variant):
                    self.fresh(case_id, variant)
                    previous, entry, facts = (self.case["previous"], self.case["entry"],
                                              self.case["expected"]["facts"])
                    self.prescribe(previous, started_on=previous["started_on"], ended_on=previous["ended_on"])
                    record = self.current()
                    detail = self.case["events"][0]["detail"]
                    visit_id = self.visit(detail["visit"])["visit_id"]
                    source, = expected.correctable(self.db, self.pid)
                    calculated = source["dates"]
                    self.assertEqual(calculated["runout"], {"calculated": (
                        date.fromisoformat(entry["started_on"])
                        + timedelta(days=entry["course_days"])).isoformat(), "correction": None})

                    held = self.save_count(record, visit_id, 0, covers=entry["covers"], confirm=False)
                    self.assertNotIn("observed", held)
                    waiting = held["waiting"]
                    with self.assertRaises(InvalidFields) as refused:
                        self.write("supply.adjust", {
                            "patient": self.pid, "kind": "runout", "date": facts["next"], "reason": "合成の残薬",
                            "basis_prescription": record["prescription_id"],
                            "expected_basis_version": record["version"],
                            "observation": waiting["observation_id"],
                            "expected_observation_version": waiting["version"]})
                    self.assertEqual(refused.exception.fields, ["observation_id"])
                    self.assertEqual(held["dates"], calculated)

                    source = self.save_count(record, visit_id, waiting["version"], covers=entry["covers"],
                                             confirm=detail["verified"])
                    dates = source["observed"]["dates"]
                    self.assertEqual(dates, {"next": facts["next"], "runout": facts["next"]})
                    self.assertEqual(day_before(dates["runout"]), facts["forecast_end"])
                    self.assertEqual(source["dates"], calculated)
                    # 「前回分だけ」の応答に、数えた分だけの最終日の欄はない。同じ観測を「手元全部」に訂正して求める。
                    if entry["covers"] != "all":
                        source = self.save_count(record, visit_id, source["observed"]["version"], covers="all",
                                                 confirm=True)
                    self.assertEqual(day_before(source["observed"]["dates"]["runout"]), facts["counted_end"])
                    self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def test_b04_a_later_count_replaces_the_old_one_before_any_deduction(self):
        # 新旧は数えた時刻（なければ訪問の実績の時間帯）で決まり、登録順では決めない。同じ日の2件は
        # 数えた時刻がないと順序が分からず両方を保留するため、「別の行」は時刻を入れて確かめる。
        for route in ("manual", "correction"):
            with self.subTest(route):
                self.fresh("B04")
                record = self.current()
                first, later = (event["detail"] for event in self.case["events"])
                used = self.case["entry"]["used_quantity"]
                old = self.save(first["quantity"], visit_id=self.visit(first["visit"])["visit_id"],
                                counted_at=first["visit"] + "T09:00")
                if route == "manual":  # 同じ日の2件目の訪問に、後から別の行を登録する
                    new = self.save(later["quantity"], visit_id=self.visit(first["visit"])["visit_id"],
                                    counted_at=first["visit"] + "T15:00")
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
        # 現物の ID と確認した場所の欄はない。重複の拒否は同じ訪問・同じ薬の単位で、移動は呼出側が
        # 既存の item_key を指定して保管場所を上書きする場合にだけ同じ行になる。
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

        # 名称だけの現物で製品が拒むのは日数からの換算まで。薬剤師が数量を明示した使用は保存できる
        # （test_pharmacy_residual_uses.py の test_name_only_match_never_converts_days_but_keeps_quantity_and_cancel）。
        # 正解表の「名称だけで使用量を引かない」より狭い。残薬に規格の欄もない。
        for op in ("residual.preview", "residual.use"):
            with self.subTest(op), self.assertRaisesRegex(ValueError, "residual_days_unavailable"):
                self.use(kept, record, op, days=1)
        self.assertEqual(self.use_rows(), 0)
        self.assertEqual(self.items(), [kept])
        self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def test_b06_a_prescription_line_without_a_unit_is_not_saved(self):
        self.fresh("B06")
        record = self.current()
        old = self.save(5)
        values = {"patient_id": self.pid, "issued_on": record["issued_on"], "institution": "合成病院",
                  "prescription_kind": "regular",
                  "lines": [line(self.case["lines"]["A"]["name"], unit="", days=28)]}
        before = self.db.total_changes
        # 下書きと保存を別々に呼ぶ。引数に下書きを書くと、下書きの拒否で保存まで届かない。
        for name, attempt in (
                ("draft", lambda: prescriptions.draft(self.db, values)),
                ("create", lambda: prescriptions.create(self.db, values, actor=self.actor,
                                                        expected_digest="0" * 64))):
            with self.subTest(name), self.assertRaises(InvalidFields) as refused:
                attempt()
            self.assertEqual(refused.exception.fields, ["lines.1.dosage.unit"])
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 1)
        row, = self.items()
        self.assertEqual((row["quantity"], row["unit"], row["version"]), (5, "錠", old["version"]))
