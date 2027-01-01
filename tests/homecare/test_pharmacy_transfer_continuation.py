"""#1871 薬剤師が明示した転院の対象薬と発効日を、前回定期・前回Do・次回の見通しで「要確認」にする。

公開の処方APIだけを使う完全合成の一時DB。記録の形・訂正・権限そのものは test_pharmacy_care_transfer が扱う。
次回の処方日が発効日より前なら適用しない。次回の日付が分からない見通しは、発効日を示して要確認にする。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world

EARLIER, ISSUED, MOVED = "2025-12-08", "2026-01-05", "2026-02-01"
BEFORE, LATER = "2026-01-31", "2026-04-01"
CANDIDATE, RECHECK = "candidate_if_same_composition", "needs_recheck_next"
A, B, C = "合成薬A", "合成薬B", "合成薬C"


def transfer(position, starts_on=MOVED):
    return {"relation": "care_transfer", "position": position, "starts_on": starts_on, "timings": [],
            "confirmation": "confirmed", "evidence": "pharmacist"}


def drugs(day, names="AB"):
    return [_drug(name, n, started_on=day) for n, name in enumerate(names, 1)]


class TransferContinuation(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "transfer.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.earlier = self.w.create(EARLIER, drugs(EARLIER))

    # ---- 公開 API の操作 ----
    def confirmed(self, rx):
        return self.w.write("prescription.confirm-periods", {
            "id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def current(self, names="AB", **fields):
        """期間を確定した今回の定期処方。転院がなければ次回の候補になる。"""
        return self.confirmed(self.w.create(ISSUED, drugs(ISSUED, names), **fields))

    def edit(self, rx, items, **fields):
        return dict(lines=rx["lines"], prep_groups=[], mixes=[], medication_changes=items, **fields)

    def record(self, rx, *items, **fields):
        return self.w.update(rx, **self.edit(rx, list(items), **fields))

    def withdraw(self, rx):
        return self.record(rx, medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])

    # ---- 読取り ----
    def candidates(self, day, rx):
        """前回定期の候補。``rx`` の薬名ごとの判定と理由。読取りは何も書かない。"""
        before = self.db.total_changes
        items = self.w.regular(day)
        self.assertEqual(self.db.total_changes, before)
        item, = [item for item in items if item["prescription_id"] == rx["prescription_id"]]
        rows = {row["line"]["drug_name"]: (row["status"], sorted({r for check in row["checks"]
                                                                 for r in check["reasons"]}))
                for row in item["rows"]}
        return item, rows

    def rows(self, day, rx):
        return self.candidates(day, rx)[1]

    def outlook(self, values, *, editing=None, **params):
        """登録・訂正の確認で開く次回の見通し。薬名ごとの詳細の行。確認は何も書かない。"""
        body = dict(values=values, next_regular_outlook=True, entry_summary=True, **params)
        if editing:
            body.update(id=editing["prescription_id"], expected_version=editing["version"])
        before = self.db.total_changes
        shown = self.w.write("prescription.preview", body)["next_regular_outlook"]
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(shown["status"], "ready", shown)
        return {row["drug_name"]: row for row in shown["details"]}

    def saved_outlook(self, rx):
        return self.outlook({"note": "合成の確認"}, editing=rx)

    def assert_transfer(self, row, on=MOVED):
        self.assertIn("care_transfer", row["reasons"], row)
        self.assertEqual((row["classification"], row.get("transfer_on")), (RECHECK, on), row)
        self.assertEqual(row.get("transfer_evidence"), "pharmacist", row)

    def assert_no_transfer(self, row):
        self.assertNotIn("care_transfer", row["reasons"], row)
        self.assertIsNone(row.get("transfer_on"), row)

    # ---- 前回定期と regular_copy ----
    def test_previous_regular_reviews_only_the_named_drug_from_the_effective_date(self):
        rx = self.current()
        base = {day: self.rows(day, rx) for day in (BEFORE, MOVED)}
        self.assertEqual([base[MOVED][name][0] for name in (A, B)], ["eligible", "eligible"])
        saved = self.record(rx, transfer(1))
        # 転院の記録は今回の処方を中止せず、薬の行も変えない。
        self.assertEqual((saved["lines"], saved.get("voided_at")), (rx["lines"], None))
        self.assertEqual(self.rows(BEFORE, saved), base[BEFORE])
        after = self.rows(MOVED, saved)
        self.assertEqual(after[A][0], "review", after)
        self.assertIn("care_transfer", after[A][1])
        self.assertEqual(after[B], base[MOVED][B])

    def test_a_temporary_drug_stays_excluded(self):
        rx = self.current("ABC")
        temporary = _item(start=ISSUED, role="temporary", position=3, ends_on="2026-01-10", timings=[])
        rx = self.record(rx, temporary)
        self.assertEqual(self.rows(MOVED, rx)[C][0], "excluded")
        saved = self.record(rx, temporary, transfer(1), transfer(3))
        after = self.rows(MOVED, saved)
        self.assertEqual((after[A][0], after[C][0]), ("review", "excluded"), after)

    def test_regular_copy_refuses_the_old_candidate_and_the_transferred_drug(self):
        rx = self.current()
        old, _ = self.candidates(MOVED, rx)
        stale = self.w.request(**_copy(self.w, old, MOVED, drugs(MOVED), positions=[1, 2]))
        saved = self.record(rx, transfer(1))
        before = self.db.total_changes
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.w.write("prescription.create", stale)
        self.assertEqual(self.db.total_changes, before)
        current, _ = self.candidates(MOVED, saved)
        self.assertEqual(current["positions"], [2])
        before = self.db.total_changes
        with self.assertRaises(InvalidFields) as caught:
            self.w.request(**_copy(self.w, current, MOVED, drugs(MOVED), positions=[1, 2]))
        self.assertEqual((caught.exception.fields, self.db.total_changes), (["regular_copy.positions"], before))
        request = self.w.request(**_copy(self.w, current, MOVED, drugs(MOVED, "B"), positions=[2]))
        copied = self.w.write("prescription.create", request)["record"]
        self.assertEqual([line["drug_name"] for line in copied["lines"]], [B])

    def test_next_prescription_before_the_effective_date_still_copies_both(self):
        saved = self.record(self.current(), transfer(1))
        item, _ = self.candidates(BEFORE, saved)
        self.assertEqual(item["positions"], [1, 2])
        request = self.w.request(**_copy(self.w, item, BEFORE, drugs(BEFORE), positions=[1, 2]))
        self.assertEqual(len(self.w.write("prescription.create", request)["record"]["lines"]), 2)

    # ---- 次回の見通し ----
    def test_preview_shows_the_date_while_the_next_date_is_unknown(self):
        rx = self.current()
        base = self.saved_outlook(rx)
        self.assertEqual([base[name]["classification"] for name in (A, B)], [CANDIDATE, CANDIDATE])
        # 保存前の訂正の確認と、保存した後の確認の両方で同じ行だけが要確認になる。
        drafted = self.outlook(self.edit(rx, [transfer(1)]), editing=rx)
        saved = self.saved_outlook(self.record(rx, transfer(1)))
        for label, rows in (("保存前", drafted), ("保存後", saved)):
            with self.subTest(label):
                self.assert_transfer(rows[A])
                self.assert_no_transfer(rows[B])
                self.assertEqual(rows[B]["classification"], CANDIDATE)

    # ---- 前回Do と複製の系譜 ----
    def do_values(self, source, day, **fields):
        return dict(values=self.w.values(day, drugs(day), copied_from=source["prescription_id"], **fields),
                    expected_source_version=source["version"],
                    expected_previous_key=f"source:{source['source_id']}")

    def do(self, source, day=BEFORE, **fields):
        request = self.w.request(**self.do_values(source, day, **fields))
        return self.confirmed(self.w.write("prescription.create", request)["record"])

    def test_previous_do_preview_and_copy_keep_the_review_on_the_same_drug(self):
        source = self.record(self.current(), transfer(1))
        body = self.do_values(source, BEFORE)
        rows = self.outlook(body.pop("values"), **body)
        self.assert_transfer(rows[A])
        self.assert_no_transfer(rows[B])
        copied = self.do(source)
        self.assertNotIn("medication_changes", copied)
        after = self.rows(MOVED, copied)
        self.assertEqual(after[A][0], "review", after)
        self.assertIn("care_transfer", after[A][1])
        self.assertEqual(after[B], ("eligible", []))

    def test_later_record_on_the_source_reaches_the_copy_and_withdrawal_releases_it(self):
        source = self.current()
        copied = self.do(source)
        base = self.rows(MOVED, copied)
        self.assertEqual(base, {A: ("eligible", []), B: ("eligible", [])})
        source = self.record(source, transfer(1))
        after = self.rows(MOVED, copied)
        self.assertIn("care_transfer", after[A][1], after)
        self.assertEqual((after[A][0], after[B]), ("review", base[B]))
        self.withdraw(source)
        self.assertEqual(self.rows(MOVED, copied), base)

    def test_same_drug_name_from_another_source_is_not_involved(self):
        self.w.create(EARLIER, drugs(EARLIER), institution="合成別院")
        other = self.current(institution="合成別院")
        base = self.rows(MOVED, other)
        self.record(self.current(), transfer(1))
        self.assertEqual(self.rows(MOVED, other), base)
        self.assert_no_transfer(self.saved_outlook(other)[A])

    def test_changing_the_institution_without_a_record_adds_no_review(self):
        source = self.current()
        moved = self.do(source, institution="合成転院先")
        for rx in (source, moved):
            with self.subTest(institution=rx["institution"]):
                self.assertFalse([r for _, reasons in self.rows(MOVED, rx).values() for r in reasons
                                  if r == "care_transfer"])
        # 転院先には比較元がなく詳細は出ないこともある。見通しのどこにも転院の理由を足さない。
        shown = self.w.write("prescription.preview", {
            "id": moved["prescription_id"], "expected_version": moved["version"],
            "values": {"note": "合成の確認"}, "next_regular_outlook": True, "entry_summary": True})
        self.assertNotIn("care_transfer", json.dumps(shown["next_regular_outlook"], ensure_ascii=False))

    # ---- 服用指示との共存 ----
    def events(self, rx, day):
        """薬の扱いの詳細を扱いごとに返す。読取りは何も書かない。"""
        before = self.db.total_changes
        events = self.w.detail(rx, day)["events"]
        self.assertEqual(self.db.total_changes, before)
        return {event["item"]["relation"]: event for event in events}

    def test_a_continuation_on_the_same_drug_and_date_is_judged_as_before(self):
        # 旧行を指定した継続と、指定しない継続。どちらも転院と同じ薬・同じ開始日。
        for label, previous in (("旧行あり", {"previous": _ref(self.earlier)}), ("旧行なし", {})):
            with self.subTest(label):
                continued = _item(role="continue", position=1, start=MOVED, timings=[], **previous)
                rx = self.w.create(ISSUED, drugs(ISSUED), changes=[continued],
                                   institution=f"合成診療所{label}")
                base = {day: self.events(rx, day)["none"]["timings"] for day in (BEFORE, MOVED)}
                self.assertEqual(base[MOVED]["morning"], {"state": "active", "applies": "after"})
                saved = self.record(rx, continued, transfer(1))
                for day in (BEFORE, MOVED):
                    events = self.events(saved, day)
                    self.assertEqual(events["none"]["timings"], base[day], day)
                    self.assertEqual(events["none"]["issues"], [], day)
                    moved = events["care_transfer"]["timings"]
                    self.assertTrue(moved)
                    self.assertEqual(list(moved.values()), [{"state": "unaffected", "applies": "none"}] * len(moved))

    # ---- 確定した期間 ----
    def test_adding_redating_and_withdrawing_keeps_the_confirmed_periods_and_doses(self):
        twice = [_drug("A", 1, slots=("morning", "evening"), amount="2", started_on=ISSUED),
                 _drug("B", 2, started_on=ISSUED)]
        rx = self.confirmed(self.w.create(ISSUED, twice))
        self.assertIsNotNone(rx["period_confirmed_at"])

        def kept(record, step):
            stored, = self.w.read(id=record["prescription_id"])["items"]
            for key in ("period_confirmed_at", "period_confirmed_by", "lines"):
                self.assertEqual(stored.get(key), rx.get(key), f"{step}: {key}")
            return record

        added = kept(self.record(rx, transfer(1)), "追加")
        redated = kept(self.record(added, transfer(1, LATER),
                                   medication_withdrawals=[{"number": 1, "reason": "correction"}]), "日付の訂正")
        self.assertEqual(redated["medication_changes"], [transfer(1, LATER)])
        self.assertNotIn("medication_changes", kept(self.withdraw(redated), "撤回"))

    # ---- 同じ製品を朝と夕の行に分けた場合。転院は指定した行だけ ----
    def split_source(self):
        """A を朝と夕の2行にした確定済みの定期処方。薬剤師が夕の行だけに転院を示す。"""
        lines = [_drug("A", 1, started_on=ISSUED), _drug("A", 2, slots=("evening",), started_on=ISSUED),
                 _drug("B", 3, started_on=ISSUED)]
        rx = self.confirmed(self.w.create(ISSUED, lines))
        return self.record(rx, transfer(2))

    def reordered(self, day, *, evening_amount="1"):
        """前回Do で B、A夕、A朝の順に入れ替えた行。"""
        return [_drug("B", 1, started_on=day),
                _drug("A", 2, slots=("evening",), amount=evening_amount, started_on=day),
                _drug("A", 3, started_on=day)]

    def do_of(self, source, lines, day=BEFORE):
        return dict(values=self.w.values(day, lines, copied_from=source["prescription_id"]),
                    expected_source_version=source["version"],
                    expected_previous_key=f"source:{source['source_id']}")

    def slot_outlook(self, values, *, editing=None, **params):
        """次回の見通しの詳細を薬名と服用時点ごとに返す。確認は何も書かない。"""
        body = dict(values=values, next_regular_outlook=True, entry_summary=True, **params)
        if editing:
            body.update(id=editing["prescription_id"], expected_version=editing["version"])
        before = self.db.total_changes
        shown = self.w.write("prescription.preview", body)["next_regular_outlook"]
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(shown["status"], "ready", shown)
        rows = {(row["drug_name"], row["timing"]): row for row in shown["details"]}
        self.assertEqual(sorted(rows), [(A, "evening"), (A, "morning"), (B, "morning")])
        return rows

    def slot_rows(self, day, rx):
        item, _ = self.candidates(day, rx)
        return {(row["line"]["drug_name"], row["line"]["timings"][0]):
                (row["status"], sorted({r for check in row["checks"] for r in check["reasons"]}))
                for row in item["rows"]}

    def assert_only_evening(self, rows, on=MOVED):
        self.assert_transfer(rows[A, "evening"], on)
        self.assert_no_transfer(rows[A, "morning"])
        self.assert_no_transfer(rows[B, "morning"])

    def assert_only_evening_reviewed(self, rows):
        self.assertEqual(rows[A, "evening"][0], "review", rows)
        self.assertIn("care_transfer", rows[A, "evening"][1], rows)
        self.assertEqual((rows[A, "morning"], rows[B, "morning"]), (("eligible", []), ("eligible", [])))

    def test_only_the_stated_row_of_one_product_is_marked_before_copying(self):
        source = self.split_source()
        self.assert_only_evening(self.slot_outlook({"note": "合成の確認"}, editing=source))
        self.assert_only_evening_reviewed(self.slot_rows(MOVED, source))

    def test_a_reordered_previous_do_and_its_correction_keep_the_mark_on_the_evening_row(self):
        source = self.split_source()
        body = self.do_of(source, self.reordered(BEFORE))
        self.assert_only_evening(self.slot_outlook(body.pop("values"), **body))
        request = self.w.request(**self.do_of(source, self.reordered(BEFORE)))
        copied = self.confirmed(self.w.write("prescription.create", request)["record"])
        self.assertNotIn("medication_changes", copied)
        self.assert_only_evening(self.slot_outlook({"note": "合成の確認"}, editing=copied))
        self.assertEqual(list(self.slot_rows(BEFORE, copied).values()), [("eligible", [])] * 3)
        self.assert_only_evening_reviewed(self.slot_rows(MOVED, copied))

        # 複製元の発効日を訂正すると、写し先も新しい日から夕の行だけになる。
        self.record(source, transfer(2, LATER), medication_withdrawals=[{"number": 1, "reason": "correction"}])
        self.assertEqual(list(self.slot_rows(MOVED, copied).values()), [("eligible", [])] * 3)
        self.assert_only_evening_reviewed(self.slot_rows(LATER, copied))
        self.assert_only_evening(self.slot_outlook({"note": "合成の確認"}, editing=copied), LATER)

    def test_a_broken_row_link_does_not_fix_a_date_from_the_product_alone(self):
        source = self.split_source()
        # 対照: 対応がつく前回Do は夕の行に発効日が出る。
        body = self.do_of(source, self.reordered(BEFORE))
        self.assert_only_evening(self.slot_outlook(body.pop("values"), **body))
        # 夕の量を変えると、複製元のどの行か言い切れない。同じ製品というだけでは日付を付けない。
        changed = self.reordered(BEFORE, evening_amount="3")
        body = self.do_of(source, changed)
        for row in self.slot_outlook(body.pop("values"), **body).values():
            self.assert_no_transfer(row)
        copied = self.confirmed(self.w.write("prescription.create", self.w.request(
            **self.do_of(source, changed)))["record"])
        for row in self.slot_outlook({"note": "合成の確認"}, editing=copied).values():
            self.assert_no_transfer(row)
        for key, (_, reasons) in self.slot_rows(MOVED, copied).items():
            self.assertNotIn("care_transfer", reasons, key)
