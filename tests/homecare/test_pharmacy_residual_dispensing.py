"""残薬調整の5層を、合成の処方・照会・自局手帳を保存した一時台帳で照合する。"""
from contextlib import ExitStack
from dataclasses import replace
from itertools import product
from unittest import TestCase
from unittest.mock import patch

import homecare_auth
import homecare_links
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_dispensing_sources as sources
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
from pharmacy_residual_dispensing import read_basis
from rx_testkit import historical, line
from techo_testkit import encode, example, oral_rp
from test_pharmacy_dispensing_ordered_pairs import _pairs
import test_pharmacy_paper_trace as trace


def _drug(n=1, days=28, rp=1):
    return line(f"合成薬{'AB'[n - 1]}錠５ｍｇ", rp, drug_code=f"69000000{n}", days=days, started_on="2027-01-04")


class ResidualDispensing(TestCase):
    def setUp(self):
        case = trace.TestPaperTrace()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.db, self.actor, self.patient = case.db, case.actor, case.pid
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.access = {"actor": self.actor, "allowed": {11}}

    def issue(self, *lines, **extra):
        values = {"patient_id": self.patient, "issued_on": "2027-01-04", "lines": list(lines), **extra}
        preview = prescriptions.draft(self.db, values)
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=preview["digest"])["prescription_id"]

    def read(self, pid, **options):
        before = self.db.total_changes
        try:
            with homecare_auth.bounded("read_only"):
                return read_basis(self.db, self.patient, pid, **(self.access | options))
        finally:
            self.assertEqual(self.db.total_changes, before)

    def link(self, pid, *, day=4, lines=None, pairs=None, dose_facts=None, version=1):
        book = example(date=f"R0901{day:02}")[:7] + (lines or oral_rp(days=20, amount="1"))
        draft, = session.scan(self.db, kit.REGISTRY, {"patient_id": self.patient, "symbols": [(encode(book), None)]},
                              staff_id=self.actor, **self.access)["drafts"]
        rid = draft["read_id"]
        access = {**self.access, "expected_patient_version": 1}
        with transaction(self.db):
            with ExitStack() as mocks:
                if dose_facts:
                    read = session.STORE.read(rid, staff_id=self.actor, patient_id=self.patient, allowed=frozenset({11}))
                    rows = tuple(replace(row, **facts) for row, facts in zip(read.source_lines, dose_facts, strict=True))
                    mocks.enter_context(patch.object(session.STORE, "read", return_value=replace(read, source_lines=rows)))
                key = sources.create_tx(self.db, kit.REGISTRY, self.patient, rid, **access)["read_source_id"]
            lifecycle.change_tx(self.db, kit.REGISTRY, self.patient, key, **access, action="link", expected_version=1,
                                prescription_id=pid, prescription_version=version, pairs=pairs or _pairs(1))
        return key

    def inquiry(self, op, row=None, **values):
        if row:
            values.update(id=row["inquiry_id"], expected_version=row["version"])
        with transaction(self.db):
            return inquiries.write_tx(self.db, "inquiry." + op, values, actor=self.actor, registry=kit.REGISTRY)

    def answered(self, pid, drug):
        request = self.inquiry("save", values={"patient_id": self.patient, "prescription_id": pid, "kind": "inquiry",
                               "category": "residual", "target_drug": drug, "content": "合成の照会",
                               "rationale": "合成の調整理由", "to_whom": "合成医", "channel": "phone"})
        sent = self.inquiry("send", request, sent_at="2027-01-04T08:00")
        return self.inquiry("answer", sent, answered_at="2027-01-04T09:00", answer=f"{drug}を21日", answer_source="合成医")

    def assert_days(self, result, *expected):
        fields = [r["days_comparison"] for r in result["explicit_deliveries"]]
        self.assertEqual([(f["prescription"], f["status"]) for f in fields], list(expected))

    def test_paper_edit_answer_partial_and_delivery_stay_separate(self):
        paper = {"residual_instruction": "inquiry", "lines": [
            {"drug_name": d["drug_name"], "drug_code": d["drug_code"], "days": 28, "rp_no": 1,
             "origin_position": pos, "origin_key": f"1:{pos}"} for pos, d in enumerate((_drug(), _drug(2)), 1)]}
        pid = self.issue(_drug(), _drug(2), paper_origin=paper)
        first = self.read(pid)
        original = first["original_prescription"]["lines"][0]
        self.assertEqual(original["paper_origin_line"]["days"], 28)
        self.assertEqual(first["original_instructions"]["status"], "inquiry")
        edit = {"expected_version": 1, "entered_values": [{"position": 1, "days": 21}]}
        draft = self.read(pid, **edit)
        self.assertEqual(draft["entered_values"][0]["line_key"], original["line_key"])
        self.assertEqual(draft["dispensing_plan"][0]["days"], 28)
        self.assertEqual(draft["inquiries"]["items"], [])
        answer = self.answered(pid, original["drug_name"])
        answered = self.read(pid, **edit)
        self.assertEqual(answered["inquiries"]["undecided_count"], 1)
        self.assertEqual(answered["dispensing_plan"], draft["dispensing_plan"])
        after = self.issue(_drug(days=21), _drug(2, rp=2), institution="合成診療所")
        self.inquiry("resolve", answer, status="partial", reflected_prescription_id=after, reflected_scope="pos:1")
        resolved = self.read(pid, **edit)
        self.assertEqual([r["days"] for r in resolved["dispensing_plan"]], [21, 28])
        self.assertEqual(resolved["explicit_deliveries"], [])
        self.link(pid, lines=oral_rp(days=19), pairs=[*_pairs(1), {"prescription_position": 2, "unmatched_reason": "missing"}])
        inputs = {**edit, "explicit_deliveries": [{"line_key": original["line_key"], "days": 20}]}
        final = self.read(pid, **inputs)
        self.assertEqual(final, self.read(pid, **inputs))
        self.assertEqual(final["original_prescription"], first["original_prescription"])
        self.assertEqual(final["entered_values"][0]["days"], 21)
        a, b = final["effective_after_inquiry"]["lines"]
        self.assertEqual((a["original_days"], a["days"], a["ended_on"], b["days"], b["ended_on"]),
                         (28, 21, "2027-01-24", 28, "2027-01-31"))
        self.assertEqual((a["reason"], a["split_from_original_rp"]), ("合成の調整理由", 1))
        self.assertEqual(final["dispensing_plan"], resolved["dispensing_plan"])
        record, missing = final["dispensing_records"]
        self.assertEqual(record["days"], 19)
        self.assertEqual((missing["not_dispensed"], missing["discontinued"], missing["days"]), (True, False, None))
        delivered, = final["explicit_deliveries"]
        self.assertEqual((delivered["position"], delivered["days"], delivered["split_original_rp"]), (1, 20, False))
        self.assert_days(final, (28, "different"))
        for days, status in ((21, "different"), (28, "same")):
            with self.subTest(delivered_days=days):
                row = dict(inputs["explicit_deliveries"][0], days=days)
                self.assert_days(self.read(pid, **edit, explicit_deliveries=[row]), (28, status))
        self.assertEqual(self.read(after)["dispensing_records"], [])
        self.assertNotEqual(final["revision"], self.read(pid, **edit)["revision"])
        self.inquiry("resolve", self.answered(pid, original["drug_name"]), status="partial",
                     reflected_prescription_id=after, reflected_scope="pos:1")
        self.assert_days(self.read(pid, **inputs), (None, "unknown"))

    def test_deliveries_follow_sent_days_after_reordering_and_reflection(self):
        drug_a, drug_b = _drug()["drug_name"], _drug(2)["drug_name"]
        for same_rx, overlap in product((True, False), repeat=2):
            pid = self.issue(_drug(), _drug(2, 28 if overlap else 14, 2))
            scope = drug_a + "、" + drug_b if overlap else drug_a
            answer = self.answered(pid, scope)
            rival = self.answered(pid, drug_b) if overlap else None
            b_days = 21 if overlap else 14
            revised = [_drug(2, b_days), dict(_drug(days=21, rp=2), started_on="2027-01-05")]
            if same_rx:
                prescriptions.update(self.db, pid, {"lines": revised, "prep_groups": [], "mixes": []},
                                     expected_version=1, actor=self.actor)
                target, version = pid, 2
                check = self.read(pid, expected_version=2, explicit_deliveries=[{"position": 2, "days": 21}])
                self.assert_days(check, (None, "unknown"))
            else:
                target, version = self.issue(*revised), 1
            resolved = self.inquiry("resolve", answer, status="partial", reflected_prescription_id=target, reflected_scope=scope)
            if rival:
                self.inquiry("resolve", rival, status="partial", reflected_prescription_id=target, reflected_scope=drug_b)
            for days, status in ((21, "different"), (28, "same")):
                with self.subTest(same_rx=same_rx, overlap=overlap, days=days):
                    rows = [{"position": 2, "days": days}, {"position": 1, "days": b_days}]
                    result = self.read(target, expected_version=version, explicit_deliveries=rows)
                    b, a = result["effective_after_inquiry"]["lines"]
                    self.assertEqual((b["days"], a["days"], a["started_on"], a["ended_on"]),
                                     (b_days, 21, "2027-01-05", "2027-01-25"))
                    if overlap:
                        self.assertEqual([i["resolution"] for i in result["inquiries"]["items"]], ["conflict", "conflict"])
                        self.assertEqual(result["effective_after_inquiry"]["applied_inquiry_ids"], [])
                        self.assertEqual([r["days"] for r in result["dispensing_plan"]], [None, 21])
                    self.assert_days(result, (None, "unknown") if overlap else (14, "same"), (28, status))
            for sent, digest in ((None, resolved["prescription_digest"]), (1, "mismatch")):
                self.db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=?,prescription_digest=? WHERE inquiry_id=?",
                                (sent, digest, answer["inquiry_id"]))
                result = self.read(target, expected_version=version, explicit_deliveries=[{"position": 2, "days": 21}])
                self.assert_days(result, (None, "unknown"))

    def test_multiple_sources_keep_every_pair_and_only_selected_live_documents_are_rechecked(self):
        pid, other = self.issue(_drug()), self.issue(_drug(2), institution="合成別院")
        self.link(other)
        late = self.link(pid, day=6, lines=oral_rp(1) + oral_rp(2), pairs=_pairs(1, 1)[::-1])
        early = self.link(pid, day=5)
        void = self.link(pid, day=7)
        with transaction(self.db):
            lifecycle.change_tx(self.db, kit.REGISTRY, self.patient, void, **self.access, expected_patient_version=1,
                                expected_version=2, action="void", reason="duplicate")
        self.assertIsNotNone(self.db.execute("SELECT released_at FROM pharmacy_read_sources WHERE read_source_id=?",
                                             (void,)).fetchone()[0])
        with patch.object(sources, "outdated_sources", wraps=sources.outdated_sources) as checked:
            records = self.read(pid)["dispensing_records"]
        self.assertEqual([h["read_source_id"] for h in checked.call_args.args[2]], [early, late])
        self.assertEqual([(r["read_source_id"], r["source_position"]) for r in records], [(early, 1), (late, 1), (late, 2)])
        self.assertEqual(records, self.read(pid)["dispensing_records"])
        self.assertFalse(any(r["recheck_required"] or r["receipt_confirmed"] or r["intake_confirmed"] for r in records))
        # Project a legacy writer that did not flag the changed prescription.
        self.db.execute("UPDATE pharmacy_prescriptions SET issued_on='2027-01-03' WHERE prescription_id=?", (pid,))
        self.assertTrue(all(r["state"] == "stale" and r["recheck_required"] for r in self.read(pid)["dispensing_records"]))
        self.assertFalse(self.read(other)["dispensing_records"][0]["recheck_required"])
        prescriptions.update(self.db, pid, {"prep_groups": [], "mixes": [], "lines": [_drug(2)]},
                             expected_version=1, actor=self.actor)
        changed = self.read(pid)
        self.assertEqual(changed["dispensing_records"], [])
        self.assertEqual([r["read_source_id"] for r in changed["stale_unmatched"]], [early, late, late])
        for row in changed["stale_unmatched"]:
            self.assertEqual((row["version"], row["linked_version"], row["reviewed_position"]), (3, 2, 1))
            self.assertTrue(row["recheck_required"])
            self.assertNotIn("line_key", row)
            self.assertFalse(row["fields"])

    def test_released_or_non_book_origin_is_excluded_even_with_a_live_link(self):
        pid = self.issue(_drug())
        retained, released, foreign_kind = [self.link(pid, day=day) for day in (4, 5, 6)]
        # A view presents inconsistent historical rows without changing the ledger's ownership triggers.
        self.db.execute(f"""CREATE TEMP VIEW pharmacy_read_sources AS
            SELECT read_source_id, patient_id,
                CASE WHEN read_source_id={released} THEN 1 ELSE released_at END AS released_at,
                CASE WHEN read_source_id={foreign_kind} THEN 'rx' ELSE read_source_kind END AS read_source_kind
            FROM main.pharmacy_read_sources""")
        record, = self.read(pid)["dispensing_records"]
        self.assertEqual(record["read_source_id"], retained)

    def test_dose_comparisons_do_not_invent_a_basis_potency_or_amount(self):
        pid = self.issue(_drug())
        rows = oral_rp(1) + oral_rp(2) + oral_rp(3) + oral_rp(4, unit="mg")
        rows += [r.replace("日分", "回分") for r in oral_rp(5, form="3")] + oral_rp(6) + oral_rp(7)
        facts = [{"potency": False}, {"potency": True}, {}, {"potency": False}, {"potency": False},
                 {"potency": False, "unknown_reasons": ("amount",)},
                 {"potency": False, "quantity_unit": "不明", "amount_basis": "unknown",
                  "unknown_reasons": ("quantity", "amount_basis")}]
        self.link(pid, lines=rows, pairs=_pairs(*([1] * len(facts))), dose_facts=facts)
        records = self.read(pid)["dispensing_records"]
        changed, potency, absent, unit, basis, unknown, uncertain = [r["fields"] for r in records]
        for row, key in ((changed, "amount"), (potency, "potency"), (unit, "unit"), (basis, "amount_basis")):
            self.assertEqual(row[key]["status"], "different", key)
        self.assertEqual(absent["potency"]["status"], "unknown")
        self.assertEqual(records[5]["source"]["unknown_reasons"], ["amount"])
        self.assertEqual(uncertain["amount_basis"]["status"], "unknown")
        self.assertIsNone(records[6]["days"])
        for field in (potency, absent, unit, basis, unknown, uncertain):
            self.assertEqual(field["amount"]["status"], "unknown")

    def test_incomparable_and_old_rows_are_not_zero_or_a_delivery(self):
        pid = historical(self.db, {"patient_id": self.patient, "issued_on": "2027-01-04",
                                   "lines": [{"drug_name": "合成旧薬"}]}, actor=self.actor)["prescription_id"]
        self.link(pid, pairs=[{"source_position": 1, "unmatched_reason": "added"},
                              {"prescription_position": 1, "unmatched_reason": "incomparable"}])
        kit.old_row(self.db, "pharmacy_dispensing_orders", patient_id=self.patient, prescription_id=pid,
                    step="set", status="ready", kind="regular", priority="normal", created_by=self.actor)
        result = self.read(pid)
        self.assertIsNone(result["dispensing_plan"][0]["days"])
        self.assertFalse(result["receipt_confirmed"] or result["intake_confirmed"] or result["explicit_deliveries"])
        unmatched = next(r for r in result["dispensing_records"] if r["position"] == 1)
        self.assertEqual((unmatched["not_dispensed"], unmatched["discontinued"], unmatched["days"]), (False, False, None))

    def test_delivery_amount_and_count_details_survive_the_basis_read_for_quantity_review(self):
        pid = self.issue(_drug())
        cases = ({"position": 1, "days": 21},
                 {"position": 1, "amount": "41", "unit": "錠"},
                 {"position": 1, "amount": "43", "unit": "錠"},
                 {"position": 1, "days": 21, "amount": "43", "unit": "錠"})
        for row in cases:
            with self.subTest(row=row):
                result = self.read(pid, expected_version=1, explicit_deliveries=[row])
                delivered, = result["explicit_deliveries"]
                for key, value in row.items():
                    self.assertEqual(delivered[key], value)
                self.assertEqual(delivered["line_key"], result["original_prescription"]["lines"][0]["line_key"])
                self.assertFalse(delivered["split_original_rp"])

    def test_delivery_only_does_not_split_and_inputs_bind_to_actual_positions_and_version(self):
        pid = self.issue(_drug(), _drug(2))
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=5 WHERE prescription_id=? AND position=2", (pid,))
        self.link(pid, pairs=[*_pairs(5), {"prescription_position": 1, "unmatched_reason": "partial"}])
        key = self.read(pid)["original_prescription"]["lines"][1]["line_key"]
        supplied = {"line_key": key, "days": 20}
        result = self.read(pid, expected_version=1, explicit_deliveries=[supplied])
        self.assertFalse(result["split_original_rp"])
        self.assertEqual([r["days"] for r in result["dispensing_plan"]], [28, 28])
        self.assertEqual(result["explicit_deliveries"][0]["position"], 5)
        self.assertEqual(result["dispensing_records"][1]["line_key"], key)
        self.assertFalse(result["dispensing_records"][0]["not_dispensed"])
        with self.assertRaises(InvalidFields):
            self.read(pid, expected_version=1, entered_values=[supplied, {"position": 5, "days": 21}])
        for invalid in ({"position": 2}, {"position": True}, {"line_key": "rx:999:pos:5"},
                        {"days": 0}, {"days": -1}, {"unit": "錠", "amount": "-1"}, {"receipt_confirmed": True}):
            with self.assertRaises(InvalidFields):
                self.read(pid, expected_version=1, explicit_deliveries=[supplied | invalid])
        with self.assertRaises(Conflict):
            self.read(pid, expected_version=2, entered_values=[supplied])
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(pid, allowed={12})
        with self.assertRaises(ValueError):
            self.read(pid, actor=None)
        other = kit.patient(self.db, self.actor)["patient_id"]
        with self.assertRaisesRegex(ValueError, "not_found"):
            read_basis(self.db, other, pid, actor=self.actor, allowed=None)
        prescriptions.void(self.db, pid, "wrong_patient", "", actor=self.actor, expected_version=1)
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(pid)
