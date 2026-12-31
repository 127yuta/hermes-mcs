"""#1735 B01〜B06 の手持ち・残薬の操作を、actor_context を付けた直接APIの呼出しで通す。すべて合成の一時DB。

準備（職員・患者・MCSの部屋の連携・処方・訪問）と、検査する操作（残薬・残り日数・日付の調整）を分ける。
`actor_context` を渡して呼ぶだけで、画面・ログイン・認証基盤は通らない。
数量や日付の正しさは `test_pharmacy_supply_timeline_b.py` が関数で照合する。ここは役割・担当範囲・交代の違いを見る。
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_links
import homecare_testkit as kit
import homecare_visits as visits
import rx_timeline_cases as catalog
from rx_testkit import line
from test_pharmacy_medication_changes import _world

CODES = {"A": "690000001", "Z": "690000791"}
ROOM, OTHER_ROOM = 11, 12


class StaffSupplyB(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))

    def prepare(self, case_id, variant=None):
        """準備。薬剤師が正解表の今回の処方を登録し、患者を担当の部屋に連携する。"""
        temp = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(temp) / "staff_b.db")))
        self.w = self.enterContext(_world(self.db))
        self.pharmacist, self.pid = self.w.actor, self.w.pid
        self.clerk = kit.staff(self.db, self.pharmacist)["staff_id"]
        homecare_links.link(self.db, self.pid, ROOM, actor=self.pharmacist)
        self.case = catalog.replay(case_id, variant)

    def prescribe(self, header, **period):
        lines = [line(item["name"], rp, amount=item["daily"], unit=item["unit"], drug_code=CODES[key],
                      days=item["days"], **period) for rp, (key, item) in enumerate(self.case["lines"].items(), 1)]
        return self.w.create(header["issued_on"], lines, institution=header["institution"],
                             department=header["department"])

    def current(self):
        entry = self.case["entry"]
        return self.prescribe(entry, started_on=entry.get("started_on", entry["issued_on"]))

    def visit(self, day):
        return visits.create(self.db, kit.REGISTRY, {
            "patient_id": self.pid, "staff_id": self.pharmacist, "kind": "pharmacy.home_visit", "visit_date": day,
            "status": "done"}, actor=self.pharmacist)["visit_id"]

    def session(self, staff, rooms):
        return dict(registry=kit.REGISTRY, allowed=rooms,
                    actor_context={"staff_id": staff, "resident": True, "auth_method": "session"})

    def post(self, staff, op, body, rooms=frozenset({ROOM})):
        """検査する操作。"""
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": staff, **body}, **self.session(staff, rooms))

    def get(self, staff, route, params, rooms=frozenset({ROOM})):
        return homecare_api.read(self.db, "pharmacy/" + route, params, **self.session(staff, rooms))

    def refused(self, error, staff, op, body, **options):
        """拒否された操作は、監査を含めて何も残さない。"""
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(ValueError, error) as caught:
            self.post(staff, op, body, **options)
        self.assertEqual(list(self.db.iterdump()), before)
        return caught.exception

    def outside(self, op, body):
        for staff in (self.pharmacist, self.clerk):
            self.refused("project_not_allowed", staff, op, body, rooms=frozenset({OTHER_ROOM}))

    def count(self, quantity, visit_id, *, unit="錠", old=None, key="A", **values):
        """残薬の登録・訂正の要求。"""
        values = {"patient_id": self.pid, "drug_name": self.case["lines"][key]["name"], "quantity": quantity,
                  "unit": unit, "reuse": True, "code_system": "mhlw_medicine", "drug_code": CODES[key],
                  "visit_id": visit_id, **values}
        target = {"item_key": old["item_key"], "expected_version": old["version"]} if old else {}
        return {"values": values, **target}

    def save(self, staff, *args, **kwargs):
        return self.post(staff, "residual.save", self.count(*args, **kwargs))["record"]

    def use_body(self, row, record, **amount):
        return {"item_key": row["item_key"], "expected_version": row["version"],
                "prescription": record["prescription_id"], "prescription_version": record["version"], "line_no": 1,
                **amount}

    def items(self, staff=None):
        return self.get(staff or self.clerk, "residuals", {"patient": self.pid})["items"]

    def use_count(self):
        return self.db.execute("SELECT count(*) FROM pharmacy_residual_uses WHERE cancelled_at IS NULL").fetchone()[0]

    def assert_reads_stay_in_scope(self, route, params):
        for staff in (self.pharmacist, self.clerk):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                self.get(staff, route, params, rooms=frozenset({OTHER_ROOM}))

    def test_b01_clerk_records_and_removes_a_count_but_cannot_deduct_it(self):
        self.prepare("B01")
        record = self.current()
        report, counted = (event["detail"] for event in self.case["events"])
        seen = self.visit(self.case["entry"]["issued_on"])
        request = self.count(counted["quantity"], seen, note=f"本人申告{report['quantity']}{report['unit']}")
        self.outside("residual.save", request)
        row = self.post(self.clerk, "residual.save", request)["record"]
        self.assertEqual((row["quantity"], row["actor_staff_id"]), (counted["quantity"], self.clerk))
        self.refused("residual_duplicate", self.clerk, "residual.save", self.count(report["quantity"], seen))
        for op in ("residual.preview", "residual.use"):
            self.refused("pharmacist_required", self.clerk, op,
                         self.use_body(row, record, used_quantity=report["quantity"] - counted["quantity"]))
        self.assertEqual(self.use_count(), 0)
        self.assert_reads_stay_in_scope("residuals", {"patient": self.pid})

        remove = {"item_key": row["item_key"], "expected_version": row["version"], "reason": "合成の誤登録"}
        self.outside("residual.remove", remove)
        self.post(self.clerk, "residual.remove", remove)
        self.assertEqual(self.items(), [])

    def observe(self, record, visit_id, version, confirm, remaining):
        return {"expected_version": version, "expected_basis_version": record["version"], "confirm": confirm,
                "values": {"patient_id": self.pid, "visit_id": visit_id,
                           "basis_prescription_id": record["prescription_id"], "remaining_days": remaining,
                           "includes_visit_day": self.case["entry"]["includes_visit_day"],
                           "covers": self.case["entry"]["covers"]}}

    def source(self, staff):
        found, = self.get(staff, "expected-next", {"patient_id": self.pid})["correctable"]
        return found

    def adjustment(self, record, day, observed):
        return {"patient": self.pid, "kind": "runout", "date": day, "reason": "合成の残薬",
                "basis_prescription": record["prescription_id"], "expected_basis_version": record["version"],
                "observation": observed["observation_id"], "expected_observation_version": observed["version"]}

    def test_b02_b03_clerk_count_waits_for_a_pharmacist_and_a_recount_drops_the_confirmation(self):
        for case_id in ("B02", "B03"):
            for variant in ("base", "other"):
                with self.subTest(case_id, variant=variant):
                    self.prepare(case_id, variant)
                    previous, facts = self.case["previous"], self.case["expected"]["facts"]
                    self.prescribe(previous, started_on=previous["started_on"], ended_on=previous["ended_on"])
                    record = self.current()
                    detail = self.case["events"][0]["detail"]
                    seen = self.visit(detail["visit"])
                    days = detail["remaining_days"]

                    request = self.observe(record, seen, 0, False, days)
                    self.outside("supply-observation.save", request)
                    saved = self.post(self.clerk, "supply-observation.save", request)["record"]
                    self.assertEqual((saved["recorded_by"], saved["confirmed_by"]), (self.clerk, None))
                    held = self.source(self.clerk)
                    self.assertNotIn("observed", held)
                    self.assert_reads_stay_in_scope("expected-next", {"patient_id": self.pid})

                    confirm = self.observe(record, seen, saved["version"], True, days)
                    self.refused("pharmacist_required", self.clerk, "supply-observation.save", confirm)
                    self.outside("supply-observation.save", confirm)
                    confirmed = self.post(self.pharmacist, "supply-observation.save", confirm)["record"]
                    self.assertEqual((confirmed["recorded_by"], confirmed["confirmed_by"]),
                                     (self.clerk, self.pharmacist))
                    observed = self.source(self.pharmacist)["observed"]
                    self.assertEqual(observed["dates"], {"next": facts["next"], "runout": facts["next"]})

                    adjust = self.adjustment(record, facts["next"], observed)
                    self.refused("pharmacist_required", self.clerk, "supply.adjust", adjust)
                    self.outside("supply.adjust", adjust)

                    # 事務の数え直しは未確認になり、前の確認を引き継がない。古い画面の確定も通らない。
                    recount = self.observe(record, seen, confirmed["version"], False, days - 1)
                    again = self.post(self.clerk, "supply-observation.save", recount)["record"]
                    self.assertEqual((again["recorded_by"], again["confirmed_by"]), (self.clerk, None))
                    current = self.source(self.pharmacist)
                    self.assertNotIn("observed", current)
                    self.assertEqual(current["dates"], held["dates"])
                    stale = self.refused("invalid_fields", self.pharmacist, "supply.adjust", adjust)
                    self.assertEqual(stale.fields, ["observation_id"])

                    final = self.post(self.pharmacist, "supply-observation.save",
                                      self.observe(record, seen, again["version"], True, days))["record"]
                    observed = self.source(self.pharmacist)["observed"]
                    self.assertEqual(observed["version"], final["version"])
                    adjusted = self.post(self.pharmacist, "supply.adjust",
                                         self.adjustment(record, facts["next"], observed))["record"]
                    clear = {"id": adjusted["adjustment_id"], "expected_version": adjusted["version"]}
                    self.refused("pharmacist_required", self.clerk, "supply.clear", clear)
                    self.outside("supply.clear", clear)
                    self.post(self.pharmacist, "supply.clear", clear)
                    self.assertEqual(self.source(self.pharmacist)["dates"], held["dates"])

    def test_b04_a_clerk_recount_invalidates_the_pharmacists_earlier_preview(self):
        self.prepare("B04")
        record = self.current()
        first, later = (event["detail"] for event in self.case["events"])
        used = self.case["entry"]["used_quantity"]
        seen = self.visit(first["visit"])
        old = self.save(self.clerk, first["quantity"], seen)
        stale = self.use_body(old, record, used_quantity=used)
        self.assertEqual(self.post(self.pharmacist, "residual.preview", stale)["plan"]["used_quantity"], used)

        new = self.save(self.clerk, later["quantity"], seen, old=old)
        second = kit.staff(self.db, self.pharmacist, name="合成 交代薬剤師",
                           codes=("pharmacy.pharmacist",))["staff_id"]
        for staff in (self.pharmacist, second):
            self.refused("version_conflict", staff, "residual.use", stale)
        request = self.use_body(new, record, used_quantity=used)
        self.refused("pharmacist_required", self.clerk, "residual.use", request)
        self.outside("residual.use", request)
        after = self.post(second, "residual.use", request)["record"]
        self.assertEqual((after["remaining"], self.use_count()), (later["quantity"] - used, 1))

        cancel = {"item_key": after["item_key"], "expected_version": after["version"],
                  "prescription": record["prescription_id"], "reason": "合成の取消"}
        self.refused("pharmacist_required", self.clerk, "residual.cancel-use", cancel)
        self.outside("residual.cancel-use", cancel)
        # 使用中の記録は役割によらず書き換えられない。取消の後は事務も訂正できる。
        for staff in (self.clerk, self.pharmacist):
            self.refused("bad_transition", staff, "residual.save",
                         self.count(later["quantity"], seen, old=after))
        restored = self.post(self.pharmacist, "residual.cancel-use", cancel)["record"]
        self.assertEqual(self.use_count(), 0)
        fixed = self.save(self.clerk, later["quantity"], seen, old=restored, note="合成の追記")
        self.assertEqual((fixed["quantity"], fixed["note"]), (later["quantity"], "合成の追記"))

    def test_b05_clerk_moves_the_same_bag_between_storage_places(self):
        self.prepare("B05")
        self.current()
        located, moved = (event["detail"] for event in self.case["events"])
        stock, = self.case["stock"]
        seen = self.visit(self.case["entry"]["issued_on"])
        row = self.save(self.clerk, stock["amount"], seen, unit=stock["unit"], storage=located["location"])
        move = self.count(stock["amount"], seen, unit=stock["unit"], old=row, storage=moved["location"])
        self.outside("residual.save", move)
        self.refused("residual_duplicate", self.clerk, "residual.save",
                     self.count(stock["amount"], seen, unit=stock["unit"], storage=moved["location"]))
        after = self.post(self.clerk, "residual.save", move)["record"]
        self.assertEqual((after["item_key"], after["storage"]), (row["item_key"], stock["location"]))
        for staff in (self.pharmacist, self.clerk):
            shown, = self.items(staff)
            self.assertEqual((shown["item_key"], shown["quantity"], shown["storage"]),
                             (row["item_key"], stock["amount"], stock["location"]))
        # 移動前の画面からの訂正は、職員が替わっても通らない。
        self.refused("version_conflict", self.pharmacist, "residual.save", move)

    def test_b06_unidentified_stock_can_be_recorded_but_not_converted_from_days(self):
        self.prepare("B06")
        record = self.current()
        brought = self.case["events"][0]["detail"]
        stock, = self.case["stock"]
        seen = self.visit(self.case["entry"]["issued_on"])
        unknown = {"code_system": "", "drug_code": ""}
        for staff in (self.clerk, self.pharmacist):
            self.refused("invalid_fields", staff, "residual.save",
                         self.count(stock["amount"], seen, unit=brought["unit"], **unknown))
        row = self.save(self.clerk, stock["amount"], seen, **unknown)
        self.refused("residual_days_unavailable", self.pharmacist, "residual.use",
                     self.use_body(row, record, days=1))
        # 数量を明示した使用が事務には通らないことまでを見る。薬剤師の扱いは既存の残薬使用の試験が持つ。
        self.refused("pharmacist_required", self.clerk, "residual.use", self.use_body(row, record, used_quantity=1))
        self.assertEqual(self.use_count(), 0)
        shown, = self.items()
        self.assertEqual((shown["quantity"], shown["uses"]), (stock["amount"], []))
