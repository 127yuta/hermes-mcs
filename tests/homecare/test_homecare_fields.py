"""台帳と、台帳を開かずに行う処方の入力検査で同じ値と例外を使う。"""
from unittest import TestCase

import homecare_fields as fields
import homecare_records as records
import pharmacy_registration as registration


class FieldChecks(TestCase):
    def test_register_and_prescription_reject_the_same_fields(self):
        self.assertIs(records.InvalidFields, fields.InvalidFields)
        with self.assertRaises(records.InvalidFields) as error:
            registration.choice({"unknown": True})
        self.assertEqual(error.exception.fields, ["registration_choice"])
        self.assertEqual(str(error.exception), "invalid_fields")
        self.assertEqual(fields.InvalidFields(["z", "a", "z"]).fields, ["a", "z"])

    def test_register_keeps_the_date_and_text_checks(self):
        self.assertIs(records.calendar_date, fields.calendar_date)
        self.assertIs(records.text_field, fields.text_field)
        self.assertTrue(fields.calendar_date("2028-02-29"))
        for value in ("2027-02-29", "2028-2-9", "２０２８-０２-２９", None, 1):
            self.assertFalse(fields.calendar_date(value))
        bad = []
        self.assertEqual(fields.text_field({"v": " 合成 "}, bad, "v", 2), "合成")
        self.assertEqual(fields.text_field({"v": None}, bad, "v", 2), "")
        self.assertEqual(bad, [])
        for value in (None, 1, "  ", "合成例"):
            bad = []
            self.assertEqual(fields.text_field({"v": value}, bad, "v", 2, required=True), "")
            self.assertEqual(bad, ["v"])
