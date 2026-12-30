"""JP Core変換結果の構造検査を、完全合成の内服・外用・注射例で確かめる。"""
import math
import unittest

import pharmacy_jp_core_validation as validation

RP_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/IdSystem/Medication-RPGroupNumber"
ORDER_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/IdSystem/MedicationAdministrationIndex"
MERIT9_UNIT = "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationUnitMERIT9Code"
UCUM = "http://unitsofmeasure.org"
USAGE_SYSTEM = "http://jami.jp/CodeSystem/MedicationUsage"
YJ_SYSTEM = "http://capstandard.jp/iyaku.info/CodeSystem/YJ-code"
DRUG_NO_EXTENSION = "http://jpfhir.jp/fhir/core/Extension/StructureDefinition/JP_Medication_Ingredient_DrugNo"
STRENGTH_TYPE_EXTENSION = (
    "http://jpfhir.jp/fhir/core/Extension/StructureDefinition/JP_Medication_IngredientStrength_StrengthType"
)
STRENGTH_TYPE_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationIngredientStrengthType"


def medication_concept():
    return {"coding": [{"system": YJ_SYSTEM, "code": "SYNTH-YJ-ORAL-0001", "display": "合成薬アイ錠"}]}


def quantity(value=7, *, unit="錠", system=MERIT9_UNIT, code="TAB"):
    return {"value": value, "unit": unit, "system": system, "code": code}


def volume(value):
    return {"value": value, "unit": "mL", "system": UCUM, "code": "mL"}


def dosage_instruction(dose_quantity, repeat):
    return [{
        "text": "合成の用法指示",
        "timing": {
            "code": {"coding": [{"system": USAGE_SYSTEM, "code": "SYNTH-USAGE-0001", "display": "合成用法"}]},
            "repeat": repeat,
        },
        "doseAndRate": [{"doseQuantity": dose_quantity}],
    }]


def oral_repeat():
    return {"boundsDuration": {"value": 7, "unit": "日", "system": UCUM, "code": "d"}}


def injection_repeat():
    return {"boundsPeriod": {"start": "2026-01-05T09:30:00+09:00", "end": "2026-01-05T11:30:00+09:00"}}


def identifiers(*, order=True):
    values = [{"system": RP_SYSTEM, "value": "1"}]
    if order:
        values.append({"system": ORDER_SYSTEM, "value": "1"})
    return values


def oral_request():
    return {
        "resourceType": "MedicationRequest",
        "meta": {"profile": [validation.JP_MEDICATION_REQUEST]},
        "identifier": identifiers(),
        "status": "active",
        "intent": "order",
        "medicationCodeableConcept": medication_concept(),
        "subject": {"reference": "Patient/synthetic-patient-0001"},
        "authoredOn": "2026-01-05T09:30:00+09:00",
        "dosageInstruction": dosage_instruction(quantity(1), oral_repeat()),
        "dispenseRequest": {"quantity": quantity(21)},
    }


def oral_dispense():
    return {
        "resourceType": "MedicationDispense",
        "meta": {"profile": [validation.JP_MEDICATION_DISPENSE]},
        "identifier": identifiers(),
        "status": "completed",
        "medicationCodeableConcept": medication_concept(),
        "subject": {"reference": "Patient/synthetic-patient-0001"},
        "quantity": quantity(21),
        "whenHandedOver": "2026-01-06",
        "dosageInstruction": dosage_instruction(quantity(1), oral_repeat()),
    }


def contained_medication():
    return {
        "resourceType": "Medication",
        "id": "synthetic-contained-medication-0001",
        "meta": {"profile": [validation.JP_MEDICATION]},
        "status": "active",
        "ingredient": [{
            "extension": [{"url": DRUG_NO_EXTENSION, "valueInteger": 1}],
            "itemCodeableConcept": {
                "coding": [{"system": YJ_SYSTEM, "code": "SYNTH-YJ-INJ-0001", "display": "合成注射薬イ"}]
            },
            "strength": {
                "extension": [{
                    "url": STRENGTH_TYPE_EXTENSION,
                    "valueCodeableConcept": {
                        "coding": [{"system": STRENGTH_TYPE_SYSTEM, "code": "1", "display": "製剤量"}]
                    },
                }],
                "numerator": {"value": 1, "unit": "アンプル", "system": MERIT9_UNIT, "code": "AMP"},
                "denominator": {"value": 1, "unit": "回", "system": MERIT9_UNIT, "code": "TIME"},
            },
        }],
    }


