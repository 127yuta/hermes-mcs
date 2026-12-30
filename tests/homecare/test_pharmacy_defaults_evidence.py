"""#1750 患者既定の採用を保存する前に、適用日の版・対象と入力を同じ取引で確かめる。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from homecare_records import InvalidFields
import homecare_testkit as kit
from test_pharmacy_medication_changes import _world
from test_pharmacy_onetime_store import _group, _lines


DAY = "2020-01-15"


class PrepDefaultEvidence(TestCase):
    def setUp(self):
        self.enterContext(mock.patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "adoption.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        lines = _lines(DAY, names="ABCD")
        lines[-1].update(pack_exclusion="preference", pack_exclusion_note="合成補足")
        groups = [dict(_group(1, "one_pack", ["morning", "evening"], 1, 2), label="朝夕", note="BOX　印字 日付・時点　合成"),
                  _group(2, "crush", [], 1, 3, 4),
                  dict(_group(3, "crush", [], 2), note="個別　補足"),
                  dict(_group(4, "separate", [], 3), note="別包希望")]
        self.values = self.w.values(DAY, lines, prep_groups=groups)
        self.defaults = dict(packs=[dict(label="朝夕", timings=["morning", "evening"])], crush_all=True,
                             drugs=[self.drug(2, "crush", "個別", "補足"), self.drug(3, "separate", "別包希望"),
                                    self.drug(4, "exclude", "preference", "合成補足")],
                             holder="BOX", print=["日付", "時点"], note="合成")
        self.save(0)
        self.proof = dict(revision=1, effective_on=DAY, group_nos=[1, 2, 3, 4], exclusion_positions=[4])

    def drug(self, pos, kind, reason, note=""):
        line = self.values["lines"][pos - 1]
        return dict(kind=kind, reason=reason, note=note,
                    **{k: line[k] for k in ("code_system", "drug_code", "drug_name")})

    def save(self, version, day=DAY):
        self.w.write("prep-default.save", dict(patient=self.w.pid, expected_revision=version, effective_on=day,
                                               values=self.defaults, reason="合成の改訂"))

    def shown(self, **extra):
        body = dict(values=self.values, prep_default=self.proof)
        before = self.db.total_changes
        try:
            return self.w.write("prescription.preview", {**body, **extra})
        finally:
            self.assertEqual(self.db.total_changes, before)

    def refused(self, op, body, field="prep_default"):
        def counts():
            return tuple(self.db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                         for table in ("pharmacy_prescriptions", "audit_events"))

        before = counts()
        with self.assertRaises(InvalidFields) as caught:
            self.w.write("prescription." + op, body)
        self.assertEqual(caught.exception.fields, [field])
        self.assertEqual(counts(), before)

    def test_same_day_revision_disallows_old_proof_without_writing(self):
        request = self.w.request(self.values, prep_default=self.proof)
        self.save(1)
        self.refused("create", request)
        self.refused("preview", dict(values=self.values, prep_default=self.proof))
        current = dict(self.proof, revision=2)
        self.refused("create", dict(request, prep_default=current), "expected_digest")
        self.assertEqual(self.shown(prep_default=current)["prep_default"], current)

    def test_future_default_and_retry_do_not_rerecord_the_adoption(self):
        proof = deepcopy(self.proof)
        preview = self.shown()
        self.assertEqual(preview["prep_default"], proof)
        request = self.w.request(self.values, prep_default=self.proof, confirm_periods=True)
        self.refused("create", {k: v for k, v in request.items() if k != "expected_digest"}, "expected_digest")
        self.refused("create", {k: v for k, v in request.items() if k != "request_key"}, "request_key")
        self.save(1, "2020-01-16")
        self.assertEqual(self.shown()["digest"], preview["digest"])
        saved = self.w.write("prescription.create", request)["record"]
        self.assertNotIn("prep_default", saved)
        self.assertTrue(saved["period_confirmed_at"])
        self.save(2, "2020-01-16")
        again = self.w.write("prescription.create", request)["record"]
        self.assertEqual(again["prescription_id"], saved["prescription_id"])
        event, = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                                 "AND entity_id=?", (saved["prescription_id"],)).fetchall()
        self.assertEqual(json.loads(event[0])["prep_default"], proof)
        self.assertEqual(self.proof, proof)

    def test_each_adopted_group_and_drug_is_verified_but_other_edits_are_independent(self):
        self.values["prep_groups"][0]["note"] = "手入力"
        self.refused("preview", dict(values=self.values, prep_default=self.proof))
        remaining = dict(self.proof, group_nos=[2, 3, 4])
        self.assertEqual(self.shown(prep_default=remaining)["prep_default"], remaining)
        self.values["lines"][-1]["pack_exclusion_note"] = "手修正"
        self.refused("preview", dict(values=self.values, prep_default=remaining))
        remaining["exclusion_positions"] = []
        self.assertEqual(self.shown(prep_default=remaining)["prep_default"], remaining)

    def test_no_implicit_provenance_and_no_prep_default_on_an_edit(self):
        request = self.w.request(self.values)
        self.assertNotEqual(self.shown()["digest"], request["expected_digest"])
        self.refused("create", dict(request, prep_default=self.proof), "expected_digest")
        saved = self.w.write("prescription.create", request)["record"]
        self.values.pop("patient_id")
        edit = self.w.request(self.values, editing=saved)
        for action in ("preview", "update"):
            self.refused(action, dict(edit, prep_default=self.proof))

    def test_copy_with_manual_dates_and_reordered_groups_uses_current_numbers(self):
        old = self.w.create("2020-01-01", _lines("2020-01-01", names="ABCD"))
        self.values["copied_from"] = old["prescription_id"]
        groups = self.values["prep_groups"]
        groups.reverse()
        for n, group in enumerate(groups, 1):
            group["group_no"] = n
        groups[0]["note"] = "手修正"
        adoption = dict(self.proof, group_nos=[2, 3, 4])
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        params = dict(prep_default=adoption, expected_source_version=old["version"],
                      expected_previous_key=f"source:{old['source_id']}", expected_patient_version=version,
                      period_context=dict(generation=1, auto_used=False),
                      period_origins=[dict(origin="manual") for _ in self.values["lines"]])
        preview = self.shown(**params)
        self.assertEqual(preview["prep_default"], adoption)
        self.assertTrue(preview["period_review"]["can_register"])
        body = self.w.request(self.values, expected_period_digest=preview["period_review"]["digest"], **params)
        saved = self.w.write("prescription.create", body)["record"]
        self.assertEqual((saved["entry_method"], saved["copied_from"]), ("copy", old["prescription_id"]))
        self.assertEqual(saved["prep_groups"][0]["note"], "手修正")

    def test_scope_actor_and_chosen_members_are_bound_without_copying_old_values(self):
        no_default = kit.patient(self.db, self.w.actor)["patient_id"]
        self.refused("preview", dict(values=dict(self.values, patient_id=no_default), prep_default=self.proof))
        self.refused("preview", dict(values=dict(self.values, issued_on="2020-01-14"), prep_default=self.proof))
        self.refused("preview", dict(values=self.values, prep_default=self.proof, read={}))
        body = self.w.request(self.values, prep_default=self.proof)
        self.refused("create", dict(body, read={}))
        self.refused("create", dict(body, prep_default=dict(self.proof, group_nos=[1])), "expected_digest")
        other = kit.staff(self.db, self.w.actor, codes=("pharmacy.pharmacist",))["staff_id"]
        with self.assertRaises(InvalidFields) as caught:
            self.w.write("prescription.create", body, actor=other)
        self.assertEqual(caught.exception.fields, ["expected_digest"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], 0)

    def test_default_inside_the_date_window_is_resolved_even_after_many_revisions(self):
        for revision in range(1, 23):
            self.save(revision, "2020-01-16")
        self.assertEqual(self.shown()["prep_default"], self.proof)
        self.refused("preview", dict(values=dict(self.values, issued_on="2020-01-16"), prep_default=self.proof))

    def test_replayed_request_uses_its_receipt_after_same_day_change(self):
        request = self.w.request(self.values, prep_default=self.proof)
        saved = self.w.write("prescription.create", request)["record"]
        self.save(1)
        self.assertEqual(self.w.write("prescription.create", request)["record"], saved)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], 1)

    def test_a_single_default_cannot_be_claimed_for_two_split_groups(self):
        groups = self.values["prep_groups"]
        groups[0]["positions"] = [1]
        groups.append(dict(groups[0], group_no=5, positions=[2]))
        split = dict(self.proof, group_nos=[1, 5])
        self.refused("preview", dict(values=self.values, prep_default=split))
        manual = dict(self.proof, group_nos=[2, 3, 4])
        self.assertEqual(self.shown(prep_default=manual)["prep_default"], manual)

    def test_wrong_shape_and_conflicting_group_are_rejected(self):
        for patch in ({"revision": True}, {"effective_on": "2020-01-14"}, {"group_nos": [False]},
                      {"group_nos": [2, 1]},
                      {"group_nos": [0]}, {"group_nos": [1, 1]}, {"group_nos": [5]}, {"group_nos": [], "exclusion_positions": []},
                      {"exclusion_positions": [3]}, {"exclusion_positions": [4, 4]},
                      {"extra": "untrusted"}):
            with self.subTest(patch=patch):
                self.refused("preview", dict(values=self.values, prep_default={**self.proof, **patch}))
        for n, patch in ((0, dict(positions=[1, 3])), (0, dict(timings=[])), (0, dict(label="夕")),
                         (1, dict(positions=[2])), (2, dict(positions=[1])), (3, dict(note="変更"))):
            with self.subTest(group=n, patch=patch):
                values = deepcopy(self.values)
                values["prep_groups"][n].update(patch)
                self.refused("preview", dict(values=values, prep_default=self.proof))
