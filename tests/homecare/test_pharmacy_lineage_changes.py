"""引き継いだ薬の元の行へ後から届く指示を、系譜と時点ごとに照合する（#1749・#1874・#1760）。すべて合成。"""
from unittest import TestCase

import test_pharmacy_copied_stop as copied
from test_pharmacy_medication_changes import _drug, _item, _ref

FIRST, SECOND, THIRD, NEXT = copied.FIRST, copied.SECOND, copied.THIRD, copied.NEXT
STARTS_ON = copied.STARTS_ON


class LineageChanges(TestCase):
    setUp = copied.CopiedStop.setUp
    drugs = copied.CopiedStop.drugs
    confirm = copied.CopiedStop.confirm
    first = copied.CopiedStop.first
    send = copied.CopiedStop.send
    offered = copied.CopiedStop.offered
    assert_rows = copied.CopiedStop.assert_rows
    regular_copy = copied.CopiedStop.regular_copy
    previous_do = copied.CopiedStop.previous_do
    stop = copied.CopiedStop.stop

    def other(self, relation, target, *, start=STARTS_ON, issued=copied.STOPPED_ON, **fields):
        """別の処方元の処方が、指定した行への指示を自分の行で記録する。"""
        return self.w.create(issued, [_drug("A", amount="2", days=3)], institution="合成別院", changes=[
            _item(relation, start=start, position=1, role="continue", previous=_ref(target, 1), **fields)])

    def pair(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        self.assert_rows(current, ["eligible", "eligible"])
        return old, current

    # 別の処方が同じ元の行を引き継ぐ指示。

    def test_a_total_change_on_the_source_row_holds_the_copy(self):
        old, current = self.pair()
        self.other("total", old, ends_on="2027-04-30")
        self.assert_rows(current, ["review", "eligible"])

    def test_a_resume_elsewhere_after_a_stop_keeps_the_copy_held(self):
        old, current = self.pair()
        self.stop(old)
        self.other("resume", old, start="2027-02-20", issued="2027-02-18")
        self.assert_rows(current, ["review", "eligible"])

    def test_a_continuation_elsewhere_holds_the_copy(self):
        old, current = self.pair()
        self.other("none", old)
        self.assert_rows(current, ["review", "eligible"])

    def test_a_resume_the_copy_descends_from_is_not_held_by_the_earlier_stop(self):
        old = self.first()
        self.stop(old, start="2026-12-20", issued="2026-12-19")
        middle = self.confirm(self.previous_do(old, SECOND, changes=[
            _item("resume", start=SECOND, position=1, role="continue", previous=_ref(old, 1))]))
        current = self.regular_copy(middle, THIRD)
        self.assert_rows(current, ["eligible", "eligible"])

    # 明示継続を挟んだ二代目。

    def test_a_stop_reaches_the_second_copy_through_an_explicit_continuation(self):
        old = self.first()
        middle = self.confirm(self.previous_do(old, SECOND, changes=[
            _item("none", start=SECOND, position=1, role="continue", previous=_ref(old, 1))]))
        current = self.regular_copy(middle, THIRD)
        self.assert_rows(current, ["eligible", "eligible"])
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    # 服用時点を移した引継ぎ。

    def moved(self):
        old = self.first()
        lines = [_drug("A", slots=("evening",), started_on=SECOND), _drug("B", 2, started_on=SECOND)]
        current = self.previous_do(old, SECOND, lines)
        self.assert_rows(current, ["eligible", "eligible"])
        return old, current

    def test_a_whole_row_stop_holds_the_copy_moved_to_another_timing(self):
        old, current = self.moved()
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_a_morning_only_stop_is_not_widened_to_the_moved_evening(self):
        old, current = self.moved()
        self.w.create(copied.STOPPED_ON, [_drug("C", days=3)], institution="合成別院", changes=[
            _item("stop", start=STARTS_ON, previous=_ref(old, 1), timings=["morning"])])
        self.assert_rows(current, ["eligible", "eligible"])

    # 元の処方の訂正。

    def corrected(self, lines, position):
        old = self.first(lines(FIRST))
        current = self.regular_copy(old, SECOND, lines(SECOND))
        changed = [dict(line) for line in old["lines"]]
        changed[position - 1] = _drug("A", position, amount="2", slots=tuple(changed[position - 1]["timings"]),
                                      started_on=FIRST)
        return current, self.w.update(old, lines=changed, prep_groups=[], mixes=[])

    def test_a_stop_after_a_dose_correction_of_the_only_row_reaches_the_copy(self):
        current, old = self.corrected(self.drugs, 1)
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_a_stop_on_the_corrected_morning_row_leaves_the_evening_row(self):
        def lines(start):
            return [_drug("A", 1, started_on=start), _drug("A", 2, slots=("evening",), started_on=start)]

        current, old = self.corrected(lines, 1)
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    # 途中の監査が読めない系譜。

    def broken(self):
        old = self.first()
        middle = self.confirm(self.previous_do(old, SECOND))
        current = self.regular_copy(middle, THIRD)
        # 監査は追記専用なので、同じ版の記録を重ねて一意に読めない状態にする。
        names = [row[1] for row in self.db.execute("PRAGMA table_info(audit_events)") if not row[5]]
        self.db.execute(f"INSERT INTO audit_events({','.join(names)}) SELECT {','.join(names)} FROM audit_events "
                        "WHERE entity_id=? AND kind='pharmacy.prescription.create'", (middle["prescription_id"],))
        self.db.commit()
        return old, current

    def test_a_stop_holds_the_row_whose_lineage_cannot_be_read(self):
        old, current = self.broken()
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_an_unreadable_lineage_alone_holds_nothing(self):
        _, current = self.broken()
        self.assert_rows(current, ["eligible", "eligible"])


class CarriedLineageDates(TestCase):
    """同じ照合を、引継ぎで登録した処方の開始日の自動候補でも確かめる。"""
    setUp = copied.CarriedStop.setUp
    scan = copied.CarriedStop.scan
    confirm = copied.CarriedStop.confirm
    preview_next = copied.CarriedStop.preview_next
    register = copied.CarriedStop.register
    today = copied.CarriedStop.today
    dated = copied.CarriedStop.dated

    def test_a_total_change_on_the_source_row_stops_only_that_automatic_date(self):
        current = self.confirm(self.today(None))
        self.assertEqual(self.dated(current), [1, 2])
        self.w.create("2026-12-30", [_drug("A", amount="2", days=3)], institution="合成別院", changes=[
            _item("total", start="2026-12-29", ends_on="2027-04-30", position=1, role="continue",
                  previous=_ref(self.old, 1))])
        self.assertEqual(self.dated(current), [2])