def injection_request():
    return {
        "resourceType": "MedicationRequest",
        "meta": {"profile": [validation.JP_MEDICATION_REQUEST_INJECTION]},
        "identifier": identifiers(order=False),
        "status": "active",
        "intent": "order",
        "contained": [contained_medication()],
        "medicationReference": {"reference": "#synthetic-contained-medication-0001"},
        "subject": {"reference": "Patient/synthetic-patient-0001"},
        "authoredOn": "2026-01-05T09:30:00+09:00",
        "dosageInstruction": dosage_instruction(volume(20), injection_repeat()),
        "dispenseRequest": {"quantity": volume(20)},
    }


def injection_dispense():
    return {
        "resourceType": "MedicationDispense",
        "meta": {"profile": [validation.JP_MEDICATION_DISPENSE_INJECTION]},
        "identifier": identifiers(order=False),
        "status": "completed",
        "contained": [contained_medication()],
        "medicationReference": {"reference": "#synthetic-contained-medication-0001"},
        "subject": {"reference": "Patient/synthetic-patient-0001"},
        "quantity": volume(20),
        "whenHandedOver": "2026-01-06T10:15:00+09:00",
        "dosageInstruction": dosage_instruction(volume(20), injection_repeat()),
    }


class TestJpCoreValidation(unittest.TestCase):
    def assertHas(self, resource, *paths):
        errors = validation.validate(resource)
        for path in paths:
            self.assertIn(path, errors)
        return errors

    def test_valid_resources_for_all_four_profiles(self):
        samples = {
            "request": oral_request(),
            "dispense": oral_dispense(),
            "injection_request": injection_request(),
            "injection_dispense": injection_dispense(),
        }
        for name, sample in samples.items():
            with self.subTest(name=name):
                self.assertEqual(validation.validate(sample), [])

    def test_required_top_level_fields_are_reported_without_values(self):
        cases = [
            ("status", "status"), ("intent", "intent"), ("subject", "subject"),
            ("authoredOn", "authoredOn"), ("dosageInstruction", "dosageInstruction"),
        ]
        for field, path in cases:
            with self.subTest(field=field):
                sample = oral_request()
                sample.pop(field)
                self.assertHas(sample, path)
        sample = oral_request()
        sample.pop("dispenseRequest")
        self.assertHas(sample, "dispenseRequest.quantity")
        sample = oral_dispense()
        sample.pop("quantity")
        self.assertHas(sample, "quantity")
        sample = oral_dispense()
        sample.pop("whenHandedOver")
        self.assertHas(sample, "whenHandedOver")

    def test_profile_and_resource_type_select_one_of_the_four_profiles(self):
        for change in (
            lambda sample: sample.pop("meta"),
            lambda sample: sample["meta"].update(profile=[]),
            lambda sample: sample["meta"].update(profile=["urn:synthetic-unsupported"]),
            lambda sample: sample["meta"].update(profile=[validation.JP_MEDICATION_REQUEST, validation.JP_MEDICATION_DISPENSE]),
        ):
            sample = oral_request()
            change(sample)
            errors = self.assertHas(sample, "meta.profile")
            self.assertNotIn("status", errors)
        sample = oral_request()
        sample["resourceType"] = "MedicationDispense"
        self.assertEqual(validation.validate(sample), ["resourceType"])
        self.assertEqual(validation.validate(None), ["resource"])
        self.assertEqual(validation.validate([]), ["resource"])

    def test_status_and_intent_must_be_members_of_required_sets(self):
        for field, bad in (("status", "final"), ("status", None), ("intent", "proposal-plus"), ("intent", 1)):
            with self.subTest(field=field, bad=bad):
                sample = oral_request()
                sample[field] = bad
                self.assertHas(sample, field)
        for status in sorted(validation._REQUEST_STATUS):
            sample = oral_request()
            sample["status"] = status
            self.assertNotIn("status", validation.validate(sample))
        for status in sorted(validation._DISPENSE_STATUS):
            sample = oral_dispense()
            sample["status"] = status
            self.assertNotIn("status", validation.validate(sample))

    def test_identifier_slices_need_exact_systems_positive_values_and_no_left_zero_padding(self):
        for value in ("01", "0", "１", "1.0", "", 1, True):
            with self.subTest(value=value):
                sample = oral_request()
                sample["identifier"][0]["value"] = value
                self.assertHas(sample, "identifier:rpNumber.value")
        sample = oral_request()
        sample["identifier"][0]["system"] = "urn:synthetic-wrong-rp"
        self.assertHas(sample, "identifier:rpNumber")
        sample = oral_request()
        sample["identifier"].append({"system": RP_SYSTEM, "value": "2"})
        self.assertHas(sample, "identifier:rpNumber")
        sample = oral_request()
        sample["identifier"] = sample["identifier"][:1]
        self.assertHas(sample, "identifier:orderInRp")
        sample = injection_request()
        self.assertEqual(validation.validate(sample), [])
        sample["identifier"].append({"system": ORDER_SYSTEM, "value": "01"})
        self.assertHas(sample, "identifier:orderInRp.value")

    def test_subject_accepts_reference_or_identifier_but_not_wrong_or_empty_shapes(self):
        sample = oral_request()
        sample["subject"] = {"identifier": {"system": "urn:synthetic-patient", "value": "0001"}}
        self.assertEqual(validation.validate(sample), [])
        for bad in (None, [], {}, {"reference": ""}, {"identifier": {}}, {"reference": 1}):
            with self.subTest(bad=bad):
                sample = oral_request()
                sample["subject"] = bad
                self.assertHas(sample, "subject")

    def test_oral_medication_choice_and_required_coding_parts(self):
        sample = oral_request()
        sample["medicationReference"] = {"reference": "#unused"}
        self.assertHas(sample, "medicationReference")
        for field in ("system", "code", "display"):
            with self.subTest(field=field):
                sample = oral_request()
                sample["medicationCodeableConcept"]["coding"][0].pop(field)
                self.assertHas(sample, "medicationCodeableConcept.coding." + field)
        for bad in (None, {}, {"coding": []}, {"coding": [None]}):
            sample = oral_request()
            sample["medicationCodeableConcept"] = bad
            errors = validation.validate(sample)
            self.assertTrue(any(path.startswith("medicationCodeableConcept") for path in errors))

    def test_dosage_text_and_timing_coding_are_required(self):
        sample = oral_request()
        sample["dosageInstruction"][0]["text"] = " "
        self.assertHas(sample, "dosageInstruction.text")
        for change, path in (
            (lambda dose: dose.pop("timing"), "dosageInstruction.timing"),
            (lambda dose: dose["timing"].pop("code"), "dosageInstruction.timing.code"),
            (lambda dose: dose["timing"]["code"].update(coding=[]), "dosageInstruction.timing.code.coding"),
            (lambda dose: dose["timing"]["code"]["coding"][0].pop("system"), "dosageInstruction.timing.code.coding.system"),
            (lambda dose: dose["timing"]["code"]["coding"][0].pop("code"), "dosageInstruction.timing.code.coding.code"),
        ):
            with self.subTest(path=path):
                sample = oral_request()
                change(sample["dosageInstruction"][0])
                self.assertHas(sample, path)

    def test_authored_on_needs_real_seconds_and_timezone(self):
        valid = ("2026-01-05T09:30:00Z", "2026-01-05T09:30:00.123+09:00")
        for value in valid:
            sample = oral_request()
            sample["authoredOn"] = value
            self.assertNotIn("authoredOn", validation.validate(sample))
        invalid = (
            "2026-01-05", "2026-01-05T09:30+09:00", "2026-01-05T09:30:00",
            "2026-02-30T09:30:00+09:00", "2026-01-05 09:30:00+09:00", None, 1,
        )
        for value in invalid:
            with self.subTest(value=value):
                sample = oral_request()
                sample["authoredOn"] = value
                self.assertHas(sample, "authoredOn")

    def test_when_handed_over_accepts_real_date_or_complete_datetime_only(self):
        for value in ("2026-01-06", "2026-01-06T10:15:00Z", "2026-01-06T10:15:00.1+09:00"):
            sample = oral_dispense()
            sample["whenHandedOver"] = value
            self.assertNotIn("whenHandedOver", validation.validate(sample))
        for value in ("2026", "2026-01", "2026-02-30", "2026-01-06T10:15:00", "2026-01-06T10:15+09:00", None):
            with self.subTest(value=value):
                sample = oral_dispense()
                sample["whenHandedOver"] = value
                self.assertHas(sample, "whenHandedOver")

    def test_quantities_are_positive_finite_coded_and_have_no_comparator(self):
        for value in (0, -1, float("nan"), math.inf, -math.inf, "1", True, None):
            with self.subTest(value=value):
                sample = oral_request()
                sample["dispenseRequest"]["quantity"]["value"] = value
                self.assertHas(sample, "dispenseRequest.quantity.value")
        for field in ("code", "system", "unit"):
            with self.subTest(field=field):
                sample = oral_dispense()
                sample["quantity"].pop(field)
                self.assertHas(sample, "quantity." + field)
        sample = oral_dispense()
        sample["quantity"]["comparator"] = "<"
        self.assertHas(sample, "quantity.comparator")
        sample = oral_request()
        sample["dispenseRequest"]["quantity"] = "21"
        self.assertHas(sample, "dispenseRequest.quantity")
        sample = oral_request()
        sample["dosageInstruction"][0]["doseAndRate"][0]["doseQuantity"]["value"] = 0
        self.assertHas(sample, "dosageInstruction.doseAndRate.doseQuantity.value")
        sample = oral_request()
        sample["dosageInstruction"][0]["doseAndRate"][0]["rateRatio"] = {
            "numerator": quantity(3),
            "denominator": {"value": 1, "unit": "日", "system": UCUM, "code": "d"},
        }
        sample["dosageInstruction"][0]["doseAndRate"][0]["rateRatio"]["denominator"]["comparator"] = ">="
        self.assertHas(sample, "dosageInstruction.doseAndRate.rateRatio.denominator.comparator")
        sample = oral_request()
        sample["dispenseRequest"]["initialFill"] = {"duration": {"value": 0, "unit": "日", "system": UCUM, "code": "d"}}
        self.assertHas(sample, "dispenseRequest.initialFill.duration.value")
        sample = oral_request()
        sample["dispenseRequest"]["dispenseInterval"] = {"value": 1, "unit": "日", "system": UCUM, "code": "d", "comparator": "<"}
        self.assertHas(sample, "dispenseRequest.dispenseInterval.comparator")
        sample = oral_request()
        sample["dosageInstruction"][0]["timing"]["repeat"]["duration"] = 7
        self.assertEqual(validation.validate(sample), [])
        sample = oral_request()
        sample["dosageInstruction"][0]["extension"] = [{
            "url": "urn:synthetic-quantity-extension",
            "valueQuantity": {"value": 0, "unit": "錠", "system": MERIT9_UNIT, "code": "TAB"},
        }]
        errors = self.assertHas(sample, "dosageInstruction.extension.valueQuantity.value")
        self.assertNotIn("urn:synthetic-quantity-extension", "\n".join(errors))

    def test_injection_reference_resolves_to_contained_jp_medication(self):
        sample = injection_request()
        sample["identifier"].append({"system": ORDER_SYSTEM, "value": "1"})
        self.assertEqual(validation.validate(sample), [])
        for change, path in (
            (lambda sample: sample.pop("medicationReference"), "medicationReference.reference"),
            (lambda sample: sample.update(medicationReference={"reference": "Medication/external"}), "medicationReference.reference"),
            (lambda sample: sample.update(medicationReference={"reference": "#absent"}), "medicationReference.reference"),
            (lambda sample: sample.pop("contained"), "contained"),
            (lambda sample: sample.update(medicationCodeableConcept=medication_concept()), "medicationCodeableConcept"),
        ):
            with self.subTest(path=path):
                broken = injection_request()
                change(broken)
                self.assertHas(broken, path)

    def test_contained_medication_requires_profile_status_ingredient_and_strength(self):
        def break_part(change):
            sample = injection_request()
            change(sample["contained"][0])
            return sample

        for change, path in (
            (lambda med: med.update(resourceType="Patient"), "contained.resourceType"),
            (lambda med: med["meta"].update(profile=[]), "contained.meta.profile"),
            (lambda med: med.update(status="active-ish"), "contained.status"),
            (lambda med: med.update(ingredient=[]), "contained.ingredient"),
            (lambda med: med["ingredient"][0].pop("itemCodeableConcept"), "contained.ingredient.itemCodeableConcept"),
            (lambda med: med["ingredient"][0].pop("strength"), "contained.ingredient.strength"),
            (lambda med: med["ingredient"][0]["strength"].pop("numerator"), "contained.ingredient.strength.numerator"),
            (lambda med: med["ingredient"][0]["strength"].pop("denominator"), "contained.ingredient.strength.denominator"),
        ):
            with self.subTest(path=path):
                self.assertHas(break_part(change), path)

    def test_injection_strength_denominator_is_one_time_and_numerator_uses_merit9(self):
        def change_strength(field, value):
            sample = injection_dispense()
            sample["contained"][0]["ingredient"][0]["strength"]["denominator"][field] = value
            return sample

        for field, value in (("value", 2), ("unit", "日"), ("system", UCUM), ("code", "d")):
            with self.subTest(field=field):
                self.assertHas(change_strength(field, value), "contained.ingredient.strength.denominator." + field)
        sample = injection_dispense()
        sample["contained"][0]["ingredient"][0]["strength"]["numerator"]["system"] = UCUM
        self.assertHas(sample, "contained.ingredient.strength.numerator.system")

    def test_optional_injection_extensions_are_checked_only_when_present(self):
        sample = injection_request()
        sample["contained"][0]["ingredient"][0]["extension"][0]["valueInteger"] = 0
        self.assertHas(sample, "contained.ingredient.extension:drugNo.valueInteger")
        sample = injection_request()
        sample["contained"][0]["ingredient"][0]["strength"]["extension"][0]["valueCodeableConcept"]["coding"][0]["code"] = "3"
        self.assertHas(sample, "contained.ingredient.strength.extension:strengthType.valueCodeableConcept.coding.code")
        sample = injection_request()
        sample["contained"][0]["ingredient"][0].pop("extension")
        sample["contained"][0]["ingredient"][0]["strength"].pop("extension")
        self.assertEqual(validation.validate(sample), [])
        sample = injection_request()
        sample["contained"][0]["ingredient"][0]["itemCodeableConcept"]["coding"][0].pop("display")
        sample["contained"][0]["ingredient"][0]["strength"]["extension"][0]["valueCodeableConcept"]["coding"][0].pop("display")
        self.assertEqual(validation.validate(sample), [])

    def test_errors_are_deduplicated_and_do_not_copy_input_values(self):
        sample = oral_request()
        secret_like = "SYNTHETIC-SECRET-VALUE-NOT-TO-COPY"
        sample["medicationCodeableConcept"]["coding"] = [
            {"system": secret_like}, {"system": secret_like},
        ]
        sample["status"] = secret_like
        sample["SYNTHETIC-SECRET-KEY-NOT-TO-COPY"] = {"quantity": {"value": 0}}
        errors = validation.validate(sample)
        self.assertEqual(len(errors), len(set(errors)))
        self.assertTrue(all(isinstance(path, str) for path in errors))
        joined = "\n".join(errors)
        self.assertNotIn(secret_like, joined)
        self.assertNotIn("SYNTHETIC-SECRET-KEY-NOT-TO-COPY", joined)
        self.assertIn("medicationCodeableConcept.coding.code", errors)
        self.assertIn("medicationCodeableConcept.coding.display", errors)

    def test_cyclic_or_deeply_wrong_input_does_not_raise(self):
        sample = oral_request()
        sample["dosageInstruction"][0]["extension"] = [sample]
        self.assertEqual(validation.validate(sample), [])
        weird = {"resourceType": "MedicationRequest", "meta": {"profile": [validation.JP_MEDICATION_REQUEST]},
                 "identifier": [object()], "dosageInstruction": [object()], "dispenseRequest": {"quantity": object()}}
        errors = validation.validate(weird)
        self.assertIsInstance(errors, list)
        self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
