"""#1810 継続した薬への中止を、同じ日の時点、元の版の訂正や転院の撤回、途中の前回Doを挟んで再開の根拠に当てる。

公開の処方APIだけを使う完全合成の一時DB。"""
from unittest import TestCase

import test_pharmacy_evidence_transfer as base
from test_pharmacy_medication_changes import _drug, _item, _ref

BOTH = ("morning", "evening")
AFTER = "2026-02-10"
COPIED = "2026-01-28"


class EvidenceTransferContinuity(TestCase):
    setUp = base.EvidenceTransfer.setUp
    read, statuses, reasons = base.EvidenceTransfer.read, base.EvidenceTransfer.statuses, base.EvidenceTransfer.reasons
    source = base.EvidenceTransfer.source
    amend, stop, continued = base.EvidenceTransfer.amend, base.EvidenceTransfer.stop, base.EvidenceTransfer.continued
    reset, create = base.EvidenceTransferTiming.reset, base.EvidenceTransferTiming.create
    carry, stopped = base.EvidenceTransferTiming.carry, base.EvidenceTransferTiming.stopped

    def same_day(self, expected, *slots):
        """朝夕の薬の夕だけの継続、または夕を起点にした継続と、同じ日の中止。"""
        for label, carried in (("夕だけを継続", {"timings": ["evening"]}), ("夕が起点の継続", {"first_timing": "evening"})):
            with self.subTest(label, slots=slots):
                self.reset()
                old = self.create(base.ISSUED, BOTH)
                rx = self.create(base.MOVED, BOTH, dict(self.carry(old, base.MOVED), **carried))
                self.check(rx, old, slots, expected)

    def check(self, rx, old, slots, expected, day=base.MOVED):
        adopted = self.read(rx)
        self.stopped(old, day, *slots)
        self.assertEqual(self.statuses(adopted, rx)[0], expected)

    def test_untimed_stop_on_the_continuation_day_is_rechecked(self):
        self.same_day({1: "changed"})

    def test_stop_of_both_timings_on_the_continuation_day_is_rechecked(self):
        self.same_day({1: "changed"}, *BOTH)

    def test_morning_stop_on_the_day_of_an_evening_continuation_does_not_reach(self):
        self.reset()
        old = self.create(base.ISSUED, BOTH)
        rx = self.create(base.MOVED, BOTH, self.carry(old, base.MOVED, "evening"))
        self.check(rx, old, ("morning",), {1: "unchanged"})

    def test_a_stop_at_the_source_time_reaches_the_evening_when_the_time_moved(self):
        for old_slots, new_slots, stopped in (
            (("morning",), ("evening",), ("morning",)),
            (("morning", "noon"), BOTH, ("noon",)),
            (("morning", "noon"), BOTH, ("morning", "noon")),
        ):
            with self.subTest(before=old_slots, after=new_slots, stopped=stopped):
                self.reset()
                old = self.create(base.ISSUED, old_slots)
                change = dict(self.carry(old, base.MOVED), first_timing="evening")
                rx = self.create(base.MOVED, new_slots, change)
                self.check(rx, old, stopped, {1: "changed"})

    def test_only_the_shifted_time_counts_after_an_evening_continuation(self):
        old = self.create(base.ISSUED, ("morning", "noon"))
        rx = self.create(base.MOVED, BOTH, dict(self.carry(old, base.MOVED), first_timing="evening"))
        self.check(rx, old, ("morning",), {1: "unchanged"})

    def test_same_day_stop_after_the_source_was_corrected_to_an_earlier_time(self):
        old = self.create(base.ISSUED, ("evening",))
        rx = self.create(base.MOVED, ("evening",), self.carry(old, base.MOVED, "evening"))
        corrected = self.w.update(old, lines=[_drug("A", slots=("morning",), amount="2", started_on=base.ISSUED)],
                                  prep_groups=[], mixes=[])
        self.check(rx, corrected, ("morning",), {1: "changed"})

    def test_timed_stop_after_the_source_timing_was_corrected(self):
        old = self.create(base.ISSUED, ("morning",))
        rx = self.create(base.MOVED, ("morning",), self.carry(old, base.MOVED, "morning"))
        corrected = self.w.update(old, lines=[_drug("A", slots=("evening",), amount="2", started_on=base.ISSUED)],
                                  prep_groups=[], mixes=[])
        self.check(rx, corrected, ("evening",), {1: "changed"}, day=AFTER)

    def add_and_withdraw_transfer(self, old):
        moved = self.amend(old, base._transfer(1))
        self.amend(moved, medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])

    def test_stop_added_after_adoption_survives_a_withdrawn_transfer(self):
        old = self.source()
        rx = self.continued(old)
        adopted = self.read(rx)
        self.stop(old, 1, day=AFTER)
        self.add_and_withdraw_transfer(old)
        statuses, result = self.statuses(adopted, rx)
        self.assertEqual(statuses, {1: "changed", 2: "unchanged"})
        self.assertEqual(self.reasons(result, 1), {"new_discontinuation"})

    def test_adopted_stop_is_not_cancelled_by_a_withdrawn_transfer(self):
        old = self.source()
        rx = self.continued(old)
        self.stop(old, 1, day=AFTER)
        adopted = self.read(rx)
        self.add_and_withdraw_transfer(old)
        self.assertEqual(self.statuses(adopted, rx)[0], {1: "unchanged", 2: "unchanged"})

    def test_stop_of_the_prescription_before_a_previous_do_reaches_the_continuation(self):
        """定期の判定は写し元まで辿る。再開の根拠も同じ薬を再確認にする。"""
        for stopped, expected in ((1, {1: "changed", 2: "unchanged"}), (2, {1: "unchanged", 2: "changed"})):
            with self.subTest(stopped=stopped):
                self.reset()
                first = self.source()
                copied = self.w.write("prescription.create", self.w.request(
                    self.w.values(COPIED, [_drug("A", 1), _drug("B", 2)], institution=base.OLD,
                                  copied_from=first["prescription_id"]),
                    expected_source_version=first["version"],
                    expected_previous_key=f"source:{first['source_id']}"))["record"]
                rows = [_drug("A", 1), _drug("B", 2)]
                rx = self.w.create(base.MOVED, rows, institution=base.NEW, changes=[
                    _item(role="continue", position=n, start=base.MOVED, previous=_ref(copied, n)) for n in (1, 2)])
                adopted = self.read(rx)
                self.stop(first, stopped, day=AFTER)
                regular, = [item for item in self.w.regular("2026-02-20") if item["prescription_id"] == rx["prescription_id"]]
                self.assertEqual({row["position"] for row in regular["rows"] if row["status"] != "eligible"}, {stopped})
                self.assertEqual(self.statuses(adopted, rx)[0], expected)
