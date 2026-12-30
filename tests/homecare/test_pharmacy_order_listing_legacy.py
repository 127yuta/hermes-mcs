"""#1819 処方せんQR由来の指図を、紙の指紋を含まない旧形式で着手した履歴の一覧。すべて合成。

旧形式は 8544815597 より前の content_digest。処方の読取り・登録・着手・訂正は現行の公開経路を通す。
"""
from dataclasses import replace
import hashlib
import json
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
import homecare_visits
from local_chat_homecare import _read_params
import pharmacy_dispensing as dispensing
import pharmacy_episodes
import pharmacy_prescriptions as prescriptions
from rx_separate_testkit import separate_decision
from test_pharmacy_bulk_reads import measure, processing
from test_pharmacy_medication_changes import _World
import test_pharmacy_paper_trace as trace

DAY = "2027-01-04"
NAMES = ("合成 花子", "合成 甲", "合成 乙", "合成 丙", "合成 丁", "合成 戊")


def legacy_digest(rx):
    """紙の work_digest を加える前の指紋。当時の処方には薬の変更指示の欄もない。"""
    content = [rx[key] for key in ("issued_on", "prescription_kind", "institution", "department",
                                   "prescriber", "lines", "prep_groups", "mixes")]
    if rx.get("instructions"):
        content.append(rx["instructions"])
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def packing_items(row):
    """作業時の一包化指示と現行の指示を、薬の行どうしで照合した結果。"""
    return [(item["status"], item["changed_axes"]) for item in row["instruction_summary"]["items"]
            if item["kind"] == "packing"]


