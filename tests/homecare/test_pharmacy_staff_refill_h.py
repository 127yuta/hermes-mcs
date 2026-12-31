"""#1735 H01〜H06 を、常駐版の職員セッション(事務・薬剤師)の要求処理で通す。すべて合成。

事務が受け付けて原本を登録し、薬剤師が同じ記録を読み直す。HTTPハンドラをソケットなしで呼び、処方せんQRの
画像解読だけを差し替える。実画面・認証基盤は通さない。職員・患者・薬局設定・H06の訪問の準備は非HTTP。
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
import local_chat_qr
import pharmacy_copy
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_timeline_cases as catalog
import test_pharmacy_fill_timeline_h as direct
import test_pharmacy_staff_reconciliation_c as staff
from rx_separate_testkit import separate_decision
from rx_testkit import line
from test_pharmacy_inquiry_source_order import _key

NEXT_DAY = "2027-02-01"


class StaffRefillH(TestCase):
    ok = staff.StaffReconciliation.ok
    ledger = staff.StaffReconciliation.ledger
    denied = staff.StaffReconciliation.denied

    def setUp(self):
        for target, name, value in ((products, "_lookup", direct.lookup),
                                    (session, "_candidate_lookup", lambda codes, names: {}),
                                    (pharmacy_copy, "generic_resolver", lambda: None)):
            self.enterContext(patch.object(target, name, value))
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch.object(session, "STORE", session.Store()))

    def fresh(self):
        """ケースごとに空の台帳を使う。前のケースの処方を同日の別紙にしない。"""
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(closing(kit.connect(folder / "synthetic.db")))
        boss = kit.first_staff(self.db, admin=True)["staff_id"]
        clerk = kit.staff(self.db, boss, name="合成 事務")["staff_id"]
        self.patient = kit.patient(self.db, boss, name="合成 花子", birth_date="1955-01-01")["patient_id"]
        homecare_links.link(self.db, self.patient, 11, actor=boss)
        homecare_api.write(self.db, "settings.update", {"actor": boss, "reason": "合成試験", "changes": [
            {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
            {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}]},
            registry=kit.REGISTRY, allowed=None,
            actor_context={"staff_id": boss, "auth_method": "session", "resident": True})
        self.P, self.K = (staff.Screen(self.db, actor, self.patient) for actor in (boss, clerk))
        for screen, actor in ((self.P, boss), (self.K, clerk)):
            screen.actor = actor
            screen.server.allowed = {11}
            screen.server.access_log_dir = folder / "access"
            self.addCleanup(session.STORE.discard_staff, actor)

    # ---- 公開APIの呼出し ----
    def scan(self, screen, scenario, records):
        raw = direct.paper(scenario, records)
        with patch.object(local_chat_qr, "extract", lambda image: ([local_chat_qr.Symbol(raw, None)], 0)):
            return self.ok(screen, "prescription.scan", image=b"\xff\xd8synthetic")

    def draft_body(self, scanned, dates=None):
        draft, = scanned["drafts"]
        record = draft["record"]
        values = {key: record[key] for key in ("institution", "department", "prescriber", "issued_on")}
        values.update(patient_id=self.patient, lines=[{**row, **(dates or {})} for row in record["lines"]])
        read = {"id": draft["read_id"], "row_ids": list(range(1, len(values["lines"]) + 1)), "excluded": []}
        return {"values": values, "read": read}

    def preview(self, body):
        return self.ok(self.K, "prescription.preview", body)

    def create(self, body, decision=None):
        """事務の登録。期間の確定を同時に求める操作は拒否され、何も残らない。"""
        body = {**body, **(decision or {"expected_digest": self.preview(body)["digest"]})}
        self.denied(self.K, "prescription.create", {**body, "request_key": _key(), "confirm_periods": True},
                    "pharmacist_required")
        return self.ok(self.K, "prescription.create", {**body, "request_key": _key()})["record"]

    def confirm(self, record):
        target = {"id": record["prescription_id"], "expected_version": record["version"]}
        self.denied(self.K, "prescription.confirm-periods", target, "pharmacist_required")
        return self.ok(self.P, "prescription.confirm-periods", target)["record"]

    def read(self, screen, path):
        before = self.ledger()
        answer = self.ok(screen, f"{path}&actor={screen.actor}")
        self.assertEqual(self.ledger(), before, path)
        return answer

    def shared(self, path):
        """薬剤師の読み直しが、受け付けた事務の読取りと同じ。"""
        answer = self.read(self.P, path)
        self.assertEqual(self.read(self.K, path), answer, path)
        return answer

    def stored(self, record):
        row, = self.shared(f"prescriptions?patient={self.patient}&id={record['prescription_id']}")["items"]
        self.assertEqual(row["version"], record["version"])
        return row

    def listed(self):
        return [row["prescription_id"] for row in self.shared(f"prescriptions?patient={self.patient}")["items"]]

    def latest(self):
        choice, = self.shared(f"prescriptions?patient={self.patient}&previous=1")["previous"]
        return choice

    def correct(self, record):
        """事務が備考だけを訂正する。薬と紙の指示はそのまま返送する。"""
        target = {"id": record["prescription_id"], "expected_version": record["version"]}
        values = {**{key: record[key] for key in ("lines", "paper_origin", "instructions") if key in record},
                  "prep_groups": [], "mixes": [], "note": "合成の訂正"}
        digest = self.ok(self.K, "prescription.preview", {"values": values, **target})["digest"]
        return self.ok(self.K, "prescription.update",
                       {"values": values, "expected_digest": digest, **target})["record"]

    def previous_regular(self, scenario):
        """前回の定期(A・Z 各28日)を事務が受け付け、薬剤師が期間を確定する。"""
        before = scenario["previous"]
        paper = {"entry": {"issued_on": before["issued_on"]}, "lines": scenario["lines"]}
        record = self.create(self.draft_body(self.scan(self.K, paper, []),
                                             {"started_on": before["started_on"], "ended_on": before["ended_on"]}))
        record = self.confirm(record)
        return record, self.stored(record)

    def assert_compared(self, record, days):
        """原本のQR・原指示・保存値の日数を、行ごとに分けて薬剤師が読み直す。"""
        answer = self.shared(f"prescriptions?patient={self.patient}&part=source-comparison"
                             f"&id={record['prescription_id']}&version={record['version']}")
        self.assertEqual([{e["role"]: e["value"] for e in row["evidence"] if e["field"] == "days"}
                          for row in answer["rows"]],
                         [dict.fromkeys(("paper_qr", "original", "saved", "proposal"), value)
                          for value in days.values()])

    def assert_lines(self, record, days):
        self.assertEqual([(row["drug_code"], row["days"], row["daily_quantity"], row["usage"],
                           row.get("started_on"), row.get("ended_on")) for row in self.stored(record)["lines"]],
                         [(direct.DRUGS[key][0], value, 1.0, direct.USAGE, None, None)
                          for key, value in days.items()])

    def assert_fill(self, record, days, **terms):
        """登録直後と事務の訂正後の両方で、薬剤師が今回分の指示と日数を同じ値で読み直す。"""
        for version in (1, 2):
            if version == 2:
                record = self.correct(record)
            self.assertEqual(record["version"], version)
            self.assert_lines(record, days)
            choice = self.latest()
            self.assertEqual((choice["prescription_id"], choice["version"]), (record["prescription_id"], version))
            fill = choice["fill_basis"]
            self.assertEqual({key: fill["paper"][key] for key in terms}, terms)
            self.assertEqual([dose["days"] for dose in fill["doses"]], list(days.values()))
        return record

    # ---- H01〜H05 ----
    def test_h01_clerk_receives_the_procedure_and_pharmacist_rereads_it(self):
        for variant in ("inquire", "inform"):
            with self.subTest(variant=variant):
                self.fresh()
                scenario = catalog.replay("H01", variant)
                previous, before = self.previous_regular(scenario)
                record = self.create(self.draft_body(self.scan(self.K, scenario, scenario["entry"]["records"])))
                # 原本の差は手順の指定だけ。薬と日数は前回と同じで、前回の記録には手順を足さない。
                self.assertIsNone(before["paper_origin"]["residual_instruction"])
                self.assert_compared(record, {"A": 28, "Z": 28})
                self.assert_fill(record, {"A": 28, "Z": 28}, kind="ordinary", split=None, refill_count=None,
                                 current_fill=None, procedure=scenario["expected"]["facts"]["procedure"])
                self.assertEqual(self.stored(previous), before)
                for table in ("pharmacy_inquiries", "pharmacy_residual_checks", "pharmacy_residual_uses"):
                    self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)

    def targets_only(self, scenario):
        """分割の指示は処方せん全体に掛かるため、対象の薬だけを今回の原本に載せる。"""
        scenario["lines"] = {key: scenario["lines"][key] for key in scenario["expected"]["targets"]}
        return scenario

    def test_h02_matching_split_gives_fourteen_days_to_both_staff(self):
        self.fresh()
        scenario = catalog.replay("H02", "matched")
        previous, before = self.previous_regular(scenario)
        self.targets_only(scenario)
        current = scenario["expected"]["facts"]["current_days"]
        body = self.draft_body(self.scan(self.K, scenario, scenario["entry"]["records"]))
        self.assertEqual([row["days"] for row in body["values"]["lines"]], [current])
        record = self.create(body)
        self.assert_compared(record, {"A": current})
        record = self.assert_fill(record, {"A": current}, kind="split",
                                  split={"current": 1, "total": 3}, procedure=None, refill_count=None,
                                  current_fill=None)
        self.assertEqual(self.latest()["fill_basis"]["paper"]["portions"],
                         [{"rp_no": 1, "positions": [1], "current": current,
                           "total": scenario["entry"]["prescribed_days"], "unit": "日分"}])
        self.assertEqual(self.stored(previous), before)
        self.assertEqual(self.listed(), [record["prescription_id"], previous["prescription_id"]])

    def test_h02_conflicting_split_is_held_for_both_staff(self):
        self.fresh()
        scenario = catalog.replay("H02", "conflict")
        previous, before = self.previous_regular(scenario)
        self.targets_only(scenario)
        ledger = self.ledger()
        for screen in (self.K, self.P):
            scanned = self.scan(screen, scenario, scenario["entry"]["records"])
            self.assertEqual((scanned["drafts"], scanned["reason"]), ([], "malformed"))
        self.assertEqual(self.ledger(), ledger)
        self.assertEqual(self.listed(), [previous["prescription_id"]])
        self.assertEqual(self.stored(previous), before)

    def test_h03_missing_portion_is_held_without_days(self):
        self.fresh()
        scenario = catalog.replay("H03")
        previous, before = self.previous_regular(scenario)
        self.targets_only(scenario)
        for screen in (self.K, self.P):
            body = self.draft_body(self.scan(screen, scenario, scenario["entry"]["records"]))
            self.assertEqual([row["days"] for row in body["values"]["lines"]], [None])
            self.denied(screen, "prescription.preview", body, "invalid_fields", fields=["lines.1.days"])
            self.denied(screen, "prescription.create",
                        {**body, "request_key": _key(), "expected_digest": "0" * 64},
                        "invalid_fields", fields=["lines.1.days"], request_key_unused=True)
        self.assertEqual(self.listed(), [previous["prescription_id"]])
        self.assertEqual(self.stored(previous), before)

    def test_h03_clerk_entered_days_keep_the_split_paper_under_review(self):
        """日数の手入力は保存値だけを埋める。原本の空欄と、今回分の区分の要確認は残る。"""
        self.fresh()
        scenario = catalog.replay("H03")
        previous, before = self.previous_regular(scenario)
        # 別処方の Z。分割の紙とは交付日を分けた通常の処方として先に登録する。
        other = {"entry": {"issued_on": "2026-12-21"},
                 "lines": {key: scenario["lines"][key] for key in scenario["expected"]["untouched"]}}
        other = self.create(self.draft_body(self.scan(self.K, other, [])))
        other_before = self.stored(other)
        self.targets_only(scenario)
        scanned = self.scan(self.K, scenario, scenario["entry"]["records"])
        blank = self.draft_body(scanned)
        self.assertEqual([row["days"] for row in blank["values"]["lines"]], [None])
        self.denied(self.K, "prescription.preview", blank, "invalid_fields", fields=["lines.1.days"])
        record = self.create(self.draft_body(scanned, {"days": 28}))
        for version in (1, 2):
            if version == 2:
                record = self.correct(record)
            with self.subTest(version=version):
                self.assertEqual(record["version"], version)
                self.assert_lines(record, {"A": 28})
                row = self.stored(record)
                self.assertEqual((row["period_confirmed_by"], row["period_confirmed_at"], row["dispensed_on"]),
                                 (None, None, None))
                self.assertEqual([item["days"] for item in row["paper_origin"]["lines"]], [None])
                self.assertTrue(row["paper_origin"]["note_divided"])
                self.assertTrue(row["three_layer"]["comparisons"]["origin_vs_registered"]["recheck_required"])
                self.assertFalse(row["three_layer"]["layers"]["dispensed"]["present"])
                compared, = self.shared(f"prescriptions?patient={self.patient}&part=source-comparison"
                                        f"&id={record['prescription_id']}&version={version}")["rows"]
                self.assertEqual({e["role"]: e["value"] for e in compared["evidence"] if e["field"] == "days"},
                                 {"paper_qr": None, "original": None, "saved": 28, "proposal": 28})
                choice = self.latest()
                self.assertEqual((choice["prescription_id"], choice["version"]),
                                 (record["prescription_id"], version))
                fill = choice["fill_basis"]
                self.assertTrue(fill["review"])
                self.assertEqual(
                    {key: fill["paper"][key] for key in ("kind", "split", "current_fill", "portions", "registered")},
                    {"kind": "split", "split": None, "current_fill": None,
                     "portions": [{"rp_no": 1, "positions": [1], "current": None, "total": None, "unit": None}],
                     "registered": [{"position": 1, "days": 28, "times": None}]})
                # 登録でできるのは指図と入力工程だけで、受付・配達・使用・照会の記録は作らない。
                self.assertEqual((fill["receipts"], fill["delivery_work"]), ([], []))
                self.assertEqual([tuple(e) for e in self.db.execute(
                    "SELECT e.step,e.action FROM pharmacy_dispensing_events e"
                    " JOIN pharmacy_dispensing_orders o USING(order_id) WHERE o.prescription_id=?",
                    (record["prescription_id"],))], [("input", "done")])
                for table in ("pharmacy_inquiries", "pharmacy_residual_checks", "pharmacy_residual_uses",
                              "pharmacy_rx_receipts", "pharmacy_work_items"):
                    self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
                self.assertEqual(self.stored(other), other_before)
                self.assertEqual(self.stored(previous), before)
                self.assertEqual(self.listed(), [record["prescription_id"], other["prescription_id"],
                                                 previous["prescription_id"]])

    def test_h04_refill_limit_is_registered_without_a_current_fill(self):
        self.fresh()
        scenario = catalog.replay("H04")
        previous, before = self.previous_regular(scenario)
        record = self.create(self.draft_body(self.scan(self.K, scenario, scenario["entry"]["records"])))
        self.assert_fill(record, {"A": 28, "Z": 28}, kind="refill", split=None, refill_count=3, procedure=None,
                         current_fill=scenario["expected"]["facts"]["current_fill"])
        self.assertTrue(self.latest()["fill_basis"]["review"])
        self.assertEqual(self.stored(previous), before)

    def test_h05_clerk_must_name_a_separate_receipt_for_the_refill_paper(self):
        self.fresh()
        scenario = catalog.replay("H05")
        previous, before = self.previous_regular(scenario)
        first = self.create(self.draft_body(self.scan(self.K, scenario, [])))
        body = self.draft_body(self.scan(self.K, scenario, scenario["entry"]["records"]))
        shown = self.preview(body)
        self.assertEqual(shown["registration"]["count"], 1)
        # 同日の先行処方があるので、別の受付という指定がなければどの確認値でも登録しない。
        for digest in (shown["digest"], separate_decision(shown)["expected_digest"]):
            self.denied(self.K, "prescription.create", {**body, "request_key": _key(), "expected_digest": digest},
                        "invalid_fields", fields=["expected_digest"], request_key_unused=True)
        second = self.create(body, separate_decision(shown))
        for version in (1, 2):
            if version == 2:
                second = self.correct(second)
            with self.subTest(version=version):
                for record in (first, second):
                    self.assert_lines(record, {"A": 28, "Z": 28})
                self.assertEqual(self.listed(), [second["prescription_id"], first["prescription_id"],
                                                 previous["prescription_id"]])
                choice = self.latest()
                self.assertEqual((choice["prescription_id"], choice["version"]),
                                 (second["prescription_id"], version))
                fill = choice["fill_basis"]
                self.assertEqual((fill["paper"]["kind"], fill["paper"]["refill_count"],
                                  fill["paper"]["current_fill"]), ("refill", 2, None))
                peer, = fill["same_day"]
                self.assertEqual((peer["prescription_id"], peer["relation"], peer["paper"]["refill_count"]),
                                 (first["prescription_id"], "different_papers", None))
        self.assertEqual(self.stored(previous), before)

    # ---- H06 ----
    def manual(self, case, issued_on, start):
        """事務の手入力。期間は薬剤師が確定する。"""
        rows = []
        for number, spec in enumerate(case["lines"].values(), 1):
            code, _ = direct.DRUGS[spec["name"][-1]]
            name = direct.PRODUCTS[code]["name"]
            rows.append(line(name, number, drug_code=code, amount=spec["daily"], unit=spec["unit"],
                             days=spec["days"], timings=spec["timings"], per_day=1, usage=direct.USAGE,
                             code="1011000400000000",
                             selection_digest=products.selection_digest("mhlw_medicine", code, direct.PRODUCTS[code]),
                             started_on=start, ended_on=prescriptions.period_end(start, spec["days"])))
        entry = case["entry"]
        values = {"patient_id": self.patient, "issued_on": issued_on, "institution": entry["institution"],
                  "department": entry["department"], "prescription_kind": "regular", "lines": rows,
                  "prep_groups": [], "mixes": []}
        return self.confirm(self.create({"values": values}))

    def work(self, work, status, reason=""):
        return self.ok(self.K, "work_item.transition", {"id": work["work_item_id"], "to_status": status,
                                                        "expected_version": work["version"],
                                                        "reason": reason})["record"]

    def test_h06_clerk_manual_entry_and_delivery_work_keep_one_course(self):
        self.fresh()
        case = catalog.replay("H06")
        before, entry = case["previous"], case["entry"]
        previous = self.manual(case, before["issued_on"], before["started_on"])
        record = self.manual(case, entry["issued_on"], entry["started_on"])
        # 訪問は在宅共通の準備(非HTTP)。分納の指図と配送作業は事務の要求で作る。
        visit = visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "staff_id": self.K.actor,
                              "kind": "pharmacy.home_visit", "visit_date": entry["issued_on"]}, actor=self.K.actor)
        episode = self.ok(self.K, "episode.create",
                          {"values": {"visit_id": visit["visit_id"]}})["record"]["episode_id"]
        self.ok(self.K, "dispensing.create", {"prescription": record["prescription_id"],
                                              "expected_version": record["version"], "episode_id": episode,
                                              "kind": "partial"})
        unchanged = {table: self.ledger()[table] for table in direct.UNCHANGED}
        works = []
        for event in case["events"]:
            values = {"episode_id": episode, "kind": "delivery", "title": "合成の配送",
                      "due_date": event["effective"][:10]}
            self.denied(self.K, "work_item.create",
                        {"values": {**values, "quantity": event["detail"]["quantity"]}},
                        "invalid_fields", fields=["values"])
            works.append(self.work(self.ok(self.K, "work_item.create", {"values": values})["record"], "done"))
        extra = self.ok(self.K, "work_item.create", {"values": values})["record"]
        extra = self.work(extra, "cancelled", "合成の重複")
        self.assertEqual({table: self.ledger()[table] for table in direct.UNCHANGED}, unchanged)

        expected = self.shared(f"expected-next?patient_id={self.patient}")["expected"]
        self.assertEqual((expected["expected"], expected["basis"]["prescription_id"], expected["basis"]["end"],
                          expected["basis"]["period_confirmed"]),
                         (NEXT_DAY, record["prescription_id"], entry["ends_on"], True))
        rows = self.shared(f"drug-timeline?patient={self.patient}&from=2026-12-01&to=2027-03-31")["timeline"]["rows"]
        span = [(previous["prescription_id"], before["started_on"], before["ended_on"]),
                (record["prescription_id"], entry["started_on"], entry["ends_on"])]
        self.assertEqual({row["drug_code"]: ([(i["prescription_id"], i["start"], i["end"]) for i in row["items"]],
                                             row["gaps"]) for row in rows},
                         {direct.DRUGS[key][0]: (span, []) for key in case["lines"]})
        choice = self.latest()
        self.assertEqual(choice["prescription_id"], record["prescription_id"])
        info = choice["fill_basis"]
        self.assertEqual([row["days"] for row in info["doses"]], [28, 28])
        self.assertEqual([(row["kind"], row["episode_id"]) for row in info["orders"]],
                         [("regular", None), ("partial", episode)])
        self.assertEqual([(w["work_item_id"], w["status"]) for w in info["delivery_work"]],
                         [(works[0]["work_item_id"], "done"), (works[1]["work_item_id"], "done"),
                          (extra["work_item_id"], "cancelled")])
        offered, = self.shared(f"prescriptions?patient={self.patient}&part=previous-regular&on={NEXT_DAY}")["items"]
        self.assertEqual((offered["prescription_id"], offered["positions"]), (record["prescription_id"], [1, 2]))
