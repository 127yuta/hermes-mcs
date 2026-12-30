"""定期開始日の提案、編集、再照合に対する合成例（#1877）。"""
from copy import deepcopy
from unittest import TestCase
from homecare_records import InvalidFields
from pharmacy_regular_continuation import REFERENCE_ONLY as REF
import pharmacy_regular_start_plan as p

CUR = dict(issued_on="2026-12-28", prescription_kind="regular")
CTX = dict(generation=5, patient_id=10, source_key="clinic-a")
JAN, SECOND, THIRD, END = "2027-01-01", "2027-01-02", "2027-01-03", "2027-01-14"

def entry(pos, rp=None, *, later=False, uid=None, **extra):
    line = dict(position=pos, line_kind="regular", direction=dict(form="1", supplements=[]), days=14)
    start, end = ("2026-12-25", "2027-01-07") if later else ("2026-12-18", "2026-12-31")
    return dict(current_line=dict(line, rp_no=rp or pos, row_uid=uid), **extra,
                previous_line=dict(line, stored_position=pos, started_on=start, ended_on=end),
                previous_prescription=dict(prescription_id=201, version=3, prescription_kind="regular",
                                           period_confirmed_by=11, period_confirmed_at=1735600000.0))

def values(state, *keys):
    return [tuple(row[k] for k in keys) for row in state["lines"]]

