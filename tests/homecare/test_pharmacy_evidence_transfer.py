"""#1871 転院の追記や撤回と、転院先の手入力継続を挟んでも、処方作業の再開は指示の影響を薬ごとに返す。

公開の処方APIだけを使う完全合成の一時DB。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_evidence_snapshot as snapshot
from test_pharmacy_medication_changes import _drug, _item, _ref, _world

ISSUED, NEXT, MOVED = "2026-01-05", "2026-01-20", "2026-02-01"
OLD, NEW, THIRD = "合成旧医院", "合成新医院", "合成別医院"


def _transfer(position=1):
    return {"relation": "care_transfer", "position": position, "starts_on": MOVED, "timings": [],
            "confirmation": "confirmed", "evidence": "pharmacist"}


class EvidenceTransfer(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "transfer.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.ctx = SimpleNamespace(allowed=None, registry=kit.REGISTRY, care_events=None,
                                   actor_context=dict(auth_method="session", staff_id=self.w.actor))

    def read(self, rx):
        found = snapshot.read(self.db, self.w.pid, rx["prescription_id"], ctx=self.ctx)
        self.assertIsNotNone(found)
        return found

    def statuses(self, adopted, rx):
        result = snapshot.compare(adopted, self.read(rx))
        self.assertTrue(result["comparable"], result["boundary_reasons"])
        return {k: v["status"] for k, v in result["targets"].items()}, result

    def reasons(self, result, position):
        return {reason for cell in result["targets"][position]["axes"].values() for reason in cell["reasons"]}

    def source(self):
        return self.w.create(ISSUED, [_drug("A", 1), _drug("B", 2)], institution=OLD)

    def stop(self, rx, position, *, day=NEXT, drug="C", extra=()):
        return self.w.create(NEXT, [_drug(drug)], institution=THIRD, changes=[
            *extra, _item("stop", start=day, previous=_ref(rx, position))])

    def amend(self, rx, *items, **fields):
        return self.w.update(rx, lines=rx["lines"], prep_groups=[], mixes=[], medication_changes=list(items), **fields)

    def continued(self, source, *, confirmation="confirmed", start=MOVED, drugs=("A", "D")):
        rows = [_drug(name, n) for n, name in enumerate(drugs, 1)]
        return self.w.create(MOVED, rows, institution=NEW, changes=[_item(
            role="continue", position=1, start=start, confirmation=confirmation, previous=_ref(source, 1),
            **({} if confirmation == "confirmed" else {"pending_reason": "relation"}))])

    def test_transfer_on_one_drug_keeps_the_stop_of_the_other(self):
        rx = self.source()
        self.stop(rx, 2)
        adopted = self.read(rx)
        moved = self.amend(rx, _transfer(1))
        statuses, result = self.statuses(adopted, moved)
        self.assertEqual(statuses, {1: "changed", 2: "unchanged"})
        self.assertEqual(self.reasons(result, 1), {"change_added"})

    def test_other_edits_of_the_source_still_close_the_comparison(self):
        rx = self.source()
        self.stop(rx, 2)
        lines = rx["lines"]
        self.w.update(rx, lines=[lines[0], dict(lines[1], days=14)], prep_groups=[], mixes=[],
                      medication_changes=[_transfer(1)])
        self.assertIsNone(snapshot.read(self.db, self.w.pid, rx["prescription_id"], ctx=self.ctx))

    def test_stop_of_the_continued_source_reaches_only_that_drug(self):
        for label, transferred in (("転院の記録なし", False), ("転院の記録あり", True)):
            with self.subTest(label):
                self.doCleanups()
                self.setUp()
                old = self.source()
                if transferred:
                    old = self.amend(old, _transfer(1))
                rx = self.continued(old)
                adopted = self.read(rx)
                self.assertEqual(self.statuses(adopted, rx)[0], {1: "unchanged", 2: "unchanged"})
                self.stop(old, 1, day="2026-02-10")
                statuses, result = self.statuses(adopted, rx)
                self.assertEqual(statuses, {1: "changed", 2: "unchanged"})
                self.assertEqual(self.reasons(result, 1), {"new_discontinuation"})

    def test_stop_follows_two_confirmed_continuations(self):
        old = self.source()
        middle = self.continued(old)
        last = self.w.create("2026-03-01", [_drug("A")], institution=NEW, changes=[_item(
            role="continue", position=1, start="2026-03-01", previous=_ref(middle, 1))])
        adopted = self.read(last)
        self.stop(old, 1, day="2026-03-10")
        self.assertEqual(self.statuses(adopted, last)[0], {1: "changed"})

    def test_stop_without_a_verified_continuation_does_not_reach(self):
        for label, params, position, day in (
                ("未確定の継続", {"confirmation": "pending"}, 1, "2026-02-10"),
                ("継続していない薬の中止", {}, 2, "2026-02-10"),
                ("継続より前の中止", {}, 1, "2026-01-10")):
            with self.subTest(label):
                self.doCleanups()
                self.setUp()
                old = self.source()
                rx = self.continued(old, **params)
                adopted = self.read(rx)
                self.stop(old, position, day=day)
                self.assertEqual(self.statuses(adopted, rx)[0], {1: "unchanged", 2: "unchanged"})

    def test_withdrawing_an_unrelated_transfer_keeps_the_stop(self):
        rx = self.source()
        other = self.stop(rx, 1, extra=[_transfer(1)])
        adopted = self.read(rx)
        self.amend(other, other["medication_changes"][1],
                   medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])
        statuses, _ = self.statuses(adopted, rx)
        self.assertEqual(statuses, {1: "unchanged", 2: "unchanged"})