class LegacyOrderListing(TestCase):
    def open(self):
        """合成QRの読取りが使える空の一時DB。QRの準備は paper_trace の試験と同じ。"""
        self.paper = trace.TestPaperTrace("scan")
        self.paper.setUp()
        self.addCleanup(self.paper.doCleanups)
        self.db, self.actor = self.paper.db, self.paper.actor
        self.w = _World(self.db, staff_and_patient=(self.actor, self.paper.pid))
        self.seed = self.paper.cases["paper"]
        self.names = {self.paper.pid: NAMES[0]}

    def new_patient(self):
        """QRの氏名と照合できる別の合成患者。同じ氏名と生年月日の2人は読取りが区別できない。"""
        name = NAMES[len(self.names)]
        patient = kit.patient(self.db, self.actor, name=name, birth_date="1955-01-01")["patient_id"]
        self.names[patient] = name
        return patient

    def read(self, route, query):
        before = self.db.total_changes
        result = homecare_api.read(
            self.db, route, _read_params(route, query), registry=kit.REGISTRY, allowed=None,
            actor_context={"auth_method": "session", "resident": True, "staff_id": self.actor})
        self.assertEqual(self.db.total_changes, before)
        return result

    def row(self, order_id):
        return self.read("pharmacy/dispensing.order", f"id={order_id}")["record"]

    def register(self, patient, day=17):
        """QRを読み、一包化の指示を付けて登録する。指図は登録でできる。"""
        self.paper.pid = self.w.pid = patient
        (data, _), = self.seed.symbols
        data = data.replace(NAMES[0].encode("shift_jis"), self.names[patient].encode("shift_jis"))
        data = data.replace(b"51,5081217", f"51,50812{day}".encode())
        self.paper.cases["paper"] = replace(self.seed, symbols=((data, None),))
        body = self.paper.request(prescription_kind="regular", prep_groups=[], mixes=[],
                                  instructions=[trace._packing("one_pack")])
        preview = self.paper.write("preview", body)
        approval = (separate_decision(preview) if "registration" in preview
                    else {"expected_digest": preview["digest"]})
        rx = self.paper.save(body, **approval)
        self.assertTrue(rx["paper_origin"]["work_digest"])
        order_id, = [row[0] for row in self.db.execute(
            "SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?", (rx["prescription_id"],))]
        return {"patient": patient, "rx": rx, "values": body["values"], "id": order_id}

    def schedule(self, order_id, patient):
        visit = homecare_visits.create(self.db, kit.REGISTRY, {
            "patient_id": patient, "staff_id": self.actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=self.actor)
        episode = pharmacy_episodes.create_episode(self.db, {"visit_id": visit["visit_id"]}, actor=self.actor)
        self.w.write("dispensing.schedule", {"id": order_id, "expected_version": self.row(order_id)["version"],
                                             "episode_id": episode["episode_id"], "due_on": DAY})
        return visit["visit_id"]

    def start(self, order_id, *, legacy, digest=None):
        row = self.row(order_id)
        digest = digest or (legacy_digest if legacy else dispensing.content_digest)
        with patch.object(dispensing, "content_digest", digest):
            self.w.write("dispensing.step", {"id": order_id, "expected_version": row["version"],
                                             "step": row["step"], "action": "start"})

    def correct(self, order, rx, instructions):
        values = {key: value for key, value in order["values"].items() if key != "patient_id"}
        return self.paper.save({"id": rx["prescription_id"], "expected_version": rx["version"],
                                "values": {**values, "instructions": instructions}})

    def populate(self, count, *, legacy, same_patient=False):
        self.open()
        orders = []
        first = self.paper.pid
        for n in range(count):
            patient = first if same_patient or not n else self.new_patient()
            order = self.register(patient, day=17 - n if same_patient else 17)
            order["visit"] = self.schedule(order["id"], patient)
            self.start(order["id"], legacy=legacy)
            order["current"] = self.correct(order, order["rx"], [])
            orders.append(order)
        return orders

    def listing(self, orders):
        visits = "visit_ids=" + ",".join(str(order["visit"]) for order in orders)
        board, counts, changes = measure(self.db, lambda: self.read("pharmacy/dispensing.board", ""))
        grouped, grouped_counts, grouped_changes = measure(
            self.db, lambda: self.read("pharmacy/dispensing.by-visits", visits))
        self.assertEqual((counts["write"], grouped_counts["write"], changes, grouped_changes), (0, 0, 0, 0))
        return ({row["order_id"]: row for row in board["items"]},
                {row["order_id"]: row for rows in grouped["visits"].values() for row in rows},
                (counts["select"], grouped_counts["select"]))

    def check_rows(self, orders, board, grouped, *, legacy):
        self.assertEqual(set(board), {order["id"] for order in orders})
        self.assertEqual(set(grouped), set(board))
        for order in orders:
            row, rx = board[order["id"]], order["current"]
            self.assertEqual((row["patient_id"], row["prescription_id"]), (order["patient"], rx["prescription_id"]))
            self.assertEqual((row["content_version"], row["current_version"]), (order["rx"]["version"], rx["version"]))
            self.assertEqual(row["content_digest"] == legacy_digest(order["rx"]), legacy)
            self.assertEqual(row["current_digest"], dispensing.content_digest(rx))
            self.assertEqual((row["changed"], row["stale"], row["ready"]), (True, True, False))
            self.assertEqual({**row, "status": "changed"}, grouped[order["id"]])
            self.assertFalse({"pharmacist_diff", "events", "workers", "lines", "paper_origin", "snapshot"} & set(row))

    def test_legacy_paper_history_lists_the_same_summary_without_per_order_queries(self):
        summaries, measured = {}, {}
        for legacy in (False, True):
            for count, same_patient in ((1, False), (6, False), (6, True)):
                with self.subTest(legacy=legacy, count=count, same_patient=same_patient):
                    orders = self.populate(count, legacy=legacy, same_patient=same_patient)
                    board, grouped, measured[legacy, count, same_patient] = self.listing(orders)
                    self.check_rows(orders, board, grouped, legacy=legacy)
                    row = board[orders[0]["id"]]
                    summaries[legacy, count, same_patient] = (row["instruction_summary"],
                                                              row["required_detail_sections"])
                    print(f"指図一覧 {'旧形式' if legacy else '現行'}指紋 指図{count} "
                          f"{'同一患者' if same_patient else '別患者'}: board {measured[legacy, count, same_patient][0]}件 "
                          f"by-visits {measured[legacy, count, same_patient][1]}件")
        # 旧形式でも作業時の版の指示を読めるので、要約は現行指紋の履歴と同じ。
        for count, same_patient in ((1, False), (6, False), (6, True)):
            self.assertEqual(summaries[True, count, same_patient], summaries[False, count, same_patient])
        for legacy in (False, True):
            counts = {key: value for key, value in measured.items() if key[0] is legacy}
            self.assertEqual(len(set(counts.values())), 1, f"指図の数で照会が増える: {counts}")

    def test_two_legacy_work_versions_of_one_prescription_keep_their_own_history(self):
        self.open()
        order = self.register(self.paper.pid)
        first_visit = self.schedule(order["id"], order["patient"])
        self.start(order["id"], legacy=True)
        second_rx = self.correct(order, order["rx"], [processing(1, confirmed=False)])
        second = self.w.write("dispensing.create", {"prescription": second_rx["prescription_id"],
                                                    "expected_version": second_rx["version"], "kind": "partial"})["record"]
        second_visit = self.schedule(second["order_id"], order["patient"])
        self.start(second["order_id"], legacy=True)
        other = self.register(self.new_patient())
        other["visit"] = self.schedule(other["id"], other["patient"])
        self.start(other["id"], legacy=True)
        current = self.correct(order, second_rx, [])
        self.correct(other, other["rx"], [])

        visits = [{"visit": visit} for visit in (first_visit, second_visit, other["visit"])]
        board, grouped, _ = self.listing(visits)
        self.assertEqual(set(board), {order["id"], second["order_id"], other["id"]})
        self.assertEqual([board[key]["content_version"] for key in (order["id"], second["order_id"])],
                         [order["rx"]["version"], second_rx["version"]])
        for key in (order["id"], second["order_id"]):
            self.assertEqual((board[key]["current_version"], board[key]["changed"]), (current["version"], True))
        # 作業時の指示が一包化の指図と粉砕の指図で、外した指示の要約は異なる。取り違えも欠落もしない。
        first, later = board[order["id"]]["instruction_summary"], board[second["order_id"]]["instruction_summary"]
        self.assertNotEqual(first, later)
        self.assertEqual(first, board[other["id"]]["instruction_summary"])
        with patch.object(dispensing, "_prior_instructions", return_value={}):
            blind, _, _ = self.listing(visits)
        for key in board:
            self.assertNotEqual(blind[key]["instruction_summary"], board[key]["instruction_summary"])

    def corrected_after_start(self, order, *, legacy, digest=None):
        """着手してから、同じ薬の行の指示を一包化から別包へ訂正する。"""
        order["visit"] = self.schedule(order["id"], order["patient"])
        self.start(order["id"], legacy=legacy, digest=digest)
        self.correct(order, order["rx"], [trace._packing("separate")])
        return order

    def test_only_a_provable_work_version_compares_its_drug_rows(self):
        """作業版を証明できた指図だけが薬の行で照合できる。証明できない指図が同じ一覧にあっても変わらない。"""
        write_audit = prescriptions.audit

        def partial_audit(db, actor, kind, key, before, after):
            if kind == "pharmacy.prescription.create":
                after = {name: value for name, value in after.items() if name != "prescriber"}
            write_audit(db, actor, kind, key, before, after)

        selects = {}
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                self.open()
                proven = self.corrected_after_start(self.register(self.paper.pid), legacy=legacy)

                # 作業版の監査が2件あり、どちらで着手したか決められない。監査は追記だけができる。
                ambiguous = self.corrected_after_start(self.register(self.new_patient()), legacy=legacy)
                self.assertEqual(self.db.execute(
                    "INSERT INTO audit_events(at,actor_staff_id,kind,entity_id,before_json,after_json) "
                    "SELECT at,actor_staff_id,kind,entity_id,before_json,after_json FROM audit_events "
                    "WHERE kind='pharmacy.prescription.create' AND entity_id=?",
                    (ambiguous["rx"]["prescription_id"],)).rowcount, 1)
                self.db.commit()

                # 当時の監査に項目が欠けていて、指紋を計算できない。
                with patch.object(prescriptions, "audit", partial_audit):
                    partial = self.register(self.new_patient())
                self.corrected_after_start(partial, legacy=legacy)

                # 指図の指紋が、作業版の監査とは別の内容を指す。
                base = legacy_digest if legacy else dispensing.content_digest
                mismatched = self.corrected_after_start(
                    self.register(self.new_patient()), legacy=legacy,
                    digest=lambda rx: base({**rx, "prescriber": "合成 別医師"}))

                broken = (ambiguous, partial, mismatched)
                board, grouped, selects[legacy] = self.listing([proven, *broken])
                self.assertEqual(packing_items(board[proven["id"]]), [("different", ["method"])])
                self.assertTrue(board[proven["id"]]["instruction_summary"]["changed"])
                for order in broken:
                    self.assertEqual(packing_items(board[order["id"]]), [("uncomparable", [])] * 2)
                    self.assertFalse(board[order["id"]]["instruction_summary"]["changed"])
                for key, row in board.items():
                    self.assertTrue(row["changed"])
                    self.assertEqual(row["instruction_summary"], grouped[key]["instruction_summary"])
                print(f"指図一覧 証明可1・不可3 {'旧形式' if legacy else '現行'}指紋: "
                      f"board {selects[legacy][0]}件 by-visits {selects[legacy][1]}件")

    def test_each_legacy_order_compares_against_its_own_drug_rows(self):
        """同じ処方を一包化の版と別包の版で着手し、現行は一包化に粉砕の指示を足した版。"""
        rows = {}
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                self.open()
                order = self.register(self.paper.pid)
                first_visit = self.schedule(order["id"], order["patient"])
                self.start(order["id"], legacy=legacy)
                second_rx = self.correct(order, order["rx"], [trace._packing("separate")])
                second = self.w.write("dispensing.create", {
                    "prescription": second_rx["prescription_id"], "expected_version": second_rx["version"],
                    "kind": "partial"})["record"]
                second_visit = self.schedule(second["order_id"], order["patient"])
                self.start(second["order_id"], legacy=legacy)
                self.correct(order, second_rx, [trace._packing("one_pack"), processing(1, confirmed=False)])

                board, _, _ = self.listing([{"visit": first_visit}, {"visit": second_visit}])
                # 一包化で着手した指図に指示の違いは無い。別包で着手した指図だけが方法の違いになる。
                self.assertEqual(packing_items(board[order["id"]]), [])
                self.assertEqual(packing_items(board[second["order_id"]]), [("different", ["method"])])
                rows[legacy] = [board[key]["instruction_summary"] for key in (order["id"], second["order_id"])]
        self.assertEqual(rows[True], rows[False])
