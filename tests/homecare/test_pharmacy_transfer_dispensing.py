"""#1871 転院の記録は次回の確認専用。調剤指図と手帳の対応を「内容の変更」にしない。

公開の処方API・指図の操作・手帳の照合操作だけを使う完全合成の一時DB。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_records as records
from homecare_store import Conflict, transaction
import homecare_settings
import homecare_testkit as kit
import pharmacy_read_session as session
import rx_origin_cases as origin
from techo_testkit import encode, example, oral_rp
from test_pharmacy_medication_changes import _drug, _item, _world

ISSUED, MOVED, REDATED = "2026-12-17", "2027-02-01", "2027-04-01"


def transfer(starts_on=MOVED):
    return {"relation": "care_transfer", "position": 1, "starts_on": starts_on, "timings": [],
            "confirmation": "confirmed", "evidence": "pharmacist"}


class TransferKeepsDispensing(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "transfer.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        # 合成手帳の原本と同じ氏名・生年月日の患者。
        self.w.pid = kit.patient(self.db, self.w.actor, name="合成 花子", kana="ゴウセイ ハナコ",
                                 birth_date="1955-01-01")["patient_id"]
        self.rx = self.w.create(ISSUED, [_drug("A", 1, started_on=ISSUED), _drug("B", 2, started_on=ISSUED)])

    # ---- 公開の操作 ----
    def correct(self, rx, *items, lines=None, **fields):
        return self.w.update(rx, lines=lines or rx["lines"], prep_groups=[], mixes=[],
                             medication_changes=list(items), **fields)

    def redate(self, rx):
        return self.correct(rx, transfer(REDATED),
                            medication_withdrawals=[{"number": 1, "reason": "correction"}])

    def withdraw(self, rx):
        return self.correct(rx, medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])

    def transfer_history(self, rx):
        """追加、日付の訂正、撤回を順に保存し、それぞれの後の処方を返す。"""
        added = self.correct(rx, transfer())
        yield "追加", added
        redated = self.redate(added)
        yield "日付の訂正", redated
        yield "撤回", self.withdraw(redated)

    def order(self):
        """薬剤師が調製を始めた指図。"""
        # 登録で入力済みの指図ができている。
        key, = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders").fetchone()
        order = self.shown({"order_id": key})
        order = order.get("record", order)
        return self.step(order, "start")

    def step(self, order, action):
        return self.w.write("dispensing.step", {
            "id": order["order_id"], "expected_version": order["version"], "step": order["step"],
            "action": action})["record"]

    def shown(self, order):
        return homecare_api.read(self.db, "pharmacy/dispensing.order",
                                 {"patient": self.w.pid, "id": order["order_id"]},
                                 registry=kit.REGISTRY, allowed=None)

    def assert_order(self, order, changed, label=""):
        shown = self.shown(order)
        shown = shown.get("record", shown)
        self.assertEqual((shown["changed"], shown["stale"]), (changed, changed), f"{label}: {shown}")
        # 作業を始めた版と指紋、指図の版は処方の訂正で動かない。
        for key in ("version", "content_version", "content_digest"):
            self.assertEqual(shown[key], order[key], f"{label}: {key}")
        return shown

    # ---- 手帳の対応 ----
    def scanned_book(self):
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.w.actor, [
                {"key": key, "value": value, "expected_version": 0} for key, value in
                ((session.SETTING_ENABLED, True), (session.SETTING_CODE, "1349000001"))],
                reason="合成の理由", admin=True, resident=True)
        self.addCleanup(session.STORE.discard_staff, self.w.actor)
        rows = [*example(date="R081218")[:7], *oral_rp(1, name="合成薬A錠5mg", amount="1")]
        with patch("pharmacy_rx_products._lookup", origin.lookup):
            result = session.scan(
                self.db, kit.REGISTRY, {"patient_id": self.w.pid, "scan_id": None,
                                        "symbols": [(encode(rows), None)], "unreadable": 0},
                actor=self.w.actor, staff_id=self.w.actor, allowed=None)
        draft, = result["drafts"]
        return draft["read_id"]

    def reconcile(self, rx=None, **body):
        body = {"patient_id": self.w.pid,
                "expected_patient_version": records.get(self.db, "patient", self.w.pid)["version"], **body}
        if body["action"] == "link":
            body.update(prescription_id=rx["prescription_id"], prescription_version=rx["version"], pairs=[
                {"source_position": 1, "prescription_position": 1},
                {"prescription_position": 2, "unmatched_reason": "missing"}])
        with patch("pharmacy_rx_products._lookup", origin.lookup):
            digest = self.w.write("prescription.reconcile-preview", body)["digest"]
            self.serial = getattr(self, "serial", 0) + 1
            return self.w.write("prescription.reconcile", {
                **body, "expected_digest": digest, "request_key": f"{int(time.time() * 1000)}-synthetic-link-{self.serial:04}"})["record"]

    def linked(self):
        held = self.reconcile(action="hold", read_id=self.scanned_book())
        return self.reconcile(self.rx, action="link", read_source_id=held["read_source_id"],
                              expected_version=held["version"])

    def link_state(self, link):
        return tuple(self.db.execute("SELECT state,version FROM pharmacy_dispensing_sources WHERE read_source_id=?",
                                     (link["read_source_id"],)).fetchone())

    # ---- 転院だけの訂正 ----
    def test_started_order_is_unchanged_by_adding_redating_and_withdrawing(self):
        order = self.order()
        for label, rx in self.transfer_history(self.rx):
            with self.subTest(label):
                self.assertGreater(rx["version"], self.rx["version"])
                self.assertEqual(self.assert_order(order, False, label)["current_version"], rx["version"])
        # 調製の続きは、指図の版がそのまま使える。
        self.assertEqual((order["step"], self.step(order, "done")["step"]), ("packaging", "audit"))

    def test_order_started_on_a_marked_prescription_survives_the_withdrawal(self):
        self.rx = self.correct(self.rx, transfer())
        order = self.order()
        self.withdraw(self.rx)
        self.assert_order(order, False)

    def test_techo_link_stays_linked_through_the_same_history(self):
        link = self.linked()
        before = self.link_state(link)
        self.assertEqual(before[0], "linked")
        for label, rx in self.transfer_history(self.rx):
            with self.subTest(label):
                self.assertEqual(self.link_state(link), before, rx["version"])

    # ---- 版の照合と、転院以外の差 ----
    def test_old_prescription_version_is_still_refused(self):
        held = self.reconcile(action="hold", read_id=self.scanned_book())
        self.correct(self.rx, transfer())
        with self.assertRaises(Conflict):
            self.reconcile(self.rx, action="link", read_source_id=held["read_source_id"],
                           expected_version=held["version"])
        with self.assertRaises(Conflict):
            self.w.write("dispensing.create", {"prescription": self.rx["prescription_id"],
                                               "expected_version": self.rx["version"], "kind": "partial"})

    def other_differences(self):
        days = [dict(self.rx["lines"][0], days=21), *self.rx["lines"][1:]]
        temporary = _item(start=ISSUED, role="temporary", position=2, ends_on="2026-12-24", timings=[])
        return (("日数", dict(lines=days), ()), ("臨時の指定", {}, (temporary,)))

    def test_another_difference_with_the_transfer_still_expires_the_order_and_link(self):
        for index, label in enumerate(("日数", "臨時の指定")):
            with self.subTest(label):
                if index:
                    self.tearDownWorld()
                order, link = self.order(), self.linked()
                _, fields, items = self.other_differences()[index]
                self.correct(self.rx, transfer(), *items, **fields)
                shown = self.shown(order)
                shown = shown.get("record", shown)
                self.assertEqual((shown["changed"], shown["stale"]), (True, True), shown)
                self.assertEqual(self.link_state(link)[0], "stale")

    def tearDownWorld(self):
        self.doCleanups()
        self.setUp()
