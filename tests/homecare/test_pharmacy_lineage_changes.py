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


    # 写した後で、写した行を旧行にして継続を確認した順。

    def copied_then_continued(self):
        old = self.first()
        middle = self.confirm(self.regular_copy(old, SECOND))
        current = self.confirm(self.previous_do(middle, THIRD, changes=[
            _item("none", start=THIRD, position=1, role="continue", previous=_ref(middle, 1))]))
        self.assert_rows(current, ["eligible", "eligible"])
        return old, current

    def test_a_stop_reaches_a_continuation_confirmed_after_the_copy(self):
        old, current = self.copied_then_continued()
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_a_stop_reaches_the_copy_of_that_continuation(self):
        old, current = self.copied_then_continued()
        following = self.regular_copy(current, "2027-02-02")
        self.stop(old)
        self.assert_rows(following, ["review", "eligible"])

    def test_a_stop_before_the_continuation_is_not_applied(self):
        old, current = self.copied_then_continued()
        self.stop(old, start="2027-01-20", issued="2027-01-19")
        self.assert_rows(current, ["eligible", "eligible"])

    # 元の処方の版が進んでも、発効前の中止は保留にしない。

    def test_a_future_stop_stays_future_after_the_source_version_moves(self):
        old, current = self.pair()
        self.stop(old, start="2027-04-01")
        self.assert_rows(current, ["eligible", "eligible"])
        lines = [dict(line) for line in old["lines"]]
        self.assertEqual(self.w.update(old, lines=lines, prep_groups=[], mixes=[])["version"], old["version"] + 1)
        self.assert_rows(current, ["eligible", "eligible"])
        self.assert_rows(current, ["review", "eligible"], day="2027-04-02")

    # 訂正で足した同じ薬の別時点。

    def test_a_row_typed_at_another_timing_is_not_held_with_the_copied_row(self):
        old, current = self.pair()
        lines = [dict(line) for line in current["lines"]]
        lines.append(_drug("A", 3, slots=("evening",), started_on=SECOND))
        current = self.w.update(current, lines=lines, prep_groups=[], mixes=[])
        self.assert_rows(current, ["eligible", "eligible", "eligible"])
        self.stop(old)
        self.assert_rows(current, ["review", "eligible", "eligible"])

    # 朝と夕の2行を、時点別の継続で1行にまとめる。

    def merged(self, *, order=("morning", "evening"), evening_is_new=False, until="2027-04-30"):
        def lines(start):
            return [_drug("A", 1, started_on=start), _drug("A", 2, slots=("evening",), started_on=start),
                    _drug("B", 3, started_on=start)]

        old = self.first(lines(FIRST))
        middle = self.confirm(self.regular_copy(old, SECOND, lines(SECOND)))
        changes = {slot: _item("none", start=THIRD, position=1, role="continue", timings=[slot],
                               previous=_ref(middle, number))
                   for number, slot in enumerate(("morning", "evening"), 1)}
        if evening_is_new:
            changes["evening"] = {"relation": "none", "role": "new", "position": 1, "timings": ["evening"],
                                  "starts_on": THIRD, "confirmation": "confirmed", "evidence": "prescription"}
        dates = {"started_on": THIRD, "ended_on": until}
        current = self.w.create(THIRD, [_drug("A", 1, slots=("morning", "evening"), **dates), _drug("B", 2, **dates)],
                                changes=[changes[slot] for slot in order])
        self.assertEqual(self.held(current), [])
        return old, current

    def held(self, rx, day=NEXT):
        """薬 A の行で、継続未確認になった服用時点。"""
        item, = [row for row in self.w.regular(day) if row["prescription_id"] == rx["prescription_id"]]
        return [check["timing"] for check in item["rows"][0]["checks"] if "continuation_unknown" in check["reasons"]]

    def test_each_timing_follows_its_own_source_row_in_either_order(self):
        for order in (("morning", "evening"), ("evening", "morning")):
            for position, slot in ((1, "morning"), (2, "evening")):
                with self.subTest(order=order, stopped=slot):
                    self.setUp()
                    old, current = self.merged(order=order)
                    self.stop(old, position=position)
                    self.assertEqual(self.held(current), [slot])

    def test_the_copy_of_the_merged_row_keeps_the_stopped_timing(self):
        old, current = self.merged()
        dates = {"started_on": "2027-02-02", "ended_on": "2027-04-30"}
        following = self.previous_do(current, "2027-02-02", [
            _drug("A", 1, slots=("morning", "evening"), **dates), _drug("B", 2, **dates)])
        self.stop(old)
        self.assertEqual(self.held(following), ["morning"])

    def automatic(self, current, day, lines, **values):
        """次の処方を入力したときに、行ごとに開始日が自動で入るかを返す照会。"""
        key = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                              (current["prescription_id"],)).fetchone()[0]
        body = {"values": self.w.values(day, lines, copied_from=current["prescription_id"], **values),
                "expected_source_version": current["version"], "expected_previous_key": f"source:{key}",
                "regular_starts": True}
        return lambda: [row["decision"] == "auto_initial"
                        for row in self.w.write("prescription.preview", body)["regular_starts"]["lines"]]

    def test_the_automatic_start_date_after_the_merged_row_sees_both_timings(self):
        # まとめた行そのものは対応未確認で自動にならないため、一度複製した次の処方で確かめる。
        for position in (1, 2):
            with self.subTest(stopped=position):
                self.setUp()
                old, current = self.merged(until="2027-02-25")
                current = self.confirm(current)

                def lines(**dates):
                    return [_drug("A", 1, slots=("morning", "evening"), **dates), _drug("B", 2, **dates)]

                current = self.confirm(self.previous_do(current, "2027-02-26", lines(started_on="2027-02-26")))
                decisions = self.automatic(current, "2027-03-26", lines())

                self.assertEqual(decisions(), [True, True])
                self.stop(old, position=position)
                self.assertEqual(decisions(), [False, True])

    def test_a_timing_confirmed_as_new_is_not_held_by_the_old_row(self):
        old, current = self.merged(evening_is_new=True)
        self.stop(old, position=2)
        self.assertEqual(self.held(current), [])
        self.stop(old)
        self.assertEqual(self.held(current), ["morning"])

    def test_continuations_that_point_at_each_other_still_answer(self):
        old, current = self.merged()
        self.stop(old)
        self.assertEqual(self.held(current), ["morning"])
        dates = {"started_on": "2027-02-02", "ended_on": "2027-04-30"}
        loop = self.w.create("2027-02-02", [_drug("A", 1, **dates), _drug("A", 2, slots=("evening",), **dates)], changes=[
            _item("none", start="2027-02-02", position=1, role="continue", previous={"position": 2}),
            _item("none", start="2027-02-02", position=2, role="continue", previous={"position": 1})])
        self.assertEqual(self.held(loop), [])

    def test_a_stop_on_the_day_the_timing_moved_is_not_taken_as_earlier(self):
        old = self.first()
        middle = self.confirm(self.regular_copy(old, SECOND))
        dates = {"started_on": THIRD, "ended_on": "2027-04-30"}
        current = self.w.create(THIRD, [_drug("A", 1, slots=("evening",), **dates), _drug("B", 2, **dates)], changes=[
            _item("none", start=STARTS_ON, position=1, role="continue", previous=_ref(middle, 1))])
        self.assertEqual(self.held(current), [])
        self.stop(old)
        self.assertEqual(self.held(current), ["evening"])

    # 継続・再開の指示が行の一部の時点だけに及ぶ場合と、写しで時点が増減した場合。

    def both(self, start, slots=("morning", "evening"), **fields):
        dates = {"started_on": start, **fields}
        return [_drug("A", 1, slots=slots, **dates), _drug("B", 2, **dates)]

    def stop_timing(self, target, timing, *, position=1):
        return self.w.create(copied.STOPPED_ON, [_drug("C", days=3)], institution="合成別院", changes=[
            _item("stop", start=STARTS_ON, previous=_ref(target, position), timings=[timing])])

    def resumed_in_the_morning(self):
        old = self.first(self.both(FIRST))
        self.w.create("2026-12-19", [_drug("C", days=3)], institution="合成別院", changes=[
            _item("hold", start="2026-12-20", previous=_ref(old, 1), timings=["morning"])])
        middle = self.confirm(self.previous_do(old, SECOND, self.both(SECOND), changes=[
            _item("resume", start=SECOND, position=1, role="continue", previous=_ref(old, 1), timings=["morning"])]))
        current = self.previous_do(middle, THIRD, self.both(THIRD))
        self.assertEqual(self.held(current), [])
        return old, current

    def test_a_partial_resume_leaves_the_other_timing_to_the_copy(self):
        for timing in ("evening", "morning"):
            with self.subTest(stopped=timing):
                self.setUp()
                old, current = self.resumed_in_the_morning()
                self.stop_timing(old, timing)
                self.assertEqual(self.held(current), [timing])

    def reduced(self, order):
        old, middle = self.merged(order=order)
        current = self.previous_do(middle, "2027-02-02", self.both("2027-02-02", ("morning",)))
        self.assertEqual(self.held(current), [])
        return old, current

    def test_a_timing_dropped_by_the_copy_does_not_spread_to_the_kept_one(self):
        for order in (("morning", "evening"), ("evening", "morning")):
            for position, expected in ((2, []), (1, ["morning"])):
                with self.subTest(order=order, stopped=position):
                    self.setUp()
                    old, current = self.reduced(order)
                    self.stop(old, position=position)
                    self.assertEqual(self.held(current), expected)

    def test_the_automatic_start_date_follows_the_same_timings(self):
        def lines(slots):
            return [_drug("A", 1, slots=slots), _drug("B", 2)]

        old, current = self.resumed_in_the_morning()
        dated = self.automatic(self.confirm(current), "2027-02-26", lines(("morning", "evening")))
        self.assertEqual(dated(), [True, True])
        self.stop_timing(old, "evening")
        self.assertEqual(dated(), [False, True])

        self.setUp()
        old, current = self.reduced(("morning", "evening"))
        dated = self.automatic(self.confirm(current), "2027-03-02", lines(("morning",)))
        self.assertEqual(dated(), [True, True])
        self.stop(old, position=2)
        self.assertEqual(dated(), [True, True])
        self.stop(old)
        self.assertEqual(dated(), [False, True])

    def test_a_timing_added_by_the_copy_follows_only_a_whole_row_stop(self):
        for timing, expected in ((None, ["morning", "evening"]), ("morning", ["morning"])):
            with self.subTest(stopped=timing):
                self.setUp()
                old = self.first()
                current = self.previous_do(old, SECOND, self.both(SECOND))
                self.stop_timing(old, timing) if timing else self.stop(old)
                self.assertEqual(self.held(current), expected)

    def test_rows_without_timings_on_both_sides_are_held(self):
        def lines(start):
            return [{**line, "timings": []} for line in self.drugs(start)]

        old = self.first(lines(FIRST))
        current = self.previous_do(old, SECOND, lines(SECOND))
        self.assertEqual(self.held(current), [])
        self.stop(old)
        self.assertEqual(self.held(current), ["unknown"])

    # 指示が時点を指定する行を、指示のない時点だけに減らした写し。

    def narrowed(self, kind, keep):
        """朝だけに新規または再開を確認した朝夕の行を、keep の時点だけに写す。"""
        old = self.first(self.both(FIRST, ("evening",) if kind == "new" else ("morning", "evening")))
        if kind == "new":
            change = {"relation": "none", "role": "new", "position": 1, "timings": ["morning"], "starts_on": SECOND,
                      "confirmation": "confirmed", "evidence": "prescription"}
        else:
            self.w.create("2026-12-19", [_drug("C", days=3)], institution="合成別院", changes=[
                _item("hold", start="2026-12-20", previous=_ref(old, 1), timings=["morning"])])
            change = _item("resume", start=SECOND, position=1, role="continue", previous=_ref(old, 1),
                           timings=["morning"])
        middle = self.confirm(self.previous_do(old, SECOND, self.both(SECOND), changes=[change]))
        current = self.previous_do(middle, THIRD, self.both(THIRD, (keep,)))
        self.assertEqual(self.held(current), [])
        return old, current

    def test_an_instruction_for_the_dropped_timing_does_not_cover_the_kept_one(self):
        # 再開の場合の中止は、再開日より前に発効している。
        for kind, start in (("new", STARTS_ON), ("resume", "2026-12-25")):
            for keep, expected in (("evening", ["evening"]), ("morning", [])):
                with self.subTest(kind=kind, kept=keep):
                    self.setUp()
                    old, current = self.narrowed(kind, keep)
                    self.stop(old, start=start, issued="2026-12-24" if kind == "resume" else copied.STOPPED_ON)
                    self.assertEqual(self.held(current), expected)

    def test_the_automatic_start_date_of_the_kept_timing_sees_the_stop(self):
        for kind, start in (("new", STARTS_ON), ("resume", "2026-12-25")):
            with self.subTest(kind=kind):
                self.setUp()
                old, current = self.narrowed(kind, "evening")
                dated = self.automatic(self.confirm(current), "2027-02-26",
                                       [_drug("A", 1, slots=("evening",)), _drug("B", 2)])
                self.assertEqual(dated(), [True, True])
                self.stop(old, start=start, issued="2026-12-24" if kind == "resume" else copied.STOPPED_ON)
                self.assertEqual(dated(), [False, True])

    # 朝と夕の行を前回Doで1行にまとめ、夕だけ継続を確認してから写す。

    def merged_by_do(self):
        def two(start):
            return [_drug("A", 1, started_on=start), _drug("A", 2, slots=("evening",), started_on=start),
                    _drug("B", 3, started_on=start)]

        old = self.first(two(FIRST))
        middle = self.confirm(self.previous_do(old, SECOND, self.both(SECOND), changes=[
            _item("none", start=SECOND, position=1, role="continue", previous=_ref(old, 2), timings=["evening"])]))
        current = self.previous_do(middle, THIRD, self.both(THIRD))
        self.assertEqual(self.held(current), [])
        return old, current

    def test_each_merged_timing_stays_with_the_source_row_that_has_it(self):
        for position, slot in ((2, "evening"), (1, "morning")):
            with self.subTest(stopped=slot):
                self.setUp()
                old, current = self.merged_by_do()
                self.stop(old, position=position)
                self.assertEqual(self.held(current), [slot])

    def test_a_row_corrected_to_both_timings_takes_the_other_from_the_row_that_has_it(self):
        def two(start):
            return [_drug("A", 1, started_on=start), _drug("A", 2, slots=("evening",), started_on=start),
                    _drug("B", 3, started_on=start)]

        # 写した行の対応は残したまま、訂正で朝の行を消して夕の行を朝夕にする(逆も同じ)。
        for copy in ("previous_do", "regular_copy"):
            for kept, position, slot in (("evening", 2, "evening"), ("evening", 1, "morning"),
                                         ("morning", 2, "evening"), ("morning", 1, "morning")):
                with self.subTest(copy=copy, kept=kept, stopped=slot):
                    self.setUp()
                    old = self.first(two(FIRST))
                    current = getattr(self, copy)(old, SECOND, two(SECOND))
                    lines = [dict(line) for line in current["lines"]]
                    keep = 0 if kept == "morning" else 1
                    both = {**lines[keep], "timings": ["morning", "evening"], "per_day": 2, "rp_no": 1}
                    current = self.w.update(current, lines=[both, {**lines[2], "rp_no": 2}], prep_groups=[], mixes=[])
                    self.assertEqual(self.held(current), [])
                    self.stop(old, position=position)
                    self.assertEqual(self.held(current), [slot])

    def test_two_source_rows_with_the_same_timing_are_both_checked(self):
        def two(start):
            return [_drug("A", 1, started_on=start), _drug("A", 2, amount="2", started_on=start),
                    _drug("B", 3, started_on=start)]

        for position in (1, 2):
            with self.subTest(stopped=position):
                self.setUp()
                old = self.first(two(FIRST))
                current = self.previous_do(old, SECOND, [_drug("A", 1, amount="3", started_on=SECOND),
                                                         _drug("B", 2, started_on=SECOND)])
                self.assertEqual(self.held(current), [])
                self.stop(old, position=position)
                self.assertEqual(self.held(current), ["morning"])

