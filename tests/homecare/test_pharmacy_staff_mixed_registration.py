"""#1793 の20薬の混在処方を、常駐画面の職員セッションで事務の登録から次回定期まで通す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
処方の履歴は内部 API で用意する(準備)。薬の並びと照合の正解は test_pharmacy_mixed_registration と同じ。"""
from copy import deepcopy
import time
from unittest import TestCase

import pharmacy_onetime_packaging as onetime
from rx_separate_testkit import separate_decision
import test_pharmacy_mixed_registration as mixed
from test_pharmacy_regular_history import _Routes
from test_pharmacy_zero_dispense_adjustments import _World as ZeroWorld

NEXT_DAY = "2027-02-07"
# 次回定期に残る薬。臨時の C と、今回の処方にない F は戻らない。
_NEXT = mixed._NOW.replace("C", "")


class StaffMixedRegistration(TestCase):
    def setUp(self):
        mixed.MixedRegistration.setUp(self)
        self.screens = {"薬剤師": _Routes(self.db, self.w.actor, self.w.pid),
                        "事務": _Routes(self.db, self.clerk, self.w.pid)}
        self.serial = 0

    # ---- 公開 API の操作と照合 ----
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

    def refused(self, role, op, body, *, error=None, fields=None, status=400):
        before = self.ledger()
        answer = self.call(role, op, body, status=status)
        if error:
            self.assertEqual(answer["error"], error, answer)
        if fields:
            self.assertEqual(answer["fields"], fields, answer)
        self.assertEqual(self.ledger(), before)

    def unchanged(self, role, path):
        """読取り。台帳のどの表も変えない。"""
        before = self.ledger()
        answer = self.call(role, path)
        self.assertEqual(self.ledger(), before)
        return answer

    def reviewed(self, role, body):
        """確認を開き、その確認を新規登録する要求にする。"""
        preview = self.call(role, "prescription.preview", body)
        body.update(separate_decision(preview) if "registration" in preview
                    else {"expected_digest": preview["digest"]})
        self.serial += 1
        body["request_key"] = f"{int(time.time() * 1000)}-synthetic-staff-{self.serial:04}"
        return body

    def orders(self, rx):
        """指図の番号と種類(読取りの照合用)。"""
        return [tuple(row) for row in self.db.execute(
            "SELECT order_id,kind FROM pharmacy_dispensing_orders WHERE prescription_id=? ORDER BY order_id",
            (rx["prescription_id"],))]

    def order(self, role, order_id):
        return self.unchanged(role, f"dispensing.order?id={order_id}&part=pharmacist-diff")["record"]

    def regular(self, role):
        path = f"prescriptions?patient={self.w.pid}&part=previous-regular&on={NEXT_DAY}"
        return self.unchanged(role, path)["items"]

    def count(self):
        return self.db.execute("SELECT count(*) FROM pharmacy_prescriptions WHERE patient_id=?",
                               (self.w.pid,)).fetchone()[0]

    # ---- 事務の新規登録 ----
    def registration(self):
        """前回の期間を薬剤師が確定し、事務が A を今回だけ別包、C を臨時(未確定)にした20薬の登録要求を作る。"""
        confirm = {"id": self.old["prescription_id"], "expected_version": self.old["version"]}
        self.refused("事務", "prescription.confirm-periods", confirm, error="pharmacist_required")
        self.old = self.call("薬剤師", "prescription.confirm-periods", confirm)["record"]
        body = mixed.MixedRegistration.draft(self, confirmed=False)
        body["values"]["lines"][0]["one_pack"] = False  # A は今回だけ別包
        body["onetime"] = {"group_nos": [1]}
        # 薬の扱いの確定は薬剤師だけ。事務は未確定のまま書き写す。
        self.refused("事務", "prescription.preview", body, error="pharmacist_required")
        body["values"]["medication_changes"][0].update(confirmation="pending", pending_reason="relation")
        # 開始日の引き継ぎ案は、未確定の下書きなら事務も薬剤師と同じ内容を開ける。臨時の C は対象外。
        plan, pharmacist = (self.call(role, "prescription.preview", dict(body, regular_starts=True))["regular_starts"]
                            for role in ("事務", "薬剤師"))
        self.assertEqual(plan, pharmacist)
        targets = plan["carryover"]["targets"]
        self.assertEqual([(t["target"]["number"], t["on"], t["through"]) for t in targets],
                         [(n, "2027-01-10", "2027-02-06") for n in range(1, 21) if n != 3])
        origins = [{"origin": "unknown_draft"} for _ in mixed._NOW]
        for target in targets:
            n = target["target"]["number"] - 1
            body["values"]["lines"][n].update(started_on=target["on"], ended_on=target["through"])
            origins[n]["origin"] = "auto"
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        body.update(period_origins=origins, period_context={"generation": 1, "auto_used": True},
                    expected_patient_version=version, carryover=plan["carryover"])
        review = self.call("事務", "prescription.preview", body)["period_review"]
        self.assertEqual((review["can_register"], review["initial_checked"]), (True, False))
        body["expected_period_digest"] = review["digest"]
        return self.reviewed("事務", body)

    def register_after_lost_response(self):
        request = self.registration()
        # 登録と同時の期間確定は薬剤師の操作。事務の要求は丸ごと拒否し、同じ要求番号も使われない。
        self.refused("事務", "prescription.create", dict(request, confirm_periods=True),
                     error="pharmacist_required")
        before = self.count()
        self.screens["事務"].request("prescription.create", deepcopy(request), drop_response=True)
        stored = self.ledger()
        saved = self.call("事務", "prescription.create", request)["record"]  # 職員が同じ要求を明示して再送
        self.assertEqual(self.ledger(), stored)
        self.assertEqual(self.count(), before + 1)
        self.assertIsNone(saved["period_confirmed_at"])
        self.assertEqual([line.get("started_on") or None for line in saved["lines"]],
                         [None if n == 3 else "2027-01-10" for n in range(1, 21)])
        return saved

    def correct(self, saved):
        """薬剤師が訂正版で C の扱いと粉砕を確定する。事務の同じ要求は拒否する。"""
        crush = {"kind": "processing", "origin": {"kind": "manual"}, "status": "confirmed", "timings": ["evening"],
                 "targets": [{"scope": "group", "number": 3}],
                 "value": {"method": "crush", "confirmation": {
                     "status": "confirmed", "confirmed_by": self.w.actor, "evidence_version": "合成版",
                     "evidence_date": "2027-01-10"}}}
        values = {key: saved[key] for key in ("lines", "prep_groups", "mixes")}
        changes = [{**{k: v for k, v in item.items() if k != "pending_reason"}, "confirmation": "confirmed"}
                   for item in saved["medication_changes"]]
        edit = {"id": saved["prescription_id"], "expected_version": saved["version"],
                "values": dict(values, medication_changes=changes, instructions=[crush],
                               medication_withdrawals=[{"number": 1, "reason": "correction"}]),
                "onetime": {"echo": saved["onetime"]}}
        self.refused("事務", "prescription.update", dict(edit, expected_digest="0" * 64), error="pharmacist_required")
        preview = self.call("薬剤師", "prescription.preview", edit)
        return self.call("薬剤師", "prescription.update", dict(edit, expected_digest=preview["digest"]))["record"]

    def test_lost_response_then_two_roles_read_one_order_apart_from_a_partial_order(self):
        saved = self.register_after_lost_response()
        (first_id, kind), = self.orders(saved)
        self.assertEqual(kind, "regular")
        clerk, pharmacist = self.order("事務", first_id), self.order("薬剤師", first_id)
        for seen in (clerk, pharmacist):
            self.assertEqual((seen["order_id"], seen["prescription_id"], seen["step"], seen["events"],
                              seen["content_version"], seen["content_digest"]),
                             (first_id, saved["prescription_id"], "packaging", clerk["events"], None, None))
        self.assertEqual(("pharmacist_diff" in clerk, "pharmacist_diff" in pharmacist), (False, True))
        corrected = self.correct(saved)

        # 一部の指図を足して着手しても、登録時の指図は未着手のまま。
        self.call("事務", "dispensing.create", {"prescription": corrected["prescription_id"],
                                                "expected_version": corrected["version"], "kind": "partial"})
        (_, _), (partial_id, partial_kind) = self.orders(corrected)
        self.assertEqual(partial_kind, "partial")
        partial = self.order("事務", partial_id)
        self.call("事務", "dispensing.step", {"id": partial_id, "expected_version": partial["version"],
                                              "step": partial["step"], "action": "start",
                                              "expected_digest": partial["current_digest"]})
        first, partial = self.order("薬剤師", first_id), self.order("薬剤師", partial_id)
        self.assertEqual((first["events"], first["content_version"]), (clerk["events"], None))
        self.assertEqual([(e["step"], e["action"]) for e in first["events"]], [("input", "done")])
        self.assertEqual([(e["step"], e["action"]) for e in partial["events"]], [("input", "start")])
        self.assertEqual(partial["content_version"], corrected["version"])

    def test_explicit_zero_for_f_after_lost_response_and_correction_never_adds_a_line(self):
        saved = self.correct(self.register_after_lost_response())
        path = (f"zero-dispense-followups?patient={self.w.pid}&prescription={saved['prescription_id']}"
                f"&version={saved['version']}")
        for role in self.screens:
            self.assertEqual(self.unchanged(role, path)["candidates"], [])
        zero = ZeroWorld(self.db).save_zero(self.old, self.earlier, position=5, outcome="not_dispensed")["record"]
        for role in self.screens:
            item, = self.unchanged(role, path)["candidates"]
            self.assertEqual((item["source_info"]["drug_name"], item["source_prescription_id"], item["state"]),
                             ("合成薬F", self.earlier["prescription_id"], "pending"))
            self.assertEqual(item["evidence"][0]["adjustment_id"], zero["adjustment_id"])
            record = next(r for r in self.regular(role) if r["prescription_id"] == saved["prescription_id"])
            self.assertEqual(record["positions"], [n for n in range(1, 21) if n != 3])
        self.assertEqual([row["drug_name"] for row in self.w.saved_course(saved)["lines"]],
                         ["合成薬" + key for key in mixed._NOW])

    def test_next_regular_carries_no_temporary_drug_once_only_packing_or_confirmation(self):
        saved = self.correct(self.register_after_lost_response())
        for role in ("事務", "薬剤師"):
            source = next(r for r in self.regular(role) if r["prescription_id"] == saved["prescription_id"])
            lines = {row["position"]: row["line"] for row in source["rows"]}
            self.assertEqual([lines[n]["drug_name"] for n in source["positions"]], ["合成薬" + k for k in _NEXT])
            self.assertNotIn("合成薬F", [line["drug_name"] for line in lines.values()])

        # 今回は薬の構成が前回と違うため、今回だけの印に戻し先の通常版がない。前回Do の包装案は未設定になる。
        self.assertEqual((saved["onetime"]["normal"], [g["positions"] for g in saved["onetime"]["targets"]]),
                         (None, [[1]]))
        lines = [dict(line, one_pack=False) for line in mixed._lines(_NEXT)]
        values = self.w.values(NEXT_DAY, lines, copied_from=saved["prescription_id"], instructions=[])
        body = {"values": values, "expected_source_version": saved["version"],
                "expected_previous_key": f"source:{saved['source_id']}",
                "onetime": {"source_binding": onetime.source_binding(saved)}}
        preview = self.call("事務", "prescription.preview", body)
        self.assertEqual(preview["onetime_carry"], {"action": "unset"})
        # 前回の薬剤師の確認を付けた指示は、確認した本人の登録でも引き継げず、再確認を求める。
        old, = saved["instructions"]
        inherited = dict(old, targets=[{"scope": "group", "number": 1}])
        carried = dict(values, prep_groups=[mixed._group(1, "crush", [2], "evening")], instructions=[inherited])
        for role in ("事務", "薬剤師"):
            self.refused(role, "prescription.preview", dict(body, values=carried), fields=["instructions.1.reconfirm"])
        following = self.call("事務", "prescription.create", self.reviewed("事務", body))["record"]
        self.assertEqual([line["drug_name"] for line in following["lines"]], ["合成薬" + k for k in _NEXT])
        self.assertEqual([following.get(key) or [] for key in ("prep_groups", "instructions", "medication_changes")],
                         [[], [], []])
        self.assertEqual((following["period_confirmed_at"], following.get("onetime")), (None, None))
        (order_id, _), = self.orders(following)
        order = self.order("事務", order_id)
        self.assertEqual((order["content_version"], [e["action"] for e in order["events"] if e["step"] != "input"]),
                         (None, []))

        # 取り消すと、次回の基点は取り消していない版へ戻る。取消は事務もできる。
        self.call("事務", "prescription.void", {"id": following["prescription_id"], "kind": "entry_error",
                                                "expected_version": following["version"]})
        source, = self.regular("薬剤師")
        self.assertEqual((source["prescription_id"], source["version"]),
                         (saved["prescription_id"], saved["version"]))
