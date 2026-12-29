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

    def test_dilution_target_alone_limits_the_known_withdrawal_on_every_version(self):
        lines = [line(form="5", unit="本", total_quantity=1, total_unit="本")]
        solvent = {"name": "合成溶媒", "volume": _q(5, "mL", "preparation"), "mode": "q_s_to_total"}
        item = _item("injection_mix", prep_mode="dilute_to_volume", bags=7, diluent=solvent,
                     components=[{"line_no": 1, "role": "active", "withdraw_volume": _q(10, "mL", "preparation")}])
        self.check_correction(lines, item, "total_volume", diluent={**solvent, "volume": _q(20, "mL", "preparation")})

    def check_solvent_mode(self, prep, mode, fixed):
        lines = [line(form="5", unit="本", total_quantity=1, total_unit="本")]
        solvent = {"name": "合成溶媒", "volume": _q(10, "mL", "preparation"), "mode": mode}
        item = _item("injection_mix", prep_mode=prep, bags=1, diluent=solvent,
                     components=[{"line_no": 1, "role": "active", "withdraw_volume": _q(2, "mL", "preparation")}])
        self.check_correction(lines, item, "diluent", diluent={**solvent, "mode": fixed})

    def test_adding_solvent_is_not_a_fill_target(self):
        self.check_solvent_mode("dilute_add", "q_s_to_total", "added")

    def test_filling_to_target_is_not_an_addition(self):
        self.check_solvent_mode("dilute_to_volume", "added", "q_s_to_total")

    def test_same_rp_requires_a_common_group_also_for_mixing_at_use(self):
        lines = [line("合成散甲", 1, unit="g", days=7), line("合成散乙", 2, unit="g", days=7)]
        item = _item("mixing", method="at_use", mix_scope="same_rp",
                     components=[{"line_no": 1, "quantity": _q(1)}, {"line_no": 2, "quantity": _q(1)}])
        item["targets"] = [{"scope": "line", "number": i} for i in (1, 2)]
        self.check(lines, item, "targets")
        lines[1]["rp_no"] = 1
        self.check(lines, item)
        rx = self.seed(lines, item)
        with self.assertRaises(InvalidFields) as caught:
            prescriptions.draft(self.db, {"lines": [lines[0], {**lines[1], "rp_no": 2}], "instructions": [item],
                                          "mixes": [], "prep_groups": []},
                                prescription_id=rx["prescription_id"])
        self.assertEqual(caught.exception.fields, ["instructions.1.targets"])

    def test_partial_injection_does_not_erase_the_known_volumes_or_imply_a_missing_one(self):
        def ml(n):
            return _q(n, "mL", "preparation")

        lines = [line("合成" + name, form="5", unit="本", total_quantity=1, total_unit="本") for name in ("甲", "乙")]
        ingredient = {**_q(10, "mg", "preparation"), "basis": "ingredient"}
        item = _item("injection_mix", prep_mode="admixture", bags=2, components=[
            {"line_no": 1, "role": "active", "withdraw_volume": ml("9.5")},
            {"line_no": 2, "role": "additive", "ingredient_amount": ingredient}])
        v = item["value"]
        v["total_volume"] = ml(9)
        self.check(lines, item, "total_volume")
        v["total_volume"] = ml(10)
        self.check(lines, item)
        v["diluent"] = {"name": "合成溶媒", "volume": ml("1/2"), "mode": "added"}
        self.check(lines, item)
        v["diluent"]["volume"] = ml(1)
        self.check(lines, item, "total_volume")
        v["diluent"].update(volume=ml(10), mode="q_s_to_total")
        self.check(lines, item)
        v["components"][0]["withdraw_volume"] = ml(11)
        self.check(lines, item, "total_volume")
        del v["total_volume"]
        self.check(lines, item, "total_volume")

    def test_mixing_compares_explicit_ratios_only_on_matching_measures(self):
        lines = [line("合成散" + name, unit="g", days=7) for name in ("甲", "乙")]
        one = {"line_no": 1, "quantity": _q(1), "ratio_basis": "mass", "ratio": "1"}
        two = {"line_no": 2, "quantity": _q(2), "ratio_basis": "mass", "ratio": "1"}
        item = _item("mixing", method="at_use", components=[one, two], finish_quantity=_q(3))
        self.check_correction(lines, item, "components", components=[one, {**two, "ratio": "2"}])
        two["quantity"] = _q(2, meaning="day")
        item["value"]["finish_quantity"] = _q(14)
        self.check(lines, item)
        two["quantity"] = _q(2, "mg")
        self.check(lines, item)

    def test_preparation_and_finish_can_both_constrain_the_same_mixture(self):
        lines = [line("合成散" + name, unit="g", days=7) for name in ("甲", "乙")]
        components = [{"line_no": i, "quantity": _q(1, meaning="preparation")} for i in (1, 2)]
        item = _item("mixing", method="at_use", components=components, quantity=_q("0.5", meaning="preparation"),
                     finish_quantity=_q(2, meaning="preparation"))
        self.check_correction(lines, item, "quantity", quantity=_q(2, meaning="preparation"))
        del item["value"]["finish_quantity"]
        self.check(lines, item, "quantity")
        item["value"]["quantity"] = _q("0.5", meaning="container")
        self.check(lines, item)
        del item["value"]["components"]
        item["value"]["finish_quantity"] = _q(2, meaning="container")
        self.check(lines, item, "quantity")

    def test_added_solvent_in_component_role_counts_toward_exact_volume(self):
        lines = [line("合成注" + name, form="5", unit="本", total_quantity=1, total_unit="本") for name in ("甲", "乙")]

        def volume(n):
            return _q(n, "mL", "preparation")

        item = _item("injection_mix", prep_mode="dilute_add", bags=7, total_volume=volume(50), components=[
            {"line_no": 1, "role": "active", "withdraw_volume": volume(10)},
            {"line_no": 2, "role": "diluent", "withdraw_volume": volume(35)}])
        self.check_correction(lines, item, "total_volume", total_volume=volume(45))
        item["value"]["prep_mode"] = "dilute_to_volume"
        self.check(lines, item)

    def test_equal_mixing_checks_both_parts_and_total_without_inventing_an_amount(self):
        lines = [line("合成散" + name, unit="g", days=7) for name in ("甲", "乙")]
        first, second = {"line_no": 1, "quantity": _q(1)}, {"line_no": 2, "quantity": _q(2)}
        item = _item("mixing", method="at_use", components=[first, second],
                     finish_mode="equal_ratio", finish_quantity=_q(3))
        self.check(lines, item, "components")
        second["quantity"] = _q(1)
        self.check(lines, item, "finish_quantity")
        second.pop("quantity")
        second["ratio"] = "1"
        self.check(lines, item)
        first["quantity"] = _q(4)
        self.check(lines, item, "finish_quantity")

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

    def test_counted_tubes_constrain_the_yield_with_or_without_explicit_quantities(self):
        lines = [line(name, form="3", amount="6", unit="g") for name in ("合成外用A", "合成外用B")]
        components = [{"line_no": n, "tube_size": _q(6, meaning="container"), "tube_count": 1} for n in (1, 2)]
        item = _item("topical_mix", components=components,
                     containers={"count": 2, "per_container": _q(5, meaning="container")})
        self.check_correction(lines, item, "containers",
                              containers={"count": 2, "per_container": _q(6, meaning="container")})
        for component in components:
            component["quantity"] = _q(6)
            self.check(lines, item, "containers")
        item["value"]["containers"]["per_container"] = _q(6, meaning="container")
        self.check(lines, item)  # Each drug contributes once, even with both representations.

    def test_tube_totals_are_exact_and_do_not_supply_missing_counts(self):
        lines = [line(name, form="3", amount="1", unit="g") for name in ("合成外用A", "合成外用B")]
        tube = {"line_no": 1, "tube_size": _q("1/3", meaning="container"), "tube_count": 3}
        other = {"line_no": 2, "quantity": _q(1)}
        item = _item("topical_mix", components=[tube, other], finish_quantity=_q(2))
        self.check(lines, item)
        value = item["value"]
        value["finish_quantity"] = _q(3)
        self.check(lines, item, "finish_quantity")
        del tube["tube_count"]
        self.check(lines, item)
        tube["tube_count"] = 3
        value["finish_quantity"] = _q(1, meaning="container")
        self.check(lines, item)  # No prepared container count.
        del value["finish_quantity"]
        value["base"] = {"name": "合成基剤", "mode": "q_s_to_total", "quantity": _q("0.9")}
        value["components"][1] = {"line_no": 2, "ratio": "1"}
        self.check(lines, item, "base")
        value["base"]["quantity"] = _q(3)
        self.check(lines, item)

    def test_tube_total_is_not_a_per_tube_amount_or_an_extra_component(self):
        lines = [line(form="3", amount="6", unit="g")]
        component = {"line_no": 1, "tube_size": _q(6), "tube_count": 2}
        item = _item("topical_mix", components=[component], finish_quantity=_q(6))
        self.check(lines, item)
        component["quantity"] = _q(6)
        self.check(lines, item)
        component["quantity"] = _q(12)
        self.check(lines, item, "components")
        component["tube_size"] = _q(3, meaning="container")
        self.check(lines, item, "components")
        component["quantity"] = _q(6, meaning="preparation")
        self.check(lines, item)
        for meaning in ("preparation", "total"):
            item["value"]["finish_quantity"] = _q(7, meaning=meaning)
            self.check(lines, item, "finish_quantity")

    def test_legacy_tube_total_can_be_corrected_to_a_container_size(self):
        lines = [line(form="3", amount="12", unit="g")]
        component = {"line_no": 1, "tube_size": _q(6), "tube_count": 2, "quantity": _q(12)}
        item = _item("topical_mix", components=[component], finish_quantity=_q(12))
        self.check_correction(lines, item, "components",
                              components=[{**component, "tube_size": _q(6, meaning="container")}])

    def test_product_tube_counts_are_checked_independently_of_weight(self):
        lines = [line(form="3", amount="10", unit="g")]
        component = {"line_no": 1, "tube_size": _q(10), "tube_count": 2, "quantity": _q(3, "本")}
        item = _item("topical_mix", components=[component], finish_quantity=_q(10))
        self.check_correction(lines, item, "components", components=[{**component, "quantity": _q(2, "本")}])
        for quantity, error in (
            (_q(1, "本"), "components"), (_q(2, "本", "preparation"), None),
            (_q(1, "本", "preparation"), "components"), (_q("1/2", "本", "single"), None),
            (_q(3, "本", "single"), "components"), ({**_q(3, "本", "preparation"), "basis": "ingredient"}, None),
        ):
            with self.subTest(quantity=quantity):
                component["quantity"] = quantity
                self.check(lines, item, error)
        component["quantity"] = _q(3, "本")
        component["tube_size"] = _q(5, meaning="container")
        self.check(lines, item, "components")
        component["quantity"] = _q(2, "本")
        self.check(lines, item)
        component["quantity"] = _q(3, "本")
        del component["tube_size"]
        self.check(lines, item, "components")
        del component["tube_count"]
        self.check(lines, item)
        item["value"]["components"] = [{"line_no": 1, "tube_size": _q(3, "本"), "tube_count": 2}]
        self.check(lines, item, "components")

    def test_equal_ratio_checks_individual_amounts_even_when_the_sum_matches(self):
        lines = [line(name, form="3", amount=str(n), unit="g") for name, n in (("合成外用A", 1), ("合成外用B", 9))]
        components = [{"line_no": 1, "quantity": _q(1)}, {"line_no": 2, "quantity": _q(9)}]
        item = _item("topical_mix", finish_mode="equal_ratio", components=components,
                     containers={"count": 2, "per_container": _q(5, meaning="container")})
        self.check_correction(lines, item, "components", finish_mode="each_amount")
        del item["value"]["containers"]
        self.check(lines, item, "components")
        components[0] = {"line_no": 1, "tube_size": _q(3, meaning="container"), "tube_count": 3}
        self.check(lines, item)
        components[0]["tube_count"] = 2
        self.check(lines, item, "components")

    def test_equal_ratio_compares_only_like_amounts_and_excludes_the_base(self):
        lines = [line(name, form="3", amount="1", unit="g") for name in ("合成外用A", "合成外用B", "合成外用C")]
        components = [{"line_no": 1, "quantity": _q("1/2")}, {"line_no": 2, "ratio": "1"},
                      {"line_no": 3, "quantity": _q(2)}]
        item = _item("topical_mix", finish_mode="equal_ratio", components=components,
                     base={"name": "合成基剤", "mode": "added", "quantity": _q(3)})
        self.check(lines, item, "components")
        for other in (_q("0.5"), _q(2, "mL"), _q(2, meaning="single"), {**_q(2), "basis": "ingredient"}):
            with self.subTest(other=other):
                components[2]["quantity"] = other
                self.check(lines, item)

    def test_topical_explicit_ratios_agree_only_with_comparable_quantities(self):
        lines = [line(name, form="3", amount="1", unit="g") for name in ("合成外用A", "合成外用B")]
        first = {"line_no": 1, "ratio_basis": "equal", "quantity": _q(1)}
        second = {"line_no": 2, "ratio_basis": "equal", "quantity": _q(2)}
        item = _item("topical_mix", components=[first, second])
        self.check(lines, item, "components")
        first.update(ratio_basis="mass", ratio="1/2")
        second.update(ratio_basis="mass", ratio="1")
        self.check(lines, item)
        second["quantity"] = _q(3)
        self.check(lines, item, "components")
        second["quantity"] = _q(3, "mg")
        self.check(lines, item)
        del first["quantity"], second["quantity"]
        item["value"]["finish_mode"] = "equal_ratio"
        self.check(lines, item, "components")
        second["ratio"] = "0.5"
        self.check(lines, item)
        second.update(tube_size=_q(1, "mL", "container"), tube_count=1)
        self.check(lines, item, "components")

    def test_equal_parts_do_not_require_a_unit_to_compare_explicit_ratios(self):
        lines = [line(name, form="3", amount="5", unit="g") for name in ("合成外用A", "合成外用B")]
        components = [{"line_no": n, "quantity": _q(5), "ratio": str(r)} for n, r in ((1, 1), (2, 9))]
        item = _item("topical_mix", components=components, finish_mode="equal_ratio", finish_quantity=_q(10))
        corrected = [components[0], {**components[1], "ratio": "1"}]
        self.check_correction(lines, item, "components", components=corrected)
        components[0]["ratio_basis"] = "mass"
        self.check(lines, item, "components")
        components[1]["ratio"] = "1/1"
        self.check(lines, item)

    def test_single_application_cannot_exceed_the_same_products_tube_total(self):
        lines = [line(form="3", amount="12", unit="g")]
        component = {"line_no": 1, "quantity": _q(13, meaning="single"),
                     "tube_size": _q(6, meaning="container"), "tube_count": 2}
        item = _item("topical_mix", components=[component], finish_quantity=_q(12))
        self.check_correction(lines, item, "components", components=[{**component, "quantity": _q(1, meaning="single")}])
        for quantity in (_q(12, meaning="single"), _q(12, meaning="preparation"), _q(13, "mL", "single"),
                         {**_q(13, meaning="single"), "basis": "ingredient"}):
            component["quantity"] = quantity
            self.check(lines, item)
        # The amount of active ingredient cannot be compared with the weight of the product.
        for size in (_q(6, meaning="container"), _q(12)):
            component["tube_size"] = size
            component["quantity"] = {**_q(1, meaning="preparation"), "basis": "ingredient"}
            self.check(lines, item)
        component["tube_size"] = _q(6, meaning="container")
        component["quantity"] = _q(12, "mL")
        self.check(lines, item, "components")
        # An amount used for the preparation must match the counted tubes even when it is smaller.
        component["quantity"] = _q(1, meaning="preparation")
        self.check(lines, item, "components")
        component["tube_size"] = _q(12)
        component["quantity"] = _q("25/2", meaning="preparation")
        self.check(lines, item, "components")

    def test_all_separate_packs_leave_the_excipient_as_only_a_minimum(self):
        lines = [line(unit="g", days=2)]
        item = _item("powder_liquid_mix", dosage_form="powder", finish_quantity=_q(2),
                     components=[{"line_no": 1, "product_quantity": _q(1), "separate_pack": True}],
                     excipient={"name": "合成賦形剤", "mode": "added", "quantity": _q(1)})
        self.check(lines, item)
        item["value"]["finish_quantity"] = _q("1/2")
        self.check(lines, item, "finish_quantity")

    def test_tube_total_is_not_a_single_application_amount(self):
        lines = [line(form="3", amount="12", unit="g")]
        component = {"line_no": 1, "quantity": _q(1, meaning="single"),
                     "tube_size": _q(6, meaning="container"), "tube_count": 2}
        item = _item("topical_mix", components=[component], finish_quantity=_q(12))
        self.check(lines, item)
        item["value"]["finish_quantity"] = _q(1)
        self.check(lines, item, "finish_quantity")

    def test_known_subtotal_after_reconstitution_limits_the_final_amount(self):
        lines = [line("合成液A", unit="g", days=2), line("合成液B", unit="mL", days=2)]
        components = [{"line_no": 1, "product_quantity": _q(1), "reconstitution": "before"},
                      {"line_no": 2, "product_quantity": _q(3, "mL"), "reconstitution": "after"}]
        item = _item("powder_liquid_mix", dosage_form="dry_syrup", components=components,
                     finish_quantity=_q(2, "mL"))
        self.check_correction(lines, item, "finish_quantity", finish_quantity=_q(3, "mL"))
        components[0]["product_quantity"] = _q(1, "mL")
        item["value"]["finish_quantity"] = _q(3, "mL")
        self.check(lines, item)
        components[1]["separate_pack"] = True
        item["value"]["finish_quantity"] = _q(1, "mL")
        self.check(lines, item)

    def test_unmarked_product_amount_survives_other_ingredient_stages(self):
        lines = [line("合成液A", unit="mL", days=2), line("合成液B", unit="mL", days=2)]
        ingredient = {"line_no": 1, "ingredient_quantity": {**_q(1, "mg"), "basis": "ingredient"}}
        components = [ingredient, {"line_no": 2, "product_quantity": _q(3, "mL")}]
        item = _item("powder_liquid_mix", dosage_form="dry_syrup", components=components,
                     finish_quantity=_q(2, "mL"))
        for stage in ("before", "after"):
            with self.subTest(stage=stage):
                ingredient["reconstitution"] = stage
                self.check(lines, item, "finish_quantity")
                components[1]["separate_pack"] = True
                self.check(lines, item)
                del components[1]["separate_pack"]
        self.check_correction(lines, item, "finish_quantity", finish_quantity=_q(3, "mL"))

    def test_unmarked_subtotal_and_dissolved_subtotal_are_separate_lower_bounds(self):
        lines = [line("合成液" + code, unit="mL", days=2) for code in "ABC"]
        components = [{"line_no": 1, "product_quantity": _q(3, "mL"), "reconstitution": "after"},
                      {"line_no": 2, "product_quantity": _q(2, "mL")},
                      {"line_no": 3, "product_quantity": _q(2, "mL")}]
        item = _item("powder_liquid_mix", dosage_form="dry_syrup", components=components,
                     finish_quantity=_q(3, "mL"))
        self.check(lines, item, "finish_quantity")
        item["value"]["finish_quantity"] = _q(4, "mL")
        self.check(lines, item)
        components[0]["product_quantity"] = _q(5, "mL")
        self.check(lines, item, "finish_quantity")

    def test_reconstitution_does_not_change_known_packet_counts(self):
        lines = [line(unit="g", days=2, per_day=2)]
        packets = {"count": 6, "packets_per_dose": 2, "uneven": False}
        item = _item("powder_liquid_mix", dosage_form="dry_syrup", packets=packets,
                     components=[{"line_no": 1, "product_quantity": _q(6), "reconstitution": "before"}])
        self.check_correction(lines, item, "packets", packets={**packets, "count": 8})
        self.check(lines, {**item, "timings": ["morning"]})
        packets["uneven"] = True
        self.check(lines, item)

    def test_ingredient_only_row_preserves_its_reconstitution_stage(self):
        lines = [line("合成液A", unit="g", days=2), line("合成液B", unit="mL", days=2)]
        before = {"line_no": 1, "reconstitution": "before",
                  "ingredient_quantity": {**_q(1, "mg"), "basis": "ingredient"}}
        after = {"line_no": 2, "reconstitution": "after", "product_quantity": _q(3, "mL")}
        addition = {"name": "合成賦形剤", "mode": "added", "quantity": _q(2, "mL")}
        item = _item("powder_liquid_mix", dosage_form="dry_syrup", components=[before, after],
                     excipient=addition, finish_quantity=_q(4, "mL"))
        self.check(lines, item)
        self.check_legacy_can_advance(lines, item)
        before["product_quantity"] = _q(1)
        self.check(lines, item)
        del before["product_quantity"]
        item["value"]["finish_quantity"] = _q(2, "mL")
        self.check(lines, item, "finish_quantity")  # The dissolved product alone exceeds the yield.
        item["value"]["finish_quantity"] = _q(4, "mL")
        addition["quantity"] = _q(5, "mL")
        self.check(lines, item, "finish_quantity")
        addition["quantity"] = _q(2, "mL")
        before["reconstitution"] = "after"
        self.check(lines, item, "finish_quantity")  # Same stage, so the known amounts are additive.
        del before["reconstitution"]
        self.check(lines, item, "finish_quantity")  # No evidence of a different stage.
        before.update(reconstitution="before", separate_pack=True)
        self.check(lines, item, "finish_quantity")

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

    def test_added_excipient_still_bounds_the_yield_across_reconstitution_stages(self):
        lines = [line(name, unit="mL", days=1) for name in ("合成液A", "合成液B")]
        ingredient = {**_q(1, "mg"), "basis": "ingredient"}
        components = [{"line_no": 1, "ingredient_quantity": ingredient, "reconstitution": "before"},
                      {"line_no": 2, "ingredient_quantity": ingredient, "reconstitution": "after"}]
        item = _item("powder_liquid_mix", dosage_form="liquid", components=components,
                     excipient={"name": "合成賦形剤", "mode": "added", "quantity": _q(3, "mL")},
                     finish_quantity=_q(2, "mL"))
        self.check_correction(lines, item, "finish_quantity", finish_quantity=_q(4, "mL"))
        value = item["value"]
        value["finish_quantity"] = _q(3, "mL")
        self.check(lines, item)
        del value["finish_quantity"]
        value["packets"] = {"count": 2, "per_packet": _q(1, "mL", "container")}
        self.check(lines, item, "packets")
        value["packets"]["uneven"] = True
        self.check(lines, item)
        value["finish_quantity"] = _q(2, "g")
        self.check(lines, item)
        value["finish_quantity"] = _q(2, "mL", "single")
        self.check(lines, item)

    def test_reconstitution_does_not_hide_an_independent_addition_or_combine_stages(self):
        lines = [line(name, unit="mL", days=1) for name in ("合成液A", "合成液B")]
        components = [{"line_no": 1, "product_quantity": _q(2, "mL"), "reconstitution": "before"},
                      {"line_no": 2, "product_quantity": _q(2, "mL"), "reconstitution": "after"}]
        addition = {"name": "合成賦形剤", "quantity": _q(3, "mL")}
        item = _item("powder_liquid_mix", dosage_form="dry_syrup", components=components,
                     excipient=addition, finish_quantity=_q(2, "mL"))
        self.check(lines, item, "finish_quantity")
        item["value"]["finish_quantity"] = _q(4, "mL")
        self.check(lines, item)
        addition["mode"] = "q_s_to_total"
        self.check(lines, item, "finish_quantity")
        addition["quantity"] = _q(4, "mL")
        self.check(lines, item)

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

    def test_packets_for_one_dose_cannot_exceed_the_supply(self):
        lines = [line(unit="g", amount="2", days=1, per_day=1)]
        packets = {"count": 2, "per_packet": _q(1, meaning="container"), "packets_per_dose": 3}
        item = _item("powder_liquid_mix", dosage_form="powder", finish_quantity=_q(2),
                     components=[{"line_no": 1, "product_quantity": _q(2)}], packets=packets)
        self.check_correction(lines, item, "packets", packets={**packets, "packets_per_dose": 2})
        del packets["per_packet"]
        for uneven in (False, True):
            packets["uneven"] = uneven
            self.check([line(unit="g", days=1)], item, "packets")
            self.check(lines, {**item, "timings": ["morning"]}, "packets")

    def test_packet_counts_use_only_explicit_common_unrestricted_doses(self):
        lines = [line(unit="g", days=2, per_day=2)]
        packets = {"count": 8, "packets_per_dose": 2}
        item = _item("powder_liquid_mix", dosage_form="powder", packets=packets,
                     components=[{"line_no": 1, "product_quantity": _q(2)}])
        self.check(lines, item)
        for count in (6, 10):
            packets["count"] = count
            self.check(lines, item, "packets")
        self.check(lines, {**item, "starts_on": "2026-12-21"})
        self.check(lines, {**item, "timings": ["morning"]})
        self.check([line(unit="g", days=2)], item)
        self.check([line(unit="g", days=2, per_day=2, interval_days=2)], item)
        self.check([line(form="2", unit="g", times=2)], item)
        packets["uneven"] = True
        self.check(lines, item)
        del packets["uneven"]
        del packets["packets_per_dose"]
        self.check(lines, item)

    def test_single_amount_and_whole_supply_require_a_fixed_frequency(self):
        lines = [line(unit="g", days=2, per_day=2)]
        product = {"line_no": 1, "product_quantity": _q("1/2", meaning="single")}
        packets = {"count": 4, "per_packet": _q("0.5", meaning="container")}
        item = _item("powder_liquid_mix", dosage_form="powder", components=[product], packets=packets)
        self.check(lines, item)
        packets["count"] = 3
        self.check(lines, item, "packets")
        self.check([line(unit="g", days=2, timings=["morning", "evening"])], item)
        self.check([line(unit="g", days=2, per_day=2, portions=["0.3", "0.7"])], item)
        self.check(lines, {**item, "ends_on": "2026-12-21"})
        lines.append(line("合成薬B", 2, unit="g", days=2, per_day=1))
        item["targets"] = [{"scope": "line", "number": n} for n in (1, 2)]
        second = {**product, "line_no": 2}
        item["value"]["components"].append(second)
        self.check(lines, item)
        second["separate_pack"] = True
        self.check(lines, item, "packets")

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
        self.check_legacy_can_advance(lines, item)

    def check_legacy_can_advance(self, lines, item):
        rx = self.seed(lines, item)
        order = dispensing.write(self.db, {"prescription": rx["prescription_id"], "expected_version": rx["version"]},
                                 "dispensing.create", self.ctx)["record"]
        self.assertEqual(order["blocked_reasons"], [])
        self.assertEqual(self.step(self.step(order))["step"], "audit")
        detail = dispensing.detail(self.db, {"id": order["order_id"]}, self.ctx)
        self.assertEqual(detail["prescription"]["instructions"], [item])

    def test_legacy_conflict_blocks_work_already_past_packaging(self):
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(2)}],
                     packets={"count": 2, "packets_per_dose": 3})
        rx = self.seed([line(unit="g", days=1, per_day=1)], item)
        order = dispensing.write(self.db, {"prescription": rx["prescription_id"], "expected_version": rx["version"]},
                                 "dispensing.create", self.ctx)["record"]
        order = self.step(order)
        for step, following in (("packaging", "audit"), ("audit", "stapling"), ("stapling", "set"), ("set", "set")):
            with self.subTest(step=step):
                self.assertEqual(order["step"], step)
                self.assertEqual([b["reason"] for b in order["blocked_reasons"]], ["status_conflict"])
                for action in ("start", "done"):
                    with self.assertRaisesRegex(Conflict, "unconfirmed_instruction"):
                        self.step(order, action)
                detail = dispensing.detail(self.db, {"id": order["order_id"]}, self.ctx)
                self.assertEqual(detail["record"]["events"], order["events"])
                # Seed each pre-fix state directly. Progress through the public API must remain blocked.
                with transaction(self.db):
                    order = dispensing._append(self.db, order, self.actor, step, "done", following,
                                               "ready" if step == "set" else "open")
        self.assertEqual(order["status"], "ready")
        self.assertFalse(order["ready"])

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
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.step(current)
        restarted = self.step(current, "restart")
        self.assertEqual(restarted["step"], "input")
        self.assertFalse(restarted["changed"])
        self.assertEqual(self.step(self.step(restarted))["step"], "audit")
