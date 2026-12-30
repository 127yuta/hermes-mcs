"""同じ薬の別の指示へ薬剤師確認が移らないことを、合成処方の登録・訂正と調剤で確かめる。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

import homecare_records as records
from homecare_records import InvalidFields
from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import pharmacy_dispensing as dispensing
import pharmacy_instructions as instructions
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
from test_pharmacy_medication_changes import _copy, _world
from test_pharmacy_pca_confirmation import _concentration, _instruction
from test_pharmacy_portion_compare import _origin, _row


def _drug(rp, name="合成甲注"):
    return line(name, rp, form="5", unit="袋", route="continuous_sc", total_quantity=1, total_unit="袋")


def _pca(number, proof=None, *, scope="line", concentration="10"):
    item = _instruction("narcotic_pca", number, narcotic_status="narcotic", route="continuous_sc",
                        applied_at="2026-12-20T09:00", device_kind="合成ポンプ",
                        basal_rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
                        pca_status="enabled", concentration=_concentration(concentration), lockout_minutes=15,
                        bolus={"amount": "0.5", "unit": "mL", "basis": "product"},
                        delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                                       "tamper_evident_checked": True, "flow_lock_checked": True},
                        confirmation=proof or {"status": "unconfirmed"})
    item["targets"][0]["scope"] = scope
    return item


def _crush(number, proof=None):
    return _instruction("processing", number, method="crush", confirmation=proof or {"status": "unconfirmed"})


class TestPcaTransfer(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.other = staff(self.db, self.actor)["staff_id"]
        self.proof = {"status": "confirmed", "evidence_date": "2026-12-19",
                      "evidence_version": "合成原本1", "confirmed_by": self.actor}

    def create(self, lines, *items, paper_codes=None, mixes=None):
        pid = patient(self.db, self.actor)["patient_id"]
        values = {"patient_id": pid, "issued_on": "2026-12-20", "institution": "合成病院",
                  "lines": lines, "prep_groups": [], "mixes": mixes or [], "instructions": list(items)}
        if paper_codes is None:
            digest = prescriptions.draft(self.db, values)["digest"]
            return prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)
        original = [dict(origin_position=i, rp_no=row["rp_no"], seq=1, drug_name=row["drug_name"],
                         code_system=row["code_system"], drug_code=row["drug_code"], usage=row["usage"],
                         **row["dosage"], portion_codes=codes)
                    for i, (row, codes) in enumerate(zip(lines, paper_codes, strict=True), 1)]
        read = {"source_kind": "rx", "source_version": "11", "read_key": f"{pid:064x}",
                "source_issued_on": values["issued_on"], "dispensed_on": None, "paper_origin": {"lines": original},
                "terms": {"row_ids": list(range(1, len(lines) + 1)), "excluded": []}}
        digest = prescriptions.draft(self.db, values, read=read)["digest"]
        with transaction(self.db):
            return prescriptions.create_tx(self.db, values, actor=self.actor, expected_digest=digest, read=read)

    def update(self, before, values, actor):
        rid = before["prescription_id"]
        digest = prescriptions.draft(self.db, values, prescription_id=rid)["digest"]
        return prescriptions.update(self.db, rid, values, actor=actor, expected_version=before["version"],
                                    expected_digest=digest)

    def require_review(self, before, values, index):
        rid = before["prescription_id"]
        with self.assertRaises(InvalidFields) as preview:
            prescriptions.draft(self.db, values, prescription_id=rid)
        with self.assertRaises(InvalidFields) as write:
            prescriptions.update(self.db, rid, values, actor=self.actor, expected_version=before["version"],
                                 expected_digest="0" * 64)
        self.assertEqual(preview.exception.fields, [f"instructions.{index}.reconfirm"])
        self.assertEqual(write.exception.fields, preview.exception.fields)
        self.assertEqual(prescriptions.prescription(self.db, rid), before)

    def test_only_the_pharmacist_can_check_the_pending_sibling_with_the_same_evidence(self):
        for scope, rps in (("line", (1, 2)), ("line", (1, 1)), ("rp", (1, 2))):
            with self.subTest(scope=scope, rps=rps):
                first, pending = _pca(1, self.proof, scope=scope), _pca(2, scope=scope)
                before = self.create([_drug(rp) for rp in rps], first, pending)
                rid = before["prescription_id"]
                order = dispensing.write(self.db, {"prescription": rid, "expected_version": before["version"]},
                                         "dispensing.create", SimpleNamespace(actor=self.actor))["record"]
                self.assertEqual(order["blocked_reasons"], [
                    {"kind": "narcotic_pca", "reason": "narcotic_pca_unconfirmed", "targets": pending["targets"]}])
                second = _pca(2, self.proof, scope=scope)
                # The result cannot depend on which submitted instruction is encountered first.
                for items, index in (([first, second], 2), ([second, first], 1), ([second], 1),
                                     ([_pca(1, scope=scope), second], 2)):
                    with self.assertRaises(InvalidFields) as error:
                        self.update(before, {"instructions": items}, self.other)
                    self.assertEqual(error.exception.fields, [f"instructions.{index}.confirmed_by"])
                saved = prescriptions.prescription(self.db, rid)
                self.assertEqual(saved, before)
                self.assertEqual(dispensing.for_prescription(self.db, saved)[0]["blocked_reasons"], order["blocked_reasons"])
                checked = self.update(saved, {"instructions": [first, second]}, self.actor)
                self.assertEqual(dispensing.for_prescription(self.db, checked)[0]["blocked_reasons"], [])
                retained = self.update(checked, {"instructions": [second, first]}, self.other)
                self.assertEqual(retained["instructions"], [second, first])

    def test_legacy_lines_without_rp_numbers_are_not_matched_by_inferred_rp(self):
        lines = [_drug(None), _drug(None)]
        first, second = _pca(1, self.proof), _pca(2, self.proof)
        before = {"lines": lines, "prep_groups": [], "mixes": [], "instructions": [first, _pca(2)]}
        pid = patient(self.db, self.actor)["patient_id"]
        items = instructions.clean(self.db, [first, second], pid, lines, [], [], before=before)
        prep = {"prep_groups": [], "mixes": [], "instructions": items}
        with self.assertRaises(InvalidFields) as error:
            instructions.check_confirmations(lines, prep, before=before, actor=self.other)
        self.assertEqual(error.exception.fields, ["instructions.2.confirmed_by"])
        instructions.check_confirmations(lines, prep, before=before, actor=self.actor)

    def test_reused_row_number_after_removal_insertion_or_regrouping_is_ambiguous(self):
        first = _pca(1, self.proof)
        before = self.create([_drug(1), _drug(2)], first, _pca(2))
        for lines in ([_drug(1)], [_drug(1), _drug(1)], [_drug(1), _drug(2), _drug(3)]):
            with self.subTest(rps=[row["rp_no"] for row in lines]):
                self.require_review(before, {"lines": lines, "prep_groups": [], "mixes": [], "instructions": [first]}, 1)
        held = self.update(before, {"lines": [_drug(1)], "prep_groups": [], "mixes": [],
                                    "instructions": [_pca(1)]}, self.other)
        checked = self.update(held, {"instructions": [first]}, self.actor)
        self.assertEqual(checked["instructions"], [first])

    def test_pca_follows_the_paper_row_across_reordering_but_not_replacement(self):
        first, pending = _pca(1, self.proof), _pca(2)
        lines = [_drug(1), _drug(2)]
        before = self.create(lines, first, pending, paper_codes=[[], []])
        rid = before["prescription_id"]
        order = dispensing.write(self.db, {"prescription": rid, "expected_version": before["version"]},
                                 "dispensing.create", SimpleNamespace(actor=self.actor))["record"]
        blocked = [{"kind": "narcotic_pca", "reason": "narcotic_pca_unconfirmed", "targets": pending["targets"]}]
        self.assertEqual(order["blocked_reasons"], blocked)
        edit = {"lines": lines, "prep_groups": [], "mixes": [], "instructions": [first]}
        paper = deepcopy(before["paper_origin"])
        for ids, excluded, reason in (([2, None], [1], "confirmed_by"), ([None, 2], [1], "reconfirm"),
                                      ([2, 1], [], "confirmed_by")):
            with self.subTest(ids=ids):
                paper["trace"] = {"row_ids": ids, "excluded": excluded}
                with self.assertRaises(InvalidFields) as error:
                    self.update(before, {**edit, "paper_origin": paper}, self.other)
                self.assertEqual(error.exception.fields, [f"instructions.1.{reason}"])
                saved = prescriptions.prescription(self.db, rid)
                self.assertEqual(saved, before)
                self.assertEqual(dispensing.for_prescription(self.db, saved)[0]["blocked_reasons"], blocked)
        paper["trace"] = {"row_ids": [2, 1], "excluded": []}
        records.update(self.db, "staff", self.actor, {"qualifications": ["core.clerk"]},
                       expected_version=1, actor=self.actor, registry=REGISTRY)
        with self.assertRaises(InvalidFields) as disqualified:
            prescriptions.draft(self.db, {**edit, "paper_origin": paper}, prescription_id=rid)
        self.assertEqual(disqualified.exception.fields, ["instructions.1.confirmed_by"])
        moved = [_pca(1), _pca(2, self.proof)]
        saved = self.update(before, {**edit, "paper_origin": paper, "instructions": moved}, self.other)
        self.assertEqual(saved["instructions"], moved)
        self.assertEqual(dispensing.for_prescription(self.db, saved)[0]["blocked_reasons"][0]["targets"],
                         moved[0]["targets"])

    def timed_paper(self):
        lines = [line("合成甲錠", n, days=7, amount="2", per_day=2, portions=["1.5", "0.5"]) for n in (1, 2)]
        codes = [["C1", "C2"], ["C2", "C1"]]
        # 初回は用法・用量で区別できない行に異なる時点を割り当てられない。
        with self.assertRaises(InvalidFields) as ambiguous:
            self.create(lines, _crush(1, self.proof), _crush(2), paper_codes=codes)
        self.assertEqual(ambiguous.exception.fields, ["paper_origin"])
        # 対応が確定したあと、未確認の2行目だけ時点を訂正する。
        saved = self.create(lines, _crush(1, self.proof), _crush(2), paper_codes=[codes[0], codes[0]])
        paper = deepcopy(saved["paper_origin"])
        paper["lines"][1]["portion_codes"].reverse()
        before = self.update(saved, {"paper_origin": paper}, self.actor)
        self.assertEqual(before["instructions"], saved["instructions"])
        self.assertEqual([row["portion_codes"] for row in before["lines"]], codes)
        return before, lines

    def test_timing_only_paper_correction_checks_even_an_omitted_instruction(self):
        before, _ = self.timed_paper()
        memo = self.update(before, {"note": "合成訂正"}, self.other)
        self.assertEqual(memo["lines"], before["lines"])
        self.assertEqual(memo["instructions"], before["instructions"])
        paper = deepcopy(memo["paper_origin"])
        paper["lines"][0]["portion_codes"].reverse()
        for changes in ({}, {"instructions": memo["instructions"]}):
            with self.subTest(resubmitted=bool(changes)):
                self.require_review(memo, {"paper_origin": paper, **changes}, 1)
        held = self.update(memo, {"paper_origin": paper, "instructions": [_crush(1), _crush(2)]}, self.other)
        self.assertEqual(held["lines"][0]["portion_codes"], ["C2", "C1"])
        checked = self.update(held, {"instructions": before["instructions"]}, self.actor)
        self.assertEqual(checked["instructions"], before["instructions"])

    def test_copy_correction_moves_processing_only_with_the_confirmed_portions(self):
        before, lines = self.timed_paper()
        edit = {"lines": lines, "prep_groups": [], "mixes": [], "instructions": before["instructions"]}
        copy = dict(edit, patient_id=before["patient_id"], issued_on="2026-12-27",
                    copied_from=before["prescription_id"], copy_row_ids=[1, 2])
        digest = prescriptions.draft(self.db, copy)["digest"]
        copied = prescriptions.create(self.db, copy, actor=self.actor, expected_digest=digest)
        memo = self.update(copied, {"note": "合成訂正"}, self.other)
        self.assertEqual(memo["lines"], before["lines"])
        self.assertEqual(memo["instructions"], before["instructions"])
        reordered = {**edit, "copy_row_ids": [2, 1]}
        with self.assertRaises(InvalidFields) as error:
            self.update(memo, reordered, self.other)
        self.assertEqual(error.exception.fields, ["instructions.1.confirmed_by"])
        self.assertEqual(prescriptions.prescription(self.db, memo["prescription_id"]), memo)
        moved = [_crush(1), _crush(2, self.proof)]
        after = self.update(memo, {**reordered, "instructions": moved}, self.other)
        self.assertEqual([row["portion_codes"] for row in after["lines"]], [["C2", "C1"], ["C1", "C2"]])
        self.assertEqual(after["instructions"], moved)

    def test_legacy_paper_checks_resolved_codes_without_rewriting_the_stored_line(self):
        saved = self.create([_row()], _crush(1, self.proof))
        rid = saved["prescription_id"]
        with transaction(self.db):
            paper_lifecycle.save_paper_origin_tx(self.db, rid, 1, saved["patient_id"], self.actor,
                                                 _origin(["C1", "C2"]))
        before = prescriptions.prescription(self.db, rid)
        memo = self.update(before, {"instructions": before["instructions"], "note": "合成訂正"}, self.other)
        self.assertNotIn("portion_codes", memo["lines"][0])
        self.require_review(memo, {"paper_origin": _origin(["C2", "C1"])}, 1)

    def test_concentration_and_overlapping_infusion_cannot_be_exchanged_between_rows(self):
        def infusion(number, amount):
            return _instruction("continuous_infusion", number, route="continuous_sc", concentration=_concentration(amount),
                                rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"})

        first, second = _pca(1, self.proof), _pca(2, self.proof)
        lines = [_drug(1), _drug(2)]
        before = self.create(lines, first, _pca(2, concentration="5"))
        self.require_review(before, {"instructions": [first, second]}, 2)
        before = self.create(lines, first, second, infusion(1, "10"), infusion(2, "5"))
        self.require_review(before, {"instructions": [first, second, infusion(1, "5"), infusion(2, "10")]}, 1)

    def test_indirect_pca_checks_follow_the_ordered_mixture_and_ratio(self):
        for scope in ("rp", "line"):
            with self.subTest(scope=scope):
                rows = [dict(_drug(1, "合成" + name), mix_no=1) for name in "甲乙"]
                mix = {"mix_no": 1, "rp_no": 1, "ratio_text": "1:2"}
                pca = _pca(1, self.proof, scope=scope)
                rx = self.create(rows, pca, mixes=[mix])
                fields = {"lines": rows, "mixes": [mix], "prep_groups": [], "instructions": [pca]}
                self.require_review(rx, dict(fields, mixes=[dict(mix, ratio_text="2:1")]), 1)
                self.require_review(rx, dict(fields, lines=rows[::-1]), 1)
                self.require_review(rx, dict(fields, lines=[rows[0], dict(rows[1], drug_name="合成丙")]), 1)
                kept = self.update(rx, dict(fields, mixes=[dict(mix, note="合成追記")]), self.other)
                self.assertEqual(kept["instructions"], rx["instructions"])

    def test_swapping_identical_product_rows_in_a_mixture_requires_review(self):
        volume = {"amount": "1", "unit": "mL", "basis": "product", "meaning": "preparation"}
        mixture = _instruction("injection_mix", 1, prep_mode="admixture", bags=1, components=[
            {"line_no": 1, "role": "active", "withdraw_volume": volume},
            {"line_no": 2, "role": "additive", "withdraw_volume": volume}])
        mixture["targets"] = [{"scope": "rp", "number": 1}]
        pca = _pca(1, self.proof, scope="rp")
        before = self.create([_drug(1), _drug(1)], pca, mixture)
        for part in mixture["value"]["components"]:
            part["line_no"] = 3 - part["line_no"]
        self.require_review(before, {"instructions": [pca, mixture]}, 1)

    def test_a_new_target_needs_new_evidence_or_an_explicitly_saved_pending_order(self):
        first = _pca(1, self.proof)
        before = self.create([_drug(1), _drug(2)], first)
        self.require_review(before, {"instructions": [first, _pca(2, self.proof)]}, 2)
        other = staff(self.db, self.actor, "合成 薬剤師乙", codes=("pharmacy.pharmacist",))["staff_id"]
        second = _pca(2, dict(self.proof, confirmed_by=other))
        checked = self.update(before, {"instructions": [first, second]}, other)
        self.assertEqual(checked["instructions"], [first, second])

    def test_new_confirmation_rechecks_qualification_but_history_is_preserved(self):
        first = _pca(1, self.proof)
        before = self.create([_drug(1), _drug(2)], first, _pca(2))
        records.update(self.db, "staff", self.actor, {"qualifications": ["core.clerk"]},
                       expected_version=1, actor=self.actor, registry=REGISTRY)
        kept = self.update(before, {"instructions": before["instructions"], "note": "合成訂正"}, self.other)
        with self.assertRaises(InvalidFields) as error:
            prescriptions.draft(self.db, {"instructions": [first, _pca(2, self.proof)]},
                                prescription_id=kept["prescription_id"])
        self.assertEqual(error.exception.fields, ["instructions.2.confirmed_by"])

    def test_distinct_courses_can_move_but_copying_never_inherits_another_pharmacists_check(self):
        before = self.create([_drug(1), _drug(2, "合成乙注")], _pca(1, self.proof))
        values = {"lines": [_drug(1, "合成乙注"), _drug(2)], "prep_groups": [], "mixes": [],
                  "instructions": [_pca(2, self.proof)]}
        moved = self.update(before, values, self.other)
        self.assertEqual(moved["instructions"], values["instructions"])
        copied = dict(values, patient_id=moved["patient_id"], issued_on="2026-12-27",
                      copied_from=moved["prescription_id"])
        digest = prescriptions.draft(self.db, copied)["digest"]
        with self.assertRaises(InvalidFields) as error:
            prescriptions.create(self.db, copied, actor=self.other, expected_digest=digest)
        self.assertEqual(error.exception.fields, ["instructions.1.confirmed_by"])

    def test_processing_checks_also_belong_to_one_target(self):
        first = _instruction("processing", 1, method="crush", confirmation=self.proof)
        second = _instruction("processing", 2, method="crush", confirmation={"status": "unconfirmed"})
        before = self.create([line("合成甲錠", n, days=7) for n in (1, 2)], first, second)
        proposal = deepcopy(before["instructions"])
        proposal[1]["value"]["confirmation"] = self.proof
        with self.assertRaises(InvalidFields) as error:
            self.update(before, {"instructions": proposal}, self.other)
        self.assertEqual(error.exception.fields, ["instructions.2.confirmed_by"])
        saved = self.update(before, {"instructions": proposal}, self.actor)
        self.assertEqual(saved["instructions"], proposal)


class TestRegularCopyInfusions(TestCase):
    """定期薬だけの写しで行番号が繰り上がっても、適用日時のある投与指示を不明にできる。"""

    FIRST, NOW = "2027-01-01", "2027-01-07"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.proof = {"status": "confirmed", "evidence_date": "2026-12-31",
                      "evidence_version": "合成原本1", "confirmed_by": self.w.actor}

    def source(self, *, applied=True):
        flow = {"route": "continuous_sc", "rate": {"amount": "1", "numerator_unit": "mL", "time_unit": "hour"}}
        if applied:
            flow["applied_at"] = "2026-12-31T09:00"
        daily = {"timings": ["morning"], "per_day": 1}  # 定期の候補には服用時点が要る。
        drugs = [line("合成頓服薬", 1, form="2", drug_code="690000009", times=1, **daily),
                 dict(_drug(2), **daily), dict(_drug(3, "合成乙注"), drug_code="690000002", **daily)]
        rx = self.w.create(self.FIRST, drugs, instructions=[
            _instruction("continuous_infusion", 2, **flow), _pca(3, self.proof)])
        item, = self.w.read(part="previous-regular", issued_on=self.NOW)["items"]
        self.assertEqual(item["positions"], [2, 3])
        return rx, item

    def request(self, rx, item, *orders):
        lines = [dict(rx["lines"][n - 1], rp_no=number) for number, n in enumerate(item["positions"], 1)]
        request = _copy(self.w, item, self.NOW, lines, positions=item["positions"], instructions=list(orders))
        request["values"]["regular_copy"]["issued_on"] = self.NOW
        return request

    @staticmethod
    def pending(rx, kind, number):
        return {"kind": kind, "status": "unknown", "targets": [{"scope": "line", "number": number}],
                "origin": {"kind": "prescription", "id": rx["prescription_id"], "version": rx["version"]}}

    def reject(self, request, field):
        with self.assertRaises(InvalidFields) as error:
            self.w.write("prescription.preview", request)
        self.assertEqual(error.exception.fields, [field])

    def test_applied_orders_can_be_marked_unknown_and_saved(self):
        rx, item = self.source()
        orders = [self.pending(rx, "continuous_infusion", 1), self.pending(rx, "narcotic_pca", 2)]
        saved = self.w.write("prescription.create", self.w.request(**self.request(rx, item, *orders)))["record"]
        self.assertEqual(saved["instructions"], orders)

    def test_a_newly_entered_order_is_saved_beside_the_pending_one(self):
        rx, item = self.source()
        entered = {"kind": "continuous_infusion", "status": "confirmed", "targets": [{"scope": "line", "number": 1}],
                   "origin": {"kind": "corrected"}, "value": {
                       "route": "continuous_sc", "applied_at": "2027-01-07T09:00",
                       "rate": {"amount": "2", "numerator_unit": "mL", "time_unit": "hour"}}}
        orders = [entered, self.pending(rx, "narcotic_pca", 2)]
        saved = self.w.write("prescription.create", self.w.request(**self.request(rx, item, *orders)))["record"]
        self.assertEqual([order["status"] for order in saved["instructions"]], ["confirmed", "unknown"])
        self.assertEqual(saved["instructions"][0]["value"]["rate"]["amount"], "2")

    def test_edited_moved_or_repeated_orders_are_still_refused(self):
        rx, item = self.source()
        flow, pca = self.pending(rx, "continuous_infusion", 1), self.pending(rx, "narcotic_pca", 2)
        edited = deepcopy(rx["instructions"][0])
        edited.update(targets=flow["targets"], origin=flow["origin"])
        del edited["value"]["applied_at"]
        edited["value"]["rate"]["amount"] = "2"
        self.reject(self.request(rx, item, edited), "instructions.1.targets")
        self.reject(self.request(rx, item, self.pending(rx, "continuous_infusion", 2)), "instructions.1.targets")
        self.reject(self.request(rx, item, self.pending(rx, "narcotic_pca", 1)), "instructions.1.targets")
        self.reject(self.request(rx, item, flow, pca, flow), "instructions.3.duplicate")
        stamped = dict(pca, status="confirmed", value=deepcopy(rx["instructions"][1]["value"]))
        self.reject(self.request(rx, item, stamped), "instructions.1.reconfirm")

    def test_an_order_without_an_application_time_cannot_become_unknown(self):
        rx, item = self.source(applied=False)
        self.reject(self.request(rx, item, self.pending(rx, "continuous_infusion", 1)), "instructions.1.targets")
