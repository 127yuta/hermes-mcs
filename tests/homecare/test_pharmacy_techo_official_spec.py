"""JAHIS 24-104 Ver.2.6 の公式表に沿ったお薬手帳読取の回帰。データはすべて合成。"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import pharmacy_techo as techo
from techo_testkit import encode, example, split


PHARM = "11,合成薬局 本店,13,4,9000001,,,,1"
HOSP = "11,合成病院,13,1,9100001,,,,1"
DENTAL = "11,合成歯科,13,3,9200001,,,,1"
INST = "51,合成病院,13,1,9100001,1"
DOC = "55,合成 太郎,内科,1"
DRUG = "201,1,合成薬A錠5mg,2,錠,2,690000001,1,,,"
USE = "301,1,【分２ 朝夕食後服用】,14,日分,1,1,,1"


def parsed(lines):
    part = techo.read_part(encode(lines))
    assembled = techo.assemble([part])
    if assembled["missing"] or assembled["rejected"] or len(assembled["documents"]) != 1:
        raise AssertionError(f"assembly failed: {assembled!r}")
    return techo.parse(assembled["documents"][0])


def outcome(lines):
    try:
        return "ACCEPT", parsed(lines)
    except techo.TechoError as error:
        return "REJECT", (error.reason, error.rule, error.record)


class OfficialSpecRepro(unittest.TestCase):
    def assert_rejected(self, lines):
        actual, detail = outcome(lines)
        self.assertEqual("REJECT", actual, detail)
        return detail

    def test_review_reproduction_cases(self):
        cases = [
            ("valid_08_full", "ACCEPT", [
                "JAHISTC08,1", "1,合成 花子,2,19550101,,,,,,,ゴウセイ ハナコ",
                "5,R061201,1", PHARM, "15,合成 薬剤師,,1", INST, DOC,
                DRUG, "281,1,朝1夕1,1", "291,1,注意A,1",
                "201,1,合成薬B錠10mg,1,錠,1,,1,,,",
                USE, "311,1,一包化,1", "391,1,運転注意,1", "401,全体注意,1",
            ]),
            ("hosp_no51_no_usage_name", "ACCEPT", [
                "JAHISTC08,1", "5,R061201,1", HOSP,
                DRUG, "301,1,,14,日分,1,1,,1",
            ]),
            ("provision_only_411", "ACCEPT", [
                "JAHISTC08,1", "5,R061201,1", HOSP, "15,合成 医師,,1",
                "411,退院時服薬情報,31,1",
            ]),
            ("multi_dispensing_mixed_55", "ACCEPT", [
                "JAHISTC08,2", "1,合成 花子,2,S300101,,,,,,,",
                "5,R061210,1", PHARM, INST, DOC, DRUG, USE,
                "5,R061201,1", HOSP, DRUG, USE,
            ]),
            ("v02_omit_sex_birth", "ACCEPT", [
                "JAHISTC02", "1,合成 花子,,,,,,,,",
                "5,H300101", "11,合成薬局,13,4,9000001,,,",
                "51,合成病院,13,1,9100001",
                "201,1,合成薬A,1,錠,1,", "301,1,毎食後,7,日分,1,1,",
            ]),
            ("c1_no_dispensing_rec5", "REJECT", [
                "JAHISTC08,1", "1,合成 花子,2,19550101,,,,,,,",
            ]),
            ("c1_201_code_type2_empty_code", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST,
                "201,1,合成薬A錠5mg,2,錠,2,,1,,,", USE,
            ]),
            ("c2_301_empty_usage_name", "REJECT", [
                "JAHISTC08,2", "1,合成 花子,2,19550101,,,,,,,",
                "5,R061201,1", "201,1,合成薬A錠5mg,,,,,1,,,",
                "301,1,,,,,,,1",
            ]),
            ("c1_empty_dispensing_no411", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM,
            ]),
            ("c1_hosp_with_51_55", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", HOSP, INST, DOC, DRUG, USE,
            ]),
            ("order_291_before_281", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST,
                DRUG, "291,1,注意A,1", "281,1,朝1夕1,1", USE,
            ]),
            ("order_391_before_311", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST,
                DRUG, USE, "391,1,運転注意,1", "311,1,一包化,1",
            ]),
            ("generic_type1_with_code", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST,
                "201,1,合成薬A,2,錠,2,690000001,1,【般】合成薬A,1,123456789012", USE,
            ]),
            ("split_control_total_1", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST, DRUG, USE,
                "911,12345678901234,1,1",
            ]),
            ("split_control_sequence_0", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST, DRUG, USE,
                "911,12345678901234,2,0",
            ]),
            ("bad_era_date", "REJECT", [
                "JAHISTC08,1", "5,R010101,1", PHARM, INST, DRUG, USE,
            ]),
            ("usage_type1_with_code", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST, DRUG,
                "301,1,毎食後,7,日分,1,1,12345678,1",
            ]),
            ("drug_after_usage_same_rp", "REJECT", [
                "JAHISTC08,1", "5,R061201,1", PHARM, INST, DRUG, USE, DRUG,
            ]),
        ]
        for name, expected, lines in cases:
            with self.subTest(name=name):
                actual, detail = outcome(lines)
                self.assertEqual(expected, actual, detail)

    def test_doctor_pattern_is_judged_inside_each_dispensing(self):
        result = parsed([
            "JAHISTC08,2", "1,合成 花子,2,S300101,,,,,,,",
            "5,R061210,1", PHARM, INST, DOC, DRUG, USE,
            "5,R061201,1", HOSP, DRUG, USE,
        ])
        self.assertEqual(2, result["dispensing_count"])
        self.assertEqual(["合成 太郎", None], [rx["prescriber"] for rx in result["prescriptions"]])

    def test_ver02_optional_sex_and_birth_still_validate_present_values(self):
        result = parsed([
            "JAHISTC02", "1,合成 花子,,,,,,,,",
            "5,H300101", "11,合成薬局,13,4,9000001,,,",
            "51,合成病院,13,1,9100001",
            "201,1,合成薬A,1,錠,1,", "301,1,毎食後,7,日分,1,1,",
        ])
        self.assertIsNone(result["patient"]["birth_date"])
        for patient in ("1,合成 花子,3,,,,,,,", "1,合成 花子,2,H320101,,,,,,"):
            with self.subTest(patient=patient):
                self.assert_rejected([
                    "JAHISTC02", patient, "5,H300101", "11,合成薬局,13,4,9000001,,,",
                    "51,合成病院,13,1,9100001", "201,1,合成薬A,1,錠,1,", "301,1,毎食後,7,日分,1,1,",
                ])

    def test_drug_code_is_required_for_each_code_type_in_medical_output(self):
        for code_type in ("2", "3", "4", "6"):
            with self.subTest(code_type=code_type):
                self.assert_rejected([
                    "JAHISTC08,1", "5,R061201,1", PHARM, INST,
                    f"201,1,合成薬A,2,錠,{code_type},,1,,,", USE,
                ])
        for code_type, code in (("2", "690000001"), ("3", "2000000A0000"), ("4", "2000000A0000"), ("6", "100000001")):
            with self.subTest(code_type=code_type, present=True):
                result = parsed([
                    "JAHISTC08,1", "5,R061201,1", PHARM, INST,
                    f"201,1,合成薬A,2,錠,{code_type},{code},1,,,", USE,
                ])
                self.assertEqual(code, result["prescriptions"][0]["rps"][0]["drugs"][0]["code"])

    def test_generic_code_type_and_code_stay_consistent(self):
        def drug(code_type, code):
            return ",".join(["201", "1", "合成薬A", "2", "錠", "2", "690000001", "1", "合成成分A", code_type, code])

        for code_type, code in (("", ""), ("1", ""), ("2", "123456789012")):
            with self.subTest(code_type=code_type, code=code, valid=True):
                parsed(["JAHISTC08,1", "5,R061201,1", PHARM, INST, drug(code_type, code), USE])
        for code_type, code in (("1", "123456789012"), ("", "123456789012"), ("2", "")):
            with self.subTest(code_type=code_type, code=code, valid=False):
                self.assert_rejected(["JAHISTC08,1", "5,R061201,1", PHARM, INST, drug(code_type, code), USE])

    def test_patient_handover_keeps_usage_name_but_may_omit_measurement_and_codes(self):
        result = parsed([
            "JAHISTC08,2", "1,合成 花子,2,S300101,,,,,,,",
            "5,R020410,1", "11,合成薬局 本店,,,,,,,1", "51,合成病院,,,,1",
            DRUG, "301,1,【分１ 朝食後服用】,,,,,,1",
        ])
        usage = result["prescriptions"][0]["rps"][0]["usage"]
        self.assertEqual("【分１ 朝食後服用】", usage["name"])
        self.assertIsNone(usage["quantity"])
        self.assertEqual("", usage["unit"])
        self.assertIsNone(usage["form"])
        self.assertIsNone(usage["code_type"])
        self.assertIsNone(usage["code"])

    def test_valid_repeated_notes_keep_their_order_per_drug_and_usage(self):
        result = parsed([
            "JAHISTC08,1", "5,R061201,1", PHARM, INST,
            DRUG, "281,1,朝1夕1,1", "281,1,粉砕,1", "291,1,注意A,1", "291,1,注意B,1",
            "201,1,合成薬B錠10mg,1,錠,1,,1,,,", "281,1,次の薬の補足,1",
            USE, "311,1,一包化,1", "311,1,奇数日,1", "391,1,運転注意,1", "391,1,併用注意,1",
        ])
        rp = result["prescriptions"][0]["rps"][0]
        self.assertEqual(["朝1夕1", "粉砕"], rp["drugs"][0]["supplements"])
        self.assertEqual(["次の薬の補足"], rp["drugs"][1]["supplements"])
        self.assertEqual(["一包化", "奇数日"], rp["usage"]["supplements"])

    def test_hospital_and_dental_dispensing_reject_prescriber_records(self):
        heads = (("JAHISTC08,1", []), ("JAHISTC08,2", ["1,合成 花子,2,S300101,,,,,,,"]))
        for head, prefix in heads:
            for institution in (HOSP, DENTAL):
                for record in (INST, DOC):
                    with self.subTest(head=head, institution=institution, record=record):
                        self.assert_rejected([head, *prefix, "5,R061201,1", institution, record, DRUG, USE])

    def test_information_only_dispensing_requires_provision_or_residual_confirmation(self):
        self.assert_rejected(["JAHISTC08,1", "5,R061201,1", PHARM])
        self.assert_rejected(["JAHISTC08,1", "5,R061201,1", PHARM, "501,備考だけ,1"])
        for record in ("411,退院時服薬情報,31,1", "421,合成薬が残っている,1"):
            with self.subTest(record=record):
                result = parsed(["JAHISTC08,1", "5,R061201,1", HOSP, "15,合成 医師,,1", record])
                self.assertEqual(1, result["dispensing_count"])
                self.assertEqual([], result["prescriptions"])
        result = parsed(["JAHISTC08,1", "5,R061201,1", PHARM, "421,合成薬が残っている,1"])
        self.assertEqual([], result["prescriptions"])

    def test_split_parts_are_incomplete_until_every_part_is_present(self):
        first, second = split(example(), 8)
        one = techo.assemble([techo.read_part(first)])
        self.assertEqual([], one["documents"])
        self.assertEqual({"12345678901234": 1}, one["missing"])
        both = techo.assemble([techo.read_part(second), techo.read_part(first)])
        self.assertEqual({}, both["missing"])
        self.assertEqual(0, both["rejected"])
        self.assertEqual(1, len(both["documents"]))

    def test_conflicting_split_parts_are_rejected_instead_of_mixed(self):
        first, second = split(example(), 8)
        altered = second.replace(b"14,\x93\xfa\x95\xaa", b"28,\x93\xfa\x95\xaa")
        self.assertNotEqual(second, altered)
        result = techo.assemble([techo.read_part(first), techo.read_part(second), techo.read_part(altered)])
        self.assertEqual([], result["documents"])
        self.assertEqual(1, result["rejected"])

    def test_versions_03_to_07_keep_their_existing_column_layout(self):
        for version in ("03", "04", "05", "06", "07"):
            with self.subTest(version=version):
                result = parsed([
                    f"JAHISTC{version},1", "5,R061201,1", PHARM, INST,
                    "201,1,合成薬A錠5mg,2,錠,2,690000001,1",
                    "301,1,【分２ 朝夕食後服用】,14,日分,1,1,,1",
                ])
                self.assertEqual(version, result["version"])
                self.assertEqual("690000001", result["prescriptions"][0]["rps"][0]["drugs"][0]["code"])

    def test_current_normal_example_still_reads(self):
        result = parsed(example())
        self.assertEqual(1, result["dispensing_count"])
        rx, = result["prescriptions"]
        self.assertEqual("2024-12-01", rx["dispensed_on"])
        self.assertEqual(2, len(rx["rps"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
