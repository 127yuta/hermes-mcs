"""D01〜D06 の処方変更を、登録・再読・薬ごとの変更・引継ぎ・推移・残薬の現行経路で確かめる。すべて合成。

前回の定期（期間確認済み）の後、開始日を入れずに今回の定期を登録する。期待値は正解表の値を使う。
D01〜D03の「前回Do」は copied_from と前回処方の識別子を送る登録までで、regular_copy による
定期の候補照合と除外行の拒否は通さない。
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import read_snapshot
import homecare_api
import homecare_links
import homecare_testkit as kit
import pharmacy_carryover as carry
import pharmacy_dose_schedule as dose
import pharmacy_prescriptions as prescriptions
import pharmacy_residuals as residuals
import pharmacy_rx_products as products
import pharmacy_sources as sources
from rx_testkit import line
from rx_timeline_cases import replay

CODES = {"test-A-1": "690000101", "test-A-2": "690000102", "test-AG-1": "690000103", "test-Z-1": "690000791"}
USAGES = {"morning": ("１日１回朝食後　服用", "1011000400000000"),
          "evening": ("１日１回夕食後　服用", "1011040000000000")}
# 開始日と終了日を除き、変更のない薬で保たれる欄。
KEPT = ("drug_name", "code_system", "drug_code", "dosage", "days", "timings", "per_day", "rp_no", "one_pack",
        "direction", "usage")


class ChangeTimelineD(TestCase):
    def setUp(self):
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.options = dict(registry=kit.REGISTRY, allowed={11},
                            actor_context=dict(staff_id=self.actor, resident=True, auth_method="session"))
        self.items = {}
        self.enterContext(patch.object(products, "_lookup",
                                       lambda codes: {k: self.items[k] for k in codes if k in self.items}))
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.serial = 0

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)

    def read(self, path, **params):
        return homecare_api.read(self.db, "pharmacy/" + path, dict(patient=self.patient, **params), **self.options)

    def save(self, values, before=None, **params):
        if before:
            params.update(id=before["prescription_id"], expected_version=before["version"])
        shown = self.write("prescription.preview", values=values, **params)
        if not before:
            self.serial += 1
            params["request_key"] = f"{int(time.time() * 1000)}-synthetic-timeline-d-{self.serial:04}"
        return self.write("prescription.update" if before else "prescription.create",
                          values=values, expected_digest=shown["digest"], **params)["record"]

    def reread(self, record):
        row, = self.read("prescriptions", id=str(record["prescription_id"]))["items"]
        self.assertEqual((row["version"], row["lines"]), (record["version"], record["lines"]))
        return row

    def values(self, specs, source, *, start=None):
        rows, groups = [], []
        for number, spec in enumerate(specs.values(), 1):
            code = CODES[spec["product"]]
            self.items[code] = dict(name=spec["name"], unit=spec["unit"], form_code="1", generic_name="", generic=False)
            slot, = spec["timings"]
            usage, usage_code = USAGES[slot]
            dated = {"started_on": start, "ended_on": prescriptions.period_end(start, spec["days"])} if start else {}
            rows.append(line(spec["name"], number, drug_code=code, amount=str(spec["daily"]), unit=spec["unit"],
                             days=spec["days"], timings=[slot], per_day=1, usage=usage, code=usage_code,
                             selection_digest=products.selection_digest("mhlw_medicine", code, self.items[code]),
                             **dated))
            groups.append(dict(kind=spec["pack"], group_no=number, timings=[slot], positions=[number]))
        return dict(patient_id=self.patient, issued_on=source["issued_on"], institution=source["institution"],
                    department=source["department"], prescription_kind="regular", lines=rows,
                    prep_groups=groups, mixes=[])

    def previous(self, case, *, stop=None):
        source = case["previous"]
        record = self.save(self.values(case["lines"], source, start=source["started_on"]))
        if stop:
            record = self.save({"medication_changes": [stop]}, record)
        record = self.write("prescription.confirm-periods", id=record["prescription_id"],
                            expected_version=record["version"])["record"]
        self.assertEqual({row["ended_on"] for row in record["lines"]}, {source["ended_on"]})
        for plan in dose.expand_prescription_schedules(record["lines"], groups=record["prep_groups"]):
            self.assertEqual((plan["status"], plan["starts_on"], plan["ends_on"]),
                             ("resolved", source["started_on"], source["ended_on"]))
        return record

    def current_values(self, case):
        """正解表の今回入力だけを前回の行へ反映する。"""
        specs, entry = deepcopy(case["lines"]), case["entry"]
        for key, amount in entry.get("daily", {}).items():
            specs[key]["daily"] = str(amount)
        specs.update(entry.get("replace", {}))
        if "timing" in entry:
            key, = case["expected"]["targets"]
            specs[key]["timings"] = [entry["timing"]]
        return self.values(specs, entry)

    def change(self, previous, **fields):
        ref = dict(prescription_id=previous["prescription_id"], version=previous["version"], position=1)
        return dict(dict(position=1, previous=ref, role="continue", relation="total", starts_on="2027-01-04",
                         confirmation="confirmed", evidence="prescription"), **fields)

    def create_current(self, case, previous, values, route="manual"):
        params = {}
        if route == "do":
            # regular_copy は送らないので、定期の候補照合と除外行の拒否はこの試験の範囲外。
            # 画面の前回Doと同じく、元の行にある一包化の印を明示して送る。
            rows = [dict(new, one_pack=old["one_pack"])
                    for new, old in zip(values["lines"], previous["lines"], strict=True)]
            values = dict(values, lines=rows, copied_from=previous["prescription_id"])
            params = dict(expected_source_version=previous["version"], expected_previous_key=sources.group_key(
                sources.key_of(self.db, previous), previous["institution"], previous["department"]))
        record = self.save(values, **params)
        self.assertEqual(record["entry_method"], "copy" if route == "do" else "manual")
        self.assertIsNone(record["period_confirmed_at"])
        self.assertEqual({(row["started_on"], row["ended_on"]) for row in record["lines"]}, {(None, None)})
        # 開始日のない今回処方からは、服用予定日を作らない。
        for plan in dose.expand_prescription_schedules(record["lines"], groups=record["prep_groups"],
                                                       medication_changes=record.get("medication_changes")):
            self.assertIn("start_missing", plan["unresolved_reasons"])
            self.assertEqual(plan["schedule"], [])
        self.reread(record)
        self.reread(previous)
        return record

    def carried(self, case, record):
        refs = self.read("prescriptions", part="previous-regular", current=record["prescription_id"],
                         current_version=record["version"])
        current = prescriptions.prescription(self.db, record["prescription_id"], for_review=True,
                                             include_instruction_state=True, include_empty_instructions=True)
        before = self.db.total_changes
        with read_snapshot(self.db):
            result = carry.read(self.db, current, refs, SimpleNamespace(allowed={11}, care_events=None),
                                row_keys=list(case["lines"]))
        self.assertEqual(self.db.total_changes, before)
        return {row["row_key"]: row for row in result["rows"]}

    def events(self, record):
        return self.read("prescriptions", part="medication-changes", id=str(record["prescription_id"]),
                         version=str(record["version"]), on="2027-01-04")["events"]

    def timeline(self):
        rows = self.read("drug-timeline", **{"from": "2026-12-01", "to": "2027-02-01"})["timeline"]["rows"]
        return {row["drug_code"]: row for row in rows}

    def check_untouched(self, key, case, previous, current, rows):
        """対象外の薬は内容・包装を変えず、前回の同じ行から期間の候補を引き継ぐ。"""
        position = list(case["lines"]).index(key) + 1
        old, new = previous["lines"][position - 1], current["lines"][position - 1]
        self.assertEqual({field: new[field] for field in KEPT}, {field: old[field] for field in KEPT})
        row = rows[key]
        self.assertEqual(row["source"]["position"], position)
        self.assertEqual((row["period"]["eligible"], row["period"]["next_start"], row["period"]["reasons"]),
                         (True, case["entry"]["issued_on"], []))
        packing, = row["packing"]
        self.assertEqual((packing["previous"], packing["current"]), ([case["lines"][key]["pack"]],) * 2)
        # 今回の包装指定があることだけが理由で、ほかの薬の変更は及ばない。
        self.assertEqual(packing["reasons"], ["current_packing"])

    def check_target(self, row, *reasons):
        """変更した薬は、前回の行・期間・包装を引き継がず、確認の理由を残す。"""
        period = row["period"]
        self.assertIsNone(row["source"])
        self.assertEqual((period["eligible"], period["next_start"]), (False, None))
        self.assertLessEqual({"intervening_change", "no_unique_match", *reasons}, set(period["reasons"]))
        self.assertTrue(row["packing"])
        for packing in row["packing"]:
            self.assertFalse(packing["eligible"])
            self.assertEqual(packing["previous"], [])
            self.assertIn("no_source", packing["reasons"])

    def total_change(self, name, route):
        case = replay(name)
        previous = self.previous(case)
        values = self.current_values(case)
        values["medication_changes"] = [self.change(previous)]
        current = self.create_current(case, previous, values, route)
        rows = self.carried(case, current)
        self.check_target(rows["A"], "total")
        other, = case["expected"]["untouched"]
        self.check_untouched(other, case, previous, current, rows)
        event, = self.events(current)
        self.assertEqual((event["item"]["relation"], event["issues"]), ("total", []))
        return case, previous, current, rows, event

    def check_d01(self, route):
        case, previous, current, rows, event = self.total_change("D01", route)
        facts = case["expected"]["facts"]["dose"]
        self.assertEqual([(row["dosage"]["amount"], row["timings"]) for row in current["lines"]],
                         [(str(facts["A"]), ["morning"]), (str(facts["E"]), ["evening"])])
        detail = case["events"][0]["detail"]
        self.assertEqual((event["before"]["line"]["dosage"]["amount"],
                          event["after"]["line"]["dosage"]["amount"]), (str(detail["from"]), str(detail["to"])))
        self.assertEqual(event["timings"]["morning"], {"state": "active", "applies": "after"})
        self.assertEqual(event["timings"]["evening"], {"state": "unaffected", "applies": "none"})
        self.assertEqual([group["kind"] for group in current["prep_groups"]], ["one_pack", "separate"])
        self.assertEqual([p["timing"] for p in rows["A"]["packing"]], ["morning"])
        self.assertEqual([p["timing"] for p in rows["E"]["packing"]], ["evening"])

    def test_d01_morning_reduction_keeps_the_separate_evening_packet(self):
        self.check_d01("manual")

    def test_d01_previous_do(self):
        self.check_d01("do")

    def check_d02(self, route):
        case, previous, current, _, event = self.total_change("D02", route)
        detail = case["events"][0]["detail"]
        self.assertEqual(current["lines"][0]["dosage"]["amount"], str(detail["to"]))
        self.assertEqual(current["lines"][0]["drug_code"], previous["lines"][0]["drug_code"])
        self.assertEqual(self.reread(previous)["lines"][0]["dosage"]["amount"], str(detail["from"]))
        self.assertEqual(event["timings"]["morning"], {"state": "active", "applies": "after"})
        new = self.timeline()[CODES["test-A-1"]]["items"][-1]
        self.assertEqual((new["prescription_id"], new["changes"]),
                         (current["prescription_id"], ["変更 合成薬A（1日量 1錠 → 2錠）"]))

    def test_d02_same_strength_increase_does_not_adopt_the_old_quantity(self):
        self.check_d02("manual")

    def test_d02_previous_do(self):
        self.check_d02("do")

    def check_d03(self, route):
        case, previous, current, rows, event = self.total_change("D03", route)
        detail = case["events"][0]["detail"]
        self.assertEqual(previous["lines"][0]["timings"], [detail["from"]])
        self.assertEqual(current["lines"][0]["timings"], [detail["to"]])
        self.assertEqual([p["timing"] for p in rows["A"]["packing"]], [detail["to"]])
        self.assertEqual(event["timings"][detail["from"]], {"state": "active", "applies": "none"})
        self.assertEqual(event["timings"][detail["to"]], {"state": "active", "applies": "after"})

    def test_d03_moving_to_evening_leaves_nothing_in_the_morning(self):
        self.check_d03("manual")

    def test_d03_previous_do(self):
        self.check_d03("do")

    def check_other_product(self, name):
        """品目コードが違えば、薬品名が同じでも同じ薬の総量・追加にできず、対応未確認で残す。"""
        case = replay(name)
        previous = self.previous(case)
        values = self.current_values(case)
        old, new = previous["lines"][0], values["lines"][0]
        self.assertEqual(old["drug_name"], new["drug_name"])
        self.assertNotEqual(old["drug_code"], new["drug_code"])
        for relation in ("total", "add"):
            with self.assertRaises(InvalidFields) as caught:
                self.write("prescription.preview",
                           values=dict(values, medication_changes=[self.change(previous, relation=relation)]))
            self.assertEqual(caught.exception.fields, ["medication_changes.1.previous"])
        pending = self.change(previous, relation="unknown", role="unknown", evidence="unknown",
                              confirmation="pending", pending_reason="relation")
        del pending["starts_on"]
        values["medication_changes"] = [pending]
        current = self.create_current(case, previous, values)
        rows = self.carried(case, current)
        self.check_target(rows["A"], "pending", "unknown")
        self.check_untouched("Z", case, previous, current, rows)
        event, = self.events(current)
        self.assertEqual(event["timings"]["morning"], {"state": "pending", "applies": "review"})
        timeline = self.timeline()
        for record in (previous, current):
            code = record["lines"][0]["drug_code"]
            self.assertEqual([i["prescription_id"] for i in timeline[code]["items"]], [record["prescription_id"]])
            self.assertEqual(timeline[code]["members"], ["code:mhlw_medicine:" + code])
        return case, previous, current

    def test_d04_old_strength_stock_is_not_converted_to_the_new_strength(self):
        case, previous, current = self.check_other_product("D04")
        lot, = case["stock"]
        old = previous["lines"][0]
        item = self.write("residual.save", values=dict(
            patient_id=self.patient, drug_name=old["drug_name"], code_system=old["code_system"],
            drug_code=old["drug_code"], quantity=lot["amount"], unit=lot["unit"], reuse=True))["record"]
        related, = residuals.related_items(self.db, self.patient, previous["prescription_id"])
        self.assertEqual(list(residuals.matching_lines(related, previous)), [1])
        self.assertEqual(residuals.matching_lines(related, current), {})
        self.assertEqual(residuals.related_items(self.db, self.patient, current["prescription_id"]), [])
        before = self.db.total_changes
        for extra in ({}, {"days": int(lot["amount"])}):
            with self.assertRaises(InvalidFields) as caught:
                self.write("residual.preview", item_key=item["item_key"], expected_version=item["version"],
                           prescription=current["prescription_id"], prescription_version=current["version"],
                           line_no=1, **extra)
            self.assertEqual(caught.exception.fields, ["prescription"])
        self.assertEqual(self.db.total_changes, before)
        stored, = self.read("residuals", id=str(item["item_key"]))["items"]
        self.assertIsNone(case["expected"]["facts"]["converted"])
        self.assertEqual((stored["quantity"], stored["unit"], stored["drug_code"], stored["uses"]),
                         (lot["amount"], lot["unit"], old["drug_code"], []))

    def test_d05_same_name_with_another_code_is_not_the_same_drug(self):
        case, _, current = self.check_other_product("D05")
        self.assertIsNone(case["events"][0]["detail"]["identity"])
        self.assertEqual(current["lines"][0]["drug_code"], CODES["test-AG-1"])

    def test_d06_represcription_after_a_stop_does_not_join_the_periods(self):
        case = replay("D06")
        stopped, prescribed = case["events"]
        slot, = case["lines"]["A"]["timings"]
        stop = dict(relation=stopped["action"], previous={"position": 1}, starts_on=stopped["effective"][:10],
                    first_timing=slot, timings=[slot], confirmation="confirmed", evidence="prescription")
        previous = self.previous(case, stop=stop)
        offered, = self.read("prescriptions", part="previous-regular", on=case["entry"]["issued_on"])["items"]
        self.assertEqual(offered["positions"], [2])
        excluded = offered["rows"][0]
        self.assertEqual((excluded["position"], excluded["status"], excluded["checks"][0]["reasons"]),
                         (1, "excluded", ["stop"]))
        current = self.create_current(case, previous, self.current_values(case))
        self.assertIsNone(prescribed["detail"]["restart_on"])
        self.assertNotIn("medication_changes", current)  # 同名の再処方から再開を作らない。
        rows = self.carried(case, current)
        period = rows["A"]["period"]
        self.assertIsNone(rows["A"]["source"])
        self.assertEqual((period["eligible"], period["next_start"], period["current"]),
                         (False, None, {"started_on": None, "ended_on": None}))
        self.assertIn("stop", period["reasons"])
        # 旧包は確認材料として旧行を示すが、中止の理由を付けて引継ぎ対象にしない。
        self.assertEqual(rows["A"]["position"], 1)
        packing, = rows["A"]["packing"]
        self.assertEqual((packing["timing"], packing["source"]["prescription_id"], packing["source"]["position"],
                          packing["previous"], packing["eligible"]),
                         (slot, previous["prescription_id"], 1, [case["lines"]["A"]["pack"]], False))
        self.assertLessEqual({"intervening_change", "stop"}, set(packing["reasons"]))
        self.check_untouched("Z", case, previous, current, rows)
        # 推移表は処方ごとの帯を分ける。空欄の開始日は発行日で仮置きした印を付ける。
        items = self.timeline()[CODES["test-A-1"]]["items"]
        self.assertEqual([(i["prescription_id"], i["start"], i["start_substituted"]) for i in items],
                         [(previous["prescription_id"], case["previous"]["started_on"], False),
                          (current["prescription_id"], case["entry"]["issued_on"], True)])
