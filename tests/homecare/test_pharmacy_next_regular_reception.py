"""非交付の元版と今回の案の照合。完全合成の明細・判断と一時DBだけを使う。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
from test_pharmacy_medication_changes import _copy, _drug, _world


class PreviewAndReception(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.old = self.w.create("2026-11-01", [_drug("A"), _drug("B", 2)])
        self.last = self.w.create("2026-11-29", [_drug("B")])
        values = dict(patient_id=self.w.pid, prescription_id=self.last["prescription_id"],
                      prescription_version=self.last["version"], source_prescription_id=self.old["prescription_id"],
                      source_prescription_version=self.old["version"], source_position=1, category="residual", outcome="removed",
                      scope="linked", role="continue", reason="合成の残薬調整")
        self.w.write("zero-dispense.save", dict(values=values, request_key=f"{int(time.time()*1000)}-synthetic-zero-0001"))

    def shown(self, body):
        before, writes = deepcopy(body), self.db.total_changes
        result = self.w.write("prescription.preview", dict(body, entry_summary=True, next_regular_outlook=True))
        self.assertEqual((before, writes), (body, self.db.total_changes))
        self.assertEqual(result["next_regular_outlook"]["zero_dispense_status"], result["zero_dispense"]["status"])
        plan = result["entry_summary"]["change_navigation"]["zero_dispense"]
        self.assertEqual(plan["status"], result["zero_dispense"]["status"])
        self.assertEqual(plan["targets"], [{k: entry[k] for k in ("source_prescription_id", "source_prescription_version",
                                                                  "source_position", "revision")}
                                            for entry in result["zero_dispense"]["candidates"]])
        return result

    def test_draft_registered_do_and_repeated_correction_share_the_same_reference(self):
        import pharmacy_zero_dispense_review as review

        body = _copy(self.w, self.last, "2026-12-27", [_drug("B")])
        body["expected_previous_key"] = f"source:{self.last['source_id']}"
        with patch.object(review, "inputs", wraps=review.inputs) as fetch:
            ordinary = self.w.write("prescription.preview", body)
            self.assertEqual(fetch.call_count, 0)
            shown = self.shown(body)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual((shown["digest"], shown["lines"]), (ordinary["digest"], ordinary["lines"]))
        first, = shown["zero_dispense"]["candidates"]
        only_a, = [r for r in shown["next_regular_outlook"]["details"] if r["confirmation_only"]]
        self.assertEqual(only_a["source_ref"]["revision"], first["revision"])
        self.assertEqual((only_a["position"], only_a["drug_name"]), (None, "合成薬A"))
        record = self.w.write("prescription.create", self.w.request(**body))["record"]
        self.assertEqual([(line["drug_name"], line["days"]) for line in record["lines"]], [("合成薬B", 28)])
        actual, = review.read(self.db, self.w.pid, record["prescription_id"], version=record["version"])["candidates"]
        for field in ("source_prescription_id", "source_prescription_version", "source_position"):
            self.assertEqual(actual[field], first[field])
        for drugs, count in ((["B", "A"], 0), (["B"], 1), (["A", "B"], 0)):
            request = dict(id=record["prescription_id"], expected_version=record["version"],
                           values=dict(lines=[_drug(k, i) for i, k in enumerate(drugs, 1)], prep_groups=[], mixes=[]))
            edited = self.shown(request)
            self.assertEqual(len(edited["zero_dispense"]["candidates"]), count)
            self.assertEqual([line["drug_name"] for line in edited["lines"]], ["合成薬" + k for k in drugs])

    def test_failed_followup_does_not_hide_this_prescription(self):
        body = {"values": self.w.values("2026-12-27", [_drug("B")])}
        with patch("pharmacy_zero_dispense_review.inputs", return_value={"prescriptions": None}):
            shown = self.shown(body)
        self.assertEqual(shown["zero_dispense"]["status"], "failed")
        outlook = shown["next_regular_outlook"]
        self.assertTrue(outlook["expanded"])
        self.assertEqual([r["drug_name"] for r in outlook["details"]], ["合成薬B"])

    def test_regular_copy_and_next_reception_never_generate_the_missing_line(self):
        for day in ("2026-12-27", "2027-01-24"):
            source, = self.w.regular(day, issued_on=day)
            self.assertEqual(source["positions"], [1])
            body = _copy(self.w, source, day, [_drug("B")], positions=source["positions"])
            body["values"]["regular_copy"]["issued_on"] = day
            shown = self.shown(body)
            self.assertEqual([r["drug_name"] for r in shown["lines"]], ["合成薬B"])
            self.assertEqual(len(shown["zero_dispense"]["candidates"]), 1)
            record = self.w.write("prescription.create", self.w.request(**body))["record"]
            self.assertEqual([(r["drug_name"], r["days"]) for r in record["lines"]], [("合成薬B", 28)])

    def test_batch_read_and_no_automatic_addition_for_twenty_or_sixty_drugs(self):
        import pharmacy_zero_dispense_review as review

        for count in (20, 60):
            drugs = [_drug("B"), *(dict(_drug("C", n), drug_code=f"69001{n:04}", drug_name=f"合成薬{n}")
                                    for n in range(2, count + 1))]
            with patch.object(review, "inputs", wraps=review.inputs) as fetch:
                shown = self.shown(dict(values=self.w.values("2026-12-27", drugs)))
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(len(shown["lines"]), count)
            self.assertEqual(len(shown["zero_dispense"]["candidates"]), 1)
            self.assertEqual(len(shown["next_regular_outlook"]["details"]), count + 1)
