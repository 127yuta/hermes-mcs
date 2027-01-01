"""紙の採否・服用時点・旧投影だけ一致する受付と、手帳との照合を合成台帳で往復する。"""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_links
from homecare_records import InvalidFields
import homecare_settings
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
import pharmacy_copy
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_comparison as comparison
import pharmacy_dispensing_sources as documents
import pharmacy_jahis_rx as jahis
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_read_mappings as mappings
import pharmacy_read_matches as matches
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_separate_testkit import create_separate, separate_decision
from rx_testkit import line


def _raw(rows):
    return ("\r\n".join(rows) + "\r\n\x1a").encode("shift_jis")


def _candidate(code):
    return code, origin.lookup({code})[code]


def _choose_receipt(row, code):
    _, item = _candidate(code)
    row.update(code_system="mhlw_medicine", drug_name=item["name"], drug_code=code,
               selection_digest=products.selection_digest("mhlw_medicine", code, item))


def _packing(method):
    return {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": [{"scope": "line", "number": 1}], "value": {"method": method}}


class TestPaperTrace(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.pid = patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
        with transaction(self.db):
            homecare_settings.update_tx(self.db, REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成試験", admin=True, resident=True)
        for module, name, stub in (
            (session, "STORE", session.Store()), (session, "_candidate_lookup", lambda codes, names: {}),
            (products, "_lookup", origin.lookup), (pharmacy_copy, "generic_resolver", lambda: None),
        ):
            replacement = patch.object(module, name, stub)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.cases = origin.cases(_raw)

    def scan(self, name, *, timed=False):
        (raw, _), = self.cases[name].symbols
        if timed:
            # Put the 221 immediately after the first 201, including when another drug follows it.
            rows = raw.decode("shift_jis").split("\r\n")
            first = next(i for i, row in enumerate(rows) if row.startswith("201,1,1,"))
            rows.insert(first + 1, "221,1,1,1.5,0.5,,,,C1,C2,,,")
            raw = "\r\n".join(rows).encode("shift_jis")
        draft, = session.scan(self.db, REGISTRY, {"patient_id": self.pid, "scan_id": None,
                              "symbols": [(raw, None)], "unreadable": 0},
                              actor=self.actor, staff_id=self.actor, allowed=None)["drafts"]
        return draft

    def request(self, name="paper", *, timed=False, row_ids=(1,), excluded=(), **changes):
        draft = self.scan(name, timed=timed)
        record = draft["record"]
        values = {k: record[k] for k in ("issued_on", "institution", "department", "prescriber")}
        lines = [{**deepcopy(record["lines"][pos - 1]), "rp_no": i} if pos else
                 line("合成薬B錠５ｍｇ", i, drug_code="690000002", days=7) for i, pos in enumerate(row_ids, 1)]
        return {"values": {**values, "patient_id": self.pid, "lines": lines, **changes},
                "read": {"id": draft["read_id"], "row_ids": list(row_ids), "excluded": list(excluded)}}

    def write(self, op, body):
        return pharmacy_api.write(self.db, "prescription." + op, body, actor=self.actor, staff_id=self.actor,
                                  registry=REGISTRY, allowed=None)

    def save(self, body, **approval):
        if not approval:
            approval = {"expected_digest": self.write("preview", body)["digest"]}
        key = f"{int(time.time() * 1000)}-aaaaaaaa-bbbb-4ccc-8ddd-{time.monotonic_ns() % 10 ** 12:012d}"
        return self.write("update" if "id" in body else "create",
                          {**body, **approval, "request_key": key})["record"]

    def history(self, key):
        record, = pharmacy_api.read(self.db, "prescriptions", {"patient": str(self.pid), "id": str(key),
                                    "actor": str(self.actor)}, registry=REGISTRY, allowed=None,
                                    actor_context={"staff_id": self.actor, "resident": True,
                                                   "auth_method": "session"})["items"]
        return record

    def test_schedule_preview_checks_each_drug_of_an_untranscribed_paper_rp(self):
        for text in ("3,隔日", "5,月水金", "5,1/20で中止"):
            with self.subTest(supplement=text):
                self._check_untranscribed_paper_rp(text)

    def _check_untranscribed_paper_rp(self, text):
        seed = self.cases["repeated_paper"]
        (raw, _), = seed.symbols
        modified = raw.replace(b"201,1,1,", f"181,1,1,{text},,\r\n201,1,1,".encode("shift_jis"))
        self.cases["alternate"] = replace(seed, symbols=((modified, None),))
        body = self.request("alternate", row_ids=(1, 2, 3), prescription_kind="regular", prep_groups=[], mixes=[])
        for row, rp in zip(body["values"]["lines"], [1, 1, 2], strict=True):
            row.update(rp_no=rp, started_on="2026-12-18")
        body["schedule_preview"] = {"operation": {"kind": "days", "targets": {"positions": [3]}},
                                    "changes": [{"position": 3, "days": 28}]}
        original, count = deepcopy(body), self.db.total_changes
        a, b, other = self.write("preview", body)["schedule_preview"]["lines"]
        for held in (a, b):
            self.assertEqual(held["before"]["status"], "unresolved")
            self.assertIsNone(held["after"]["planned_doses"])
        self.assertEqual((other["before"]["planned_doses"], other["after"]["planned_doses"]), (7, 28))
        self.assertEqual((body, self.db.total_changes), (original, count))

    def test_r04_three_refills_keep_one_prescription_and_one_order(self):
        body = self.request("refill")
        preview = self.write("preview", body)
        counts = preview["three_layer"]["workflow"]["projected_counts"]
        self.assertEqual((counts["prescriptions"], counts["orders"]), (1, 1))
        saved = self.save(body, expected_digest=preview["digest"])
        for view in (preview, self.history(saved["prescription_id"])):
            for layer in ("paper_origin", "registered"):
                header = view["three_layer"]["layers"][layer]["header"]
                self.assertEqual(header["refill_count"], 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0], 1)

    def test_legacy_projection_blocks_a_rescan_without_identifying_an_edition(self):
        pending = self.request("refill")
        parsed = jahis.parse_rx(self.cases["legacy"].symbols[0][0])
        held = {"read_key": origin.legacy_key("legacy"), "source_kind": "rx", "source_version": "11",
                "dispensed_on": None, "source_issued_on": origin.ISSUED, "terms": {"row_ids": [1]},
                "paper_origin": paper.extract_paper_origin(parsed)}
        values = self.request("legacy")["values"]
        digest = prescriptions.draft(self.db, values, read=held)["digest"]
        with transaction(self.db):
            saved = prescriptions.create_tx(self.db, values, actor=self.actor, read=held, expected_digest=digest)
            dispensing.from_registration_tx(self.db, saved, self.actor)
        self.assertEqual(saved["paper_origin"]["refill_count"], 2)
        for name in ("legacy", "refill", "expiry"):
            draft = self.scan(name)
            self.assertEqual(draft["blocked"], "legacy_review")
            for field in ("record", "duplicate", "read_id"):
                self.assertIsNone(draft[field])
            self.assertFalse({"registered_version", "scanned_fill", "fill", "paper_conflict"} & draft.keys())
        # 先に撮影していた別の下書きにも、別受付の選択で旧キーの二重登録を許さない。
        choice = separate_decision(self.write("preview", pending))
        with self.assertRaisesRegex(Conflict, "^read_registered$"):
            self.save(pending, **choice)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 1)

    def test_expected_dates_recheck_the_same_patient_and_previous_edition_before_copying(self):
        body = self.request("refill", received_at="2026-12-17T09:00")
        body["values"]["lines"][0]["started_on"] = origin.ISSUED
        saved = self.save(body)
        other = patient(self.db, self.actor)["patient_id"]
        homecare_links.link(self.db, self.pid, 11, actor=self.actor)
        homecare_links.link(self.db, other, 12, actor=self.actor)
        prescriptions.create(self.db, {**body["values"], "patient_id": other}, actor=self.actor)

        def projected(today, allowed, name):
            with patch.object(pharmacy_api.visits, "site_today", return_value=today):
                data = pharmacy_api.read(self.db, "expected-overdue", {}, registry=REGISTRY, allowed=allowed)
            return {row["patient_id"]: row["source"] for row in data["overdue"][name]}

        def previous():
            item, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                       registry=REGISTRY, allowed={11})["previous"]
            return item

        both = projected("2026-12-26", None, "upcoming")
        self.assertEqual(set(both), {self.pid, other})
        source = both[self.pid]
        self.assertEqual(projected("2026-12-26", {11}, "upcoming"), {self.pid: source})
        self.assertEqual(projected("2027-01-02", {12}, "past_by_source"), {other: both[other]})
        full = previous()
        for key in ("patient_id", "prescription_id", "version", "effective_source_id"):
            self.assertEqual(source[key], full[key])
        self.assertEqual(source["fill_basis"], {"revision": full["fill_basis"]["revision"], "same_day_count": 0,
                                               "paper": full["fill_basis"]["paper"]})
        self.assertEqual(source["fill_basis"]["paper"]["refill_count"], 3)
        receipt = pharmacy_api.write(self.db, "receipt.record", {"values": {"patient_id": self.pid, "channel": "fax",
                                     "received_at": "2026-12-17T09:00"}}, actor=self.actor)["record"]
        pharmacy_api.write(self.db, "receipt.link", {"id": receipt["receipt_id"], "expected_version": receipt["version"],
                           "prescription": saved["prescription_id"]}, actor=self.actor)
        later = projected("2027-01-02", {11}, "past_by_source")[self.pid]
        self.assertEqual(later["version"], source["version"])
        self.assertNotEqual(later["fill_basis"]["revision"], source["fill_basis"]["revision"])
        self.assertEqual(later["fill_basis"]["revision"], previous()["fill_basis"]["revision"])

    def test_reception_keeps_the_longest_course_and_offers_the_latest_do_from_the_same_source(self):
        values = {"patient_id": self.pid, "institution": "合成医院", "department": "内科", "issued_on": "2026-12-01",
                  "lines": [line("合成薬A錠５ｍｇ", days=28, started_on="2026-12-01")]}
        first = prescriptions.create(self.db, values, actor=self.actor)
        last = create_separate(self.db, {**values, "lines": [line("合成薬A錠５ｍｇ", days=7, started_on="2026-12-01")]},
                               actor=self.actor)
        prescriptions.create(self.db, {**values, "department": "外科"}, actor=self.actor)
        prescriptions.create(self.db, {**values, "patient_id": patient(self.db, self.actor)["patient_id"]}, actor=self.actor)

        def check(today, name):
            with patch.object(pharmacy_api.visits, "site_today", return_value=today):
                rows = pharmacy_api.read(self.db, "expected-overdue", {}, registry=REGISTRY)["overdue"][name]
            row, = [item for item in rows if "previous" in item]
            self.assertEqual(row["patient_id"], self.pid)
            self.assertEqual(row["expected"], "2026-12-29")
            self.assertEqual(row["basis"]["prescription_id"], first["prescription_id"])
            self.assertEqual(row["source"]["prescription_id"], first["prescription_id"])
            choices = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                         registry=REGISTRY)["previous"]
            choice, = [item for item in choices if item["department"] == "内科"]
            target = row["previous"]
            self.assertEqual(target["prescription_id"], last["prescription_id"])
            for key in ("patient_id", "prescription_id", "version", "effective_source_id", "issued_on"):
                self.assertEqual(target[key], choice[key])
            self.assertEqual(target["fill_basis"]["revision"], choice["fill_basis"]["revision"])
            self.assertNotIn("doses", target["fill_basis"])

        check("2026-12-26", "upcoming")
        check("2027-01-03", "past_by_source")

    def test_unreadable_temporary_course_does_not_hide_other_forecasts_or_offer_a_partial_copy(self):
        other = patient(self.db, self.actor)["patient_id"]
        values = {"institution": "合成医院", "issued_on": "2026-12-01",
                  "lines": [line("合成薬A錠５ｍｇ", days=28, started_on="2026-12-01")]}
        regular = {pid: prescriptions.create(self.db, {**values, "patient_id": pid}, actor=self.actor)
                   for pid in (self.pid, other)}
        later = prescriptions.create(self.db, {**values, "issued_on": "2026-12-12", "patient_id": self.pid,
                                     "prescription_kind": "temporary", "lines": [line("合成薬A錠５ｍｇ", days=2),
                                     line("合成薬B錠５ｍｇ", 2, drug_code="690000002", days=3)]}, actor=self.actor)
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_lines SET timings='[' WHERE prescription_id=? AND position=2",
                            (later["prescription_id"],))
        changes = self.db.total_changes
        for today, name in (("2026-12-26", "upcoming"), ("2027-01-03", "past_by_source")):
            with patch.object(pharmacy_api.visits, "site_today", return_value=today):
                rows = pharmacy_api.read(self.db, "expected-overdue", {}, registry=REGISTRY)["overdue"][name]
            forecasts = {row["patient_id"]: row for row in rows}
            self.assertEqual(set(forecasts), {self.pid, other})
            for pid, row in forecasts.items():
                self.assertEqual(row["expected"], "2026-12-29")
                self.assertEqual(row["source"]["prescription_id"], regular[pid]["prescription_id"])
            self.assertEqual(forecasts[other]["source"]["patient_id"], other)
            self.assertNotIn("previous", forecasts[self.pid])
            self.assertNotIn("patient_id", forecasts[self.pid]["source"])
            self.assertEqual(forecasts[self.pid]["previous_omitted"], "latest")
        for pid in (self.pid, other):
            key = regular[pid]["prescription_id"]
            data = pharmacy_api.read(self.db, "prescriptions", {"patient": pid, "id": key, "previous": "1"},
                                     registry=REGISTRY)
            self.assertEqual([item["prescription_id"] for item in data["previous"]], [] if pid == self.pid else [key])
        self.assertEqual(self.db.total_changes, changes)

    def test_unknown_timing_cannot_be_dropped_from_a_previous_do_even_after_preview(self):
        values = {"patient_id": self.pid, "institution": "合成医院", "issued_on": "2026-12-01",
                  "lines": [line("合成薬A錠５ｍｇ", days=28, started_on="2026-12-01")]}
        regular = prescriptions.create(self.db, values, actor=self.actor)
        latest = prescriptions.create(self.db, {**values, "issued_on": "2026-12-12", "prescription_kind": "temporary",
                                      "lines": [line("合成薬A錠５ｍｇ", days=2, timings=["morning"])]}, actor=self.actor)
        key = latest["prescription_id"]
        copy = {**values, "issued_on": "2026-12-31", "copied_from": key, "lines": latest["lines"],
                "prep_groups": [], "mixes": []}
        checks = {"expected_source_version": latest["version"], "expected_previous_key": f"source:{latest['source_id']}"}
        shown = prescriptions.draft(self.db, copy, **checks)
        for timings in (["morning", "BAD"], ["morning", None], ["morning", {}], ["morning", "morning"]):
            with self.subTest(timings=timings):
                with transaction(self.db):
                    self.db.execute("UPDATE pharmacy_prescription_lines SET timings=? WHERE prescription_id=?",
                                    (json.dumps(timings), key))
                with patch.object(pharmacy_api.visits, "site_today", return_value="2026-12-26"):
                    row, = pharmacy_api.read(self.db, "expected-overdue", {}, registry=REGISTRY)["overdue"]["upcoming"]
                self.assertEqual(row["expected"], "2026-12-29")
                self.assertEqual(row["source"]["prescription_id"], regular["prescription_id"])
                self.assertNotIn("patient_id", row["source"])
                self.assertNotIn("previous", row)
                self.assertEqual(row["previous_omitted"], "latest")
                data = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "id": key, "previous": "1"},
                                         registry=REGISTRY)
                self.assertEqual(data["previous"], [])
                self.assertEqual(data["previous_omitted"], "latest")
                with self.assertRaisesRegex(Conflict, "^version_conflict$"):
                    prescriptions.draft(self.db, copy, **checks)
                with self.assertRaisesRegex(Conflict, "^version_conflict$"):
                    prescriptions.create(self.db, copy, actor=self.actor, expected_digest=shown["digest"], **checks)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 2)

    def test_unreadable_group_timing_blocks_the_whole_previous_do_but_keeps_history_and_forecast(self):
        values = {"patient_id": self.pid, "institution": "合成医院", "issued_on": "2026-12-01",
                  "lines": [line("合成薬A錠５ｍｇ", days=28, started_on="2026-12-01")]}
        regular = prescriptions.create(self.db, values, actor=self.actor)
        latest = prescriptions.create(self.db, {**values, "issued_on": "2026-12-12", "prescription_kind": "temporary",
                                      "lines": [line("合成薬A錠５ｍｇ", days=2)], "prep_groups": [
                                          {"group_no": 1, "kind": "crush", "positions": [1], "timings": []},
                                          {"group_no": 2, "kind": "separate", "positions": [1], "timings": ["morning"]},
                                      ]}, actor=self.actor)
        key = latest["prescription_id"]
        copy = {"values": {**values, "issued_on": "2026-12-31", "copied_from": key, "lines": latest["lines"],
                           "prep_groups": latest["prep_groups"], "mixes": []},
                "expected_source_version": latest["version"], "expected_previous_key": f"source:{latest['source_id']}"}
        shown = self.write("preview", copy)
        self.assertEqual(shown["prep_groups"], latest["prep_groups"])
        for raw in ('["morning","BAD"]', '["morning",null]', '["morning",{}]', '["morning","morning"]', '['):
            with self.subTest(raw=raw):
                with transaction(self.db):
                    self.db.execute("UPDATE pharmacy_prescription_prep_groups SET timings=? "
                                    "WHERE prescription_id=? AND group_no=2", (raw, key))
                with patch.object(pharmacy_api.visits, "site_today", return_value="2026-12-26"):
                    row, = pharmacy_api.read(self.db, "expected-overdue", {}, registry=REGISTRY)["overdue"]["upcoming"]
                self.assertEqual(row["source"]["prescription_id"], regular["prescription_id"])
                self.assertNotIn("patient_id", row["source"])
                self.assertNotIn("previous", row)
                self.assertEqual(row["previous_omitted"], "latest")
                result = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                           registry=REGISTRY)
                self.assertEqual(result["previous"], [])
                self.assertEqual(result["previous_omitted"], "latest")
                damaged, prior = result["items"]
                self.assertEqual(damaged["unreadable_targets"], ["prep_groups.2.timings"])
                self.assertEqual(damaged["prep_groups"], [])
                self.assertEqual(damaged["lines"], latest["lines"])
                self.assertNotIn("unreadable_targets", prior)
                with self.assertRaises(InvalidFields) as preview:
                    self.write("preview", copy)
                with self.assertRaises(InvalidFields) as save:
                    self.save(copy, expected_digest=shown["digest"])
                for error in (preview.exception, save.exception):
                    self.assertEqual(error.fields, ["prep_groups.2.timings"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 2)

    def _split_case(self, *extra, first=None):
        case = self.cases["paper"]
        (data, _), = case.symbols
        rows = data.decode("shift_jis").split("\r\n")
        start = next(i for i, row in enumerate(rows) if row.startswith("82,"))
        rp = next(i for i, row in enumerate(rows) if row.startswith("101,"))
        first = first or ["101,1,1,,28", "102,1,14,28", *rows[rp+1:-1]]
        raw = _raw([*rows[:start], "63,2,1", *first, *extra])
        self.cases["split"] = replace(case, symbols=((raw, None),))

    def test_rescan_keeps_scanned_split_separate_from_correction_and_registered_days(self):
        self._split_case()
        saved = self.save(self.request("split"))
        key = saved["prescription_id"]
        for version, current in ((1, 14), (2, 8)):
            snap = deepcopy(saved["paper_origin"])
            snap["lines"][0]["split_current"] = current
            revised = {"lines": [{**saved["lines"][0], "days": 7}], "prep_groups": [], "mixes": [], "paper_origin": snap}
            saved = self.save({"id": key, "expected_version": version, "values": revised})
            again = self.scan("split")
            assert again["blocked"] == "already_registered" and again["duplicate"]["prescription_id"] == key
            assert again["registered_version"] == saved["version"] == version + 1
            if version == 1:
                assert again["fill"]["version"] == 1 and "original" not in again["fill"]
            previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                          registry=REGISTRY)["previous"]
            assert again["fill"] == previous["fill_basis"]["paper"]
            assert again["scanned_fill"]["portions"][0]["current"] == 14
            assert again["fill"]["portions"][0]["current"] == current
            assert again["fill"]["registered"] == [{"position": 1, "days": 7, "times": None}]
            assert self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1

    def test_cancelled_split_does_not_supply_a_current_amount_from_the_original_line(self):
        self._split_case()
        saved = self.save(self.request("split"))
        key = saved["prescription_id"]
        revised = {**saved["paper_origin"], "split": None}
        self.save({"id": key, "expected_version": 1, "values": {"paper_origin": revised}})
        layers = self.history(key)["three_layer"]["layers"]
        self.assertEqual(layers["paper_origin"]["lines"][0]["split_current"], 14)
        registered, = layers["registered"]["lines"]
        self.assertEqual((registered["days"], registered["split_current"], registered["split_total"]), (14, None, None))
        again = self.scan("split")
        self.assertEqual(again["fill"]["kind"], "ordinary")
        self.assertEqual(again["fill"]["portions"], [])
        self.assertEqual(again["fill"]["original"]["portions"], again["scanned_fill"]["portions"])
        self.assertEqual(again["fill"]["registered"], [{"position": 1, "days": 14, "times": None}])

    def _two_split_products(self, *extra, second_usage=origin.USAGE, second_drug="2,690000012,合成後発錠５ｍｇ"):
        self._split_case("281,1,1,1,3,後発品変更不可,", "101,2,1,,20", "102,2,10,20", f"111,2,1,,{second_usage},2",
                         f"201,2,1,1,{second_drug},2,1,錠", *extra)

    def _reject_paper_assignment(self, body, digest, field="paper_origin"):
        with self.assertRaises(InvalidFields) as preview:
            self.write("preview", body)
        with self.assertRaises(InvalidFields) as save:
            self.save(body, expected_digest=digest)
        for error in (preview.exception, save.exception):
            self.assertEqual(error.fields, [field])

    def _assert_reordered_split(self, shown, key):
        for record in (shown, self.history(key)):
            rows = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual([(r["drug_code"], r["origin_position"], r["split_current"], r["change_restrictions"])
                              for r in rows], [("690000012", 2, 10, []), ("690000011", 1, 14, ["generic_prohibited"])])
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([r["original"] for r in previous["fill_basis"]["doses"]], [2, 1])

    def test_initial_qr_registration_checks_reordered_products_before_binding_split_and_restrictions(self):
        self._two_split_products()
        correct = self.request("split", row_ids=(2, 1))
        shown = self.write("preview", correct)
        stale = deepcopy(correct)
        stale["read"]["row_ids"] = [1, 2]
        for days in ((10, 14), (9, 12)):
            with self.subTest(days=days):
                for row, n in zip(stale["values"]["lines"], days, strict=True):
                    row["days"] = n
                self._reject_paper_assignment(stale, shown["digest"])
        for table in ("pharmacy_prescriptions", "pharmacy_paper_prescriptions", "pharmacy_dispensing_orders"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        saved = self.save(correct, expected_digest=shown["digest"])
        self._assert_reordered_split(shown, saved["prescription_id"])

    def _check_second_product_only(self, correct, *, code="690000012"):
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        wrong["read"].update(row_ids=[1], excluded=[2])
        for days in (10, 9):
            with self.subTest(days=days):
                wrong["values"]["lines"][0]["days"] = days
                self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        for record in (shown, self.history(saved["prescription_id"])):
            layer = record["three_layer"]["layers"]["registered"]
            self.assertEqual(layer["trace"], {"row_ids": [2], "excluded": [1]})
            row, = layer["lines"]
            self.assertEqual((row["drug_code"], row["origin_position"], row["days"], row["split_current"],
                              row["split_total"], row["change_restrictions"]), (code, 2, 10, 10, 20, []))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([r["original"] for r in previous["fill_basis"]["doses"]], [2])
        portion, = previous["fill_basis"]["paper"]["portions"]
        self.assertEqual((portion["positions"], portion["current"]), ([2], 10))
        return saved

    def test_initial_qr_registration_cannot_give_an_excluded_product_another_rows_split(self):
        self._two_split_products()
        self._check_second_product_only(self.request("split", row_ids=(2,), excluded=(1,)))

    def test_yj_product_is_checked_even_when_excluded_without_overwriting_the_paper(self):
        self._two_split_products(second_drug="4,9990000F1001,合成後発錠５ｍｇ")
        with patch.object(session, "_candidate_lookup", return_value={"code": {"9990000F1001": _candidate("690000012")}}):
            correct = self.request("split", row_ids=(2,), excluded=(1,))
        # 確認・保存では検索結果を取り直せない。撮影時の製品と、現在の選択の両方を検証する。
        forged = deepcopy(correct)
        forged["read"].update(row_ids=[1], excluded=[2], paper_products=[None, None])
        self._reject_paper_assignment(forged, "0" * 64, "read")
        forged = deepcopy(correct)
        forged["values"]["lines"][0]["selection_digest"] = "0" * 64
        self._reject_paper_assignment(forged, "0" * 64, "lines.1.drug_name.selection")
        saved = self._check_second_product_only(correct)
        for record in (saved, self.history(saved["prescription_id"])):
            original = record["paper_origin"]["lines"][1]
            self.assertEqual((original["code_type"], original["code_system"], original["drug_code"]),
                             ("yj", "", "9990000F1001"))
            self.assertNotIn("paper_products", record["paper_origin"])
        again = self.scan("split")
        self.assertEqual(again["duplicate"]["prescription_id"], saved["prescription_id"])
        self.assertEqual([p["current"] for p in again["fill"]["portions"]], [10])

    def test_code_and_name_candidates_keep_strengths_and_dose_times_across_reorder_and_insertion(self):
        self._two_split_products("221,2,1,1.5,0.5,,,,C3,C4,,,", "101,3,1,,18", "102,3,9,18",
                                 f"111,3,1,,{origin.USAGE},2", "201,3,1,1,1,,合成後発錠１０ｍｇ,2,1,包",
                                 "211,3,1,2", "221,3,1,1.5,0.5,,,,C5,C6,,,", second_drug="3,9990000F1001,合成後発錠５ｍｇ")
        candidates = {"code": {"9990000F1001": _candidate("690000012")},
                      "name": {"合成後発錠１０ｍｇ": _candidate("690000014")}}
        with patch.object(session, "_candidate_lookup", return_value=candidates):
            correct = self.request("split", timed=True, row_ids=(3, None, 2), excluded=(1,))
        shown = self.write("preview", correct)
        for ids, excluded in (([2, None, 3], [1]), ([1, None, 2], [3]), ([3, None, 1], [2])):
            with self.subTest(ids=ids):
                wrong = deepcopy(correct)
                wrong["read"].update(row_ids=ids, excluded=excluded)
                wrong["values"]["lines"][0]["days"] = 8
                self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        for record in (shown, self.history(saved["prescription_id"])):
            rows = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((rows[0]["unit"], rows[0]["standard_unit"], rows[0]["conversion"]), ("包", "錠", "2"))
            self.assertEqual([(r["drug_code"], r["origin_position"], r["split_current"], r["portion_codes"])
                              for r in rows], [("690000014", 3, 9, ["C5", "C6"]), ("690000002", None, None, []),
                                               ("690000012", 2, 10, ["C3", "C4"])])

    def test_name_and_receipt_for_the_same_product_keep_their_different_courses(self):
        usage = "１日２回朝夕食前　服用"
        self._split_case("281,1,1,1,3,後発品変更不可,", "101,2,1,,28", "102,2,14,28", f"111,2,1,,{usage},2",
                         "201,2,1,1,6,999000001,合成先発錠５ｍｇ,2,1,錠")
        with patch.object(session, "_candidate_lookup", return_value={"name": {"合成先発錠５ｍｇ": _candidate("690000011")}}):
            correct = self.request("split", row_ids=(2,), excluded=(1,))
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        wrong["read"].update(row_ids=[1], excluded=[2])
        self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        row, = self.history(saved["prescription_id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((row["usage"], row["origin_position"], row["change_restrictions"]), (usage, 2, []))

    def _same_product_read(self, *, row_ids=(2,), excluded=(1,), days=10, mapped="1012010100000000"):
        if mapped:
            with transaction(self.db):
                mappings.remember_tx(self.db, "合成朝夕", mapped, actor=self.actor, expected_version=None)
        self._split_case("281,1,1,1,3,後発品変更不可,", "101,2,1,,28", f"102,2,{days},28", "111,2,1,,合成朝夕,",
                         "201,2,1,1,2,690000011,合成先発錠５ｍｇ,2.00,1,錠", "221,2,1,1.5,0.5,,,,C3,C4,,,",
                         first=["101,1,1,,28", "102,1,14,28", f"111,1,1,,{origin.USAGE},2",
                                "201,1,1,1,4,9990000F1001,合成先発錠５ｍｇ,2,1,錠"])
        with patch.object(session, "_candidate_lookup", return_value={"code": {"9990000F1001": _candidate("690000011")}}):
            return self.request("split", timed=True, row_ids=row_ids, excluded=excluded)

    def test_mapped_usage_stays_with_its_own_split_and_codes_even_after_the_mapping_is_removed(self):
        correct = self._same_product_read()
        row, = correct["values"]["lines"]
        self.assertEqual((row["usage"], row["direction"]["code"]), ("１日２回朝夕食前　服用", "1012010100000000"))
        shown = self.write("preview", correct)
        mapping = mappings.applicable(self.db, ["合成朝夕"])["合成朝夕"]
        mappings.remove(self.db, mapping["mapping_id"], expected_version=mapping["version"], actor=self.actor)
        # 同じ紙を撮り直して同じ用法を手入力しても、撮影時の照合条件が異なる。
        fresh = self._same_product_read(mapped=None)
        fresh["values"] = deepcopy(correct["values"])
        self.assertNotEqual(self.write("preview", fresh)["digest"], shown["digest"])
        with self.assertRaises(InvalidFields) as stale:
            self.save(fresh, expected_digest=shown["digest"])
        self.assertEqual(stale.exception.fields, ["expected_digest"])
        wrong = deepcopy(correct)
        wrong["read"].update(row_ids=[1], excluded=[2])
        for days in (10, 9, 14):
            with self.subTest(days=days):
                wrong["values"]["lines"][0]["days"] = days
                self._reject_paper_assignment(wrong, shown["digest"])
        forged = deepcopy(wrong)
        forged["read"]["paper_rows"] = []
        self._reject_paper_assignment(forged, shown["digest"], "read")
        saved = self.save(correct, expected_digest=shown["digest"])
        for record in (shown, self.history(saved["prescription_id"])):
            self.assertNotIn("paper_rows", json.dumps(record))
            self.assertEqual(record["paper_origin"]["lines"][1]["usage"], "合成朝夕")
            registered, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((registered["origin_position"], registered["usage"], registered["days"],
                              registered["split_current"], registered["change_restrictions"], registered["portion_codes"]),
                             (2, "１日２回朝夕食前　服用", 10, 10, [], ["C3", "C4"]))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        portion, = previous["fill_basis"]["paper"]["portions"]
        self.assertEqual((previous["fill_basis"]["doses"][0]["original"], portion["current"]), (2, 10))

    def test_reselecting_another_strength_does_not_erase_the_read_course(self):
        correct = self._same_product_read()
        code, item = _candidate("690000014")
        row, = correct["values"]["lines"]
        row.update(drug_code=code, drug_name=item["name"], days=9,
                   selection_digest=products.selection_digest("mhlw_medicine", code, item))
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        wrong["read"].update(row_ids=[1], excluded=[2])
        self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        registered, = self.history(saved["prescription_id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((registered["drug_code"], registered["origin_position"], registered["days"],
                          registered["split_current"], registered["portion_codes"]), (code, 2, 9, 10, ["C3", "C4"]))

    def test_mapped_usage_distinguishes_reordered_rows_with_edited_days_and_a_manual_addition(self):
        correct = self._same_product_read(row_ids=(2, None, 1), excluded=())
        rows = correct["values"]["lines"]
        rows[0].update(days=9, timings=["morning", "evening"], comment="合成訂正")
        rows[0]["dosage"].update(amount="２．００", portions=["1.50", "0.50"])
        rows[1] = {**deepcopy(rows[2]), "days": 3, "rp_no": 2}
        rows[2]["days"] = 12
        # 元の14日分に対して、3日分と12日分のどちらが手入力の追加か区別できない。
        self._reject_paper_assignment(correct, "0" * 64)
        rows[1]["usage"] = "１日２回朝夕食直後　服用"
        rows[1]["direction"]["code"] = "1012030300000000"
        shown = self.write("preview", correct)
        for ids in ([1, None, 2], [None, 2, 1]):
            with self.subTest(ids=ids):
                wrong = deepcopy(correct)
                wrong["read"]["row_ids"] = ids
                self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        actual = self.history(saved["prescription_id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual([(r["origin_position"], r["days"], r["split_current"], r["portion_codes"]) for r in actual],
                         [(2, 9, 10, ["C3", "C4"]), (None, 3, None, []), (1, 12, 14, ["C1", "C2"])])

    def test_indistinguishable_mapped_courses_cannot_choose_between_different_restrictions_and_codes(self):
        body = self._same_product_read(days=14, mapped="1012040400000000", row_ids=(2, 1), excluded=())
        self._reject_paper_assignment(body, "0" * 64)
        body["values"]["lines"].pop()
        for chosen, excluded in ((1, 2), (2, 1)):
            body["read"].update(row_ids=[chosen], excluded=[excluded])
            self._reject_paper_assignment(body, "0" * 64)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 0)

    def test_unresolved_usage_can_be_completed_by_hand_on_the_distinct_split(self):
        correct = self._same_product_read(mapped=None)
        row, = correct["values"]["lines"]
        self.assertEqual(row["usage"], "")
        row.update(usage=origin.USAGE)
        row["direction"]["code"] = "1012040400000000"
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        wrong["read"].update(row_ids=[1], excluded=[2])
        self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        self.assertEqual(saved["lines"][0]["portion_codes"], ["C3", "C4"])

    def _yj_pair(self, *, packets, row_ids, excluded, timed, resolved="4,9990000F1001,合成先発錠５ｍｇ", found=True):
        # 登録明細の先頭だけ原本のYJコードを直接入力する。原本の行順は固定しない。
        direct = row_ids[0]

        def rp(number):
            if number == direct:
                days, usage, unit, codes = 10, "１日２回朝夕食前　服用", "包" if packets else "錠", "C3,C4"
            else:
                days, usage, unit, codes = 14, origin.USAGE, "錠", "C1,C2"
            drug = "4,9990000F1001,合成先発錠５ｍｇ" if number == direct else resolved
            rows = [f"101,{number},1,,28", f"102,{number},{days},28", f"111,{number},1,,{usage},2",
                    f"201,{number},1,1,{drug},2,1,{unit}"]
            if timed:
                rows.append(f"221,{number},1,1.5,0.5,,,,{codes},,,")
            if number != direct:
                rows.append(f"281,{number},1,1,3,後発品変更不可,")
            return rows

        self._split_case(*rp(2), first=rp(1))
        candidates = {"code": {"9990000F1001": _candidate("690000011")}} if found else {}
        with patch.object(session, "_candidate_lookup", return_value=candidates):
            body = self.request("split", row_ids=row_ids, excluded=excluded)
        row = body["values"]["lines"][0]
        self.assertEqual(row["drug_code"], "" if packets or not found else "690000011")
        row.pop("selection_digest", None)
        row.update(code_system="yj", drug_code="9990000F1001", drug_name="合成先発錠５ｍｇ")
        return body

    def test_partly_resolved_yj_uses_the_same_product_for_both_units_and_both_row_orders(self):
        for kept, excluded in ((1, 2), (2, 1)):
            correct = self._yj_pair(packets=True, row_ids=(kept,), excluded=(excluded,), timed=True)
            row, = correct["values"]["lines"]
            for days in (9, 10):
                with self.subTest(kept=kept, days=days):
                    row["days"] = days
                    shown = self.write("preview", correct)
                    wrong = deepcopy(correct)
                    wrong["read"].update(row_ids=[excluded], excluded=[kept])
                    self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct)
        for record in (shown, self.history(saved["prescription_id"])):
            registered, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((registered["origin_position"], registered["unit"], registered["split_current"],
                              registered["change_restrictions"], registered["portion_codes"]), (2, "包", 10, [], ["C3", "C4"]))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([dose["original"] for dose in previous["fill_basis"]["doses"]], [2])

    def _keep_before_meals(self, saved, *, receipt="690000011"):
        trace = saved["paper_origin"]["trace"]
        (kept, direct), = [(pos, row) for pos, row in zip(trace["row_ids"], saved["lines"], strict=True)
                           if row["code_system"] == "yj"]
        row = {**direct, "rp_no": 1, "code_system": "mhlw_medicine", "drug_code": receipt, "days": 9}
        snapshot = {**saved["paper_origin"], "trace": {"row_ids": [kept], "excluded": [3 - kept]}}
        return {"id": saved["prescription_id"], "expected_version": saved["version"], "values": {
            "lines": [row], "prep_groups": [], "mixes": [], "paper_origin": snapshot}}

    def _check_yj_correction(self, resolved, *, kept=2, reorder=False):
        other = 3 - kept
        body = self._yj_pair(packets=False, row_ids=(kept, other), excluded=(), timed=False, resolved=resolved)
        partial = deepcopy(body)
        partial["values"]["lines"] = partial["values"]["lines"][:1]
        partial["values"]["lines"][0]["days"] = 9
        partial["read"].update(row_ids=[kept], excluded=[other])
        shown = self.write("preview", partial)
        partial["read"].update(row_ids=[other], excluded=[kept])
        self._reject_paper_assignment(partial, shown["digest"])

        saved = self.save(body)
        key = saved["prescription_id"]
        self.assertEqual([r["code_system"] for r in saved["lines"]], ["yj", "mhlw_medicine"])
        self.assertNotIn("price_links", json.dumps(saved))
        # 捨てた読取セッションや辞書の再検索、直前の原指示の版に依存しない。
        with (patch.object(session, "STORE", session.Store()),
              patch.object(session, "_candidate_lookup", side_effect=AssertionError)):
            if reorder:
                snapshot = {**saved["paper_origin"], "trace": {"row_ids": [other, kept], "excluded": []}}
                rows = [{**row, "rp_no": i} for i, row in enumerate(reversed(saved["lines"]), 1)]
                self.save({"id": key, "expected_version": 1, "values": {
                    "lines": rows, "prep_groups": [], "mixes": [], "paper_origin": snapshot}})
            edit = self._keep_before_meals(self.history(key))
            shown = self.write("preview", edit)
            wrong = deepcopy(edit)
            wrong["values"]["paper_origin"]["trace"] = {"row_ids": [other], "excluded": [kept]}
            self._reject_paper_assignment(wrong, shown["digest"])
            self.assertEqual(self.history(key)["version"], edit["expected_version"])
            self.save(edit, expected_digest=shown["digest"])
        for record in (shown, self.history(key)):
            self.assertNotIn("price_links", json.dumps(record))
            row, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((row["origin_position"], row["days"], row["split_current"], row["change_restrictions"]),
                             (kept, 9, 10, []))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        dose, = previous["fill_basis"]["doses"]
        portion, = previous["fill_basis"]["paper"]["portions"]
        self.assertEqual((dose["original"], dose["days"], portion["current"]), (kept, 9, 10))
        self.assertEqual(paper.original_paper_origin(self.db, key), saved["paper_origin"])

    def test_receipt_and_direct_yj_still_match_the_same_product_when_correcting_a_saved_edition(self):
        self._check_yj_correction("4,9990000F1001,合成先発錠５ｍｇ")

    def test_yj_with_maker_only_on_the_restricted_row_keeps_its_confirmed_product(self):
        self._check_yj_correction("4,9990000F1001,合成先発錠５ｍｇ「合成」")

    def test_digits_in_a_maker_do_not_change_the_verified_yj_strength(self):
        self._check_yj_correction("4,9990000F1001,合成先発錠５ｍｇ「合成１２」", kept=1, reorder=True)

    def test_original_receipt_and_direct_yj_use_the_read_product_even_after_reordering(self):
        self._check_yj_correction("2,690000011,合成先発錠５ｍｇ", kept=1, reorder=True)

    def _pending_pair(self, first, second, *, usage="１日２回朝夕食前　服用", unit="錠", row_ids=(2,), excluded=(1,)):
        self._split_case("281,1,1,1,3,後発品変更不可,", "101,2,1,,20", "102,2,10,20", f"111,2,1,,{usage},2",
                         f"201,2,1,1,{second},2,1,{unit}",
                         first=["101,1,1,,28", "102,1,14,28", f"111,1,1,,{origin.USAGE},2",
                                f"201,1,1,1,{first},2,1,{unit}"])
        return self.request("split", row_ids=row_ids, excluded=excluded)

    def test_same_hot_code_keeps_the_before_meals_split_when_only_the_excluded_name_resolves(self):
        name = "合成先発錠５ｍｇ"
        with patch.object(session, "_candidate_lookup", return_value={"name": {name: _candidate("690000011")}}):
            body = self._pending_pair(f"6,999000001,{name}", "6,999000001,合成先発５ｍｇ錠")
        row, = body["values"]["lines"]
        self.assertEqual(row["drug_code"], "")
        row.update(code_system="yj", drug_code="9990000F1001", drug_name=name)
        saved = self._check_second_product_only(body, code="9990000F1001")
        self.assertFalse(paper.load_price_links(self.db, saved["prescription_id"]))
        again = self.scan("split")
        self.assertEqual(again["duplicate"]["prescription_id"], saved["prescription_id"])
        portion, = again["fill"]["portions"]
        self.assertEqual((portion["positions"], portion["current"]), ([2], 10))

    def test_same_hot_code_still_checks_both_courses_after_registration_and_correction(self):
        name, other = "合成先発錠５ｍｇ", "合成先発５ｍｇ錠"
        with patch.object(session, "_candidate_lookup", return_value={"name": {name: _candidate("690000011")}}):
            body = self._pending_pair(f"6,999000001,{name}", f"6,999000001,{other}", row_ids=(1, 2), excluded=())
        first, second = body["values"]["lines"]
        self.assertEqual((first["drug_code"], second["drug_code"]), ("690000011", ""))
        second.update(code_system="yj", drug_code="9990000F1002", drug_name=other)
        saved = self.save(body)
        key = saved["prescription_id"]
        for version in (1, 2):
            # 訂正した紙の記載や登録した製品の違いで、読取時に共通だったコードを失わない。
            if version == 2:
                corrected = deepcopy(saved["paper_origin"])
                corrected["lines"][1]["drug_code"] = "999000002"
                saved = self.save({"id": key, "expected_version": 1, "values": {"paper_origin": corrected}})
            row = {**saved["lines"][1], "rp_no": 1, "drug_code": "9990000F1001", "drug_name": name}
            snap = {**saved["paper_origin"], "trace": {"row_ids": [2], "excluded": [1]}}
            edit = {"id": key, "expected_version": version, "values": {
                "lines": [row], "prep_groups": [], "mixes": [], "paper_origin": snap}}
            shown = self.write("preview", edit)
            wrong = deepcopy(edit)
            wrong["values"]["paper_origin"]["trace"] = {"row_ids": [1], "excluded": [2]}
            self._reject_paper_assignment(wrong, shown["digest"])
            self.assertEqual(self.history(key)["version"], version)
        self.save(edit, expected_digest=shown["digest"])
        registered, = self.history(key)["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((registered["origin_position"], registered["split_current"], registered["change_restrictions"]),
                         (2, 10, []))

    def _linked_split(self, row_ids, excluded, *, count=3, candidates=True, usage="１日２回朝夕食前　服用",
                      restrict_last=False):
        # 辞書があれば1・2は先発品、4行の例の3・4は後発品に決まる。2・3は共通のHOTコード。
        first, second = "合成先発錠５ｍｇ", "合成後発錠５ｍｇ"
        drugs = [f"2,690000011,{first}", f"6,999000001,{first}"]
        if count == 3:
            drugs.append("6,999000001,合成先発５ｍｇ錠")
        if count == 4:
            drugs.extend((f"6,999000001,{second}", f"6,999000002,{second}"))

        def rp(i, drug):
            days, text = (10, usage) if i == count else (14, origin.USAGE)
            rows = [f"101,{i},1,,{days * 2}", f"102,{i},{days},{days * 2}", f"111,{i},1,,{text},2",
                    f"201,{i},1,1,{drug},2,1,錠"]
            if (i == count) == restrict_last:
                rows.append(f"281,{i},1,1,3,後発品変更不可,")
            return rows

        self._split_case(*(row for i, drug in enumerate(drugs[1:], 2) for row in rp(i, drug)), first=rp(1, drugs[0]))
        names = {first: _candidate("690000011"), second: _candidate("690000012")} if candidates else {}
        with patch.object(session, "_candidate_lookup", return_value={"name": names}):
            body = self.request("split", row_ids=row_ids, excluded=excluded)
        last = body["values"]["lines"][row_ids.index(count)]
        last.pop("selection_digest", None)
        last.update(code_system="yj", drug_code="9990000F1002", drug_name="合成先発５ｍｇ錠")
        return body

    def test_excluded_row_connects_a_confirmed_receipt_to_another_rows_original_code(self):
        body = self._linked_split((3,), (1, 2))
        row, = body["values"]["lines"]
        row.update(drug_code="9990000F1001", drug_name="合成先発錠５ｍｇ")
        shown = self.write("preview", body)
        for kept in (1, 2):
            wrong = deepcopy(body)
            wrong["read"].update(row_ids=[kept], excluded=sorted({1, 2, 3} - {kept}))
            self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(body, expected_digest=shown["digest"])
        self.assertEqual(saved["paper_origin"]["trace"], {"row_ids": [3], "excluded": [1, 2]})

    def _linked_edit(self, saved, ids):
        paper_origin = saved["paper_origin"]
        by_id = dict(zip(paper_origin["trace"]["row_ids"], saved["lines"], strict=True))
        lines = [{**by_id[pos], "rp_no": i} for i, pos in enumerate(ids, 1)]
        excluded = [i for i in range(1, len(paper_origin["lines"]) + 1) if i not in ids]
        snap = {**paper_origin, "trace": {"row_ids": list(ids), "excluded": excluded}}
        return {"id": saved["prescription_id"], "expected_version": saved["version"], "values": {
            "lines": lines, "prep_groups": [], "mixes": [], "paper_origin": snap}}

    def _check_linked_edit(self, saved, *, days=10):
        key = saved["prescription_id"]
        kept = len(saved["paper_origin"]["lines"])
        edit = self._linked_edit(saved, [kept])
        edit["values"]["lines"][0].update(drug_code="9990000F1001", drug_name="合成先発錠５ｍｇ", days=days)
        # 読取セッションも辞書もない。第1版の原行と直前版の明細だけを参照する。
        with (patch.object(session, "STORE", session.Store()),
              patch.object(session, "_candidate_lookup", side_effect=AssertionError),
              patch.object(products, "_lookup", return_value={})):
            shown = self.write("preview", edit)
            wrong = self._linked_edit(saved, [1])
            wrong["values"]["lines"] = edit["values"]["lines"]
            self._reject_paper_assignment(wrong, shown["digest"])
            self.assertEqual(self.history(key)["version"], saved["version"])
            self.save(edit, expected_digest=shown["digest"])
        for record in (shown, self.history(key)):
            self.assertNotIn("read_products", json.dumps(record))
            row, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((row["origin_position"], row["days"], row["split_current"], row["change_restrictions"]),
                             (kept, days, 10, []))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        dose, = previous["fill_basis"]["doses"]
        self.assertEqual((dose["original"], dose["days"]), (kept, days))
        again = self.scan("split")
        self.assertEqual(again["fill"], previous["fill_basis"]["paper"])
        portion, = again["fill"]["portions"]
        self.assertEqual((portion["positions"], portion["current"]), ([kept], 10))

    def test_correction_after_excluding_the_link_between_a_receipt_and_a_hot_code(self):
        body = self._linked_split((1, 3), (2,))
        forged = deepcopy(body)
        forged["read"]["read_products"] = []
        self._reject_paper_assignment(forged, "0" * 64, "read")
        saved = self.save(body)
        forged = self._linked_edit(saved, [1, 3])
        forged["values"]["paper_origin"]["read_products"] = []
        self._reject_paper_assignment(forged, "0" * 64)
        self._check_linked_edit(saved)
        self.assertEqual(paper.original_paper_origin(self.db, saved["prescription_id"]), saved["paper_origin"])

    def test_correction_keeps_the_read_product_when_both_rows_were_registered_with_different_codes(self):
        self._check_linked_edit(self.save(self._linked_split((2, 1), (), count=2)), days=9)

    def test_unresolved_excluded_name_still_checks_the_other_row_with_the_same_hot_code(self):
        self._check_linked_edit(self.save(self._linked_split((3, 1), (2,), candidates=False)))

    def test_original_without_read_products_uses_its_excluded_codes_and_names_only_for_comparison(self):
        body = self._linked_split((1, 3), (2,))
        snap = self.write("preview", body)["paper_origin"]
        saved = prescriptions.create(self.db, body["values"], actor=self.actor)
        key = saved["prescription_id"]
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, snap)
        saved = self.history(key)
        correct = self._linked_edit(saved, [3])
        correct["values"]["lines"][0].update(drug_code="9990000F1001", drug_name="合成先発錠５ｍｇ")
        shown = self.write("preview", correct)
        wrong = self._linked_edit(saved, [1])
        wrong["values"]["lines"] = correct["values"]["lines"]
        self._reject_paper_assignment(wrong, shown["digest"])
        self.save(correct, expected_digest=shown["digest"])
        self.assertEqual(self.history(key)["paper_origin"]["trace"]["row_ids"], [3])

    def test_different_confirmed_products_with_the_same_name_and_usage_can_change_days(self):
        name = "合成先発錠５ｍｇ"
        item = {**_candidate("690000011")[1], "code": "690000015"}

        def lookup(codes):
            return {**origin.lookup(codes), **({"690000015": item} if "690000015" in codes else {})}

        with (patch.object(products, "_lookup", lookup),
              patch.object(session, "_candidate_lookup", return_value={"name": {name: ("690000015", item)}})):
            body = self._pending_pair(f"2,690000011,{name}", f"6,999000001,{name}",
                                      usage=origin.USAGE, row_ids=(1, 2), excluded=())
            saved = self.save(body)
        edit = self._linked_edit(saved, [2])
        edit["values"]["lines"][0]["days"] = 9
        after = self.save(edit)
        row, = self.history(after["prescription_id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((row["drug_code"], row["days"], row["split_current"], row["change_restrictions"]),
                         ("690000015", 9, 10, []))

    def test_one_excluded_makerless_name_does_not_join_different_products(self):
        name = "合成先発錠５ｍｇ"
        self._split_case("281,1,1,1,3,後発品変更不可,", "101,2,1,,28", "102,2,14,28",
                         f"111,2,1,,{origin.USAGE},2", f"201,2,1,1,1,,{name},2,1,錠",
                         "281,2,1,1,3,後発品変更不可,", "101,3,1,,20", "102,3,10,20",
                         f"111,3,1,,{origin.USAGE},2", f"201,3,1,1,4,9990000F1002,{name}「乙」,2,1,錠",
                         first=["101,1,1,,28", "102,1,14,28", f"111,1,1,,{origin.USAGE},2",
                                f"201,1,1,1,4,9990000F1001,{name}「甲」,2,1,錠"])
        body = self.request("split", row_ids=(3, 1), excluded=(2,))
        for row, code, maker in zip(body["values"]["lines"], ("9990000F1002", "9990000F1001"), ("乙", "甲"), strict=True):
            row.update(code_system="yj", drug_code=code, drug_name=f"{name}「{maker}」")
        edit = self._linked_edit(self.save(body), [3])
        edit["values"]["lines"][0]["days"] = 9
        saved = self.save(edit)
        self.assertEqual(saved["paper_origin"]["trace"]["row_ids"], [3])

    def test_two_excluded_rows_connect_different_hot_codes_through_their_read_products(self):
        self._check_linked_edit(self.save(self._linked_split((4, 1), (3, 2), count=4)))

    def test_two_unresolved_names_on_the_same_hot_code_still_connect_the_outer_rows(self):
        self._check_linked_edit(self.save(self._linked_split((1, 4), (2, 3), count=4, candidates=False)))

    def test_reordering_and_excluding_links_in_later_editions_preserves_the_first_edition(self):
        saved = self.save(self._linked_split((1, 2, 3, 4), (), count=4))
        for removed_id, ids in ((3, [4, 1, 2]), (2, [1, 4])):
            edit = self._linked_edit(saved, ids)
            # 訂正した紙の原コードや薬名からは、除外した2行を介する関係を復元できない。
            removed = edit["values"]["paper_origin"]["lines"][removed_id - 1]
            removed.update(drug_code=f"99900001{removed_id}", drug_name="合成別薬")
            saved = self.save(edit)
        self._check_linked_edit(saved, days=9)

    def test_product_reselection_does_not_prove_a_swapped_trace_after_an_intermediate_edition(self):
        body = self._linked_split((1, 3), (2,), restrict_last=True)
        _choose_receipt(body["values"]["lines"][0], "690000012")
        first = self.save(body)
        key = first["prescription_id"]
        edit = self._linked_edit(first, [1, 3])
        _choose_receipt(edit["values"]["lines"][1], "690000011")
        saved = self.save(edit)
        # 第1行の読取時の製品が、現在は第3行にだけある。どちらの行も用法・用量は変えていない。
        for ids in ([3, 1], [1, 3], [1], [3]):
            for insert in (True, False):
                with self.subTest(ids=ids, insert=insert):
                    correct = self._linked_edit(saved, ids)
                    values = correct["values"]
                    if insert:
                        values["lines"].append(line("合成薬B錠５ｍｇ", len(ids) + 1, drug_code="690000002", days=7))
                        values["paper_origin"]["trace"]["row_ids"].append(None)
                    shown = self.write("preview", correct)
                    wrong = deepcopy(correct)
                    trace = wrong["values"]["paper_origin"]["trace"]
                    trace["row_ids"] = [4 - pos if pos else None for pos in trace["row_ids"]]
                    trace["excluded"] = sorted(4 - pos for pos in trace["excluded"])
                    self._reject_paper_assignment(wrong, shown["digest"])
        self.assertEqual(self.history(key)["version"], 2)
        self.save(correct, expected_digest=shown["digest"])
        for record in (shown, self.history(key)):
            row, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((row["origin_position"], row["days"], row["split_current"], row["change_restrictions"]),
                             (3, 10, 10, ["generic_prohibited"]))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        dose, = previous["fill_basis"]["doses"]
        again = self.scan("split")
        self.assertEqual(again["fill"], previous["fill_basis"]["paper"])
        portion, = again["fill"]["portions"]
        self.assertEqual((dose["original"], dose["days"], portion["positions"], portion["current"]), (3, 10, [3], 10))
        self.assertEqual(paper.original_paper_origin(self.db, key), first["paper_origin"])

    def test_removed_course_still_uses_the_read_usage_after_its_mapping_and_paper_text_change(self):
        with transaction(self.db):
            mappings.remember_tx(self.db, "合成朝夕", "1012010100000000", actor=self.actor, expected_version=None)
        drug = "2,690000011,合成先発錠５ｍｇ"
        body = self._pending_pair(drug, drug, usage="合成朝夕", row_ids=(1,), excluded=(2,))
        first = self.save(body)
        mapping = mappings.applicable(self.db, ["合成朝夕"])["合成朝夕"]
        mappings.remove(self.db, mapping["mapping_id"], expected_version=mapping["version"], actor=self.actor)
        edited = self._linked_edit(first, [1])
        edited["values"]["paper_origin"]["lines"][1].update(usage=origin.USAGE, days=14)
        saved = self.save(edited)
        correct = self._linked_edit(saved, [1])
        correct["values"]["lines"][0]["days"] = 12
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        row, = wrong["values"]["lines"]
        row["usage"] = "１日２回朝夕食前　服用"
        row["direction"]["code"] = "1012010100000000"
        self._reject_paper_assignment(wrong, shown["digest"])
        forged = deepcopy(correct)
        forged["values"]["paper_origin"]["read_courses"] = []
        self._reject_paper_assignment(forged, shown["digest"])
        after = self.save(correct, expected_digest=shown["digest"])
        for view in (shown, after, self.history(first["prescription_id"])):
            self.assertNotIn("read_courses", json.dumps(view))
            self.assertEqual(view["lines"][0]["usage"], origin.USAGE)

    def test_old_paper_without_read_evidence_keeps_the_excluded_rows_course_across_corrections(self):
        body = self._linked_split((1, 3), (2,), restrict_last=True)
        snapshot = self.write("preview", body)["paper_origin"]
        snapshot.pop("trace")
        first = prescriptions.create(self.db, body["values"], actor=self.actor)
        key = first["prescription_id"]
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, snapshot)
        changed = deepcopy(snapshot)
        changed["lines"][1].update(drug_name="合成別薬", drug_code="999000009")
        changed["lines"][2].update(usage=origin.USAGE, days=14)
        saved = self.save({"id": key, "expected_version": 1, "values": {
            "lines": first["lines"][:1], "prep_groups": [], "mixes": [], "paper_origin": changed}})
        correct = {"id": key, "expected_version": 2, "values": {
            "lines": [{**saved["lines"][0], "days": 12}], "prep_groups": [], "mixes": [], "paper_origin": changed}}
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        before_meals = first["lines"][1]
        row, = wrong["values"]["lines"]
        row.update({k: before_meals[k] for k in ("usage", "direction", "days")})
        self._reject_paper_assignment(wrong, shown["digest"])
        self.assertEqual(self.save(correct, expected_digest=shown["digest"])["version"], 3)

    def test_ambiguous_days_cannot_decide_between_restrictions_across_an_excluded_row(self):
        saved = self.save(self._linked_split((3, 1), (2,), usage=origin.USAGE))
        for kept in (1, 3):
            edit = self._linked_edit(saved, [kept])
            edit["values"]["lines"][0].update(code_system="yj", drug_code="9990000F1001",
                                                drug_name="合成先発錠５ｍｇ", days=9)
            self._reject_paper_assignment(edit, "0" * 64)
        self.assertEqual(self.history(saved["prescription_id"])["version"], 1)

    def test_same_source_code_checks_both_courses_regardless_of_which_names_resolve(self):
        first, second = "合成先発錠５ｍｇ", "合成後発錠５ｍｇ"
        candidates = {first: _candidate("690000011"), second: _candidate("690000012")}
        for known in ((), (first,), (second,), (first, second)):
            with self.subTest(known=known):
                names = {name: candidates[name] for name in known}
                with patch.object(session, "_candidate_lookup", return_value={"name": names}):
                    body = self._pending_pair(f"6,999000001,{first}", f"6,999000001,{second}")
                row, = body["values"]["lines"]
                self.assertEqual(row["drug_code"], "690000012" if second in known else "")
                row.pop("selection_digest", None)
                row.update(code_system="yj", drug_code="9990000F1001", drug_name=first, days=9)
                shown = self.write("preview", body)
                body["read"].update(row_ids=[1], excluded=[2])
                self._reject_paper_assignment(body, shown["digest"])

    def test_same_hot_and_confirmed_product_allow_the_correct_course_and_edited_days(self):
        name = "合成後発錠５ｍｇ"
        with patch.object(session, "_candidate_lookup", return_value={"name": {name: _candidate("690000012")}}):
            body = self._pending_pair(f"6,999000001,{name}", f"6,999000001,{name}")
        row, = body["values"]["lines"]
        self.assertEqual(row["drug_code"], "690000012")
        row["days"] = 9
        shown = self.write("preview", body)
        wrong = deepcopy(body)
        wrong["read"].update(row_ids=[1], excluded=[2])
        self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(body, expected_digest=shown["digest"])
        registered, = self.history(saved["prescription_id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((registered["days"], registered["split_current"], registered["change_restrictions"]),
                         (9, 10, []))

    def test_unresolved_price_code_cannot_take_an_excluded_rows_split_or_restriction(self):
        price = "3,9990000F1001,合成後発錠５ｍｇ"
        body = self._pending_pair(price, price)
        row, = body["values"]["lines"]
        self.assertEqual(row["drug_code"], "")
        _choose_receipt(row, "690000012")
        saved = self._check_second_product_only(body)
        self.assertFalse(paper.load_price_links(self.db, saved["prescription_id"]))
        self.assertEqual([(r["code_type"], r["drug_code"]) for r in saved["paper_origin"]["lines"]],
                         [("mhlw", "9990000F1001")] * 2)

    def test_unresolved_original_code_or_compatible_names_trigger_the_same_course_check(self):
        price = "3,9990000F1001,合成先発錠５ｍｇ"
        for first, second in (("3,9990000F1001,合成別表記", price), (price, "4,9990000F1001,合成先発錠５ｍｇ"),
                              ("1,,合成先発錠5mg", "6,999000001,合成先発錠５ｍｇ")):
            with self.subTest(first=first):
                body = self._pending_pair(first, second)
                row, = body["values"]["lines"]
                _choose_receipt(row, "690000011")
                row["days"] = 9
                shown = self.write("preview", body)
                body["read"].update(row_ids=[1], excluded=[2])
                self._reject_paper_assignment(body, shown["digest"])
        # 薬名も用法も同じで、日数を両方の原行と異なる値にすると、変更不可の有無を決められない。
        body = self._pending_pair(price, price, usage=origin.USAGE)
        row, = body["values"]["lines"]
        _choose_receipt(row, "690000011")
        row["days"] = 9
        for kept in (1, 2):
            body["read"].update(row_ids=[kept], excluded=[3 - kept])
            self._reject_paper_assignment(body, "0" * 64)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 0)

    def test_blank_receipt_name_checks_the_read_name_without_confirming_an_unresolved_yj(self):
        body = self._yj_pair(packets=False, row_ids=(2, 1), excluded=(), timed=False, resolved="2,690000011,", found=False)
        partial = deepcopy(body)
        row = partial["values"]["lines"][0]
        row["days"] = 9
        partial["values"]["lines"] = [row]
        # 辞書名だけでは除外した薬のレセプトコードを使えない。YJの直接入力と別規格の選び直しは可能。
        for code in (None, "690000014", "690000011"):
            if code:
                _choose_receipt(row, code)
            partial["read"].update(row_ids=[2], excluded=[1])
            if code == "690000011":
                self._reject_paper_assignment(partial, "0" * 64)
            else:
                self.write("preview", partial)
            partial["read"].update(row_ids=[1], excluded=[2])
            self._reject_paper_assignment(partial, "0" * 64)
        saved = self.save(body)
        self.assertEqual(saved["paper_origin"]["lines"][0]["drug_name"], "")
        edit = self._keep_before_meals(saved)
        self._reject_paper_assignment(edit, "0" * 64)
        wrong = deepcopy(edit)
        wrong["values"]["paper_origin"]["trace"] = {"row_ids": [1], "excluded": [2]}
        self._reject_paper_assignment(wrong, "0" * 64)
        edit["values"]["lines"][0].update(code_system="yj", drug_code="9990000F1001")
        shown = self.write("preview", edit)
        self.save(edit, expected_digest=shown["digest"])
        for result in (shown, self.history(saved["prescription_id"])):
            registered, = result["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((registered["origin_position"], registered["days"], registered["split_current"],
                              registered["change_restrictions"]), (2, 9, 10, []))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([p["current"] for p in previous["fill_basis"]["paper"]["portions"]], [10])

    def test_blank_receipt_name_keeps_the_confirmed_yj_after_reordering(self):
        with patch.object(session, "_candidate_lookup", return_value={"code": {"9990000F1001": _candidate("690000011")}}):
            body = self._pending_pair("2,690000011,", "4,9990000F1001,合成先発錠５ｍｇ")
        row, = body["values"]["lines"]
        self.assertEqual(row["drug_code"], "690000011")
        row["days"] = 9
        shown = self.write("preview", body)
        body["read"].update(row_ids=[1], excluded=[2])
        self._reject_paper_assignment(body, shown["digest"])
        self._check_yj_correction("2,690000011,", reorder=True)

    def test_reselecting_a_product_while_dropping_another_checks_both_courses(self):
        for code in ("690000011", "690000014"):
            with self.subTest(code=code):
                body = self._pending_pair("2,690000012,", "3,9990000F1001,合成先発錠５ｍｇ")
                row, = body["values"]["lines"]
                _choose_receipt(row, code)
                row["days"] = 9
                shown = self.write("preview", body)
                body["read"].update(row_ids=[1], excluded=[2])
                self._reject_paper_assignment(body, shown["digest"])

    def test_distinct_drugs_with_the_same_course_are_not_all_grouped_as_unknown(self):
        price = "3,9990000F1001,合成先発錠５ｍｇ"
        for first, second, unit in (("3,9990000F1002,合成後発錠５ｍｇ", price, "錠"), ("2,690000012,", price, "錠"),
                                    ("2,690000012,", price, "包"), ("2,690000012,", "6,690000012,合成先発錠５ｍｇ", "錠"),
                                    ("6,000000000,合成後発錠５ｍｇ", "6,000000000,合成先発錠５ｍｇ", "錠"),
                                    ("6,666660000,合成後発錠５ｍｇ", "6,666660000,合成先発錠５ｍｇ", "錠")):
            with self.subTest(first=first, second=second, unit=unit):
                body = self._pending_pair(first, second, usage=origin.USAGE, unit=unit)
                row, = body["values"]["lines"]
                row.update(code_system="yj", drug_code="9990000F1001", drug_name="合成先発錠５ｍｇ", days=9)
                shown = self.write("preview", body)
                registered, = shown["three_layer"]["layers"]["registered"]["lines"]
                self.assertEqual((registered["origin_position"], registered["split_current"],
                                  registered["change_restrictions"]), (2, 10, []))

    def test_reselection_keeps_a_distinct_unchanged_manual_line_with_the_same_course(self):
        self._split_case()
        body = self.request("split", row_ids=(1, None))
        rows = body["values"]["lines"]
        rows[1] = {**deepcopy(rows[0]), "rp_no": 2}
        _choose_receipt(rows[1], "690000012")
        saved = self.save(body)
        rows = deepcopy(saved["lines"])
        _choose_receipt(rows[0], "690000014")
        edit = {"id": saved["prescription_id"], "expected_version": 1, "values": {
            "lines": rows, "paper_origin": saved["paper_origin"], "prep_groups": [], "mixes": []}}
        after = self.save(edit)
        registered = self.history(edit["id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual(after["lines"][1], saved["lines"][1])
        self.assertEqual([(r["origin_position"], r["split_current"]) for r in registered], [(1, 14), (None, None)])

    def test_unconfirmed_price_code_cannot_borrow_a_receipt_by_name_or_by_client_claim(self):
        body = self._yj_pair(packets=False, row_ids=(2, 1), excluded=(), timed=False,
                             resolved="2,690000011,合成先発錠５ｍｇ", found=False)
        partial = deepcopy(body)
        direct, receipt = partial["values"]["lines"]
        direct.update({k: receipt[k] for k in ("code_system", "drug_code", "selection_digest")}, days=9)
        partial["values"]["lines"] = [direct]
        for kept in (1, 2):
            partial["read"].update(row_ids=[kept], excluded=[3 - kept])
            self._reject_paper_assignment(partial, "0" * 64)
        links = [["yj", "9990000F1001", "690000011", "合成先発錠５ｍｇ"]]
        forged = deepcopy(body)
        forged["read"]["price_links"] = links
        self._reject_paper_assignment(forged, "0" * 64, "read")
        saved = self.save(body)
        self.assertFalse(paper.load_price_links(self.db, saved["prescription_id"]))
        edit = self._keep_before_meals(saved)
        forged = deepcopy(edit)
        forged["values"]["paper_origin"]["price_links"] = links
        self._reject_paper_assignment(forged, "0" * 64)
        for kept in (1, 2):
            edit["values"]["paper_origin"]["trace"] = {"row_ids": [kept], "excluded": [3 - kept]}
            self._reject_paper_assignment(edit, "0" * 64)
        self.assertEqual(self.history(edit["id"])["version"], 1)

    def test_reselected_same_name_receipt_cannot_replace_the_read_code_link(self):
        alternative = {**_candidate("690000011")[1], "code": "690000015"}

        def lookup(codes):
            return {**origin.lookup(codes), **({"690000015": alternative} if "690000015" in codes else {})}

        with patch.object(products, "_lookup", lookup):
            body = self._yj_pair(packets=False, row_ids=(2, 1), excluded=(), timed=False)
            other = body["values"]["lines"][1]
            other.update(drug_code="690000015", selection_digest=products.selection_digest(
                "mhlw_medicine", "690000015", alternative))
            saved = self.save(body)
            edit = self._keep_before_meals(saved)
            shown = self.write("preview", edit)
            self._reject_paper_assignment(self._keep_before_meals(saved, receipt="690000015"), shown["digest"])
            self.save(edit, expected_digest=shown["digest"])
            row, = self.history(edit["id"])["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((row["drug_code"], row["origin_position"], row["split_current"]), ("690000011", 2, 10))

    def test_incompatible_makers_or_strengths_cannot_be_joined_via_a_makerless_name(self):
        body = self._yj_pair(packets=False, row_ids=(2, 1), excluded=(), timed=False,
                             resolved="4,9990000F1001,合成先発錠５ｍｇ「合成」")
        shown = self.write("preview", body)
        for name in ("合成先発錠５ｍｇ「見本」", "合成先発錠１０ｍｇ"):
            wrong = deepcopy(body)
            wrong["values"]["lines"][0]["drug_name"] = name
            self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(body, expected_digest=shown["digest"])
        edit = self._keep_before_meals(saved)
        shown = self.write("preview", edit)
        for name in ("合成先発錠５ｍｇ「見本」", "合成先発錠１０ｍｇ"):
            wrong = deepcopy(edit)
            wrong["values"]["lines"][0].update(code_system="yj", drug_code="9990000F1001", drug_name=name)
            self._reject_paper_assignment(wrong, shown["digest"])

    def test_reselected_strength_does_not_become_an_alias_of_the_paper_yj(self):
        body = self._yj_pair(packets=False, row_ids=(2, 1), excluded=(), timed=False)
        code, item = _candidate("690000014")
        body["values"]["lines"][1].update(drug_code=code, drug_name=item["name"],
                                           selection_digest=products.selection_digest("mhlw_medicine", code, item))
        saved = self.save(body)
        direct, other = saved["lines"]
        snapshot = {**saved["paper_origin"], "trace": {"row_ids": [1], "excluded": [2]}}
        edit = {"id": saved["prescription_id"], "expected_version": 1, "values": {
            "lines": [{**other, "rp_no": 1, "days": 12}], "prep_groups": [], "mixes": [], "paper_origin": snapshot}}
        shown = self.write("preview", edit)
        wrong = deepcopy(edit)
        wrong["values"]["lines"][0].update({k: direct[k] for k in ("drug_name", "drug_code", "code_system")})
        self._reject_paper_assignment(wrong, shown["digest"])
        after = self.save(edit, expected_digest=shown["digest"])
        self.assertEqual((after["lines"][0]["drug_code"], after["lines"][0]["days"]), (code, 12))

    def _complete_unresolved_dose(self, first, other, dose):
        def requests(days):
            self._split_case(first, "281,1,1,1,3,後発品変更不可,", "101,2,1,,28", f"102,2,{days},28",
                             f"111,2,1,,{origin.USAGE},2", "201,2,1,1,2,690000011,合成先発錠５ｍｇ,2,1,錠", other)
            correct = self.request("split", row_ids=(1,), excluded=(2,))
            row, = correct["values"]["lines"]
            row["dosage"].update(dose)
            wrong = deepcopy(correct)
            wrong["read"].update(row_ids=[2], excluded=[1])
            return correct, wrong

        # 補完後の明細はどちらの原行を指定しても同一。変更制限を任意の行に移せない。
        for body in requests(14):
            self._reject_paper_assignment(body, "0" * 64)
        correct, wrong = requests(10)
        shown = self.write("preview", correct)
        self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        for record in (shown, self.history(saved["prescription_id"])):
            registered, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((registered["origin_position"], registered["change_restrictions"]), (1, ["generic_prohibited"]))
        return saved

    def test_unparsed_241_does_not_identify_either_row_after_manual_completion(self):
        saved = self._complete_unresolved_dose("241,1,1,1錠,2", "241,2,1,1,2", {"single": "1"})
        self.assertEqual(saved["lines"][0]["dosage"]["single"], "1")
        self.assertEqual(saved["paper_origin"]["lines"][0]["single"], "1錠")

    def test_inconsistent_221_does_not_identify_either_row_after_correcting_the_sum(self):
        saved = self._complete_unresolved_dose("221,1,1,1.5,1.5,,,,C1,C2,,,", "221,2,1,1.5,0.5,,,,C3,C4,,,",
                                               {"amount": "2", "portions": ["1.5", "0.5"]})
        self.assertEqual(saved["lines"][0]["portion_codes"], ["C1", "C2"])
        self.assertEqual(saved["paper_origin"]["lines"][0]["portions"], ["1.5", "1.5"])

    def test_single_mapped_row_can_be_edited_but_not_move_221_to_another_time_of_day(self):
        with transaction(self.db):
            mappings.remember_tx(self.db, "合成朝夕", "1012010100000000", actor=self.actor, expected_version=None)
        self._split_case(first=["101,1,1,,28", "102,1,14,28", "111,1,1,,合成朝夕,2",
                                "201,1,1,1,2,690000011,合成先発錠５ｍｇ,2,1,錠"])
        correct = self.request("split", timed=True)
        row, = correct["values"]["lines"]
        row.update(usage=origin.USAGE, days=12)
        row["direction"]["code"] = "1012040400000000"
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        change, = wrong["values"]["lines"]
        change.update(usage="１日２回朝昼食後　服用")
        change["direction"]["code"] = "1012004400000000"
        self._reject_paper_assignment(wrong, shown["digest"], "lines.1.timings")
        saved = self.save(correct, expected_digest=shown["digest"])
        self.assertEqual((saved["lines"][0]["days"], saved["lines"][0]["portion_codes"]), (12, ["C1", "C2"]))

    def test_converted_units_and_calculated_totals_identify_the_same_products_different_doses(self):
        for form, usage, first, second, unit, coefficients, expected in (
            ("1", origin.USAGE, 14, 14, "ｇ", ("2.00", "3.00"), ("2", "g", "錠", "3")),
            ("3", "合成外用", 14, 10, "ｇ", None, ("20", "g", "", "")),
        ):
            with self.subTest(form=form):
                drug = "690000013,合成軟膏" if form == "3" else "690000011,合成先発錠５ｍｇ"

                def rp(number, current):
                    rows = [f"101,{number},{form},,28", f"102,{number},{current},28", f"111,{number},1,,{usage},",
                            f"201,{number},1,1,2,{drug},2.00,1,{unit}"]
                    if coefficients:
                        rows.append(f"211,{number},1,{coefficients[number - 1]}")
                    return rows

                self._split_case("281,1,1,1,3,後発品変更不可,", *rp(2, second), first=rp(1, first))
                correct = self.request("split", row_ids=(2,), excluded=(1,))
                row, = correct["values"]["lines"]
                if form == "3":
                    row["usage"] = usage
                    row["direction"]["code"] = "0X0XXXXXXXXX0000"
                shown = self.write("preview", correct)
                wrong = deepcopy(correct)
                wrong["read"].update(row_ids=[1], excluded=[2])
                self._reject_paper_assignment(wrong, shown["digest"])
                registered, = shown["three_layer"]["layers"]["registered"]["lines"]
                self.assertEqual((registered["amount"], registered["unit"], registered["standard_unit"],
                                  registered["conversion"]), expected)
                self.assertEqual((registered["origin_position"], registered["change_restrictions"]), (2, []))

    def test_unresolved_and_selected_yj_allow_reselection_but_never_move_the_direct_code(self):
        self._two_split_products(second_drug="4,9990000F1001,合成後発錠５ｍｇ")
        unresolved = self.request("split", row_ids=(2,), excluded=(1,))
        self.assertFalse(unresolved["values"]["lines"][0]["drug_code"])
        with patch.object(session, "_candidate_lookup", return_value={"code": {"9990000F1001": _candidate("690000012")}}):
            selected = self.request("split", row_ids=(2,), excluded=(1,))
        code, replacement = _candidate("690000014")
        for body in (unresolved, selected):
            direct = deepcopy(body)
            row, = direct["values"]["lines"]
            row.pop("selection_digest", None)
            row.update(code_system="yj", drug_code="9990000F1001", drug_name="合成後発錠５ｍｇ")
            shown = self.write("preview", direct)
            direct["read"].update(row_ids=[1], excluded=[2])
            self._reject_paper_assignment(direct, shown["digest"])
            body["values"]["lines"][0].update(code_system="mhlw_medicine", drug_code=code, drug_name=replacement["name"],
                                              selection_digest=products.selection_digest("mhlw_medicine", code, replacement))
        stale = self.write("preview", unresolved)
        shown = self.write("preview", selected)
        with self.assertRaises(InvalidFields) as error:
            self.save(selected, expected_digest=stale["digest"])
        self.assertEqual(error.exception.fields, ["expected_digest"])
        saved = self.save(selected, expected_digest=shown["digest"])
        row, = self.history(saved["prescription_id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((row["drug_code"], row["origin_position"], row["split_current"]), (code, 2, 10))

    def test_initial_qr_registration_checks_the_excluded_course_of_the_same_product(self):
        correct = self.request("repeated_paper", row_ids=(3,), excluded=(1, 2))
        shown = self.write("preview", correct)
        wrong = deepcopy(correct)
        wrong["read"].update(row_ids=[1], excluded=[2, 3])
        self._reject_paper_assignment(wrong, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        for record in (shown, self.history(saved["prescription_id"])):
            row, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((row["origin_position"], row["days"]), (3, 7))

    def test_initial_qr_registration_checks_distinct_courses_of_the_same_product(self):
        correct = self.request("repeated_paper", row_ids=(3, 1), excluded=(2,))
        shown = self.write("preview", correct)
        stale = {**correct, "read": {**correct["read"], "row_ids": [1, 3]}}
        self._reject_paper_assignment(stale, shown["digest"])
        saved = self.save(correct, expected_digest=shown["digest"])
        self.assertEqual(saved["paper_origin"]["trace"], {"row_ids": [3, 1], "excluded": [2]})

    def _swapped_correction(self, correct, *, keep_read=False):
        snap = self.write("preview", correct)["paper_origin"]
        terms = session.verify(self.db, REGISTRY, correct["read"], correct["values"],
                               staff_id=self.actor, allowed=None)["terms"] if keep_read else {}
        # 旧版で明細だけが並べ替えられ、原行番号の訂正が必要になった登録を再現する。
        saved = prescriptions.create(self.db, correct["values"], actor=self.actor)
        key = saved["prescription_id"]
        stale = {**snap, "trace": {**snap["trace"], "row_ids": sorted(snap["trace"]["row_ids"])}}
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, stale,
                                       read_rows=terms.get("paper_rows"), price_links=terms.get("price_links", ()))
        values = {"lines": saved["lines"], "prep_groups": [], "mixes": [], "paper_origin": snap}
        return {"id": key, "expected_version": 1, "values": values}

    def test_explicit_correction_can_restore_the_original_mapping_of_a_previously_swapped_pair(self):
        self._two_split_products()
        edit = self._swapped_correction(self.request("split", row_ids=(2, 1)))
        key = edit["id"]
        shown = self.write("preview", edit)
        after = self.save(edit, expected_digest=shown["digest"])
        self.assertEqual(after["version"], 2)
        self.assertEqual([item["trace"] for item in paper.history_for_prescription(self.db, key)],
                         [{"row_ids": [1, 2], "excluded": []}, {"row_ids": [2, 1], "excluded": []}])
        self._assert_reordered_split(shown, key)

    def test_restore_both_directions_even_when_deleting_a_row_and_adding_another(self):
        self._two_split_products(second_usage="１日２回朝夕食前　服用")
        edit = self._swapped_correction(self.request("split", row_ids=(2, 1)))
        old = self.history(edit["id"])
        # 訂正した紙だけを照合すると、製品も用法・日数も誤った組み合わせになる。
        changed = deepcopy(old["paper_origin"])
        changed["lines"][1].update(usage=origin.USAGE, days=14)
        saved = self.save({"id": edit["id"], "expected_version": 1, "values": {"paper_origin": changed}})
        edit["expected_version"] = saved["version"]
        values = edit["values"]
        kept = {**values["lines"][0], "rp_no": 2}
        values["lines"] = [line("合成薬B錠５ｍｇ", drug_code="690000002", days=7), kept]
        values["paper_origin"]["trace"] = {"row_ids": [None, 2], "excluded": [1]}
        shown = self.write("preview", edit)
        for changes in ({"days": 14}, {"usage": origin.USAGE, "direction": saved["lines"][1]["direction"]}):
            wrong = deepcopy(edit)
            wrong["values"]["lines"][1].update(changes)
            self._reject_paper_assignment(wrong, shown["digest"])
        duplicate = deepcopy(edit)
        duplicate["values"]["lines"][0] = {**kept, "rp_no": 1}
        self._reject_paper_assignment(duplicate, shown["digest"])
        self.save(edit, expected_digest=shown["digest"])
        for view in (shown, self.history(edit["id"])):
            added, restored = view["three_layer"]["layers"]["registered"]["lines"]
            self.assertIsNone(added["origin_position"])
            self.assertEqual((restored["origin_position"], restored["days"], restored["split_current"]), (2, 10, 10))

    def test_swapped_courses_of_one_product_can_be_restored_but_not_mixed(self):
        self._two_split_products(second_usage="１日２回朝夕食前　服用", second_drug="2,690000011,合成先発錠５ｍｇ")
        edit = self._swapped_correction(self.request("split", row_ids=(2, 1)))
        shown = self.write("preview", edit)
        wrong = deepcopy(edit)
        wrong["values"]["lines"][0]["days"] = 14
        self._reject_paper_assignment(wrong, shown["digest"])
        after = self.save(edit, expected_digest=shown["digest"])
        self.assertEqual(after["paper_origin"]["trace"]["row_ids"], [2, 1])

    def test_restore_follows_a_three_row_swap_when_only_the_middle_course_remains(self):
        self._two_split_products("101,3,1,,16", "102,3,8,16", f"111,3,1,,{origin.USAGE},2",
                                 "201,3,1,1,2,690000014,合成後発錠１０ｍｇ,2,1,錠")
        edit = self._swapped_correction(self.request("split", row_ids=(2, 3, 1)), keep_read=True)
        values = edit["values"]
        values["lines"] = [{**values["lines"][1], "rp_no": 1}]
        values["paper_origin"]["trace"] = {"row_ids": [3], "excluded": [1, 2]}
        shown = self.write("preview", edit)
        for wrong_id in (1, 2):
            wrong = deepcopy(edit)
            wrong["values"]["paper_origin"]["trace"] = {"row_ids": [wrong_id], "excluded": [3 - wrong_id, 3]}
            self._reject_paper_assignment(wrong, shown["digest"])
        self.save(edit, expected_digest=shown["digest"])
        row, = self.history(edit["id"])["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((row["origin_position"], row["days"], row["split_current"]), (3, 8, 8))

    def test_restore_uses_the_read_alias_and_usage_even_after_the_mapping_is_removed(self):
        correct = self._same_product_read(row_ids=(2, 1), excluded=(), days=14)
        edit = self._swapped_correction(correct, keep_read=True)
        mapping = mappings.applicable(self.db, ["合成朝夕"])["合成朝夕"]
        mappings.remove(self.db, mapping["mapping_id"], expected_version=mapping["version"], actor=self.actor)
        with patch.object(session, "STORE", session.Store()):
            saved = self.save(edit)
        self.assertEqual(saved["paper_origin"]["trace"]["row_ids"], [2, 1])
        self.assertEqual([row["portion_codes"] for row in saved["lines"]], [["C3", "C4"], ["C1", "C2"]])

    def test_restore_is_ambiguous_when_an_excluded_hot_row_resolved_to_the_same_product_and_course(self):
        self._two_split_products("101,3,1,,20", "102,3,10,20", f"111,3,1,,{origin.USAGE},2",
                                 "201,3,1,1,6,999000001,合成後発錠５ｍｇ,2,1,錠")
        names = {"合成後発錠５ｍｇ": _candidate("690000012")}
        with patch.object(session, "_candidate_lookup", return_value={"name": names}):
            correct = self.request("split", row_ids=(2, 1), excluded=(3,))
        edit = self._swapped_correction(correct, keep_read=True)
        self._reject_paper_assignment(edit, "0" * 64)
        self.assertEqual(self.history(edit["id"])["version"], 1)

    def test_restoring_swapped_products_checks_each_products_own_timed_doses(self):
        before_meals = "１日２回朝夕食前　服用"
        self._two_split_products("221,2,1,1.5,0.5,,,,C3,C4,,,", second_usage=before_meals)
        edit = self._swapped_correction(self.request("split", timed=True, row_ids=(2, 1)))
        key = edit["id"]
        shown = self.write("preview", edit)
        for codes in (["C1", "C2"], ["", ""], []):
            with self.subTest(codes=codes):
                wrong = deepcopy(edit)
                wrong["values"]["paper_origin"]["lines"][1]["portion_codes"] = codes
                self._reject_paper_assignment(wrong, shown["digest"])
        wrong = deepcopy(edit)
        wrong["values"]["lines"][0]["interval_days"] = 2
        self._reject_paper_assignment(wrong, shown["digest"], "lines.1.timings")
        self.assertEqual(self.history(key)["version"], 1)
        saved = self.save(edit, expected_digest=shown["digest"])
        self._assert_reordered_split(shown, key)
        for record in (shown, saved, self.history(key)):
            self.assertEqual([(row["usage"], row["portion_codes"]) for row in record["lines"]],
                             [(before_meals, ["C3", "C4"]), (origin.USAGE, ["C1", "C2"])])

    def test_excluded_identical_course_cannot_make_a_swapped_pairs_correction_unique(self):
        self._two_split_products("101,3,1,,20", "102,3,10,20", f"111,3,1,,{origin.USAGE},2",
                                 "201,3,1,1,2,690000012,合成後発錠５ｍｇ,2,1,錠")
        edit = self._swapped_correction(self.request("split", row_ids=(2, 1), excluded=(3,)))
        for kept, excluded in ((2, 3), (3, 2)):
            with self.subTest(kept=kept):
                edit["values"]["paper_origin"]["trace"] = {"row_ids": [kept, 1], "excluded": [excluded]}
                self._reject_paper_assignment(edit, "0" * 64)
        record = self.history(edit["id"])
        self.assertEqual(record["version"], 1)
        self.assertEqual(record["paper_origin"]["trace"], {"row_ids": [1, 2], "excluded": [3]})

    def test_partial_fill_cannot_take_the_other_course_after_a_product_reselection(self):
        body = self.request("repeated_paper", row_ids=(1, 3), excluded=(2,))
        replacement = origin.lookup({"690000012"})["690000012"]
        body["values"]["lines"][0].update(
            drug_code="690000012", drug_name=replacement["name"],
            selection_digest=products.selection_digest("mhlw_medicine", "690000012", replacement))
        saved = self.save(body)
        # 原本の第1行と第3行は同じ製品。第1行を別製品にした後で、7日分の第3行だけ残す。
        snap = {**saved["paper_origin"], "trace": {"row_ids": [3], "excluded": [1, 2]}}
        edit = {"id": saved["prescription_id"], "expected_version": 1, "values": {
            "lines": [{**saved["lines"][1], "rp_no": 1}], "prep_groups": [], "mixes": [], "paper_origin": snap}}
        shown = self.write("preview", edit)
        wrong = deepcopy(edit)
        wrong["values"]["paper_origin"]["trace"] = {"row_ids": [1], "excluded": [2, 3]}
        self._reject_paper_assignment(wrong, shown["digest"])
        after = self.save(edit, expected_digest=shown["digest"])
        self.assertEqual(after["paper_origin"]["trace"], snap["trace"])
        self.assertEqual(after["lines"][0]["days"], 7)

    def test_saved_course_keeps_its_split_when_other_rows_and_days_change_together(self):
        self._two_split_products(second_usage="１日２回朝夕食前　服用", second_drug="2,690000011,合成先発錠５ｍｇ")
        saved = self.save(self.request("split", row_ids=(1, 2)))

        def trace(ids):
            return {"row_ids": ids, "excluded": sorted({1, 2} - set(ids))}

        def check(positions, ids, wrong_ids):
            rows = [{**saved["lines"][pos - 1], "rp_no": i, "days": 9 if pos == 2 else 12}
                    for i, pos in enumerate(positions, 1)]
            snapshot = {**saved["paper_origin"], "trace": trace(ids)}
            edit = {"id": saved["prescription_id"], "expected_version": 1, "values": {
                "lines": rows, "prep_groups": [], "mixes": [], "paper_origin": snapshot}}
            shown = self.write("preview", edit)
            wrong = deepcopy(edit)
            wrong["values"]["paper_origin"]["trace"] = trace(wrong_ids)
            self._reject_paper_assignment(wrong, shown["digest"])
            return edit, shown

        check([2, 1], [2, 1], [1, 2])
        check([2, 1], [None, 1], [1, None])
        check([1], [1], [2])
        edit, shown = check([2], [2], [1])
        self.assertEqual(self.history(edit["id"])["version"], 1)
        saved = self.save(edit, expected_digest=shown["digest"])
        for record in (shown, self.history(saved["prescription_id"])):
            registered, = record["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((registered["origin_position"], registered["days"], registered["split_current"],
                              registered["change_restrictions"]), (2, 9, 10, []))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([dose["original"] for dose in previous["fill_basis"]["doses"]], [2])
        self.assertEqual([p["current"] for p in previous["fill_basis"]["paper"]["portions"]], [10])

    def _second_restricted(self, drug):
        self._split_case("101,2,1,,20", "102,2,10,20", f"111,2,1,,{origin.USAGE},2",
                         f"201,2,1,1,2,{drug},2,1,錠", "281,2,1,1,3,後発品変更不可,")
        return self.request("split", row_ids=(1, 2))

    def _check_registered_blank(self, **specified):
        body = self._second_restricted("690000011,合成先発錠５ｍｇ")
        second = body["values"]["lines"][1]
        if "supplements" in specified:
            second["direction"]["supplements"] = specified.pop("supplements")
        second.update(specified)
        saved = self.save(body)
        key = saved["prescription_id"]
        for kept, other_days in ((1, 10), (2, 14)):
            with self.subTest(kept=kept):
                correct = self._linked_edit(saved, [kept])
                correct["values"]["lines"][0]["days"] = 9
                shown = self.write("preview", correct)
                wrong = deepcopy(correct)
                wrong["values"]["paper_origin"]["trace"] = {"row_ids": [3 - kept], "excluded": [kept]}
                for days in (9, other_days):
                    wrong["values"]["lines"][0]["days"] = days
                    self._reject_paper_assignment(wrong, shown["digest"])
                # 正しい原行を指定しても、他方の日数と組み合わせることはできない。
                mixed = deepcopy(correct)
                mixed["values"]["lines"][0]["days"] = other_days
                self._reject_paper_assignment(mixed, shown["digest"])
        self.assertEqual(self.history(key)["version"], 1)
        self.save(correct, expected_digest=shown["digest"])
        for view in (shown, self.history(key)):
            row, = view["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((row["origin_position"], row["days"], row["split_current"], row["change_restrictions"]),
                             (2, 9, 10, ["generic_prohibited"]))
            for field in ("interval_days", "timings", "direction"):
                self.assertEqual(view["lines"][0][field], saved["lines"][1][field])
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        dose, = previous["fill_basis"]["doses"]
        again = self.scan("split")
        self.assertEqual(again["fill"], previous["fill_basis"]["paper"])
        portion, = again["fill"]["portions"]
        self.assertEqual((dose["original"], dose["days"], portion["positions"], portion["current"]), (2, 9, [2], 10))

    def test_interval_distinguishes_every_other_day_from_no_specified_interval(self):
        self._check_registered_blank(interval_days=2)

    def test_explicit_times_differ_from_empty_even_when_the_usage_names_the_same_times(self):
        self._check_registered_blank(timings=["morning", "evening"])

    def test_direction_supplement_distinguishes_the_course_from_one_without_it(self):
        self._check_registered_blank(supplements=[{"kind": "3", "text": "隔日"}])

    def test_legacy_correction_cannot_drop_a_bound_course_while_renumbering_is_allowed(self):
        body = self._second_restricted("690000011,合成先発錠５ｍｇ")
        snap = self.write("preview", body)["paper_origin"]
        snap.pop("trace")
        saved = self.save({"values": {**body["values"], "paper_origin": snap}})
        key = saved["prescription_id"]
        first, second = saved["lines"]
        # 第1剤を削除して第2剤を繰り上げる場合も、原行に対応していた薬を未照合にはできない。
        kept = dict(second, rp_no=1)
        edit = {"id": key, "expected_version": 1, "values": {
            "lines": [kept], "prep_groups": [], "mixes": [], "paper_origin": snap}}
        shown = self.write("preview", edit)
        yj = dict(second, code_system="yj", drug_code="9990000F1001")
        for lines in ([first, dict(second, days=9)], [dict(kept, days=9)], [first, dict(second, days=14)],
                      [first, yj], [dict(yj, rp_no=1, drug_name="合成先発錠5mg「甲」")],
                      [first, dict(yj, drug_name="合成先発錠５ｍｇ「甲１」")],
                      [dict(yj, rp_no=1, drug_name="合成先発錠5mg「合成23」")]):
            with self.subTest(courses=[(row["code_system"], row["drug_name"], row["days"]) for row in lines]):
                self._reject_paper_assignment({**edit, "values": {**edit["values"], "lines": lines}}, shown["digest"])
        unchanged = self.history(key)
        self.assertEqual(unchanged["version"], 1)
        rows = unchanged["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual([(r["origin_position"], r["split_current"], r["change_restrictions"]) for r in rows],
                         [(1, 14, []), (2, 10, ["generic_prohibited"])])
        self.save(edit, expected_digest=shown["digest"])
        for view in (shown, self.history(key)):
            row, = view["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual((row["origin_position"], row["days"], row["split_current"], row["change_restrictions"]),
                             (2, 10, 10, ["generic_prohibited"]))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([dose["original"] for dose in previous["fill_basis"]["doses"]], [2])

    def _check_legacy_code_change(self, *, linked, replacement=None):
        body = self._second_restricted("690000011,合成先発錠５ｍｇ")
        snap = self.write("preview", body)["paper_origin"]
        snap.pop("trace")
        saved = prescriptions.create(self.db, body["values"], actor=self.actor)
        key = saved["prescription_id"]
        first, second = saved["lines"]
        # 原行の採否はなくても、読取時に確認したコードの対応だけが残ることがある。
        links = [["yj", "9990000F1001", second["drug_code"], second["drug_name"]]] if linked else []
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, snap, price_links=links)
        yj = dict(second, code_system="yj", drug_code="9990000F1001")
        other = dict(yj, drug_code="9990000F1002", drug_name=replacement or second["drug_name"])
        edit = {"id": key, "expected_version": 1, "values": {
            "lines": [first, other], "prep_groups": [], "mixes": [], "paper_origin": snap}}
        shown = self.write("preview", edit)
        wrong = {**edit, "values": {**edit["values"], "lines": [first, yj]}}
        self._reject_paper_assignment(wrong, shown["digest"])
        self.assertEqual(self.history(key)["version"], 1)
        self.save(edit, expected_digest=shown["digest"])
        for view in (shown, self.history(key)):
            rows = view["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual([(r["origin_position"], r["split_current"], r["change_restrictions"]) for r in rows],
                             [(1, 14, []), (None, None, [])])
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([dose["original"] for dose in previous["fill_basis"]["doses"]], [1, None])

    def test_legacy_distinct_strength_does_not_inherit_the_removed_rows_instructions(self):
        self._check_legacy_code_change(linked=False, replacement="合成先発錠１０ｍｇ")

    def test_legacy_distinct_drug_with_numeric_maker_does_not_inherit_the_removed_rows_instructions(self):
        self._check_legacy_code_change(linked=False, replacement="合成後発錠５ｍｇ「甲１」")

    def test_legacy_confirmed_yj_distinguishes_a_different_code_with_the_same_name(self):
        self._check_legacy_code_change(linked=True)

    def test_legacy_unique_products_keep_their_instructions_after_reordering_and_renumbering(self):
        body = self._second_restricted("690000012,合成後発錠５ｍｇ")
        snap = self.write("preview", body)["paper_origin"]
        snap.pop("trace")
        saved = self.save({"values": {**body["values"], "paper_origin": snap}})
        key = saved["prescription_id"]
        first, second = saved["lines"]
        for positions in ((2, 1), (1, 2), (2,)):
            with self.subTest(positions=positions):
                lines = [{**(first if pos == 1 else second), "rp_no": i} for i, pos in enumerate(positions, 1)]
                edit = {"id": key, "expected_version": saved["version"], "values": {
                    "lines": lines, "prep_groups": [], "mixes": [], "paper_origin": snap}}
                shown = self.write("preview", edit)
                saved = self.save(edit, expected_digest=shown["digest"])
                for view in (shown, self.history(key)):
                    registered = view["three_layer"]["layers"]["registered"]
                    self.assertNotIn("trace", registered)
                    self.assertEqual([(r["origin_position"], r["split_current"], r["change_restrictions"])
                                      for r in registered["lines"]],
                                     [(1, 14, []) if pos == 1 else (2, 10, ["generic_prohibited"]) for pos in positions])
                previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                              registry=REGISTRY)["previous"]
                self.assertEqual([dose["original"] for dose in previous["fill_basis"]["doses"]], list(positions))

    def test_legacy_addition_cannot_revive_a_removed_products_split_and_restrictions(self):
        self._split_case("101,2,1,,20", "102,2,10,20", "111,2,1,,１日１回朝食後　服用,1",
                         "201,2,1,1,2,690000012,合成後発錠５ｍｇ,1,1,錠", "281,2,1,1,3,後発品変更不可,")
        request = self.request("split", row_ids=(1, 2))
        snap = self.write("preview", request)["paper_origin"]
        snap.pop("trace")
        saved = self.save({"values": {**request["values"], "paper_origin": snap}})
        key = saved["prescription_id"]
        first, removed = saved["lines"]
        edit = {"id": key, "expected_version": 1, "values": {
            "lines": [first], "prep_groups": [], "mixes": [], "paper_origin": snap}}
        self.save(edit)
        edit["expected_version"] = 2
        new = line("合成後発錠１０ｍｇ", 2, drug_code="690000014", days=3, per_day=1, usage="合成夕", amount="2")
        edit["values"]["lines"] = [first, new]
        shown = self.write("preview", edit)
        for addition in ({**new, "drug_code": removed["drug_code"], "drug_name": removed["drug_name"]}, removed):
            with self.subTest(days=addition["days"]):
                wrong = {**edit, "values": {**edit["values"], "lines": [first, addition]}}
                self._reject_paper_assignment(wrong, shown["digest"])
        self.assertEqual(self.history(key)["version"], 2)
        self.save(edit, expected_digest=shown["digest"])
        for record in (shown, self.history(key)):
            added = record["three_layer"]["layers"]["registered"]["lines"][1]
            self.assertEqual((added["origin_position"], added["split_current"], added["change_restrictions"]),
                             (None, None, []))
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        self.assertEqual([r["original"] for r in previous["fill_basis"]["doses"]], [1, None])

    def test_reordering_different_products_must_move_their_paper_rows_too(self):
        self._two_split_products()
        saved = self.save(self.request("split", row_ids=(1, 2)))
        key = saved["prescription_id"]
        moved = [{**row, "rp_no": i} for i, row in enumerate(reversed(saved["lines"]), 1)]
        values = {"lines": moved, "prep_groups": [], "mixes": [], "paper_origin": saved["paper_origin"]}
        stale = {"id": key, "expected_version": 1, "values": values}
        corrected = deepcopy(stale)
        corrected["values"]["paper_origin"]["trace"]["row_ids"] = [2, 1]
        shown = self.write("preview", corrected)
        for days in ((10, 14), (9, 12)):
            with self.subTest(days=days):
                stale["values"]["lines"] = [{**row, "days": n} for row, n in zip(moved, days, strict=True)]
                self._reject_paper_assignment(stale, shown["digest"])
        self.assertEqual(self.history(key)["version"], 1)
        self.save(corrected, expected_digest=shown["digest"])
        self._assert_reordered_split(shown, key)

        # 別行の薬との入れ替えを伴わない製品の選び直しは許可する。
        replacement = origin.lookup({"690000014"})["690000014"]
        corrected["expected_version"] = 2
        corrected["values"]["lines"][0].update(
            drug_code="690000014", drug_name=replacement["name"],
            selection_digest=products.selection_digest("mhlw_medicine", "690000014", replacement))
        after = self.save(corrected)
        self.assertEqual(after["lines"][0]["drug_code"], "690000014")
        self.assertEqual(after["paper_origin"]["trace"]["row_ids"], [2, 1])

    def test_multiple_split_amounts_agree_on_do_match_and_rescan(self):
        self._split_case("101,2,1,,20", "102,2,10,20", f"111,2,1,,{origin.USAGE},2",
                         "201,2,1,1,2,690000012,合成後発錠５ｍｇ,2,1,錠")
        request = self.request("split", row_ids=(1, 2))
        saved = self.save(request)
        snap = deepcopy(saved["paper_origin"])
        snap["lines"][0]["split_current"] = 8
        revised = [{**saved["lines"][0], "days": 7}, saved["lines"][1]]
        self.save({"id": saved["prescription_id"], "expected_version": 1, "values": {
            "lines": revised, "prep_groups": [], "mixes": [], "paper_origin": snap}})
        again = self.scan("split")
        previous, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                      registry=REGISTRY)["previous"]
        match, = matches.compare(self.db, self.pid, request["values"])["matches"]
        fill = previous["fill_basis"]["paper"]
        assert match["fill"] == again["fill"] == fill
        assert again["registered_version"] == match["version"] == 2
        assert again["duplicate"] == {"prescription_id": saved["prescription_id"], "issued_on": saved["issued_on"]}
        assert fill["original"]["portions"] == again["scanned_fill"]["portions"]
        assert [(p["rp_no"], p["current"]) for p in fill["original"]["portions"]] == [(1, 14), (2, 10)]
        assert [(p["rp_no"], p["current"]) for p in fill["portions"]] == [(1, 8), (2, 10)]
        assert [(r["position"], r["days"]) for r in fill["registered"]] == [(1, 7), (2, 10)]
        assert self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1

    def test_distinct_papers_and_reread_share_the_registered_fill(self):
        first = self.save(self.request("paper"))
        second = self.request("refill")
        preview = self.write("preview", second)
        self.assertEqual(preview["matches"][0]["fill"]["kind"], "ordinary")
        later = self.save(second, **separate_decision(preview))
        chosen, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"},
                                    registry=REGISTRY)["previous"]
        basis = chosen["fill_basis"]
        self.assertEqual(chosen["prescription_id"], later["prescription_id"])
        self.assertEqual(basis["decision"], "distinct")
        self.assertIsNone(basis["paper"]["current_fill"])
        other, = basis["same_day"]
        self.assertEqual(other["relation"], "different_papers")
        self.assertEqual(other["prescription_id"], first["prescription_id"])
        for name, saved, info in (("paper", first, other["paper"]), ("refill", later, basis["paper"])):
            again = self.scan(name)
            self.assertEqual(again["blocked"], "already_registered")
            self.assertEqual(again["duplicate"]["prescription_id"], saved["prescription_id"])
            self.assertEqual(again["fill"], info)
            self.assertIsNone(again["read_id"])
        for table in ("pharmacy_prescriptions", "pharmacy_dispensing_orders"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 2)

    def test_replacement_reordered_repeated_drug_and_added_row_keep_the_reviewed_source(self):
        body = self.request("repeated_paper", timed=True, row_ids=(3, None, 1), excluded=(2,))
        replacement = origin.lookup({"690000012"})["690000012"]
        body["values"]["lines"][2].update(
            drug_code="690000012", drug_name=replacement["name"],
            selection_digest=products.selection_digest("mhlw_medicine", "690000012", replacement))
        shown = self.write("preview", body)
        saved = self.save(body, expected_digest=shown["digest"])
        key = saved["prescription_id"]
        detail = self.history(key)
        trace = {"row_ids": [3, None, 1], "excluded": [2]}
        for record in (shown, saved, detail):
            assert record["paper_origin"]["trace"] == trace
            assert [r.get("portion_codes") for r in record["lines"]] == [None, None, ["C1", "C2"]]
        for record in (shown, detail):
            registered = record["three_layer"]["layers"]["registered"]
            assert registered["trace"] == trace
            assert [r["origin_position"] for r in registered["lines"]] == trace["row_ids"]
            assert registered["lines"][2]["portion_codes"] == ["C1", "C2"]
            assert registered["lines"][2]["portions"] == ["1.5", "0.5"]
            diff = record["three_layer"]["comparisons"]["origin_vs_registered"]
            changes = {c["original_position"]: c for c in diff["line_changes"]}
            assert changes[1]["revised_position"] == 3
            assert "drug_code" in {field["field"] for field in changes[1]["fields"]}
            assert changes[2]["status"] == "removed" and changes[None]["status"] == "added"
        stored, = self.db.execute("SELECT origin_json FROM pharmacy_paper_prescriptions").fetchone()
        assert json.loads(stored)["trace"] == trace
        audit, = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create'").fetchone()
        read_keys = self.db.execute("SELECT read_key, legacy_read_key FROM pharmacy_read_sources").fetchone()
        for forbidden in (*origin.PRIVATE, "合成 花子", "1955-01-01", "JAHIS11", "read_key", *read_keys):
            assert forbidden not in stored + audit + json.dumps(detail, ensure_ascii=False)

        # A correction explicitly moves the accepted row again. The original decision remains immutable.
        current = deepcopy(saved["paper_origin"])
        current["trace"] = {"row_ids": [1, 3], "excluded": [2]}
        revised = [{**saved["lines"][pos], "rp_no": i} for i, pos in enumerate((2, 0), 1)]
        edit = {"id": key, "expected_version": 1, "values": {"lines": revised, "prep_groups": [], "mixes": [],
                                                           "paper_origin": current}}
        after = self.save(edit)
        assert after["lines"][0]["portion_codes"] == ["C1", "C2"]
        assert "portion_codes" not in after["lines"][1]
        assert paper.original_paper_origin(self.db, key) == saved["paper_origin"]
        assert [r["trace"] for r in paper.history_for_prescription(self.db, key)] == [trace, current["trace"]]
        assert self.history(key)["three_layer"]["layers"]["registered"]["trace"] == current["trace"]

    def test_older_editor_can_correct_days_without_reassigning_a_plain_paper_row(self):
        saved = self.save(self.request())
        values = {"lines": [line("合成先発錠５ｍｇ", amount="2", usage=origin.USAGE, code="1012040400000000",
                                 drug_code="690000011", days=10)], "prep_groups": [], "mixes": []}
        key = saved["prescription_id"]
        updated = prescriptions.update(self.db, key, values, actor=self.actor, expected_version=1)
        assert updated["paper_origin"] == saved["paper_origin"]
        assert self.history(key)["three_layer"]["comparisons"]["origin_vs_registered"]["impact_summary"]["days"]
        values["lines"].append(line("合成薬B錠５ｍｇ", 2, drug_code="690000002", days=7))
        with self.assertRaisesRegex(ValueError, "stale_client"):
            prescriptions.update(self.db, key, values, actor=self.actor, expected_version=2)

    def test_no_forged_source_positions_or_codes(self):
        body = self.request("repeated_paper", timed=True, row_ids=(3, None, 1), excluded=(2,))
        original = self.write("preview", body)["paper_origin"]
        ignored = deepcopy(original)
        ignored["lines"][1]["change_restrictions"] = ["generic_prohibited"]
        assert paper.dispensing_work_digest(ignored) == paper.dispensing_work_digest(original)
        ignored["trace"]["row_ids"] = [None, 3, 1]
        assert paper.dispensing_work_digest(ignored) != paper.dispensing_work_digest(original)
        bad = {**original, "trace": {"row_ids": [3, 1, None], "excluded": [2]}}
        with self.assertRaises(InvalidFields):
            self.write("preview", {**body, "values": {**body["values"], "paper_origin": bad}})
        saved = self.save(body)
        edit = {"id": saved["prescription_id"], "expected_version": 1}
        for ids, excluded in (([1, None, 1], [2]), ([3, None, True], [2]), ([3, None, 1], []),
                              ([2, None, 1], [3]), ([3, 1], [2])):
            changed = {**original, "trace": {"row_ids": ids, "excluded": excluded}}
            with self.assertRaises(InvalidFields):
                self.write("preview", {**edit, "values": {"paper_origin": changed, "lines": saved["lines"],
                                                         "prep_groups": [], "mixes": []}})
        for codes in ([], ["", ""], ["C1"], ["C1", "raw\ncode"], ["C1", "000000000"], [12, "C2"]):
            changed = deepcopy(original)
            changed["lines"][0]["portion_codes"] = codes
            with self.assertRaises(InvalidFields):
                self.write("preview", {**edit, "values": {"paper_origin": changed}})
        with self.assertRaisesRegex(ValueError, "stale_client"):
            self.write("preview", {**edit, "values": {"lines": saved["lines"], "prep_groups": [], "mixes": []}})
        assert self.history(saved["prescription_id"])["version"] == 1

    def test_timing_only_triggers_recheck_and_do_revalidates_the_selected_prescription_rows(self):
        saved = self.save(self.request("repeated_paper", timed=True, row_ids=(3, None, 1), excluded=(2,)))
        key = saved["prescription_id"]
        original = saved["paper_origin"]
        updated = deepcopy(original)
        updated["lines"][0]["portion_codes"].reverse()
        edit = {"id": key, "expected_version": 1, "values": {"paper_origin": updated}}
        shown = self.write("preview", edit)
        assert shown["lines"][2]["portion_codes"] == ["C2", "C1"]
        diff = shown["three_layer"]["comparisons"]["origin_vs_registered"]
        changed = next(c for c in diff["affected_targets"] if c["original_position"] == 1)
        assert changed["changed_fields"] == ["portion_codes"] and diff["impact_summary"]["dosage"]
        latest = self.save(edit, expected_digest=shown["digest"])
        assert original["work_digest"] != latest["paper_origin"]["work_digest"]
        ref = (key, 1, dispensing.content_digest(saved))
        assert dispensing.compare_work(self.db, {key: latest}, [ref])[1] == {ref}

        row = {**latest["lines"][2], "rp_no": 1}
        row.pop("portion_codes")
        copy = {"patient_id": self.pid, "issued_on": "2027-01-02", "copied_from": key,
                "lines": [row], "prep_groups": [], "mixes": []}
        body = {"expected_source_version": 2, "values": copy}
        with self.assertRaisesRegex(ValueError, "stale_client"):
            self.write("preview", body)
        for ids in (None, [], [True], [0], [4], [3, 3]):
            with self.assertRaises(InvalidFields):
                self.write("preview", {**body, "values": {**copy, "copy_row_ids": ids}})
        copy["copy_row_ids"] = [3]
        shown = self.write("preview", body)
        assert shown["lines"][0]["portion_codes"] == ["C2", "C1"]
        for altered in ({"dosage": {**row["dosage"], "portions": ["0.5", "1.5"]}},
                        {"timings": ["morning", "noon"]}, {"portion_codes": ["C1", "C2"]}):
            with self.assertRaises(InvalidFields):
                self.write("preview", {**body, "values": {**copy, "lines": [{**row, **altered}]}})
        copied = self.save(body, expected_digest=shown["digest"])
        assert "paper_origin" not in copied and copied["lines"][0]["portion_codes"] == ["C2", "C1"]
        assert comparison.comparison_lines(copied, [1], [])[0][0]["portion_codes"] == ["C2", "C1"]
        copied_key = copied["prescription_id"]
        memo = self.save({"id": copied_key, "expected_version": 1, "values": {"note": "合成メモ"}})
        assert memo["lines"] == copied["lines"] and dispensing.content_digest(memo) == dispensing.content_digest(copied)
        correction = {"id": copied_key, "expected_version": 2, "values": {
            "lines": [line("合成薬B錠５ｍｇ", 1, drug_code="690000002", days=7), {**row, "rp_no": 2}],
            "prep_groups": [], "mixes": [], "copy_row_ids": [None, 1]}}
        moved = self.save(correction)
        assert [r.get("portion_codes") for r in moved["lines"]] == [None, ["C2", "C1"]]
        assert not paper.history_for_prescription(self.db, copied_key)

    def test_scan_shares_paper_queries_without_losing_ambiguous_comparison_targets(self):
        first = self.save(self.request("legacy", issued_on="2026-12-15"))
        second = self.request("expiry", issued_on="2026-12-16")
        later = self.save(second, **separate_decision(self.write("preview", second)))
        homecare_links.link(self.db, self.pid, 11, actor=self.actor)
        body = {"patient_id": self.pid, "symbols": [self.cases[name].symbols[0] for name in ("legacy", "refill")]}
        queries = []
        before = self.db.total_changes
        self.db.set_trace_callback(queries.append)
        try:
            result = session.scan(self.db, REGISTRY, body, actor=self.actor, staff_id=self.actor, allowed={11})
        finally:
            self.db.set_trace_callback(None)
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(sum("JOIN pharmacy_read_sources s " in " ".join(q.split()) for q in queries), 2)
        self.assertEqual(sum("p.origin_json" in q for q in queries), 1)
        saved, = [d for d in result["drafts"] if d["blocked"] == "already_registered"]
        draft, = [d for d in result["drafts"] if d["read_id"]]
        self.assertEqual(saved["duplicate"]["prescription_id"], first["prescription_id"])
        self.assertEqual(draft["paper_conflict"], {"status": "legacy_projection_only", "requires_selection": True,
                                                  "own": True, "shown": None})
        self.assertEqual([m["id"] for m in draft["matches"]], [later["prescription_id"], first["prescription_id"]])
        self.assertTrue(all(m["reason"] == "legacy_projection_only" for m in draft["matches"]))
        self.assertEqual(draft["matches"][1]["fill"], saved["fill"])
        with self.assertRaisesRegex(ValueError, "^project_not_allowed$"):
            session.scan(self.db, REGISTRY, body, actor=self.actor, staff_id=self.actor, allowed={22})

    def test_legacy_projection_still_requires_an_audited_decision_after_date_and_source_changes(self):
        prior = self.save(self.request("legacy"))
        assert self.scan("legacy")["blocked"] == "already_registered"
        request = self.request("expiry", issued_on="2026-12-18", institution="合成別医院")
        shown = self.write("preview", request)
        match, = shown["matches"]
        assert match["reason"] == "legacy_projection_only" and match["conflict"]
        assert match["id"] == prior["prescription_id"] and match["issued_on"] == prior["issued_on"]
        assert shown["registration"]["count"] == 1 and shown["duplicate"] is None
        assert origin.legacy_key("legacy") not in json.dumps(shown)
        with self.assertRaises(InvalidFields) as missing:
            self.save(request, expected_digest=shown["digest"])
        assert missing.exception.fields == ["expected_digest"]
        self.save({"id": prior["prescription_id"], "expected_version": 1, "values": {"note": "合成の変更"}})
        with self.assertRaises(InvalidFields):
            self.save(request, **separate_decision(shown))
        assert not self.db.execute("SELECT 1 FROM audit_events WHERE kind='pharmacy.prescription.separate'").fetchall()
        saved = self.save(request, **separate_decision(self.write("preview", request)))
        assert saved["issued_on_basis"] == "corrected" and saved["issued_on"] == "2026-12-18"
        event, = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.separate'")
        assert json.loads(event[0]) == {"reason": "distinct", "count": 1}
        third = self.request("refill", issued_on="2026-12-16")
        assert self.write("preview", third)["registration"]["count"] == 2
        prescriptions.void(self.db, saved["prescription_id"], "entry_error", "", expected_version=1, actor=self.actor)
        assert self.write("preview", third)["registration"]["count"] == 1

    def test_foreign_projection_never_proposes_another_patient(self):
        held = self.request("expiry", issued_on="2026-12-18")
        # 同姓同名・同じ生年月日の別患者。先に開いた確認へ他患者の処方を出さない。
        original = self.pid
        self.pid = patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
        self.save(self.request("legacy"))
        self.pid = original
        candidate = self.scan("expiry")
        self.assertEqual(candidate["matches"], [])
        self.assertEqual(candidate["paper_conflict"], {"status": "legacy_projection_only", "requires_selection": True,
                                                      "own": False, "shown": None})
        blocked = self.scan("legacy")
        assert blocked["blocked"] == "check_original" and blocked["duplicate"] is None
        assert not {"registered_version", "fill", "scanned_fill"}.intersection(blocked)
        with self.assertRaisesRegex(Conflict, "^read_registered$"):
            self.write("preview", held)

    def test_manual_prescription_preview_keeps_linked_days_only_for_the_same_work(self):
        # Same normalized prescription as the paper case, but registered by hand without a read or paper.
        values = self.request()["values"]
        saved = self.save({"values": values})
        key = saved["prescription_id"]
        edit = {"id": key, "expected_version": 1, "values": {"note": "合成の訂正メモ"}}
        assert "three_layer" not in self.write("preview", edit)
        book = self.scan("book")
        with transaction(self.db):
            held = documents.create_tx(self.db, REGISTRY, self.pid, book["read_id"], actor=self.actor,
                                       allowed=None, expected_patient_version=1)
            documents.append_version_tx(self.db, REGISTRY, self.pid, held["read_source_id"], actor=self.actor,
                                        allowed=None, expected_patient_version=1, expected_version=1, state="linked",
                                        prescription_id=key, prescription_version=1,
                                        pairs=[{"source_position": 1, "prescription_position": 1}])
        history = self.history(key)["three_layer"]
        assert not history["layers"]["paper_origin"]["present"]
        assert history["layers"]["registered"]["lines"][0]["days"] == 14
        assert history["layers"]["dispensed"]["lines"][0]["days"] == 10
        unchanged = self.write("preview", edit)["three_layer"]
        assert unchanged["dispensing_sources"] == history["dispensing_sources"]
        assert unchanged["comparisons"]["registered_vs_dispensed"] == history["comparisons"]["registered_vs_dispensed"]
        assert not unchanged.get("recheck_dispensing")
        changed = {**edit, "values": {"lines": [{**values["lines"][0], "days": 21}],
                                       "prep_groups": [], "mixes": []}}
        preview = self.write("preview", changed)["three_layer"]
        stale, = preview["dispensing_sources"]
        assert preview["recheck_dispensing"] and not stale["pairs"] and not stale["comparisons"]
        assert self.history(key)["three_layer"] == history

    def test_combined_history_and_standalone_reviews_share_axes_and_hide_stale_evidence(self):
        book = self.scan("book")
        with transaction(self.db):
            held = documents.create_tx(self.db, REGISTRY, self.pid, book["read_id"], actor=self.actor,
                                       allowed=None, expected_patient_version=1, instructions=[_packing("excluded")])
        link = {"read_source_id": held["read_source_id"], "expected_version": 1,
                "pairs": [{"source_position": 1, "prescription_position": 1}]}
        packing = _packing("one_pack")
        packing["value"]["group_label"] = "合成の包名"
        body = {**self.request(timed=True, instructions=[packing]), "expected_patient_version": 1, "dispensing_link": link}
        shown = self.write("preview", body)
        reviewed = shown["dispensing_link"]["instruction_comparison"]
        item, = reviewed["items"]
        assert item["axes"]["method"] == {"status": "different", "reason": "value_mismatch"}
        assert item["axes"]["group_label"] == {"status": "uncomparable", "reason": "not_recorded"}
        assert item["prescribed"] == item["dispensed"] == {"targets": [{"scope": "line", "number": 1}]}
        encoded = json.dumps(reviewed, ensure_ascii=False)
        assert not any(k in encoded for k in ("合成の包名", "one_pack", "excluded", "origin", "digest", "actor"))
        saved = self.save(body, expected_digest=shown["digest"])
        key = saved["prescription_id"]
        review, = self.history(key)["three_layer"]["dispensing_sources"]
        assert review["instruction_comparison"] == reviewed
        result = comparison.compare(self.db, REGISTRY, self.pid, actor=self.actor, allowed=None,
                                    expected_patient_version=1, prescription_id=key, prescription_version=1,
                                    read_source_id=held["read_source_id"], expected_version=2)
        assert result["prescription"]["lines"][0]["portion_codes"] == ["C1", "C2"]
        assert comparison.instruction_summary(result["instruction_comparison"]) == reviewed

        amended = deepcopy(saved["paper_origin"])
        edit = {"id": key, "expected_version": 1, "values": {"paper_origin": amended}}
        amended["expires_on"] = "2026-12-25"
        unchanged, = self.write("preview", edit)["three_layer"]["dispensing_sources"]
        assert unchanged["instruction_comparison"] == reviewed
        amended["lines"][0]["portion_codes"].reverse()
        preview = self.write("preview", edit)
        stale, = preview["three_layer"]["dispensing_sources"]
        assert preview["three_layer"]["recheck_dispensing"] and "instruction_comparison" not in stale
        assert not stale["pairs"] and not stale["fields"] and not stale["comparisons"]
        self.save(edit, expected_digest=preview["digest"])
        assert not self.history(key)["three_layer"]["dispensing_sources"]

    def test_untraced_editions_keep_their_original_work_and_line_digests_until_instructions_change(self):
        simple = {"lines": [{"portions": ["1.5", "0.5"]}]}
        # Fixed at a1223e78b before timing codes participated in the paper digest.
        old = "2031cd8aec1c2082baf215be9f587301a0bd81c9aba78e29dcbbb0a963520c0b"
        assert paper.dispensing_work_digest(simple) == old
        simple["lines"][0]["portion_codes"] = ["", ""]
        assert paper.dispensing_work_digest(simple) == old
        simple["lines"][0]["portion_codes"] = ["C1", ""]
        assert paper.dispensing_work_digest(simple) != old
        assert paper.dispensing_work_digest({"lines": [{"drug_name": "合成薬", "amount": "2", "unit": "錠"}]}) == (
            "9fb217f5a9a5ed588f92468a2db21de9e73f3d6716d3d533f859e0485c57b3df")

        request = self.request(timed=True)
        historical = self.write("preview", request)["paper_origin"]
        historical.pop("trace")
        old_work = deepcopy(historical)
        old_work["lines"][0].pop("portion_codes")
        sealed = paper.dispensing_work_digest(old_work)
        saved = prescriptions.create(self.db, request["values"], actor=self.actor)
        key = saved["prescription_id"]
        with transaction(self.db), patch.object(paper, "dispensing_work_digest", return_value=sealed):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, historical)
        before = self.history(key)
        assert "portion_codes" not in before["lines"][0]
        assert before["three_layer"]["layers"]["registered"]["lines"][0]["portion_codes"] == ["C1", "C2"]
        ambiguous = {**before, "lines": before["lines"] * 2}
        assert paper.registered_codes(ambiguous) == [[], []]
        reversed_dose = deepcopy(before["lines"])
        reversed_dose[0]["dosage"]["portions"].reverse()
        with self.assertRaises(InvalidFields):
            self.write("preview", {"id": key, "expected_version": 1,
                                   "values": {"paper_origin": historical, "lines": reversed_dose,
                                              "prep_groups": [], "mixes": []}})
        edited = {**historical, "expires_on": "2026-12-25", "work_digest": "f" * 64}
        same = self.save({"id": key, "expected_version": 1, "values": {"paper_origin": edited}})
        assert same["lines"] == before["lines"]
        assert same["paper_origin"]["work_digest"] == sealed
        assert dispensing.content_digest(same) == dispensing.content_digest(before)
        edited["lines"][0]["portion_codes"].reverse()
        changed = self.save({"id": key, "expected_version": 2, "values": {"paper_origin": edited}})
        assert dispensing.content_digest(changed) != dispensing.content_digest(before)
        assert paper.original_paper_origin(self.db, key)["work_digest"] == sealed
        assert not self.db.execute("PRAGMA foreign_key_check").fetchall()
