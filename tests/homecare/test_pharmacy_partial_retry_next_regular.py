"""#1793 B の続き。登録の再送、訂正、一部の指図の着手、今回の処方の取消、次回定期の登録まで通す。すべて合成。

準備と画面の呼び方は test_pharmacy_staff_mixed_registration を使う。前回の薬 F には非交付の根拠を作らない。
非交付の根拠がある場合の扱いは、ここでは確かめない。"""
from copy import deepcopy
from unittest import TestCase

import test_pharmacy_mixed_registration as mixed
import test_pharmacy_staff_mixed_registration as flow

ROLES = ("事務", "薬剤師")


class PartialRetryNextRegular(TestCase):
    setUp = flow.StaffMixedRegistration.setUp
    call = flow.StaffMixedRegistration.call
    ledger = flow.StaffMixedRegistration.ledger
    refused = flow.StaffMixedRegistration.refused
    unchanged = flow.StaffMixedRegistration.unchanged
    reviewed = flow.StaffMixedRegistration.reviewed
    orders = flow.StaffMixedRegistration.orders
    order = flow.StaffMixedRegistration.order
    regular = flow.StaffMixedRegistration.regular
    count = flow.StaffMixedRegistration.count
    registration = flow.StaffMixedRegistration.registration
    correct = flow.StaffMixedRegistration.correct

    def names(self, source):
        lines = {row["position"]: row["line"] for row in source["rows"]}
        return [lines[n]["drug_name"] for n in source["positions"]]

    def events(self, order):
        return [(e["order_id"], e["step"], e["action"], e["actor_staff_id"]) for e in order["events"]]

    def test_void_after_partial_start_then_old_retries_and_next_regular(self):
        registration = self.registration()
        before = self.count()
        self.call("事務", "prescription.create", deepcopy(registration))  # 応答は受け取れなかったものとして使わない
        stored = self.ledger()
        resent = self.call("事務", "prescription.create", deepcopy(registration))["record"]  # 訂正の前に明示して再送
        self.assertEqual(self.ledger(), stored)
        self.assertEqual(self.count(), before + 1)
        self.assertEqual([kind for _, kind in self.orders(resent)], ["regular"])
        saved = self.correct(resent)
        add_partial = {"prescription": saved["prescription_id"], "expected_version": saved["version"],
                       "kind": "partial"}
        self.call("事務", "dispensing.create", add_partial)
        (first_id, first_kind), (partial_id, partial_kind) = self.orders(saved)
        self.assertEqual((first_kind, partial_kind), ("regular", "partial"))
        partial = self.order("事務", partial_id)
        start = {"id": partial_id, "expected_version": partial["version"], "step": partial["step"],
                 "action": "start", "expected_digest": partial["current_digest"]}
        self.call("事務", "dispensing.step", start)
        started = [self.order("事務", n) for n in (first_id, partial_id)]
        # 取消前の次回の基点は今回の処方で、F はない。
        source, = self.regular("薬剤師")
        self.assertEqual((source["prescription_id"], source["version"]), (saved["prescription_id"], saved["version"]))
        self.assertNotIn("合成薬F", [row["line"]["drug_name"] for row in source["rows"]])

        # 取消の前から、登録は訂正で、着手は指図の版が進んだことで古い。一部の指図の追加は既にあるため断る。
        for op, request, error in (("prescription.create", registration, "version_conflict"),
                                   ("dispensing.step", start, "version_conflict"),
                                   ("dispensing.create", add_partial, "order_exists")):
            with self.subTest("取消前", op=op):
                self.refused("事務", op, request, status=409, error=error)
        # 取消だけの影響を見るため、取消前の最新の版で次の操作を作り、まだ送らない。
        first, part = started
        current = [{"id": seen["order_id"], "expected_version": seen["version"], "step": seen["step"],
                    "action": action, "expected_digest": seen["current_digest"]}
                   for seen, action in ((first, "start"), (part, "done"))]

        voided = self.call("事務", "prescription.void", {"id": saved["prescription_id"], "kind": "entry_error",
                                                       "expected_version": saved["version"]})["record"]
        self.assertEqual((voided["prescription_id"], voided["voided_by"]), (saved["prescription_id"], self.clerk))
        self.assertEqual(self.orders(voided), [(first_id, "regular"), (partial_id, "partial")])
        for role in ROLES:
            first, part = (self.order(role, n) for n in (first_id, partial_id))
            for seen, before in zip((first, part), started):
                self.assertEqual((seen["prescription_id"], seen["voided"]), (saved["prescription_id"], True))
                for key in ("status", "step", "version", "content_version", "content_digest", "events"):
                    self.assertEqual(seen[key], before[key], key)
            # 着手の記録は一部の指図だけに残る。取消は処方の記録で、指図の取消にはしない。
            self.assertEqual(self.events(first), [(first_id, "input", "done", self.clerk)])
            self.assertEqual(self.events(part), [(partial_id, "input", "start", self.clerk)])
        void_audit = self.db.execute("SELECT entity_id, actor_staff_id FROM audit_events "
                                     "WHERE kind='pharmacy.prescription.void'").fetchall()
        self.assertEqual([tuple(row) for row in void_audit], [(saved["prescription_id"], self.clerk)])

        # 指図の版と内容は変わらないので、取消前の最新の版で作った操作は取消が理由で断られる。
        for request in current:
            with self.subTest("取消が理由", order=request["id"]):
                self.refused("事務", "dispensing.step", request, status=409, error="prescription_voided")
        self.refused("事務", "dispensing.create", dict(add_partial, expected_version=voided["version"]),
                     error="prescription_voided")
        # 取消前に作った要求を送り直しても、どの表にも書かない。一部の指図の追加は、取消で処方の版が進んで古い。
        for op, request in (("prescription.create", registration), ("dispensing.create", add_partial),
                            ("dispensing.step", start)):
            with self.subTest("取消後の再送", op=op):
                self.refused("事務", op, request, status=409, error="version_conflict")

        # 取消後の基点は前回の処方。F は前回の行だから候補になる。非交付や残薬の記録はない。
        self.assertEqual([rows for name, rows in self.ledger().items() if "residual" in name and rows], [])
        for role in ROLES:
            source, = self.regular(role)
            self.assertEqual((source["prescription_id"], source["version"], source["source_key"]),
                             (self.old["prescription_id"], self.old["version"], f"source:{self.old['source_id']}"))
            self.assertEqual(self.names(source), ["合成薬" + k for k in mixed._PRIOR])
            dropped, = [row for row in source["rows"] if row["line"]["drug_name"] == "合成薬F"]
            self.assertEqual((dropped["prescription_id"], dropped["status"], dropped["references"]),
                             (self.old["prescription_id"], "eligible", []))

        # 画面の前回Doと同じく、候補の版の行と包装の印を写し、日付を空にして次回定期を登録する。
        self.assertIsNone(self.old.get("onetime"))
        self.assertEqual([line["drug_name"] for line in self.old["lines"]], self.names(source))
        lines = [{k: v for k, v in line.items() if k not in ("started_on", "ended_on")}
                 for line in deepcopy(self.old["lines"])]
        values = self.w.values(flow.NEXT_DAY, lines, copied_from=source["prescription_id"],
                               prep_groups=deepcopy(self.old["prep_groups"]))
        body = {"values": values, "expected_source_version": source["version"],
                "expected_previous_key": source["source_key"]}
        before, existing = self.count(), {key for key, in self.db.execute(
            "SELECT order_id FROM pharmacy_dispensing_orders")}
        following = self.call("事務", "prescription.create", self.reviewed("事務", body))["record"]
        self.assertEqual(self.count(), before + 1)
        self.assertEqual(following["copied_from"], self.old["prescription_id"])
        self.assertEqual([line["drug_name"] for line in following["lines"]], ["合成薬" + k for k in mixed._PRIOR])
        # 量・日数・服用時点は A が朝夕2錠、B と E が夕1錠、他は朝1錠で、各28日分。期間はまだ入らない。保存した時点は名前順で返る。
        usual = {"A": ("2", ["evening", "morning"]), "B": ("1", ["evening"]), "E": ("1", ["evening"])}
        self.assertEqual(following["issued_on"], "2027-02-07")
        self.assertEqual([(line["dosage"]["amount"], line["dosage"]["unit"], line["days"], line["timings"],
                           line.get("started_on"), line.get("ended_on")) for line in following["lines"]],
                         [(amount, "錠", 28, timings, None, None)
                          for amount, timings in (usual.get(k, ("1", ["morning"])) for k in "ABDEFGHIJKLMNOPQRSTU")])
        self.assertNotIn("合成薬C", [line["drug_name"] for line in following["lines"]])
        # 今回だけの A の別包、B の粉砕、C の変更指示は写らず、前回の包装のまま。
        self.assertEqual([(g["kind"], g["positions"]) for g in following["prep_groups"]],
                         [("one_pack", [1]), ("one_pack", [2, 4])])
        self.assertEqual([following.get(key) or [] for key in ("instructions", "medication_changes")], [[], []])
        self.assertIsNone(following.get("onetime"))
        self.assertIsNone(following["period_confirmed_at"])

        (next_id, next_kind), = self.orders(following)
        self.assertEqual(next_kind, "regular")
        self.assertEqual({key for key, in self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders")},
                         existing | {next_id})
        for role in ROLES:
            order = self.order(role, next_id)
            self.assertEqual((order["voided"], order["content_version"]), (False, None))
            self.assertEqual(self.events(order), [(next_id, "input", "done", self.clerk)])
            self.assertEqual(self.events(self.order(role, partial_id)), [(partial_id, "input", "start", self.clerk)])
