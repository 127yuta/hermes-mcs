"""#1774 同じ下書きで、変更と同じ薬・版・服用時点の現物記録だけを参照する。"""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
import homecare_visits
import pharmacy_entry_packets as packets
import test_pharmacy_carryover_registration as registration
import test_pharmacy_packet_evidence as fixtures


class EntryPackets(TestCase):
    def setUp(self):
        self.case = registration.CarryoverRegistration()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.w, self.db = self.case.w, self.case.db
        self.visit = homecare_visits.create(self.db, kit.REGISTRY, dict(
            patient_id=self.w.pid, staff_id=self.w.actor, kind="pharmacy.home_visit", visit_date="2026-12-01"),
            actor=self.w.actor)
        self.key = self.case.old["prescription_id"]
        self.values = self.case.values(None, None)
        self.values["lines"].reverse()
        self.values["prep_groups"] = [dict(group_no=1, kind="separate", positions=[1, 2], timings=["morning"])]

    def order(self):
        order = self.db.execute("SELECT order_id,version FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                                (self.key,)).fetchone()
        return self.w.write("dispensing.step", dict(id=order["order_id"], step="packaging", action="start",
                                                    expected_version=order["version"]))["record"]

    def observe(self, *members, timing="morning", count=1):
        targets = sorted(fixtures._read(self.db, self.w.pid)["targets"], key=lambda t: t["position"])
        days = dict(starts_on="2026-12-01", ends_on="2026-12-07")
        packet = fixtures._packet(*(targets[i] for i in members), packets_per_dose=count, **days) if members else None
        request = fixtures._obs(self.w.actor, self.w.pid, self.visit, targets, timing=timing, packet=packet, **days)
        request["values"]["observed_at"] = "2026-12-01T12:30"
        return fixtures._save(self.db, request)

    def preview(self, *, extra=None, **options):
        body = dict(values=self.values, entry_summary=True, packet_references=True)
        return self.w.write("prescription.preview", body | (extra or {}), **options)["entry_summary"]

    def test_previous_stored_position_and_actual_members_not_selected_targets(self):
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=7 WHERE prescription_id=? AND position=2",
                        (self.key,))
        self.db.commit()
        self.order()
        self.observe(0, timing="evening")
        self.observe()
        saved = self.observe(1, count=None)
        before, original = self.db.total_changes, deepcopy(self.values)
        with patch.object(packets.home, "history", wraps=packets.home.history) as read:
            plain = self.w.write("prescription.preview", dict(values=self.values, entry_summary=True))
            self.assertNotIn("packet_references", plain["entry_summary"])
            read.assert_not_called()
            actual = self.w.write("prescription.preview", dict(values=self.values, entry_summary=True,
                                                               packet_references=True))
            self.assertEqual(read.call_count, 1)
        summary = actual["entry_summary"]
        record, = summary.pop("packet_references")
        self.assertEqual(plain, actual)
        self.assertEqual(self.values, original)
        self.assertEqual(before, self.db.total_changes)
        changed, = [ref for ref in summary["change_references"] if ref["current_position"] == 1]
        self.assertEqual(changed["previous_source"]["position"], 2)
        self.assertEqual(record, dict(reference_ids=[changed["reference_id"]], timing="morning",
                                      starts_on="2026-12-01", ends_on="2026-12-07",
                                      observation_id=saved["observation_id"], observation_version=saved["version"]))

    def test_shared_packet_keeps_distinct_references_and_withdrawal_removes_them(self):
        self.order()
        saved = self.observe(0, 1)
        summary = self.preview()
        item, = summary["packet_references"]
        self.assertEqual(len(item["reference_ids"]), 2)
        self.assertCountEqual(item["reference_ids"], [r["reference_id"] for r in summary["change_references"]])
        fixtures._save(self.db, dict(actor=self.w.actor, request_key=fixtures._key(),
                                     supersedes=saved["observation_id"], expected_version=saved["version"],
                                     cancelled=True, reason="合成の取消", values=dict(
                                         patient_id=self.w.pid, visit_id=self.visit["visit_id"],
                                         visit_version=self.visit["version"])))
        self.assertEqual(self.preview()["packet_references"], [])

    def test_order_not_started_or_cancelled_is_unverified(self):
        self.observe(0)
        self.assertEqual(self.preview()["packet_references"], [])
        order = self.order()
        self.assertTrue(self.preview()["packet_references"])
        self.w.write("dispensing.cancel", dict(id=order["order_id"], expected_version=order["version"],
                                               reason="合成の取消"))
        self.assertEqual(self.preview()["packet_references"], [])

    def test_only_active_pharmacist_in_scope_and_unambiguous_request(self):
        self.order()
        self.observe(0)
        clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        with patch.object(packets, "_ordered_course", side_effect=AssertionError):
            self.assertNotIn("packet_references", self.preview(actor=clerk, extra=dict(actor=self.w.actor)))
            self.assertNotIn("packet_references", self.preview(method="none"))
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                self.preview(allowed=set())
            for fields in (dict(packet_references=1), dict(entry_summary=False), dict(review_carryover=True),
                           dict(rp_split_preview=True)):
                with self.subTest(fields=fields), self.assertRaises(InvalidFields):
                    self.preview(extra=fields)

    def test_evening_change_only_links_the_evening_packet_not_morning_doses(self):
        group = dict(group_no=1, kind="separate", positions=[1, 2], timings=["evening"])
        lines = [registration._drug(key, slots=("morning", "evening"), days=7, started_on="2026-12-01",
                                   ended_on="2026-12-07") for key in "AB"]
        self.w.update(self.case.old, lines=lines, prep_groups=[dict(group, note="合成の旧指示")], mixes=[])
        self.order()
        self.observe(0, 1)
        saved = self.observe(0, 1, timing="evening")
        self.values = self.w.values("2026-12-08", [dict(line, started_on=None, ended_on=None) for line in lines],
                                    prep_groups=[dict(group, note="合成の新指示")])
        summary = self.preview()
        record, = summary["packet_references"]
        self.assertEqual(record["observation_id"], saved["observation_id"])
        self.assertEqual(record["timing"], "evening")
        self.assertEqual(len(record["reference_ids"]), 2)
        self.assertEqual(summary["change_summary"]["affected_drug_count"], 2)

    def test_timed_replacement_keeps_the_current_rp_with_its_packet_references(self):
        lines = [registration._drug(key, slots=("morning", "evening"), days=7, started_on="2026-12-01",
                                   ended_on="2026-12-07") for key in "AB"]
        old = self.w.update(self.case.old, lines=lines, prep_groups=[], mixes=[])
        self.order()
        self.observe(0, 1)
        self.observe(0, 1, timing="evening")
        change = dict(relation="replace", role="temporary", position=2, confirmation="confirmed",
                      previous=dict(prescription_id=self.key, version=old["version"], position=2),
                      starts_on="2026-12-03", first_timing="evening", ends_on="2026-12-04", last_timing="morning",
                      evidence="prescription")
        self.values = self.w.values("2026-12-02", lines, changes=[change])
        writes = self.db.total_changes
        summary = self.preview()
        self.assertEqual(self.db.total_changes, writes)
        ref, = summary["change_references"]
        group, = summary["grouped_changes"]["groups"]
        item, = group["items"]
        self.assertEqual((ref["current_position"], ref["rp_no"], item["rp_no"]), (2, 1, 1))
        self.assertEqual((ref["before_ref"]["version"], ref["before_ref"]["position"]), (old["version"], 2))
        self.assertEqual(group["effective_period"], {k: change[k] for k in ("starts_on", "first_timing", "ends_on", "last_timing")})
        self.assertCountEqual([(p["timing"], p["reference_ids"]) for p in summary["packet_references"]],
                              [(t, [ref["reference_id"]]) for t in ("morning", "evening")])

    def test_previous_order_does_not_establish_the_corrected_edition(self):
        self.order()
        self.observe(0)
        self.assertTrue(self.preview()["packet_references"])
        self.w.update(self.case.old, note="合成の訂正")
        self.observe(0)
        result = self.preview()
        self.assertTrue(result["change_references"])
        self.assertEqual(result["packet_references"], [])

    def test_no_per_drug_history_fetch_for_sixty_changes(self):
        calls = []
        for size in (1, 60):
            self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
            lines = [dict(registration._drug("A", days=7, started_on="2026-12-01", ended_on="2026-12-07"),
                          drug_code=str(690000001 + i), drug_name=f"合成薬{i}") for i in range(size)]
            self.key = self.w.create("2026-12-01", lines)["prescription_id"]
            self.order()
            self.values = self.w.values("2026-12-08", [dict(row, started_on=None, ended_on=None,
                                        dosage=dict(row["dosage"], amount="2")) for row in reversed(lines)])
            queries = []
            self.db.set_trace_callback(lambda sql: queries.append(sql.split()[0]) if sql.strip() else None)
            try:
                result = self.preview()
            finally:
                self.db.set_trace_callback(None)
            self.assertEqual(len(result["change_references"]), size)
            calls.append(sum(kind.upper() in ("SELECT", "WITH") for kind in queries))
        self.assertGreater(calls[0], 0)
        self.assertEqual(calls[0], calls[1])

    def test_only_doses_between_the_first_and_last_timing_can_link_to_a_week_long_record(self):
        slots = ("morning", "noon", "evening")
        lines = [registration._drug(key, slots=slots, days=7, started_on="2026-12-01", ended_on="2026-12-07")
                 for key in "AB"]
        old = self.w.update(self.case.old, lines=lines, prep_groups=[], mixes=[])
        self.order()
        for slot in slots:
            self.observe(0, timing=slot)
        prior = dict(prescription_id=self.key, version=old["version"], position=1)
        for end, last, expected in (("2026-12-03", "evening", {"evening"}),
                                    ("2026-12-04", "morning", {"evening", "morning"})):
            with self.subTest(end=end):
                change = dict(relation="replace", role="temporary", position=1, previous=prior,
                              starts_on="2026-12-03", first_timing="evening", ends_on=end, last_timing=last,
                              confirmation="confirmed", evidence="prescription")
                self.values = self.w.values("2026-12-03", lines, changes=[change])
                summary = self.preview()
                self.assertCountEqual([row["timing"] for row in summary["packet_references"]], expected)

    def test_same_slot_must_intersect_the_effective_period(self):
        packet = dict(starts_on="2026-12-01", ends_on="2026-12-07")
        period = dict(starts_on="2026-12-07", first_timing="evening", ends_on=None, last_timing=None)
        self.assertFalse(packets._overlaps(period, packet, "morning"))
        self.assertTrue(packets._overlaps(period, packet, "evening"))
        period = dict(starts_on=None, first_timing=None, ends_on="2026-12-01", last_timing="morning")
        self.assertFalse(packets._overlaps(period, packet, "evening"))
        self.assertTrue(packets._overlaps(period, packet, "morning"))
