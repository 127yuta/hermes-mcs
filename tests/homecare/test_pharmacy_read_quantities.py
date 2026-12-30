"""紙の221・241と備考81を確認と登録で照合する。患者・薬・原本はすべて合成。"""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_settings
from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
import pharmacy_copy
import pharmacy_jahis_rx as paper
import pharmacy_paper_lifecycle as lifecycle
import pharmacy_prescriptions as prescriptions
import pharmacy_read_mappings as mappings
import pharmacy_read_session as session
import pharmacy_rx_products as products
import pharmacy_usage_master as master
import rx_origin_cases as origin
from techo_testkit import encode

HEAD = ["JAHIS11", "1,1,9100003,13,合成診療所", "5,,,合成 医師", "11,,合成 花子,", "12,2",
        "13,3300101", "22,TEST", "23,TEST,TEST,1,01", "51,5081217"]
RP = ["101,1,1,,7", "111,1,1,,合成用法,2", "201,1,1,1,2,690000001,,2,1,錠"]
RP2 = ["101,2,1,,7", "111,2,1,,合成用法,2", "201,2,1,1,2,690000002,,2,1,錠"]
TWICE = "1012040400000000"
THRICE = "1013044400000000"


def _select(line, code):
    line["usage"] = master.get(code)["name"]
    line["direction"]["code"] = code


