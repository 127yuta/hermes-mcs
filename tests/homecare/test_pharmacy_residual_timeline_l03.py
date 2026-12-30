"""L03 照会後に電子お薬手帳QRが届いても、原処方・照会後・調剤記録の日数を分けて保つ。"""
from unittest import TestCase

import homecare_auth
import homecare_links
from homecare_store import transaction
import homecare_testkit as kit
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_dispensing_sources as sources
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_residual_reconciliation as reconciliation
import rx_timeline_cases as catalog
from rx_testkit import line
from techo_testkit import encode, example, oral_rp
from test_pharmacy_dispensing_ordered_pairs import _pairs
import test_pharmacy_paper_trace as trace

DAY = "2027-01-04"


def _drug(n=1, days=28, rp=1):
    return line(f"合成薬{'AB'[n - 1]}錠５ｍｇ", rp, drug_code=f"69000000{n}", days=days, started_on=DAY)


def _paper_origin(*drugs):
    return {"residual_instruction": "inquiry", "lines": [
        {"drug_name": drug["drug_name"], "drug_code": drug["drug_code"], "days": 28, "rp_no": drug["rp_no"],
         "origin_position": pos, "origin_key": f"{drug['rp_no']}:1"} for pos, drug in enumerate(drugs, 1)]}


