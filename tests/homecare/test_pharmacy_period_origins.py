"""#1863 開始日の由来を、確認と登録の同じ取引で照合する。すべて架空の患者と一時DB。"""
import json
import time
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_api
import homecare_testkit as kit
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
import test_pharmacy_carryover_registration as carried
from test_pharmacy_medication_changes import _drug

START, END = carried.START, carried.END


def _helpers(*names):
    """引継ぎのテストと同じ準備を使う。TestCase 自体は名前に残さず、二重に実行しない。"""
    return [getattr(carried.CarryoverRegistration, name) for name in names]


class PeriodOrigins(TestCase):
    setUp, confirm, adopted, source_id = _helpers("setUp", "confirm", "adopted", "source_id")
    values, create, counts, refused = _helpers("values", "create", "counts", "refused")

    def declared(self, *origins, generation=1, auto_used=False, **extra):
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        return {"period_origins": [{"origin": origin} for origin in origins],
                "period_context": {"generation": generation, "auto_used": auto_used},
                "expected_patient_version": version, **extra}

    def preview(self, values=None, **params):
        return self.w.write("prescription.preview", {"values": values or self.values(), **params})

    def request(self, values=None, **params):
        """画面と同じく、確認の期間の確認値を登録へ持ち越す。"""
        values = values or self.values()
        confirm = params.pop("confirm_periods", None)
        shown = self.preview(values, **params)["period_review"]
        body = self.w.request(values, **params, expected_period_digest=shown["digest"])
        if confirm is not None:
            body["confirm_periods"] = confirm
        return body

    def audited(self, record):
        raw = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                              "AND entity_id=?", (record["prescription_id"],)).fetchone()[0]
        return json.loads(raw).get("period_origins")

    def test_manual_rows_start_checked_and_the_audit_keeps_them(self):
        shown = self.preview(**self.declared("manual", "manual"))["period_review"]
        self.assertEqual((shown["can_register"], shown["can_confirm"], shown["initial_checked"],
                          shown["previous_rps"], shown["individual_rps"]), (True, True, True, 0, 1))
        record = self.create(self.request(**self.declared("manual", "manual"), confirm_periods=True))
        self.assertIsNotNone(record["period_confirmed_at"])
        saved = self.audited(record)
        self.assertEqual([(row["origin"], row["previous_end"]) for row in saved], [("manual", "2026-12-07")] * 2)
        self.assertEqual(saved[0]["basis"]["previous_prescription_id"], self.old["prescription_id"])
        self.assertNotIn("period_origins", record)
        self.assertNotIn("period_origins", prescriptions.prescription(self.db, record["prescription_id"]))
        self.assertNotIn("period_origins", prescriptions.FIELDS + prescriptions.LINE_FIELDS)

    def test_prn_minutes_use_the_same_capability_for_review_and_registration(self):
        prn = line("合成頓服", form="2", times=5)
        item = dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                    targets=[dict(scope="line", number=1)],
                    value=dict(pattern="prn_conditional", condition="合成条件", min_interval_minutes=90))
        values = self.w.values(START, [prn], instructions=[item], prn_interval_minutes=True)
        params = self.declared("manual")
        with self.assertRaisesRegex(ValueError, "stale_client"):
            self.preview(values, **params)
        with patch.object(instructions, "PRN_INTERVAL_MINUTES_ENABLED", True):
            for wrong in (False, 1, "true"):
                with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "stale_client"):
                    self.preview(dict(values, prn_interval_minutes=wrong), **params)
            with self.assertRaises(InvalidFields):
                self.preview({k: v for k, v in values.items() if k != "prn_interval_minutes"}, **params)
            for items in ([], [item]):
                review = self.preview(dict(values, instructions=items), **params)["period_review"]
                self.assertTrue(review["can_register"])
                self.assertFalse(review["can_confirm"])
            body = self.request(values, **params)
            saved = self.w.write("prescription.create", body)["record"]
            self.assertNotIn("prn_interval_minutes", saved)
            self.assertEqual(saved["instructions"][0]["value"]["min_interval_minutes"], 90)
            self.assertNotIn("min_interval_hours", saved["instructions"][0]["value"])

    def test_one_automatic_row_leaves_the_box_unchecked(self):
        params = self.declared("auto", "manual", carryover=self.adopted(lines=(1,)))
        shown = self.preview(**params)["period_review"]
        self.assertEqual((shown["can_confirm"], shown["initial_checked"]), (True, False))
        record = self.create(self.request(**params))
        self.assertIsNone(record["period_confirmed_at"])
        self.assertEqual([row["origin"] for row in self.audited(record)], ["auto", "manual"])

    def test_missing_or_unknown_origins_are_not_read_as_manual(self):
        for origins in ((), ("manual",), ("manual", "typed")):
            with self.subTest(origins=origins):
                shown = self.preview(**self.declared(*origins))["period_review"]
                self.assertFalse(shown["initial_checked"])
                self.assertEqual(shown["periods"][1]["origin"], "unknown_draft")

    def test_claims_the_server_cannot_prove_are_refused(self):
        cases = {
            "auto_without_carryover": self.declared("auto", "manual"),
            "auto_outside_carryover": self.declared("auto", "auto", carryover=self.adopted(lines=(1,))),
            "manual_on_a_carried_row": self.declared("manual", "manual", carryover=self.adopted(lines=(1,))),
            "too_many": self.declared("manual", "manual", "manual"),
            "carryover_alone": {"carryover": self.adopted()},
            "context_alone": {"period_context": {"generation": 1}},
        }
        for name, params in cases.items():
            with self.subTest(name=name), self.assertRaises(InvalidFields) as caught:
                self.preview(**params)
            self.assertEqual(caught.exception.fields, ["period_origins"])

    def test_a_hand_entered_date_on_a_target_row_may_be_declared_manual(self):
        params = self.declared("manual", "manual", carryover=self.adopted(manual=("started_on", "ended_on")))
        self.assertFalse(self.preview(**params)["period_review"]["initial_checked"])
        self.create(self.request(**params))

    def test_an_old_generation_refuses_the_whole_registration(self):
        body = self.request(**self.declared("manual", "manual"), confirm_periods=True)
        newer = {**body, "period_context": {"generation": 2, "auto_used": False}}
        self.assertEqual(self.refused(InvalidFields, newer).fields, ["expected_period_digest"])
        # 期間の確認値を落としても、画面の確認値が同じ内容を束ねている。
        newer.pop("expected_period_digest")
        self.assertEqual(self.refused(InvalidFields, newer).fields, ["expected_digest"])
        newer.pop("confirm_periods")
        self.refused(InvalidFields, newer)
        self.create(body)

    def test_a_review_that_cannot_register_refuses_the_registration(self):
        params = self.declared("manual", "manual")
        del params["period_context"]
        self.assertFalse(self.preview(**params)["period_review"]["can_register"])
        self.assertEqual(self.refused(InvalidFields, self.w.request(self.values(), **params)).fields,
                         ["period_review"])

    def test_a_clerk_cannot_confirm(self):
        clerk = kit.staff(self.db, self.w.actor, name="合成 事務")["staff_id"]
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        params = {"values": self.values(), **self.declared("manual", "manual"), "expected_patient_version": version}
        shown = self.w.write("prescription.preview", params, actor=clerk)
        self.assertEqual((shown["period_review"]["can_register"], shown["period_review"]["can_confirm"]),
                         (True, False))
        body = {**params, "expected_digest": shown["digest"], "confirm_periods": True,
                "request_key": f"{int(time.time() * 1000)}-synthetic-clerk-0001"}
        before = self.counts()
        with self.assertRaises(ValueError) as caught:
            self.w.write("prescription.create", body, actor=clerk)
        self.assertEqual((str(caught.exception), self.counts()), ("pharmacist_required", before))
        del body["confirm_periods"]
        self.assertIsNone(self.w.write("prescription.create", body, actor=clerk)["record"]["period_confirmed_at"])

    def test_the_preview_may_omit_the_signed_in_actor(self):
        context = {"staff_id": self.w.actor, "resident": True, "auth_method": "session"}
        body = {"values": self.values(), **self.declared("manual", "manual")}
        shown = homecare_api.write(self.db, "pharmacy/prescription.preview", body, registry=kit.REGISTRY,
                                   allowed=None, actor_context=context)
        self.assertEqual(shown["period_review"], self.preview(**self.declared("manual", "manual"))["period_review"])
        self.assertTrue(shown["period_review"]["can_confirm"])

    def test_previous_do_is_compared_with_its_source(self):
        values = self.values(copied_from=self.old["prescription_id"])
        extra = {"expected_source_version": self.old["version"],
                 "expected_previous_key": f"source:{self.source_id()}"}
        record = self.create(self.request(values, **self.declared("manual", "manual"), **extra))
        self.assertEqual(record["entry_method"], "copy")

    def test_edits_do_not_take_origins(self):
        record = self.create(self.request(**self.declared("manual", "manual")))
        with self.assertRaises(InvalidFields) as caught:
            values = {name: value for name, value in self.values().items() if name != "patient_id"}
            self.preview(values, id=record["prescription_id"], expected_version=record["version"],
                         **self.declared("manual", "manual"))
        self.assertEqual(caught.exception.fields, ["period_origins"])

    def test_reference_rows_cannot_be_claimed_as_automatic(self):
        self.old = self.w.create("2026-12-02", [_drug(key, days=7, started_on="2026-12-02", ended_on="2026-12-08")
                                               for key in "AB"])
        with self.assertRaises(InvalidFields):
            self.preview(self.values(START, END), **self.declared("auto", "auto"))

    def test_temporary_and_first_prescriptions_are_reviewed(self):
        newcomer = kit.patient(self.db, self.w.actor)["patient_id"]
        first = {**self.values(), "patient_id": newcomer}
        cases = {"temporary": self.values(prescription_kind="temporary"), "first": first}
        for name, values in cases.items():
            with self.subTest(name=name):
                version = self.db.execute("SELECT version FROM patients WHERE patient_id=?",
                                          (values["patient_id"],)).fetchone()[0]
                params = {**self.declared("manual", "manual"), "expected_patient_version": version}
                record = self.create(self.request(values, **params))
                self.assertEqual([row["previous_end"] for row in self.audited(record)], [None, None])

    def test_a_normal_launch_registers_without_confirming(self):
        context = {"staff_id": None, "resident": False, "auth_method": "none"}

        def write(op, body):
            return homecare_api.write(self.db, "pharmacy/" + op, {"actor": self.w.actor, **body},
                                      registry=kit.REGISTRY, allowed=None, actor_context=context)

        params = {"values": self.values(), **self.declared("manual", "manual")}
        shown = write("prescription.preview", params)
        self.assertEqual((shown["period_review"]["can_register"], shown["period_review"]["can_confirm"]),
                         (True, False))
        record = write("prescription.create", {**params, "expected_digest": shown["digest"],
                                               "request_key": f"{int(time.time() * 1000)}-synthetic-normal-0001"})
        self.assertIsNone(record["record"]["period_confirmed_at"])
