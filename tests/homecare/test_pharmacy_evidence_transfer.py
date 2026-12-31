"""#1871 転院の追記や撤回と、転院先の手入力継続を挟んでも、処方作業の再開は指示の影響を薬ごとに返す。

公開の処方APIだけを使う完全合成の一時DB。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_evidence_snapshot as snapshot
import test_pharmacy_pack_transfer_scope as pack_case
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

    def test_stop_before_the_continuation_reaches_a_previous_do_as_unconfirmed(self):
        """前回Doで写した行は、引継ぎの照合で再確認にする。定期の判定は中止と断定せず継続の確認を求める。"""
        for stopped, expected, regular in ((1, "changed", ("review", ["continuation_unknown"])),
                                           (2, "unchanged", ("eligible", []))):
            with self.subTest(stopped=stopped):
                self.doCleanups()
                self.setUp()
                old = self.w.create(ISSUED, [_drug("A", 1, started_on=ISSUED), _drug("B", 2, started_on=ISSUED)],
                                    institution=OLD)
                middle = self.w.create(MOVED, [_drug("A", started_on=MOVED)], institution=NEW, changes=[_item(
                    role="continue", position=1, start=MOVED, previous=_ref(old, 1))])
                middle = self.w.write("prescription.confirm-periods", {
                    "id": middle["prescription_id"], "expected_version": middle["version"]})["record"]
                item, = [i for i in self.w.regular("2026-02-20") if i["prescription_id"] == middle["prescription_id"]]
                copied = self.w.write("prescription.create", self.w.request(
                    self.w.values("2026-02-20", [_drug("A", started_on="2026-02-20")], institution=NEW,
                                  copied_from=middle["prescription_id"]),
                    expected_source_version=middle["version"], expected_previous_key=item["source_key"]))["record"]
                adopted = self.read(copied)
                self.stop(old, stopped, day="2026-03-01")
                self.assertEqual(self.statuses(adopted, copied)[0], {1: expected})
                row, = [r for i in self.w.regular("2026-03-05") if i["prescription_id"] == copied["prescription_id"]
                        for r in i["rows"]]
                self.assertEqual((row["status"], sorted({x for c in row["checks"] for x in c["reasons"]})),
                                 regular)


class EvidenceTransferTiming(TestCase):
    """朝夕の薬を継続した後の中止は、引き継いだ時点と継続経路の日付で当てる。"""

    setUp = EvidenceTransfer.setUp
    read, statuses = EvidenceTransfer.read, EvidenceTransfer.statuses

    def reset(self):
        self.doCleanups()
        self.setUp()

    def create(self, day, slots, *changes, names=("A",)):
        rows = [_drug(name, n, slots=slots, amount="2", started_on=day) for n, name in enumerate(names, 1)]
        return self.w.create(day, rows, institution=NEW if changes else OLD, changes=list(changes) or None)

    def carry(self, source, start, *slots, position=1):
        timings = {"timings": list(slots)} if slots else {}
        return _item(role="continue", position=position, start=start, previous=_ref(source, 1), **timings)

    def stopped(self, source, day, *slots):
        timings = {"timings": list(slots), "first_timing": slots[0]} if slots else {}
        self.w.create(day, [_drug("C")], institution=THIRD,
                      changes=[_item("stop", start=day, previous=_ref(source, 1), **timings)])

    def check(self, rx, source, day, slots, expected):
        adopted = self.read(rx)
        self.stopped(source, day, *slots)
        self.assertEqual(self.statuses(adopted, rx)[0], expected)

    BOTH = ("morning", "evening")

    def test_each_timing_keeps_its_own_start(self):
        for order in ((0, 1), (1, 0)):
            for slots, expected in ((("evening",), "changed"), ((), "changed"), (("morning",), "unchanged")):
                with self.subTest(order=order, slots=slots):
                    self.reset()
                    old = self.create(ISSUED, self.BOTH)
                    items = [self.carry(old, "2026-02-10", "morning"), self.carry(old, "2026-02-01", "evening")]
                    rx = self.create(MOVED, self.BOTH, *[items[n] for n in order])
                    self.check(rx, old, "2026-02-05", slots, {1: expected})

    def test_earlier_route_of_two_reaches_the_same_source(self):
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                self.reset()
                old = self.create(ISSUED, self.BOTH)
                early = self.create("2026-02-15", self.BOTH, self.carry(old, "2026-02-15"))
                late = self.create("2026-02-20", self.BOTH, self.carry(old, "2026-02-20"))
                items = [self.carry(early, "2026-02-01", "morning"), self.carry(late, "2026-02-01", "evening")]
                if order == (1, 0):
                    items = [self.carry(late, "2026-02-01", "morning"), self.carry(early, "2026-02-01", "evening")]
                rx = self.create("2026-02-25", self.BOTH, *items)
                early_slot = "morning" if order == (0, 1) else "evening"
                self.check(rx, old, "2026-02-17", (early_slot,), {1: "changed"})

    def test_stop_of_a_timing_that_was_not_continued_does_not_reach(self):
        for label, current, carried in (("朝だけの今回の薬", ("morning",), ()),
                                        ("朝だけを継続と確認", self.BOTH, ("morning",))):
            with self.subTest(label):
                self.reset()
                old = self.create(ISSUED, self.BOTH)
                rx = self.create(MOVED, current, self.carry(old, MOVED, *carried))
                self.check(rx, old, "2026-02-10", ("evening",), {1: "unchanged"})

    def test_moved_timing_is_rechecked_for_either_name(self):
        for slot in ("morning", "evening"):
            with self.subTest(slot=slot):
                self.reset()
                old = self.create(ISSUED, ("evening",))
                rx = self.create(MOVED, ("morning",), self.carry(old, MOVED))
                adopted = self.read(rx)
                if slot == "evening":
                    self.stopped(old, "2026-02-10", "evening")
                else:
                    self.stopped(old, "2026-02-10")
                self.assertEqual(self.statuses(adopted, rx)[0], {1: "changed"})

    def test_stop_stays_on_the_continued_product(self):
        old = self.create(ISSUED, self.BOTH, names=("A", "B"))
        rx = self.create(MOVED, self.BOTH, self.carry(old, MOVED, "evening"), names=("A", "B"))
        self.check(rx, old, "2026-02-10", ("evening",), {1: "changed", 2: "unchanged"})


class EvidenceTransferPack(TestCase):
    """薬Aと薬Bを一包にした旧包と、薬Bの中止を、転院の追記や撤回を挟んで再開の根拠に読む。"""

    def pack(self):
        case = pack_case.PackTransferScope()
        case.setUp()
        self.addCleanup(case.doCleanups)
        ctx = SimpleNamespace(allowed={11}, registry=kit.REGISTRY, care_events=None,
                              actor_context=dict(auth_method="session", staff_id=case.actor))
        return case, lambda: snapshot.read(case.db, case.patient, case.key, ctx=ctx)

    def packets(self, read):
        """再開の根拠が旧包の見直しに使う判定を、薬の名前と理由で返す。"""
        real, rows = snapshot.pack.review_scope, []

        def keep(*args, **kwargs):
            found = real(*args, **kwargs)
            rows.extend(found)
            return found

        with patch.object(snapshot.pack, "review_scope", keep):
            self.assertIsNotNone(read())
        self.assertTrue(rows)
        return [([d["drug_name"] for d in row["changed"]], "target_unknown" in row["reasons"]) for row in rows]

    def assert_stops_b(self, read):
        for found in self.packets(read):
            self.assertEqual(found, ([pack_case.B], False))

    def transfer(self, case):
        case.revise(1, medication_changes=[pack_case.TRANSFER])

    def test_pack_made_after_the_transfer(self):
        case, read = self.pack()
        case.stop_b(1)
        self.transfer(case)
        case.pack(2)
        self.assert_stops_b(read)

    def test_pack_made_before_the_transfer(self):
        for stop_version in (1, 2):
            with self.subTest(stop_version=stop_version):
                case, read = self.pack()
                case.pack(1)
                if stop_version == 1:
                    case.stop_b(1)
                    self.transfer(case)
                else:
                    self.transfer(case)
                    case.stop_b(2)
                self.assert_stops_b(read)

    def test_withdrawn_transfer(self):
        case, read = self.pack()
        case.stop_b(1)
        self.transfer(case)
        case.revise(2, medication_changes=[], medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])
        case.pack(3)
        self.assert_stops_b(read)

    def test_ordinary_correction_is_not_treated_as_the_same(self):
        case, read = self.pack()
        case.pack(1)
        case.revise(1, note="合成の訂正")
        case.stop_b(2)
        for found in self.packets(read):
            self.assertEqual(found, ([], True))

    def test_correction_or_cancellation_of_a_referenced_version_closes_the_read(self):
        case, read = self.pack()
        case.stop_b(1)
        case.revise(1, medication_changes=[pack_case.TRANSFER], note="合成の訂正")
        case.pack(2)
        self.assertIsNone(read())
        case, read = self.pack()
        case.stop_b(1)
        self.transfer(case)
        case.pack(2)
        current = pack_case.rx.prescription(case.db, case.key)
        case.write("prescription.void", id=case.key, expected_version=current["version"], note="合成の取消",
                   kind="other")
        self.assertIsNone(read())