class ResidualTimelineL03(TestCase):
    def setUp(self):
        case = trace.TestPaperTrace()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.db, self.actor, self.patient = case.db, case.actor, case.pid
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.access = {"actor": self.actor, "allowed": {11}}
        self.fixture = catalog.replay("L03")

    def issue(self, *lines):
        values = {"patient_id": self.patient, "issued_on": DAY, "lines": list(lines),
                  "paper_origin": _paper_origin(*lines)}
        preview = prescriptions.draft(self.db, values)
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=preview["digest"])

    def read(self, rx):
        before = self.db.total_changes
        try:
            with homecare_auth.bounded("read_only"):
                return reconciliation.read(self.db, self.patient, rx["prescription_id"], registry=kit.REGISTRY,
                                           expected_version=rx["version"], **self.access)
        finally:
            self.assertEqual(self.db.total_changes, before)

    def inquiry(self, op, row=None, **values):
        if row:
            values.update(id=row["inquiry_id"], expected_version=row["version"])
        with transaction(self.db):
            return inquiries.write_tx(self.db, "inquiry." + op, values, actor=self.actor, registry=kit.REGISTRY)

    def answer_l03(self, rx, drug_name):
        request = self.inquiry("save", values={"patient_id": self.patient, "prescription_id": rx["prescription_id"],
                               "kind": "inquiry", "category": "residual", "target_drug": drug_name,
                               "content": "合成の残薬照会", "rationale": "合成の調整理由",
                               "to_whom": "合成医", "channel": "phone"})
        sent = self.inquiry("send", request, sent_at=DAY + "T09:00")
        return self.inquiry("answer", sent, answered_at=DAY + "T10:00", answer="合成薬Aを21日", answer_source="合成医")

    def link_book(self, rx):
        rows = example(date="R090104")[:7]
        rows += oral_rp(1, name="合成薬A錠５ｍｇ", days=28) + oral_rp(2, name="合成薬B錠５ｍｇ", code="690000002", days=28)
        draft, = session.scan(self.db, kit.REGISTRY, {"patient_id": self.patient, "symbols": [(encode(rows), None)]},
                              staff_id=self.actor, **self.access)["drafts"]
        access = {**self.access, "expected_patient_version": 1}
        with transaction(self.db):
            key = sources.create_tx(self.db, kit.REGISTRY, self.patient, draft["read_id"], **access)["read_source_id"]
            lifecycle.change_tx(self.db, kit.REGISTRY, self.patient, key, **access, action="link", expected_version=1,
                                prescription_id=rx["prescription_id"], prescription_version=rx["version"],
                                pairs=_pairs(1, 2))
        return key

    def test_late_book_record_does_not_replace_the_answered_reduction(self):
        facts = self.fixture["expected"]["facts"]
        self.assertEqual(facts, {"original": 28, "answered": 21, "book": 28})
        rx = self.issue(_drug(), _drug(2, rp=2))
        answer = self.answer_l03(rx, "合成薬A錠５ｍｇ")

        pending = self.read(rx)
        counts = pending["basis"]["inquiries"]
        self.assertEqual((counts["unanswered_count"], counts["undecided_count"]), (0, 1))
        pending_a, pending_z = pending["basis"]["effective_after_inquiry"]["lines"]
        pending_a = (pending_a["original_days"], pending_a["days"], pending_a["applied_inquiry_id"])
        pending_z = (pending_z["original_days"], pending_z["days"], pending_z["applied_inquiry_id"])
        expected_pending = (facts["original"], facts["original"], None)
        self.assertEqual((pending_a, pending_z), (expected_pending, expected_pending))
        self.assertEqual(pending["basis"]["dispensing_records"], [])

        correction = {"lines": [_drug(days=21), _drug(2, rp=2)], "prep_groups": [], "mixes": [],
                      "paper_origin": rx["paper_origin"]}
        preview = prescriptions.draft(self.db, correction, prescription_id=rx["prescription_id"],
                                      expected_version=rx["version"])
        corrected = prescriptions.update(self.db, rx["prescription_id"], correction, expected_version=rx["version"],
                                         expected_digest=preview["digest"], actor=self.actor)
        self.assertEqual((rx["version"], corrected["version"]), (1, 2))
        resolved = self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"],
                                reflected_scope="合成薬A錠５ｍｇ")
        self.assertEqual((resolved["sent_prescription_version"], resolved["reflected_version"]), (1, 2))
        reflected = self.read(corrected)
        self.link_book(corrected)
        result = self.read(corrected)
        self.assertEqual(result, self.read(corrected))

        basis = result["basis"]
        self.assertEqual(basis["effective_after_inquiry"]["lines"],
                         reflected["basis"]["effective_after_inquiry"]["lines"])
        self.assertEqual(basis["dispensing_plan"], reflected["basis"]["dispensing_plan"])
        original_a, original_z = basis["original_prescription"]["lines"]
        self.assertEqual((original_a["paper_origin_line"]["days"], original_z["paper_origin_line"]["days"]),
                         (facts["original"], facts["original"]))
        inquiry, = basis["inquiries"]["items"]
        self.assertEqual((inquiry["inquiry_id"], inquiry["resolution"], inquiry["reason"]),
                         (resolved["inquiry_id"], "applied", None))
        self.assertEqual(basis["inquiries"]["undecided_count"], 0)

        effective = {row["position"]: row for row in basis["effective_after_inquiry"]["lines"]}
        self.assertEqual((effective[1]["original_days"], effective[1]["days"], effective[1]["applied_inquiry_id"]),
                         (facts["original"], facts["answered"], resolved["inquiry_id"]))
        self.assertEqual((effective[2]["original_days"], effective[2]["days"], effective[2]["applied_inquiry_id"]),
                         (facts["original"], facts["original"], None))
        plan = {row["position"]: row for row in basis["dispensing_plan"]}
        self.assertEqual((plan[1]["days"], plan[2]["days"]), (facts["answered"], facts["original"]))

        records = {row["position"]: row for row in basis["dispensing_records"]}
        self.assertEqual(set(records), {1, 2})
        self.assertEqual((records[1]["days"], records[2]["days"]), (facts["book"], facts["book"]))
        self.assertEqual((records[1]["fields"]["days"]["status"], records[2]["fields"]["days"]["status"]),
                         ("different", "same"))
        self.assertEqual((records[1]["fields"]["days"]["prescription"], records[1]["fields"]["days"]["source"]),
                         (facts["answered"], facts["book"]))
        for row in records.values():
            self.assertFalse(row["receipt_confirmed"] or row["intake_confirmed"])
            self.assertFalse(row["recheck_required"] or row["not_dispensed"] or row["discontinued"])
        self.assertFalse(basis["receipt_confirmed"] or basis["intake_confirmed"])

        lines = {row["position"]: row for row in result["lines"]}
        self.assertEqual((lines[1]["original_days"], lines[1]["effective_days"], lines[1]["disp_days"]),
                         (facts["original"], facts["answered"], None))
        self.assertEqual((lines[2]["original_days"], lines[2]["effective_days"], lines[2]["disp_days"]),
                         (facts["original"], facts["original"], None))
        self.assertEqual((lines[1]["route"], lines[1]["prior_inquiry_id"]), ("prior_inquiry", resolved["inquiry_id"]))
        self.assertIsNone(lines[2]["prior_inquiry_id"])
        self.assertEqual((lines[1]["double_reduction_guard"], lines[2]["double_reduction_guard"]), (True, False))
        for row in lines.values():
            self.assertFalse(row["zero_delivery_check"] or row["delivery_conflict"] or row["not_dispensed"])
