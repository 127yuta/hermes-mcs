"""#1810 #1789 中断をはさんで患者の調剤方法の既定を変え、採用した根拠を照合する。

AとBは同じ剤で一包化の同じ組、Dは別の剤で組にも入らない。Zはこの処方にない薬。
患者共通の設定(一包化の組、容器、印字、粉砕、注記)と、製品ごとの指定は影響する行が違う。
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
import pharmacy_evidence_recheck as recheck
import pharmacy_evidence_resume as resume
from test_pharmacy_medication_changes import _drug, _world
from test_pharmacy_onetime_store import _group

ISSUED, AFTER_ISSUED = "2026-01-05", "2026-01-06"
UNCHANGED, PACKAGING = [], ["packaging"]
MORNING = [{"label": "朝", "timings": ["morning"]}]
NONE = {n: UNCHANGED for n in (1, 2, 3)}
ALL = {n: PACKAGING for n in (1, 2, 3)}


class RecheckDefaultsScope(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        store = resume.Store(clock=lambda: 1000)
        self.enterContext(patch.object(resume, "STORE", store))
        self.enterContext(patch.object(store, "_arm"))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.drugs = [_drug(key, rp, started_on=ISSUED) for key, rp in (("A", 1), ("B", 1), ("D", 2))]
        self.use(self.w.create(ISSUED, self.drugs, prep_groups=[_group(1, "one_pack", ["morning"], 1, 2)]))
        self.session = dict(staff_id=self.w.actor, resident=True, auth_method="session", session_tag="synthetic")
        self.revision = 0

    def use(self, rx):
        self.rx = rx
        self.base = dict(patient_id=self.w.pid, id=rx["prescription_id"], expected_version=rx["version"])

    def recheck(self, action, **params):
        """照合はどの操作でも台帳へ書かない。"""
        before = self.db.total_changes
        reply = homecare_api.write(self.db, "pharmacy/prescription.recheck", {**self.base, "action": action, **params},
                                   registry=kit.REGISTRY, allowed=None, actor_context=self.session)
        self.assertEqual(self.db.total_changes, before)
        return reply

    def setting(self, key, kind="exclude", reason="preference", note="", **product):
        line = dict(_drug(key), **product)
        return dict(kind=kind, reason=reason, note=note,
                    **{name: line[name] for name in ("code_system", "drug_code", "drug_name")})

    def exclude(self, key):
        return self.setting(key)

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

    def test_first_default_naming_only_an_unrelated_drug_changes_no_line(self):
        key = self.adopt()
        self.save(packs=[], drugs=[self.exclude("Z")])
        result = self.recheck("compare", recheck_id=key)
        # 版が増えたことは読み直しの契機として返すが、行は失効させない。
        self.assertEqual((result["status"], result["revision_changed"]), ("unchanged", True))
        self.assertEqual(self.invalidated(key), NONE)

    def test_first_default_with_a_common_setting_rechecks_every_line(self):
        key = self.adopt()
        self.save(packs=[], holder="BOX")
        self.assertEqual(self.invalidated(key), ALL)

    def test_each_common_setting_rechecks_every_line(self):
        self.save()
        for field, value in (("holder", "カレンダー"), ("print", ["日付"]), ("crush_all", True), ("note", "合成の注記"),
                             ("packs", [])):
            with self.subTest(field):
                self.save()
                key = self.adopt()
                self.save(**{field: value})
                self.assertEqual(self.invalidated(key), ALL)

    def test_new_revision_of_the_same_settings_only_marks_the_reload(self):
        self.save(drugs=[self.exclude("A")])
        key = self.adopt()
        self.save(drugs=[self.exclude("A")])
        result = self.recheck("compare", recheck_id=key)
        self.assertEqual((result["status"], result["revision_changed"]), ("unchanged", True))
        self.assertEqual(self.invalidated(key), NONE)

    def test_product_settings_of_each_kind_and_their_correction(self):
        for name, before, after in (
                ("separate", [], [self.setting("A", "separate", "別包希望")]),
                ("crush", [], [self.setting("A", "crush", "粉砕希望")]),
                ("reason", [self.exclude("A")], [self.setting("A", reason="other", note="合成理由")]),
                ("removed_kind", [self.exclude("A"), self.setting("A", "crush", "粉砕希望")], [self.exclude("A")])):
            with self.subTest(name):
                self.save(drugs=before)
                key = self.adopt()
                self.save(drugs=after)
                self.assert_a_and_shared_b_only(key)

    def test_same_name_or_same_code_in_another_system_is_not_the_same_product(self):
        code = _drug("A")["drug_code"]
        for name, product in (("same_name", {"drug_code": _drug("Z")["drug_code"]}),
                              ("same_code", {"code_system": "mhlw_material"})):
            with self.subTest(name):
                self.save()
                key = self.adopt()
                other = self.setting("A", **product)
                self.assertNotEqual((other["code_system"], other["drug_code"]), ("mhlw_medicine", code))
                self.save(drugs=[other])
                self.assertEqual(self.invalidated(key), NONE)

    def test_setting_for_the_unadopted_pack_partner_reaches_a_but_not_d(self):
        self.save()
        key = self.adopt()
        self.save(drugs=[self.exclude("B")])
        self.assert_a_and_shared_b_only(key)

    def test_setting_reaches_a_through_a_shared_group_and_then_a_shared_rp(self):
        # AとBは組、BとCは剤を共有する。AとCは直接には何も共有しない。
        drugs = [_drug(key, rp, started_on=ISSUED) for key, rp in (("A", 1), ("B", 2), ("C", 2), ("D", 3))]
        self.use(self.w.create(ISSUED, drugs, prep_groups=[_group(1, "one_pack", ["morning"], 1, 2)]))
        self.save()
        prepared = self.recheck("prepare")
        key = self.recheck("capture", expected_revision=prepared["revision"],
                           targets=[{"position": n, "sources": ["changes"]} for n in (1, 4)])["recheck_id"]
        self.save(drugs=[self.exclude("C")])
        targets = self.recheck("compare", recheck_id=key)["targets"]
        self.assertEqual({n: t["invalidated_axes"] for n, t in targets.items()},
                         {1: PACKAGING, 2: PACKAGING, 3: PACKAGING, 4: UNCHANGED})

    def test_a_group_number_equal_to_an_rp_number_does_not_link(self):
        # 調剤群1はBとD、剤番号1はAだけ。番号が同じでもAはつながらない。
        drugs = [_drug(key, rp, started_on=ISSUED) for key, rp in (("A", 1), ("B", 2), ("D", 3))]
        self.use(self.w.create(ISSUED, drugs, prep_groups=[_group(1, "one_pack", ["morning"], 2, 3)]))
        self.save()
        key = self.adopt()
        self.save(drugs=[self.exclude("B")])
        self.assertEqual(self.invalidated(key), {1: UNCHANGED, 2: PACKAGING, 3: PACKAGING})

    def test_linked_positions_are_shared_by_capture_and_defaults(self):
        def row(position, groups=(), rps=()):
            return dict(position=position, shared_group_ids=list(groups), shared_rp_ids=list(rps))

        # 9-2は調剤群、2-7は混合、7-5は剤でつながる。4は単独で、1の剤番号は9の群番号と同じ。
        rows = [row(9, [1], [3]), row(4), row(2, [1, "mix:1"], [4]), row(7, ["mix:1"], [2]),
                row(5, rps=[2]), row(1, rps=[1])]
        chain = {9, 2, 7, 5}
        self.assertEqual(recheck.linked_positions(rows),
                         {**{n: chain for n in chain}, 4: {4}, 1: {1}})
        picked = resume._targets(rows, {5: ("changes",), 4: ("visits",)})
        self.assertEqual([(t["position"], t["adopted_sources"]) for t in picked],
                         [(9, ()), (4, ("visits",)), (2, ()), (7, ()), (5, ("changes",))])
        self.assertEqual(resume._targets(rows, {5: ("changes",), 8: ("changes",)}), [])

    def test_default_saved_after_prepare_is_not_captured(self):
        self.save()
        prepared = self.recheck("prepare")
        self.save(drugs=[self.exclude("Z")])
        reply = self.recheck("capture", expected_revision=prepared["revision"],
                             targets=[{"position": 1, "sources": ["changes"]}])
        self.assertEqual(reply, resume.snapshot.compare(None, None))

    def test_new_prescription_version_refuses_capture_and_compares_only_as_adopted(self):
        self.save()
        prepared = self.recheck("prepare")
        key = self.adopt()
        updated = self.w.update(self.rx, note="合成の訂正")
        self.assertEqual(updated["version"], self.rx["version"] + 1)
        closed = resume.snapshot.compare(None, None)
        self.assertEqual(self.recheck("capture", expected_revision=prepared["revision"],
                                      targets=[{"position": 1, "sources": ["changes"]}]), closed)
        self.assertEqual(self.recheck("compare", recheck_id=key, expected_version=updated["version"]), closed)
        # 採用時の版を指定した比較は、注記だけの訂正では既定の行を失効させない。
        self.assertEqual(self.invalidated(key), NONE)
