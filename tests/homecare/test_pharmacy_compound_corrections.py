"""混合・注射の指示を合成の原本から読み、訂正前後の明細・内訳と調剤の照合を確かめる。"""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import transaction
from homecare_testkit import REGISTRY
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_sources as documents
import pharmacy_instruction_diff as diff
import pharmacy_instruction_store as store
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rp as rp
import pharmacy_rx_products as products
import pharmacy_usage_master as master
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import encode, example
from test_pharmacy_mixture_quantities import _q
import test_pharmacy_paper_trace as trace
from test_pharmacy_pca_transfer import _pca
from test_pharmacy_prior_instructions import _instruction

_TABLE = json.loads((origin.FIXTURES / "rx_complex_cases.json").read_text(encoding="utf-8"))
_MIX = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2"}]


def _lookup(codes):
    return {code: {"name": name, "unit": unit, "form_code": form, "generic_name": "", "generic": False}
            for code, (name, unit, form) in _TABLE["master"].items() if code in codes}


def _ml(amount):
    return _q(amount, "mL", "preparation")


def _injection(number, route, technique, **fields):
    return _instruction("injection", "line", number, route=route, technique=technique, **fields)


class TestCompoundCorrections(TestCase):
    def setUp(self):
        self.case = trace.TestPaperTrace()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.enterContext(patch.object(products, "_lookup", _lookup))

    def values(self, lines, *items, **fields):
        return {"patient_id": self.case.pid, "issued_on": origin.ISSUED, "institution": "合成医院",
                "lines": lines, "prep_groups": [], "mixes": [], "instructions": list(items), **fields}

    def scan(self, profile, source, *extra):
        rows = [*_TABLE["profiles"][profile][source], *extra]
        if source == "paper":
            header = self.case.cases["paper"].symbols[0][0].partition(b"\r\n82,")[0].decode("shift_jis").splitlines()
            return self.scan_raw(trace._raw(header + rows))
        return self.scan_raw(encode(example(date="R081218")[:7] + rows))

    def scan_raw(self, raw):
        case = self.case
        draft, = session.scan(case.db, REGISTRY, {"patient_id": case.pid, "scan_id": None,
                              "symbols": [(raw, None)], "unreadable": 0}, actor=case.actor,
                              staff_id=case.actor, allowed=None)["drafts"]
        return draft

    def book_link(self, rx, draft, pairs, *items):
        case = self.case
        with transaction(case.db):
            held = documents.create_tx(case.db, REGISTRY, case.pid, draft["read_id"], actor=case.actor, allowed=None,
                                       expected_patient_version=1, instructions=list(items))
        return {"patient_id": case.pid, "expected_patient_version": 1, "action": "link", "expected_version": 1,
                "read_source_id": held["read_source_id"], "prescription_id": rx["prescription_id"],
                "prescription_version": rx["version"], "pairs": pairs}

    def rejected(self, fields, values, **args):
        with self.assertRaises(InvalidFields) as error:
            self.case.write("preview", {"values": values, **args})
        self.assertEqual(error.exception.fields, [fields])

    def check_legacy(self, values, error):
        """An old edition remains readable, but cannot authorize work or be silently copied."""
        self.rejected(error, values)
        case = self.case
        rx = case.save({"values": {**values, "instructions": []}})
        key = rx["prescription_id"]
        with transaction(case.db):
            store.append_tx(case.db, "prescription", key, 1, case.pid, case.actor, values["instructions"])
        old = prescriptions.prescription(case.db, key)
        self.assertEqual(old["instructions"], values["instructions"])
        order, = dispensing.for_prescription(case.db, old)
        self.assertEqual(order["blocked_reasons"], [
            {"kind": item["kind"], "reason": "status_conflict", "targets": item["targets"]}
            for item in old["instructions"]])
        shown = self.case.write("preview", {"id": key, "expected_version": 1,
                                          "values": {"note": "合成追記", "instructions": old["instructions"]}})
        self.assertEqual(shown["instructions"], old["instructions"])
        self.rejected(error, dict(values, copied_from=key, issued_on="2026-12-22"), expected_source_version=1,
                      expected_previous_key=f"source:{rx['source_id']}")

    def test_topical_do_keeps_site_base_and_dispensed_containers_separate(self):
        rows = [line("合成外用" + name, form="3", amount=str(amount), unit="g", drug_code=f"69000002{n}")
                for n, (name, amount) in enumerate((("甲", 10), ("乙", 20)), 1)]
        plain = self.case.write("preview", {"values": self.values(rows)})
        self.assertFalse(plain["mixes"] or plain.get("instructions") or any(r["mixing"] for r in plain["lines"]))
        item = _instruction("topical_mix", "mix", 1, components=[
            {"line_no": 1, "quantity": _q(10), "ratio": "1", "ratio_basis": "mass"},
            {"line_no": 2, "quantity": _q(20), "ratio": "2", "ratio_basis": "mass"}],
            base={"name": "合成基剤甲", "quantity": _q(10), "mode": "added"}, finish_quantity=_q(40),
            site={"location": "前腕", "laterality": "left"},
            containers={"count": 2, "per_container": _q(20, meaning="container")})
        values = self.values([dict(row, mix_no=1) for row in rows], item, mixes=_MIX)
        original = self.case.save({"values": values})
        copied = deepcopy(item)
        copied["origin"] = {"kind": "prescription", "id": original["prescription_id"], "version": 1}
        copied["value"]["site"]["laterality"] = "right"
        copied["value"]["base"]["name"] = "合成基剤乙"
        request = {"values": dict(values, copied_from=original["prescription_id"], issued_on="2026-12-20",
                                  instructions=[copied]), "expected_source_version": 1,
                   "expected_previous_key": f"source:{original['source_id']}", "expected_patient_version": 1}
        preview = self.case.write("preview", request)
        self.assertEqual(preview["instruction_comparison"]["items"][0]["changed_axes"], ["base", "site"])
        saved = self.case.save(request, expected_digest=preview["digest"])
        self.assertEqual(self.case.history(saved["prescription_id"])["instructions"], [copied])
        self.assertEqual(self.case.history(original["prescription_id"])["instructions"], [item])
        dispensed = deepcopy(copied)
        dispensed["value"]["containers"] = {"count": 4, "per_container": _q(10, meaning="container"),
                                           "dispensing_changed": True}
        change, = diff.compare_instructions([copied], [dispensed])["items"]
        self.assertEqual(change["changed_axes"], ["containers"])
        self.assertEqual([row["total_quantity"] for row in saved["lines"]], [10, 20])

    def test_mixture_cannot_omit_a_member_even_if_the_subtotal_balances(self):
        first = {"line_no": 1, "quantity": _q(10)}
        item = _instruction("topical_mix", "mix", 1, components=[first], finish_quantity=_q(10))
        rows = [line("合成外用" + name, form="3", unit="g", amount="10", mix_no=1) for name in "甲乙"]
        self.check_legacy(self.values(rows, item, mixes=_MIX), "instructions.1.components")

    def test_powder_same_finish_after_correction_and_rescan_distinguishes_ingredient_and_excipient(self):
        case = self.case
        paper = self.scan("powder", "paper")
        self.assertFalse(paper["record"].get("required_detail_sections"))
        rows = deepcopy(paper["record"]["lines"])
        for row in rows:
            row["usage"] = "合成内服"
            row["direction"]["code"] = master.DUMMY_CODE
        powder = _instruction("powder_liquid_mix", "rp", 1, dosage_form="powder", components=[
            {"line_no": 1, "product_quantity": _q("0.3", meaning="day"),
             "ingredient_quantity": {**_q(30, "mg", "day"), "basis": "ingredient"}},
            {"line_no": 2, "product_quantity": _q("0.6", meaning="day"), "strength": "5%"}],
            finish_quantity=_q(3), excipient={"name": "合成賦形甲", "quantity": _q("0.3"), "mode": "added"})
        unclear = deepcopy(powder)
        del unclear["value"]["components"][0]["ingredient_quantity"]["basis"]
        self.rejected("instructions.1.quantity", self.values(rows, unclear))
        values = self.values(rows, powder, **{k: paper["record"][k] for k in ("institution", "department", "prescriber")})
        rx = case.save({"values": values, "read": {"id": paper["read_id"], "row_ids": [1, 2], "excluded": []}})
        key = rx["prescription_id"]
        book = self.scan("powder", "book")
        pairs = [{"source_position": n, "prescription_position": n} for n in (1, 2)]
        link = self.book_link(rx, book, pairs, powder)
        ingredient, strength, excipient = (deepcopy(powder) for _ in range(3))
        ingredient["value"]["components"][0]["ingredient_quantity"]["amount"] = "60"
        strength["value"]["components"][1]["strength"] = "10%"
        excipient["value"]["excipient"]["name"] = "合成賦形乙"
        changes = (("components", ingredient), ("components", strength), ("excipient", excipient))
        for version, (axis, changed) in enumerate(changes, 1):
            revised = case.save({"id": key, "expected_version": version, "values": {"instructions": [changed]}})
            reread = self.scan("powder", "paper")
            self.assertEqual(reread["duplicate"]["prescription_id"], key)
            self.assertIsNone(reread["record"])
            history = case.history(key)
            self.assertEqual(history["instructions"], [changed])
            self.assertEqual([(r["dosage"]["amount"], r["days"]) for r in history["lines"]], [("0.3", 3), ("0.6", 3)])
            compared = case.write("reconcile-preview", {**link, "prescription_version": revised["version"]})
            change, = compared["instruction_comparison"]["items"]
            self.assertEqual(change["changed_axes"], [axis])
            self.assertEqual(change["axes"]["finish_quantity"]["status"], "same")
            self.assertEqual(change["prescribed"], changed)
            self.assertEqual(change["dispensed"], powder)
        self.assertEqual(case.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 1)

    def test_paper_and_book_keep_dispensed_pens_and_needles_out_of_dose_and_mixture(self):
        paper = self.scan("pen", "paper", "101,2,6,,1", "111,2,1,,合成材料,", "201,2,1,2,2,790000001,合成注射針,7,1,本")
        book = self.scan("pen", "book", "201,2,合成注射針,7,本,2,790000001,1,,,", "301,2,合成材料,1,調剤,9,1,,1")
        for draft in (paper, book):
            rows = draft["record"]["lines"]
            self.assertEqual([(r["direction"]["form"], r["dosage"]["amount"], r["dosage"]["single"])
                              for r in rows], [("5", "2", ""), ("6", "7", "")])
            self.assertFalse(draft["record"].get("instructions") or any(row.get("route") for row in rows))
        rows = [line("合成注", form="5", unit="本", amount="2"), line("合成針", 2, form="6", unit="本", amount="7")]
        item = _instruction("injection_mix", "line", 2, prep_mode="single_fill", bags=1,
                            components=[{"line_no": 2, "role": "active", "withdraw_volume": _ml(1)}])
        self.rejected("instructions.1.targets", self.values(rows, item))

    def test_official_usage_restricts_an_instruction_even_when_the_line_route_is_blank(self):
        code = "3071000000000011"
        row = line("合成注", form="5", unit="本", code=code, usage=master.get(code)["name"])
        self.check_legacy(self.values([row], _injection(1, "subcutaneous", "single")), "instructions.1.route")
        infusion = _instruction("continuous_infusion", "line", 1, route="continuous_iv",
                                rate={"amount": "1", "numerator_unit": "mL", "time_unit": "hour"})
        for item in (infusion, _pca(1)):
            self.rejected("instructions.1.route", self.values([row], item))
        shown = self.case.write("preview", {"values": self.values([row], _injection(1, "intravenous", "single"))})
        self.assertEqual(shown["lines"][0]["route"], "")

    def test_overlapping_injection_techniques_share_the_rp_but_not_another_course(self):
        rows = [line("合成注" + name, form="5", unit="本") for name in "甲乙"]
        first = _injection(1, "subcutaneous", "single")
        second = _injection(2, "subcutaneous", "intermittent")
        self.check_legacy(self.values(rows, first, second), "instructions.2.conflict")
        self.rejected("instructions.2.conflict", self.values(rows, _injection(2, "intravenous", "single"), first))
        for lines, items in (
            ([rows[0], dict(rows[1], rp_no=2)], [first, second]),
            (rows, [dict(first, ends_on="2026-12-20"), dict(second, starts_on="2026-12-21")]),
            (rows, [dict(first, timings=["morning"]), dict(second, timings=["evening"])]),
        ):
            shown = self.case.write("preview", {"values": self.values(lines, *items)})
            self.assertEqual(shown["instructions"], items)

    def test_route_conflicts_across_injection_kinds_share_one_check_on_read_and_write(self):
        rows = [line("合成注" + name, form="5", unit="本") for name in "甲乙"]
        first = _injection(1, "continuous_iv", "continuous")
        infusion = _instruction("continuous_infusion", "line", 1, route="continuous_sc",
                                rate={"amount": "1", "numerator_unit": "mL", "time_unit": "hour"})
        self.check_legacy(self.values(rows, first, infusion), "instructions.2.conflict")
        self.rejected("instructions.2.conflict", self.values(rows, infusion, first))
        self.rejected("instructions.2.conflict", self.values(rows, first, _pca(2)))
        iv = dict(infusion, value=dict(infusion["value"], route="continuous_iv"))
        self.rejected("instructions.2.conflict", self.values(rows, _pca(1), iv))
        for items in ([first, iv], [dict(first, ends_on="2026-12-20"), dict(infusion, starts_on="2026-12-21")],
                      [dict(first, timings=["morning"]), dict(infusion, timings=["evening"])]):
            shown = self.case.write("preview", {"values": self.values(rows, *items)})
            self.assertEqual(shown["instructions"], items)

    def test_nine_routes_and_intervals_keep_omission_distinct_from_other(self):
        rows = [line("合成注" + str(n), n, form="5", unit="本", route=route)
                for n, route in enumerate((*rp.ROUTES, ""), 1)]
        self.assertEqual(len(rows), 10)
        techniques = {"continuous_sc": "continuous", "continuous_iv": "continuous", "peripheral_iv_drip": "drip",
                      "central_venous": "intermittent"}
        items = [_injection(n, route, techniques.get(route, "single")) for n, route in enumerate(rp.ROUTES, 1)]
        item = items[0]
        item["value"].update(interval={"pattern": "weekly"}, concentration={"amount": "5", "unit": "mg/mL"})
        saved = self.case.save({"values": self.values(rows, *items)})
        self.assertEqual(saved["instructions"], items)
        self.assertEqual(saved["lines"][-1]["route"], "")
        for axis, value in (("interval", {"pattern": "daily"}), ("interval", {"pattern": "prn", "condition": "合成条件"}),
                            ("concentration", {"amount": "10", "unit": "mg/mL"})):
            changed = {**item, "value": {**item["value"], axis: value}}
            change, = diff.compare_instructions([item], [changed])["items"]
            self.assertEqual(change["changed_axes"], [axis])
            self.assertNotIn("dose", change["axes"])

    def test_single_fill_cannot_consume_only_one_member_of_a_numbered_mixture(self):
        lines = [line("合成注" + name, form="5", unit="本", mix_no=1) for name in "甲乙"]
        item = _instruction("injection_mix", "mix", 1, prep_mode="single_fill", bags=1,
                            components=[{"line_no": 1, "role": "active", "withdraw_volume": _ml(1)}])
        self.check_legacy(self.values(lines, item, mixes=_MIX), "instructions.1.components")
        item["value"].update(prep_mode="reconstitute_partial",
                             diluent={"name": "合成溶媒", "line_no": 2, "volume": _ml(2), "mode": "added"})
        shown = self.case.write("preview", {"values": self.values(lines, item, mixes=_MIX)})
        self.assertEqual(shown["instructions"], [item])

    def test_home_infusion_uses_only_explicit_members_across_reordered_and_partial_books(self):
        rows = [line("合成" + name, 2 if n == 4 else 1, form="5", unit=unit, amount="2",
                     route="intramuscular" if n == 4 else "central_venous", drug_code=f"69000002{n}")
                for n, (name, unit) in enumerate((("基本液", "袋"), ("添加剤", "本"), ("フラッシュ", "本"),
                                                  ("別経路薬", "本")), 1)]
        plain = self.case.write("preview", {"values": self.values(rows)})
        self.assertFalse(plain.get("instructions") or plain["mixes"])
        item = _instruction("injection_mix", "line", 1, prep_mode="admixture", bags=2, container="bag",
                            components=[{"line_no": 1, "role": "base_solution", "withdraw_volume": _ml(45)},
                                        {"line_no": 2, "role": "additive", "withdraw_volume": _ml(5)}],
                            total_volume=_ml(50))
        item["targets"].append({"scope": "line", "number": 2})
        rx = self.case.save({"values": self.values(rows, item)})
        self.assertEqual(rx["instructions"], [item])
        self.assertEqual(len(rx["lines"]), 4)
        basic = "201,1,合成基本液,2,袋,2,690000021,1,,,"
        additive = "201,1,合成添加剤,2,本,2,690000022,1,,,"
        for ingredients in ([additive, basic], [basic]):
            raw = encode([*example(date="R081218")[:7], *ingredients, "301,1,合成輸液,1,調剤,4,1,,1"])
            draft = self.scan_raw(raw)
            pairs = [{"prescription_position": n, "unmatched_reason": "missing"} for n in (3, 4)]
            if len(ingredients) == 2:
                pairs.extend([{"source_position": 1, "prescription_position": 2},
                              {"source_position": 2, "prescription_position": 1}])
                book = deepcopy(item)
                for part in book["value"]["components"]:
                    part["line_no"] = 3 - part["line_no"]
                link = self.book_link(rx, draft, pairs, book)
                expected = "same"
            else:
                pairs.extend([{"source_position": 1, "prescription_position": 1},
                              {"prescription_position": 2, "unmatched_reason": "missing"}])
                link = self.book_link(rx, draft, pairs)
                expected = "uncomparable"
            compared = self.case.write("reconcile-preview", link)["instruction_comparison"]
            change, = compared["items"]
            self.assertEqual(change["status"], expected)
            self.assertEqual(change["prescribed"], item)
            if expected == "same":
                self.assertEqual(change["dispensed"], book)
            else:
                self.assertEqual(change["reason"], "prescribed_only")
                self.assertIsNone(change["dispensed"])

    def test_pca_review_binds_the_order_of_a_ratio_and_each_explicit_bag_detail(self):
        rows = [line("合成注" + name, form="5", unit="本", mix_no=1, route="continuous_sc", drug_code=f"69000002{n}")
                for n, name in enumerate("甲乙", 1)]
        proof = {"status": "confirmed", "confirmed_by": self.case.actor, "evidence_date": origin.ISSUED,
                 "evidence_version": "合成原本1"}
        pca = _pca(1, proof, scope="mix")
        item = _instruction("injection_mix", "mix", 1, prep_mode="at_use", bags=2, container="bag",
                            components=[{"line_no": 1, "role": "base_solution", "withdraw_volume": _ml(1)},
                                        {"line_no": 2, "role": "additive", "withdraw_volume": _ml(2), "strength": "5mg/mL"}],
                            diluent={"name": "合成溶媒甲", "volume": _ml(3), "mode": "added"})
        values = self.values(rows, pca, item, mixes=_MIX)
        rx = self.case.save({"values": values})
        request = {"id": rx["prescription_id"], "expected_version": 1}
        for field, value in (("bags", 3), ("container", "syringe"), ("strength", "10mg/mL"),
                             ("withdraw_volume", _ml(1)), ("diluent", "合成溶媒乙"), ("order", None)):
            with self.subTest(field=field):
                change = deepcopy(item)
                fields = {"instructions": [pca, change]}
                if field == "order":
                    fields.update(lines=rows[::-1], mixes=_MIX, prep_groups=[])
                    for part in change["value"]["components"]:
                        part["line_no"] = 3 - part["line_no"]
                elif field == "diluent":
                    change["value"][field]["name"] = value
                elif field in ("strength", "withdraw_volume"):
                    change["value"]["components"][1][field] = value
                else:
                    change["value"][field] = value
                self.rejected("instructions.1.reconfirm", fields, **request)
        self.assertEqual(prescriptions.prescription(self.case.db, rx["prescription_id"]), rx)
        self.assertEqual([tuple(row) for row in self.case.db.execute(
            "SELECT step, action FROM pharmacy_dispensing_events")], [("input", "done")])
