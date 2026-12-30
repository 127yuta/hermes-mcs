"""#1810 #1762 中断をはさんで供給見込みの調整を追加・取消し、採用した根拠を照合する。

調整は次回処方(next)と薬切れ(runout)の2種類だけで、服用開始日を直す調整はない。
残り日数の記録、調整、取消、照合は公開APIを通す。完全合成の一時DBのみ。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
import pharmacy_evidence_resume as resume
from test_pharmacy_medication_changes import _drug, _world

ISSUED, VISIT = "2026-01-05", "2026-01-19"
AXES = ("packaging", "dates", "current_quantity", "old_packet_impact")
# 供給の根拠が影響するのは日付と今回量だけ。
SUPPLY_AXES = ["dates", "current_quantity"]


class RecheckSupplyAdjustment(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        store = resume.Store(clock=lambda: 1000)
        self.enterContext(patch.object(resume, "STORE", store))
        self.enterContext(patch.object(store, "_arm"))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        # AとBは同じ剤、CとDは別の剤。
        self.rx = self.w.create(ISSUED, self.drugs())
        self.base = dict(patient_id=self.w.pid, id=self.rx["prescription_id"], expected_version=self.rx["version"])
        self.session = dict(staff_id=self.w.actor, resident=True, auth_method="session", session_tag="synthetic")

    def drugs(self):
        return [_drug(key, rp, started_on=ISSUED) for key, rp in (("A", 1), ("B", 1), ("C", 2), ("D", 3))]

    def recheck(self, action, **params):
        """照合はどの操作でも台帳へ書かない。"""
        before = self.db.total_changes
        reply = homecare_api.write(self.db, "pharmacy/prescription.recheck", {**self.base, "action": action, **params},
                                   registry=kit.REGISTRY, allowed=None, actor_context=self.session)
        self.assertEqual(self.db.total_changes, before)
        return reply

    def capture(self, targets):
        prepared = self.recheck("prepare")
        self.assertEqual((prepared["status"], prepared["positions"]), ("prepared", [1, 2, 3, 4]))
        reply = self.recheck("capture", expected_revision=prepared["revision"],
                             targets=[{"position": n, "sources": sources} for n, sources in targets.items()])
        self.assertEqual(reply["status"], "captured")
        return reply["recheck_id"]

    def adopt(self):
        """Aは供給を採用し、Cは処方だけを採用する。BとDは選ばない。別にAの処方だけの採用も持つ。"""
        return (self.capture({1: ["supply"], 3: ["prescriptions"]}),
                self.capture({1: ["prescriptions", "counts"]}))

    def unchanged(self, keys):
        for key, expected in zip(keys, ({1, 2, 3}, {1, 2}), strict=True):
            result = self.recheck("compare", recheck_id=key)
            self.assertEqual((result["status"], set(result["targets"])), ("unchanged", expected))

    def supply_changed(self, keys):
        supplied, not_adopted = (self.recheck("compare", recheck_id=key) for key in keys)
        self.assertEqual((supplied["status"], supplied["revision_changed"], set(supplied["targets"])),
                         ("changed", True, {1, 2, 3}))
        a, b, c = (supplied["targets"][n] for n in (1, 2, 3))
        for target in (a, b):
            self.assertEqual(target["invalidated_axes"], SUPPLY_AXES)
        for axis in AXES:
            touched = axis in SUPPLY_AXES
            self.assertEqual(a["axes"][axis]["reasons"], ["supply_changed"] if touched else [])
            self.assertEqual((b["axes"][axis]["reasons"], b["axes"][axis]["propagated_from"]),
                             (["propagated_shared_rp"], [1]) if touched else ([], []))
        self.assertEqual((c["status"], c["invalidated_axes"]), ("unchanged", []))
        # 供給を採用しなかった比較は、処方版が同じなら変わらない。
        self.assertEqual((not_adopted["status"], not_adopted["revision_changed"]), ("unchanged", True))

    def forecast(self):
        source, = homecare_api.read(self.db, "pharmacy/expected-next", {"patient_id": self.w.pid},
                                    registry=kit.REGISTRY, allowed=None)["correctable"]
        return source

    def dates(self):
        """種類ごとの (計算日, 有効な調整日)。"""
        return {kind: (value["calculated"], value["correction"] and value["correction"]["adjusted_on"])
                for kind, value in self.forecast()["dates"].items()}

    def rejected(self, op, body, code):
        before = self.db.total_changes
        with self.assertRaisesRegex(Conflict, code):
            self.w.write(op, body)
        self.assertEqual(self.db.total_changes, before)

    def adjustment(self, kind, date, **extra):
        return dict({"patient": self.w.pid, "kind": kind, "date": date, "reason": "合成の確認",
                     "basis_prescription": self.rx["prescription_id"], "expected_basis_version": self.rx["version"]},
                    **extra)

    def add_and_cancel(self, kind, date, **extra):
        plain = self.dates()
        calculated = plain[kind][0]
        before = self.adopt()
        stale = self.recheck("prepare")["revision"]
        self.unchanged(before)
        self.rejected("supply.adjust",
                      self.adjustment(kind, date, **{**extra, "expected_basis_version": self.rx["version"] + 1}),
                      "version_conflict")
        self.unchanged(before)

        record = self.w.write("supply.adjust", self.adjustment(kind, date, **extra))["record"]
        self.assertEqual(self.dates(), {**plain, kind: (calculated, date)})
        self.supply_changed(before)
        # 調整前に表示した根拠は、後から採用できない。
        self.assertEqual(self.recheck("capture", expected_revision=stale,
                                      targets=[{"position": 1, "sources": ["supply"]}]),
                         resume.snapshot.compare(None, None))
        adjusted = self.adopt()
        self.unchanged(adjusted)
        self.rejected("supply.adjust", self.adjustment(kind, date, **extra), "supply_adjustment_exists")
        self.rejected("supply.clear", {"id": record["adjustment_id"], "expected_version": record["version"] + 1},
                      "version_conflict")
        self.unchanged(adjusted)

        cancel = {"id": record["adjustment_id"], "expected_version": record["version"]}
        self.assertIsNotNone(self.w.write("supply.clear", cancel)["record"]["cancelled_at"])
        self.assertEqual(self.dates(), plain)
        self.supply_changed(adjusted)
        # 見込み日は元に戻るが、追加と取消の記録が残るので調整前の採用とも同じにしない。
        self.supply_changed(before)
        # 照合番号は職員ごとに4件まで。この2件で最初の採用は破棄されるので、以後は最新の番号を使う。
        latest = self.adopt()
        self.unchanged(latest)
        self.rejected("supply.clear", cancel, "already_cancelled")

        # ここまで処方版は変わらない。注記の訂正で版を進めると、古い版の画面からは調整も採用もできない。
        version, = self.db.execute("SELECT version FROM pharmacy_prescriptions WHERE prescription_id=?",
                                   (self.rx["prescription_id"],)).fetchone()
        self.assertEqual(version, self.rx["version"])
        updated = self.w.update(self.rx, lines=self.drugs(), prep_groups=[], mixes=[], note="合成の注記")
        self.assertEqual(updated["version"], self.rx["version"] + 1)
        self.rejected("supply.adjust", self.adjustment(kind, date, **extra), "version_conflict")
        for action, params in (("prepare", {}),
                               ("capture", {"expected_revision": stale,
                                            "targets": [{"position": 1, "sources": ["supply"]}]})):
            self.assertEqual(self.recheck(action, **params), resume.snapshot.compare(None, None))
        self.assertEqual(self.recheck("compare", recheck_id=latest[0], expected_version=updated["version"]),
                         resume.snapshot.compare(None, None))
        # 同じ番号は、採用時の版を指定すれば比較できる。残り日数の記録は版が進むと古い版の実測になり、
        # 供給を採用した比較だけが再確認になる。記録のない調整は、注記だけの訂正では失効しない。
        supplied, not_adopted = (self.recheck("compare", recheck_id=key) for key in latest)
        self.assertEqual({n: t["invalidated_axes"] for n, t in supplied["targets"].items()},
                         {1: SUPPLY_AXES, 2: SUPPLY_AXES, 3: []} if "observation" in extra else {1: [], 2: [], 3: []})
        self.assertEqual((not_adopted["status"], not_adopted["revision_changed"]), ("unchanged", True))

    def test_remaining_days_runout_adjustment_and_cancel(self):
        visit = homecare_visits.create(self.db, kit.REGISTRY, {
            "patient_id": self.w.pid, "staff_id": self.w.actor, "kind": "pharmacy.home_visit",
            "visit_date": VISIT, "status": "done"}, actor=self.w.actor)
        before = self.adopt()
        saved = self.w.write("supply-observation.save", {
            "expected_version": 0, "expected_basis_version": self.rx["version"], "confirm": True,
            "values": {"patient_id": self.w.pid, "visit_id": visit["visit_id"],
                       "basis_prescription_id": self.rx["prescription_id"], "remaining_days": 21,
                       "includes_visit_day": True, "covers": "all"}})["record"]
        # 残り日数の記録だけでも供給の根拠は変わるが、見込み日への調整はまだない。
        self.supply_changed(before)
        observed = self.forecast()["observed"]
        self.assertEqual((observed["remaining_days"], observed["dates"]),
                         (21, {"next": "2026-02-09", "runout": "2026-02-09"}))
        self.assertEqual(self.dates(), {"next": ("2026-02-02", None), "runout": ("2026-02-02", None)})
        self.add_and_cancel("runout", "2026-02-09", observation=saved["observation_id"],
                            expected_observation_version=saved["version"])

    def test_pharmacist_next_date_adjustment_and_cancel(self):
        self.add_and_cancel("next", "2026-02-05")
