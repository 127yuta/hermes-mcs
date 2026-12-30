"""J01・J02・J04・J06 の時系列入力を、登録・訂正・再読の現行経路で確かめる。すべて合成。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_api
import homecare_settings
import homecare_testkit as kit
import pharmacy_instructions as instructions
import pharmacy_read_session as read_session
import pharmacy_rx_products as products
import pharmacy_unconfirmed_regular_starts as starts
import rx_timeline_cases as catalog
from rx_testkit import line
from techo_testkit import encode, example

DAY = "2027-01-04"
DROP_CODE = "2H71000000000000"
DROP_USAGE = "１日１回　点眼"
TEA_CODE = "690000301"
PRODUCTS = {
    "690000101": {"name": "合成薬A", "unit": "錠", "form_code": "1", "generic_name": "合成成分A", "generic": False},
    "690000102": {"name": "合成薬B", "unit": "錠", "form_code": "2", "generic_name": "合成成分B", "generic": False},
    "690000116": {"name": "合成頓用F", "unit": "錠", "form_code": "2", "generic_name": "合成成分F", "generic": False},
    "690000791": {"name": "合成薬Z", "unit": "錠", "form_code": "1", "generic_name": "合成成分Z", "generic": False},
    "690000201": {"name": "合成drop", "unit": "本", "form_code": "6", "generic_name": "合成点眼成分", "generic": False},
    TEA_CODE: {"name": "合成湯薬", "unit": "包", "form_code": "", "generic_name": "合成湯薬成分", "generic": False},
}


def lookup(codes):
    return {code: PRODUCTS[code] for code in codes if code in PRODUCTS}


def chosen(row):
    item = PRODUCTS[row["drug_code"]]
    row["selection_digest"] = products.selection_digest(row["code_system"], row["drug_code"], item)
    return row


class RegimenTimelineJ(TestCase):
    def setUp(self):
        self.enterContext(patch.object(products, "_lookup", lookup))
        self.enterContext(patch.object(read_session, "STORE", read_session.Store()))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.pharmacist = kit.first_staff(self.db)["staff_id"]
        self.clerk = kit.staff(self.db, self.pharmacist)["staff_id"]
        self.pid = kit.patient(self.db, self.pharmacist, birth_date="1955-01-01")["patient_id"]
        self.serial = 0
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.pharmacist, [
                {"key": read_session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": read_session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成の理由", admin=True, resident=True)

    def write(self, op, body, *, member=None):
        actor = self.clerk if member is None else member
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": actor, **body}, registry=kit.REGISTRY,
                                  allowed=None, actor_context={"staff_id": actor, "resident": True,
                                                               "auth_method": "session"})

    def read_back(self, record):
        answer = homecare_api.read(self.db, "pharmacy/prescriptions",
                                   {"patient": str(self.pid), "id": str(record["prescription_id"])},
                                   registry=kit.REGISTRY, allowed=None,
                                   actor_context={"staff_id": self.clerk, "resident": True, "auth_method": "session"})
        row, = answer["items"]
        self.assertEqual((row["prescription_id"], row["version"]), (record["prescription_id"], record["version"]))
        return row

    def values(self, rows, **extra):
        return {"patient_id": self.pid, "issued_on": DAY, "institution": "合成診療所", "department": "合成内科",
                "lines": list(rows), "prep_groups": [], "mixes": [], **extra}

    def preview(self, values, **extra):
        return self.write("prescription.preview", {"values": values, **extra})

    def request_key(self):
        self.serial += 1
        return f"{int(time.time() * 1000)}-synthetic-j-{self.serial:04}"

    def create(self, values, **extra):
        shown = self.preview(values, **{key: value for key, value in extra.items() if key == "read"})
        body = {"request_key": self.request_key(), "values": values, "expected_digest": shown["digest"], **extra}
        return self.write("prescription.create", body)["record"]

    def update(self, record, values):
        target = {"id": record["prescription_id"], "expected_version": record["version"]}
        shown = self.write("prescription.preview", {**target, "values": values})
        return self.write("prescription.update", {**target, "values": values,
                                                   "expected_digest": shown["digest"]})["record"]

    def scan(self, raw):
        answer = self.write("prescription.scan", {"patient_id": self.pid, "unreadable": 0, "symbols": [(raw, None)]})
        draft, = answer["drafts"]
        return draft

    def test_j01_regular_start_and_prn_count_stay_separate(self):
        scenario = catalog.replay("J01")
        facts = scenario["expected"]["facts"]
        self.assertEqual(facts["starts"], {"A": DAY, "T": None})
        regular, prn_source, untouched = (scenario["lines"][key] for key in ("A", "T", "Z"))
        rows = [
            chosen(line(regular["name"], 1, drug_code="690000101", amount=regular["daily"], unit=regular["unit"],
                        days=regular["days"], timings=regular["timings"], per_day=len(regular["timings"]))),
            chosen(line(prn_source["name"], 2, form="2", drug_code="690000101", amount=prn_source["single"],
                        unit=prn_source["unit"], times=prn_source["times"], usage="合成疼痛時")),
            chosen(line(untouched["name"], 3, drug_code="690000791", amount=untouched["daily"], unit=untouched["unit"],
                        days=untouched["days"], timings=untouched["timings"], per_day=len(untouched["timings"]))),
        ]
        # 前回の期間が未確定のとき、定期と頓用を同時に指定しても日付は定期にだけ入る。
        previous = {"prescription_id": 11, "version": 3, "prescription_kind": "regular", "period_confirmed": False}
        entries = []
        for pos, row in enumerate(rows, 1):
            current = dict(row, position=pos)
            entry = {"current_line": current}
            if row["line_kind"] == "regular":
                entry.update(previous_prescription=previous, previous_line=dict(current, ended_on="2027-01-03"))
            entries.append(entry)
        plan = starts.plan_candidates({"issued_on": DAY, "prescription_kind": "regular"}, entries)
        applied = starts.apply_batch_start(plan, [1, 2], scenario["entry"]["batch_start"])
        self.assertEqual(applied["applied_rp_nos"], [1])
        self.assertEqual([r["rp_no"] for r in applied["rejected_rp_nos"]], [2])
        for date, row in zip(applied["lines"], rows, strict=True):
            self.assertEqual(date["rp_no"], row["rp_no"])
            row.update(started_on=date["started_on"], ended_on=date["ended_on"])
        record = self.create(self.values(rows))
        saved = record["lines"]
        self.assertEqual((saved[0]["started_on"], saved[0]["days"]), (facts["starts"]["A"], regular["days"]))
        self.assertEqual((saved[1]["times"], saved[1]["days"], saved[1]["started_on"], saved[1]["ended_on"]),
                         (prn_source["times"], None, facts["starts"]["T"], None))
        self.assertEqual(saved[1]["timings"], [])
        self.assertEqual((saved[2]["started_on"], saved[2]["ended_on"]), (None, None))
        self.assertEqual((saved[2]["days"], saved[2]["timings"], saved[2]["dosage"]["amount"]),
                         (untouched["days"], untouched["timings"], untouched["daily"]))
        self.assertEqual(saved[1]["drug_name"], saved[0]["drug_name"])
        reread = self.read_back(record)
        self.assertEqual(reread["lines"], saved)

    def test_j02_prn_intervals_keep_their_units_and_survive_an_older_editor(self):
        case = catalog.replay("J02")
        a, b = [event["detail"] for event in case["events"]]
        regular = case["lines"]["Z"]
        rows = [
            chosen(line("合成頓用F", 1, form="2", drug_code="690000116", times=a["times"], usage=a["condition"])),
            chosen(line("合成薬B", 2, form="2", drug_code="690000102", times=b["times"], usage=b["condition"])),
            chosen(line(regular["name"], 3, drug_code="690000791", days=regular["days"],
                        timings=regular["timings"], per_day=len(regular["timings"]))),
        ]

        def condition(number, name, **interval):
            return {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                    "targets": [{"scope": "line", "number": number}],
                    "value": {"pattern": "prn_conditional", "condition": name, **interval}}

        first = condition(1, a["condition"], min_interval_minutes=a["minutes"])
        second = condition(2, b["condition"], min_interval_hours=b["hours"])
        mixed = self.values(rows, instructions=[first, second])
        self.assertFalse(instructions.PRN_INTERVAL_MINUTES_ENABLED)
        with self.assertRaises(InvalidFields) as rejected:
            self.preview(mixed)
        self.assertEqual(rejected.exception.fields, ["instructions.1.min_interval_minutes"])

        # 時間のみの対照。Aの90分を換算せず、別に指定した2時間を登録する。
        hours = [condition(1, a["condition"], min_interval_hours=2), second]
        control = self.create(self.values(rows, instructions=hours))
        self.assertEqual(self.read_back(control)["instructions"], hours)

        # 一時DBに分指定を含む版を用意し、以後は既定のまま読み取る。
        with patch.object(instructions, "PRN_INTERVAL_MINUTES_ENABLED", True):
            saved = self.update(control, {"instructions": [first, second], "prn_interval_minutes": True})
        reread = self.read_back(saved)
        self.assertEqual([reread["lines"][i]["times"] for i in (0, 1)], [3, 2])
        self.assertEqual(reread["lines"][2], control["lines"][2])
        self.assertEqual(reread["instructions"], [
            condition(1, "条件A", min_interval_minutes=90), condition(2, "条件B", min_interval_hours=3)])
        for prn in reread["lines"][:2]:
            self.assertEqual((prn["days"], prn["started_on"], prn["ended_on"]), (None, None, None))

        original = self.db.total_changes
        for replacement in ([], hours):
            with self.assertRaisesRegex(ValueError, "^stale_client$"):
                self.write("prescription.update", {"id": saved["prescription_id"],
                                                    "expected_version": saved["version"],
                                                    "values": {"instructions": replacement},
                                                    "expected_digest": "0" * 64})
        self.assertEqual(self.db.total_changes, original)
        edited = self.update(saved, {"note": "合成メモ"})
        self.assertEqual(self.read_back(edited)["instructions"], reread["instructions"])

    def test_j04_eye_drop_sites_survive_a_left_only_correction_and_missing_site_is_refused(self):
        scenario = catalog.replay("J04")
        facts = scenario["expected"]["facts"]
        self.assertEqual(facts["sites"], {"A": "left", "B": "right"})
        site_text = {"left": "左眼", "right": "右眼"}

        def drop(position, key, timing):
            source = scenario["lines"][key]
            return chosen(line(source["name"], position, form="3", drug_code="690000201", amount=source["quantity"],
                               unit=source["unit"], usage=DROP_USAGE, code=DROP_CODE, timings=[timing],
                               supplements=[{"kind": "6", "text": site_text[facts["sites"][key]]}]))

        initial_timing = {event["lines"][0]: event["detail"]["timing"] for event in scenario["events"]}
        self.assertNotEqual(initial_timing["A"], initial_timing["B"])
        untouched = scenario["lines"]["Z"]
        rows = [drop(1, "A", initial_timing["A"]), drop(2, "B", initial_timing["B"]),
                chosen(line(untouched["name"], 3, drug_code="690000791", amount=untouched["daily"],
                            unit=untouched["unit"], days=untouched["days"], timings=untouched["timings"],
                            per_day=len(untouched["timings"])))]
        record = self.create(self.values(rows))
        saved = record["lines"]
        self.assertEqual([row["direction"]["supplements"] for row in saved[:2]],
                         [[{"kind": "6", "text": "左眼"}], [{"kind": "6", "text": "右眼"}]])
        self.assertEqual([(row["usage"], row["direction"]["code"], row["timings"]) for row in saved[:2]],
                         [(DROP_USAGE, DROP_CODE, [initial_timing["A"]]),
                          (DROP_USAGE, DROP_CODE, [initial_timing["B"]])])

        correction = deepcopy(saved)
        correction[0]["timings"] = [scenario["entry"]["timing"]]
        corrected = self.update(record, {"lines": correction, "prep_groups": [], "mixes": []})
        self.assertEqual((corrected["version"], corrected["lines"][0]["timings"]), (2, [facts["times"]["A"]]))
        self.assertEqual(corrected["lines"], correction)
        reread = self.read_back(corrected)
        self.assertEqual(reread["lines"], correction)
        self.assertEqual((reread["lines"][0]["timings"], reread["lines"][1]["timings"]),
                         ([facts["times"]["A"]], [facts["times"]["B"]]))
        master = reread["direction_masters"][DROP_CODE]
        self.assertEqual((master["name"], master["site"]), (DROP_USAGE, 2))

        broken = deepcopy(saved)
        broken[0]["direction"]["supplements"] = []
        before = self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0]
        with self.assertRaises(InvalidFields) as caught:
            self.preview(self.values(broken))
        self.assertIn("lines.1.direction.site", caught.exception.fields)
        with self.assertRaises(InvalidFields) as create_error:
            self.write("prescription.create", {"request_key": self.request_key(), "values": self.values(broken),
                                               "expected_digest": "0" * 64})
        self.assertIn("lines.1.direction.site", create_error.exception.fields)
        with self.assertRaises(InvalidFields) as update_error:
            self.write("prescription.update", {"id": corrected["prescription_id"], "expected_version": corrected["version"],
                                               "values": {"lines": broken, "prep_groups": [], "mixes": []},
                                               "expected_digest": "0" * 64})
        self.assertIn("lines.1.direction.site", update_error.exception.fields)
        self.assertEqual(self.read_back(corrected)["lines"], correction)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], before)

    def test_j06_seven_packages_in_the_original_do_not_supply_a_duration(self):
        scenario = catalog.replay("J06")
        event = scenario["events"][0]["detail"]
        self.assertIsNone(event["meaning"])
        count, unit = event["count"], event["unit"]
        raw = example(date="R090104")[:7] + [
            f"201,1,合成湯薬,{count},{unit},2,{TEA_CODE},1,,,",
            f"301,1,合成の湯薬用法,{count},{unit},7,1,,1",
        ]
        draft = self.scan(encode(raw))
        row, = draft["record"]["lines"]
        self.assertIn({"kind": "quantity", "rp": 1, "read": f"{count}{unit}"}, draft["checks"])
        self.assertIn({"kind": "amount", "line": 1, "read": f"{count}{unit}"}, draft["checks"])
        self.assertEqual((row["days"], row["times"], row["dosage"]["amount"]), (None, None, ""))
        self.assertFalse(any(check["kind"] == "drug_conflict" for check in draft["checks"]))

    def test_j06_decoction_quantity_is_registered_as_a_total_without_days(self):
        scenario = catalog.replay("J06")
        source = scenario["lines"]["A"]
        self.assertEqual((source["quantity"], source["unit"], scenario["entry"]["days"]), ("7", "包", None))
        rows = example(date="R090104")[:7] + [
            "201,1,合成湯薬原料,3,g,2,690000301,1,,,",
            "301,1,合成の湯薬用法,7,日分,7,1,,1",
        ]
        draft = self.scan(encode(rows))
        scanned = draft["record"]["lines"][0]
        self.assertEqual((scanned["direction"]["form"], scanned["days"], scanned["times"]), ("", None, None))
        self.assertIn({"kind": "quantity", "rp": 1, "read": "7日分"}, draft["checks"])
        self.assertIn({"kind": "form", "rp": 1, "read": "7"}, draft["checks"])
        self.assertIn({"kind": "amount", "line": 1, "read": "3g"}, draft["checks"])
        conflict, = [check for check in draft["checks"] if check["kind"] == "drug_conflict"]
        self.assertEqual((conflict["read"], conflict["master"], conflict["unit"], conflict["master_unit"]),
                         ("合成湯薬原料", "合成湯薬", "g", "包"))
        self.assertEqual((scanned["dosage"]["amount"], scanned["dosage"]["potency"], scanned["dosage"]["unit"]),
                         ("", "", "g"))

        chosen_line = chosen(line("合成湯薬", 1, form="9", drug_code=TEA_CODE, amount=source["quantity"],
                                  unit=source["unit"], usage="合成の湯薬用法"))
        chosen_line["direction"]["form_name"] = "湯薬"
        values = self.values([chosen_line], issued_on=draft["dispensed_on"],
                             institution=draft["record"]["institution"], department=draft["record"]["department"])
        read = {"id": draft["read_id"], "row_ids": [1], "excluded": [], "selected_usage_rows": []}
        record = self.create(values, read=read)
        saved, = record["lines"]
        self.assertEqual((record["entry_method"], record["dispensed_on"]), ("read", DAY))
        self.assertEqual((saved["direction"]["form"], saved["direction"]["form_name"]), ("9", "湯薬"))
        self.assertEqual((saved["dosage"]["amount"], saved["dosage"]["unit"]), (source["quantity"], source["unit"]))
        self.assertEqual((saved["total_quantity"], saved["total_unit"]), (7, source["unit"]))
        self.assertEqual((saved["days"], saved["times"], saved["started_on"], saved["ended_on"]),
                         (None, None, None, None))
        self.assertEqual(self.read_back(record)["lines"], record["lines"])
