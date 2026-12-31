"""#1819 指図詳細の旧包は、読めないときや現物を確認できないときに確認済みへ変えない(完全合成・一時DB)。"""
from __future__ import annotations

import sqlite3
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_change_impact
import pharmacy_home_observations as home
import pharmacy_packet_impact
import test_pharmacy_dispensing_order_review as base
from test_pharmacy_medication_changes import _drug, _item, _ref

DAY = "2026-12-08"
# 旧包の回収・抜薬・再セットは記録できないので、指図詳細にも現れてはならない。
_HANDLED = ("handling", "collected", "removed", "re_setting", "repacked", "resolved", "delivered")


class OldPacketReview(TestCase):
    # 同じ合成台帳の組立てを使う。継承すると元の試験まで重ねて実行される。
    setUp = base.RealEvidence.setUp
    key = base.RealEvidence.key
    order_id = base.RealEvidence.order_id
    read_order = base.RealEvidence.read_order
    start_order = base.RealEvidence.start_order

    def replaced(self):
        """旧包の合成薬Aを朝1回分だけ置き換える指図。現物を1回確認すれば照合がそろう。"""
        # 旧処方を置換の日で終え、後の日の再開待ちが照合の未完了に混ざらないようにする。
        period = dict(days=8, started_on="2026-12-01", ended_on=DAY)
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}
        old = self.w.create("2026-12-01", [_drug("A", **period), _drug("B", **period)], prep_groups=[group])
        self.start_order(old)
        change = _item("replace", position=1, role="temporary", previous=_ref(old), timings=["morning"],
                       start=DAY, ends_on=DAY, first_timing="morning", last_timing="morning")
        current = self.w.create(DAY, [_drug("C", days=1, started_on=DAY, ended_on=DAY)], changes=[change])
        return old, current

    def visit(self):
        return homecare_visits.create(self.db, kit.REGISTRY, {
            "patient_id": self.w.pid, "staff_id": self.w.actor, "kind": "pharmacy.home_visit",
            "visit_date": DAY}, actor=self.w.actor)

    def save(self, visit, values, previous=None, *, cancelled=False):
        request = {"actor": self.w.actor, "request_key": self.key("observation"), "values": values,
                   "expected_version": previous["version"] if previous else 0}
        if previous:
            request.update(supersedes=previous["observation_id"], reason="合成の訂正", cancelled=cancelled)
            if cancelled:
                request["values"] = {k: values[k] for k in ("patient_id", "visit_id", "visit_version")}
        return pharmacy_api.write(self.db, "home-observation.save", request, actor=self.w.actor,
                                  staff_id=self.w.actor, registry=kit.REGISTRY)["record"]

    def observation(self, old, visit, *, members=(1, 2), **changes):
        catalog = pharmacy_api.read(self.db, "home-observations", {"patient": str(self.w.pid)}, registry=kit.REGISTRY)
        rows = sorted((row for row in catalog["targets"] if row["prescription_id"] == old["prescription_id"]),
                      key=lambda row: row["position"])
        packed = [base._packet_member(row) for row in rows if row["position"] in members]
        return {"patient_id": self.w.pid, "visit_id": visit["visit_id"], "visit_version": visit["version"],
                "place_kind": "calendar", "place": "自宅 居間", "timing": "morning", "starts_on": DAY,
                "ends_on": DAY, "result": "set", "source": "direct", "precision": "minute",
                "observed_at": DAY + "T10:00",
                "targets": [{key: row[key] for key in (*home._IDS, "digest")} for row in rows],
                "packet": {"members": packed, "packets_per_dose": 1, "starts_on": DAY, "ends_on": DAY},
                **changes}

    def handoff_order(self, current):
        session = {"auth_method": "session", "resident": True, "staff_id": self.w.actor}
        order_id = self.order_id(current)
        order = self.read_order(order_id)
        params = {"id": order_id, "part": "handoff", "patient": current["patient_id"],
                  "prescription": current["prescription_id"], "prescription_version": current["version"],
                  "version": order["version"]}
        return homecare_api.read(self.db, "pharmacy/dispensing.order", params, registry=kit.REGISTRY,
                                 allowed=None, actor_context=session)["handoff"]

    def read_without_writing(self, current):
        before = self.db.total_changes
        order = self.read_order(self.order_id(current), part="pharmacist-diff")
        self.assertEqual(self.db.total_changes, before)
        return order

    def old_pack(self, current):
        diff = self.read_without_writing(current)["pharmacist_diff"]
        target, = diff["targets"]
        return diff, target["old_pack_scope"]

    def assert_not_settled(self, current):
        """旧包の見直し範囲を残したまま、確認がそろったとも処理が済んだとも示さない。"""
        diff, scope = self.old_pack(current)
        self.assertNotIn("old_pack_review", diff["unavailable_sources"])
        self.assertIsNotNone(scope)
        self.assertFalse(scope["complete"])
        row, = scope["slots"]
        self.assertNotEqual(row["evidence"]["state"], "confirmed")
        # 応答は空の一覧を省く。
        self.assertFalse(row["evidence"].get("candidates"))
        self.assertNotEqual(diff["review_status"], "no_review_needed")
        self.assertFalse(set(_HANDLED) & (scope.keys() | row.keys() | row["evidence"].keys()))
        return row["evidence"]

    def assert_complete(self, current):
        diff, scope = self.old_pack(current)
        self.assertNotIn("old_pack_review", diff["unavailable_sources"])
        self.assertTrue(scope["complete"])
        self.assertEqual([row["evidence"]["state"] for row in scope["slots"]], ["confirmed"])

    def test_replaced_packet_handoff_points_to_the_exact_slot_and_observation(self):
        old, current = self.replaced()
        handoff = self.handoff_order(current)
        initial, = [link for link in handoff["links"] if link["kind"] == "same_pack"]
        self.assertEqual((initial["destination"], initial["line"], initial["packet_state"],
                          initial["dated_on"], initial["timing"]),
                         ("pack_review", None, "unconfirmed", DAY, "morning"))
        self.assertEqual((initial["change_number"], initial["change_relation"]), (1, "replace"))
        self.assertIsNone(initial["observation_id"])

        visit = self.visit()
        self.save(visit, self.observation(old, visit))
        handoff = self.handoff_order(current)
        target, = handoff["diff"]["targets"]
        slot, = target["old_pack_scope"]["slots"]
        candidate, = slot["evidence"]["candidates"]
        confirmed, = [link for link in handoff["links"] if link["kind"] == "same_pack"]
        self.assertEqual((confirmed["origin_prescription_id"], confirmed["origin_prescription_version"],
                          confirmed["origin_position"], confirmed["origin_instruction_version"]),
                         (old["prescription_id"], old["version"], 1, None))
        self.assertNotIn("instruction_version", slot["target"])
        self.assertEqual((confirmed["observation_id"], confirmed["observation_version"],
                          confirmed["place_kind"], confirmed["place"]),
                         (candidate["observation_id"], candidate["version"], candidate["place_kind"], candidate["place"]))

        self.save(visit, self.observation(old, visit, result="empty", packet=None, observed_at=DAY + "T18:00"))
        handoff = self.handoff_order(current)
        unconfirmed, = [link for link in handoff["links"] if link["kind"] == "same_pack"]
        self.assertEqual((unconfirmed["packet_state"], unconfirmed["dated_on"], unconfirmed["timing"]),
                         ("unconfirmed", DAY, "morning"))
        self.assertIsNone(unconfirmed["observation_id"])

    def test_an_old_packet_that_was_never_observed_is_not_settled(self):
        _, current = self.replaced()
        self.assert_not_settled(current)

    def test_later_records_take_back_an_earlier_packet_confirmation(self):
        cases = {
            "cancelled": (dict(cancelled=True), {}),
            "emptied": ({}, dict(result="empty", packet=None)),
            "unclear": ({}, dict(result="unclear", packet=None)),
            "target_drug_taken_out": ({}, dict(members=(2,))),
            "packet_detail_withdrawn": ({}, dict(packet=None)),
        }
        for label, (options, changes) in cases.items():
            with self.subTest(label):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old, current = self.replaced()
                visit = self.visit()
                first = self.save(visit, self.observation(old, visit))
                self.assert_complete(current)
                self.save(visit, self.observation(old, visit, **changes), first, **options)
                self.assert_not_settled(current)

    def test_a_later_empty_record_or_a_cancelled_visit_does_not_leave_the_packet_confirmed(self):
        for label in ("empty_record_at_the_same_place", "visit_cancelled"):
            with self.subTest(label):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old, current = self.replaced()
                visit = self.visit()
                self.save(visit, self.observation(old, visit))
                self.assert_complete(current)
                if label == "visit_cancelled":
                    homecare_visits.update(self.db, kit.REGISTRY, visit["visit_id"], {"status": "cancelled"},
                                           expected_version=visit["version"], actor=self.w.actor)
                else:
                    self.save(visit, self.observation(old, visit, result="empty", packet=None,
                                                      observed_at=DAY + "T18:00"))
                evidence = self.assert_not_settled(current)
                self.assertTrue(evidence["unconfirmed"])

    def test_read_failures_hold_the_old_packet_review_instead_of_reusing_a_confirmation(self):
        old, current = self.replaced()
        visit = self.visit()
        self.save(visit, self.observation(old, visit))
        confirmed = self.read_without_writing(current)
        self.assert_complete(current)
        failures = [(pharmacy_packet_impact, "collect", error) for error in (
            sqlite3.OperationalError("synthetic"), ValueError("synthetic"), RecursionError("synthetic"))]
        failures.append((pharmacy_change_impact, "audit_batch", sqlite3.OperationalError("synthetic")))
        for module, name, error in failures:
            with self.subTest(name, error=type(error).__name__):
                with patch.object(module, name, side_effect=error) as broken:
                    diff, scope = self.old_pack(current)
                broken.assert_called()
                self.assertIsNone(scope)
                self.assertIn("old_pack_review", diff["unavailable_sources"])
                self.assertEqual(diff["review_status"], "partial_unavailable")
        # 失敗した読取りは何も残さない。
        self.assertEqual(self.read_without_writing(current), confirmed)

    def test_a_corrected_and_then_unreadable_dispensed_edition_is_not_replaced_by_the_current_one(self):
        old, current = self.replaced()
        visit = self.visit()
        self.save(visit, self.observation(old, visit))
        # 旧処方を訂正すると観察は古くなり、指図が指す版は監査記録からしか読めない。
        self.w.update(old, department="合成内科")
        self.assertEqual([row["reason"] for row in self.assert_not_settled(current)["unconfirmed"]],
                         ["stale_observation"])
        # その版の監査記録だけを読めなくする。監査は追記専用なので、合成台帳の保護を外して壊す。
        for trigger, in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'").fetchall():
            self.db.execute(f'DROP TRIGGER "{trigger}"')
        damaged = self.db.execute("UPDATE audit_events SET after_json='{' "
                                  "WHERE kind='pharmacy.prescription.create' AND entity_id=?",
                                  (old["prescription_id"],)).rowcount
        self.db.commit()
        self.assertEqual(damaged, 1)
        diff, scope = self.old_pack(current)
        self.assertIsNone(scope)
        self.assertIn("old_pack_review", diff["unavailable_sources"])
