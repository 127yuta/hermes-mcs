"""#1735 L04 の派生。事務の処方取消と復元を、薬剤師と事務の職員セッションの公開要求で確かめる。すべて合成の一時DB。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
前回処方と定期の写しは内部 API で用意する(準備)。取り消す処方は、写しの元の行 A を中止する指示を持つ別院の処方。
復元後の調剤の工程要求と、期間確定の扱いは、この試験では決めない。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import test_pharmacy_copied_stop as stopped
import test_pharmacy_staff_mixed_registration as staff
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world
from test_pharmacy_regular_history import _Routes


class StaffRestoreL04(TestCase):
    call = staff.StaffMixedRegistration.call
    ledger = staff.StaffMixedRegistration.ledger
    refused = staff.StaffMixedRegistration.refused
    unchanged = staff.StaffMixedRegistration.unchanged
    reviewed = staff.StaffMixedRegistration.reviewed
    orders = staff.StaffMixedRegistration.orders
    drugs = stopped.CopiedStop.drugs
    confirm = stopped.CopiedStop.confirm
    first = stopped.CopiedStop.first
    send = stopped.CopiedStop.send
    regular_copy = stopped.CopiedStop.regular_copy

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        self.screens = {"薬剤師": _Routes(self.db, self.w.actor, self.w.pid),
                        "事務": _Routes(self.db, self.clerk, self.w.pid)}
        self.serial = 0

    def saved(self, role, rx):
        path = f"prescriptions?patient={self.w.pid}&id={rx['prescription_id']}"
        record, = self.unchanged(role, path)["items"]
        return record

    def next_rows(self, rx):
        """指定した処方の、次回定期の行の状態。事務と薬剤師で同じことも確かめる。"""
        found = []
        for role in self.screens:
            path = f"prescriptions?patient={self.w.pid}&part=previous-regular&on={stopped.NEXT}"
            item, = [row for row in self.unchanged(role, path)["items"]
                     if row["prescription_id"] == rx["prescription_id"]]
            found.append([row["status"] for row in item["rows"]])
        self.assertEqual(found[0], found[1])
        return found[0]

    def all_orders(self):
        return [tuple(row) for row in self.db.execute(
            "SELECT order_id,prescription_id,kind FROM pharmacy_dispensing_orders ORDER BY order_id")]

    def stopping(self, old):
        """事務が中止の指示を未確認で書き写し、薬剤師が訂正で確認して期間を確定する。"""
        values = self.w.values(
            stopped.STOPPED_ON, [_drug("C", days=3, started_on=stopped.STARTS_ON)], institution="合成別院",
            changes=[_item("stop", start=stopped.STARTS_ON, previous=_ref(old))])
        self.refused("事務", "prescription.preview", {"values": values}, error="pharmacist_required")
        values["medication_changes"][0].update(confirmation="pending", pending_reason="relation")
        made = self.call("事務", "prescription.create", self.reviewed("事務", {"values": values}))["record"]

        change, = made["medication_changes"]
        confirmed = {key: value for key, value in change.items() if key != "pending_reason"}
        edit = {"id": made["prescription_id"], "expected_version": made["version"], "values": dict(
            {key: made[key] for key in ("lines", "prep_groups", "mixes")},
            medication_changes=[dict(confirmed, confirmation="confirmed")],
            medication_withdrawals=[{"number": 1, "reason": "correction"}])}
        self.refused("事務", "prescription.update", dict(edit, expected_digest="0" * 64),
                     error="pharmacist_required")
        edit["expected_digest"] = self.call("薬剤師", "prescription.preview", edit)["digest"]
        corrected = self.call("薬剤師", "prescription.update", edit)["record"]

        period = {"id": corrected["prescription_id"], "expected_version": corrected["version"]}
        self.refused("事務", "prescription.confirm-periods", period, error="pharmacist_required")
        record = self.call("薬剤師", "prescription.confirm-periods", period)["record"]
        self.assertEqual((record["period_confirmed_by"], record["medication_changes"][0]["confirmation"]),
                         (self.w.actor, "confirmed"))
        return record

    def stale_requests(self, rx):
        """取消の前の版で確認まで済ませた、訂正と前回Doの要求。"""
        # 薬剤師は画面の全項目を送り返す訂正、事務は確認済みの扱いに触れないメモだけの訂正。
        edits = {}
        for role, values in (
                ("薬剤師", {key: rx[key] for key in ("lines", "prep_groups", "mixes", "medication_changes")}),
                ("事務", {})):
            edit = {"id": rx["prescription_id"], "expected_version": rx["version"],
                    "values": dict(values, note="旧画面の合成メモ")}
            edit["expected_digest"] = self.call(role, "prescription.preview", edit)["digest"]
            edits[role] = edit
        source_id, = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                                     (rx["prescription_id"],)).fetchone()
        copy = _copy(self.w, rx, stopped.NEXT, [_drug("C", days=3)], institution="合成別院")
        copy["expected_previous_key"] = f"source:{source_id}"
        return edits, self.reviewed("事務", copy)

    def test_clerk_void_and_restore_keeps_old_screens_out_and_brings_the_stop_back(self):
        old = self.first()
        current = self.regular_copy(old, stopped.SECOND)
        self.assertEqual(self.next_rows(current), ["eligible", "eligible"])
        record = self.stopping(old)
        self.assertEqual(self.next_rows(current), ["review", "eligible"])
        edits, copy = self.stale_requests(record)
        key = record["prescription_id"]
        orders = self.all_orders()
        (order_id, kind), = self.orders(record)
        self.assertEqual((kind, len(orders)), ("regular", 3))

        voided = self.call("事務", "prescription.void", {
            "id": key, "expected_version": record["version"], "kind": "entry_error", "note": ""})["record"]
        self.assertEqual((voided["voided_by"], voided["version"]), (self.clerk, record["version"] + 1))
        self.assertEqual(self.next_rows(current), ["eligible", "eligible"])
        for role in self.screens:
            self.refused(role, "prescription.update", edits[role], error="prescription_voided")
            self.refused(role, "prescription.create", copy, error="version_conflict", status=409)

        restored = self.call("事務", "prescription.restore", {
            "id": key, "expected_version": voided["version"], "note": "合成の取消し誤り"})["record"]
        self.assertEqual((restored["voided_at"], restored["version"]), (None, voided["version"] + 1))
        self.assertEqual(self.next_rows(current), ["review", "eligible"])
        for role in self.screens:
            self.refused(role, "prescription.update", edits[role], error="version_conflict", status=409)
            self.refused(role, "prescription.create", copy, error="version_conflict", status=409)
            seen = self.saved(role, restored)
            self.assertEqual((seen["version"], seen["note"], seen["lines"], seen["medication_changes"]),
                             (restored["version"], record["note"], record["lines"], record["medication_changes"]))

        # 指図は作り直さない。取消と復元の前後で、番号・処方・種類が同じ。
        self.assertEqual(self.all_orders(), orders)
        self.assertEqual(self.orders(restored), [(order_id, "regular")])
        # 対照。同じ形の要求は、復元後の版で確認し直せば前回Doまで登録できる。
        _, fresh = self.stale_requests(restored)
        copied = self.call("事務", "prescription.create", fresh)["record"]
        self.assertEqual((copied["copied_from"], copied["entry_method"]), (key, "copy"))
        self.assertEqual(self.orders(restored), [(order_id, "regular")])