class CarriedLineageDates(TestCase):
    """同じ照合を、引継ぎで登録した処方の開始日の自動候補でも確かめる。"""
    setUp = copied.CarriedStop.setUp
    scan = copied.CarriedStop.scan
    confirm = copied.CarriedStop.confirm
    preview_next = copied.CarriedStop.preview_next
    today = copied.CarriedStop.today
    dated = copied.CarriedStop.dated
    offered = copied.CarriedStop.offered
    register = copied.CarriedStop.register
    stop_old = copied.CarriedStop.stop

    def test_a_total_change_on_the_source_row_stops_only_that_automatic_date(self):
        current = self.confirm(self.today(None))
        self.assertEqual(self.dated(current), [1, 2])
        self.w.create("2026-12-30", [_drug("A", amount="2", days=3)], institution="合成別院", changes=[
            _item("total", start="2026-12-29", ends_on="2027-04-30", position=1, role="continue",
                  previous=_ref(self.old, 1))])
        self.assertEqual(self.dated(current), [2])

    def continued(self, current):
        """引き継いだ処方の薬 A を旧行にして、手入力の処方で継続を確認する。"""
        lines = [_drug(key, pos, started_on="2027-01-20", ended_on="2027-03-31") for pos, key in enumerate("AB", 1)]
        return self.w.create("2027-01-20", lines, changes=[
            _item("none", start="2027-01-20", position=1, role="continue", previous=_ref(current, 1))])

    def test_a_later_stop_passes_the_continuation_and_the_carried_date(self):
        following = self.continued(self.confirm(self.today(None)))
        self.assertEqual(self.offered(following, "2027-02-23"), [1, 2])
        self.stop_old("2027-02-01")
        self.assertEqual(self.offered(following, "2027-02-23"), [2])

    def test_a_stop_before_the_continuation_does_not_pass_the_carried_date(self):
        following = self.continued(self.confirm(self.today(None)))
        self.stop_old("2026-12-29")
        self.assertEqual(self.offered(following, "2027-02-23"), [1, 2])
