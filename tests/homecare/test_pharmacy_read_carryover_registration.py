"""#1874 読取り・手入力の前回調剤案採用を登録取引で再照合する合成試験。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import pharmacy_read_carryover_registration as registration
from test_pharmacy_medication_changes import _drug, _world
import test_pharmacy_regular_code_timings as codes


def _line(pos, code, *, rp_no=1, timings=("morning",), usage="1日1回朝食後", days=28):
    return {"position": pos, "rp_no": rp_no, "line_kind": "regular", "code_system": "mhlw_medicine", "drug_code": code,
            "drug_name": f"合成薬{code}錠5mg", "usage": usage, "timings": list(timings), "days": days, "pack_exclusion": "",
            "direction": {"form": "1", "code": "U1", "supplements": []}, "dosage": {"amount": "1", "unit": "錠", "potency": "1"}}


def _draft(lines, **extra):
    return {"patient_id": 10, "source_id": 20, "institution": "合成医療機関", "department": "内科", "prescriber": "合成医",
            "issued_on": "2026-12-29", "prescription_kind": "regular", "lines": [{k: v for k, v in line.items() if k != "position"} for line in lines],
            "prep_groups": [], "mixes": [], **extra}


def _previous(lines, groups=(), **extra):
    return {"patient_id": 10, "prescription_id": 100, "version": 2, "voided_at": None, "source_id": 20,
            "institution": "合成医療機関", "department": "内科", "prescriber": "合成医", "issued_on": "2026-12-01",
            "prescription_kind": "regular", "lines": deepcopy(lines), "prep_groups": list(groups), "mixes": [], "instructions": [], **extra}


class ReadCarryoverRegistration(TestCase):
    def setUp(self):
        self.lines = [_line(1, "111111111"), _line(2, "222222222")]
        self.previous = _previous(self.lines, [{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}])
        self.group = {"kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "previous_group_no": 1,
                      "origin": "previous_carryover_proposal"}
        self.req = {"entry_route": "manual", "previous": {"prescription_id": 100, "version": 2},
                    "adopted": {"prep_groups": [deepcopy(self.group)], "pack_exclusions": [], "processing_candidates": []}}
        self.ctx = SimpleNamespace(allowed=None)

    def review(self, body, draft):
        selection = dict(state="ok", previous=deepcopy(self.previous), line_pairs={1: 1, 2: 2})
        with patch.object(registration.sources, "key_of", return_value=20), \
             patch.object(registration.homecare_links, "require_patient_scope"):
            return registration.review(None, dict(body, period_origins=[]), dict(draft, selection=selection),
                                       None, self.ctx, base="base")

    def offered(self):
        request = {k: self.req[k] for k in ("entry_route", "previous")}
        return self.review({"read_carryover": request}, _draft(self.lines))[2]["read_carryover"]["candidate_digest"]

    def test_adopted_group_is_matched_to_fresh_candidate_and_draft(self):
        draft = _draft(self.lines, prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "label": "", "note": ""}])
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": self.req, "request_key": "合成"}, draft)
        req = dict(self.req, candidate_digest=self.offered())
        digest, evidence, shown = self.review({"read_carryover": req, "request_key": "合成"}, draft)
        self.assertTrue(digest and evidence["prescription_id"] == 100 and evidence["adopted"]["prep_groups"] == [self.group])
        self.assertEqual(shown["read_carryover"]["proposals"]["prep_groups"], [self.group])

    def test_preview_has_candidate_digest_and_actual_adoption_must_echo_it(self):
        draft = _draft(self.lines)
        preview_req = {"entry_route": "manual", "previous": {"prescription_id": 100, "version": 2}, "preview": True}
        _, evidence, shown = self.review({"read_carryover": preview_req}, draft)
        self.assertIsNone(evidence)
        signature = shown["read_carryover"]["candidate_digest"]
        bad = deepcopy(self.req)
        bad["candidate_digest"] = "0" * 64
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": bad, "request_key": "合成"}, draft)
        good = deepcopy(self.req)
        good["candidate_digest"] = signature
        draft = _draft(self.lines, prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "label": "", "note": ""}])
        self.review({"read_carryover": good, "request_key": "合成"}, draft)

    def test_unoffered_or_unwritten_adoption_copy_conversion_and_non_regular_are_refused(self):
        self.req["candidate_digest"] = self.offered()
        written = _draft(self.lines, prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "label": "", "note": ""}])
        for mutate in (
                lambda req: req["adopted"]["prep_groups"][0].update(positions=[1]),
                lambda req: req.update(entry_route="paper_qr"),
                lambda req: req["previous"].update(version=3)):
            req = deepcopy(self.req)
            mutate(req)
            with self.assertRaises(InvalidFields):
                self.review({"read_carryover": req, "request_key": "合成"}, written)
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": deepcopy(self.req), "request_key": "合成"}, _draft(self.lines))
        copied = _draft(self.lines, copied_from=100, prep_groups=written["prep_groups"])
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": deepcopy(self.req), "request_key": "合成"}, copied)
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": deepcopy(self.req)}, dict(written, prescription_kind="temporary"))


class ReadCarryoverApi(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.group = dict(group_no=1, kind="one_pack", positions=[1, 2], timings=["morning"])
        self.lines = [_drug("A"), _drug("B")]
        self.source = self.w.create("2026-12-01", self.lines, prep_groups=[self.group])
        self.values = self.w.values("2026-12-29", self.lines)

    def request(self):
        return {"entry_route": "manual", "previous": {k: self.source[k] for k in ("prescription_id", "version")}}

    def preview(self, **extra):
        request = {**self.request(), **extra}
        return self.w.write("prescription.preview", dict(values=self.values, read_carryover=request))["read_carryover"]

    def adoption(self):
        result = self.preview()
        return dict(self.request(), adopted=result["proposals"], candidate_digest=result["candidate_digest"])

    def reviewed(self, request, **extra):
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        return self.w.request(self.values, read_carryover=request, period_origins=[{"origin": "manual"}] * 2,
                              period_context={"generation": 1, "auto_used": True}, expected_patient_version=version, **extra)

    def scan(self, kind, *, dispensed_on="2026-12-29"):
        from dataclasses import replace
        import pharmacy_rx_products as products
        import test_pharmacy_read_carryover_plan as scan
        fixture = scan.TestReadSessionCarryover()
        source = [{"drugs": [{}, {}]}] if kind == "rx" else None
        block = fixture._block(2)
        if kind == "techo":
            block["usage"].update(code_type="1")
            for drug, line in zip(block["drugs"], self.lines, strict=True):
                drug.update(code=line["drug_code"], name=line["drug_name"])
        held = replace(fixture._read(kind, [block], sources=source), patient_id=self.w.pid, staff_id=self.w.actor,
                       read_key="b" * 64, source_issued_on="2026-12-29" if kind == "rx" else None,
                       dispensed_on=dispensed_on if kind == "techo" else None)
        if kind == "techo":
            held = replace(held, generation=replace(held.generation, institution_code="1349000001"), dispensing_no=1,
                           source_institution=self.values["institution"], source_department=self.values["department"])
        store = self.enterContext(patch.object(registration.read_session, "STORE"))
        store.read.return_value = held
        patient = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        self.enterContext(patch.object(registration.read_session, "gate", return_value=(patient, held.generation)))
        known = {}
        for line in self.values["lines"]:
            item = known[line["drug_code"]] = dict(name=line["drug_name"], unit="錠", form_code="1", generic=False)
            line["selection_digest"] = products.selection_digest(line["code_system"], line["drug_code"], item)
        self.enterContext(patch.object(products, "_lookup", return_value=known))
        read = {"id": "a" * 24, "row_ids": [1, 2]}
        return read, store

    def from_scan(self, kind, route):
        read, store = self.scan(kind)
        request = dict(self.request(), entry_route=route)
        result = self.w.write("prescription.preview", dict(values=self.values, read=read, read_carryover=request))
        offer = result["read_carryover"]
        self.assertEqual(offer["proposals"]["prep_groups"][0]["positions"], [1, 2])
        self.values["prep_groups"] = [self.group]
        request.update(adopted=offer["proposals"], candidate_digest=offer["candidate_digest"])
        body = self.reviewed(request, read=read)
        saved = self.w.write("prescription.create", body)["record"]
        self.assertEqual(saved["entry_method"], "read")
        self.assertEqual(saved["prep_groups"][0]["positions"], [1, 2])
        store.consume.assert_called_once_with(read["id"])

    @staticmethod
    def coded_line(drug, usage=codes.MORNING, slots=()):
        text, code = usage
        return dict(_drug(drug, usage=text, code=code, slots=slots), per_day=2 if usage == codes.TWICE else 1)

    def coded_pair(self, *, old=(), new=(), first=codes.MORNING):
        def rows(slots):
            return [self.coded_line("A", first, slots), dict(self.coded_line("B", slots=slots), rp_no=2)]

        self.group.update(timings=[])
        self.source = self.w.create("2026-12-03", rows(old), prep_groups=[self.group])
        self.values = self.w.values("2026-12-29", rows(new))

    def check_all_times(self, old, new):
        self.coded_pair(old=old, new=new)
        chosen = self.adoption()
        group, = chosen["adopted"]["prep_groups"]
        self.assertEqual((group["positions"], group["timings"]), ([1, 2], ["morning"]))
        self.values["prep_groups"] = [self.group]
        saved = self.w.write("prescription.create", self.reviewed(chosen))["record"]
        self.assertEqual(codes._recorded(saved["lines"]), [(*codes.MORNING, list(new))] * 2)
        self.assertEqual(saved["prep_groups"][0]["timings"], [])
        self.assertEqual(codes._recorded(self.source["lines"]), [(*codes.MORNING, list(old))] * 2)

    def test_explicit_to_code_keeps_all_times_and_blank_rows(self):
        self.check_all_times(codes.AM, ())

    def test_code_to_explicit_preserves_recorded_morning(self):
        self.check_all_times((), codes.AM)

    def test_code_on_both_sides_keeps_all_times_and_blank_rows(self):
        self.check_all_times((), ())

    def test_coded_morning_cannot_override_clear_or_added_possible_member(self):
        self.coded_pair()
        chosen = self.adoption()
        protected = {"1": {"packing": {"morning": "cleared"}}}
        result = self.preview(protected=protected)
        self.assertFalse(result["proposals"]["prep_groups"])
        self.assertTrue(result["conflicts"])
        for usage in (codes.MORNING, codes.CLOCK, codes.EVENING):
            with self.subTest(usage=usage):
                self.values["lines"][2:] = [dict(self.coded_line("C", usage), rp_no=3)]
                result = self.preview()
                self.assertEqual(bool(result["proposals"]["prep_groups"]), usage == codes.EVENING)
                if usage != codes.EVENING:
                    self.assertIn("group_member_added", [item["reason"] for item in result["comparisons"]])
        del self.values["lines"][2:]
        self.values["prep_groups"] = [self.group]
        body = self.reviewed(chosen)
        body["read_carryover"] = dict(chosen, protected=protected)
        before = self.db.total_changes
        with self.assertRaises(InvalidFields):
            self.reviewed(body["read_carryover"])
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.create", body)
        self.assertEqual(self.db.total_changes, before)

    def test_an_older_direction_edition_cannot_authorize_packing_even_with_a_recorded_slot(self):
        rows = [dict(self.coded_line(name, slots=codes.AM), rp_no=n) for n, name in enumerate("AB", 1)]
        with patch.object(codes.usage_master, "EDITION", "20240301"):
            for row in rows:
                row["direction"]["edition"] = codes.usage_master.EDITION
            self.source = self.w.create("2026-12-03", rows, prep_groups=[dict(self.group, timings=[])])
        for current in ((), codes.AM):
            with self.subTest(current=current):
                lines = [dict(self.coded_line(name, slots=current), rp_no=n) for n, name in enumerate("AB", 1)]
                self.values = self.w.values("2026-12-29", lines)
                shown = self.preview()
                self.assertEqual(shown["proposals"]["prep_groups"], [])
                self.assertCountEqual([r["position"] for r in shown["comparisons"] if r["reason"] == "usage_changed"],
                                      [1, 2])

    def test_a_separate_drug_code_cannot_cover_an_extra_copy_at_the_same_time(self):
        rows = [dict(self.coded_line(name), rp_no=n) for n, name in enumerate("ABC", 1)]
        groups = [dict(self.group, timings=[]), dict(kind="separate", group_no=2, positions=[3], timings=[])]
        self.source = self.w.create("2026-12-03", rows, prep_groups=groups)
        self.values = self.w.values("2026-12-29", rows)
        shown = self.preview()
        self.assertCountEqual([(g["kind"], g["positions"]) for g in shown["proposals"]["prep_groups"]],
                              [("one_pack", [1, 2]), ("separate", [3])])
        self.values["lines"].append(dict(self.coded_line("C"), rp_no=4))
        before = self.db.total_changes
        revised = self.preview()
        self.assertEqual(revised["proposals"]["prep_groups"], [])
        self.assertEqual([r["added_positions"] for r in revised["comparisons"] if r["reason"] == "group_member_added"],
                         [[3, 4]])
        self.assertCountEqual([r["position"] for r in revised["holds"] if r["reason"] == "ambiguous_previous_match"],
                              [3, 4])
        self.assertEqual(self.db.total_changes, before)

    def test_group_with_different_hours_cannot_expand_morning_to_every_slot(self):
        self.coded_pair(first=codes.TWICE)
        chosen = self.adoption()
        group, = chosen["adopted"]["prep_groups"]
        self.assertEqual(group["timings"], ["morning"])
        self.values["prep_groups"] = [dict(self.group, timings=["morning"])]
        valid = self.reviewed(chosen)
        body = deepcopy(valid)
        body["values"]["prep_groups"] = [self.group]
        before = self.db.total_changes
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.preview", body)
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.create", body)
        self.assertEqual(self.db.total_changes, before)
        saved = self.w.write("prescription.create", valid)["record"]
        self.assertEqual(saved["prep_groups"][0]["timings"], ["morning"])

    def test_from_paper_scan(self):
        self.from_scan("rx", "paper_qr")

    def test_from_notebook_scan(self):
        self.from_scan("techo", "techo_qr")

    def confirm_source(self):
        old = [_drug(key, one_pack=True, started_on="2026-12-01", ended_on="2026-12-28") for key in "AB"]
        edited = self.w.update(self.source, lines=old, prep_groups=[self.group], mixes=[])
        self.source = self.w.write("prescription.confirm-periods",
                                   {"id": edited["prescription_id"], "expected_version": edited["version"]})["record"]

    def combined(self, kind, take_packing, *, dispensed_on="2026-12-29", link=False):
        self.confirm_source()
        routes = {"rx": "paper_qr", "techo": "techo_qr", None: "manual"}
        body = dict(values=self.values, read_carryover=dict(self.request(), entry_route=routes[kind]))
        if kind:
            body["read"], store = self.scan(kind, dispensed_on=dispensed_on)
        if link:
            body["expected_patient_version"] = self.db.execute(
                "SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
            body["dispensing_link"] = {"read_id": body["read"]["id"],
                                       "pairs": [{"source_position": i, "prescription_position": i} for i in (1, 2)]}
        before = deepcopy(body), self.db.total_changes
        shown = self.w.write("prescription.preview", dict(body, regular_starts=True))
        self.assertEqual(before, (body, self.db.total_changes))
        plan = shown["regular_starts"]
        self.assertIsNotNone(plan["carryover"], plan)
        self.assertEqual(len(plan["carryover"]["targets"]), 2)
        offer = shown["read_carryover"]
        if take_packing:
            self.assertEqual(offer["proposals"]["prep_groups"][0]["positions"], [1, 2])
            self.values["prep_groups"] = [self.group]
        for target in plan["carryover"]["targets"]:
            self.assertEqual((target["on"], target["through"]), ("2026-12-29", "2027-01-25"))
            self.values["lines"][target["target"]["number"] - 1].update(started_on=target["on"], ended_on=target["through"])
        body["read_carryover"].update(adopted=offer["proposals"] if take_packing else {},
                                      candidate_digest=offer["candidate_digest"])
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        body.update(carryover=plan["carryover"], period_origins=[{"origin": "auto"}] * 2,
                    period_context={"generation": 1, "auto_used": True}, expected_patient_version=version)
        reviewed = self.w.write("prescription.preview", body)
        self.assertEqual(reviewed["read_carryover"]["candidate_digest"], offer["candidate_digest"])
        self.assertTrue(reviewed["period_review"]["can_register"])
        self.assertFalse(reviewed["period_review"]["initial_checked"])
        request = self.w.request(**body, expected_period_digest=reviewed["period_review"]["digest"])
        return request, store if kind else None

    def save_dates(self, kind, packing):
        request, store = self.combined(kind, packing)
        saved = self.w.write("prescription.create", request)["record"]
        self.assertEqual(saved, self.w.write("prescription.create", request)["record"])
        self.assertFalse(saved.get("copied_from"))
        self.assertEqual(saved["entry_method"], "read" if kind else "manual")
        self.assertEqual(bool(saved["prep_groups"]), packing)
        self.assertIsNone(saved["period_confirmed_at"])
        self.assertEqual([line["started_on"] for line in saved["lines"]], ["2026-12-29"] * 2)
        if kind:
            store.consume.assert_called_once_with(request["read"]["id"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)

    def test_recovery_is_reported_per_enabled_module_and_cannot_be_requested(self):
        import homecare_api
        import homecare_modules
        import pharmacy_onetime_store as onetime

        def meta(**params):
            return homecare_api.read(self.db, "meta", params, registry=kit.REGISTRY)

        self.assertNotIn("module_recovery", meta(module_recovery={"pharmacy": ["onetime"]}))
        with patch.object(onetime, "RECOVERY", True):
            self.assertEqual(meta()["module_recovery"], {"pharmacy": ["onetime"]})
            with patch.object(registration, "RECOVERY", True):
                self.assertEqual(meta()["module_recovery"], {"pharmacy": ["onetime", "read_carryover"]})
                without = homecare_modules.Registry([], bundled=kit.REGISTRY.bundled)
                self.assertNotIn("module_recovery", homecare_api.read(self.db, "meta", {}, registry=without))
        with patch.object(registration, "RECOVERY", True):
            self.assertEqual(meta()["module_recovery"], {"pharmacy": ["read_carryover"]})

    def test_recovery_blocks_old_adoption_and_date_only_paths_before_writing(self):
        request, _ = self.combined(None, True)
        before, total = deepcopy(request), self.db.total_changes
        with patch.object(registration, "RECOVERY", True):
            for op in ("prescription.preview", "prescription.create"):
                dates_only = {k: v for k, v in request.items() if k != "read_carryover"}
                for fields in (request, dates_only, {k: v for k, v in dates_only.items() if k != "carryover"}):
                    with self.subTest(op=op, fields=list(fields)), self.assertRaises(InvalidFields) as error:
                        self.w.write(op, fields)
                    self.assertEqual(error.exception.fields, ["read_carryover.disabled"])
        self.assertEqual((request, self.db.total_changes), (before, total))

    def test_recovery_keeps_manual_packing_and_starts_and_a_successful_replay(self):
        request, _ = self.combined(None, True)
        saved = self.w.write("prescription.create", request)["record"]
        with patch.object(registration, "RECOVERY", True):
            self.assertEqual(self.w.write("prescription.create", request)["record"], saved)
            values = self.w.values("2027-01-26", [_drug(k, started_on="2027-01-27") for k in "AB"],
                                   prep_groups=[self.group])
            manual = self.w.write("prescription.create", self.w.request(values))["record"]
            self.assertEqual([r["started_on"] for r in manual["lines"]], ["2027-01-27"] * 2)
            self.assertEqual(manual["prep_groups"][0]["positions"], [1, 2])

    def test_recovery_keeps_the_original_scan_but_offers_no_new_dates_or_packing(self):
        self.confirm_source()
        with patch.object(registration, "RECOVERY", True):
            for kind, route in ((None, "manual"), ("rx", "paper_qr"), ("techo", "techo_qr")):
                with self.subTest(kind=kind):
                    body = dict(values=self.values, regular_starts=True,
                                read_carryover=dict(self.request(), entry_route=route, preview=True))
                    if kind:
                        body["read"], store = self.scan(kind)
                    if kind == "techo":
                        body["dispensing_link"] = {"read_id": body["read"]["id"]}
                        body["expected_patient_version"] = self.db.execute(
                            "SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
                    original, total = deepcopy(body), self.db.total_changes
                    shown = self.w.write("prescription.preview", body)
                    offer = shown["read_carryover"]
                    self.assertTrue(offer["disabled"])
                    self.assertIsNone(offer["candidate_digest"])
                    self.assertFalse(any(offer["proposals"].values()))
                    self.assertFalse(any(line["eligible"] for line in offer["continuation"]))
                    self.assertIsNone(shown["regular_starts"]["carryover"])
                    self.assertEqual((body, self.db.total_changes), (original, total))
                    if kind:
                        store.consume.assert_not_called()

    def test_recovery_rejects_an_automatic_selection_before_notebook_pairing(self):
        body, store = self.pending_book()
        total = self.db.total_changes
        with patch.object(registration, "RECOVERY", True), self.assertRaises(InvalidFields) as error:
            self.w.write("prescription.preview", body)
        self.assertEqual(error.exception.fields, ["read_carryover.disabled"])
        store.consume.assert_not_called()
        self.assertEqual(self.db.total_changes, total)

    def test_manual_periods_without_packing(self):
        self.save_dates(None, False)

    def test_paper_periods_and_packing(self):
        self.save_dates("rx", True)

    def test_notebook_periods_without_packing(self):
        self.save_dates("techo", False)

    def test_before_pair_selection_offers_do_not_authorize_registration(self):
        self.confirm_source()
        read, store = self.scan("techo")
        body = dict(values=self.values, read=read, dispensing_link={"read_id": read["id"]},
                    expected_patient_version=self.db.execute(
                        "SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0],
                    read_carryover=dict(self.request(), entry_route="techo_qr", preview=True))
        before = self.db.total_changes
        first = self.w.write("prescription.preview", body)
        self.assertIsNone(first["digest"])
        self.assertNotIn("regular_starts", first)
        self.assertEqual(first["read_carryover"]["proposals"]["prep_groups"][0]["positions"], [1, 2])
        selected = self.w.write("prescription.preview", dict(body, regular_starts=True))
        self.assertIsNone(selected["digest"])
        self.assertEqual(selected["read_carryover"], first["read_carryover"])
        self.assertEqual(len(selected["regular_starts"]["carryover"]["targets"]), 2)
        missing = dict(self.w.request(**body), expected_digest=first["read_carryover"]["candidate_digest"])
        with self.assertRaises(InvalidFields) as error:
            self.w.write("prescription.create", missing)
        self.assertEqual(error.exception.fields, ["dispensing_link.pairs"])
        store.consume.assert_not_called()
        self.assertEqual(before, self.db.total_changes)

    def pending_book(self, *, packing=True):
        self.confirm_source()
        read, store = self.scan("techo")
        body = dict(values=self.values, read=read, dispensing_link={"read_id": read["id"]},
                    expected_patient_version=self.db.execute(
                        "SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0],
                    read_carryover=dict(self.request(), entry_route="techo_qr", preview=True))
        offered = self.w.write("prescription.preview", dict(body, regular_starts=True))
        plan, prep = offered["regular_starts"]["carryover"], offered["read_carryover"]
        for target in plan["targets"]:
            line = self.values["lines"][target["target"]["number"] - 1]
            line.update(started_on=target["on"], ended_on=target["through"])
        if packing:
            self.values["prep_groups"] = [self.group]
        del body["read_carryover"]["preview"]
        body["read_carryover"].update(candidate_digest=prep["candidate_digest"],
                                      adopted=prep["proposals"] if packing else {})
        body.update(carryover=plan, period_origins=[{"origin": "auto"}] * 2,
                    period_context={"generation": 1, "auto_used": True})
        return body, store

    def test_pending_notebook_verifies_dates_for_summary_only(self):
        body, store = self.pending_book()
        original, changes = deepcopy(body), self.db.total_changes
        default = self.w.write("prescription.preview", body)
        shown = self.w.write("prescription.preview", dict(body, entry_summary=True))
        summary = shown.pop("entry_summary")["administration"]
        self.assertEqual(shown.pop("zero_dispense")["status"], "ok")
        self.assertEqual((summary["continuable_count"], summary["individual_count"]), (1, 0))
        self.assertEqual(summary["start_date_groups"][0]["started_on"], "2026-12-29")
        self.assertEqual(default, shown)
        self.assertIsNone(shown["digest"])
        self.assertNotIn("period_review", shown)
        self.assertEqual((body, self.db.total_changes), (original, changes))
        store.consume.assert_not_called()
        body["dispensing_link"]["pairs"] = [{"source_position": i, "prescription_position": i} for i in (1, 2)]
        paired = self.w.write("prescription.preview", dict(body, entry_summary=True))
        self.assertTrue(paired["digest"])
        self.assertTrue(paired["period_review"]["can_register"])
        self.assertEqual(paired["entry_summary"]["administration"], summary)

    def test_pending_notebook_does_not_promote_unproven_or_typed_dates(self):
        body, store = self.pending_book(packing=False)
        before = self.db.total_changes

        def counts(request):
            shown = self.w.write("prescription.preview", dict(request, entry_summary=True))
            self.assertIsNone(shown["digest"])
            self.assertNotIn("period_review", shown)
            result = shown["entry_summary"]["administration"]
            return result["continuable_count"], result["individual_count"], result["undecided_count"]

        self.assertEqual(counts(body), (1, 0, 0))
        for field in ("read_carryover", "carryover", "period_context"):
            with self.subTest(field=field):
                self.assertEqual(counts({k: v for k, v in body.items() if k != field}), (0, 0, 1))
        bad = dict(body["read_carryover"], candidate_digest="0" * 64)
        self.assertEqual(counts(dict(body, read_carryover=bad)), (0, 0, 1))
        self.assertEqual(counts(dict(body, period_origins=[{"origin": "manual"}] * 2)), (0, 1, 0))
        for line in self.values["lines"]:
            line.update(started_on="2026-12-30", ended_on="2027-01-26")
        self.assertEqual(counts(body), (0, 0, 1))
        self.assertEqual(before, self.db.total_changes)
        store.consume.assert_not_called()

    def test_pending_notebook_clear_is_individual_before_and_after_pairing(self):
        body, store = self.pending_book(packing=False)
        for line in self.values["lines"]:
            line.update(started_on=None, ended_on=None)
        del body["carryover"], body["read_carryover"]
        body.update(period_origins=[{"origin": "cleared"}] * 2, entry_summary=True)
        shown = self.w.write("prescription.preview", body)
        before = shown["entry_summary"]["administration"]
        self.assertEqual((before["individual_count"], before["continuable_count"]), (1, 0))
        self.assertIsNone(shown["digest"])
        self.assertNotIn("period_review", shown)
        body["dispensing_link"]["pairs"] = [{"source_position": i, "prescription_position": i} for i in (1, 2)]
        paired = self.w.write("prescription.preview", body)
        self.assertEqual(paired["entry_summary"]["administration"], before)
        store.consume.assert_not_called()

    def test_pending_previous_revision_does_not_block_the_rest_of_the_preview(self):
        body, _ = self.pending_book()
        changed = self.w.update(self.source, note="合成の変更")
        self.assertTrue(changed["period_confirmed_at"])
        self.assertGreater(changed["version"], self.source["version"])
        default = self.w.write("prescription.preview", body)
        shown = self.w.write("prescription.preview", dict(body, entry_summary=True))
        dosing = shown.pop("entry_summary")["administration"]
        self.assertEqual(shown.pop("zero_dispense")["status"], "ok")
        self.assertEqual((dosing["continuable_count"], dosing["undecided_count"]), (0, 1))
        self.assertEqual(shown, default)

    def test_paired_pending_registration_choice_keeps_the_preview_only(self):
        body, store = self.pending_book()
        self.w.create("2026-12-29", [_drug("C")], kind="temporary")
        body["dispensing_link"]["pairs"] = [{"source_position": i, "prescription_position": i} for i in (1, 2)]
        default = self.w.write("prescription.preview", body)
        self.assertIn("registration", default)
        self.assertIsNone(default["digest"])
        shown = self.w.write("prescription.preview", dict(body, entry_summary=True))
        dosing = shown.pop("entry_summary")["administration"]
        self.assertEqual(shown.pop("zero_dispense")["status"], "ok")
        # 後から同日の処方が増え、登録時の照合でも採用できなくなった日付は手入力ではない。
        self.assertEqual((dosing["undecided_count"], dosing["individual_count"]), (1, 0))
        self.assertEqual(shown, default)
        selected = dict(action="separate", reason="distinct", review=default["registration"]["review"])
        with self.assertRaises(InvalidFields) as error:
            self.w.write("prescription.preview", dict(body, entry_summary=True, registration_choice=selected))
        self.assertEqual(error.exception.fields, ["carryover"])
        store.consume.assert_not_called()

    def test_same_notebook_read_links_once_with_start_dates_and_packing(self):
        request, store = self.combined("techo", True, dispensed_on="2026-12-30", link=True)
        wrong = dict(request, dispensing_link=dict(request["dispensing_link"], read_id="z" * 24))
        before = self.db.total_changes
        with self.assertRaises(InvalidFields) as error:
            self.w.write("prescription.create", wrong)
        self.assertEqual(error.exception.fields, ["dispensing_link"])
        self.assertEqual(before, self.db.total_changes)
        result = self.w.write("prescription.create", request)
        saved = result["record"]
        self.assertEqual([line["started_on"] for line in saved["lines"]], ["2026-12-29"] * 2)
        self.assertTrue(saved["prep_groups"])
        self.assertIsNone(saved["period_confirmed_at"])
        source = self.db.execute("SELECT read_source_id FROM pharmacy_read_prescriptions WHERE prescription_id=?",
                                 (saved["prescription_id"],)).fetchone()[0]
        self.assertEqual(source, result["dispensing_source"]["read_source_id"])
        self.assertEqual(saved, self.w.write("prescription.create", request)["record"])
        store.consume.assert_called_once_with(request["read"]["id"])

    def test_notebook_start_is_the_day_after_confirmed_end_not_issue_or_dispensing(self):
        self.values["issued_on"] = "2026-12-27"
        request, _ = self.combined("techo", False, dispensed_on="2026-12-28")
        saved = self.w.write("prescription.create", request)["record"]
        self.assertEqual((saved["issued_on"], saved["dispensed_on"]), ("2026-12-27", "2026-12-28"))
        self.assertEqual([line["started_on"] for line in saved["lines"]], ["2026-12-29"] * 2)

    def test_explicit_clear_holds_the_rp_without_changing_packing(self):
        self.confirm_source()
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        shown = self.w.write("prescription.preview", dict(
            values=self.values, regular_starts=True, read_carryover=self.request(), expected_patient_version=version,
            period_origins=[{"origin": "cleared"}, {"origin": "unknown_draft"}],
            period_context={"generation": 2, "auto_used": False}))
        self.assertIsNone(shown["regular_starts"]["carryover"])
        self.assertTrue(shown["read_carryover"]["proposals"]["prep_groups"])

    def test_paper_requires_verified_offer_and_same_scan(self):
        from dataclasses import replace
        request, store = self.combined("rx", False)
        before = self.db.total_changes
        for field in ("read_carryover", "read"):
            with self.subTest(field=field), self.assertRaises(InvalidFields):
                self.w.write("prescription.create", {k: v for k, v in request.items() if k != field})
        for field, value in (("candidate_digest", None), ("preview", True)):
            with self.subTest(field=field), self.assertRaises(InvalidFields):
                self.w.write("prescription.create", dict(request, read_carryover={
                    **request["read_carryover"], field: value}))
        held = store.read.return_value
        store.read.return_value = replace(held, carryover_guards=(("281", 2, "one_pack"),))
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.create", request)
        self.assertEqual(self.db.total_changes, before)
        store.consume.assert_not_called()

    def test_late_delivery_conflict_stops_every_read_route_without_consuming_a_scan(self):
        # 交付記録自体の結合と解除は PeriodDeliveryReview で確認する。ここでは同じ判定を各受付経路に渡す。
        for kind in ("rx", "techo", None):
            with self.subTest(kind=kind):
                case = ReadCarryoverApi()
                self.addCleanup(case.doCleanups)
                case.setUp()
                body, store = case.combined(kind, True)
                before = list(case.db.iterdump())
                conflict = [(1, ("synthetic-late-delivery", ["delivery_conflict"]))]
                with patch("pharmacy_carryover_evidence._dispensing", return_value=conflict):
                    with self.assertRaises(InvalidFields) as error:
                        case.w.write("prescription.create", body)
                    self.assertIn("carryover", error.exception.fields)
                self.assertEqual(list(case.db.iterdump()), before)
                if store:
                    store.consume.assert_not_called()

    def test_manual_edited_or_stale_basis_is_not_an_auto_period(self):
        request, _ = self.combined(None, False)
        for origin in ("manual", "cleared", "manual_retype_auto"):
            edited = deepcopy(request)
            edited["period_origins"][0]["origin"] = origin
            with self.subTest(origin=origin), self.assertRaises(InvalidFields):
                self.w.write("prescription.create", edited)
        self.w.update(self.source, note="合成の更新")
        before = self.db.total_changes
        with self.assertRaises((Conflict, InvalidFields)):
            self.w.write("prescription.create", request)
        self.assertEqual(self.db.total_changes, before)

    def test_unresolved_paper_holds_the_whole_rp_and_preserves_manual_entries(self):
        from dataclasses import replace
        self.confirm_source()
        read, store = self.scan("rx")
        store.read.return_value = replace(store.read.return_value, carryover_guards=(("281", 2, "one_pack"),))
        body = dict(values=self.values, read=read, regular_starts=True,
                    read_carryover=dict(self.request(), entry_route="paper_qr"))
        initial = deepcopy(body)
        preview = self.w.write("prescription.preview", body)
        self.assertEqual(body, initial)
        self.assertIsNone(preview["regular_starts"]["carryover"])
        self.assertEqual(preview["read_carryover"]["proposals"]["prep_groups"], [])
        self.assertTrue(preview["read_carryover"]["unresolved_checks"])
        store.consume.assert_not_called()

    def test_preview_register_once_and_reject_correction_input(self):
        before = self.db.total_changes
        request = self.adoption()
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(request["adopted"]["prep_groups"][0]["positions"], [1, 2])
        self.values["prep_groups"] = [self.group]
        with self.assertRaises(InvalidFields):
            self.w.request(self.values, read_carryover=request)
        body = self.reviewed(request)
        created = self.w.write("prescription.create", body)["record"]
        self.assertFalse(created.get("copied_from"))
        self.assertIsNone(created["period_confirmed_at"])
        self.assertEqual(self.w.write("prescription.create", body)["record"], created)
        key = created["prescription_id"]
        audits = list(self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                                      "AND entity_id=?", (key,)))
        self.assertEqual(len(audits), 1)
        self.assertEqual(json.loads(audits[0][0])["read_carryover"]["adopted"], request["adopted"])
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.update", dict(id=key, values={"note": "合成"}, expected_version=created["version"],
                                                      read_carryover=request))

    def test_applied_exclusion_is_verified_against_unmodified_offer(self):
        self.source = self.w.create("2026-12-02", [_drug("A", pack_exclusion="preference"), _drug("B")])
        request = self.adoption()
        self.assertEqual(len(request["adopted"]["pack_exclusions"]), 1)
        self.values["lines"][0]["pack_exclusion"] = "preference"
        body = self.reviewed(request)
        record = self.w.write("prescription.create", body)["record"]
        self.assertEqual(record["lines"][0]["pack_exclusion"], "preference")

    def test_reuse_resolved_draft_source_and_recheck_merge_on_save(self):
        queries = []
        self.db.set_trace_callback(queries.append)
        try:
            offered = self.adoption()
        finally:
            self.db.set_trace_callback(None)
        self.assertEqual(sum("SELECT merged_into FROM pharmacy_rx_sources" in q for q in queries), 1)
        self.assertTrue(offered["adopted"]["prep_groups"])
        sources = registration.sources
        old = sources.find(self.db, self.values["institution"], self.values["department"])
        with transaction(self.db):
            target = sources.link_or_create_tx(self.db, "合成統合先", self.values["department"])
        merged = sources.merge(self.db, old, target, "合成の統合", expected_version=1, actor=self.w.actor)
        self.values["institution"] = "合成統合先"
        request = self.adoption()
        self.assertEqual(request["adopted"], offered["adopted"])
        self.assertNotEqual(request["candidate_digest"], offered["candidate_digest"])
        self.values["prep_groups"] = [self.group]
        body = self.reviewed(request)
        sources.unmerge(self.db, old, "合成の解除", expected_version=merged["version"], actor=self.w.actor)
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.create", body)

    def test_earlier_or_stale_partner_cannot_replace_actual_comparison(self):
        request = self.adoption()
        self.values["prep_groups"] = [self.group]
        body = self.reviewed(request)
        self.w.create("2026-12-02", self.lines, prep_groups=[self.group])
        before = self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0]
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.create", body)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], before)
        with self.assertRaises(InvalidFields):
            self.preview()

    def test_manual_protection_json_keys_and_mismatched_claim(self):
        result = self.preview(protected={"1": {"packing": {"morning": "cleared"}}})
        self.assertFalse(result["proposals"]["prep_groups"])
        self.assertTrue(result["conflicts"])
        with self.assertRaises(InvalidFields):
            self.preview(line_matches=[{"position": 2, "previous_position": 1}])
        with self.assertRaises(InvalidFields):
            self.preview(entry_route=[])
        with self.assertRaises(InvalidFields):
            self.preview(preview=1)

    def test_only_temporary_cells_are_held_and_a_temporary_exclusion_is_not_reused(self):
        import test_pharmacy_onetime_store as fixture
        case = fixture.OnetimeStore()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.w = case.w
        self.source = case.marked()
        self.values = self.w.values(fixture.THIRD, fixture._lines(fixture.THIRD))
        result = self.preview()
        self.assertEqual([g["timings"] for g in result["proposals"]["prep_groups"]], [["morning"]])
        lines = fixture._lines(fixture.SECOND)
        lines[0]["pack_exclusion"] = "preference"
        groups = [fixture._group(1, "one_pack", ["evening", "morning"], 2)]
        self.source = case.register(case.first, "2026-11-02", lines=lines, groups=groups, history=True,
                                    onetime={"exclusion_positions": [1]})
        result = self.preview()
        self.assertFalse(result["proposals"]["pack_exclusions"])

    def test_no_partner_holds_and_explicit_packing_blocks_the_whole_group(self):
        from test_pharmacy_medication_changes import _packing
        self.values["instructions"] = [_packing(1)]
        result = self.preview()
        self.assertFalse(result["proposals"]["prep_groups"])
        self.assertTrue(result["conflicts"])
        self.values["institution"] = "合成の別施設"
        result = self.preview()
        self.assertIsNone(result["candidate_digest"])
        self.assertTrue(result["holds"])

    def test_processing_requires_the_whole_previous_group_and_exact_times(self):
        self.lines = [_drug(k, slots=("morning", "evening")) for k in "AB"]
        self.values = self.w.values("2026-12-29", self.lines)
        group = dict(self.group, kind="crush")
        self.source = self.w.create("2026-12-03", self.lines, prep_groups=[group])
        request = self.adoption()
        self.assertEqual(len(request["adopted"]["processing_candidates"]), 2)
        for slots in (["evening"], []):
            self.values["prep_groups"] = [dict(group, timings=slots)]
            with self.assertRaises(InvalidFields):
                self.reviewed(request)
        self.values["prep_groups"] = [group]
        only_one = deepcopy(request)
        only_one["adopted"]["processing_candidates"].pop()
        with self.assertRaises(InvalidFields):
            self.reviewed(only_one)
        created = self.w.write("prescription.create", self.reviewed(request))["record"]
        self.assertEqual(created["prep_groups"][0]["positions"], [1, 2])
