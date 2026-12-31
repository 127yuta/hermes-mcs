"""#1810 #1871 時点を移した継続を前回Doで戻した行と、欠番のある旧版に記録した観察の照合先。

完全合成の一時DBだけを使う。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
from homecare_store import transaction
import pharmacy_evidence_snapshot as snapshot
import pharmacy_prescriptions as prescriptions
import test_pharmacy_evidence_transfer as base
from test_pharmacy_medication_changes import _drug, _world

COPIED = "2026-02-20"


class CopiedShiftedContinuation(TestCase):
    """O(朝)を継続した日の夕へ移したPから、前回Doで朝に戻したC。"""

    setUp = base.EvidenceTransfer.setUp
    read, statuses, reasons = base.EvidenceTransfer.read, base.EvidenceTransfer.statuses, base.EvidenceTransfer.reasons
    reset, create = base.EvidenceTransferTiming.reset, base.EvidenceTransferTiming.create
    carry, stopped = base.EvidenceTransferTiming.carry, base.EvidenceTransferTiming.stopped

    def chain(self, names=("A",)):
        old = self.create(base.ISSUED, ("morning",), names=names)
        moved = self.create(base.MOVED, ("evening",), dict(self.carry(old, base.MOVED), first_timing="evening"),
                            names=names)
        rows = [_drug(name, n, slots=("morning",), amount="2", started_on=COPIED) for n, name in enumerate(names, 1)]
        copied = self.w.write("prescription.create", self.w.request(
            self.w.values(COPIED, rows, institution=base.NEW, copied_from=moved["prescription_id"]),
            expected_source_version=moved["version"],
            expected_previous_key=f"source:{moved['source_id']}"))["record"]
        return old, moved, copied

    def test_morning_stop_from_the_continuation_day_rechecks_the_copy_returned_to_morning(self):
        old, moved, copied = self.chain()
        adopted, before = self.read(copied), self.read(moved)
        self.assertEqual(self.statuses(adopted, copied)[0], {1: "unchanged"})
        self.stopped(old, base.MOVED, "morning")
        # 写し元のPには届く。同じ薬を朝に戻したCも再確認にする。
        self.assertEqual(self.statuses(before, moved)[0], {1: "changed"})
        statuses, result = self.statuses(adopted, copied)
        self.assertEqual(statuses, {1: "changed"}, self.reasons(result, 1))

    def test_stop_before_the_move_or_of_an_uncontinued_drug_does_not_reach_the_copy(self):
        with self.subTest("時点を移す前の日の朝の中止"):
            old, _, copied = self.chain()
            adopted = self.read(copied)
            self.stopped(old, "2026-01-10", "morning")
            self.assertEqual(self.statuses(adopted, copied)[0], {1: "unchanged"})
        with self.subTest("薬Bの中止は薬Aへ広げない"):
            self.reset()
            old, _, copied = self.chain(names=("A", "B"))
            adopted = self.read(copied)
            self.w.create(base.MOVED, [_drug("C")], institution=base.THIRD, changes=[base._item(
                "stop", start=base.MOVED, previous=base._ref(old, 2), timings=["morning"], first_timing="morning")])
            self.assertEqual(self.statuses(adopted, copied)[0][1], "unchanged")


class SparseEditionObservation(TestCase):
    """v1の保存位置[1,3,4]は、転院を追記したv2で[1,2,3]になる。v1の位置3は2行目の薬B。"""

    def editions(self, *, recorded):
        """recorded=Falseは、監査に旧版の保存位置が残らない旧記録。"""
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "sparse.db")
        self.addCleanup(db.close)
        w = self.enterContext(_world(db))
        saved = w.create(base.ISSUED, [_drug(name, n) for n, name in enumerate("ABC", 1)], institution=base.OLD)
        key = saved["prescription_id"]
        with transaction(db):
            for position in (3, 2):
                db.execute("UPDATE pharmacy_prescription_lines SET position=position+1 "
                           "WHERE prescription_id=? AND position=?", (key, position))
        audit = prescriptions.audit

        def keep(connection, who, kind, ref, before, after):
            if not recorded:
                before = {k: v for k, v in before.items() if k != "instruction_positions"}
            audit(connection, who, kind, ref, before, after)

        with patch.object(prescriptions, "audit", keep):
            w.update(saved, lines=saved["lines"], prep_groups=[], mixes=[], medication_changes=[base._transfer(1)])
        rx = prescriptions.prescription(db, key, for_review=True, positions=True, include_instruction_state=True,
                                        include_empty_instructions=True)
        self.assertEqual((rx["version"], [line["position"] for line in rx["lines"]]), (2, [1, 2, 3]))
        return db, w.pid, rx

    def relabel(self, db, patient, rx):
        """v1の薬B(保存位置3)を指す観察と一包を、実際の照合に通す。"""
        key = rx["prescription_id"]
        ref = dict(prescription_id=key, prescription_version=1, position=3)
        rows = [dict(patient_id=patient, targets=[ref], packet=dict(members=[ref]))]
        courses = snapshot.review._active(db, patient, {key})
        _, (seen,), mapped = snapshot._same_instructions(db, rx, courses, rows)
        compared, = mapped([ref], compare=True)
        self.assertEqual(compared["prescription_version"], 1)
        self.assertIn(compared["position"], (2, None))
        self.assertEqual((ref["prescription_version"], ref["position"]), (1, 3))
        return seen["targets"] + seen["packet"]["members"]

    def test_verified_old_position_moves_to_the_second_line(self):
        db, patient, rx = self.editions(recorded=True)
        for found in self.relabel(db, patient, rx):
            self.assertEqual((found["prescription_version"], found["position"]), (2, 2))

    def test_unverified_old_position_is_never_applied_to_another_drug(self):
        db, patient, rx = self.editions(recorded=False)
        for found in self.relabel(db, patient, rx):
            # 旧版のまま残すか、同じ薬Bの2行目にする。現行の3行目は別の薬C。
            self.assertIn((found["prescription_version"], found["position"]), ((1, 3), (2, 2)))
