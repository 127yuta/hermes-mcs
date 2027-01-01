"""#1871 #1753 通常版に転院の記録だけを後から足しても、「今回だけ」の包装を戻す元として使えるかを確かめる。

公開の処方APIだけを使う完全合成の一時DB。通常版の実際の薬・量・組・指示が違えば、これまでどおり元にしない。"""
from unittest import TestCase

import test_pharmacy_onetime_store as onetime
from test_pharmacy_medication_changes import _item
from test_pharmacy_onetime_store import EVENING_APART, FIRST, SECOND, _group, _lines

MARKS = {"group_nos": [2, 3]}


def transfer(position=1, starts_on="2026-12-15"):
    return {"relation": "care_transfer", "position": position, "starts_on": starts_on, "timings": [],
            "confirmation": "confirmed", "evidence": "pharmacist"}


class TransferNormalPackaging(TestCase):
    # 既存の場面と公開APIの操作だけを借りる。継承すると既存の試験まで重ねて実行される。
    setUp, copy, register, marked, carry, update = (getattr(onetime.OnetimeStore, name) for name in (
        "setUp", "copy", "register", "marked", "carry", "update"))

    def plain_copy(self):
        """印を付けずに前回Doを登録する。"""
        return self.register(self.first, SECOND, groups=EVENING_APART)

    def correct_normal(self, **fields):
        """通常版の訂正。指定しない薬と組は変えない。"""
        fields = {"lines": self.first["lines"], "prep_groups": self.first["prep_groups"], "mixes": [], **fields}
        self.first = self.update(self.first, **fields)
        return self.first

    def assert_restores(self, rx):
        self.assertEqual(rx["onetime"]["normal"]["positions"], [1, 2])
        self.assertEqual(self.carry(rx), {
            "action": "restore", "one_pack": [True, True],
            "prep_groups": [EVENING_APART[0], _group(2, "one_pack", ["evening"], 1, 2)]})

    def assert_not_restored(self, rx, **options):
        self.assertIsNone(rx["onetime"]["normal"])
        self.assertEqual(self.carry(rx, **options), {"action": "unset"})

    def test_transfer_only_correction_keeps_the_normal_for_a_later_mark(self):
        copied = self.plain_copy()
        normal = self.correct_normal(medication_changes=[transfer()])
        self.assertEqual((normal["version"], [c["relation"] for c in normal["medication_changes"]]),
                         (2, ["care_transfer"]))
        marked = self.update(copied, onetime=MARKS)
        self.assert_restores(marked)
        self.assertEqual(marked["onetime"]["normal"]["version"], 1)  # 写した版を元のまま指す。

    def test_withdrawn_transfer_keeps_the_normal(self):
        copied = self.plain_copy()
        self.correct_normal(medication_changes=[transfer()])
        self.correct_normal(medication_changes=[], medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])
        self.assert_restores(self.update(copied, onetime=MARKS))

    def test_transfer_after_the_mark_keeps_the_normal(self):
        marked = self.marked()
        self.correct_normal(medication_changes=[transfer()])
        remade = self.update(marked, onetime=MARKS)
        self.assert_restores(remade)
        self.assert_restores(self.update(remade, onetime={"echo": remade["onetime"]}, note="合成の訂正"))

    def test_actual_changes_of_the_normal_still_drop_it(self):
        pending = _item("unknown", position=2, start=FIRST, role="unknown", previous={"position": 1},
                        confirmation="pending", pending_reason="relation")
        cases = {"dose": dict(lines=_lines(FIRST, amount="2")),
                 "product": dict(lines=_lines(FIRST, names="AC")),
                 "added_drug": dict(lines=_lines(FIRST, names="ABC")),
                 "groups": dict(prep_groups=EVENING_APART),
                 "other_change": dict(medication_changes=[transfer(), pending])}
        for name, changed in cases.items():
            with self.subTest(name):
                self.setUp()  # 写し元と写しの施設をそろえるため、場面ごとに一時DBを作り直す。
                copied = self.plain_copy()
                self.correct_normal(**{"medication_changes": [transfer()], **changed})
                self.assert_not_restored(self.update(copied, onetime=MARKS))
