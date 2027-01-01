"""#1735 B01〜B06 の手持ちの操作を、常駐画面の職員セッションで事務と薬剤師に分けて通す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
処方と訪問は内部の関数で用意する(準備)。要求の本文は `test_pharmacy_staff_supply_b` と同じ組立てを使う。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_links
import homecare_testkit as kit
import rx_timeline_cases as catalog
import test_pharmacy_staff_mixed_registration as flow
import test_pharmacy_staff_supply_b as direct
from test_pharmacy_medication_changes import _world
from test_pharmacy_regular_history import _Routes

ROOM, OTHER_ROOM = 11, 12


class SupplyStaffRequests(TestCase):
    # 要求の送信と「拒否は台帳のどの表も変えない」の照合。
    call = flow.StaffMixedRegistration.call
    ledger = flow.StaffMixedRegistration.ledger
    refused = flow.StaffMixedRegistration.refused
    # 合成の処方と要求の本文。
    prescribe = direct.StaffSupplyB.prescribe
    current = direct.StaffSupplyB.current
    visit = direct.StaffSupplyB.visit
    count = direct.StaffSupplyB.count
    use_body = direct.StaffSupplyB.use_body
    observe = direct.StaffSupplyB.observe
    adjustment = direct.StaffSupplyB.adjustment

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))

    def prepare(self, case_id, variant=None):
        temp = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(temp) / "synthetic.db")))
        self.w = self.enterContext(_world(self.db))
        self.pharmacist, self.pid = self.w.actor, self.w.pid
        homecare_links.link(self.db, self.pid, ROOM, actor=self.pharmacist)
        clerk = kit.staff(self.db, self.pharmacist)["staff_id"]
        self.screens = {"薬剤師": _Routes(self.db, self.pharmacist, self.pid),
                        "事務": _Routes(self.db, clerk, self.pid)}
        for screen in self.screens.values():
            screen.server.allowed = {ROOM}
        self.ids = {"薬剤師": self.pharmacist, "事務": clerk}
        self.case = catalog.replay(case_id, variant)

    def record(self, role, op, body):
        return self.call(role, op, body)["record"]

    def read(self, role, path):
        """読取り。台帳のどの表も変えない。"""
        before = self.ledger()
        answer = self.call(role, path)
        self.assertEqual(self.ledger(), before)
        return answer

    def source(self, role):
        found, = self.read(role, f"expected-next?patient_id={self.pid}")["correctable"]
        return found

    def items(self, role="事務"):
        return self.read(role, f"residuals?patient={self.pid}")["items"]

    def use_count(self):
        return self.db.execute("SELECT count(*) FROM pharmacy_residual_uses WHERE cancelled_at IS NULL").fetchone()[0]

    def outside(self, op, body=None):
        """担当の部屋が違う起動では、どちらの職種も読めず書けない。"""
        for role, screen in self.screens.items():
            screen.server.allowed = {OTHER_ROOM}
            self.refused(role, op, body, error="project_not_allowed")
            screen.server.allowed = {ROOM}

    def test_b01_clerk_count_keeps_the_report_apart_and_deducts_nothing(self):
        self.prepare("B01")
        record = self.current()
        report, counted = (event["detail"] for event in self.case["events"])
        self.assertEqual((report["quantity"], counted["quantity"]), (7, 5))
        seen = self.visit(self.case["entry"]["issued_on"])
        note = f"本人申告{report['quantity']}{report['unit']}"
        request = self.count(counted["quantity"], seen, note=note)
        self.outside("residual.save", request)
        row = self.record("事務", "residual.save", request)
        self.assertEqual((row["quantity"], row["note"], row["actor_staff_id"]), (5, note, self.ids["事務"]))
        # 申告の7錠は同じ訪問の別の行にできない。実測と足し合わせない。
        for role in self.screens:
            self.refused(role, "residual.save", self.count(report["quantity"], seen),
                         error="residual_duplicate", status=409)
            shown, = self.items(role)
            self.assertEqual((shown["quantity"], shown["remaining"], shown["note"], shown["uses"]), (5, 5, note, []))
        # 申告との差の2錠を、事務は使用として引けない。
        difference = self.use_body(row, record, used_quantity=report["quantity"] - counted["quantity"])
        for op in ("residual.preview", "residual.use"):
            self.refused("事務", op, difference, error="pharmacist_required")
        self.assertEqual(self.use_count(), 0)
        self.outside(f"residuals?patient={self.pid}")

        remove = {"item_key": row["item_key"], "expected_version": row["version"], "reason": "合成の誤登録"}
        self.outside("residual.remove", remove)
        self.call("事務", "residual.remove", remove)
        for role in self.screens:
            self.assertEqual(self.items(role), [])

    def test_b05_clerk_moves_one_bag_and_an_old_screen_is_refused(self):
        self.prepare("B05")
        self.current()
        located, moved = (event["detail"] for event in self.case["events"])
        stock, = self.case["stock"]
        self.assertEqual((located["location"], moved["location"], stock["amount"], stock["unit"]),
                         ("居室", "食堂", 1, "袋"))
        seen = self.visit(self.case["entry"]["issued_on"])
        row = self.record("事務", "residual.save", self.count(1, seen, unit="袋", storage="居室"))
        move = self.count(1, seen, unit="袋", old=row, storage="食堂")
        self.outside("residual.save", move)
        # 移した先を新しい行にはできない。
        for role in self.screens:
            self.refused(role, "residual.save", self.count(1, seen, unit="袋", storage="食堂"),
                         error="residual_duplicate", status=409)
        after = self.record("事務", "residual.save", move)
        self.assertEqual((after["item_key"], after["storage"]), (row["item_key"], "食堂"))
        for role in self.screens:
            shown, = self.items(role)
            self.assertEqual((shown["item_key"], shown["quantity"], shown["unit"], shown["storage"]),
                             (row["item_key"], 1, "袋", "食堂"))
            self.refused(role, "residual.save", move, error="version_conflict", status=409)

    def test_b02_b03_clerk_recount_drops_the_pharmacists_confirmation(self):
        expected = {("B02", "base"): "2027-02-08", ("B02", "other"): "2027-02-09",
                    ("B03", "base"): "2027-02-08", ("B03", "other"): "2027-01-11"}
        for (case_id, variant), day in expected.items():
            with self.subTest(case_id, variant=variant):
                self.prepare(case_id, variant)
                self.assertEqual(self.case["expected"]["facts"]["next"], day)
                previous = self.case["previous"]
                self.prescribe(previous, started_on=previous["started_on"], ended_on=previous["ended_on"])
                record = self.current()
                detail = self.case["events"][0]["detail"]
                seen, days = self.visit(detail["visit"]), detail["remaining_days"]
                calculated = self.source("薬剤師")["dates"]
                self.assertEqual((days, calculated["next"]["calculated"]), (7, "2027-02-01"))

                saved = self.record("事務", "supply-observation.save", self.observe(record, seen, 0, False, days))
                self.assertEqual((saved["recorded_by"], saved["confirmed_by"]), (self.ids["事務"], None))
                self.assertNotIn("observed", self.source("事務"))
                confirm = self.observe(record, seen, saved["version"], True, days)
                self.refused("事務", "supply-observation.save", confirm, error="pharmacist_required")
                self.outside("supply-observation.save", confirm)
                confirmed = self.record("薬剤師", "supply-observation.save", confirm)
                self.assertEqual((confirmed["recorded_by"], confirmed["confirmed_by"]),
                                 (self.ids["事務"], self.pharmacist))
                observed = self.source("薬剤師")["observed"]
                self.assertEqual(observed["dates"], {"next": day, "runout": day})

                adjust = self.adjustment(record, day, observed)
                self.refused("事務", "supply.adjust", adjust, error="pharmacist_required")
                self.outside("supply.adjust", adjust)
                adjusted = self.record("薬剤師", "supply.adjust", adjust)
                self.assertNotIn("observation_state", self.source("薬剤師")["dates"]["runout"]["correction"])

                recount = self.observe(record, seen, confirmed["version"], False, days - 1)
                again = self.record("事務", "supply-observation.save", recount)
                self.assertEqual((again["recorded_by"], again["confirmed_by"]), (self.ids["事務"], None))
                stale = self.source("薬剤師")
                self.assertNotIn("observed", stale)
                self.assertEqual(stale["waiting"]["version"], again["version"])
                # 薬剤師が保存済みの日付は消えない。数えた根拠が取り下げ状態であることを付けて残る。
                kept = stale["dates"]["runout"]["correction"]
                self.assertEqual((kept["adjusted_on"], kept["observation_state"]), (day, "withdrawn"))
                # 失効した確認を根拠にした要求は、薬剤師でも通らない。古い版の確定も通らない。
                self.assertEqual(kept["adjustment_id"], adjusted["adjustment_id"])
                self.refused("薬剤師", "supply-observation.save", confirm, error="version_conflict", status=409)
                # 調整が残る間の再保存は、根拠を見る前に「調整あり」で止まる。
                self.refused("薬剤師", "supply.adjust", adjust, error="supply_adjustment_exists", status=409)

                reconfirmed = self.record("薬剤師", "supply-observation.save",
                                          self.observe(record, seen, again["version"], True, days - 1))
                current = self.source("薬剤師")
                self.assertEqual(current["dates"]["runout"]["correction"]["observation_state"], "recounted")
                newer = current["observed"]
                self.assertNotEqual(newer["dates"]["next"], day)

                clear = {"id": adjusted["adjustment_id"], "expected_version": adjusted["version"]}
                self.refused("事務", "supply.clear", clear, error="pharmacist_required")
                self.record("薬剤師", "supply.clear", clear)
                # 確認し直した後は、古い版の根拠として止まる。
                self.refused("薬剤師", "supply.adjust", adjust, error="version_conflict", status=409)
                # もう一度事務が数え直すと、直前に確認した根拠で組んだ要求も通らない。
                pending = self.adjustment(record, newer["dates"]["next"], newer)
                self.record("事務", "supply-observation.save",
                            self.observe(record, seen, reconfirmed["version"], False, days - 2))
                self.assertNotIn("observed", self.source("薬剤師"))
                self.refused("薬剤師", "supply.adjust", pending, error="invalid_fields", fields=["observation_id"])

    def test_b04_clerk_recount_invalidates_the_pharmacists_preview(self):
        for route in ("別の行", "同じ行の訂正"):
            with self.subTest(route):
                self.prepare("B04")
                record = self.current()
                first, later = (event["detail"] for event in self.case["events"])
                used = self.case["entry"]["used_quantity"]
                self.assertEqual((first["quantity"], later["quantity"], used), (7, 4, 3))
                seen = self.visit(first["visit"])
                old = self.record("事務", "residual.save", self.count(first["quantity"], seen,
                                                                   counted_at=first["visit"] + "T09:00"))
                body = self.use_body(old, record, used_quantity=used)
                self.assertEqual(self.call("薬剤師", "residual.preview", body)["plan"]["used_quantity"], 3)

                if route == "別の行":
                    new = self.record("事務", "residual.save",
                                      self.count(later["quantity"], self.visit(first["visit"]),
                                                 counted_at=first["visit"] + "T15:00"))
                    error = "residual_recounted"
                else:
                    new = self.record("事務", "residual.save", self.count(later["quantity"], seen, old=old))
                    error = "version_conflict"
                for op in ("residual.preview", "residual.use"):
                    self.refused("薬剤師", op, body, error=error, status=409)
                    self.refused("事務", op, body, error="pharmacist_required")
                self.assertEqual(self.use_count(), 0)

                request = self.use_body(new, record, used_quantity=used)
                self.refused("事務", "residual.use", request, error="pharmacist_required")
                self.outside("residual.use", request)
                after = self.record("薬剤師", "residual.use", request)
                self.assertEqual((after["quantity"], after["remaining"], self.use_count()), (4, 1, 1))

    def test_b06_name_only_stock_takes_a_stated_quantity_but_never_a_day_estimate(self):
        self.prepare("B06")
        record = self.current()
        brought = self.case["events"][0]["detail"]
        stock, = self.case["stock"]
        self.assertEqual((brought["unit"], stock["unit"], stock["amount"]), (None, None, 3))
        seen = self.visit(self.case["entry"]["issued_on"])
        unknown = {"code_system": "", "drug_code": ""}
        for role in self.screens:
            self.refused(role, "residual.save", self.count(stock["amount"], seen, unit=brought["unit"], **unknown),
                         error="invalid_fields", fields=["quantity", "unit"])
        self.assertEqual(self.items(), [])
        # ここからの単位「錠」は正解表にはない。現物を確かめた職員が単位を申告した場合として通す。
        row = self.record("事務", "residual.save", self.count(stock["amount"], seen, unit="錠", **unknown))

        # 日数からの推定。
        by_days = self.use_body(row, record, days=1)
        for op in ("residual.preview", "residual.use"):
            self.refused("薬剤師", op, by_days, error="residual_days_unavailable", status=409)
            self.refused("事務", op, by_days, error="pharmacist_required")
        self.assertEqual(self.use_count(), 0)

        # 数量を明示した操作。名称だけの一致でも、薬剤師は指定した数量を使用できる。
        by_quantity = self.use_body(row, record, used_quantity=1)
        for op in ("residual.preview", "residual.use"):
            self.refused("事務", op, by_quantity, error="pharmacist_required")
        self.outside("residual.use", by_quantity)
        before = self.ledger()
        plan = self.call("薬剤師", "residual.preview", by_quantity)["plan"]
        self.assertEqual(self.ledger(), before)
        self.assertEqual(plan["used_quantity"], 1)
        after = self.record("薬剤師", "residual.use", by_quantity)
        self.assertEqual((after["quantity"], after["remaining"], after["unit"], self.use_count()), (3, 2, "錠", 1))
        for role in self.screens:
            shown, = self.items(role)
            self.assertEqual((shown["quantity"], shown["remaining"], len(shown["uses"])), (3, 2, 1))
