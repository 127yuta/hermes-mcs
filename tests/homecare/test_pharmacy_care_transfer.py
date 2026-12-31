"""#1871 薬剤師が転院の対象薬と発効日を明示した記録の保存・訂正・撤回・権限。

公開の処方APIだけを使う完全合成の一時DB。次回見通しでの「要確認」は別の担当の範囲。
末尾の `OtherMeanings` は、転院の記録がほかの薬の扱いを変えないことを固定する。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_change_grouping as grouping
import pharmacy_medication_changes as medication
from test_pharmacy_medication_changes import _drug, _item, _world

ISSUED, MOVED = "2026-01-05", "2026-02-01"
BEFORE, AFTER = "2026-01-20", "2026-02-10"


def transfer(position, starts_on=MOVED, **changes):
    return dict(relation="care_transfer", position=position, starts_on=starts_on, timings=[],
                confirmation="confirmed", evidence="pharmacist", **changes)


def continuation(position):
    return _item(start=ISSUED, role="continue", position=position, timings=[])


class _Case(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.drugs = [_drug("A", 1, started_on=ISSUED), _drug("B", 2, started_on=ISSUED)]
        self.rx = self.w.create(ISSUED, self.drugs)

    def edit(self, rx, items, *, lines=None, **fields):
        """訂正の入力。組と混合は訂正のたびに再送する。"""
        return dict(lines=lines or self.drugs, prep_groups=[], mixes=[], medication_changes=items, **fields)

    def correct(self, rx, items, **fields):
        return self.w.update(rx, **self.edit(rx, items, **fields))

    def stored(self, rx=None):
        key = (rx or self.rx)["prescription_id"]
        return self.db.execute("SELECT version,medication_changes FROM pharmacy_prescriptions WHERE prescription_id=?",
                               (key,)).fetchone()


class CareTransferRecord(_Case):
    def test_added_to_a_saved_prescription_and_kept_with_an_ordinary_decision(self):
        rx = self.correct(self.rx, [continuation(2), transfer(1)])
        self.assertEqual(rx["version"], self.rx["version"] + 1)
        self.assertEqual(rx["medication_changes"], [continuation(2), transfer(1)])
        # 旧版は監査記録に残り、転院を持たない。
        old = self.w.detail(self.rx, BEFORE)
        self.assertEqual((old["historical"], old["events"]), (True, []))

    def test_new_registration_replay_needs_the_pharmacist_and_saves_once(self):
        clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        values = self.w.values("2026-03-02", [_drug("A", started_on="2026-03-02")],
                               changes=[transfer(1, "2026-03-10")])
        body = self.w.request(values)
        before = self.db.total_changes
        for error, kwargs in (("pharmacist_required", {"actor": clerk}), ("auth_required", {"method": "none"}),
                              ("project_not_allowed", {"allowed": set()})):
            with self.subTest(error), self.assertRaisesRegex(ValueError, error):
                self.w.write("prescription.create", body, **kwargs)
        self.assertEqual(self.db.total_changes, before)
        saved = self.w.write("prescription.create", body)["record"]
        self.assertEqual(saved["medication_changes"], [transfer(1, "2026-03-10")])
        self.assertEqual(self.w.write("prescription.create", body)["record"], saved)
        with self.assertRaisesRegex(ValueError, "pharmacist_required"):
            self.w.write("prescription.create", body, actor=clerk)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0], 2)

    def test_timings_may_be_omitted_and_are_saved_empty(self):
        item = transfer(1)
        del item["timings"]
        self.assertEqual(self.correct(self.rx, [item])["medication_changes"], [transfer(1)])

    def test_only_a_pharmacist_session_can_add_keep_or_withdraw_on_a_saved_prescription(self):
        clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        body = self.w.request(self.edit(self.rx, [transfer(1)]), editing=self.rx)
        before = self.db.total_changes
        for error, kwargs in (("pharmacist_required", {"actor": clerk}), ("auth_required", {"method": "none"}),
                              ("project_not_allowed", {"allowed": set()})):
            with self.subTest(error), self.assertRaisesRegex(ValueError, error):
                self.w.write("prescription.update", body, **kwargs)
        self.assertEqual(self.db.total_changes, before)
        rx = self.w.write("prescription.update", body)["record"]
        # 訂正の再送は版の競合になり、二重に保存しない。
        with self.assertRaises(Conflict):
            self.w.write("prescription.update", body)
        kept = self.w.request(self.edit(rx, [transfer(1)], note="合成の注記"), editing=rx)
        removal = self.w.request(self.edit(rx, [], medication_withdrawals=[{"number": 1, "reason": "withdrawn"}]),
                                 editing=rx)
        before = self.db.total_changes
        for request in (kept, removal):
            with self.assertRaisesRegex(ValueError, "pharmacist_required"):
                self.w.write("prescription.update", request, actor=clerk)
        self.assertEqual(self.db.total_changes, before)
        self.assertNotIn("medication_changes", self.w.write("prescription.update", removal)["record"])

    def test_changing_the_date_withdraws_the_old_record(self):
        rx = self.correct(self.rx, [transfer(1)])
        with self.assertRaises(InvalidFields) as caught:
            self.correct(rx, [transfer(1, "2026-02-05")])
        self.assertEqual(caught.exception.fields, ["medication_withdrawals"])
        fixed = self.correct(rx, [transfer(1, "2026-02-05")],
                             medication_withdrawals=[{"number": 1, "reason": "correction"}])
        self.assertEqual(fixed["medication_changes"], [transfer(1, "2026-02-05")])

    def test_stale_version_is_refused(self):
        self.correct(self.rx, [transfer(1)])
        stored = tuple(self.stored())
        with self.assertRaises(Conflict):
            self.correct(self.rx, [transfer(2)])
        self.assertEqual(tuple(self.stored()), stored)

    def test_wrong_shapes_and_ambiguous_targets_are_refused(self):
        item = transfer(1)
        bad = [dict(item, **extra) for extra in (
            {"role": "continue"}, {"previous": {"position": 2}}, {"ends_on": MOVED}, {"first_timing": "morning"},
            {"reason_id": 1}, {"pending_reason": "target"}, {"timings": ["morning"]}, {"confirmation": "pending"},
            {"confirmation": "conflict"}, {"evidence": "prescription"}, {"evidence": "unknown"}, {"position": True},
            {"position": 0}, {"position": 3}, {"starts_on": "2026-02-30"}, {"starts_on": None})]
        bad += [{k: v for k, v in item.items() if k != name} for name in ("position", "starts_on", "evidence")]
        # 薬剤師の明示という根拠は、ほかの扱いには使えない。
        bad.append(dict(continuation(1), evidence="pharmacist"))
        cases = [[value] for value in bad] + [[item, item], [item, transfer(1, "2026-02-05")]]
        stored = tuple(self.stored())
        for items in cases:
            with self.subTest(items=items), self.assertRaises(InvalidFields):
                self.correct(self.rx, items)
        self.assertEqual(tuple(self.stored()), stored)
        both = self.correct(self.rx, [transfer(1), transfer(2, "2026-02-05")])["medication_changes"]
        self.assertEqual([i["position"] for i in both], [1, 2])

    def test_reordered_lines_keep_the_drug_and_a_dropped_or_changed_line_needs_withdrawal(self):
        rx = self.correct(self.rx, [transfer(1)])
        swapped = [dict(self.drugs[1], rp_no=1), dict(self.drugs[0], rp_no=2)]
        moved = self.correct(rx, [transfer(2)], lines=swapped)
        self.assertEqual(moved["medication_changes"], [transfer(2)])
        for lines, items in (([swapped[0]], []), ([swapped[0], _drug("A", 2, amount="2", started_on=ISSUED)],
                                                  [transfer(2)])):
            with self.subTest(lines=len(lines)), self.assertRaises(InvalidFields):
                self.correct(moved, items, lines=lines)

    def test_copy_does_not_inherit_the_transfer(self):
        rx = self.correct(self.rx, [transfer(1)])
        day = "2026-03-02"
        drugs = [_drug("A", 1, started_on=day), _drug("B", 2, started_on=day)]
        plain = self.w.create(day, drugs, copied_from=rx["prescription_id"])
        self.assertNotIn("medication_changes", plain)
        swapped = [dict(drugs[1], rp_no=1), dict(drugs[0], rp_no=2)]
        for lines, items in ((drugs, [transfer(1)]), (swapped, [transfer(2)])):
            with self.subTest(lines=lines[0]["drug_name"]), self.assertRaises(InvalidFields):
                self.w.create(day, lines, copied_from=rx["prescription_id"], changes=items)
        # 別の薬は、同じ発効日でも改めて明示できる。
        saved = self.w.create(day, drugs, copied_from=rx["prescription_id"], changes=[transfer(2)])
        self.assertEqual(saved["medication_changes"], [transfer(2)])

    def two_doses(self, day):
        """同じ薬の朝の1錠と夕の2錠。"""
        return [_drug("A", 1, started_on=day, slots=("morning",)),
                _drug("A", 2, amount="2", started_on=day, slots=("evening",))]

    def test_copy_tells_two_doses_of_one_drug_apart(self):
        source = self.w.create("2026-01-06", self.two_doses("2026-01-06"), changes=[transfer(1)])
        day = "2026-03-02"
        morning, evening = self.two_doses(day)
        swapped = [dict(evening, rp_no=1), dict(morning, rp_no=2)]
        changed = _drug("A", 2, amount="3", started_on=day, slots=("evening",))
        refused = (([morning, evening], 1), (swapped, 2), ([morning], 1),
                   # どの行を引き継いだか分からない用量は受け付けない。
                   ([morning, changed], 2))
        for lines, position in refused:
            with self.subTest(position=position, lines=len(lines)), self.assertRaises(InvalidFields):
                self.w.create(day, lines, copied_from=source["prescription_id"], changes=[transfer(position)])
        for lines, position in (([morning, evening], 2), (swapped, 1), ([dict(evening, rp_no=1)], 1)):
            with self.subTest(position=position, lines=len(lines)):
                saved = self.w.create(day, lines, copied_from=source["prescription_id"],
                                      changes=[transfer(position)])
                self.assertEqual(saved["medication_changes"], [transfer(position)])

    def test_copy_cannot_tell_identical_rows_apart(self):
        rows = [_drug("A", 1, started_on="2026-01-06"), _drug("A", 2, started_on="2026-01-06")]
        source = self.w.create("2026-01-06", rows, changes=[transfer(1)])
        day = "2026-03-02"
        for position in (1, 2):
            with self.subTest(position=position), self.assertRaises(InvalidFields):
                self.w.create(day, [_drug("A", 1, started_on=day), _drug("A", 2, started_on=day)],
                              copied_from=source["prescription_id"], changes=[transfer(position)])

    def test_correction_keeps_the_marked_dose_of_one_drug(self):
        rows = self.two_doses("2026-01-06")
        rx = self.w.create("2026-01-06", rows, changes=[transfer(1)])
        swapped = [dict(rows[1], rp_no=1), dict(rows[0], rp_no=2)]
        with self.assertRaises(InvalidFields):
            self.correct(rx, [transfer(1)], lines=swapped)
        moved = self.correct(rx, [transfer(2)], lines=swapped)
        self.assertEqual(moved["medication_changes"], [transfer(2)])
        with self.assertRaises(InvalidFields):
            self.correct(moved, [transfer(1)], lines=swapped)
        fixed = self.correct(moved, [transfer(1)], lines=swapped,
                             medication_withdrawals=[{"number": 1, "reason": "wrong_target"}])
        self.assertEqual(fixed["medication_changes"], [transfer(1)])

    def test_dose_changes_leaves_out_only_the_transfer(self):
        ordinary = continuation(2)
        self.assertEqual(medication.dose_changes(None), [])
        self.assertEqual(medication.dose_changes((transfer(1), ordinary, transfer(2), ordinary)),
                         [ordinary, ordinary])

    def test_grouping_reads_the_recorded_relation(self):
        self.assertTrue(grouping._readable(dict(relation="care_transfer")))


class OtherMeanings(_Case):
    """次回見通し以外の判定は、転院の記録の有無で変わらない。"""

    def decisions(self, rx, day):
        items = self.w.regular(day)
        return [(row["line"]["drug_name"], row["status"]) for item in items for row in item["rows"]]

    def assert_unchanged(self, items, day):
        base = self.decisions(self.rx, day)
        rx = self.correct(self.rx, items + [transfer(2)])
        self.assertEqual(self.decisions(rx, day), base)

    def test_before_the_effective_date_previous_do_is_unchanged(self):
        self.assert_unchanged([], BEFORE)

    def test_a_temporary_line_stays_excluded_after_the_effective_date(self):
        temporary = _item(start=ISSUED, role="temporary", position=2, ends_on="2026-01-10")
        rx = self.correct(self.rx, [temporary])
        base = self.decisions(rx, AFTER)
        moved = self.correct(rx, [temporary, transfer(2)])
        self.assertEqual(self.decisions(moved, AFTER), base)

    def test_the_other_line_is_unchanged_after_the_effective_date(self):
        base = self.decisions(self.rx, AFTER)
        rx = self.correct(self.rx, [transfer(2)])
        self.assertEqual(self.decisions(rx, AFTER)[0], base[0])
