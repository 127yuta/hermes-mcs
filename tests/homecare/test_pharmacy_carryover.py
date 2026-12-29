"""#1764 合成の一時DBで、処方・版・時点ごとの引継ぎと再照合を検証する。"""
from copy import deepcopy
from itertools import product
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_api as api
import pharmacy_carryover as carry
import pharmacy_prescriptions as prescriptions
from rx_timeline_cases import CASES, replay
import test_pharmacy_care_transitions as care
from test_pharmacy_medication_changes import _drug, _item, _packing, _ref, _world


def _group(number, *members, timings=(), kind="one_pack"):
    return {"kind": kind, "group_no": number, "positions": list(members), "timings": list(timings)}


def _references(old, draft, order):
    """固定した #1748 のサーバー内応答。元行を名前・今回順から求めない。"""
    matches = []
    for i, pos in enumerate(order, 1):
        ref = dict(_ref(old, pos), stored_position=pos) if pos else None
        matches.append({"position": i, "source": ref, "reasons": [] if ref else ["no_unique_match"]})
    return {"patient_id": old["patient_id"], "current": draft.get("prescription_id"),
            "current_version": draft.get("version", draft.get("current_version")), "matches": matches, "unresolved": []}


def _rows(result):
    return {r["row_key"]: r for r in result["rows"]}


def _pack(row, timing="morning"):
    return [(r["starts_on"], r["ends_on"], r["eligible"]) for r in row["packing"] if r["timing"] == timing]


