"""混合指示の数量と対象を合成台帳で検証し、旧版の保存と調剤の可否を区別する。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_dispensing as dispensing
import pharmacy_instruction_store as store
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


def _q(amount, unit="g", meaning="total"):
    return {"amount": str(amount), "unit": unit, "basis": "product", "meaning": meaning}


def _item(kind, **value):
    return {"kind": kind, "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "rp", "number": 1}], "value": value}


class TestMixtureQuantities(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = connect(Path(tmp.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.pid = patient(self.db, self.actor, birth_date="1950-04-01")["patient_id"]
        self.ctx = SimpleNamespace(actor=self.actor, allowed=None, registry=REGISTRY)

    def rx(self, lines, *items):
        return {"patient_id": self.pid, "issued_on": "2026-12-20", "prescription_kind": "regular",
                "institution": "合成病院", "lines": lines, "instructions": list(items)}

    def check(self, lines, item, error=None):
        values = self.rx(lines, item)
        if error:
            with self.assertRaises(InvalidFields) as caught:
                prescriptions.draft(self.db, values)
            self.assertEqual(caught.exception.fields, ["instructions.1." + error])
        else:
            self.assertEqual(prescriptions.draft(self.db, values)["instructions"], [item])

    def test_topical_per_container_and_total_are_distinct(self):
        lines = [line(form="3", amount="10", unit="g", total_quantity=10, total_unit="g")]
        qty = _q(5, meaning="container")
        item = _item("topical_mix", components=[{"line_no": 1, "quantity": _q(10)}],
                     finish_quantity=qty, containers={"count": 2, "per_container": qty})
        self.check(lines, item)
        value = item["value"]
        value["finish_quantity"] = _q(10)
        self.check(lines, item)
        value["finish_quantity"] = _q(10, meaning="container")
        self.check(lines, item, "containers")
        del value["containers"]["per_container"]
        self.check(lines, item, "finish_quantity")
        del value["containers"]
        value["finish_quantity"] = qty
        self.check(lines, item)  # No inferred number of containers.

    def test_single_fill_requires_an_injection_even_without_a_route_field(self):
        item = _item("injection_mix", prep_mode="single_fill", bags=1, components=[
            {"line_no": 1, "role": "active", "withdraw_volume": _q(1, "mL", "preparation")}])
        self.check([line(days=3)], item, "targets")
        self.check([line(form="5", unit="本", total_quantity=1, total_unit="本", route="intravenous")], item)

    def test_reconstitution_and_make_up_to_have_separate_checks(self):
        lines = [line("合成液A", unit="mL", days=3), line("合成液B", unit="mL", days=3)]
        item = _item("powder_liquid_mix", dosage_form="liquid", components=[
            {"line_no": 1, "product_quantity": _q(2, "mL"), "reconstitution": "before"},
            {"line_no": 2, "product_quantity": _q(4, "mL"), "reconstitution": "after"}],
            finish_quantity=_q(4, "mL"))
        self.check(lines, item)
        value = item["value"]
        value["excipient"] = {"name": "合成賦形剤", "quantity": _q(9, "mL"), "mode": "q_s_to_total"}
        self.check(lines, item, "finish_quantity")
        value["excipient"]["quantity"] = _q(4, "mL")
        self.check(lines, item)
        finish = value.pop("finish_quantity")
        self.check(lines, item)
        value["components"][0]["reconstitution"] = "after"
        self.check(lines, item, "excipient")
        value["finish_quantity"] = finish
        self.check(lines, item, "finish_quantity")

    def test_fill_target_uses_only_explicit_common_days(self):
        lines = [line(unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(2)}],
                     excipient={"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(3, meaning="day")},
                     finish_quantity=_q(9))
        self.check(lines, item)
        item["value"]["finish_quantity"] = _q(3)
        self.check(lines, item, "finish_quantity")
        self.check(lines, {**item, "starts_on": "2026-12-21"})

    def seed(self, lines, item):
        values = self.rx(lines)
        draft = prescriptions.draft(self.db, values)
        rx = prescriptions.create(self.db, values, actor=self.actor, expected_digest=draft["digest"])
        with transaction(self.db):
            store.append_tx(self.db, "prescription", rx["prescription_id"], rx["version"], self.pid, self.actor, [item])
        return rx

    def check_legacy(self, row, item):
        rx = self.seed([row], item)
        key = rx["prescription_id"]
        preview = prescriptions.draft(self.db, {"note": "合成", "instructions": [item]}, prescription_id=key)
        self.assertEqual(preview["instructions"], [item])
        order = dispensing.write(self.db, {"prescription": key, "expected_version": rx["version"]},
                                 "dispensing.create", self.ctx)["record"]
        detail = dispensing.detail(self.db, {"id": order["order_id"]}, self.ctx)
        self.assertEqual(detail["prescription"]["instructions"], [item])
        self.assertEqual(detail["record"]["blocked_reasons"], [
            {"kind": item["kind"], "reason": "status_conflict", "targets": item["targets"]}])

    def test_legacy_oral_single_fill_remains_visible(self):
        item = _item("injection_mix", prep_mode="single_fill", bags=1, components=[
            {"line_no": 1, "role": "active", "withdraw_volume": _q(1, "mL", "preparation")}])
        self.check_legacy(line(days=3), item)

    def test_legacy_container_conflict_remains_visible(self):
        item = _item("topical_mix", components=[{"line_no": 1, "quantity": _q(10)}],
                     finish_quantity=_q(10, meaning="container"),
                     containers={"count": 2, "per_container": _q(5, meaning="container")})
        self.check_legacy(line(form="3", amount="10", unit="g", total_quantity=10, total_unit="g"), item)

    def step(self, order, action="done"):
        body = {"id": order["order_id"], "expected_version": order["version"], "step": order["step"],
                "action": action, "expected_digest": order["current_digest"]}
        if action == "not_applicable":
            body["reason"] = "合成の理由"
        return dispensing.write(self.db, body, "dispensing.step", self.ctx)["record"]

    def test_unchanged_legacy_conflict_can_be_read_but_must_be_fixed_before_packaging(self):
        lines = [line(unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(2)}],
                     excipient={"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(9)},
                     finish_quantity=_q(3))
        self.check_correction(lines, item, "finish_quantity", finish_quantity=_q(9))

    def test_topical_container_total_without_finish(self):
        lines = [line(form="3", amount="12", unit="g", total_quantity=12, total_unit="g")]
        item = _item("topical_mix", components=[{"line_no": 1, "quantity": _q(12)}],
                     containers={"count": 2, "per_container": _q(5, meaning="container")})
        self.check_correction(lines, item, "containers",
                              containers={"count": 2, "per_container": _q(6, meaning="container")})

    def test_equal_ratio_does_not_hide_the_topical_sum(self):
        lines = [line(name, form="3", amount="6", unit="g", total_quantity=6, total_unit="g")
                 for name in ("合成外用A", "合成外用B")]
        item = _item("topical_mix", finish_mode="equal_ratio",
                     components=[{"line_no": n, "quantity": _q(6)} for n in (1, 2)],
                     containers={"count": 2, "per_container": _q(5, meaning="container")})
        self.check_correction(lines, item, "containers",
                              containers={"count": 2, "per_container": _q(6, meaning="container")})
        item["value"]["containers"]["per_container"] = _q(7, meaning="container")
        self.check(lines, item, "containers")

    def test_topical_fill_is_checked_even_with_volume_containers(self):
        lines = [line(form="3", amount="12", unit="g", total_quantity=12, total_unit="g")]
        base = {"name": "合成基剤", "mode": "q_s_to_total", "quantity": _q(10)}
        item = _item("topical_mix", components=[{"line_no": 1, "quantity": _q(12)}], base=base,
                     containers={"count": 2, "per_container": _q(5, "mL", "container")})
        self.check_correction(lines, item, "base", base={**base, "quantity": _q(15)})
        item["value"]["finish_quantity"] = _q(10, "mL")
        self.check(lines, item, "base")

    def test_topical_partial_amounts_only_give_a_lower_bound(self):
        lines = [line(name, form="3", amount="3", unit="g", total_quantity=3, total_unit="g")
                 for name in ("合成外用A", "合成外用B", "合成外用C")]
        known = [{"line_no": n, "quantity": _q(3)} for n in (1, 2)]
        for other in ({"ratio": "1"}, {"quantity": _q(20, "mL")}, {"quantity": _q(20, meaning="single")},
                      {"quantity": {**_q(20), "basis": "ingredient"}}):
            with self.subTest(other=other):
                item = _item("topical_mix", components=[*known, {"line_no": 3, **other}])
                for amount, error in ((5, "finish_quantity"), (6, None), (7, None)):
                    item["value"]["finish_quantity"] = _q(amount)
                    self.check(lines, item, error)

    def test_topical_explicit_targets_do_not_imply_other_units_or_counts(self):
        lines = [line(form="3", amount="12", unit="g", total_quantity=12, total_unit="g")]
        item = _item("topical_mix", components=[{"line_no": 1, "quantity": _q(12)}])
        value = item["value"]
        value["containers"] = {"count": 2}
        self.check(lines, item)
        value["containers"]["per_container"] = _q(5, "mL", "container")
        self.check(lines, item)
        del value["containers"]
        value["base"] = {"name": "合成基剤", "mode": "q_s_to_total", "quantity": _q(10)}
        self.check(lines, item, "base")
        value["base"]["quantity"] = _q(15)
        self.check(lines, item)

    def test_powder_fill_target_without_finish(self):
        lines = [line(unit="g", days=3)]
        fill = {"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(2)}
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(3)}], excipient=fill)
        self.check_correction(lines, item, "excipient", excipient={**fill, "quantity": _q(4)})

    def test_powder_fill_respects_known_product_with_ingredient_only_row(self):
        lines = [line("合成散剤A", unit="g", days=3), line("合成散剤B", unit="g", days=3)]
        fill = {"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(2)}
        item = _item("powder_liquid_mix", dosage_form="powder", excipient=fill, components=[
            {"line_no": 1, "product_quantity": _q(3)},
            {"line_no": 2, "ingredient_quantity": {**_q(60, "mg"), "basis": "ingredient"}}])
        self.check_correction(lines, item, "excipient", excipient={**fill, "quantity": _q(4)})

    def test_even_packets_must_agree_with_fill_with_or_without_finish(self):
        lines = [line(unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(3)}],
                     excipient={"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(4)},
                     packets={"count": 2, "per_packet": _q(1, meaning="preparation")})
        self.check_correction(lines, item, "packets",
                              packets={"count": 2, "per_packet": _q(2, meaning="preparation")})
        item["value"]["packets"]["count"] = 6  # Both yields cover the product, but disagree.
        self.check(lines, item, "packets")
        item["value"]["finish_quantity"] = _q(4)
        self.check(lines, item, "packets")
        item["value"]["packets"]["uneven"] = True
        self.check(lines, item)

    def test_explicit_packet_conflict_can_be_corrected_on_a_legacy_record(self):
        lines = [line(unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder", finish_quantity=_q(4),
                     components=[{"line_no": 1, "product_quantity": _q(4)}],
                     packets={"count": 2, "per_packet": _q(1, meaning="container")})
        self.check_correction(lines, item, "packets",
                              packets={"count": 4, "per_packet": _q(1, meaning="container")})

    def test_even_packet_sum_excludes_separate_products_and_keeps_exact_fractions(self):
        lines = [line("合成散剤A", unit="g", days=3), line("合成散剤B", unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder", components=[
            {"line_no": 1, "product_quantity": _q(1)},
            {"line_no": 2, "product_quantity": _q(9), "separate_pack": True}])
        for count, error in ((2, "packets"), (3, None), (4, "packets")):
            item["value"]["packets"] = {"count": count, "per_packet": _q("1/3", meaning="container")}
            self.check(lines, item, error)
        item["value"]["packets"] = {"count": 4}
        self.check(lines, item)

    def test_packets_do_not_imply_a_dose_or_course_length(self):
        lines = [line(unit="g", days=3)]
        product = {"line_no": 1, "product_quantity": _q(2, meaning="single")}
        packets = {"count": 6, "per_packet": _q(1, meaning="container")}
        item = _item("powder_liquid_mix", dosage_form="powder", components=[product], packets=packets)
        self.check(lines, item)
        packets["packets_per_dose"] = 1
        self.check(lines, item, "packets")
        packets["packets_per_dose"] = 2
        self.check(lines, item)
        product["product_quantity"] = _q(1, meaning="day")
        self.check(lines, item, "packets")
        self.check(lines, {**item, "timings": ["morning"]})
        self.check(lines, {**item, "ends_on": "2026-12-21"})
        self.check([line(form="2", unit="g", times=3)], item)

    def test_partial_product_sum_only_uses_directly_comparable_amounts(self):
        lines = [line("合成散剤A", unit="g", days=3), line("合成散剤B", unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder", components=[
            {"line_no": 1, "product_quantity": _q("0.3", meaning="day")},
            {"line_no": 2, "ingredient_quantity": {**_q(60, "mg", "day"), "basis": "ingredient"}}],
            finish_quantity=_q("0.3"))
        self.check(lines, item)
        value = item["value"]
        value["excipient"] = {"name": "合成賦形剤", "mode": "added", "quantity": _q("0.1", meaning="day")}
        for amount, error in (("0.3", "finish_quantity"), ("0.4", None), ("0.5", None)):
            value["finish_quantity"] = _q(amount, meaning="day")
            self.check(lines, item, error)

    def test_valid_legacy_uneven_packets_can_advance_without_rewriting(self):
        lines = [line(unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(3)}],
                     excipient={"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(4)},
                     packets={"count": 2, "per_packet": _q(1, meaning="preparation"), "uneven": True})
        rx = self.seed(lines, item)
        order = dispensing.write(self.db, {"prescription": rx["prescription_id"], "expected_version": rx["version"]},
                                 "dispensing.create", self.ctx)["record"]
        self.assertEqual(order["blocked_reasons"], [])
        self.assertEqual(self.step(self.step(order))["step"], "audit")
        detail = dispensing.detail(self.db, {"id": order["order_id"]}, self.ctx)
        self.assertEqual(detail["prescription"]["instructions"], [item])

    def test_fill_target_without_finish_respects_period_and_units(self):
        lines = [line(unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(1, meaning="day")}],
                     excipient={"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(2)})
        self.check(lines, item, "excipient")
        self.check(lines, {**item, "starts_on": "2026-12-21"})
        item["value"]["excipient"]["quantity"] = _q(2, "mg")
        self.check(lines, item)

    def test_strength_alone_is_not_a_quantity_even_on_an_existing_line(self):
        lines = [line("合成散剤A", unit="g", days=3), line("合成散剤B", unit="g", days=3)]
        first = {"line_no": 1, "product_quantity": _q(3)}
        second = {"line_no": 2, "strength": "2%"}
        item = _item("powder_liquid_mix", dosage_form="powder", components=[first, second])
        ingredient = {**_q(60, "mg"), "basis": "ingredient"}
        self.check_correction(lines, item, "components",
                              components=[first, {**second, "ingredient_quantity": ingredient}])

    def test_injection_total_cannot_be_a_per_unit_amount(self):
        lines = [line(form="5", amount="2", unit="本", total_quantity=2, total_unit="本", route="subcutaneous")]
        total = {**_q(600, "単位"), "basis": "potency"}
        per = {**total, "amount": "300", "meaning": "container"}
        supply = {"count": 2, "unit": "本"}
        item = _item("injection", route="subcutaneous", technique="self_injection",
                     dispensed_units={**supply, "per_unit": total})
        for fields, error in (
            ({"per_unit": per}, None), ({"total_quantity": total}, None),
            ({"per_unit": {**per, "meaning": "total"}, "total_quantity": total}, "dispensed_units"),
            ({"per_unit": per, "total_quantity": {**total, "amount": "500"}}, "dispensed_units"),
        ):
            supplied = {**item["value"], "dispensed_units": {**supply, **fields}}
            self.check(lines, {**item, "value": supplied}, error)
        self.check_correction(lines, item, "dispensed_units",
                              dispensed_units={**supply, "per_unit": per, "total_quantity": total})

    def check_correction(self, lines, item, field, **correction):
        self.check(lines, item, field)
        rx = self.seed(lines, item)
        key = rx["prescription_id"]

        def update(previous, fields):
            preview = prescriptions.draft(self.db, fields, prescription_id=key)
            return prescriptions.update(self.db, key, fields, actor=self.actor, expected_version=previous["version"],
                                        expected_digest=preview["digest"])

        saved = update(rx, {"note": "合成補足", "instructions": [item]})
        self.assertEqual(saved["instructions"], [item])
        with self.assertRaises(InvalidFields) as caught:
            update(saved, {"lines": [{**lines[0], "drug_name": "合成別薬"}, *lines[1:]],
                           "prep_groups": [], "mixes": [], "instructions": [item]})
        self.assertEqual(caught.exception.fields, ["instructions.1." + field])
        order = dispensing.write(self.db, {"prescription": key, "expected_version": saved["version"]},
                                 "dispensing.create", self.ctx)["record"]
        self.assertEqual([b["reason"] for b in order["blocked_reasons"]], ["status_conflict"])
        packaging = self.step(order)
        for action in ("done", "not_applicable"):
            with self.assertRaisesRegex(Conflict, "unconfirmed_instruction"):
                self.step(packaging, action)
        corrected = {**item, "value": {**item["value"], **correction}}
        self.assertEqual(update(saved, {"instructions": [corrected]})["instructions"], [corrected])
        original = {**rx, "instruction_version": rx["version"]}
        store.attach(self.db, "prescription", [original])
        self.assertEqual(original["instructions"], [item])
        current = dispensing.detail(self.db, {"id": order["order_id"]}, self.ctx)["record"]
        self.assertEqual(current["blocked_reasons"], [])
        self.assertTrue(current["changed"])
        restarted = self.step(current, "restart")
        self.assertEqual(self.step(self.step(restarted))["step"], "audit")
