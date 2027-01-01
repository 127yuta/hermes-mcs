"""#1735 C02・C03 に頓用、混合、注射を1種類ずつ重ね、薬剤師の変更確認を常駐画面の職員セッションで通す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
処方は手入力だけで、処方せんQR・お薬手帳QRは通さない。交付案21日を渡す公開APIはないので、そこだけは
サーバーの照合関数を読取りで呼ぶ(保存しない試算値)。重ねる薬の処方量・配合量は一度も変えない。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_links
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_reconciliation as reconciliation
import rx_timeline_cases as catalog
from rx_testkit import line
from test_pharmacy_regular_history import _Routes

ROOM = 11
DAY, END, SHORT_END = "2027-01-04", "2027-01-31", "2027-01-24"
SHORT = {"started_on": DAY, "ended_on": SHORT_END, "days": 21}
CODES = {"A": "690000001", "B": "690000002", "Z": "690000791"}


def _instruction(kind, scope, number, **value):
    return {"kind": kind, "targets": [{"scope": scope, "number": number}], "origin": {"kind": "manual"},
            "status": "confirmed", "value": value}


def _grams(amount, meaning="preparation"):
    return {"amount": str(amount), "unit": "g", "basis": "product", "meaning": meaning}


def _overlay(kind, rp_no, position):
    """重ねる行・混合・指示。``position`` は重ねる先頭の行の番号。"""
    if kind == "頓用":
        rows = [line("合成頓用薬", rp_no, form="2", times=10, total_quantity=10, total_unit="錠", drug_code="690000011", started_on=DAY)]
        item = _instruction("schedule", "line", position, pattern="prn_conditional", condition="合成の疼痛時",
                            min_interval_hours=6,
                            quantity={"amount": "1", "unit": "錠", "basis": "product", "meaning": "single"})
        return rows, [], item
    if kind == "混合":
        rows = [line("合成軟膏" + name, rp_no, form="3", amount=str(amount), unit="g", total_quantity=amount,
                     total_unit="g", mix_no=1, drug_code=f"69000002{n}",
                     started_on=DAY)
                for n, (name, amount) in enumerate((("甲", 10), ("乙", 20)), 1)]
        item = _instruction(
            "topical_mix", "mix", 1, method="compound",
            components=[{"line_no": position + n, "quantity": _grams(amount)} for n, amount in enumerate((10, 20))],
            finish_quantity=_grams(30), site={"location": "前腕"},
            containers={"count": 1, "per_container": _grams(30, "container"), "kind": "jar"})
        return rows, [{"mix_no": 1, "rp_no": rp_no, "ratio_text": "1:2", "note": "合成"}], item
    rows = [line("合成自己注射", rp_no, form="5", amount="2", unit="本", total_quantity=2, total_unit="本",
                 route="subcutaneous", drug_code="690000031", started_on=DAY)]
    item = _instruction("injection", "line", position, route="subcutaneous", technique="self_injection", device="pen",
                        dispensed_units={"count": 2, "unit": "本"})
    return rows, [], item


OVERLAYS = ("頓用", "混合", "注射")


class StaffCMixedChanges(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))

    def fresh(self):
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.pharmacist, self.pid = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.pid, ROOM, actor=self.pharmacist)
        clerk = kit.staff(self.db, self.pharmacist)["staff_id"]
        self.screens = {role: _Routes(self.db, staff, self.pid)
                        for role, staff in (("薬剤師", self.pharmacist), ("事務", clerk))}
        for screen in self.screens.values():
            screen.server.allowed = {ROOM}

    # ---- 公開 API と台帳 ----
    def call(self, role, op, body=None, *, status=200):
        return self.screens[role].request(op, body, status=status)

    def ledger(self):
        """全表の内容。職員セッションの利用時刻は業務の書込みに数えない。"""
        tables = [name for name, in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
        rows = {name: [dict(row) for row in self.db.execute(f'SELECT * FROM "{name}"')] for name in tables}
        for session in rows["staff_sessions"]:
            del session["last_used_at"]
        return rows

    def refused(self, role, op, body, error):
        before = self.ledger()
        answer = self.call(role, op, body, status=400)
        self.assertEqual(answer["error"], error, answer)
        self.assertEqual(self.ledger(), before)

    def reading(self, role, op, body=None):
        """確認・試算・読取り。どの表も変えない。"""
        before = self.ledger()
        answer = self.call(role, op, body)
        self.assertEqual(self.ledger(), before, op)
        return answer

    def stored(self, record):
        return prescriptions.prescription(self.db, record["prescription_id"])

    def register(self, base_lines, kind):
        """事務が原本を手入力し、薬剤師が期間を1回確認する。"""
        rows, mixes, item = _overlay(kind, base_lines[-1]["rp_no"] + 1, len(base_lines) + 1)
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成診療所",
                  "department": "合成内科", "issued_on": DAY, "lines": [*base_lines, *rows], "prep_groups": [],
                  "mixes": mixes, "instructions": [item]}
        digest = self.reading("事務", "prescription.preview", {"values": values})["digest"]
        record = self.call("事務", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"})["record"]
        return self.confirm(record)

    def confirm(self, record):
        target = {"id": record["prescription_id"], "expected_version": record["version"]}
        self.refused("事務", "prescription.confirm-periods", target, "pharmacist_required")
        return self.call("薬剤師", "prescription.confirm-periods", target)["record"]

    def evidence(self, record):
        path = f"residuals?patient={self.pid}&actor={self.pharmacist}&part=evidence" \
               f"&prescription={record['prescription_id']}"
        return self.reading("薬剤師", path)["reconciliation"]

    def assert_overlay_kept(self, before, after, first):
        """重ねた行・混合・指示は、剤番号のほかは保存値のまま。"""

        def strip(rows):
            return [{key: value for key, value in row.items() if key != "rp_no"} for row in rows]

        self.assertEqual(strip(after["lines"][first:]), strip(before["lines"][first:]))
        self.assertEqual(strip(after["mixes"]), strip(before["mixes"]))
        self.assertEqual(after["instructions"], before["instructions"])
        self.assertEqual(after["prep_groups"], before["prep_groups"])

    def c02_lines(self, ended_on=END):
        case = catalog.replay("C02")
        return case, [line(case["lines"][key]["name"], rp, drug_code=CODES[key], days=case["lines"][key]["days"],
                           started_on=DAY, ended_on=ended_on, usage="1日1回朝食後")
                      for key, rp in (("A", 1), ("B", 1), ("Z", 2))]

    def answered(self, record, days):
        """事務が照会を作り、薬剤師が送り、事務が回答を書き取る。"""
        row = self.call("事務", "inquiry.save", {"values": {
            "patient_id": self.pid, "prescription_id": record["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": record["lines"][0]["drug_name"], "content": "合成の残薬調整",
            "rationale": "合成の残薬", "to_whom": "合成医", "channel": "phone"}})["record"]
        send = {"id": row["inquiry_id"], "expected_version": row["version"], "sent_at": DAY + "T09:00",
                "prescription_version": record["version"]}
        self.refused("事務", "inquiry.send", send, "pharmacist_required")
        row = self.call("薬剤師", "inquiry.send", send)["record"]
        return self.call("事務", "inquiry.answer", {
            "id": row["inquiry_id"], "expected_version": row["version"], "answered_at": DAY + "T10:00",
            "answer": f"合成薬Aのみ{days}日分へ変更", "answer_source": "合成医に電話確認"})["record"]

    def choose_shortening(self, role, target, spec):
        """薬剤師が回答の日数を確認し、A の服用期間の短縮を選ぶ。"""
        shown = self.reading(role, "prescription.preview", {**target, "residual_course_preview": {
            "position": 1, "inquiry_id": spec["inquiry_id"], "expected_version": spec["expected_version"],
            "days": 21}})["residual_course"]
        self.assertEqual(shown["periods"], {"shorten": {"course": SHORT, "supply": SHORT}})
        spec["days_by_line"][0].update(course_action="shorten", course_revision=shown["revision"])

    def assert_planned(self, seen, selected):
        """短縮を選んだ A の予定は1/4〜1/24。選んでいなければ予定だけを要確認にする。"""
        a = seen["lines"][0]
        self.assertEqual((a["planned_days"], a["started_on"], a["ended_on"]),
                         (21, DAY, SHORT_END) if selected else (None, None, None))
        if not selected:
            self.assertEqual(a.get("course_decision", {}).get("status"), "review")

    def split_records(self):
        """処方訂正の監査のうち、剤分離の対応を持つ記録。"""
        rows = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.update' "
                               "ORDER BY event_id")
        records = [json.loads(row["after_json"]) for row in rows]
        return records, [record["rp_split"] for record in records if "rp_split" in record]

    def origins(self, seen):
        """照会を反映した読取りが返す、剤と原剤の番号。"""
        return [(item["rp_no"], item["original_rp_no"], item["split_from_original_rp"])
                for item in seen["basis"]["effective_after_inquiry"]["lines"]]

    def test_c02_only_a_is_shortened_beside_each_overlay(self):
        # 期間の短縮は、元の終了日がある処方だけで選べる。
        for kind, ended, selected in ((kind, ended, selected) for kind in OVERLAYS
                                      for ended, selected in ((END, True), (END, False), (None, False))):
            with self.subTest(kind=kind, ended_on=ended, selected=selected):
                self.fresh()
                case, base = self.c02_lines(ended)
                before = self.register(base, kind)
                days = case["events"][0]["detail"]["days"]
                row = self.answered(before, days)
                target = {"id": before["prescription_id"], "expected_version": before["version"]}
                spec = {"inquiry_id": row["inquiry_id"], "expected_version": row["version"],
                        "days_by_line": [{"position": 1, "days": days}]}
                if selected:
                    self.choose_shortening("薬剤師", target, spec)
                elif ended is None:
                    shown = self.reading("薬剤師", "prescription.preview", {**target, "residual_course_preview": {
                        "position": 1, "inquiry_id": row["inquiry_id"], "expected_version": row["version"],
                        "days": days}})["residual_course"]
                    self.assertEqual(shown["periods"], {})
                preview = {**target, "rp_split_preview": spec}
                self.refused("事務", "prescription.preview", preview, "pharmacist_required")
                answer = self.reading("薬剤師", "prescription.preview", preview)["rp_split"]
                self.assertIsNone(answer["error"], answer)
                plan = answer["plan"]
                # 分離案だけで重ねた薬を保つ。指示の対象は行・混合の番号のまま返る。
                self.assertEqual([item["targets"] for item in plan["review_instructions"]],
                                 [item["targets"] for item in before["instructions"]])
                self.assertEqual(plan["review"], ["lines.1.period"])

                # 編集は A の日数の1回だけ。ほかの値は分離案と保存済みの指示をそのまま送る。
                body = {**target, "rp_split": spec,
                        "values": {**{key: plan[key] for key in ("lines", "prep_groups", "mixes")},
                                   "instructions": before["instructions"]}}
                body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
                self.refused("事務", "prescription.update", body, "pharmacist_required")
                saved = self.call("薬剤師", "prescription.update", body)["record"]
                self.assertEqual(saved["version"], before["version"] + 1)
                self.assertEqual(self.stored(saved)["lines"], saved["lines"])

                a, b, z = saved["lines"][:3]
                self.assertEqual((a["days"], b["days"], z["days"]), (21, 28, 28))
                self.assertEqual([row["rp_no"] for row in saved["lines"]],
                                 [1, 2, 3] + [4] * (len(saved["lines"]) - 3))
                self.assertEqual([{key for key in old if old[key] != new[key]}
                                  for old, new in zip(before["lines"][:3], saved["lines"][:3], strict=True)],
                                 [{"days", "ended_on"} if ended else {"days"}, {"rp_no"}, {"rp_no"}])
                # 短くした A の終了日は、選べば1/24、選ばなければ空。B・Z は入力値のまま。
                self.assertEqual([row["ended_on"] for row in saved["lines"][:3]],
                                 [SHORT_END if selected else None, ended, ended])
                self.assertEqual(saved["lines"][0]["started_on"], DAY)
                # 原剤との対応は、保存した版の監査に残る。
                _, (recorded,) = self.split_records()
                decisions = recorded.pop("course_decisions", [])
                self.assertEqual([(item["original_position"], item["action"], item["course"], item["supply"])
                                  for item in decisions], [(1, "shorten", SHORT, SHORT)] if selected else [])
                self.assertEqual(recorded, {**spec, "prescription_version": before["version"], "trace": plan["trace"]})
                self.assertEqual([(t["old_line"], t["line_no"], t["old_rp"], t["rp_no"], t["original_rp"])
                                  for t in recorded["trace"][:3]], [(1, 1, 1, 1, 1), (2, 2, 1, 2, 1), (3, 3, 2, 3, 2)])
                self.assert_overlay_kept(before, saved, 3)
                if kind == "混合":
                    self.assertEqual((saved["mixes"][0]["rp_no"], saved["mixes"][0]["ratio_text"]), (4, "1:2"))
                    self.assertEqual([row["total_quantity"] for row in saved["lines"][3:]], [10, 20])
                # 期間が変わったので、薬剤師の期間確認は取り直す。
                self.assertIsNone(saved["period_confirmed_at"])

                self.call("薬剤師", "inquiry.resolve", {
                    "id": row["inquiry_id"], "expected_version": row["version"], "status": "partial",
                    "reflected_prescription_id": saved["prescription_id"], "prescription_version": saved["version"],
                    "reflected_scope": "合成薬Aのみ"})
                confirmed = self.confirm(self.stored(saved))
                self.assert_overlay_kept(before, confirmed, 3)
                seen = self.evidence(confirmed)
                effective = seen["basis"]["effective_after_inquiry"]
                self.assertEqual(effective["conflicts"], [])
                self.assertEqual([item["applied_inquiry_id"] for item in effective["lines"]],
                                 [row["inquiry_id"]] + [None] * (len(confirmed["lines"]) - 1))
                # 剤と原剤の番号。分かれた A・B は原剤1、Z と重ねた薬は分割元を持たない。
                self.assertEqual(self.origins(seen), [(1, 1, 1), (2, 1, 1), (3, 3, None)]
                                 + [(4, 4, None)] * (len(confirmed["lines"]) - 3))
                self.assertEqual([(item["days"], item["ended_on"]) for item in effective["lines"][:3]],
                                 [(21, "2027-01-24"), (28, END), (28, END)])
                self.assertEqual([(item["original_days"], item["effective_days"]) for item in seen["lines"][:3]],
                                 [(28, 21), (28, 28), (28, 28)])
                self.assertEqual([(item["planned_days"], item["started_on"], item["ended_on"])
                                  for item in seen["lines"][1:3]], [(28, DAY, END)] * 2)
                self.assertEqual([item["drug_name"] for item in effective["lines"]],
                                 [item["drug_name"] for item in confirmed["lines"]])
                # 重ねた薬の行に、A の調整の注意を繰り返さない。
                self.assertEqual([item["reasons"] for item in seen["lines"][1:]], [[]] * (len(seen["lines"]) - 1))
                self.assert_planned(seen, selected)

    def test_c03_keeps_28_7_and_21_apart_beside_each_overlay(self):
        for kind in OVERLAYS:
            with self.subTest(kind=kind):
                self.fresh()
                case = catalog.replay("C03")
                facts, stock = case["expected"]["facts"], case["stock"][0]
                self.assertEqual((stock["amount"], stock["unit"]), (7, "日分"))  # A は1日1錠なので7錠
                base = [line(case["lines"][key]["name"], rp, drug_code=CODES[key], days=facts["prescribed"],
                             started_on=DAY, ended_on=END, usage="1日1回朝食後") for key, rp in (("A", 1), ("Z", 2))]
                rx = self.register(base, kind)
                item = self.call("事務", "residual.save", {"values": {
                    "patient_id": self.pid, "drug_name": base[0]["drug_name"], "code_system": "mhlw_medicine",
                    "drug_code": CODES["A"], "quantity": 7, "unit": "錠", "reuse": True}})["record"]
                use = {"item_key": item["item_key"], "expected_version": item["version"],
                       "prescription": rx["prescription_id"], "prescription_version": rx["version"],
                       "days": 7, "line_no": 1}
                for op in ("residual.preview", "residual.use"):
                    self.refused("事務", op, use, "pharmacist_required")
                plan = self.reading("薬剤師", "residual.preview", use)["plan"]
                self.assertEqual((plan["used_quantity"], plan["line_no"]), (7, 1))

                def trial():
                    before = self.ledger()
                    result = reconciliation.read(
                        self.db, self.pid, rx["prescription_id"], actor=self.pharmacist, allowed={ROOM},
                        registry=kit.REGISTRY, expected_version=rx["version"],
                        explicit_deliveries=[{"position": 1, "days": facts["delivered"]}],
                        draft_uses=[] if used else [{"item_key": item["item_key"], "item_version": item["version"],
                                                     "line_no": 1, "days": 7}])
                    self.assertEqual(self.ledger(), before)
                    return result

                used = False
                draft = trial()
                first = draft["lines"][0]
                self.assertEqual((first["original_days"], draft["draft_uses"][0]["days"], first["disp_days"],
                                  first["planned_days"], first["active_days"]), (28, 7, 21, 28, None))

                self.call("薬剤師", "residual.use", use)
                used = True
                # 保存されるのは手元の7日だけ。交付案の21日は公開の読取りに現れない。
                shown = self.evidence(rx)
                self.assertEqual([(row["original_days"], row["active_days"], row["planned_days"], row["disp_days"])
                                  for row in shown["lines"][:2]], [(28, 7, 28, None), (28, None, 28, None)])
                self.assertEqual(shown["basis"]["explicit_deliveries"], [])
                checked = trial()
                self.assertEqual([(row["original_days"], row["active_days"], row["planned_days"], row["disp_days"])
                                  for row in checked["lines"][:2]], [(28, 7, 28, 21), (28, None, 28, None)])
                self.assertEqual((checked["lines"][0]["started_on"], checked["lines"][0]["ended_on"]), (DAY, END))
                # 重ねた行には使用も交付案も付かず、残薬の注意も繰り返さない。
                for row in checked["lines"][2:]:
                    self.assertEqual((row["use_id"], row["active_days"], row["disp_days"], row["reasons"]),
                                     (None, None, None, []))
                self.assertEqual(len(checked["lines"]), len(rx["lines"]))
                # 処方は版も内容も変わらず、期間の再確認も要らない。
                after = self.stored(rx)
                self.assertEqual([after[key] for key in ("version", "lines", "mixes", "instructions",
                                                         "period_confirmed_at")],
                                 [rx[key] for key in ("version", "lines", "mixes", "instructions",
                                                      "period_confirmed_at")])
                self.assertIsNotNone(after["period_confirmed_at"])

    def pca_original(self, state, period_confirmed):
        """A の照会とは独立な持続注射(4行目)に確認欄を持つ処方。薬剤師乙も常駐画面に入る。"""
        self.fresh()
        other = kit.staff(self.db, self.pharmacist, "合成 薬剤師乙", ("pharmacy.pharmacist",))["staff_id"]
        self.screens["薬剤師乙"] = _Routes(self.db, other, self.pid)
        self.screens["薬剤師乙"].server.allowed = {ROOM}
        _, base = self.c02_lines()
        pump = line("合成持続注", 3, form="5", amount="1", unit="袋", total_quantity=1, total_unit="袋",
                    route="continuous_sc", drug_code="690000041", started_on=DAY)
        proof = ({"status": "confirmed", "evidence_version": "合成根拠1", "evidence_date": DAY,
                  "confirmed_by": self.pharmacist} if state == "confirmed" else {"status": state})
        item = _instruction(
            "narcotic_pca", "line", 4, narcotic_status="narcotic", route="continuous_sc", pca_status="disabled",
            applied_at=DAY + "T09:00", device_kind="合成ポンプ",
            basal_rate={"amount": "1", "numerator_unit": "mL", "time_unit": "hour"},
            concentration={"numerator_amount": "10", "numerator_unit": "mg", "denominator_amount": "1",
                           "denominator_unit": "mL"},
            delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                           "tamper_evident_checked": True, "flow_lock_checked": True},
            confirmation=proof)
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成診療所",
                  "department": "合成内科", "issued_on": DAY, "lines": [*base, pump], "prep_groups": [], "mixes": [],
                  "instructions": [item]}
        digest = self.reading("薬剤師", "prescription.preview", {"values": values})["digest"]
        rx = self.call("薬剤師", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"})["record"]
        if period_confirmed:
            rx = self.confirm(rx)
        self.assertEqual(rx["instructions"], [item])
        return rx, other

    def split_body(self, rx, row, selected):
        """薬剤師乙が A だけを21日にする分離案を開き、元の指示のまま保存する内容を組む。"""
        target = {"id": rx["prescription_id"], "expected_version": rx["version"]}
        spec = {"inquiry_id": row["inquiry_id"], "expected_version": row["version"],
                "days_by_line": [{"position": 1, "days": 21}]}
        if selected:
            self.choose_shortening("薬剤師乙", target, spec)
        preview = {**target, "rp_split_preview": spec}
        self.refused("事務", "prescription.preview", preview, "pharmacist_required")
        answer = self.reading("薬剤師乙", "prescription.preview", preview)["rp_split"]
        self.assertIsNone(answer["error"], answer)
        plan = answer["plan"]
        self.assertEqual(plan["review"], ["lines.1.period"])
        self.assertEqual(plan["review_instructions"], [{"instruction_no": 1, "kind": "narcotic_pca",
                         "targets": [{"scope": "line", "number": 4}], "positions": [4]}])
        body = {**target, "rp_split": spec,
                "values": {**{key: plan[key] for key in ("lines", "prep_groups", "mixes")},
                           "instructions": rx["instructions"]}}
        body["expected_digest"] = self.reading("薬剤師乙", "prescription.preview", body)["digest"]
        return body

    def resolve_and_read(self, role, row, saved, name):
        self.call(role, "inquiry.resolve", {
            "id": row["inquiry_id"], "expected_version": row["version"], "status": "partial",
            "reflected_prescription_id": saved["prescription_id"], "prescription_version": saved["version"],
            "reflected_scope": name})
        return self.evidence(self.stored(saved))

    def assert_periods(self, seen, row, selected):
        """剤分離でも通常の訂正でも、反映後の行と期間の根拠は同じ。"""
        effective = seen["basis"]["effective_after_inquiry"]
        self.assertEqual(effective["conflicts"], [])
        self.assertEqual(self.origins(seen), [(1, 1, 1), (2, 1, 1), (3, 3, None), (4, 4, None)])
        self.assertEqual([item["applied_inquiry_id"] for item in effective["lines"]],
                         [row["inquiry_id"], None, None, None])
        self.assertEqual([(item["days"], item["ended_on"]) for item in effective["lines"][:3]],
                         [(21, "2027-01-24"), (28, END), (28, END)])
        self.assertEqual([(item["effective_days"], item["reasons"]) for item in seen["lines"][:3]],
                         [(21, []), (28, []), (28, [])])
        self.assertEqual([(item["planned_days"], item["started_on"], item["ended_on"])
                          for item in seen["lines"][1:3]], [(28, DAY, END)] * 2)
        self.assertEqual(seen["lines"][3]["reasons"], [])
        self.assert_planned(seen, selected)

    def test_c02_split_keeps_an_independent_pca_check_and_refuses_a_changed_one(self):
        for state, period_confirmed, selected in ((s, p, c) for s in ("confirmed", "unconfirmed")
                                                  for p in (True, False) for c in (True, False)):
            with self.subTest(state=state, period_confirmed=period_confirmed, selected=selected):
                rx, other = self.pca_original(state, period_confirmed)
                row = self.answered(rx, 21)
                body = self.split_body(rx, row, selected)

                changes = [("対象の薬", "targets", [{"scope": "line", "number": 2}])]
                proof = rx["instructions"][0]["value"]["confirmation"]
                if state == "confirmed":
                    changes += [(name, "confirmation", {**proof, **change}) for name, change in (
                        ("職員", {"confirmed_by": other}), ("根拠の版", {"evidence_version": "合成根拠2"}),
                        ("日付", {"evidence_date": "2027-01-05"}))]
                    changes.append(("判断", "confirmation", {"status": "unconfirmed"}))
                else:
                    changes.append(("判断", "confirmation", {
                        "status": "confirmed", "evidence_version": "合成根拠2", "evidence_date": DAY,
                        "confirmed_by": other}))
                # 確認の段階と保存の段階で拒否する欄が違うことがある。根拠の版と日付を変えて保存すると、
                # 通常の訂正の照合が「別の薬剤師の名前で付けた新しい確認」として先に止める。
                refusals = {"対象の薬": ("instructions.1.targets",) * 2,
                            "職員": ("rp_split.confirmation",) * 2,
                            "根拠の版": ("rp_split.confirmation", "instructions.1.confirmed_by"),
                            "日付": ("rp_split.confirmation", "instructions.1.confirmed_by"),
                            "判断": ("rp_split.confirmation",) * 2}
                for name, key, value in changes:
                    altered = deepcopy(body)
                    item = altered["values"]["instructions"][0]
                    (item if key == "targets" else item["value"])[key] = value
                    for op, field in zip(("preview", "update"), refusals[name], strict=True):
                        sent = dict(altered)
                        if op == "preview":
                            del sent["expected_digest"]
                        before = self.ledger()
                        answer = self.call("薬剤師乙", "prescription." + op, sent, status=400)
                        self.assertEqual(answer, {"error": "invalid_fields", "fields": [field]}, (name, op))
                        self.assertEqual(self.ledger(), before, (name, op))

                self.refused("事務", "prescription.update", body, "pharmacist_required")
                saved = self.call("薬剤師乙", "prescription.update", body)["record"]
                self.assertEqual(saved["version"], rx["version"] + 1)
                # 元の薬・職員・日付・判断・対象のまま。
                self.assertEqual(saved["instructions"], rx["instructions"])
                self.assertEqual(self.stored(saved)["instructions"], rx["instructions"])
                self.assertEqual([(item["days"], item["rp_no"], item["ended_on"]) for item in saved["lines"]],
                                 [(21, 1, SHORT_END if selected else None), (28, 2, END), (28, 3, END),
                                  (None, 4, None)])
                self.assert_overlay_kept(rx, saved, 3)
                _, (recorded,) = self.split_records()
                self.assertEqual([(t["old_line"], t["line_no"], t["original_rp"]) for t in recorded["trace"]],
                                 [(1, 1, 1), (2, 2, 1), (3, 3, 2), (4, 4, 3)])
                self.assertIsNone(saved["period_confirmed_at"])
                seen = self.resolve_and_read("薬剤師乙", row, saved, rx["lines"][0]["drug_name"])
                self.assert_periods(seen, row, selected)

    def test_c02_an_ordinary_correction_leaves_the_answer_unreflected_until_resolved(self):
        for state, period_confirmed, role in ((s, p, r) for s in ("confirmed", "unconfirmed")
                                              for p in (True, False) for r in ("薬剤師", "事務")):
            with self.subTest(state=state, period_confirmed=period_confirmed, role=role):
                rx, _ = self.pca_original(state, period_confirmed)
                row = self.answered(rx, 21)
                lines = [{key: item[key] for key in prescriptions.LINE_FIELDS if key in item} for item in rx["lines"]]
                lines[0].update(days=21, ended_on=None)
                for item, number in zip(lines, (1, 2, 3, 4), strict=True):
                    item["rp_no"] = number
                body = {"id": rx["prescription_id"], "expected_version": rx["version"], "values": {
                    "lines": lines, "prep_groups": [], "mixes": [], "instructions": rx["instructions"]}}
                body["expected_digest"] = self.reading(role, "prescription.preview", body)["digest"]
                saved = self.call(role, "prescription.update", body)["record"]
                self.assertEqual([(item["days"], item["rp_no"]) for item in saved["lines"]],
                                 [(21, 1), (28, 2), (28, 3), (None, 4)])
                self.assert_overlay_kept(rx, saved, 3)
                records, splits = self.split_records()
                self.assertEqual((len(records), splits), (1, []))
                # 訂正しただけでは、回答はどの行にも反映されていない。
                unreflected = self.evidence(saved)["basis"]
                pending, = unreflected["inquiries"]["items"]
                self.assertEqual((unreflected["inquiries"]["undecided_count"], pending["status"],
                                  pending["reflected_prescription_id"]), (1, "sent", None))
                self.assertEqual([item["applied_inquiry_id"]
                                  for item in unreflected["effective_after_inquiry"]["lines"]], [None] * 4)
                seen = self.resolve_and_read("薬剤師", row, saved, rx["lines"][0]["drug_name"])
                self.assert_periods(seen, row, False)