class TestCarryover(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.context = SimpleNamespace(allowed=None, care_events=None)
        self.actor = self.w.actor

    def previous(self, drugs, *, start="2026-12-18", **fields):
        self.patient = self.w.pid
        old = self.w.create(start, [dict(line, started_on=start) for line in drugs], **fields)
        return prescriptions.confirm_periods(self.db, old["prescription_id"], expected_version=old["version"],
                                             registry=kit.REGISTRY, actor=self.actor)

    def draft(self, drugs, *, day="2027-01-01", **fields):
        return prescriptions.draft(self.db, self.w.values(day, drugs, **fields))

    def read(self, old, draft, keys, order, *, refs=None, **kwargs):
        refs = refs or _references(old, draft, order)
        before, changes = deepcopy(draft), self.db.total_changes
        try:
            return carry.read(self.db, draft, refs, self.context, row_keys=list(keys), **kwargs)
        finally:
            self.assertEqual(changes, self.db.total_changes)
            self.assertEqual(draft, before)

    def count(self, old, pos=1):
        line = old["lines"][pos - 1]
        values = {key: line[key] for key in ("drug_name", "code_system", "drug_code")}
        values.update(patient_id=self.w.pid, quantity=7, unit="錠", reuse=True)
        return api.write(self.db, "residual.save", {"values": values}, actor=self.actor)["record"]

    def test_fixed_l01_physical_pack_date_group_and_pack_group_are_independent(self):
        seen = set()
        for variant in CASES["L01"]["variants"]:
            with self.subTest(variant=variant["id"]):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                case = replay("L01", variant["id"])
                lines, entry, previous = case["lines"], case["entry"], case["previous"]
                same = lines["A"]["rp"] == lines["B"]["rp"]
                shared = lines["A"]["group"] == lines["B"]["group"]
                present = case["stock"][0]["state"] == "present"
                seen.add((same, shared, present))
                groups = [_group(1, 1, 2)] if shared else [_group(1, 1), _group(2, 2)]
                groups.append(_group(len(groups) + 1, 3))
                old = self.previous([_drug("A"), _drug("B", 1 if same else 2), _drug("D", 2 if same else 3)],
                                    start=previous["started_on"], prep_groups=groups)
                self.count(old)
                targets = (1, 2) if shared else (2,)
                pack = care.CareTransitions.observe(self, old, positions=targets)
                if not present:
                    care.CareTransitions.observe(self, old, previous=pack, cancelled=True)
                # 前回の朝の包と今回の夕を識別する。時点を変えたBに朝の元行を割り当てない。
                change = _item(entry["relation"], start=entry["issued_on"], first_timing=entry["timing"]["B"],
                               previous=_ref(old, 2), role="continue", position=3, ends_on="2027-01-31")
                temp = _item(start=entry["issued_on"], position=2, ends_on="2027-01-06")
                draft = self.draft([_drug("D"), _drug("C", 2, days=lines["C"]["days"]),
                                    _drug("B", 3, slots=("evening",)), _drug("A", 4, days=entry["prescribed_days"]["A"])],
                                   day=entry["issued_on"], changes=[temp, change])
                rows = _rows(self.read(old, draft, "DCBA", [3, None, None, 1]))
                self.assertEqual(rows["A"]["quantity"]["current"]["days"], 28)
                self.assertFalse(rows["A"]["period"]["eligible"])
                self.assertEqual(rows["A"]["packing"][0]["eligible"], not shared)
                self.assertFalse(rows["B"]["packing"][0]["eligible"])
                self.assertFalse(rows["C"]["period"]["eligible"])
                self.assertEqual(rows["C"]["quantity"]["current"]["days"], 3)
                self.assertTrue(rows["D"]["packing"][0]["eligible"])
                self.assertEqual(rows["D"]["period"]["next_start"], "2027-01-04")
                self.assertFalse(any(row["quantity"]["eligible"] for row in rows.values()))
                self.assertEqual(any(e["kind"] == "home-observations" for e in rows["A"]["evidence"]), shared and present)
        self.assertEqual(seen, set(product((False, True), repeat=3)))

    def test_l01_eight_combinations_include_a_shared_sibling_and_an_independent_drug(self):
        for residual, change, temporary in product((False, True), repeat=3):
            with self.subTest(residual=residual, change=change, temporary=temporary):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous([_drug(k, i, days=14) for i, k in enumerate("ABED", 1)],
                                    prep_groups=[_group(1, 1), _group(2, 2, 3), _group(3, 4)])
                if residual:
                    self.count(old)
                drugs = [_drug(k, i) for i, k in enumerate("DEBA", 1)]
                changes = []
                if change:
                    changes.append(_item("stop", start="2027-01-04", previous=_ref(old, 2)))
                if temporary:
                    drugs.append(_drug("C", 5, days=3))
                    changes.append(_item(position=5, start="2027-01-01", ends_on="2027-01-03"))
                draft = self.draft(drugs, changes=changes)
                rows = _rows(self.read(old, draft, "DEBAC" if temporary else "DEBA", [4, 3, 2, 1] + [None] * temporary))
                self.assertEqual(rows["A"]["period"]["eligible"], not residual)
                self.assertTrue(rows["A"]["packing"][0]["eligible"])
                for key in "BE":
                    self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-03", True),
                                                       ("2027-01-04", "2027-01-28", False)] if change else
                                     [("2027-01-01", "2027-01-28", True)])
                self.assertEqual(rows["B"]["period"]["eligible"], not change)
                self.assertTrue(rows["E"]["period"]["eligible"])
                self.assertEqual(rows["D"]["period"]["next_start"], "2027-01-01")
                self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])
                if temporary:
                    self.assertIn("temporary", rows["C"]["period"]["reasons"])

    def test_extension_and_new_reservation_recheck_only_the_shared_evening(self):
        def drugs(days):
            return [_drug(k, i, days=days, slots=("morning", "evening"), amount="2") for i, k in enumerate("AB", 1)]
        old = self.previous(drugs(14), prep_groups=[_group(1, 1, 2, timings=["evening"]),
                                                   _group(2, 1, timings=["morning"]), _group(3, 2, timings=["morning"])])
        short, long = self.draft(drugs(14)), self.draft(drugs(28))
        before = self.read(old, long, "AB", [1, 2])
        self.assertEqual(before, self.read(old, long, "AB", [1, 2], revision=before["revision"]))
        self.assertFalse(before["approval"] or before["actual"])
        self.w.create("2026-12-26", [_drug("F")], kind="temporary",
                      changes=[_item("stop", start="2027-01-15", previous=_ref(old), timings=["evening"])])
        with self.assertRaises(Conflict):
            self.read(old, long, "AB", [1, 2], revision=before["revision"])
        short_rows = _rows(self.read(old, short, "AB", [1, 2]))
        self.assertTrue(short_rows["A"]["period"]["eligible"])
        longer = self.read(old, long, "AB", [1, 2])
        rows = _rows(longer)
        for key in "AB":
            self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-28", True)])
            self.assertEqual(_pack(rows[key], "evening"), [("2027-01-01", "2027-01-14", True),
                                                           ("2027-01-15", "2027-01-28", False)])
        self.assertIn("stop", rows["A"]["period"]["reasons"])
        self.assertTrue(rows["B"]["period"]["eligible"])
        kit.visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "staff_id": self.actor,
                          "kind": "pharmacy.home_visit", "visit_date": "2027-01-08"}, actor=self.actor)
        self.assertEqual(longer, self.read(old, long, "AB", [1, 2], revision=longer["revision"]))

    def test_limited_pack_explicit_removal_and_edited_dates_are_not_overwritten(self):
        old = self.previous([_drug(k, i, days=14) for i, k in enumerate("ABCD", 1)],
                            prep_groups=[_group(1, 1), _group(2, 2), _group(3, 4)],
                            instructions=[_packing(3, starts_on="2026-12-18", ends_on="2026-12-31")])
        draft = self.draft([_drug("C"), _drug("A", 2, days=21), _drug("D", 3, started_on="2027-01-02"),
                            _drug("B", 4)], instructions=[_packing(4)])
        rows = _rows(self.read(old, draft, "CADB", [3, 1, 4, 2],
                               protected={"A": {"packing": "cleared", "quantity": "manual"}}))
        self.assertEqual(rows["A"]["quantity"]["current"]["days"], 21)
        self.assertFalse(rows["A"]["packing"][0]["eligible"])
        self.assertTrue(rows["A"]["period"]["eligible"])
        self.assertIn("packing_conflict", rows["B"]["packing"][0]["reasons"])
        self.assertIn("limited_packing", rows["C"]["packing"][0]["reasons"])
        self.assertIn("period_conflict", rows["D"]["period"]["reasons"])
        self.assertTrue(rows["D"]["packing"][0]["eligible"])

    def test_same_product_two_times_ambiguous_count_inquiry_and_same_day_paper(self):
        old = self.previous([_drug("A", days=14), _drug("A", 2, slots=("evening",), days=14),
                             _drug("D", 3, days=14)], prep_groups=[_group(1, 1), _group(2, 2), _group(3, 3)])
        draft = self.draft([_drug("A", slots=("evening",)), _drug("D", 2), _drug("A", 3)])
        self.count(old)
        rows = _rows(self.read(old, draft, "EDM", [2, 3, 1]))
        for key, pos in (("M", 1), ("E", 2)):
            self.assertEqual(rows[key]["source"]["position"], pos)
            self.assertIn("multiple_lines", rows[key]["period"]["reasons"])
            self.assertTrue(rows[key]["packing"][0]["eligible"])
        self.assertTrue(rows["D"]["period"]["eligible"])
        self.w.write("inquiry.save", {"values": {"patient_id": self.patient, "prescription_id": old["prescription_id"],
                     "kind": "inquiry", "category": "residual", "target_drug": "合成薬A", "content": "合成の未照合"}})
        rows = _rows(self.read(old, draft, "EDM", [2, 3, 1]))
        self.assertIn("inquiry_pending", rows["E"]["period"]["reasons"])
        self.assertTrue(rows["D"]["period"]["eligible"])
        self.w.create("2027-01-01", [_drug("A", slots=("evening",))], kind="temporary", institution="合成別院")
        rows = _rows(self.read(old, draft, "EDM", [2, 3, 1]))
        self.assertIn("same_day", rows["E"]["packing"][0]["reasons"])
        self.assertTrue(rows["M"]["packing"][0]["eligible"] and rows["D"]["period"]["eligible"])

    def test_period_confirmation_survives_correction_but_not_carryover(self):
        old = self.previous([_drug("A", days=14), _drug("B", 2, days=14)], prep_groups=[_group(1, 1), _group(2, 2)])
        changed = self.w.update(old, lines=[_drug("A", days=14, amount="2", started_on="2026-12-18", one_pack=True),
                                            _drug("B", 2, days=14, started_on="2026-12-18", one_pack=True)],
                                prep_groups=old["prep_groups"], mixes=[])
        self.assertEqual(changed["period_confirmed_at"], old["period_confirmed_at"])
        draft = self.draft([_drug("B"), _drug("A", 2, amount="2")])
        with self.assertRaises(Conflict):
            self.read(old, draft, "BA", [2, 1])
        rows = _rows(self.read(changed, draft, "BA", [2, 1]))
        self.assertIn("corrected_course", rows["A"]["period"]["reasons"])
        self.assertFalse(rows["A"]["packing"][0]["eligible"])
        self.assertTrue(rows["B"]["period"]["eligible"])
        self.assertTrue(rows["B"]["packing"][0]["eligible"])

    def test_before_start_gap_backdated_conflict_and_withdrawal(self):
        old = self.previous([_drug("A", days=14), _drug("B", 2, days=14)], prep_groups=[_group(1, 1), _group(2, 2)])
        draft = self.draft([_drug("A"), _drug("B", 2)], day="2027-01-04")
        changes = [_item("stop", start="2026-12-10", previous=_ref(old, 1)),
                   _item("hold", start="2026-12-10", previous=_ref(old, 1)),
                   _item("hold", start="2027-01-02", previous=_ref(old, 2), ends_on="2027-01-03")]
        order = self.w.create("2027-01-08", [_drug("Z")], kind="temporary", changes=changes)
        rows = _rows(self.read(old, draft, "AB", [1, 2]))
        self.assertIn("conflict", rows["A"]["period"]["reasons"])
        self.assertIn("hold", rows["B"]["period"]["reasons"])
        self.w.update(order, medication_changes=[], medication_withdrawals=[
            {"number": i, "reason": "correction"} for i in (1, 2, 3)])
        for row in self.read(old, draft, "AB", [1, 2])["rows"]:
            self.assertNotIn("intervening_change", row["period"]["reasons"])

    def test_scope_ambiguous_stale_and_unavailable_do_not_guess_or_write(self):
        old = self.previous([_drug("A", days=14)], prep_groups=[_group(1, 1)])
        draft = self.draft([_drug("A")])
        self.context.allowed = set()
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(old, draft, "A", [1])
        self.context.allowed = None
        other = kit.patient(self.db, self.actor)["patient_id"]
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(old, dict(draft, patient_id=other), "A", [1])
        with patch("pharmacy_residual_evidence.read", side_effect=sqlite3.OperationalError("synthetic")):
            result = self.read(old, draft, "A", [1])
        self.assertEqual(result["history"]["residuals"], "failed")
        self.assertIn("history_unchecked", result["rows"][0]["period"]["reasons"])
        self.assertFalse(result["rows"][0]["packing"][0]["eligible"])
        duplicate = self.draft([_drug("A"), _drug("A", 2)])
        rows = self.read(old, duplicate, "AB", [1, 1])["rows"]
        self.assertTrue(all(r["source"] is None and not r["period"]["eligible"] for r in rows))
        with self.assertRaises(InvalidFields):
            self.read(old, duplicate, "AA", [1, 1])
        self.assertIsNone(self.read(old, draft, "A", [None])["rows"][0]["source"])

    def test_shared_dates_and_shared_packs_do_not_propagate_to_each_other(self):
        old = self.previous([_drug("A", days=14), _drug("B", 1, days=14), _drug("C", 2, days=14)],
                            prep_groups=[_group(1, 1, 3), _group(2, 2)])
        self.count(old)
        draft = self.draft([_drug("B"), _drug("A"), _drug("C", 2)])
        rows = _rows(self.read(old, draft, "BAC", [2, 1, 3]))
        self.assertIn("shared_period", rows["B"]["period"]["reasons"])
        self.assertTrue(rows["C"]["period"]["eligible"])
        self.assertTrue(all(row["packing"][0]["eligible"] for row in rows.values()))
        cleared = _rows(self.read(old, draft, "BAC", [2, 1, 3], protected={"C": {"packing": "cleared"}}))
        self.assertIn("shared_packing", cleared["A"]["packing"][0]["reasons"])
        self.assertTrue(cleared["B"]["packing"][0]["eligible"])

    def test_overlapping_pack_and_mixture_recheck_their_component_only(self):
        def mixed(days):
            return [_drug("A", days=days, mix_no=1), _drug("B", days=days, mix_no=1),
                    _drug("C", 2, days=days), _drug("D", 3, days=days)]
        mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:1"}]
        old = self.previous(mixed(14), prep_groups=[_group(1, 1), _group(2, 2, 3), _group(3, 4)], mixes=mixes)
        draft = self.draft(mixed(28), mixes=mixes, changes=[_item("stop", start="2027-01-04", previous=_ref(old, 3))])
        rows = _rows(self.read(old, draft, "ABCD", [1, 2, 3, 4]))
        for key in "ABC":
            self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-03", True),
                                                ("2027-01-04", "2027-01-28", False)])
            self.assertEqual(rows[key]["packing"][0]["members"], ["A", "B", "C"])
        self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])

    def test_previous_do_and_per_slot_clear_do_not_become_automatic_values(self):
        old = self.previous([_drug("A", slots=("morning", "evening"), amount="2", days=14)],
                            prep_groups=[_group(1, 1)])
        key = self.w.regular("2027-01-01")[0]["source_key"]
        values = self.w.values("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2", one_pack=False)],
                               copied_from=old["prescription_id"])
        draft = prescriptions.draft(self.db, values, expected_source_version=old["version"], expected_previous_key=key)
        row, = self.read(old, draft, "A", [1], protected={"A": {"packing": {"evening": "cleared"}}})["rows"]
        self.assertEqual(row["quantity"]["origin"], "previous_do")
        self.assertFalse(row["quantity"]["eligible"])
        self.assertEqual(_pack(row), [("2027-01-01", "2027-01-28", True)])
        self.assertEqual(_pack(row, "evening"), [("2027-01-01", "2027-01-28", False)])

    def test_legacy_missing_evidence_and_voided_source_are_not_fallback_candidates(self):
        from rx_testkit import historical

        legacy = historical(self.db, self.w.values("2026-12-01", [
            {"drug_name": "合成薬A", "usage": "合成用法", "days": 28, "line_kind": "regular"}]), actor=self.actor)
        draft = self.draft([_drug("A")])
        result = self.read(legacy, draft, "A", [1])
        self.assertEqual(result["history"]["source"], "unknown")
        self.assertIn("history_unchecked", result["rows"][0]["period"]["reasons"])
        old = self.previous([_drug("A", days=14)], prep_groups=[_group(1, 1)])
        prescriptions.void(self.db, old["prescription_id"], "entry_error", "合成取消",
                           expected_version=old["version"], actor=self.actor)
        with self.assertRaises(Conflict):
            self.read(old, draft, "A", [1])

    def test_both_qr_readers_use_the_verified_reversed_order_before_registration(self):
        import homecare_settings
        from homecare_store import transaction
        import pharmacy_read_session as session
        import rx_origin_cases as origin
        from test_pharmacy_paper_trace import _raw

        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成試験", admin=True, resident=True)
        store = session.Store()
        self.addCleanup(store.discard_staff, self.actor)
        self.enterContext(patch("pharmacy_rx_products._lookup", origin.lookup))
        self.enterContext(patch.object(session, "_candidate_lookup", return_value={}))
        cases = origin.cases(_raw)
        for name in ("repeated_paper", "repeated_book"):
            with self.subTest(name=name):
                self.w.pid = kit.patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
                # 元の合成例の「朝夕」と「朝」は朝が重なる。今回は別々の「夕」と「朝」にする。
                (raw, _), = cases[name].symbols
                text = raw.decode("cp932").replace("１日２回朝夕食後　服用", "１日１回夕食後　服用")
                text = text.replace("111,1,1,,１日１回夕食後　服用,2", "111,1,1,,１日１回夕食後　服用,1")
                body = {"patient_id": self.w.pid, "symbols": [(text.encode("cp932"), None)], "unreadable": 0}
                scan, = session.scan(self.db, kit.REGISTRY, body, actor=self.actor, staff_id=self.actor,
                                     allowed=None, store=store)["drafts"]
                record = scan["record"]
                header = {k: record[k] for k in ("institution", "department", "prescriber")}
                drugs = [dict(d, rp_no=i) for i, d in enumerate(record["lines"], 1)]
                old = self.previous([dict(d, days=14) for d in drugs], start="2026-12-03",
                                    prep_groups=[_group(i, i) for i in (1, 2, 3)], **header)
                self.count(old)
                values = self.w.values("2026-12-17", [dict(d, rp_no=i) for i, d in enumerate(reversed(drugs), 1)],
                                       **header)
                read = session.verify(self.db, kit.REGISTRY, {"id": scan["read_id"], "row_ids": [3, 2, 1]},
                                      values, staff_id=self.actor, allowed=None, store=store)
                draft = prescriptions.draft(self.db, values, read=read)
                rows = _rows(self.read(old, draft, "MBA", [3, 2, 1]))
                self.assertEqual([rows[k]["source"]["position"] for k in "MBA"], [3, 2, 1])
                self.assertEqual([rows[k]["period"]["eligible"] for k in "MBA"], [False, True, False])
                self.assertTrue(all(row["quantity"]["origin"] == "original" for row in rows.values()))
                if name == "repeated_paper":
                    self.assertEqual(rows["M"]["quantity"]["original"]["origin_position"], 3)
                self.assertTrue(rows["B"]["packing"][0]["eligible"])
                self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions WHERE patient_id=?",
                                                 (self.w.pid,)).fetchone()[0], 1)

    def test_saved_revision_rechecks_its_own_inquiry_and_row_keys(self):
        old = self.previous([_drug("A", days=14), _drug("B", 2, days=14)], prep_groups=[_group(1, 1), _group(2, 2)])
        current = self.w.create("2027-01-01", [_drug("B"), _drug("A", 2)])
        first = self.read(old, current, "BA", [2, 1])
        self.assertTrue(all(row["period"]["eligible"] for row in first["rows"]))
        self.w.write("inquiry.save", {"values": {"patient_id": self.patient, "prescription_id": current["prescription_id"],
                     "kind": "inquiry", "category": "residual", "target_drug": "合成薬A", "content": "合成確認"}})
        with self.assertRaises(Conflict):
            self.read(old, current, "BA", [2, 1], revision=first["revision"])
        rows = _rows(self.read(old, current, "BA", [2, 1]))
        self.assertTrue(rows["B"]["period"]["eligible"])
        self.assertIn("inquiry_pending", rows["A"]["period"]["reasons"])
        self.assertTrue(rows["A"]["packing"][0]["eligible"])
        self.w.update(current, note="合成訂正")
        with self.assertRaises(Conflict):
            self.read(old, current, "BA", [2, 1])

    def test_shared_group_is_evaluated_only_at_a_members_own_timing(self):
        old = self.previous([_drug("A", slots=("morning", "evening"), amount="2", days=14),
                             _drug("B", 2, slots=("evening",), days=14)], prep_groups=[_group(1, 1, 2)])
        draft = self.draft([_drug("A", slots=("morning", "evening"), amount="2"), _drug("B", 2, slots=("evening",))])
        rows = _rows(self.read(old, draft, "AB", [1, 2], protected={"B": {"packing": "manual"}}))
        self.assertEqual(_pack(rows["A"]), [("2027-01-01", "2027-01-28", True)])
        self.assertEqual(_pack(rows["A"], "evening"), [("2027-01-01", "2027-01-28", False)])
        self.assertIn("shared_packing", rows["A"]["packing"][1]["reasons"])

    def test_dated_group_instruction_does_not_become_an_unlimited_group_mark(self):
        order = _packing(1, starts_on="2026-12-18", ends_on="2027-01-03",
                         value={"method": "one_pack"}, targets=[{"scope": "group", "number": 1}])
        old = self.previous([_drug(k, i, days=14) for i, k in enumerate("ABD", 1)],
                            prep_groups=[_group(1, 1, 2), _group(2, 3)], instructions=[order])
        draft = self.draft([_drug(k, i) for i, k in enumerate("DBA", 1)])
        rows = _rows(self.read(old, draft, "DBA", [3, 2, 1]))
        for key in "AB":
            self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-03", True),
                                                ("2027-01-04", "2027-01-28", False)])
            self.assertIn("limited_packing", rows[key]["packing"][1]["reasons"])
            self.assertTrue(rows[key]["period"]["eligible"])
        self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])
