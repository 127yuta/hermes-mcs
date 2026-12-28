"""処方の見込みと患者ごとの明示記録を混同しない（#627、完全合成）。"""
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import homecare_contact_topics as topics
import homecare_contacts as contacts
import homecare_facilities
import homecare_notices as notices
import homecare_records
from homecare_store import transaction
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_notices as pharmacy
import pharmacy_prescriptions as prescriptions
import pharmacy_receipts as receipts
import pharmacy_supply
from rx_testkit import historical

DAY = "2026-12-20"
PROFILE = "プロフィールに「発行済・未着」"
UNKNOWN = "処方の取込状況を確認できない"
NO_SOURCE = "処方元を確認できない"
STOPPED = "処方の記録が止まっている"
NO_RECORD = "処方の記録がない"
UNMATCHED = "受取あり・処方元未照合"
PENDING = "処方箋を受け取り、処方が未入力"


class ExpectedNoticeStatusTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(folder) / "care.db")))
        self.actor = kit.first_staff(self.db)["staff_id"]

    def enable(self, *rules):
        with transaction(self.db):
            self.db.executemany("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                                "VALUES(?,'pharmacy','true',NULL,1,1)", [(pharmacy.SWITCHES[rule],) for rule in rules])

    def patient(self, rx_status="", **values):
        profile = {"rx_status": rx_status} if rx_status else {}
        return kit.patient(self.db, self.actor, profile=profile, **values)["patient_id"]

    def issue(self, pid, source="合成A院", *, on="2026-12-01", imported=False):
        rx = historical(self.db, {"patient_id": pid, "institution": source, "issued_on": on,
                                  "prescription_kind": "regular", "lines": [{"drug_name": "合成薬", "days": 14}]},
                        actor=self.actor)["prescription_id"]
        if imported:
            with transaction(self.db):
                self.db.execute("UPDATE pharmacy_prescriptions SET entry_method='import' WHERE prescription_id=?", (rx,))
        return rx

    def receive(self, pid, source=""):
        with transaction(self.db):
            return receipts.record_tx(self.db, {"patient_id": pid, "channel": "fax", "institution": source,
                                                "received_at": "2026-12-18T09:00"}, actor=self.actor)["receipt_id"]

    def adjust(self, pid, rx, day="2026-12-17"):
        return pharmacy_supply.adjust(self.db, {"patient_id": pid, "kind": "next", "adjusted_on": day,
                                                "reason": "合成の補正", "basis_prescription_id": rx},
                                      actor=self.actor, registry=kit.REGISTRY)

    def listing(self, today=DAY, **options):
        result = notices.listing(self.db, kit.REGISTRY, today, **options)
        self.assertNotIn("unavailable", result)
        items = [row for row in result["items"] if row["rule"] == pharmacy.OVERDUE]
        counts = {t["label"]: [p["patient_id"] for p in t["patients"]] for t in result.get("tallies", ())}
        return items, counts

    def test_elapsed_days_cannot_establish_import_failure_or_replace_missing_provenance(self):
        self.enable(pharmacy.OVERDUE, pharmacy.RUNOUT)
        manual, imported, unnamed, pending = [self.patient() for _ in range(4)]
        self.issue(manual)
        self.issue(imported, imported=True)
        self.issue(unnamed, "")
        self.issue(pending, imported=True)
        self.receive(pending, "合成A院")
        for pid in (manual, imported, unnamed, pending):
            visits.create(self.db, kit.REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit",
                                                  "visit_date": "2027-01-02"}, actor=self.actor)
        counts = {UNKNOWN: [imported], NO_SOURCE: [unnamed], PENDING: [pending]}
        rows, before = self.listing("2026-12-30")  # 猶予を14日超過
        self.assertEqual([row["patient_id"] for row in rows], [manual])
        self.assertEqual(before, counts)
        self.assertEqual(self.listing("2026-12-31"), ([], counts | {STOPPED: [manual]}))
        runout, = pharmacy.rows(self.db, "2026-12-31")
        self.assertEqual((runout["rule"], runout["patient_id"]), (pharmacy.RUNOUT, pending))
        self.assertEqual(pharmacy.runout_rows(self.db, "2026-12-31", [imported, unnamed, pending]), [runout])
        self.issue(imported, on="2026-12-31")
        self.assertNotIn(UNKNOWN, self.listing("2026-12-31")[1])

    def test_first_import_clears_no_record_but_only_a_profile_edit_clears_explicit_nonreceipt(self):
        self.enable(pharmacy.OVERDUE)
        empty, reported = self.patient(), self.patient("issued")
        self.assertEqual(self.listing(), ([], {NO_RECORD: [empty, reported], PROFILE: [reported]}))

        self.issue(reported, on=DAY, imported=True)
        self.assertEqual(self.listing(), ([], {NO_RECORD: [empty], UNKNOWN: [reported], PROFILE: [reported]}))
        homecare_records.update(self.db, "patient", reported, {"profile": {"rx_status": "received"}},
                                expected_version=1, actor=self.actor, registry=kit.REGISTRY)
        self.assertEqual(self.listing(), ([], {NO_RECORD: [empty], UNKNOWN: [reported]}))

    def test_import_resolves_a_record_gap_only_for_its_source_and_does_not_prove_feed_health(self):
        self.enable(pharmacy.OVERDUE)
        pid = self.patient()
        self.issue(pid)
        day = "2026-12-31"  # 猶予を15日超過。止まっているのは処方の記録で、取込の稼働状況は不明。
        self.assertEqual(self.listing(day), ([], {STOPPED: [pid]}))
        self.issue(pid, "合成B院", on=day)
        self.assertEqual(self.listing(day), ([], {STOPPED: [pid]}))

        renewed = self.issue(pid, on=day, imported=True)
        self.assertEqual(self.listing(day), ([], {UNKNOWN: [pid]}))
        prescriptions.void(self.db, renewed, "duplicate", "", expected_version=1, actor=self.actor)
        self.assertEqual(self.listing(day), ([], {STOPPED: [pid]}))
        prescriptions.restore(self.db, renewed, "合成の復元", expected_version=2, actor=self.actor)
        self.assertEqual(self.listing(day), ([], {UNKNOWN: [pid]}))

    def test_profile_is_one_statement_per_patient_and_does_not_decide_any_sources_receipt(self):
        self.enable(pharmacy.OVERDUE)
        pid = self.patient("issued")
        for source in ("合成A院", "合成B院"):
            self.issue(pid, source)
        for day in ("2026-12-14", "2026-12-15", "2026-12-16"):
            rows, tallies = self.listing(day)
            self.assertEqual(rows, [])
            self.assertEqual(tallies[PROFILE], [pid])
        rows, tallies = self.listing()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("記録が見つかりません" in r["detail"] and "未着" not in r["detail"] for r in rows))
        self.assertEqual(tallies, {PROFILE: [pid]})
        paper = self.receive(pid)
        self.assertEqual(self.listing(), ([], {PROFILE: [pid], UNMATCHED: [pid]}))
        newer = self.issue(pid, on="2026-12-18")
        with transaction(self.db):
            receipts.link_tx(self.db, paper, newer, expected_version=1, actor=self.actor)
        remaining, tallies = self.listing()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining, [r for r in rows if r["detail"].startswith("合成B院")])
        self.assertEqual(tallies, {PROFILE: [pid]})
        homecare_records.update(self.db, "patient", pid, {"profile": {"rx_status": "received"}},
                                expected_version=1, actor=self.actor, registry=kit.REGISTRY)
        self.assertEqual(self.listing(), (remaining, {}))

    def test_profile_is_scoped_and_never_replaces_or_creates_a_prescription_record(self):
        pid = self.patient("issued")
        others = [self.patient(status) for status in ("received", "expected", "unknown", "")]
        self.patient("issued", status="suspended")
        self.patient("issued", status="ended")
        resident = self.patient("issued")
        facility = homecare_facilities.create_facility(self.db, {"name": "合成施設"}, actor=self.actor)
        with transaction(self.db):
            self.db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,'2026-01-01')",
                            (resident, facility["facility_id"]))
        self.assertEqual(self.listing(), ([], {}))
        self.enable(pharmacy.RUNOUT)
        self.assertNotIn(PROFILE, self.listing()[1])
        self.enable(pharmacy.OVERDUE)
        self.assertEqual(self.listing()[1][PROFILE], [pid])
        self.assertEqual(self.listing(patients=[pid]), ([], {PROFILE: [pid], NO_RECORD: [pid]}))
        self.assertEqual(self.listing(patients=others), ([], {NO_RECORD: others}))
        self.assertEqual(self.listing(patients=[]), ([], {}))
        homecare_records.update(self.db, "patient", pid, {"profile": {"rx_status": ""}},
                                expected_version=1, actor=self.actor, registry=kit.REGISTRY)
        self.assertNotIn(PROFILE, self.listing()[1])

    def test_import_and_receipt_in_either_order_require_the_same_match_and_keep_the_other_source_open(self):
        self.enable(pharmacy.OVERDUE)
        for paper_first in (True, False):
            with self.subTest(paper_first=paper_first):
                pid = self.patient()
                self.issue(pid)
                self.issue(pid, "合成B院")

                def current():
                    return self.listing(patients=[pid])

                if paper_first:
                    paper = self.receive(pid, "合成A院")
                    self.assertEqual(current()[1], {PENDING: [pid]})
                rx = self.issue(pid, on="2026-12-17", imported=True)
                if not paper_first:
                    self.assertEqual(current()[1], {UNKNOWN: [pid]})
                    paper = self.receive(pid, "合成A院")
                rows, tallies = current()
                self.assertEqual(len(rows), 1)
                self.assertTrue(rows[0]["detail"].startswith("合成B院"))
                self.assertEqual(tallies, {PENDING: [pid]})
                with transaction(self.db):
                    receipts.link_tx(self.db, paper, rx, expected_version=1, actor=self.actor)
                self.assertEqual(current(), (rows, {UNKNOWN: [pid]}))
                with transaction(self.db):
                    receipts.change_tx(self.db, "receipt.unlink", {"id": paper, "expected_version": 2,
                                                                  "reason": "合成の訂正"}, actor=self.actor)
                self.assertEqual(current(), (rows, {PENDING: [pid]}))
                with transaction(self.db):
                    receipts.change_tx(self.db, "receipt.cancel", {"id": paper, "expected_version": 3,
                                                                  "reason": "合成の取消"}, actor=self.actor)
                self.assertEqual(current(), (rows, {UNKNOWN: [pid]}))

    def test_a_correction_or_restoration_reopens_only_the_changed_prescription(self):
        self.enable(pharmacy.OVERDUE)
        pid = self.patient()
        rx = self.issue(pid)
        self.issue(pid, "合成B院")
        rows, _ = self.listing()
        self.assertEqual(len(rows), 2)

        def acknowledge(key):
            notices.ack(self.db, {"notice_id": key, "note": "合成の確認", "today": DAY, "_registry": kit.REGISTRY},
                        actor=self.actor)

        for row in rows:
            acknowledge(row["notice_id"])
        self.assertEqual(self.listing()[0], [])
        self.adjust(pid, rx)
        corrected, = self.listing()[0]
        self.assertEqual(corrected["due"], "2026-12-17")
        self.assertTrue(corrected["detail"].startswith("合成A院"))
        acknowledge(corrected["notice_id"])
        self.assertEqual(self.listing()[0], [])
        prescriptions.void(self.db, rx, "duplicate", "", expected_version=1, actor=self.actor)
        self.assertEqual(self.listing()[0], [])
        prescriptions.restore(self.db, rx, "合成の復元", expected_version=2, actor=self.actor)
        restored, = self.listing()[0]
        self.assertNotEqual(restored["notice_id"], corrected["notice_id"])
        self.assertTrue(restored["detail"].startswith("合成A院"))
        with self.assertRaisesRegex(ValueError, "not_found"):
            acknowledge(corrected["notice_id"])

    def test_a_legacy_call_stays_open_without_acknowledging_or_borrowing_details_from_a_revision(self):
        now = datetime(2026, 12, 20, 10, tzinfo=visits.SITE_TIME)
        self.enterContext(patch.object(visits, "site_now", return_value=now))
        self.enable(pharmacy.OVERDUE)
        pid = self.patient()
        rx = self.issue(pid)
        old, = self.listing()[0]
        key = old["notice_id"]
        self.assertEqual(key, f"pharmacy:pharmacy.rx_overdue:patient:{pid}/prescription:{rx}")
        values = {"purpose": "core.other", "recipient_kind": "patient", "recipient_id": pid, "channel": "phone",
                  "direction": "out", "result": "waiting", "contacted_at": DAY + "T09:00", "notice_key": key}
        with transaction(self.db):
            call = contacts.record_tx(self.db, kit.REGISTRY, pid, values, actor=self.actor)
        notices.ack(self.db, {"notice_id": key, "note": "合成の確認", "today": DAY, "_registry": kit.REGISTRY},
                    actor=self.actor)
        self.adjust(pid, rx)
        current, = self.listing()[0]
        self.assertNotEqual(current["notice_id"], key)
        self.assertNotIn(key, notices.answered_ids(current))
        self.assertEqual(topics._notices(self.db, kit.REGISTRY, pid, [call], DAY), ({}, set(), set()))
        with self.assertRaises(homecare_records.InvalidFields), transaction(self.db):
            contacts.record_tx(self.db, kit.REGISTRY, pid, values, actor=self.actor)

        def open_calls(day):
            return [r["contact_id"] for r in contacts.open_followups(self.db, kit.REGISTRY, today=day)["items"]]

        before = self.db.total_changes
        contacts.settle(self.db, kit.REGISTRY, actor=self.actor)
        self.assertEqual(open_calls(DAY), [call["contact_id"]])
        self.assertEqual(open_calls("2027-01-20"), [call["contact_id"]])  # 日数だけでは解消しない
        self.assertEqual(self.db.total_changes, before)
        revised_key = current["notice_id"]
        with transaction(self.db):
            revised = contacts.record_tx(self.db, kit.REGISTRY, pid, {**values, "notice_key": revised_key}, actor=self.actor)
        self.assertCountEqual(open_calls(DAY), [call["contact_id"], revised["contact_id"]])
        active, settled, failed = topics._notices(self.db, kit.REGISTRY, pid, [call, revised], DAY)
        self.assertEqual((set(active), settled, failed), ({revised_key}, set(), set()))
        self.issue(pid, "合成B院")
        self.issue(self.patient())
        self.issue(pid, on="2026-12-19")  # A院だけ更新。ほかの患者・処方の同種の通知は続く
        self.assertEqual(len(self.listing()[0]), 2)
        self.assertEqual(open_calls(DAY), [])
        contacts.settle(self.db, kit.REGISTRY, actor=self.actor)
        contacts.settle(self.db, kit.REGISTRY, actor=self.actor)
        self.assertCountEqual([tuple(r) for r in self.db.execute("SELECT notice_key,settles_id FROM contact_logs")],
                              [(key, None), (key, call["contact_id"]), (revised_key, None), (revised_key, revised["contact_id"])])

    def test_only_an_explicit_same_patient_same_rule_revision_keeps_the_original_matter_open(self):
        original = "patient:7/subject:23"
        prefix = "clinic:clinic.reminder:"
        prior = prefix + original
        revision = f"2/{DAY}/revision-of:{original}"
        candidates = {prior, prefix + "patient:7/subject:2", prefix + "patient:8/subject:23",
                      prefix + f"1/{DAY}/revision-of:{original}", "clinic:clinic.other:" + original,
                      "other:other.reminder:" + original}

        def standing(key, patient=7):
            row = {"key": key, "patient_id": patient, "due": DAY, "notice_id": prefix + key,
                   "module": "clinic", "rule": "clinic.reminder"}
            with patch.object(notices, "compute", return_value=[row]):
                return notices.standing_ids(self.db, kit.REGISTRY, DAY, candidates, unavailable=[])

        self.assertEqual(standing(revision), {prior})
        self.assertEqual(standing(revision, patient=8), set())
        for invalid in (f"{original}/2/{DAY}", f"2/2026-12-19/revision-of:{original}", f"0/{DAY}/revision-of:{original}",
                        f"invalid/{DAY}/revision-of:{original}"):
            self.assertEqual(standing(invalid), set())
