"""合成処方で、持続注射・混注の変更をまたいで古いPCA確認が残らないことを確認する。"""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
import pharmacy_change_impact as impact
import pharmacy_dispensing as dispensing
import pharmacy_instruction_diff as diff
import pharmacy_instruction_store as instruction_store
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
import rx_timeline_cases as catalog


def _instruction(kind, number, **value):
    return {"kind": kind, "targets": [{"scope": "line", "number": number}], "origin": {"kind": "manual"},
            "status": "confirmed", "value": value}


def _concentration(amount):
    return {"numerator_amount": amount, "numerator_unit": "mg", "denominator_amount": "1", "denominator_unit": "mL"}


def _volume(amount):
    return {"amount": str(amount), "unit": "mL", "basis": "product", "meaning": "preparation"}


class TestPcaConfirmation(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = connect(Path(temp.name) / "pca.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        pid = patient(self.db, self.actor)["patient_id"]
        self.pca = _instruction("narcotic_pca", 1, narcotic_status="narcotic", route="continuous_sc",
                                applied_at="2026-12-20T09:00", device_kind="合成ポンプ",
                                basal_rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
                                concentration=_concentration("10"), pca_status="enabled",
                                bolus={"amount": "0.5", "unit": "mL", "basis": "product"}, lockout_minutes=15,
                                delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                                               "tamper_evident_checked": True, "flow_lock_checked": True},
                                confirmation={"status": "confirmed", "evidence_version": "合成原本1",
                                              "evidence_date": "2026-12-19", "confirmed_by": self.actor})
        self.pca["ends_on"] = "2026-12-24"
        self.infusion = _instruction("continuous_infusion", 1, route="continuous_sc", concentration=_concentration("10"),
                                     rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"})
        lines = [line(name, n, form="5", amount="1", unit="袋", route="continuous_sc",
                      total_quantity=1, total_unit="袋") for n, name in enumerate(["合成甲注", "合成乙注"], 1)]
        values = {"patient_id": pid, "issued_on": "2026-12-20", "institution": "合成病院", "lines": lines,
                  "instructions": [self.pca, self.infusion], "prep_groups": [], "mixes": []}
        digest = prescriptions.draft(self.db, values)["digest"]
        self.record = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)
        self.rid = self.record["prescription_id"]

    def preview(self, *items):
        return prescriptions.draft(self.db, {"instructions": list(items)}, prescription_id=self.rid)

    def update(self, *items):
        digest = self.preview(*items)["digest"]
        self.record = prescriptions.update(self.db, self.rid, {"instructions": list(items)}, actor=self.actor,
                                           expected_version=self.record["version"], expected_digest=digest)

    def pharmacy_write(self, op, body):
        return pharmacy_api.write(self.db, op, body, actor=self.actor, staff_id=self.actor,
                                  registry=REGISTRY, allowed=None)

    def save_created(self, values):
        digest = self.pharmacy_write("prescription.preview", {"values": values})["digest"]
        key = f"{int(time.time() * 1000)}-synthetickey{time.monotonic_ns() % 10 ** 12:012d}"
        return self.pharmacy_write("prescription.create", {"values": values, "expected_digest": digest,
                                                           "request_key": key})["record"]

    def update_saved(self, record, values):
        request = {"id": record["prescription_id"], "expected_version": record["version"]}
        digest = self.pharmacy_write("prescription.preview", {"values": values, **request})["digest"]
        return self.pharmacy_write("prescription.update", {"values": values, "expected_digest": digest,
                                                           **request})["record"]

    def refused_update(self, record, values, field="instructions.1.reconfirm"):
        request = {"id": record["prescription_id"], "expected_version": record["version"]}
        with self.assertRaises(InvalidFields) as preview:
            self.pharmacy_write("prescription.preview", {"values": values, **request})
        self.assertEqual(preview.exception.fields, [field])
        with self.assertRaises(InvalidFields) as write:
            self.pharmacy_write("prescription.update", {"values": values, "expected_digest": "0" * 64, **request})
        self.assertEqual(write.exception.fields, [field])
        self.assertEqual(prescriptions.prescription(self.db, record["prescription_id"]), record)

    def dispensing_step(self, order, action="done", **body):
        return self.pharmacy_write("dispensing.step", {"id": order["order_id"], "expected_version": order["version"],
                                                       "step": order["step"], "action": action, **body})["record"]

    def disabled_pca(self, *, applied_at, rate, evidence_version, evidence_date, route="continuous_sc",
                     device_kind="合成ポンプ1", scope="line", number=1):
        item = deepcopy(self.pca)
        item.pop("ends_on", None)
        item["targets"] = [{"scope": scope, "number": number}]
        value = item["value"]
        value.update(route=route, device_kind=device_kind, applied_at=applied_at, pca_status="disabled")
        value["basal_rate"] = {**value["basal_rate"], "amount": str(rate)}
        for key in ("bolus", "lockout_minutes", "hourly_limit"):
            value.pop(key, None)
        value["confirmation"] = {"status": "confirmed", "evidence_version": evidence_version,
                                 "evidence_date": evidence_date, "confirmed_by": self.actor}
        return item

    def refused(self, *items, field="reconfirm"):
        with self.assertRaises(InvalidFields) as error:
            self.preview(*items)
        self.assertEqual(error.exception.fields, [f"instructions.1.{field}"])
        with self.assertRaises(InvalidFields) as write:
            prescriptions.update(self.db, self.rid, {"instructions": list(items)}, actor=self.actor,
                                 expected_version=self.record["version"], expected_digest="0" * 64)
        self.assertEqual(write.exception.fields, error.exception.fields)
        self.assertEqual(prescriptions.prescription(self.db, self.rid)["version"], self.record["version"])

    def assert_packaging_blocked(self, item, reason):
        ctx = SimpleNamespace(actor=self.actor)
        order = dispensing.write(self.db, {"prescription": self.rid, "expected_version": self.record["version"]},
                                 "dispensing.create", ctx)["record"]
        expected = {"kind": item["kind"], "reason": reason, "targets": item["targets"]}
        self.assertEqual(order["blocked_reasons"], [expected])
        blocker, = order["instruction_summary"]["blocking_reasons"]
        self.assertEqual({key: blocker[key] for key in expected}, expected)
        sections = order["required_detail_sections"]["open_sections"]
        self.assertEqual([s["section"] for s in sections if s["needs_confirmation"]], [item["kind"]])
        body = {"id": order["order_id"], "expected_version": order["version"], "step": "input", "action": "done"}
        packaging = dispensing.write(self.db, body, "dispensing.step", ctx)["record"]
        self.assertEqual(packaging["step"], "packaging")
        for action in ("start", "done", "not_applicable"):
            with self.assertRaisesRegex(Conflict, "unconfirmed_instruction"):
                dispensing.write(self.db, {**body, "expected_version": packaging["version"], "step": "packaging",
                                           "action": action, "reason": "合成理由"}, "dispensing.step", ctx)
        current, = dispensing.for_prescription(self.db, self.record)
        self.assertEqual(current["version"], packaging["version"])
        self.assertFalse(current["ready"])

    def test_per_kg_infusion_without_weight_is_transcribed_but_not_dispensed(self):
        rate = self.infusion["value"]["rate"]
        rate["per_kg"] = True
        self.update(self.infusion)
        self.assertEqual(self.record["instructions"], [self.infusion])
        self.assert_packaging_blocked(self.infusion, "status_unknown")
        rate["weight_kg"] = "50"
        self.update(self.infusion)
        self.assertEqual(dispensing._instruction_blockers(self.record), [])

    def test_weight_and_single_bolus_are_checked_even_on_sealed_pca(self):
        for field in ("basal_rate", "hourly_limit"):
            with self.subTest(field=field):
                old = deepcopy(self.pca)
                value = old["value"]
                if field == "basal_rate":
                    value[field]["per_kg"] = True
                else:
                    value[field] = {"window_hours": 2, "max_amount": {"amount": "1/4", "unit": "mL",
                                                                      "basis": "product", "meaning": "total"}}
                self.refused(old, field=field)
                self.assertFalse(instructions.is_narcotic_pca_confirmed(old))
                self.assertEqual(dispensing._instruction_blockers({**self.record, "instructions": [old]})[0]["reason"],
                                 "narcotic_pca_unconfirmed")
                proof = value["confirmation"]
                value["confirmation"] = {"status": "unconfirmed"}
                self.assertEqual(self.preview(old)["instructions"], [old])
                if field == "basal_rate":
                    value[field]["weight_kg"] = "50"
                else:
                    value[field]["max_amount"]["amount"] = "1/2"
                value["confirmation"] = {**proof, "evidence_version": "合成原本2"}
                self.assertEqual(self.preview(old)["instructions"], [old])

    def test_pharmacy_handoff_needs_prescriber_order_even_with_patient_request(self):
        form = {"recipient": "pharmacy_to_nurse", "container": "prefilled_syringe", "patient_request_confirmed": True}
        value = self.pca["value"]
        value["delivery_form"] = form
        self.refused(self.pca, field="delivery_form")
        form["prescriber_order_confirmed"] = False
        self.refused(self.pca, field="delivery_form")
        proof = value["confirmation"]
        value["confirmation"] = {"status": "unconfirmed"}
        self.update(self.pca)
        self.assert_packaging_blocked(self.pca, "narcotic_pca_unconfirmed")
        value["confirmation"] = proof
        form["prescriber_order_confirmed"] = True
        del form["patient_request_confirmed"]
        form["recipient"] = "nurse_proxy"
        self.refused(self.pca, field="delivery_form")
        form["recipient"] = "pharmacy_to_nurse"
        self.update(self.pca)
        self.assertEqual(dispensing._instruction_blockers(self.record), [])

    def test_changed_window_or_device_requires_a_new_check(self):
        value = self.pca["value"]
        value["hourly_limit"] = {"window_hours": 1, "max_boluses": 4}
        value["confirmation"]["evidence_version"] = "合成原本2"
        self.update(self.pca, self.infusion)
        for field, replacement in (("hourly_limit", {"window_hours": 2, "max_boluses": 4}),
                                   ("device_kind", "合成交換ポンプ")):
            with self.subTest(field=field):
                changed = deepcopy(self.pca)
                changed["value"][field] = replacement
                self.refused(changed, self.infusion)
                result = diff.compare_instructions([self.pca], [changed])
                self.assertEqual(result["items"][0]["changed_axes"], [field])

    def test_pump_replacement_and_reported_use_never_advance_work_or_record_administration(self):
        lines = [line("合成甲注", 1, form="5", unit="袋", route="continuous_sc", total_quantity=1, total_unit="袋"),
                 line("合成頓用薬", 2, form="2", times=2)]
        rescue = _instruction("schedule", 2, pattern="prn_conditional", condition="合成条件の時")
        values = {"patient_id": self.record["patient_id"], "issued_on": "2026-12-21", "institution": "合成病院",
                  "lines": lines, "instructions": [self.pca, self.infusion, rescue], "prep_groups": [], "mixes": []}
        request = {"values": values, "expected_digest": prescriptions.draft(self.db, values)["digest"],
                   "request_key": f"{int(time.time() * 1000)}-synthetickey0001"}
        saved, retry = [pharmacy_api.write(self.db, "prescription.create", request, actor=self.actor,
                                           registry=REGISTRY)["record"] for _ in range(2)]
        self.assertEqual(retry, saved)
        self.record, self.rid = saved, saved["prescription_id"]
        for change, note in (("rate_change", "合成残液の記載"), ("pump_change", "合成残液と実使用の報告あり")):
            self.infusion["value"].update(change_kind=change, note=note)
            if change == "rate_change":
                self.infusion["value"]["rate"]["amount"] = self.pca["value"]["basal_rate"]["amount"] = "0.6"
            else:
                self.pca["value"]["device_kind"] = "合成交換ポンプ"
            self.refused(self.pca, self.infusion, rescue)
            self.pca["value"]["confirmation"]["evidence_version"] = "合成原本" + change
            self.update(self.pca, self.infusion, rescue)
            summary = diff.summarize_prior_instructions(saved, self.record)
            self.assertFalse(summary["visit_sheet"]["auto_generated_administration"])
            self.assertEqual(self.record["instructions"][2], rescue)
        event, = self.db.execute("SELECT step,action FROM pharmacy_dispensing_events")
        self.assertEqual(tuple(event), ("input", "done"))
        for table in ("pharmacy_residual_items", "pharmacy_residual_uses", "pharmacy_supply_observations",
                      "pharmacy_visit_records", "pharmacy_reports"):
            self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table}").fetchone(), table)

    def test_incomplete_continuous_settings_cannot_authorize_dispensing(self):
        for status in ("enabled", "disabled"):
            for field in ("device_kind", "applied_at", "basal_rate", "concentration"):
                with self.subTest(status=status, missing=field):
                    old = deepcopy(self.pca)
                    value = old["value"]
                    if status == "disabled":
                        value.update(pca_status=status)
                        del value["bolus"], value["lockout_minutes"]
                    del value[field]
                    with self.assertRaises(InvalidFields) as error:
                        self.preview(old, self.infusion)
                    self.assertEqual(error.exception.fields, [f"instructions.1.{field}"])
                    # A sealed legacy record is still readable. A separate infusion is not a default.
                    self.assertFalse(instructions.is_narcotic_pca_confirmed(old))
                    self.assertEqual(dispensing._instruction_blockers({**self.record, "instructions": [old, self.infusion]}),
                                     [{"kind": "narcotic_pca", "reason": "narcotic_pca_unconfirmed",
                                       "targets": old["targets"]}])
                    self.assertEqual(value["confirmation"]["status"], "confirmed")
                    value["confirmation"] = {"status": "unconfirmed"}
                    self.assertEqual(self.preview(old)["instructions"], [old])

    def test_same_drug_new_concentration_or_removed_infusion_needs_new_evidence(self):
        self.refused(self.pca)
        self.infusion["value"]["concentration"] = _concentration("5")
        self.refused(self.pca, self.infusion)
        self.pca["value"]["confirmation"]["evidence_version"] = "合成原本2"
        self.update(self.pca, self.infusion)

    def test_new_injection_mix_requires_review(self):
        mixture = _instruction("injection_mix", 1, prep_mode="single_fill", bags=1,
                               components=[{"line_no": 1, "role": "active",
                                            "withdraw_volume": {"amount": "10", "unit": "mL",
                                                                "basis": "product", "meaning": "preparation"}}])
        self.refused(self.pca, self.infusion, mixture)

    def test_same_source_can_be_checked_after_saving_unconfirmed_instruction(self):
        self.pca["value"]["lockout_minutes"] = 20
        self.refused(self.pca, self.infusion)
        pending = deepcopy(self.pca)
        pending["value"]["confirmation"] = {"status": "unconfirmed"}
        self.update(pending, self.infusion)
        self.update(self.pca, self.infusion)
        self.assertEqual(self.record["instructions"][0]["value"]["confirmation"]["confirmed_by"], self.actor)

    def test_other_drug_and_later_course_do_not_invalidate_earlier_confirmation(self):
        other = deepcopy(self.infusion)
        other["targets"][0]["number"] = 2
        later = deepcopy(self.infusion)
        later["starts_on"] = "2026-12-25"
        later["value"]["concentration"] = _concentration("5")
        self.update(other, self.infusion, later, self.pca)
        self.assertEqual(self.record["instructions"][-1]["value"]["confirmation"]["status"], "confirmed")

    def test_k02_changed_diluent_restarts_started_mixture_work(self):
        scenario = catalog.replay("K02")
        detail = scenario["events"][0]["detail"]
        issued_on = scenario["entry"]["issued_on"]
        lines = [
            line("合成主薬", 1, form="5", amount="1", unit="袋", route="continuous_iv",
                 total_quantity=1, total_unit="袋", mix_no=1),
            line("合成希釈液", 1, form="5", amount="1", unit="袋", route="continuous_iv",
                 total_quantity=1, total_unit="袋", mix_no=1),
            line("合成内服Z", 2, form="1", amount="1", unit="錠", days=7),
        ]
        mixture = _instruction("injection_mix", 1, prep_mode="dilute_add", bags=1, container="bag",
                               components=[{"line_no": 1, "role": "active", "withdraw_volume": _volume(10)}],
                               diluent={"name": detail["from"], "line_no": 2, "volume": _volume(40), "mode": "added"},
                               total_volume=_volume(50))
        mixture["targets"][0]["scope"] = "mix"
        pca = self.disabled_pca(applied_at=scenario["events"][0]["effective"], rate=1,
                                evidence_version="K02初回確認", evidence_date=issued_on, route="continuous_iv", scope="mix")
        values = {"patient_id": self.record["patient_id"], "issued_on": issued_on,
                  "institution": scenario["entry"]["institution"], "department": scenario["entry"]["department"],
                  "lines": lines, "prep_groups": [], "mixes": [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}],
                  "instructions": [pca, mixture]}
        created = self.save_created(values)
        order, = dispensing.for_prescription(self.db, created)
        self.assertEqual((order["step"], order["blocked_reasons"]), ("packaging", []))
        started = self.dispensing_step(order, "start")
        self.assertTrue(started["started"])

        corrected = deepcopy(mixture)
        corrected["value"]["diluent"]["name"] = detail["to"]
        self.refused_update(created, {"instructions": [pca, corrected]})
        checked = deepcopy(pca)
        checked["value"]["confirmation"]["evidence_version"] = "K02再確認"
        updated = self.update_saved(created, {"instructions": [checked, corrected]})
        self.assertEqual(updated["instructions"][1]["value"]["diluent"]["name"], detail["to"])
        self.assertEqual(updated["instructions"][1]["value"]["components"], mixture["value"]["components"])
        self.assertEqual(updated["instructions"][1]["value"]["diluent"]["volume"], _volume(40))
        self.assertEqual(updated["instructions"][0]["value"]["applied_at"], scenario["events"][0]["effective"])
        self.assertEqual(updated["lines"][2], created["lines"][2])

        stale, = dispensing.for_prescription(self.db, updated)
        self.assertTrue(stale["changed"] and stale["stale"])
        with self.assertRaisesRegex(Conflict, 'version_conflict'):
            self.dispensing_step(stale)
        restarted = self.dispensing_step(stale, "restart", expected_digest=stale["current_digest"])
        input_done = self.dispensing_step(restarted)
        restarted_work = self.dispensing_step(input_done, "start")
        finished = self.dispensing_step(restarted_work)
        self.assertEqual([(event["step"], event["action"]) for event in finished["events"]],
                         [("input", "done"), ("packaging", "start"), ("input", "restart"),
                          ("input", "done"), ("packaging", "start"), ("packaging", "done")])
        self.assertEqual(finished["blocked_reasons"], [])

    def test_k03_disabled_pca_rate_change_keeps_effective_times_and_rereads_editions(self):
        scenario = catalog.replay("K03")
        first, second = scenario["events"]
        issued_on = scenario["entry"]["issued_on"]
        rows = [line("合成麻薬持続注", 1, form="5", amount="1", unit="袋", route=scenario["entry"]["route"],
                     total_quantity=1, total_unit="袋"),
                line("合成内服Z", 2, form="1", amount="1", unit="錠", days=7)]
        initial = self.disabled_pca(applied_at=first["effective"], rate=first["detail"]["value"],
                                    evidence_version="K03初回確認", evidence_date=issued_on)
        values = {"patient_id": self.record["patient_id"], "issued_on": issued_on,
                  "institution": scenario["entry"]["institution"], "department": scenario["entry"]["department"],
                  "lines": rows, "prep_groups": [], "mixes": [], "instructions": [initial]}
        def recorded(stamp):
            return datetime.fromisoformat(stamp + "+09:00").timestamp()

        with patch("time.time", return_value=recorded(first["recorded"])):
            created = self.save_created(values)
        changed = self.disabled_pca(applied_at=second["effective"], rate=second["detail"]["value"],
                                    evidence_version="K03初回確認", evidence_date=issued_on)
        with patch("time.time", return_value=recorded(second["recorded"])):
            self.refused_update(created, {"instructions": [initial, changed]}, field="instructions.2.reconfirm")
            changed["value"]["confirmation"]["evidence_version"] = "K03流量変更確認"
            updated = self.update_saved(created, {"instructions": [initial, changed]})

        self.assertEqual([(item["value"]["applied_at"], item["value"]["basal_rate"]["amount"])
                          for item in updated["instructions"]],
                         [(first["effective"], str(first["detail"]["value"])),
                          (second["effective"], str(second["detail"]["value"]))])
        self.assertTrue(all(item["value"]["pca_status"] == "disabled" and "bolus" not in item["value"]
                            for item in updated["instructions"]))
        self.assertEqual(updated["lines"][1], created["lines"][1])
        self.assertTrue(all(item["targets"] == [{"scope": "line", "number": 1}] for item in updated["instructions"]))

        def edition(version):
            row = {"prescription_id": updated["prescription_id"], "patient_id": updated["patient_id"],
                   "version": version, "instruction_version": version}
            instruction_store.attach(self.db, "prescription", [row])
            return row["instructions"]

        self.assertEqual(edition(1), [initial])
        self.assertEqual(edition(2), updated["instructions"])
        versions = list(self.db.execute("SELECT version,instruction_count,created_at FROM pharmacy_instruction_versions "
                                        "WHERE owner_kind='prescription' AND owner_id=? ORDER BY version",
                                        (updated["prescription_id"],)))
        self.assertEqual([(row["version"], row["instruction_count"]) for row in versions], [(1, 1), (2, 2)])
        self.assertEqual([row["created_at"] for row in versions], [recorded(event["recorded"]) for event in (first, second)])

        # 15時に記録済みだったのは旧版。16時の訂正で分かった流量は14時30分から適用する。
        at = scenario["entry"]["at"]
        self.assertLess(second["effective"], at)
        self.assertLess(at, second["recorded"])
        known = impact.course_at(self.db, updated, recorded(at))
        self.assertEqual(known["version"], 1)
        self.assertEqual(edition(known["version"])[0]["value"]["basal_rate"]["amount"], "1")
        active = max((item["value"] for item in edition(2) if item["value"]["applied_at"] <= at),
                     key=lambda value: value["applied_at"])
        self.assertEqual({"rate": int(active["basal_rate"]["amount"]), "since": active["applied_at"]},
                         scenario["expected"]["facts"])

    def test_k06_device_and_route_change_requires_new_evidence(self):
        scenario = catalog.replay("K06")
        detail = scenario["events"][0]["detail"]
        issued_on = scenario["entry"]["issued_on"]
        rows = [line("合成麻薬持続注", 1, form="5", amount="1", unit="袋", route=detail["route_from"],
                     total_quantity=1, total_unit="袋"),
                line("合成内服Z", 2, form="1", amount="1", unit="錠", days=7)]
        pca = self.disabled_pca(applied_at=scenario["events"][0]["effective"], rate=1,
                                evidence_version="K06初回確認", evidence_date=issued_on,
                                route=detail["route_from"], device_kind=detail["from"])
        values = {"patient_id": self.record["patient_id"], "issued_on": issued_on,
                  "institution": scenario["entry"]["institution"], "department": scenario["entry"]["department"],
                  "lines": rows, "prep_groups": [], "mixes": [], "instructions": [pca]}
        created = self.save_created(values)

        changed_lines = deepcopy(rows)
        changed_lines[0]["route"] = detail["route_to"]
        changed = deepcopy(pca)
        changed["value"].update(route=detail["route_to"], device_kind=detail["to"])
        correction = {"lines": changed_lines, "prep_groups": [], "mixes": [], "instructions": [changed]}
        self.refused_update(created, correction)

        checked = deepcopy(changed)
        checked["value"]["confirmation"]["evidence_version"] = "K06再確認"
        updated = self.update_saved(created, {**correction, "instructions": [checked]})
        value = updated["instructions"][0]["value"]
        self.assertEqual((value["route"], value["device_kind"], value["confirmation"]["evidence_version"]),
                         (detail["route_to"], detail["to"], "K06再確認"))
        self.assertEqual(updated["lines"][0]["route"], detail["route_to"])
        self.assertEqual(updated["lines"][1], created["lines"][1])
