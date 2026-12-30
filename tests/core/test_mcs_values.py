"""Check the shared JSON and record-value contracts independently of application configuration."""
from __future__ import annotations

import hashlib
import unittest

import mcs_util
import mcs_values as values


class ValueContract(unittest.TestCase):
    def test_existing_names_keep_the_same_implementation(self):
        for name in ("text_sha256", "canonical", "payload_hash", "positive", "valid_text", "valid_hash",
                     "loads_dict", "unique_pairs", "reject_constant", "strict_json"):
            with self.subTest(name=name):
                self.assertIs(getattr(mcs_util, name), getattr(values, name))

    def test_canonical_bytes_and_payload_hash_are_unchanged(self):
        row = {"薬": ["合成", 1.5], "a": None}
        encoded = '{"a":null,"薬":["合成",1.5]}'.encode()
        self.assertEqual(values.canonical(row), encoded)
        digest = hashlib.sha256(encoded).hexdigest()
        self.assertEqual(values.payload_hash(row), digest)
        self.assertEqual(values.text_sha256(encoded.decode()), digest)
        self.assertTrue(values.valid_hash(digest))
        self.assertFalse(values.valid_hash(digest.upper()))
        with self.assertRaises(ValueError):
            values.canonical({"a": float("nan")})

    def test_config_and_stored_json_keep_distinct_errors(self):
        for payload, strict, config in (
            (b'{"a":1,"a":2}', "duplicate_json_key", "duplicate_key"),
            (b'{"a":NaN}', "nonfinite_json_number", "invalid_number"),
            (b'{"a":1e999}', "nonfinite_json_number", "nonfinite_json_number"),
        ):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(ValueError, f"^{strict}$"):
                    values.strict_json(payload)
                with self.assertRaisesRegex(ValueError, f"^{config}$"):
                    mcs_util.parse_config(payload)
        self.assertEqual(values.loads_dict('{"a":1}'), {"a": 1})
        self.assertIsNone(values.loads_dict("[1]"))
        self.assertIsNone(values.loads_dict("{"))

    def test_sqlite_id_and_text_limits(self):
        for value in (0, True, "1", 2**63):
            self.assertFalse(values.positive(value))
        self.assertTrue(values.positive(2**63 - 1))
        self.assertTrue(values.valid_text("合成", 2))
        self.assertFalse(values.valid_text("合成", 1))
        self.assertFalse(values.valid_text("a\x00b", 3))
        self.assertTrue(values.valid_text(None, 1, nullable=True))
