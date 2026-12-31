"""#1760 期限付きの変更後総量の行を複製した後の定期候補。合成処方と公開APIだけを使う。

Aの朝2単位を、Bで1月4日から8日だけ総量1単位にする。合成薬Zは指示のない別の薬。
番号指定の複製は、今の画面が送る処方日つき（`issued_on`）と、開始日だけの旧式の両方で確かめる。
複製を登録した後に届く指示（後着指示）は、複製元のBの行への中止・休止を確かめる。
さらに前のAの行を中止した場合も、総量の対象になった薬を次の候補に自動で採らないことを確かめる。
保留の状態名と理由は固定しない。総量の指示を持たない手入力の行は、Aの中止を引き継がない。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world


def _a(start, end, amount="1"):
    return _drug("A", amount=amount, started_on=start, ended_on=end)


def _pair(start, end):
    return [_a(start, end), _drug("Z", 2, started_on=start, ended_on=end)]


OK = ("eligible", ())
BOTH_OK = ([1, 2], [("1", *OK), ("1", *OK)])
FORMS = ("on", "issued_on")  # 開始日だけの旧式と、処方日つきの現行形式。


class TotalAfterCopy(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "total.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def orders(self, *, kind="regular", old=None):
        """A(朝2単位)とB(総量)を登録する。old はBより前のAの行への指示。"""
        w = self.w
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        a = w.create("2027-01-01", [_a("2027-01-01", "2027-01-28", "2"),
                                    _drug("Z", 2, started_on="2027-01-01", ended_on="2027-01-28")])
        if old:
            changes = [_item("stop", previous=_ref(a), start="2027-01-02")]
            if old == "resumed":
                changes.append(_item("resume", previous=_ref(a), role="continue", start="2027-01-03"))
            w.create("2027-01-02", [_a(None, None, "2") if old == "resumed" else _drug("C")],
                     kind="temporary", changes=changes)
        rows = _pair("2027-01-04", "2027-01-08") if kind == "regular" else [_a("2027-01-04", "2027-01-08")]
        total = _item("total", previous=_ref(a), role="continue", start="2027-01-04", ends_on="2027-01-08")
        return a, w.create("2027-01-04", rows, kind=kind, changes=[total])

    def source(self, day, form="on"):
        """開始日だけの旧式か、処方日つきの現行形式で照会する。"""
        source, = (self.w.read(part="previous-regular", issued_on=day)["items"]
                   if form == "issued_on" else self.w.regular(day))
        return source

    def candidates(self, day, form="on"):
        """定期候補の行番号と、行ごとの量・状態・理由。"""
        source = self.source(day, form)
        return source["positions"], [
            (row["line"]["dosage"]["amount"], row["status"],
             tuple(sorted({reason for check in row["checks"] for reason in check["reasons"]})))
            for row in source["rows"]]

    def source_id(self, day):
        """定期候補の元になった処方。"""
        return self.source(day)["prescription_id"]

    def copy_request(self, day, lines, positions, *, issued=None, form="on"):
        """day の照会結果から複製する。issued を指定すると処方日だけを変える。"""
        source = self.source(day, form)
        request = _copy(self.w, source, day, lines, positions=positions)
        request["expected_previous_key"] = source["source_key"]
        if form == "issued_on":
            request["values"]["regular_copy"]["issued_on"] = day
        if issued:
            request["values"]["issued_on"] = issued
        return request

    def copy(self, day, lines, positions=(1, 2), *, form="on"):
        """番号を指定して(None なら通常の前回Do)複製し、画面に返る継続日と理由も返す。"""
        request = self.copy_request(day, lines, None if positions is None else list(positions), form=form)
        shown = self.w.write("prescription.preview", dict(request, regular_starts=True))["regular_starts"]
        record = self.w.write("prescription.create", self.w.request(**request))["record"]
        return record, {row["position"]: row for row in shown["lines"]}

    def rejected(self, day, lines, positions, *, issued=None):
        with self.assertRaises(InvalidFields) as raised:
            self.w.write("prescription.preview", self.copy_request(day, lines, positions, issued=issued))
        self.assertEqual(raised.exception.fields, ["regular_copy.positions"])

    def test_two_numbered_copies_never_bring_back_the_old_amount(self):
        for form in FORMS:
            with self.subTest(form=form):
                _, b = self.orders()
                self.assertEqual(self.source_id("2027-01-09"), b["prescription_id"])
                self.assertEqual(self.candidates("2027-01-09"), ([2], [("1", "excluded", ("ended",)), ("1", *OK)]))
                first, shown = self.copy("2027-01-06", _pair("2027-01-06", "2027-01-20"), form=form)
                self.assertEqual((shown[1]["reference_started_on"], shown[1]["previous_ended_on"]),
                                 ("2027-01-09", "2027-01-08"))
                self.assertLessEqual({"total", "intervening_change"}, set(shown[1]["reasons"]))
                self.assertFalse({"total", "intervening_change"} & set(shown[2]["reasons"]))
                self.assertEqual(first["copied_from"], b["prescription_id"])
                for day in ("2027-01-09", "2027-01-21"):
                    self.assertEqual(self.source_id(day), first["prescription_id"])
                    self.assertEqual(self.candidates(day), BOTH_OK)
                second, shown = self.copy("2027-01-21", _pair("2027-01-21", "2027-02-03"), form=form)
                self.assertEqual((shown[1]["reference_started_on"], shown[1]["previous_ended_on"]),
                                 ("2027-01-21", "2027-01-20"))
                self.assertNotIn("total", shown[1]["reasons"])
                self.assertEqual(second["copied_from"], first["prescription_id"])
                self.assertEqual(self.source_id("2027-02-04"), second["prescription_id"])
                self.assertEqual(self.candidates("2027-02-04"), BOTH_OK)

    def test_after_the_total_ends_only_the_unrelated_row_is_a_numbered_copy_source(self):
        # 処方日は1月6日のまま、照会の範囲と版を開始日の1月9日にそろえる。
        _, b = self.orders()
        lines = _pair("2027-01-09", "2027-01-20")
        self.rejected("2027-01-09", lines, [1, 2], issued="2027-01-06")
        request = self.copy_request("2027-01-09", [dict(lines[1], rp_no=1)], [2], issued="2027-01-06")
        record = self.w.write("prescription.create", self.w.request(**request))["record"]
        self.assertEqual((record["issued_on"], record["copied_from"], [row["started_on"] for row in record["lines"]]),
                         ("2027-01-06", b["prescription_id"], ["2027-01-09"]))

    def test_a_temporary_total_row_is_not_a_numbered_copy_source(self):
        self.orders(kind="temporary")
        self.assertEqual(self.candidates("2027-01-06"), ([2], [("2", "review", ("total",)), ("1", *OK)]))
        self.rejected("2027-01-06", _pair("2027-01-06", "2027-01-20"), [1, 2])
        # 次の定期がまだなければ、期間後は確定期間内の元の行(朝2単位)へ戻る。
        self.assertEqual(self.candidates("2027-01-09"), ([1, 2], [("2", *OK), ("1", *OK)]))

    def test_an_earlier_stop_without_a_resume_blocks_the_numbered_copy(self):
        self.orders(old="stopped")
        self.assertEqual(self.candidates("2027-01-06"), ([2], [("1", "review", ("conflict",)), ("1", *OK)]))
        self.rejected("2027-01-06", _pair("2027-01-06", "2027-01-20"), [1, 2])

    def test_after_an_earlier_resume_the_copied_row_needs_review(self):
        self.orders(old="resumed")
        record, _ = self.copy("2027-01-06", _pair("2027-01-06", "2027-01-20"))
        held = ([2], [("1", "review", ("relation_missing",)), ("1", *OK)])
        for day in ("2027-01-09", "2027-01-21"):
            self.assertEqual(self.source_id(day), record["prescription_id"])
            self.assertEqual(self.candidates(day), held)
        self.rejected("2027-01-21", _pair("2027-01-21", "2027-02-03"), [1, 2])

    def test_a_copy_without_numbers_keeps_the_total_row_under_review(self):
        self.orders()
        self.copy("2027-01-06", _pair("2027-01-06", "2027-01-20"), None)
        self.assertEqual(self.candidates("2027-01-12"),
                         ([2], [("1", "review", ("continuation_unknown",)), ("1", *OK)]))

    def test_a_continuation_of_the_total_row_follows_later_orders_on_either_row(self):
        for kind in ("regular", "temporary"):
            for issued in ("2027-01-06", "2027-01-09"):
                with self.subTest(kind=kind, issued=issued):
                    a, b = self.orders(kind=kind)
                    link = _item("none", previous=_ref(b), role="continue", start="2027-01-09")
                    first = self.w.create(issued, [_a("2027-01-09", "2027-01-20")], changes=[link])
                    self.assertEqual(self.source_id("2027-01-12"), first["prescription_id"])
                    self.assertEqual(self.candidates("2027-01-12"), ([1], [("1", *OK)]))
                    self.assertEqual(self.candidates("2027-01-21"), ([], [("1", "review", ("period",))]))
                    for relation, target, reasons in (("stop", a, ("stop",)), ("stop", b, ("stop", "superseded")),
                                                      ("resume", a, ("superseded",))):
                        extra = {"role": "continue"} if relation == "resume" else {}
                        later = self.w.create(
                            "2027-01-10", [_a(None, None, "2") if extra else _drug("C")], kind="temporary",
                            changes=[_item(relation, previous=_ref(target), start="2027-01-12", **extra)])
                        self.assertEqual(self.candidates("2027-01-12"), ([], [("1", "excluded", reasons)]))
                        self.w.write("prescription.void", {
                            "id": later["prescription_id"], "kind": "entry_error",
                            "expected_version": later["version"]})
                    second, _ = self.copy("2027-01-19", [_a("2027-01-19", "2027-02-03")], (1,))
                    self.assertEqual(second["copied_from"], first["prescription_id"])
                    self.assertEqual(self.source_id("2027-02-04"), second["prescription_id"])
                    self.assertEqual(self.candidates("2027-02-04"), ([1], [("1", *OK)]))

    def test_a_later_stop_or_hold_on_the_total_row_reaches_the_numbered_copy(self):
        # (指示, Bの行, 開始日, 照会日に保留する行)
        cases = (("stop", 1, "2027-01-12", 1), ("hold", 1, "2027-01-12", 1), ("stop", 2, "2027-01-12", 2),
                 ("stop", 1, "2027-01-07", 1), ("stop", 1, "2027-03-01", None))
        for form in FORMS:
            for relation, position, start, held in cases:
                with self.subTest(form=form, relation=relation, position=position, start=start):
                    _, b = self.orders()
                    first, _ = self.copy("2027-01-06", _pair("2027-01-06", "2027-01-20"), form=form)
                    self.assertEqual(self.candidates("2027-01-21"), BOTH_OK)
                    later = self.w.create("2027-01-07", [_drug("C")], kind="temporary",
                                          changes=[_item(relation, previous=_ref(b, position), start=start)])
                    expected = ([n for n in (1, 2) if n != held],
                                [("1", "review", ("continuation_unknown",)) if n == held else ("1", *OK)
                                 for n in (1, 2)])
                    self.assertEqual(self.source_id("2027-01-21"), first["prescription_id"])
                    self.assertEqual(self.candidates("2027-01-21"), expected)
                    next_rows = _pair("2027-01-21", "2027-02-03")
                    if held is None:
                        self.copy("2027-01-21", next_rows, form=form)
                        continue
                    with self.assertRaises(InvalidFields) as raised:
                        self.w.write("prescription.preview",
                                     self.copy_request("2027-01-21", next_rows, [1, 2], form=form))
                    self.assertEqual(raised.exception.fields, ["regular_copy.positions"])
                    self.w.write("prescription.void", {
                        "id": later["prescription_id"], "kind": "entry_error", "expected_version": later["version"]})
                    self.assertEqual(self.candidates("2027-01-21"), BOTH_OK)

    def stop_row(self, rx, position=1, *, start="2027-01-12"):
        """別の処方で、指定した行の中止を後から記録する。"""
        return self.w.create("2027-01-07", [_drug("C")], kind="temporary",
                             changes=[_item("stop", previous=_ref(rx, position), start=start)])

    def void(self, rx):
        self.w.write("prescription.void", {
            "id": rx["prescription_id"], "kind": "entry_error", "expected_version": rx["version"]})

    def test_a_later_stop_on_the_row_before_the_total_reaches_the_numbered_copy(self):
        # Cの期間中と期間後の照会。
        for form in FORMS:
            for day in ("2027-01-12", "2027-01-21"):
                with self.subTest(form=form, day=day):
                    a, _ = self.orders()
                    first, _ = self.copy("2027-01-06", _pair("2027-01-06", "2027-01-20"), form=form)
                    self.stop_row(a)
                    self.assertEqual(self.source(day, form)["prescription_id"], first["prescription_id"])
                    positions, rows = self.candidates(day, form)
                    self.assertEqual((positions, rows[1]), ([2], ("1", *OK)))
                    self.assertNotEqual(rows[0][1], "eligible")

    def test_a_stop_before_the_total_that_is_not_yet_due_or_is_voided_holds_nothing(self):
        for form in FORMS:
            for state in ("not_due", "voided"):
                with self.subTest(form=form, state=state):
                    a, _ = self.orders()
                    self.copy("2027-01-06", _pair("2027-01-06", "2027-01-20"), form=form)
                    stop = self.stop_row(a, start="2027-03-01" if state == "not_due" else "2027-01-12")
                    if state == "voided":
                        self.void(stop)
                    self.assertEqual(self.candidates("2027-01-21", form), BOTH_OK)

    def test_a_stop_before_the_total_does_not_reach_rows_typed_without_a_link(self):
        # Zの行はBで手入力したもの。Aの薬に総量の指示が無ければ、同じ薬名でも引き継がない。
        for form in FORMS:
            for linked, position in ((True, 2), (False, 1), (False, 2)):
                with self.subTest(form=form, linked=linked, position=position):
                    if linked:
                        a, _ = self.orders()
                    else:
                        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                        a = self.w.create("2027-01-01", [
                            _drug("A", amount="2", started_on="2027-01-01", ended_on="2027-01-28"),
                            _drug("Z", 2, started_on="2027-01-01", ended_on="2027-01-28")])
                        self.w.create("2027-01-04", _pair("2027-01-04", "2027-01-08"))
                    self.copy("2027-01-06", _pair("2027-01-06", "2027-01-20"), form=form)
                    self.stop_row(a, position)
                    self.assertEqual(self.candidates("2027-01-21", form), BOTH_OK)
