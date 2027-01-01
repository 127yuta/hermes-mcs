"""#1735 C06/L06 を、常駐画面の薬剤師と事務の職員セッションから公開の要求経路で通す。すべて合成の一時DB。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
C06 の処方は内部 API で用意する(準備)。L06 では登録後の応答本文の送信時に切断する。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import rx_timeline_cases as catalog
from rx_testkit import line
import test_pharmacy_staff_mixed_registration as staff
from test_pharmacy_medication_changes import _world
from test_pharmacy_regular_history import _Routes

CODES = {"A": "690000001", "Z": "690000791"}
Z_STOCK = 5  # 対象外の Z の手持ち。正解表にはない合成値。


class StaffRequestsC06L06(TestCase):
    call = staff.StaffMixedRegistration.call
    ledger = staff.StaffMixedRegistration.ledger
    refused = staff.StaffMixedRegistration.refused
    unchanged = staff.StaffMixedRegistration.unchanged
    orders = staff.StaffMixedRegistration.orders
    order = staff.StaffMixedRegistration.order

    def prepare(self, case_id):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        temp = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(temp) / "c06_l06.db")))
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        self.screens = {"薬剤師": _Routes(self.db, self.w.actor, self.w.pid),
                        "事務": _Routes(self.db, self.clerk, self.w.pid)}
        self.case = catalog.replay(case_id)

    def lines(self, **period):
        return [line(item["name"], rp, amount=item.get("daily", "1"), unit=item.get("unit", "錠"),
                     drug_code=CODES[key], days=item.get("days", 28), **period)
                for rp, (key, item) in enumerate(self.case["lines"].items(), 1)]

    # ---- C06 ----
    def count(self, role, rx, key, quantity, unit):
        name = self.case["lines"][key]["name"]
        return self.call(role, "residual.save", {"values": {
            "patient_id": self.w.pid, "drug_name": name, "quantity": quantity, "unit": unit, "reuse": True,
            "code_system": "mhlw_medicine", "drug_code": CODES[key]}})["record"]

    def residual(self, role, item_key):
        """残薬の一覧の1行。"""
        items = self.unchanged(role, f"residuals?patient={self.w.pid}")["items"]
        row, = [item for item in items if item["item_key"] == item_key]
        return row

    def evidence(self, role, rx):
        """処方に照らした薬ごとの残数と、使えない理由。"""
        path = f"residuals?patient={self.w.pid}&part=evidence&prescription={rx['prescription_id']}"
        counts = self.unchanged(role, path)["counts"]
        return {row["item_key"]: (row["remaining"], row["reasons"]) for row in counts}

    def test_c06_clerk_takes_back_only_after_the_use_is_cancelled_and_nothing_is_restored(self):
        self.prepare("C06")
        stock, = self.case["stock"]
        used = self.case["previous"]["used"]["quantity"]
        self.assertEqual((stock["amount"], used), (7, 7))
        rx = self.w.create("2027-01-04", self.lines(started_on="2027-01-04"))
        a = self.count("事務", rx, "A", stock["amount"], stock["unit"])
        z = self.count("事務", rx, "Z", Z_STOCK, stock["unit"])
        z_rows = {role: self.residual(role, z["item_key"]) for role in self.screens}

        def target(row):
            return {"item_key": row["item_key"], "expected_version": row["version"],
                    "prescription": rx["prescription_id"]}

        def use(row):
            return dict(target(row), prescription_version=rx["version"], line_no=1, used_quantity=used)

        collected = self.case["events"][1]

        def take_back(row):
            return {"item_key": row["item_key"], "expected_version": row["version"], "values": {
                "taken_at": collected["effective"], "taken_by": self.clerk,
                "taken_quantity": collected["detail"]["quantity"], "disposition": "kept_at_office",
                "disposition_to": "合成薬局"}}

        in_use = self.call("薬剤師", "residual.use", use(a))["record"]
        self.assertEqual(in_use["remaining"], 0)
        self.refused("事務", "residual.take-back", take_back(in_use), error="bad_transition", status=409)

        cancel = dict(target(in_use), reason="合成の取消")
        self.refused("事務", "residual.cancel-use", cancel, error="pharmacist_required")
        cancelled = self.call("薬剤師", "residual.cancel-use", cancel)["record"]
        self.assertEqual(cancelled["remaining"], stock["amount"])

        request = take_back(cancelled)
        taken = self.call("事務", "residual.take-back", request)["record"]
        self.assertEqual((taken["taken_quantity"], taken["taken_by"], taken["actor_staff_id"]),
                         (used, self.clerk, self.clerk))
        # 同じ回収要求の再送は旧版として拒否し、何も書かない。
        for role in self.screens:
            self.refused(role, "residual.take-back", request, error="version_conflict", status=409)

        # 回収前の画面(使用前・使用中・取消後)からの再試算と使用は通らない。
        for before_take_back in (a, in_use, cancelled):
            for op in ("residual.preview", "residual.use"):
                self.refused("薬剤師", op, use(before_take_back), error="version_conflict", status=409)
                self.refused("事務", op, use(before_take_back), error="pharmacist_required")
        # 読み直した版でも、回収した分は使えず、取消のやり直しも回収のやり直しもできない。
        for op in ("residual.preview", "residual.use"):
            self.refused("薬剤師", op, use(taken), error="bad_transition", status=409)
        self.refused("薬剤師", "residual.cancel-use", dict(target(taken), reason="合成の再取消"),
                     error="bad_transition", status=409)
        for role in self.screens:
            self.refused(role, "residual.take-back", take_back(taken), error="bad_transition", status=409)

        for role in self.screens:
            with self.subTest(role=role):
                row = self.residual(role, a["item_key"])
                self.assertEqual((row["remaining"], row["taken_quantity"], row["taken_at"], row["version"]),
                                 (0, used, collected["effective"], taken["version"]))
                self.assertEqual([u["cancelled_at"] is None for u in row["uses"]], [False])
                self.assertEqual(self.evidence(role, rx),
                                 {a["item_key"]: (0, ["taken_back"]), z["item_key"]: (Z_STOCK, [])})
                previsit = self.unchanged(role, f"residuals?patient={self.w.pid}&part=previsit")["items"]
                self.assertEqual([(item["item_key"], item["quantity"]) for item in previsit],
                                 [(z["item_key"], Z_STOCK)])
                self.assertEqual(self.residual(role, z["item_key"]), z_rows[role])

    # ---- L06 ----
    def test_l06_resend_after_a_pharmacist_confirms_the_periods_conflicts_and_writes_nothing(self):
        self.enterContext(patch("time.time", return_value=1799024400.0))  # 2027-01-04 10:00 JST
        self.prepare("L06")
        values = self.w.values("2027-01-04", self.lines(started_on="2027-01-04"))
        preview = self.call("事務", "prescription.preview", {"values": values})
        request = {"values": values, "expected_digest": preview["digest"],
                   "request_key": f"{int(time.time() * 1000)}-synthetic-staff-l06"}
        self.screens["事務"].request("prescription.create", request, drop_response=True)

        def saved(role):
            record, = self.unchanged(role, f"prescriptions?patient={self.w.pid}")["items"]
            return record

        registered = saved("薬剤師")
        self.assertIsNone(registered["period_confirmed_at"])
        before = self.ledger()
        replay = self.call("事務", "prescription.create", request)["record"]
        self.assertEqual(replay["prescription_id"], registered["prescription_id"])
        self.assertEqual(self.ledger(), before)
        confirmed = self.call("薬剤師", "prescription.confirm-periods", {
            "id": registered["prescription_id"], "expected_version": registered["version"]})["record"]
        self.assertEqual((confirmed["period_confirmed_by"], confirmed["version"]),
                         (self.w.actor, registered["version"] + 1))

        for _ in range(self.case["events"][1]["detail"]["count"]):
            before = self.ledger()
            answer = self.call("事務", "prescription.create", request, status=409)
            self.assertEqual(answer, {"error": "version_conflict"})
            self.assertEqual(self.ledger(), before)

        (order_id, kind), = self.orders(confirmed)
        self.assertEqual(kind, "regular")
        for table in ("pharmacy_prescriptions", "pharmacy_dispensing_orders", "write_requests"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1, table)
        for role in self.screens:
            with self.subTest(role=role):
                record = saved(role)
                self.assertEqual(
                    (record["prescription_id"], record["version"], record["period_confirmed_by"]),
                    (confirmed["prescription_id"], confirmed["version"], self.w.actor))
                self.assertEqual([(item["drug_name"], item["started_on"]) for item in record["lines"]],
                                 [(item["name"], "2027-01-04") for item in self.case["lines"].values()])
                order = self.order(role, order_id)
                self.assertEqual((order["order_id"], order["prescription_id"]),
                                 (order_id, confirmed["prescription_id"]))
