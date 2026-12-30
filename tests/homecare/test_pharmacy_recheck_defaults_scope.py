"""#1810 #1789 中断をはさんで患者の調剤方法の既定を変え、採用した根拠を照合する。

AとBは同じ剤で一包化の同じ組、Dは別の剤で組にも入らない。Zはこの処方にない薬。
利用者はAとDの患者既定(`changes`)を採用し、Bは選ばない。Bには共有関係だけで伝わる。
根拠: pharmacy-evidence-snapshot.md「処方の版や全体の更新だけで全行を失効させない」。
完全合成の一時DBのみ。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
import pharmacy_evidence_resume as resume
from test_pharmacy_medication_changes import _drug, _world
from test_pharmacy_onetime_store import _group

ISSUED, AFTER_ISSUED = "2026-01-05", "2026-01-06"
UNCHANGED, PACKAGING = [], ["packaging"]
MORNING = [{"label": "朝", "timings": ["morning"]}]


class RecheckDefaultsScope(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        store = resume.Store(clock=lambda: 1000)
        self.enterContext(patch.object(resume, "STORE", store))
        self.enterContext(patch.object(store, "_arm"))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        drugs = [_drug(key, rp, started_on=ISSUED) for key, rp in (("A", 1), ("B", 1), ("D", 2))]
        self.rx = self.w.create(ISSUED, drugs, prep_groups=[_group(1, "one_pack", ["morning"], 1, 2)])
        self.base = dict(patient_id=self.w.pid, id=self.rx["prescription_id"], expected_version=self.rx["version"])
        self.session = dict(staff_id=self.w.actor, resident=True, auth_method="session", session_tag="synthetic")
        self.revision = 0

    def recheck(self, action, **params):
        """照合はどの操作でも台帳へ書かない。"""
        before = self.db.total_changes
        reply = homecare_api.write(self.db, "pharmacy/prescription.recheck", {**self.base, "action": action, **params},
                                   registry=kit.REGISTRY, allowed=None, actor_context=self.session)
        self.assertEqual(self.db.total_changes, before)
        return reply

    def exclude(self, key):
        line = _drug(key)
        return dict(kind="exclude", reason="preference", note="",
                    **{name: line[name] for name in ("code_system", "drug_code", "drug_name")})

    def save(self, day=ISSUED, **values):
        defaults = dict(dict(packs=MORNING, crush_all=False, drugs=[], holder="", print=[], note=""), **values)
        self.w.write("prep-default.save", dict(patient=self.w.pid, expected_revision=self.revision,
                                               effective_on=day, values=defaults, reason="合成の改訂"))
        self.revision += 1

    def adopt(self, source="changes"):
        prepared = self.recheck("prepare")
        self.assertEqual((prepared["status"], prepared["positions"]), ("prepared", [1, 2, 3]))
        reply = self.recheck("capture", expected_revision=prepared["revision"],
                             targets=[{"position": n, "sources": [source]} for n in (1, 3)])
        self.assertEqual(reply["status"], "captured")
        key = reply["recheck_id"]
        self.assertEqual(self.invalidated(key), {1: UNCHANGED, 2: UNCHANGED, 3: UNCHANGED})
        return key

    def compare(self, key):
        result = self.recheck("compare", recheck_id=key)
        self.assertEqual((result["comparable"], set(result["targets"])), (True, {1, 2, 3}))
        return result["targets"]

    def invalidated(self, key):
        """保存位置(1=A、2=B、3=D)ごとの再確認が必要な項目。"""
        return {n: target["invalidated_axes"] for n, target in self.compare(key).items()}

    def assert_a_and_shared_b_only(self, key):
        targets = self.compare(key)
        self.assertEqual({n: t["invalidated_axes"] for n, t in targets.items()},
                         {1: PACKAGING, 2: PACKAGING, 3: UNCHANGED})
        self.assertEqual(targets[1]["axes"]["packaging"]["reasons"], ["change_updated"])
        self.assertEqual(targets[2]["axes"]["packaging"]["propagated_from"], [1])

    def test_common_one_pack_default_change_rechecks_every_adopted_packaging(self):
        self.save()
        key = self.adopt()
        self.save(packs=[{"label": "朝まとめ", "timings": ["morning"]}])
        targets = self.compare(key)
        self.assertEqual({n: t["invalidated_axes"] for n, t in targets.items()},
                         {1: PACKAGING, 2: PACKAGING, 3: PACKAGING})
        self.assertEqual([targets[n]["axes"]["packaging"]["reasons"] for n in (1, 3)], [["change_updated"]] * 2)
        self.assertEqual(targets[2]["axes"]["packaging"]["propagated_from"], [1])

    def test_default_that_starts_after_the_issue_date_is_not_applied(self):
        self.save()
        key = self.adopt()
        self.save(AFTER_ISSUED, packs=[], drugs=[self.exclude("A")])
        self.assertEqual(self.invalidated(key), {1: UNCHANGED, 2: UNCHANGED, 3: UNCHANGED})

    def test_evidence_that_did_not_adopt_changes_ignores_the_default(self):
        self.save()
        key = self.adopt("prescriptions")
        self.save(packs=[], drugs=[self.exclude("A")])
        self.assertEqual(self.invalidated(key), {1: UNCHANGED, 2: UNCHANGED, 3: UNCHANGED})

    def test_exclusion_added_for_a_leaves_independent_d(self):
        self.save()
        key = self.adopt()
        self.save(drugs=[self.exclude("A")])
        self.assert_a_and_shared_b_only(key)

    def test_exclusion_cancelled_for_a_leaves_independent_d(self):
        self.save(drugs=[self.exclude("A")])
        key = self.adopt()
        self.save()
        self.assert_a_and_shared_b_only(key)

    def test_default_for_a_drug_outside_the_prescription_changes_no_line(self):
        self.save()
        key = self.adopt()
        self.save(drugs=[self.exclude("Z")])
        self.assertEqual(self.invalidated(key), {1: UNCHANGED, 2: UNCHANGED, 3: UNCHANGED})
