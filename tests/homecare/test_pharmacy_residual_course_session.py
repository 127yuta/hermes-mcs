"""#1735 C02: 照会で短くする薬の手持ちを先に使うか、期間を短くするかを薬剤師が選んで保存する。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
1/4開始28日(旧終了1/31)の A・B(同じ剤)と Z のうち、A だけを1日2錠・手持ち15錠・回答21日にする。
試算(residual_course_preview)、剤分離の course_action、残薬照合の course_decision が対象。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_links
import homecare_testkit as kit
import homecare_visits
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
from test_pharmacy_staff_reconciliation_c import Screen

ROOM = 11
DAY, END = "2027-01-04", "2027-01-31"
SHORT_END, SUPPLY_START = "2027-01-24", "2027-01-11"
A = "合成薬A"
# 連日で朝夕と読み取れる用法。期間の候補は、用法から連日と確かめられる定期の薬だけに出る。
USAGE = "1日2回朝夕食後"
BEFORE = {"started_on": DAY, "ended_on": END, "days": 28}
SHORTENED = {"started_on": DAY, "ended_on": SHORT_END, "days": 21}
# 手持ち7日を先に使うと、全体は1/31まで変えず、今回の分は1/11からの21日になる。
PERIODS = {"residual_first": {"course": BEFORE,
                              "supply": {"started_on": SUPPLY_START, "ended_on": END, "days": 21}},
           "shorten": {"course": SHORTENED, "supply": SHORTENED}}


class ResidualCourseSession(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.pharmacist, self.pid = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.pid, ROOM, actor=self.pharmacist)
        clerk = kit.staff(self.db, self.pharmacist)["staff_id"]
        self.screens = {role: Screen(self.db, staff, self.pid)
                        for role, staff in (("薬剤師", self.pharmacist), ("事務", clerk))}
        for screen in self.screens.values():
            screen.server.allowed = {ROOM}

    # ---- 公開 API と台帳 ----
    def ok(self, role, op, body=None):
        code, data = self.screens[role].call(op, body)
        self.assertEqual(code, 200, (op, data))
        return data

    def ledger(self):
        """全表の内容。職員セッションの利用時刻は業務の書込みに数えない。"""
        tables = [name for name, in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
        rows = {name: [dict(row) for row in self.db.execute(f'SELECT * FROM "{name}"')] for name in tables}
        for session in rows["staff_sessions"]:
            del session["last_used_at"]
        return rows

    def reading(self, role, op, body=None):
        """試算と読取り。どの表も変えない。"""
        before = self.ledger()
        answer = self.ok(role, op, body)
        self.assertEqual(self.ledger(), before, op)
        return answer

    def refused(self, role, op, body, error=None):
        before = self.ledger()
        code, data = self.screens[role].call(op, body)
        self.assertIn(code, (400, 409), (op, data))
        if error:
            self.assertEqual(data["error"], error, data)
        self.assertEqual(self.ledger(), before, op)

    def stored(self):
        return prescriptions.prescription(self.db, self.rx["prescription_id"])

    # ---- 合成の準備(事務の手入力と薬剤師の期間確認) ----
    def register(self, stock=15, usage=USAGE, **direction):
        lines = [line(name, rp, amount=amount, usage=usage, days=28, started_on=DAY, ended_on=END,
                      drug_code=code, **direction)
                 for name, rp, amount, code in ((A, 1, "2", "690000001"), ("合成薬B", 1, "1", "690000002"),
                                                ("合成薬Z", 2, "1", "690000791"))]
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成診療所",
                  "department": "合成内科", "issued_on": DAY, "lines": lines, "prep_groups": [], "mixes": []}
        digest = self.reading("事務", "prescription.preview", {"values": values})["digest"]
        rx = self.ok("事務", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"})["record"]
        self.rx = self.ok("薬剤師", "prescription.confirm-periods",
                          {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]
        count_visit = homecare_visits.create(self.db, kit.REGISTRY, {"patient_id": self.pid,
                                             "visit_date": "2027-01-01", "kind": "pharmacy.home_visit"},
                                            actor=self.pharmacist)
        self.stock = self.ok("事務", "residual.save", {"values": {
            "patient_id": self.pid, "visit_id": count_visit["visit_id"], "drug_name": A,
            "code_system": "mhlw_medicine", "drug_code": "690000001",
            "quantity": stock, "unit": "錠", "reuse": True}})["record"]

    def answer_21_days(self):
        row = self.ok("事務", "inquiry.save", {"values": {
            "patient_id": self.pid, "prescription_id": self.rx["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": A, "content": "合成の残薬調整", "rationale": "合成の残薬",
            "to_whom": "合成医", "channel": "phone"}})["record"]
        send = {"id": row["inquiry_id"], "expected_version": row["version"], "sent_at": DAY + "T09:00",
                "prescription_version": self.rx["version"]}
        self.refused("事務", "inquiry.send", send, "pharmacist_required")
        row = self.ok("薬剤師", "inquiry.send", send)["record"]
        self.inquiry = self.ok("事務", "inquiry.answer", {
            "id": row["inquiry_id"], "expected_version": row["version"], "answered_at": DAY + "T10:00",
            "answer": "合成薬Aのみ21日分へ変更", "answer_source": "合成医に電話確認"})["record"]

    # ---- 新しい試算と保存 ----
    def request(self, **course):
        return {"id": self.rx["prescription_id"], "expected_version": self.rx["version"],
                "residual_course_preview": {"position": 1, **course}}

    def answered_request(self):
        return self.request(inquiry_id=self.inquiry["inquiry_id"], expected_version=self.inquiry["version"], days=21)

    def course(self, body=None):
        return self.reading("薬剤師", "prescription.preview", body or self.answered_request())["residual_course"]

    def assert_course(self, shown, **expected):
        common = {"patient_id": self.pid, "prescription_id": self.rx["prescription_id"],
                  "version": self.rx["version"], "position": 1, "drug_name": A,
                  "item_key": self.stock["item_key"], "item_version": self.stock["version"], "unit": "錠",
                  "original_days": 28, "requested_days": 21}
        expected = {**common, **expected}
        self.assertEqual({key: shown[key] for key in expected}, expected)
        self.assertEqual(float(shown["daily_quantity"]), 2)
        self.assertTrue(shown["revision"])

    def split_body(self, action, revision):
        """選んだ扱いを剤分離に付け、案の行をそのまま保存する内容を組む。"""
        target = {"id": self.rx["prescription_id"], "expected_version": self.rx["version"]}
        spec = {"inquiry_id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
                "days_by_line": [{"position": 1, "days": 21,
                                  **({"course_action": action, "course_revision": revision} if action else {})}]}
        answer = self.reading("薬剤師", "prescription.preview", {**target, "rp_split_preview": spec})["rp_split"]
        self.assertIsNone(answer["error"], answer)
        body = {**target, "rp_split": spec,
                "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        return body

    def evidence(self):
        path = f"residuals?patient={self.pid}&actor={self.pharmacist}&part=evidence" \
               f"&prescription={self.rx['prescription_id']}"
        return self.reading("薬剤師", path)["reconciliation"]

    def decisions(self, seen):
        return {row["position"]: row["course_decision"] for row in seen["lines"] if "course_decision" in row}

    def assert_b_unchanged(self, saved, seen):
        drop = ("rp_no",)
        for before, after in zip(self.rx["lines"][1:], saved["lines"][1:], strict=True):
            self.assertEqual({k: v for k, v in after.items() if k not in drop},
                             {k: v for k, v in before.items() if k not in drop}, after["drug_name"])
        b = seen["lines"][1]
        self.assertEqual((b["planned_days"], b["started_on"], b["ended_on"]), (28, DAY, END))

    def assert_selected_periods(self, saved, seen, action):
        """残薬照合の A の予定は服用全体、保存した処方の行は今回の分。"""
        course, supply = PERIODS[action]["course"], PERIODS[action]["supply"]
        a = seen["lines"][0]
        self.assertEqual((a["planned_days"], a["started_on"], a["ended_on"]),
                         (course["days"], course["started_on"], course["ended_on"]))
        for row in (saved["lines"][0], self.stored()["lines"][0]):
            self.assertEqual((row["days"], row["started_on"], row["ended_on"]),
                             (supply["days"], supply["started_on"], supply["ended_on"]))

    def assert_out_of_scope_refused(self, body):
        """担当外の患者は、試算も分離案も保存も残薬照合の読取りもできない。"""
        screen = self.screens["薬剤師"]
        screen.server.allowed = {ROOM + 1}
        target = {key: body[key] for key in ("id", "expected_version")}
        for op, sent in (("prescription.preview", self.answered_request()),
                         ("prescription.preview", {**target, "rp_split_preview": body["rp_split"]}),
                         ("prescription.update", body),
                         (f"residuals?patient={self.pid}&actor={self.pharmacist}&part=evidence"
                          f"&prescription={self.rx['prescription_id']}", None)):
            self.refused("薬剤師", op, sent, "project_not_allowed")
        screen.server.allowed = {ROOM}

    def assert_changed_choice_needs_a_new_preview(self, body, action, revision):
        """選択と行を新しい案にそろえても、前の案で確認した digest では保存できない。"""
        other, = set(PERIODS) - {action}
        changed = self.split_body(other, revision)
        self.assertNotEqual(changed["expected_digest"], body["expected_digest"])
        changed["expected_digest"] = body["expected_digest"]
        before = self.ledger()
        code, data = self.screens["薬剤師"].call("prescription.update", changed)
        self.assertEqual((code, data), (400, {"error": "invalid_fields", "fields": ["expected_digest"]}))
        self.assertEqual(self.ledger(), before)

    def choose(self, action):
        self.register()
        self.answer_21_days()
        self.refused("事務", "prescription.preview", self.answered_request(), "pharmacist_required")
        shown = self.course()
        self.assert_course(shown, inquiry_id=self.inquiry["inquiry_id"], inquiry_version=self.inquiry["version"],
                           days=21, status="proposed", reason=None, remaining_quantity=15, on_hand_days=7,
                           remainder_quantity=1, periods=PERIODS)
        self.assertEqual(self.stored(), self.rx)

        body = self.split_body(action, shown["revision"])
        self.refused("事務", "prescription.update", body, "pharmacist_required")
        self.assert_out_of_scope_refused(body)
        self.assert_changed_choice_needs_a_new_preview(body, action, shown["revision"])
        saved = self.ok("薬剤師", "prescription.update", body)["record"]
        self.assertEqual(saved["version"], self.rx["version"] + 1)
        self.assertEqual(saved["lines"][0]["days"], 21)

        selected = {"status": "selected", "reason": None, "action": action,
                    "inquiry_id": self.inquiry["inquiry_id"], "inquiry_version": self.inquiry["version"],
                    "original_position": 1, "item_key": self.stock["item_key"], "item_version": self.stock["version"],
                    **PERIODS[action]}
        seen = self.evidence()
        self.assertEqual(self.decisions(seen), {1: selected})
        self.assert_selected_periods(saved, seen, action)
        self.assert_b_unchanged(saved, seen)
        # 選んだことと、回答の反映は別。手持ちの使用と交付は自動で記録しない。
        pending, = seen["basis"]["inquiries"]["items"]
        self.assertEqual((pending["status"], pending["reflected_prescription_id"]), ("sent", None))
        self.assertEqual((seen["uses"], seen["basis"]["explicit_deliveries"]), ([], []))
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)

        self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "partial",
            "reflected_prescription_id": saved["prescription_id"], "prescription_version": saved["version"],
            "reflected_scope": A})
        seen = self.evidence()
        decision = self.decisions(seen)[1]
        self.assertEqual({key: decision[key] for key in ("status", "action", "course", "supply")},
                         {"status": "selected", "action": action, **PERIODS[action]})
        self.assert_selected_periods(saved, seen, action)
        self.assert_b_unchanged(saved, seen)
        return saved

    def test_residual_first_keeps_the_course_end_and_starts_this_supply_after_the_stock(self):
        self.choose("residual_first")

    def test_shorten_ends_the_course_of_a_on_january_24(self):
        saved = self.choose("shorten")
        self.assertNotEqual(saved["lines"][0]["rp_no"], saved["lines"][1]["rp_no"])

    def test_a_preview_before_the_answer_is_reference_only(self):
        self.register()
        shown = self.course(self.request())
        self.assert_course(shown, inquiry_id=None, inquiry_version=None, days=None, remaining_quantity=15,
                           on_hand_days=7, remainder_quantity=1, periods=PERIODS)
        self.assertEqual(self.stored(), self.rx)

    def test_a_usage_that_does_not_say_daily_offers_and_saves_no_period(self):
        self.register(usage="合成用法")
        self.answer_21_days()
        for body in (self.request(), self.answered_request()):
            shown = self.course(body)
            self.assertEqual((shown["status"], shown["reason"], shown["periods"], shown["requested_days"]),
                             ("review", "unconfirmed", {}, None))
        target = {"id": self.rx["prescription_id"], "expected_version": self.rx["version"]}
        for action in PERIODS:
            with self.subTest(action=action):
                spec = {"inquiry_id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
                        "days_by_line": [{"position": 1, "days": 21, "course_action": action,
                                          "course_revision": shown["revision"]}]}
                answer = self.reading("薬剤師", "prescription.preview", {**target, "rp_split_preview": spec})
                self.assertEqual(answer["rp_split"], {"plan": None, "error": "rp_split.course_action"})
        self.assertEqual(self.stored(), self.rx)

    def test_a_save_with_the_revision_from_before_a_recount_is_refused(self):
        self.register()
        self.answer_21_days()
        first = self.course()
        body = self.split_body("residual_first", first["revision"])
        self.stock = self.ok("事務", "residual.save", {
            "item_key": self.stock["item_key"], "expected_version": self.stock["version"],
            "values": {"quantity": 13}})["record"]
        again = self.course()
        self.assertEqual((again["remaining_quantity"], again["item_version"]), (13, self.stock["version"]))
        self.assertNotEqual(again["revision"], first["revision"])
        self.refused("薬剤師", "prescription.update", body)
        stale = deepcopy(body)
        del stale["expected_digest"]
        self.refused("薬剤師", "prescription.preview", stale)
        self.assertEqual(self.stored(), self.rx)

    def test_a_day_mismatch_offers_and_saves_only_shorten(self):
        """手持ち12錠は6日分で、28日から21日を引いた7日と合わない。依頼案は回答の21日と別に22日。"""
        self.register(stock=12)
        self.answer_21_days()
        shown = self.course()
        self.assert_course(shown, days=21, requested_days=22, remaining_quantity=12, on_hand_days=6,
                           remainder_quantity=0,
                           periods={"shorten": PERIODS["shorten"]})
        target = {"id": self.rx["prescription_id"], "expected_version": self.rx["version"]}
        spec = {"inquiry_id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
                "days_by_line": [{"position": 1, "days": 21, "course_action": "residual_first",
                                  "course_revision": shown["revision"]}]}
        before = self.ledger()
        code, data = self.screens["薬剤師"].call("prescription.preview", {**target, "rp_split_preview": spec})
        self.assertEqual(self.ledger(), before)
        self.assertTrue(code in (400, 409) or data["rp_split"]["plan"] is None, (code, data))
        self.ok("薬剤師", "prescription.update", self.split_body("shorten", shown["revision"]))
        self.assertEqual(self.decisions(self.evidence())[1]["action"], "shorten")

    def test_an_old_screen_without_a_choice_leaves_the_period_unset(self):
        self.register()
        self.answer_21_days()
        saved = self.ok("薬剤師", "prescription.update", self.split_body(None, None))["record"]
        self.assertEqual(saved["lines"][0]["days"], 21)
        seen = self.evidence()
        a = seen["lines"][0]
        self.assertEqual((a["effective_days"], a["planned_days"], a["started_on"], a["ended_on"]),
                         (21, None, None, None))
        self.assert_b_unchanged(saved, seen)

        # 回答の反映を確定しても、選んでいない期間は補わない。
        self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "partial",
            "reflected_prescription_id": saved["prescription_id"], "prescription_version": saved["version"],
            "reflected_scope": A})
        a = self.evidence()["lines"][0]
        self.assertEqual((a["effective_days"], a["planned_days"], a["started_on"], a["ended_on"]),
                         (21, None, None, None))