class PaperQuantities(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(products, "_lookup", origin.lookup))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", lambda: None))
        self.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        self.enterContext(patch.object(session, "STORE", session.Store()))
        self.db = self.enterContext(closing(connect(Path(folder) / "homecare.db")))
        self.actor = first_staff(self.db)["staff_id"]
        self.pid = patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
        with transaction(self.db):
            homecare_settings.update_tx(self.db, REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0},
            ], reason="合成試験", admin=True, resident=True)

    def tearDown(self):
        session.STORE.discard_staff(self.actor)
        timer = session.STORE._timer
        if timer:
            timer.cancel()
            timer.join()

    def _write(self, op, **body):
        return pharmacy_api.write(self.db, "prescription." + op, body, actor=self.actor,
                                  staff_id=self.actor, registry=REGISTRY)

    def _scan(self, rows, *, code=TWICE):
        data = encode([*HEAD, *rows], eof=True)
        draft, = self._write("scan", patient_id=self.pid, symbols=[(data, None)])["drafts"]
        record = draft["record"]
        values = {key: record[key] for key in prescriptions.FIELDS if key in record}
        values["patient_id"] = self.pid
        ids = list(range(1, len(values["lines"]) + 1))
        selected = []
        for pos, line in enumerate(values["lines"], 1):
            if not line["usage"]:
                _select(line, code)
                selected.append(pos)
        read = {"id": draft["read_id"], "row_ids": ids, "selected_usage_rows": selected}
        return {"read": read, "values": values}, draft

    def _create(self, body, digest):
        return self._write("create", **body, expected_digest=digest,
                           request_key=f"{int(time.time() * 1000)}-synthetickey0001",
                           entry_stats={"origin": "blank", "mode": "", "seconds": 2, "keys": 4})["record"]

    def _reject(self, body, field, digest="0" * 64):
        with self.assertRaises(InvalidFields) as preview:
            self._write("preview", **body)
        with self.assertRaises(InvalidFields) as direct:
            self._create(body, digest)
        self.assertIn(field, preview.exception.fields)
        self.assertEqual(direct.exception.fields, preview.exception.fields)
        for table in ("pharmacy_prescriptions", "pharmacy_paper_prescriptions", "pharmacy_read_sources",
                      "pharmacy_read_usage_mappings", "pharmacy_rx_entry_stats", "pharmacy_dispensing_orders",
                      "pharmacy_dispensing_events", "write_requests"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
        return preview.exception.fields

    def _save(self, body):
        shown = self._write("preview", **body)
        record = self._create(body, shown["digest"])
        saved = prescriptions.prescription(self.db, record["prescription_id"])
        self.assertEqual(saved["lines"], shown["lines"])
        snapshot = shown["paper_origin"]
        self.assertEqual(saved["paper_origin"], {**snapshot, "version": 1, "basis": "rx_original",
                                                 "work_digest": lifecycle.dispensing_work_digest(snapshot)})
        return saved

    def test_text_241_needs_an_exact_correction_before_learning(self):
        body, draft = self._scan([*RP[:2], "201,1,1,1,2,690000001,,1,1,錠", "241,1,1,半錠,"])
        self.assertTrue(any(c["kind"] == "single" and c["read"] == "半錠" for c in draft["checks"]))
        dose = body["values"]["lines"][0]["dosage"]
        self.assertEqual(dose["single"], "")
        draft["checks"].clear()
        self._reject(body, "lines.1.dosage.single")
        dose["single"] = "1/2"
        stale = self._write("preview", **body)["digest"]
        dose["single"] = "0.49"
        self._reject(body, "lines.1.dosage.single", stale)
        dose["single"] = "1/2"
        saved = self._save(body)
        self.assertEqual(saved["lines"][0]["dosage"]["single"], "1/2")
        self.assertEqual(saved["paper_origin"]["lines"][0]["single"], "半錠")
        self.assertEqual(mappings.applicable(self.db, ["合成用法"])["合成用法"]["code"], TWICE)

    def test_241_cannot_be_replaced_with_a_different_daily_and_single_pair(self):
        body, _ = self._scan([*RP, "241,1,1,1,2"])
        change = deepcopy(body)
        change["values"]["lines"][0]["dosage"].update(amount="4", single="2")
        self._reject(change, "lines.1.dosage.single")
        body["values"]["lines"][0]["dosage"]["single"] = "２／２"
        self.assertEqual(self._save(body)["lines"][0]["dosage"]["single"], "2/2")

    def test_valid_241_cannot_be_cleared_rounded_or_recounted(self):
        body, _ = self._scan([RP[0], "111,1,1,,合成用法,", RP[2], "241,1,1,2/3,3"], code=THRICE)
        line, = body["values"]["lines"]
        self.assertEqual((line["dosage"]["single"], line["per_day"]), ("2/3", 3))
        digest = self._write("preview", **body)["digest"]
        for value in ("", "0.66667", "1/0"):
            change = deepcopy(body)
            change["values"]["lines"][0]["dosage"]["single"] = value
            self._reject(change, "lines.1.dosage.single", digest)
        change = deepcopy(body)
        edited, = change["values"]["lines"]
        _select(edited, TWICE)
        edited["per_day"] = 2
        edited["dosage"]["single"] = "1"
        self._reject(change, "lines.1.per_day", digest)
        edited.update(usage="合成原文", per_day=None)
        edited["direction"]["code"] = master.DUMMY_CODE
        self._reject(change, "lines.1.per_day", digest)
        saved = self._save(body)
        self.assertEqual(saved["lines"][0]["dosage"]["single"], "2/3")
        self.assertEqual(saved["paper_origin"]["lines"][0]["single"], "2/3")

    def test_221_follows_the_source_row_and_keeps_the_order_and_timing(self):
        body, draft = self._scan([RP[0], f"111,1,1,,{origin.USAGE},2", RP[2],
                                  "221,1,1,1.5,0.5,,,,C1,C2,,,", "201,1,2,1,2,690000002,,2,1,錠",
                                  "221,1,2,0.5,1.5,,,,C3,C4,,,"])
        digest = self._write("preview", **body)["digest"]
        draft["record"]["portion_codes"]["1"].reverse()
        body["values"]["lines"].reverse()
        self._reject(body, "lines.1.dosage.portions", digest)
        body["read"]["row_ids"].reverse()
        line = body["values"]["lines"][1]
        line["portion_codes"] = ["C2", "C1"]
        self._reject(body, "lines.2.portion_codes")
        line.pop("portion_codes")
        line["dosage"]["portions"].reverse()
        self._reject(body, "lines.2.dosage.portions")
        line["dosage"]["portions"] = ["1.50", "0.50"]
        _select(line, "1012004400000000")  # 朝夕から朝昼へ。回数と合計は変わらない。
        self._reject(body, "lines.2.timings")
        _select(line, TWICE)
        saved = self._save(body)
        self.assertEqual([line["dosage"]["portions"] for line in saved["lines"]], [["0.5", "1.5"], ["1.5", "0.5"]])
        self.assertEqual([line["portion_codes"] for line in saved["lines"]], [["C3", "C4"], ["C1", "C2"]])
        self.assertEqual(saved["paper_origin"]["lines"][0]["portion_codes"], ["C1", "C2"])

    def test_221_cannot_disappear_by_changing_the_count_or_form(self):
        body, _ = self._scan([*RP, "221,1,1,1.5,0.5,,,,,,,,"])
        line, = body["values"]["lines"]
        line["dosage"].pop("portions")
        self._reject(body, "lines.1.dosage.portions")
        _select(line, THRICE)
        line["per_day"] = 3
        line["dosage"]["portions"] = ["1", "0.5", "0.5"]
        self._reject(body, "lines.1.per_day")
        line["direction"].update(form="2", code=master.DUMMY_CODE)
        line.update(usage="合成頓用", days=None, times=2, per_day=None)
        line["dosage"]["portions"] = []
        self._reject(body, "lines.1.direction.form")

    def test_221_checks_shared_supplement_without_filling_an_omitted_count(self):
        body, _ = self._scan([RP[0], "111,1,1,,合成用法,", RP[2], "221,1,1,1.5,0.5,,,,,,,,",
                              "201,1,2,1,2,690000002,,2,1,錠"])
        for line in body["values"]["lines"]:
            line.update(usage="合成の原文")
            line["direction"].update(code=master.DUMMY_CODE)
        for text in ("1日3回", "1日3回。", "毎日３回．"):
            for line in body["values"]["lines"]:
                line["direction"]["supplements"] = [{"kind": "5", "text": text}]
            self._reject(body, "lines.1.direction.extra")
        for line in body["values"]["lines"]:
            line["direction"]["supplements"][0]["text"] = "1日2回"
        self.assertIsNone(self._save(body)["lines"][0]["per_day"])

    def test_221_sum_can_be_repaired_without_overwriting_the_original(self):
        body, _ = self._scan([*RP, "221,1,1,1.5,1.5,,,,C1,C2,,,"])
        dose = body["values"]["lines"][0]["dosage"]
        dose["amount"] = "2"
        self._reject(body, "lines.1.dosage.portions")
        dose["portions"] = ["1.5", "0.5"]
        saved = self._save(body)
        self.assertEqual(saved["paper_origin"]["lines"][0]["portions"], ["1.5", "1.5"])
        self.assertEqual(saved["lines"][0]["dosage"]["portions"], ["1.5", "0.5"])

    def test_partial_241_preserves_only_the_declared_count_in_the_original(self):
        body, _ = self._scan([RP[0], "111,1,1,,合成用法,", RP[2], "241,1,1,1,2",
                              "201,1,2,1,2,690000002,,2,1,錠"])
        for line in body["values"]["lines"]:
            line["per_day"] = 2
        saved = self._save(body)
        self.assertEqual([row["per_day"] for row in saved["paper_origin"]["lines"]], [2, None])

    def test_text_241_round_trip_keeps_a_short_decimal_for_confirmation(self):
        rows = [*RP[:2], "201,1,1,1,2,690000001,,1,1,錠", "241,1,1,.5,2"]
        body, draft = self._scan(rows)
        dose = body["values"]["lines"][0]["dosage"]
        self.assertEqual(dose["single"], "")
        self.assertTrue(any(c["kind"] == "single" and c["reason"] == "unparsed" and c["read"] == ".5"
                            for c in draft["checks"]))
        dose["single"] = "5"
        self._reject(body, "lines.1.dosage.single")
        dose["single"] = "0.5"
        saved = self._save(body)
        data = encode([*HEAD, *rows], eof=True)
        again, = self._write("scan", patient_id=self.pid, symbols=[(data, None)])["drafts"]
        self.assertEqual(again["blocked"], "already_registered")
        self.assertEqual(again["duplicate"]["prescription_id"], saved["prescription_id"])

    def test_partial_241_rescan_matches_the_previously_inferred_frequency(self):
        rows = [*RP, "241,1,1,1,2", "201,1,2,1,2,690000002,,2,1,錠"]
        body, _ = self._scan(rows)
        saved = self._save(body)
        rows[1] = "111,1,1,,合成用法,"
        data = encode([*HEAD, *rows], eof=True)
        draft, = self._write("scan", patient_id=self.pid, symbols=[(data, None)])["drafts"]
        self.assertEqual(draft["blocked"], "already_registered")
        self.assertIsNone(draft["read_id"])
        self.assertEqual(draft["duplicate"]["prescription_id"], saved["prescription_id"])

    def test_padded_201_keeps_the_numeric_amount_through_registration(self):
        body, _ = self._scan([RP[0], RP[1], "201,1,1,1,2,690000001,,1.50,1,錠"])
        dose = body["values"]["lines"][0]["dosage"]
        self.assertEqual(dose["amount"], "1.5")
        self.assertEqual(self._save(body)["lines"][0]["dosage"]["amount"], "1.5")

    def test_padded_221_preserves_order_through_registration(self):
        body, draft = self._scan([*RP, "221,1,1,1.50,0.50,,,,,,,,"])
        dose = body["values"]["lines"][0]["dosage"]
        self.assertEqual(dose["portions"], ["1.5", "0.5"])
        dose["portions"] = ["0.5", "1.5"]
        self.assertTrue(any(c["kind"] == "portions" and "reason" not in c and c["read"] == "1.50、0.50"
                            for c in draft["checks"]))
        self._reject(body, "lines.1.dosage.portions")
        dose["portions"] = ["1.5", "0.5"]
        self.assertEqual(self._save(body)["lines"][0]["dosage"]["portions"], ["1.5", "0.5"])

    def test_81_needs_each_kind_on_a_retained_target_and_preserves_pending_instructions(self):
        body, draft = self._scan(["81,1,1,PRIVATE81", "81,2,2,PRIVATE81", *RP, *RP2])
        self.assertNotIn("PRIVATE81", repr(draft))
        self.assertNotIn("prep_groups", body["values"])
        draft["checks"].clear()
        self._reject(body, "prep_groups.1.positions")
        groups = body["values"]["prep_groups"] = [{"group_no": 1, "kind": "one_pack", "positions": [2]}]
        self._reject(body, "prep_groups.2.positions")
        groups.append({"group_no": 2, "kind": "crush", "positions": [2]})
        body["read"].update(row_ids=[2], excluded=[1], selected_usage_rows=[2])
        body["values"]["lines"].pop(0)
        body["values"]["lines"][0]["rp_no"] = 1
        self._reject(body, "prep_groups.1.positions")
        for group in groups:
            group["positions"] = [1]
        body["values"]["instructions"] = [{"kind": "processing", "status": "confirmed", "origin": {"kind": "manual"},
                                           "targets": [{"scope": "group", "number": 2}],
                                           "value": {"method": "crush", "confirmation": {"status": "unconfirmed"}}}]
        saved = self._save(body)
        self.assertEqual([(g["kind"], g["positions"]) for g in saved["prep_groups"]], [("one_pack", [1]), ("crush", [1])])
        self.assertEqual(saved["instructions"][0]["value"]["confirmation"]["status"], "unconfirmed")
        self.assertNotIn("PRIVATE81", repr(saved))

    def test_81_without_an_oral_rp_can_be_resolved_after_form_correction(self):
        body, _ = self._scan(["81,1,2,合成備考", "101,1,9,薬,7", *RP[1:]])
        line, = body["values"]["lines"]
        self.assertIn("prep_groups.1.positions", self._reject(body, "lines.1.dosage.amount"))
        line["direction"]["form"] = "1"
        line["dosage"]["amount"] = "2"
        line["days"] = 7
        self._reject(body, "prep_groups.1.positions")
        body["values"]["prep_groups"] = [{"group_no": 1, "kind": "crush", "positions": [1]}]
        self.assertEqual(self._save(body)["prep_groups"][0]["kind"], "crush")

    def test_81_keeps_the_warning_and_the_separate_181_and_281_targets(self):
        body, draft = self._scan(["81,1,1,合成備考", *RP[:2], "181,1,1,2,一包化,,", RP[2], *RP2,
                                  "281,2,1,1,1,一包化,"])
        self.assertTrue(any(c["kind"] == "prep" and c["reason"] == "ambiguous_scope" for c in draft["checks"]))
        self.assertEqual([g["positions"] for g in body["values"]["prep_groups"]], [[1], [2]])
        change = deepcopy(body)
        change["values"]["prep_groups"] = [{"group_no": 1, "kind": "crush", "positions": [1]}]
        self._reject(change, "prep_groups.2.positions")
        saved = self._save(body)
        self.assertEqual([(g["kind"], g["positions"]) for g in saved["prep_groups"]],
                         [("one_pack", [1]), ("one_pack", [2])])
        self.assertEqual(saved["paper_origin"]["note_prep"], [{"seq": 1, "kind": "one_pack"}])

    def test_fullwidth_241_needs_manual_confirmation_before_registration(self):
        body, draft = self._scan([RP[0], "111,1,1,,合成用法,", RP[2], "241,1,1,２／３,3"], code=THRICE)
        dose = body["values"]["lines"][0]["dosage"]
        self.assertEqual(dose["single"], "")
        self.assertTrue(any(c["kind"] == "single" and c["reason"] == "unparsed" for c in draft["checks"]))
        self._reject(body, "lines.1.dosage.single")
        dose["single"] = "2/3"
        saved = self._save(body)
        self.assertEqual(saved["lines"][0]["dosage"]["single"], "2/3")
        self.assertEqual(saved["paper_origin"]["lines"][0]["single"], "２／３")

    def test_241_width_and_221_counts_without_a_declared_frequency(self):
        for row in ("241,1,1,１／０,2", "241,1,1,０．９９,2"):
            with self.assertRaises(paper.JahisError):
                paper.parse_rx(encode([*HEAD, *RP, row], eof=True))
        rows = [*HEAD, RP[0], "111,1,1,,合成用法,", RP[2], "221,1,1,1,1,,,,,,,,",
                "201,1,2,1,2,690000002,,3,1,錠"]
        with self.assertRaises(paper.JahisError):
            paper.parse_rx(encode([*rows, "221,1,2,1,1,1,,,,,,,"], eof=True))
        parsed = paper.parse_rx(encode([*rows, "221,1,2,1,2,,,,,,,,"], eof=True))
        self.assertEqual(parsed["prescriptions"][0]["rps"][0]["usage"]["frequency"], "")
