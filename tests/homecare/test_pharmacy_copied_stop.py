"""複製した今回分より後に、別の処方が複製元の行を指名して中止・休止した場合の次回候補（#1735・#1749）。すべて合成。

直前の処方だけを根拠に今回分の中止とは断定しない。明示されていない継続は要確認（review）にして自動で写さない。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world
import test_pharmacy_read_late_change as late

FIRST, SECOND, THIRD, NEXT = "2026-12-04", "2027-01-01", "2027-01-29", "2027-03-01"
STOPPED_ON, STARTS_ON = "2027-02-05", "2027-02-10"


class CopiedStop(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def drugs(self, start):
        return [_drug(key, rp, started_on=start) for rp, key in enumerate("AB", 1)]

    def confirm(self, rx):
        return self.w.write("prescription.confirm-periods",
                            {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def first(self, lines=None):
        return self.confirm(self.w.create(FIRST, lines or self.drugs(FIRST)))

    def send(self, request, **extra):
        values = request.pop("values")
        return self.w.write("prescription.create", self.w.request(values, **request, **extra))["record"]

    def offered(self, rx_id, day):
        """画面が使う処方日指定と、開始日指定の二つの照会で、指定した処方の行の状態を返す。"""
        by_route = {"issued_on": self.w.read(part="previous-regular", issued_on=day)["items"],
                    "on": self.w.regular(day)}
        found = {}
        for route, items in by_route.items():
            item, = [row for row in items if row["prescription_id"] == rx_id]
            found[route] = [row["status"] for row in item["rows"]]
        return found

    def assert_rows(self, rx, expected, day=NEXT):
        self.assertEqual(self.offered(rx["prescription_id"], day), {"issued_on": expected, "on": expected})

    def regular_copy(self, source, day, lines=None):
        """元行を明示して写す（regular_copy）。"""
        item, = [row for row in self.w.regular(day) if row["prescription_id"] == source["prescription_id"]]
        lines = lines or self.drugs(day)
        return self.send(_copy(self.w, item, day, lines, positions=list(range(1, len(lines) + 1))))

    def previous_do(self, source, day, lines=None, **fields):
        """全行の前回Do。元行の指定は送らない。"""
        request = _copy(self.w, source, day, lines or self.drugs(day), **fields)
        row = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                              (source["prescription_id"],)).fetchone()
        return self.send(request, expected_previous_key=f"source:{row[0]}")

    def stop(self, target, *, position=1, relation="stop", start=STARTS_ON, issued=STOPPED_ON, kind="regular"):
        """別の処方元の処方が、指定した版の行を名指しして中止・休止する。"""
        return self.w.create(issued, [_drug("C", days=3)], kind=kind, institution="合成別院",
                             changes=[_item(relation, start=start, previous=_ref(target, position))])

    # 後から届いた中止・休止。A は要確認、別の薬 B は影響を受けない。

    def test_late_stop_after_a_row_specified_copy(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        self.assert_rows(current, ["eligible", "eligible"])
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_late_stop_after_the_copy_period_was_confirmed(self):
        old = self.first()
        current = self.confirm(self.regular_copy(old, SECOND))
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_late_stop_after_a_whole_prescription_do(self):
        old = self.first()
        current = self.previous_do(old, SECOND)
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_late_stop_of_the_first_row_reaches_the_second_copy(self):
        old = self.first()
        middle = self.confirm(self.regular_copy(old, SECOND))
        current = self.regular_copy(middle, THIRD)
        self.stop(old)
        self.assert_rows(current, ["review", "eligible"])

    def test_late_hold_is_reviewed_like_a_stop(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        self.stop(old, relation="hold")
        self.assert_rows(current, ["review", "eligible"])

    def test_late_stop_on_a_temporary_prescription_is_not_ignored(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        self.stop(old, kind="temporary")
        self.assert_rows(current, ["review", "eligible"])

    def test_a_copy_registered_after_the_stop_does_not_resume_by_itself(self):
        old = self.first()
        self.stop(old, start="2026-12-20", issued="2026-12-19")
        current = self.previous_do(old, SECOND)
        self.assert_rows(current, ["review", "eligible"])

    def test_stopping_the_morning_line_leaves_the_evening_line(self):
        def lines(start):
            return [_drug("A", 1, started_on=start), _drug("A", 2, slots=("evening",), started_on=start),
                    _drug("B", 3, started_on=start)]

        old = self.first(lines(FIRST))
        current = self.regular_copy(old, SECOND, lines(SECOND))
        self.assert_rows(current, ["eligible", "eligible", "eligible"])
        self.stop(old)
        self.assert_rows(current, ["review", "eligible", "eligible"])

    # 自動で写す経路。

    def test_late_stop_blocks_the_automatic_start_date_of_the_stopped_drug_only(self):
        old = self.first()
        current = self.confirm(self.regular_copy(old, SECOND))
        key = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                              (current["prescription_id"],)).fetchone()[0]
        body = {"values": self.w.values(THIRD, [_drug("A"), _drug("B", 2)],
                                        copied_from=current["prescription_id"]),
                "expected_source_version": current["version"], "expected_previous_key": f"source:{key}",
                "regular_starts": True}

        def decisions():
            lines = self.w.write("prescription.preview", body)["regular_starts"]["lines"]
            return [row["decision"] for row in lines]

        self.assertEqual(decisions(), ["auto_initial", "auto_initial"])
        self.stop(old)
        after_a, after_b = decisions()
        self.assertEqual((after_a != "auto_initial", after_b), (True, "auto_initial"))

    def test_late_stop_refuses_a_fresh_request_that_copies_the_stopped_drug(self):
        """候補を読み直した後でも、中止された薬を含む元行の指定は登録できない。"""
        old = self.first()
        current = self.confirm(self.regular_copy(old, SECOND))
        self.stop(old)
        before = None
        with self.assertRaises((Conflict, InvalidFields)):
            item, = [row for row in self.w.regular(NEXT) if row["prescription_id"] == current["prescription_id"]]
            request = _copy(self.w, item, NEXT, self.drugs(NEXT), positions=[1, 2])
            before = list(self.db.iterdump())
            self.send(request)
        self.assertEqual(list(self.db.iterdump()), before)

    def test_a_stop_already_in_effect_on_the_next_issue_date_blocks_the_automatic_start(self):
        old = self.first()
        current = self.confirm(self.regular_copy(old, SECOND))
        self.stop(old, start=THIRD, issued="2027-01-20")
        key = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                              (current["prescription_id"],)).fetchone()[0]
        preview = self.w.write("prescription.preview", {
            "values": self.w.values(THIRD, [_drug("A"), _drug("B", 2)], copied_from=current["prescription_id"]),
            "expected_source_version": current["version"], "expected_previous_key": f"source:{key}",
            "regular_starts": True})
        after_a, after_b = [row["decision"] for row in preview["regular_starts"]["lines"]]
        self.assertEqual((after_a != "auto_initial", after_b), (True, "auto_initial"))

    def test_a_stop_naming_the_corrected_source_still_reaches_the_copy(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        corrected = self.w.update(old, note="合成の訂正メモ")
        self.assertGreater(corrected["version"], old["version"])
        self.stop(corrected)
        self.assert_rows(current, ["review", "eligible"])

    # 対照。ここは現在も通り、修正後も A を巻き込まない。

    def test_a_voided_stop_returns_the_copy_to_eligible(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        stopping = self.stop(old)
        self.w.write("prescription.void", {"id": stopping["prescription_id"], "kind": "entry_error", "note": "",
                                           "expected_version": stopping["version"]})
        self.assert_rows(current, ["eligible", "eligible"])

    def test_a_stop_that_has_not_started_does_not_hold_the_copy(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        self.stop(old, start="2027-04-01")
        self.assert_rows(current, ["eligible", "eligible"])

    def test_a_residual_recount_alone_does_not_hold_the_copy(self):
        old = self.first()
        current = self.regular_copy(old, SECOND)
        line = old["lines"][0]
        self.w.write("residual.save", {"values": {
            "drug_name": line["drug_name"], "code_system": line["code_system"], "drug_code": line["drug_code"],
            "patient_id": self.w.pid, "quantity": 7, "unit": "錠", "reuse": True}})
        self.assert_rows(current, ["eligible", "eligible"])

    def test_an_explicit_resume_after_the_stop_is_kept(self):
        old = self.first()
        self.stop(old, start="2026-12-20", issued="2026-12-19")
        current = self.previous_do(old, SECOND, changes=[
            _item("resume", start=SECOND, position=1, role="continue", previous=_ref(old, 1))])
        self.assert_rows(current, ["eligible", "eligible"])

    def test_a_row_declared_new_on_the_copy_is_not_held_by_a_late_stop(self):
        old = self.first()
        current = self.previous_do(old, SECOND, changes=[_item("none", start=SECOND, position=1, role="new")])
        self.stop(old)
        self.assert_rows(current, ["eligible", "eligible"])

    def test_an_independent_manual_prescription_is_not_linked_by_the_drug_name(self):
        old = self.first()
        current = self.w.create(SECOND, self.drugs(SECOND))
        self.stop(old)
        self.assert_rows(current, ["eligible", "eligible"])

    def test_another_product_entered_in_the_copy_is_not_linked_by_the_drug_name(self):
        old = self.first()
        lines = self.drugs(SECOND)
        lines[0] = dict(lines[0], drug_code="690000004")
        current = self.previous_do(old, SECOND, lines)
        self.stop(old)
        self.assert_rows(current, ["eligible", "eligible"])

    def test_the_replacement_that_the_copy_descends_from_does_not_hold_it(self):
        """系譜の行が切替先なら、旧行を外した指示は今回の薬を止めていない。"""
        def increased(start):
            return [_drug("A", amount="2", started_on=start), _drug("B", 2, started_on=start)]

        old = self.first()
        middle = self.confirm(self.previous_do(old, SECOND, increased(SECOND), changes=[
            _item("replace", start=SECOND, ends_on="2027-06-30", position=1, role="continue",
                  previous=_ref(old, 1))]))
        current = self.regular_copy(middle, THIRD, increased(THIRD))
        self.assert_rows(current, ["eligible", "eligible"])


class CarriedStop(TestCase):
    """copied_from を持たず、作成時の日付の引継ぎだけで元の行につながる処方の対照。"""
    setUp = late.ReadLateChange.setUp
    scan = late.ReadLateChange.scan
    confirm = late.ReadLateChange.confirm
    preview_next = late.ReadLateChange.preview_next
    register = late.ReadLateChange.register
    today = late.ReadLateChange.today

    def stop(self, start):
        return self.w.create("2026-12-30", [_drug("C", days=3)], institution="合成別院",
                             changes=[_item("stop", start=start, previous=_ref(self.old, 1))])

    def offered(self, rx, day=late.NEXT_DAY):
        item, = [row for row in self.w.regular(day) if row["prescription_id"] == rx["prescription_id"]]
        return item["positions"]

    def dated(self, rx, issued="2027-01-20"):
        _, shown = self.preview_next(rx, self.w.values(issued, [_drug("A", 1), _drug("B", 2)]))
        plan = shown["regular_starts"]["carryover"]
        return [item["target"]["number"] for item in (plan or {}).get("targets", ())]

    def test_a_stop_after_the_next_period_does_not_hold_the_carried_drug(self):
        current = self.confirm(self.today(None))
        self.stop("2027-04-01")
        self.assertEqual((self.offered(current), self.dated(current)), ([1, 2, 3], [1, 2]))

    def test_a_stop_within_the_next_period_holds_only_the_stopped_drug(self):
        current = self.confirm(self.today(None))
        self.stop("2027-02-01")
        self.assertEqual(self.dated(current), [2])

    def test_a_voided_stop_returns_the_carried_drug(self):
        current = self.confirm(self.today(None))
        stopping = self.stop("2026-12-29")
        self.w.write("prescription.void", {"id": stopping["prescription_id"], "kind": "entry_error", "note": "",
                                           "expected_version": stopping["version"]})
        self.assertEqual((self.offered(current), self.dated(current)), ([1, 2, 3], [1, 2]))

    def test_the_second_carryover_keeps_holding_the_first_source_row(self):
        current = self.confirm(self.today(None))
        following = self.register(current, self.w.values("2027-01-20", [_drug("A", 1), _drug("B", 2)]))
        following = self.confirm(following)
        self.assertEqual(self.offered(following, "2027-02-23"), [1, 2])
        self.stop("2026-12-29")
        self.assertEqual(self.offered(following, "2027-02-23"), [2])

    def test_a_drug_typed_over_the_carried_row_is_not_held(self):
        current = self.confirm(self.today(None))
        lines = [dict(line) for line in current["lines"]]
        lines[0] = _drug("E", 1, started_on="2026-12-29", ended_on="2027-01-25")
        current = self.w.update(current, lines=lines, prep_groups=[], mixes=[])
        self.stop("2026-12-29")
        self.assertIn(1, self.offered(current))
