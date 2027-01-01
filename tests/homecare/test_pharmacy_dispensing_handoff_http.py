"""#1882 登録した処方から既存の指図を同じ版で開く。HTTP の引数と台帳は合成データだけを使う。"""
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

import homecare_api
import homecare_testkit as kit
import local_chat_homecare as http
import pharmacy_dispensing_order_review as order_review
import pharmacy_packet_impact as packet_impact
import test_pharmacy_dispensing_order_review as order_cases
from test_pharmacy_medication_changes import _drug, _item, _ref


class HandoffHttp(TestCase):
    def setUp(self):
        self.case = order_cases.RealEvidence()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.db, self.w = self.case.db, self.case.w
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        body = self.w.request(self.w.values("2026-12-01", [_drug("A"), _drug("B")]))
        rx = self.w.write("prescription.create", body, actor=self.clerk)["record"]
        self.lookup = dict(part="dispensing-handoff", id=rx["prescription_id"], version=rx["version"], patient=self.w.pid)
        order, = self.db.execute("SELECT order_id, version FROM pharmacy_dispensing_orders")
        self.detail = dict(part="handoff", id=order[0], version=order[1], patient=self.w.pid,
                           prescription=rx["prescription_id"], prescription_version=rx["version"])

    def read(self, route, query, *, staff=None, allowed=None):
        route = "pharmacy/" + route
        session = dict(auth_method="session", resident=True, staff_id=staff or self.w.actor)
        before = self.db.total_changes
        try:
            return homecare_api.read(self.db, route, http._read_params(route, urlencode(query)),
                                     registry=kit.REGISTRY, actor_context=session, allowed=allowed)
        finally:
            self.assertEqual(self.db.total_changes, before)

    def test_clerk_to_pharmacist_reads_one_order_and_keeps_normal_detail(self):
        target = self.read("prescriptions", dict(self.lookup, actor=self.clerk), staff=self.clerk)["handoff"]
        self.assertEqual(target["state"], "resolved")
        self.assertFalse(target["create_new"])
        self.assertEqual((target["target"]["order_id"], target["target"]["version"]),
                         (self.detail["id"], self.detail["version"]))
        named = dict(self.lookup, order=target["target"]["order_id"], actor=self.w.actor)
        self.assertEqual(self.read("prescriptions", named)["handoff"]["target"], target["target"])
        single = self.read("dispensing.order", dict(self.detail, actor=self.w.actor))
        view = single.pop("handoff")
        self.assertEqual(view["role"], "pharmacist")
        self.assertEqual(len(view["diff"]["targets"]), 2)
        self.assertIn("links", view)
        self.assertEqual(single, self.read("dispensing.order", {"id": self.detail["id"]}))
        general = self.read("dispensing.order", self.detail, staff=self.clerk)["handoff"]
        self.assertEqual(general["role"], "general")
        self.assertNotIn("diff", general)
        self.assertNotIn("links", general)

    def test_same_order_keeps_the_used_drug_and_does_not_infer_an_inquiry_line(self):
        pid, rx = self.w.pid, self.lookup["id"]
        prior = self.read("dispensing.order", self.detail)["handoff"]
        self.assertEqual([(r["kind"], r["line"]) for r in prior["links"]],
                         [("period_unknown", 1), ("period_unknown", 2)])
        stock = dict(patient_id=pid, drug_name="合成薬B", quantity=7, unit="錠", reuse=True)
        item = self.w.write("residual.save", {"values": stock})["record"]
        self.w.write("residual.use", dict(item_key=item["item_key"], expected_version=item["version"],
                                           prescription=rx, prescription_version=self.lookup["version"],
                                           line_no=2, used_quantity=3))
        values = dict(patient_id=pid, prescription_id=rx, kind="proposal", category="residual",
                      target_drug="合成薬A", content="合成提案", rationale="合成理由", to_whom="合成医", channel="phone")
        inquiry = self.w.write("inquiry.save", {"values": values})["record"]
        key = inquiry["inquiry_id"]
        sent = self.w.write("inquiry.send", dict(id=key, expected_version=inquiry["version"],
                                                 sent_at="2026-12-02T10:00"))["record"]
        first = self.read("dispensing.order", self.detail)["handoff"]
        link, = [r for r in first["links"] if r["kind"] == "inquiry"]
        self.assertEqual((link["inquiry_id"], link["dated_on"], link["line"]), (key, "2026-12-02", None))
        self.w.write("inquiry.answer", dict(id=key, expected_version=sent["version"],
                                            answered_at="2026-12-03T11:00", answer="合成回答", answer_source="合成医"))
        view = self.read("dispensing.order", self.detail)["handoff"]
        answer, = [r for r in view["links"] if r["kind"] == "inquiry"]
        self.assertEqual((answer["dated_on"], answer["destination"], answer["line"]), ("2026-12-03", "inquiry", None))
        use, = [r for r in view["links"] if r["kind"] == "on_hand"]
        self.assertEqual((use["destination"], use["line"], use["target_key"]), ("line", 2, "line:2"))
        self.assertEqual(use["use_id"], view["diff"]["targets"][1]["residual_links"][0]["use_id"])
        self.assertFalse(any(r["kind"] == "not_dispensed" for r in view["links"]))
        self.assertNotIn("links", self.read("dispensing.order", self.detail, staff=self.clerk)["handoff"])

    def test_explicit_non_delivery_is_bound_to_the_product_and_cancelled_on_reread(self):
        from test_pharmacy_zero_dispense_adjustments import _world

        def detail():
            return self.read("dispensing.order", self.detail)["handoff"]["diff"]["targets"]

        with _world(self.db) as w:
            source = w.create("2026-10-01", [_drug("C"), _drug("A", 2)])
            current = dict(prescription_id=self.detail["prescription"], version=self.detail["prescription_version"])
            before, _ = detail()
            saved = w.save_zero(current, source, position=2, outcome="not_dispensed", reason="合成非表示理由")["record"]
            first, second = detail()
            self.assertTrue(first["non_dispensed"])
            self.assertIn("zero_delivery", first["recheck_points"])
            self.assertNotIn("non_delivery_records", second["delivery"])
            self.assertNotIn("合成非表示理由", str(first))
            self.assertNotEqual(first["delivery"]["revision"], before["delivery"]["revision"])
            link, = first["delivery"]["non_delivery_records"]
            self.assertEqual((link["adjustment_id"], link["source_position"]), (saved["adjustment_id"], 2))
            self.assertNotIn("diff", self.read("dispensing.order", self.detail, staff=self.clerk)["handoff"])
            w.write("zero-dispense.cancel", dict(id=saved["adjustment_id"], expected_version=1,
                                                 reason="合成取消", request_key=w.key()))
            after, _ = detail()
            self.assertFalse(after["non_dispensed"])
            self.assertEqual(before["delivery"], after["delivery"])

    def test_followup_is_separate_from_the_current_line_even_at_the_same_position(self):
        from test_pharmacy_zero_dispense_adjustments import _world

        def detail():
            return self.read("dispensing.order", self.detail)["handoff"]

        with _world(self.db) as w:
            source = w.create("2026-10-01", [_drug("C"), _drug("A", 2)])
            prior = w.create("2026-11-01", [_drug("A")])
            empty = detail()["diff"]
            self.assertEqual((empty["followup_state"], empty["followups"]), ("ok", []))
            self.assertNotIn("zero_dispense_confirmations", empty["unavailable_sources"])
            record = w.save_zero(prior, source, reason="合成の非表示理由")["record"]
            first = detail()
            self.assertEqual(first, detail())
            item, = first["diff"]["followups"]
            link, = [r for r in first["links"] if r["kind"] == "not_dispensed"]
            self.assertEqual((link["destination"], link["line"], link["target_key"]), ("followup", None, None))
            self.assertEqual((link["target"]["prescription"], link["target"]["prescriptionVersion"], link["source_position"]),
                             (source["prescription_id"], source["version"], 1))
            self.assertEqual((link["state"], link["revision"]), ("pending", item["revision"]))
            self.assertEqual(link["evidence"][0]["adjustment_id"], record["adjustment_id"])
            self.assertNotIn("合成の非表示理由", str(first))
            self.assertFalse(any(t["non_dispensed"] for t in first["diff"]["targets"]))
            self.assertNotIn("diff", self.read("dispensing.order", self.detail, staff=self.clerk)["handoff"])
            values = {k: item[k] for k in ("source_prescription_id", "source_prescription_version", "source_position", "revision")}
            values.update(patient_id=w.pid, prescription_id=self.detail["prescription"], prescription_version=1,
                          action="confirm", reason="合成の確認")
            request = dict(patient_id=w.pid, prescription_id=source["prescription_id"], category="residual",
                           kind="inquiry", target_drug="合成薬C", channel="phone", to_whom="合成医",
                           rationale="合成の確認", content="合成の照会")
            draft = w.write("inquiry.save", dict(values=request))["record"]
            sent = w.write("inquiry.send", dict(id=draft["inquiry_id"], expected_version=draft["version"],
                                                prescription_version=1, sent_at="2026-12-01T10:00"))["record"]
            inquiry = dict(values, action="inquire", inquiry_id=sent["inquiry_id"], inquiry_version=sent["version"])
            w.write("zero-dispense.review", dict(values=inquiry, request_key=w.key()))
            asking, = detail()["diff"]["followups"]
            self.assertEqual((asking["state"], asking["inquiry"]["inquiry_id"]), ("inquiring", sent["inquiry_id"]))
            w.write("inquiry.answer", dict(id=sent["inquiry_id"], expected_version=sent["version"],
                                           answered_at="2026-12-01T11:00", answer="合成の回答", answer_source="合成医"))
            answered, = detail()["diff"]["followups"]
            self.assertEqual(answered["state"], "answered")
            self.assertNotEqual(answered["revision"], asking["revision"])
            values["revision"] = answered["revision"]
            w.write("zero-dispense.review", dict(values=values, request_key=w.key()))
            confirmed = detail()
            self.assertEqual(confirmed["diff"]["followups"], [])
            self.assertEqual(confirmed["diff"]["confirmed_followups"][0]["state"], "confirmed")
            self.assertFalse(any(row["kind"] == "not_dispensed" for row in confirmed["links"]))
            w.write("zero-dispense.cancel", dict(id=record["adjustment_id"], expected_version=record["version"],
                                                 reason="合成の訂正", request_key=w.key()))
            cancelled = detail()["diff"]
            self.assertEqual((cancelled["followups"], cancelled["confirmed_followups"]), ([], []))

    def test_change_and_observed_packet_point_to_the_same_current_target(self):
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}
        drugs = [_drug(k, days=14, started_on="2026-12-02", ended_on="2026-12-15") for k in ("C", "D")]
        old = self.w.create("2026-12-02", drugs, prep_groups=[group])
        # 旧版の保存位置は欠番を残す。previous.position=1 は表示順で、観測キーの保存位置は 3 になる。
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=position+2 WHERE prescription_id=?",
                        (old["prescription_id"],))
        self.db.execute("UPDATE pharmacy_prescription_prep_members SET position=position+2 WHERE prescription_id=?",
                        (old["prescription_id"],))
        self.case.start_order(old)
        change = _item("replace", position=1, role="temporary", previous=_ref(old), timings=["morning"],
                       start="2026-12-08", ends_on="2026-12-10", first_timing="morning", last_timing="morning")
        current = self.w.create("2026-12-08", [_drug("E", days=3, started_on="2026-12-08", ended_on="2026-12-10")],
                                changes=[change])
        self.case.observe_packet(old, "2026-12-08")
        scope = dict(self.lookup, id=current["prescription_id"], version=current["version"])
        order = self.read("prescriptions", scope)["handoff"]["target"]
        query = dict(self.detail, id=order["order_id"], version=order["version"],
                     prescription=current["prescription_id"], prescription_version=current["version"])
        with patch.object(packet_impact, "collect", wraps=packet_impact.collect) as collect, \
                patch.object(order_review, "_line_positions", wraps=order_review._line_positions) as positions:
            detail = self.read("dispensing.order", query)["handoff"]
        self.assertEqual((collect.call_count, positions.call_count), (1, 1))
        target, = detail["diff"]["targets"]
        confirmed = next(s for s in target["old_pack_scope"]["slots"] if s["evidence"]["state"] == "confirmed")
        self.assertEqual(confirmed["target"]["position"], 3)
        self.assertFalse(target["old_pack_scope"]["complete"])
        self.assertTrue(any(p["day"] == "2026-12-11" for p in target["old_pack_scope"]["pending"]))
        self.assertEqual({r["kind"] for r in detail["links"]}, {"change_first", "same_pack"})
        for link in detail["links"]:
            self.assertEqual(link["target"]["prescription"], current["prescription_id"])
            if link["kind"] == "change_first":
                self.assertEqual((link["destination"], link["line"], link["dated_on"]), ("line", 1, "2026-12-08"))
            else:
                self.assertEqual((link["destination"], link["line"]), ("pack_review", None))
                self.assertEqual(link["dated_on"], link["packet"]["day"])
                self.assertEqual(link["packet"]["target"], confirmed["target"])
        one, = [r["packet"] for r in detail["links"] if r.get("packet", {}).get("state") == "confirmed"]
        self.assertEqual((one["day"], one["timing"], one["place_kind"]), ("2026-12-08", "morning", "calendar"))

    def test_confirmed_stop_points_same_pack_to_the_change_target(self):
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}
        drugs = [_drug(k, days=14, started_on="2026-12-02", ended_on="2026-12-15") for k in ("C", "D")]
        old = self.w.create("2026-12-02", drugs, prep_groups=[group])
        self.case.start_order(old)
        stop = _item("stop", previous=_ref(old), timings=["morning"], first_timing="morning", start="2026-12-08")
        current = self.w.create("2026-12-08", [_drug("E", days=7, started_on="2026-12-08", ended_on="2026-12-14")],
                                changes=[stop])
        self.case.observe_packet(old, "2026-12-08")
        scope = dict(self.lookup, id=current["prescription_id"], version=current["version"])
        order = self.read("prescriptions", scope)["handoff"]["target"]
        query = dict(self.detail, id=order["order_id"], version=order["version"],
                     prescription=current["prescription_id"], prescription_version=current["version"])
        detail = self.read("dispensing.order", query)["handoff"]
        change_target = next(row for row in detail["diff"]["targets"] if row["target_key"] == "change:1")
        confirmed = next(row for row in change_target["old_pack_scope"]["slots"]
                         if row["evidence"]["state"] == "confirmed")
        self.assertEqual((confirmed["day"], confirmed["target"]["prescription_id"]), ("2026-12-08", old["prescription_id"]))
        same_pack = [link for link in detail["links"] if link["kind"] == "same_pack"]
        self.assertEqual(sum(r["packet"]["state"] == "confirmed" for r in same_pack), 1)
        self.assertTrue(all(r["destination"] == "pack_review" and r["line"] is None for r in same_pack))
        self.assertEqual((same_pack[0]["destination"], same_pack[0]["line"], same_pack[0]["target_key"]),
                         ("pack_review", None, "change:1"))

    def test_same_prescription_sparse_packet_reaches_the_replacement_line(self):
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2, 3], "timings": ["morning"]}
        original = _drug("A", 2, days=14, started_on="2026-12-01", ended_on="2026-12-14")
        companion = _drug("B", 1, days=14, started_on="2026-12-01", ended_on="2026-12-14")
        replacement = _drug("C", 3, days=3, started_on="2026-12-08", ended_on="2026-12-10")
        change = _item("replace", position=3, role="temporary", previous={"position": 2}, timings=["morning"],
                       start="2026-12-08", ends_on="2026-12-10", first_timing="morning", last_timing="morning")
        with patch("pharmacy_dispensing.from_registration_tx"):
            current = self.w.create("2026-12-01", [companion, original, replacement],
                                    prep_groups=[group], changes=[change])
        # 旧帳簿に残る欠番の形を再現する。表示順は companion, original, replacement のまま、
        # 観測キーの保存位置だけ 1, 3, 4 にする。
        for position in (3, 2):
            self.db.execute("UPDATE pharmacy_prescription_lines SET position=position+1 "
                            "WHERE prescription_id=? AND position=?", (current["prescription_id"], position))
            self.db.execute("UPDATE pharmacy_prescription_prep_members SET position=position+1 "
                            "WHERE prescription_id=? AND position=?", (current["prescription_id"], position))
        created = self.w.write("dispensing.create", {
            "prescription": current["prescription_id"], "expected_version": current["version"]}, actor=self.w.actor)["record"]
        self.w.write("dispensing.step", {"id": created["order_id"], "expected_version": created["version"],
                                         "step": "input", "action": "done"}, actor=self.w.actor)
        self.case.start_order(current)
        self.case.observe_packet(current, "2026-12-08")

        order = self.case.read_order(self.case.order_id(current))
        query = dict(self.detail, id=order["order_id"], version=order["version"],
                     prescription=current["prescription_id"], prescription_version=current["version"])
        detail = self.read("dispensing.order", query)["handoff"]
        target = next(row for row in detail["diff"]["targets"] if row["target_key"] == "line:3")
        slot = next(row for row in target["old_pack_scope"]["slots"] if row["day"] == "2026-12-08")
        self.assertEqual((slot["target"]["position"], slot["evidence"]["state"]), (3, "confirmed"))
        same_pack = [link for link in detail["links"] if link["kind"] == "same_pack"]
        self.assertEqual(sum(r["packet"]["state"] == "confirmed" for r in same_pack), 1)
        self.assertTrue(all(r["destination"] == "pack_review" and r["line"] is None for r in same_pack))
        self.assertEqual({r["target_key"] for r in same_pack}, {"line:3"})
        self.assertEqual({r["packet"]["target"]["position"] for r in same_pack}, {3})

    def test_no_mixed_revisions_or_scope(self):
        for route, query in (("prescriptions", self.lookup), ("dispensing.order", self.detail)):
            with self.subTest(route=route), self.assertRaises(ValueError):
                self.read(route, query, allowed=set())
            for field in {"version", "prescription_version"} & query.keys():
                with self.subTest(route=route, field=field), self.assertRaises(ValueError):
                    self.read(route, {**query, field: query[field] + 1})

    def test_handoff_query_does_not_broaden_other_reads(self):
        for route, query in (("prescriptions", self.lookup), ("dispensing.order", self.detail)):
            for suffix in ("&version=2", "&part=handoff", "&status=ready", "&offset=2"):
                with self.subTest(route=route, suffix=suffix), self.assertRaises(ValueError):
                    http._read_params("pharmacy/" + route, urlencode(query) + suffix)
        with self.assertRaises(ValueError):
            http._read_params("pharmacy/dispensing.order", urlencode(dict(self.detail, part="pharmacist-diff")))
