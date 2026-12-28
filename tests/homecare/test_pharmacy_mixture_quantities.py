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
        value["components"][0]["reconstitution"] = "after"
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
        return dispensing.write(self.db, body, "dispensing.step", self.ctx)["record"]

    def test_unchanged_legacy_conflict_can_be_read_but_must_be_fixed_before_packaging(self):
        lines = [line(unit="g", days=3)]
        item = _item("powder_liquid_mix", dosage_form="powder",
                     components=[{"line_no": 1, "product_quantity": _q(2)}],
                     excipient={"name": "合成賦形剤", "mode": "q_s_to_total", "quantity": _q(9)},
                     finish_quantity=_q(3))
        self.check(lines, item, "finish_quantity")
        rx = self.seed(lines, item)
        key = rx["prescription_id"]

        def update(previous, fields):
            preview = prescriptions.draft(self.db, fields, prescription_id=key)
            return prescriptions.update(self.db, key, fields, actor=self.actor, expected_version=previous["version"],
                                        expected_digest=preview["digest"])

        saved = update(rx, {"note": "合成補足", "instructions": [item]})
        self.assertEqual(saved["instructions"], [item])
        with self.assertRaises(InvalidFields):
            update(saved, {"lines": [line("合成別薬", unit="g", days=3)], "instructions": [item]})
        order = dispensing.write(self.db, {"prescription": key, "expected_version": saved["version"]},
                                 "dispensing.create", self.ctx)["record"]
        self.assertEqual([b["reason"] for b in order["blocked_reasons"]], ["status_conflict"])
        packaging = self.step(order)
        with self.assertRaisesRegex(Conflict, "unconfirmed_instruction"):
            self.step(packaging)
        corrected = {**item, "value": {**item["value"], "finish_quantity": _q(9)}}
        update(saved, {"instructions": [corrected]})
        current = dispensing.detail(self.db, {"id": order["order_id"]}, self.ctx)["record"]
        self.assertEqual(current["blocked_reasons"], [])
        self.assertTrue(current["changed"])
        restarted = self.step(current, "restart")
        self.assertEqual(self.step(self.step(restarted))["step"], "audit")
