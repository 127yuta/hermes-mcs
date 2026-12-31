"""H01〜H05 の時系列入力を、処方せんQRの読取り・確認・登録・再読の現行経路で確かめる。H06 は手入力の
処方と訪問の配送作業で確かめる。すべて合成。

H06 の製品に配送の記録はなく、訪問の作業項目（kind=delivery）が配送作業を表す。数量の欄はないため、
正解表の7錠・21錠は保存せず、件名や作業の完了を交付量・服用・調剤の記録として扱わない。
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import read_snapshot, transaction
import homecare_api
import homecare_links
import homecare_settings
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_carryover as carry
import pharmacy_dose_schedule as dose
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as read_session
import pharmacy_rx_products as products
import rx_origin_cases as origin
import rx_timeline_cases as catalog
from rx_separate_testkit import separate_decision
from rx_testkit import line

USAGE = "１日１回朝食後　服用"
# 正解表の薬キーに対応する合成の製品。A は対象、Z は変わらないことを確かめる薬。B は正解表外の同じ紙の2剤目。
DRUGS = {"A": ("690000001", "合成薬A錠５ｍｇ"), "Z": ("690000791", "合成薬Z"), "B": ("690000002", "合成薬B")}
PRODUCTS = {code: {"name": name, "unit": "錠", "form_code": "1", "generic_name": name, "generic": False}
            for code, name in DRUGS.values()}
WRITTEN = ("pharmacy_prescriptions", "pharmacy_read_prescriptions", "pharmacy_dispensing_orders", "write_requests")


def lookup(codes):
    return {code: PRODUCTS[code] for code in codes if code in PRODUCTS}


def raw(rows):
    return ("\r\n".join(rows) + "\r\n\x1a").encode("shift_jis")


def japanese_date(day):
    year, month, date = day.split("-")
    return f"5{int(year) - 2018:02}{month}{date}"


def paper(scenario, records):
    """共通原本の患者・処方元の見出しに、正解表の交付日・入力行・薬を載せる。"""
    (data, _), = origin.cases(raw)["paper"].symbols
    rows = data.decode("shift_jis").split("\r\n")
    header = rows[:next(i for i, row in enumerate(rows) if row.startswith("82,"))]
    header = [f"51,{japanese_date(scenario['entry']['issued_on'])}" if row.startswith("51,") else row for row in header]
    for rp, (key, item) in enumerate(scenario["lines"].items(), 1):
        code, name = DRUGS[key]
        if rp == 1:
            header += records
        if rp != 1 or not any(row.startswith("101,") for row in records):
            header.append(f"101,{rp},1,,{item['days']}")
        header += [f"111,{rp},1,,{USAGE},1", f"201,{rp},1,1,2,{code},{name},{item['daily']},1,{item['unit']}"]
    return raw(header)


class FillTimelineH(TestCase):
    def setUp(self):
        store = read_session.Store()
        self.enterContext(patch.object(products, "_lookup", lookup))
        self.enterContext(patch.object(read_session, "_candidate_lookup", lambda codes, names: {}))
        self.enterContext(patch.object(read_session, "STORE", store))
        self.fresh()
        self.addCleanup(self.stop, store)

    def stop(self, store):
        store.discard_staff(self.actor)
        if store._timer is not None:
            store._timer.cancel()
            store._timer.join()

    def fresh(self):
        """ケースごとに空の台帳を使う。前の版や入力例の処方を同日の別紙にしない。"""
        temp = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(temp) / "synthetic.db")))
        pharmacist = kit.first_staff(self.db)["staff_id"]
        self.actor = kit.staff(self.db, pharmacist)["staff_id"]
        self.pid = kit.patient(self.db, pharmacist, birth_date="1955-01-01")["patient_id"]
        self.serial = 0
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, pharmacist, [
                {"key": read_session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": read_session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成の理由", admin=True, resident=True)

    def auth(self):
        return {"registry": kit.REGISTRY, "allowed": None,
                "actor_context": {"staff_id": self.actor, "resident": True, "auth_method": "session"}}

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/prescription." + op, {"actor": self.actor, **body}, **self.auth())

    def read(self, **query):
        before = self.db.total_changes
        answer = homecare_api.read(self.db, "pharmacy/prescriptions", {"patient": str(self.pid), **query},
                                   **self.auth())
        self.assertEqual(self.db.total_changes, before)
        return answer

    def counts(self):
        return tuple(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in WRITTEN)

    def scan(self, scenario, records=None):
        records = scenario["entry"]["records"] if records is None else records
        return self.write("scan", patient_id=self.pid, unreadable=0, symbols=[(paper(scenario, records), None)])

    def body(self, scanned):
        draft, = scanned["drafts"]
        values = {key: draft["record"][key] for key in ("institution", "department", "prescriber", "lines",
                                                        "issued_on")}
        read = {"id": draft["read_id"], "row_ids": list(range(1, len(values["lines"]) + 1)), "excluded": []}
        return {"values": {**values, "patient_id": self.pid}, "read": read}

    def request_key(self):
        self.serial += 1
        return f"{int(time.time() * 1000)}-synthetic-h-{self.serial:04}"

    def register(self, body, decide=None):
        shown = self.write("preview", **body)
        decision = decide(shown) if decide else {"expected_digest": shown["digest"]}
        return self.write("create", **body, request_key=self.request_key(), **decision)["record"]

    def stored(self, record):
        row, = self.read(id=str(record["prescription_id"]))["items"]
        self.assertEqual((row["prescription_id"], row["version"]), (record["prescription_id"], record["version"]))
        return row

    def latest(self):
        choice, = self.read(previous="1")["previous"]
        return choice

    def correct(self, record):
        """薬と紙の指示を返送して備考だけを訂正する。版が進んでも今回分の指示が残ることを確かめる。"""
        target = {"id": record["prescription_id"], "expected_version": record["version"]}
        values = {**{key: record[key] for key in ("lines", "paper_origin", "instructions") if key in record},
                  "prep_groups": [], "mixes": [], "note": "合成の訂正"}
        shown = self.write("preview", values=values, **target)
        return self.write("update", values=values, expected_digest=shown["digest"], **target)["record"]

    def assert_lines(self, lines, a_days, scenario):
        """A は指定の日数、ほかの薬は元の日数を保ち、明細の timings、開始日、終了日は空で保存する。"""
        expected = [(DRUGS[key][0], a_days if key == "A" else item["days"], float(item["daily"]), USAGE, [],
                     None, None) for key, item in scenario["lines"].items()]
        self.assertEqual([(row["drug_code"], row["days"], row["daily_quantity"], row["usage"], row["timings"],
                           row.get("started_on"), row.get("ended_on")) for row in lines], expected)

    def assert_saved_and_corrected(self, record, a_days, scenario, terms):
        """登録直後と訂正後の両方で、明細と紙の指示を同じ値で再読する。"""
        for version in (1, 2):
            if version == 2:
                record = self.correct(record)
            self.assertEqual(record["version"], version)
            row = self.stored(record)
            self.assert_lines(row["lines"], a_days, scenario)
            choice = self.latest()
            self.assertEqual((choice["prescription_id"], choice["version"]), (record["prescription_id"], version))
            fill = choice["fill_basis"]
            self.assertEqual({key: fill["paper"][key] for key in terms}, terms)
            self.assertIsNone(fill["paper"]["current_fill"])
            self.assertEqual([dose["days"] for dose in fill["doses"]],
                             [a_days if key == "A" else item["days"] for key, item in scenario["lines"].items()])

    def test_h01_residual_procedure_keeps_the_days_and_records_no_action(self):
        for index, variant in enumerate(("inquire", "inform")):
            with self.subTest(variant=variant):
                if index:
                    self.fresh()
                scenario = catalog.replay("H01", variant)
                record = self.register(self.body(self.scan(scenario)))
                terms = {"kind": "ordinary", "split": None, "refill_count": None,
                         "procedure": scenario["expected"]["facts"]["procedure"]}
                self.assert_saved_and_corrected(record, scenario["entry"]["days"], scenario, terms)
                # 62 は手順の指定だけで、照会や残薬調整を実施した記録にはならない。
                for table in ("pharmacy_inquiries", "pharmacy_residual_checks", "pharmacy_residual_uses"):
                    self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)

    def targets_only(self, scenario):
        """分割の指示は処方せん全体に掛かるため、対象の薬だけを原本に載せる。"""
        scenario["lines"] = {key: scenario["lines"][key] for key in scenario["expected"]["targets"]}
        return scenario

    def save_untouched(self, scenario):
        """影響させない薬は、同じ患者の別の通常処方（正解表の前回交付日）として先に保存する。"""
        other = {"entry": {"issued_on": scenario["previous"]["issued_on"]},
                 "lines": {key: scenario["lines"][key] for key in scenario["expected"]["untouched"]}}
        record = self.register(self.body(self.scan(other, [])))
        row = self.stored(record)
        self.assert_lines(row["lines"], None, other)

        def assert_unchanged():
            self.assertEqual(self.stored(record)["lines"], row["lines"])

        return record, assert_unchanged

    def assert_refused(self, scenario):
        """分割の今回量がない紙は、全剤の日数が空欄のまま登録できない。"""
        before = self.counts()
        body = self.body(self.scan(scenario))
        self.assertEqual([row["days"] for row in body["values"]["lines"]], [None] * len(scenario["lines"]))
        fields = [f"lines.{n}.days" for n in range(1, len(scenario["lines"]) + 1)]
        for op, extra in (("preview", {}), ("create", {"request_key": self.request_key(), "expected_digest": "0" * 64})):
            with self.subTest(op=op), self.assertRaises(InvalidFields) as refused:
                self.write(op, **body, **extra)
            self.assertEqual(refused.exception.fields, fields)
        self.assertEqual(self.counts(), before)

    def test_h02_matching_split_records_give_only_the_current_portion(self):
        scenario = catalog.replay("H02", "matched")
        _, assert_unchanged = self.save_untouched(scenario)
        self.targets_only(scenario)
        total = scenario["entry"]["prescribed_days"]
        current = scenario["expected"]["facts"]["current_days"]
        body = self.body(self.scan(scenario))
        self.assertEqual([row["days"] for row in body["values"]["lines"]], [current])
        record = self.register(body)
        terms = {"kind": "split", "split": {"current": 1, "total": 3}, "procedure": None, "refill_count": None}
        self.assert_saved_and_corrected(record, current, scenario, terms)
        portions = self.latest()["fill_basis"]["paper"]["portions"]
        self.assertEqual(portions[0], {"rp_no": 1, "positions": [1], "current": current, "total": total,
                                       "unit": "日分"})
        assert_unchanged()

    def test_h02_conflicting_split_total_cannot_be_registered(self):
        scenario = catalog.replay("H02", "conflict")
        self.assertIsNone(scenario["expected"]["facts"]["current_days"])
        other, assert_unchanged = self.save_untouched(scenario)
        before = self.counts()
        scanned = self.scan(self.targets_only(scenario))
        self.assertEqual(scanned["drafts"], [])
        self.assertEqual(scanned["reason"], "malformed")
        self.assertEqual(self.counts(), before)
        self.assertEqual([row["prescription_id"] for row in self.read()["items"]], [other["prescription_id"]])
        assert_unchanged()

    def test_h03_split_note_without_a_portion_leaves_days_empty_and_is_refused(self):
        scenario = catalog.replay("H03")
        self.assertIsNone(scenario["expected"]["facts"]["current_days"])
        other, assert_unchanged = self.save_untouched(scenario)
        self.assert_refused(self.targets_only(scenario))
        self.assertEqual([row["prescription_id"] for row in self.read()["items"]], [other["prescription_id"]])
        assert_unchanged()

    def test_h03_split_note_blanks_every_drug_on_the_same_paper(self):
        scenario = self.targets_only(catalog.replay("H03"))
        scenario["lines"]["B"] = dict(scenario["lines"]["A"])
        self.assert_refused(scenario)
        self.assertEqual(self.read()["items"], [])

    def test_h04_refill_limit_does_not_become_the_current_fill(self):
        scenario = catalog.replay("H04")
        self.assertIsNone(scenario["expected"]["facts"]["current_fill"])
        record = self.register(self.body(self.scan(scenario)))
        terms = {"kind": "refill", "split": None, "refill_count": 3, "procedure": None,
                 "current_fill": scenario["expected"]["facts"]["current_fill"]}
        self.assert_saved_and_corrected(record, scenario["lines"]["A"]["days"], scenario, terms)
        self.assertTrue(self.latest()["fill_basis"]["review"])

    def test_h05_ordinary_and_refill_papers_of_one_day_stay_separate(self):
        scenario = catalog.replay("H05")
        ordinary, = scenario["events"]
        self.assertEqual(ordinary["detail"]["issued_on"], scenario["entry"]["issued_on"])
        first = self.register(self.body(self.scan(scenario, [])))
        body = self.body(self.scan(scenario))
        before = self.counts()
        shown = self.write("preview", **body)
        self.assertEqual(shown["registration"]["count"], 1)
        # 同日の先行処方があるので、別の受付という指定がない登録は行わない。
        with self.assertRaises(InvalidFields):
            self.write("create", **body, request_key=self.request_key(), expected_digest=shown["digest"])
        self.assertEqual(self.counts(), before)
        second = self.register(body, separate_decision)
        self.assertNotEqual(first["prescription_id"], second["prescription_id"])
        self.assertEqual(len(self.read()["items"]), len(scenario["expected"]["facts"]["origins"]))
        for version in (1, 2):
            if version == 2:
                second = self.correct(second)
            with self.subTest(version=version):
                for record in (first, second):
                    self.assert_lines(self.stored(record)["lines"], scenario["lines"]["A"]["days"], scenario)
                choice = self.latest()
                self.assertEqual((choice["prescription_id"], choice["version"]), (second["prescription_id"], version))
                fill = choice["fill_basis"]
                self.assertEqual((fill["paper"]["kind"], fill["paper"]["refill_count"], fill["paper"]["current_fill"]),
                                 ("refill", 2, None))
                peer, = fill["same_day"]
                self.assertEqual((peer["prescription_id"], peer["version"], peer["relation"]),
                                 (first["prescription_id"], 1, "different_papers"))
                self.assertIsNone(peer["paper"]["refill_count"])


# 配送作業が変えてはならない処方・調剤・現物の記録。
UNCHANGED = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_dispensing_orders",
             "pharmacy_dispensing_events", "pharmacy_residual_uses")


class FillTimelineH06(TestCase):
    """同じ処方を2回に分けて配送しても、服用期間は1つのまま。"""

    def setUp(self):
        self.enterContext(patch.object(products, "_lookup", lookup))
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.options = dict(registry=kit.REGISTRY, allowed={11},
                            actor_context=dict(staff_id=self.actor, resident=True, auth_method="session"))
        self.case = catalog.replay("H06")
        self.serial = 0

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)

    def read(self, path, **params):
        key = "patient_id" if path == "expected-next" else "patient"
        return homecare_api.read(self.db, "pharmacy/" + path, {key: self.patient, **params}, **self.options)

    def register(self, issued_on, *, start=None, confirm=False):
        rows = []
        for number, spec in enumerate(self.case["lines"].values(), 1):
            code, _ = DRUGS[spec["name"][-1]]
            name = PRODUCTS[code]["name"]
            dated = {"started_on": start, "ended_on": prescriptions.period_end(start, spec["days"])} if start else {}
            rows.append(line(name, number, drug_code=code, amount=spec["daily"], unit=spec["unit"],
                             days=spec["days"], timings=spec["timings"], per_day=1, usage=USAGE,
                             code="1011000400000000",
                             selection_digest=products.selection_digest("mhlw_medicine", code, PRODUCTS[code]), **dated))
        source = self.case["entry"]
        values = dict(patient_id=self.patient, issued_on=issued_on, institution=source["institution"],
                      department=source["department"], prescription_kind="regular", lines=rows, prep_groups=[],
                      mixes=[])
        digest = self.write("prescription.preview", values=values)["digest"]
        self.serial += 1
        body = dict(values=values, expected_digest=digest,
                    request_key=f"{int(time.time() * 1000)}-synthetic-timeline-h-{self.serial:04}")
        if confirm:
            body["confirm_periods"] = True
        return self.write("prescription.create", **body)["record"]

    def current(self):
        """前回の定期と、今回の分納対象（1/4〜1/31）を期間確認まで登録し、調剤指図を開く。"""
        before, entry = self.case["previous"], self.case["entry"]
        self.previous_id = self.register(before["issued_on"], start=before["started_on"],
                                         confirm=True)["prescription_id"]
        record = self.register(entry["issued_on"], start=entry["started_on"], confirm=True)
        self.assertEqual({row["ended_on"] for row in record["lines"]}, {entry["ends_on"]})
        visit = visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "staff_id": self.actor,
                              "kind": "pharmacy.home_visit", "visit_date": entry["issued_on"]}, actor=self.actor)
        self.episode = self.write("episode.create", values={"visit_id": visit["visit_id"]})["record"]["episode_id"]
        self.write("dispensing.create", prescription=record["prescription_id"], expected_version=record["version"],
                   episode_id=self.episode, kind="partial")
        return record

    def delivery(self, due):
        return self.write("work_item.create", values={"episode_id": self.episode, "kind": "delivery",
                                                      "title": "合成の配送", "due_date": due})["record"]

    def done(self, work):
        return self.write("work_item.transition", id=work["work_item_id"], to_status="done",
                          expected_version=work["version"], reason="")["record"]

    def ledger(self):
        return {table: [tuple(row) for row in self.db.execute(f"SELECT * FROM {table}")] for table in UNCHANGED}

    def periods(self):
        """推移表の薬ごとの帯を (根拠の処方, 開始, 終了) で返す。"""
        answer = self.read("drug-timeline", **{"from": "2026-12-01", "to": "2027-03-31"})["timeline"]
        return {row["drug_code"]: ([(i["prescription_id"], i["start"], i["end"]) for i in row["items"]], row["gaps"])
                for row in answer["rows"]}

    def check_one_course(self, record):
        """分納対象は1期間のままで、次回の見込みと前回Doもその期間を根拠にする。"""
        before, entry = self.case["previous"], self.case["entry"]
        span = [(self.previous_id, before["started_on"], before["ended_on"]),
                (record["prescription_id"], entry["started_on"], entry["ends_on"])]
        self.assertEqual(self.periods(), {DRUGS[key][0]: (span, []) for key in self.case["lines"]})
        expected = self.read("expected-next")["expected"]
        self.assertEqual((expected["expected"], expected["basis"]["prescription_id"], expected["basis"]["end"],
                          expected["basis"]["period_confirmed"]),
                         ("2027-02-01", record["prescription_id"], entry["ends_on"], True))
        stored, = self.read("prescriptions", id=str(record["prescription_id"]))["items"]
        self.assertEqual((stored["version"], stored["lines"], stored["period_confirmed_at"]),
                         (record["version"], record["lines"], record["period_confirmed_at"]))
        for plan in dose.expand_prescription_schedules(stored["lines"], groups=stored["prep_groups"]):
            self.assertEqual((plan["starts_on"], plan["ends_on"], plan["planned_doses"]),
                             (entry["started_on"], entry["ends_on"], 28))
        choice, = self.read("prescriptions", previous="1")["previous"]
        self.assertEqual(choice["prescription_id"], record["prescription_id"])
        info = choice["fill_basis"]
        self.assertEqual([row["days"] for row in info["doses"]], [28, 28])
        # 登録で付く通常の指図と、配送作業を結ぶ分納の指図。指図が2つでも期間は増えない。
        self.assertEqual([(row["kind"], row["episode_id"]) for row in info["orders"]],
                         [("regular", None), ("partial", self.episode)])
        # 配送作業は、訪問を持つ分納の指図を通じてこの処方の根拠に現れる。
        self.assertEqual({row["episode_id"] for row in info["delivery_work"]} - {self.episode}, set())
        self.assertEqual((info["same_day"], info["review"]), ([], False))
        return info["delivery_work"]

    def test_h06_two_deliveries_and_a_correction_keep_one_course(self):
        record = self.current()
        self.assertEqual(self.check_one_course(record), [])
        ledger = self.ledger()
        first_on, second_on = (event["effective"][:10] for event in self.case["events"])

        first = self.done(self.delivery(first_on))
        self.assertEqual([w["status"] for w in self.check_one_course(record)], ["done"])

        # 2回目は予定日を誤って登録してから訂正する。
        second = self.delivery("2027-01-06")
        second = self.write("work_item.update", id=second["work_item_id"], expected_version=second["version"],
                            values={"due_date": second_on})["record"]
        self.assertEqual(second["due_date"], second_on)
        second = self.done(second)
        work = self.check_one_course(record)
        self.assertEqual([(w["work_item_id"], w["status"]) for w in work],
                         [(first["work_item_id"], "done"), (second["work_item_id"], "done")])
        self.assertEqual(len(work), self.case["expected"]["facts"]["deliveries"])
        self.assertEqual(self.ledger(), ledger)

        # 余分に作った配送作業を取り消しても、期間も配送済みの2件も変わらない。
        extra = self.delivery(second_on)
        cancelled = self.write("work_item.transition", id=extra["work_item_id"], to_status="cancelled",
                               expected_version=extra["version"], reason="合成の重複")["record"]
        self.assertEqual((cancelled["work_item_id"], cancelled["status"]), (extra["work_item_id"], "cancelled"))
        self.assertEqual([(w["work_item_id"], w["status"]) for w in self.check_one_course(record)],
                         [(first["work_item_id"], "done"), (second["work_item_id"], "done"),
                          (extra["work_item_id"], "cancelled")])
        self.assertEqual(self.ledger(), ledger)

    def test_h06_delivery_work_has_no_quantity_field(self):
        self.current()
        inputs = [{"episode_id": self.episode, "kind": "delivery", "title": "合成の配送",
                   "due_date": event["effective"][:10]} for event in self.case["events"]]
        before = list(self.db.iterdump())
        for values, event in zip(inputs, self.case["events"]):
            with self.assertRaises(InvalidFields) as caught:
                self.write("work_item.create", values={**values, "quantity": event["detail"]["quantity"]})
            self.assertEqual(caught.exception.fields, ["values"])
        self.assertEqual(list(self.db.iterdump()), before)
        # 成功対照。拒否した入力から数量の欄だけを除く。
        for values in inputs:
            made = self.write("work_item.create", values=values)["record"]
            self.assertEqual({key: made[key] for key in values}, values)

    def test_h06_next_regular_continues_from_the_single_course(self):
        record = self.current()
        works = [self.done(self.delivery(event["effective"][:10])) for event in self.case["events"]]
        self.assertEqual([(w["work_item_id"], w["status"]) for w in self.check_one_course(record)],
                         [(w["work_item_id"], "done") for w in works])
        entry = self.case["entry"]
        offered, = self.read("prescriptions", part="previous-regular", on="2027-02-01")["items"]
        self.assertEqual((offered["prescription_id"], offered["positions"]), (record["prescription_id"], [1, 2]))
        following = self.register("2027-02-01")
        refs = self.read("prescriptions", part="previous-regular", current=following["prescription_id"],
                         current_version=following["version"])
        current = prescriptions.prescription(self.db, following["prescription_id"], for_review=True,
                                             include_instruction_state=True, include_empty_instructions=True)
        with read_snapshot(self.db):
            rows = carry.read(self.db, current, refs, SimpleNamespace(allowed={11}, care_events=None),
                              row_keys=list(self.case["lines"]))["rows"]
        for position, row in enumerate(rows, 1):
            self.assertEqual((row["source"]["prescription_id"], row["source"]["position"]),
                             (record["prescription_id"], position))
            self.assertEqual(row["period"]["previous"], [{
                "timing": None, "starts_on": entry["started_on"], "ends_on": entry["ends_on"], "confirmed": True}])
            self.assertEqual((row["period"]["next_start"], row["period"]["eligible"], row["period"]["reasons"]),
                             ("2027-02-01", True, []))

        # 成功対照。開始日を持つ別の処方を登録すると、直前の帯にその処方の帯が1本加わる。
        self.assertIsNone(following["period_confirmed_at"])
        bands = self.periods()
        later = self.register("2027-03-01", start="2027-03-01")
        added = (later["prescription_id"], "2027-03-01", "2027-03-28")
        self.assertEqual({code: items for code, (items, _) in self.periods().items()},
                         {code: [*items, added] for code, (items, _) in bands.items()})
        expected = self.read("expected-next")["expected"]
        self.assertEqual((expected["expected"], expected["basis"]["prescription_id"], expected["basis"]["issued_on"],
                          expected["basis"]["end"]),
                         ("2027-03-29", later["prescription_id"], "2027-03-01", "2027-03-28"))
        # 直前の帯は、前回・分納対象・開始日を入れていない2/1の処方の3本。
        self.assertEqual(bands[DRUGS["A"][0]][0], [
            (self.previous_id, self.case["previous"]["started_on"], self.case["previous"]["ended_on"]),
            (record["prescription_id"], entry["started_on"], entry["ends_on"]),
            (following["prescription_id"], "2027-02-01", "2027-02-28")])