class RegularStartPlanTest(TestCase):
    def setUp(self):
        self.entries = [entry(1), entry(2)]
        self.base = p.plan_regular_starts(CUR, self.entries, context=CTX)
        self.manual = p.edit_start_date(self.base, [2], SECOND)["state"]

    def fields(self, row, **expected):
        self.assertEqual({k: row[k] for k in expected}, expected)

    def test_proposals(self):
        entries = [entry(i, (i+1)//2) for i in range(1, 7)]
        snapshot = deepcopy(entries)
        for change in (dict(issued_on=""), dict(prescription_kind=""), dict(correspondence_decided=False)):
            st = p.plan_regular_starts({**CUR, **change}, entries)
            self.assertTrue(st["provisional"] and st["rp_groups"][0]["decision"] == REF)
            self.assertEqual(values(st, "started_on", "provisional_basis_label"), [(None, "12/31まで → 1/1からの予定")] * 6)
            self.assertEqual("issued_on_missing" in st["lines"][0]["reasons"], "issued_on" in change)
        ok = p.plan_regular_starts(CUR, entries)
        self.assertEqual(entries, snapshot)
        self.assertTrue(ok["all_same_start"] and len(ok["date_groups"]) == 1)
        self.fields(ok["date_groups"][0], rp_count=3, drug_count=6, crosses_year=True, label="2027/1/1開始 3剤")
        self.assertEqual(values(ok, "started_on", "ended_on", "start_origin"), [(JAN, END, "auto")] * 6)
        for kind in ("", "regular"):
            late = p.plan_regular_starts(dict(issued_on="2027-01-04", prescription_kind=kind), [entry(1)])["lines"][0]
            self.fields(late, started_on=None, before_issued_diff=3, paper_source_check_required=True)
            self.assertIn("issued_on_after_next_day", late["reasons"])
            self.assertEqual([c["kind"] for c in late["start_choices"]], ["from_previous_next_day", "specify_start_date"])

    def test_blockers(self):
        self.entries[0]["previous_prescription"]["period_confirmed_by"] = None
        self.entries[1]["previous_line"]["end_source"] = "set_last_on"
        for entries, disabled in ((self.entries, False), ([entry(1, source_validation_ok=False)], False), ([entry(1)], True)):
            st = p.plan_regular_starts(dict(CUR, longest_ended_on="2026-12-31"), entries, context=dict(disabled=disabled))
            self.assertEqual(values(st, "started_on", "decision"), [(None, REF)] * len(entries))
            self.assertTrue(st["disabled"] == disabled and all(g["decision"] == REF for g in st["rp_groups"]))

    def test_group_history(self):
        entries = [entry(1), entry(2), entry(3), entry(4, later=True), entry(5)]
        entries[-1]["current_line"].update(line_kind="prn", direction=dict(form="2", supplements=[]))
        st = p.plan_regular_starts(CUR, entries)
        self.assertEqual([(g["started_on"], g["rp_count"]) for g in st["date_groups"]], [(JAN, 3), ("2027-01-08", 1)])
        same = p.edit_start_date(st, [1], JAN)["state"]
        self.fields(same["lines"][0], start_origin="manual", decision=REF, auto_used=True, recheck_dispensing_instructions=False)
        batch = p.edit_date_group(same, JAN, THIRD)["state"]
        for state, i, day in ((same, 0, JAN), (batch, 1, THIRD)):
            group = state["rp_groups"][i]
            self.assertEqual((group["decision"], group["line_bases"][0]["started_on"]), (REF, day))
        self.assertEqual(values(batch, "started_on", "ended_on", "start_origin")[:3], [(JAN, END, "manual")] + [(THIRD, "2027-01-16", "batch")] * 2)
        self.assertEqual(values(batch, "started_on", "start_origin")[3:], [("2027-01-08", "auto"), (None, None)])
        self.fields(p.edit_start_date(batch, [2], None)["state"]["lines"][1], start_origin="explicit_clear", auto_used=True)
        batch["lines"][1].update(ended_on="2027-01-10", end_origin="manual")
        self.fields(p.change_days(batch, [2], 28)["state"]["lines"][1], started_on=THIRD, ended_on="2027-01-10", auto_used=True)

    def test_periods(self):
        self.assertEqual(list(map(p.normalize_origin, (None, "draft_v1"))), ["unknown_draft"] * 2)
        for start, source, end, origin, expected in (
            (SECOND, "manual", None, None, "manual"), (SECOND, "paper_source", None, None, "paper_source"),
            (None, "explicit_clear", "2027-01-15", None, "explicit_clear"), ("2027-01-04", "draft", None, None, "unknown_draft"),
            (None, None, "2027-01-20", "manual", None)):
            saved = dict(started_on=start, start_origin=source, ended_on=end, end_origin=origin)
            st = p.plan_regular_starts(CUR, [entry(1)], row_states={1: saved})
            self.fields(st["lines"][0], **dict(saved, start_origin=expected, end_origin=origin or ("unknown_draft" if end else None), decision=REF, auto_used=False))
            self.assertEqual("existing_end_preserved" in st["lines"][0]["reasons"], bool(end))
            self.fields(p.change_days(st, [1], 28, future_events=[dict(kind="stop", day="2027-01-10")]), auto_recalc_stopped=False, intersecting_events=[])
        for origin in ("manual", "paper_source", "unknown_draft", "explicit_clear", "batch"):
            end = None if origin == "explicit_clear" else "2027-01-12"
            self.base["lines"][0].update(ended_on=end, end_origin=origin)
            edited = p.edit_start_date(self.base, [1], SECOND)["state"]
            self.fields(p.change_days(edited, [1], 28)["state"]["lines"][0], ended_on=end, end_origin=origin)
            if end:
                self.assertRaises(InvalidFields, p.edit_start_date, self.base, [1], "2027-01-15")

    def test_changes(self):
        for day, gap, overlap in (("2027-01-04", 3, 0), ("2026-12-30", 0, 2)):
            self.fields(p.edit_start_date(self.base, [1], day)["state"]["lines"][0], gap_days=gap, overlap_days=overlap, recheck_dispensing_instructions=True)
        self.fields(p.change_days(self.base, [1], 7, dispense_only_shortening=True), dispense_only_preserved=True, state=self.base)
        self.assertRaises(InvalidFields, p.change_days, self.base, [1], 1000)
        self.fields(p.change_days(self.base, [1], 28)["state"]["lines"][0], ended_on="2027-01-28")
        for kind in ("stop", "change"):
            event = dict(kind=kind, starts_on="2027-01-20", ends_on="2027-01-25")
            block = p.change_days(self.base, [1], 28, future_events=[event])
            self.fields(block, auto_recalc_stopped=True, intersecting_events=[event])
            self.assertIn("future_event_intersection", block["state"]["rp_groups"][0]["reasons"])
            self.fields(block["state"]["lines"][0], ended_on=END)
            day = dict(kind=kind, day="2027-01-10")
            moved = p.edit_start_date(self.base, [1], "2027-01-05", future_events=[day])["state"]
            self.fields(moved["lines"][0], ended_on=None, end_origin=None)
            for result, end in ((p.edit_start_date(moved, [1], "2027-01-12", future_events=[day]), "2027-01-25"),
                                (p.change_days(moved, [1], 5, future_events=[day]), "2027-01-09"),
                                (p.change_days(moved, [1], 14, future_events=[dict(day, status="cancelled")]), "2027-01-18")):
                self.fields(result["state"]["lines"][0], ended_on=end, end_origin="auto")
                self.assertNotIn("future_event_intersection", result["state"]["rp_groups"][0]["reasons"])

    def test_open_stop(self):
        event = dict(kind="stop", starts_on="2027-01-05", cancelled_at="", voided_at="")
        for extra in ({}, dict(ends_on=""), dict(ends_on=None), dict(cancelled_at=1), dict(voided_at=1)):
            row = p.plan_regular_starts(CUR, [entry(1, later=True)], future_events=[dict(event, **extra)])["lines"][0]
            self.assertEqual((row["started_on"], row["ended_on"]), ("2027-01-08", "2027-01-21") if "cancelled_at" in extra or "voided_at" in extra else (None, None))

    def test_identity(self):
        dup = [entry(1), entry(2, uid=1)]
        for entries in (dup, [entry(1, uid="x"), entry(2, uid="x")], *([entry(1, uid=v)] for v in (True, 1.0, " ", []))):
            self.assertRaises(InvalidFields, p.plan_regular_starts, CUR, entries)
        self.assertRaises(InvalidFields, p.plan_regular_starts, CUR, self.entries, row_states={True: {}})
        self.assertRaises(InvalidFields, p.edit_start_date, self.base, [1], JAN, origin="explicit_clear")
        corrupt = dict(self.base, lines=[self.base["lines"][0], dict(self.base["lines"][1], row_uid=1)])
        self.assertRaises(InvalidFields, p.edit_start_date, corrupt, [1], SECOND)
        for state, entries in ((corrupt, self.entries), (self.base, dup), (self.base, "bad")):
            self.assertRaises(InvalidFields, p.reconcile_row_operation, state, CUR, entries, operation="move_row")
            self.assertRaises(InvalidFields, p.restore_previous_continuation, state, CUR, entries)
        self.fields(p.remove_auto_starts(self.base, expected=dict(generation=4)), stale=True, state=self.base)
        for ctx, reason in ((dict(generation=5), {"patient_mismatch", "source_mismatch"}), (dict(CTX, generation=4), {"generation_mismatch"})):
            result = p.restore_previous_continuation(self.manual, CUR, self.entries, context=ctx)
            self.assertTrue(result["stale"] and set(result["discard_reasons"]) == reason)

    def test_add(self):
        added = entry(1, uid=2, match_status="added")
        added["current_line"].update(auto_used=True)
        def add(*entries, ids=()):
            return p.reconcile_row_operation(self.manual, CUR, entries, operation="add_row", added_uids=ids)["state"]
        for ids, others in (([], [entry(2, uid="fresh")]), ([True], []), ([2], []), ([], [])):
            self.assertRaises(InvalidFields, add, added, *others, ids=ids)
        added["current_line"]["row_uid"] = "new"
        for ids in ([], ["new"]):
            st = add(added, ids=ids)
            self.fields(st["lines"][0], started_on=None, ended_on=None, auto_used=False)
            self.assertTrue(not st["auto_used"] and added["current_line"]["auto_used"])
        added["current_line"].update(start_origin="manual", started_on="2027-01-05")
        self.fields(add(added)["lines"][0], started_on="2027-01-05", auto_used=False)
        for change in (dict(auto_used=1), dict(row_uid=None, position=[])):
            self.assertRaises(InvalidFields, add, dict(added, current_line={**added["current_line"], **change}))
        new = entry(2, 1, uid=9, match_status="added")
        new["current_line"].update(start_origin="batch", ended_on=END)
        st = add(entry(1), new, entry(3, 2, uid=2), entry(4, 2, uid=10, match_status="added"), ids=[9, 10])
        self.assertEqual(values(st, "started_on", "ended_on"), [(None, None)]*2 + [(SECOND, "2027-01-15"), (None, None)])
        self.fields(st["rp_groups"][0], decision=REF)

    def test_operations(self):
        self.assertTrue(self.base["auto_used"] and values(self.base, "row_uid", "auto_used") == [(1, True), (2, True)])
        removed = p.remove_auto_starts(self.manual, expected=CTX)["state"]
        self.assertEqual(values(removed, "started_on", "decision"), [(None, REF), (SECOND, REF)])
        self.fields(p.edit_start_date(removed, [1], SECOND)["state"]["lines"][0], ended_on="2027-01-15", end_origin="auto")
        group = removed["rp_groups"][0]
        self.assertTrue(group["decision"] == REF and group["line_bases"][0]["started_on"] is None and "auto_removed" in group["reasons"])
        restored = p.restore_previous_continuation(removed, CUR, self.entries, context=CTX, expected=CTX)["state"]
        self.assertEqual(values(restored, "started_on", "start_origin"), [(JAN, "auto"), (SECOND, "manual")])
        swap = [entry(1, uid=2), entry(2, uid=1)]
        for state in (removed, restored):
            moved = p.reconcile_row_operation(state, CUR, swap, operation="move_row")["state"]
            self.fields(moved["lines"][0], row_uid=2, started_on=SECOND, start_origin="manual", auto_used=True)
            self.fields(moved["lines"][1], row_uid=1, auto_used=True, auto_removed=state is removed)
            manual, other = p.change_days(moved, [1, 2], 28)["state"]["lines"]
            self.fields(manual, started_on=SECOND, ended_on="2027-01-29")
            self.assertNotIn("auto_removed", manual["reasons"])
            self.assertEqual((other["started_on"], other["ended_on"], other["start_origin"]), (None, None, None) if state is removed else (JAN, "2027-01-28", "auto"))

    def test_mixed(self):
        pair = [entry(1), entry(2, 1)]
        merged = p.reconcile_row_operation(self.manual, CUR, pair, operation="merge_rp")["state"]
        self.assertTrue(merged["rp_groups"][0]["mixed_rp"] and values(merged, "started_on") == [(None,), (SECOND,)])
        for op in ("split_rp", "undo_delete"):
            self.assertEqual(values(p.reconcile_row_operation(merged, CUR, self.entries, operation=op)["state"], "started_on"), [(JAN,), (SECOND,)])
        same = p.edit_start_date(p.plan_regular_starts(CUR, pair), [1], JAN)["state"]
        restored = p.restore_previous_continuation(same, CUR, pair)["state"]
        self.assertTrue(restored["auto_used"] and values(restored, "started_on", "auto_used") == [(JAN, True), (None, True)])
        for confirmed in (False, True):
            group = p.plan_regular_starts(CUR, [entry(1, original_order_confirmed=confirmed), entry(2, 1, later=True)])["rp_groups"][0]
            self.fields(group, mixed_rp=True, auto_split=False, unified=False, decision=REF, split_guidance_required=confirmed,
                        split_plan_contract=p.SPLIT_PLAN_CONTRACT if confirmed else None)
