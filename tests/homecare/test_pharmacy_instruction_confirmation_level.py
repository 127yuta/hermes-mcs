"""新しい薬剤師確認の保存は「臨床の確定」で、通常起動からはできないことを公開APIで確かめる。すべて合成。

対象は麻薬PCAと加工の記録。通常起動は `auth_method="none"`、ログインは常駐版の職員セッションの
`actor_context` を渡すだけで、画面とログインの処理は通らない。
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
from rx_separate_testkit import separate_decision
from rx_testkit import line
from test_pharmacy_medication_changes import _world
import test_pharmacy_pca_transfer as fixtures

DAY, COPY_DAY = "2026-12-20", "2026-12-27"


def _case(kind, proof=None):
    """(薬の行, 追加指示)。proof がなければ未確認の転記。"""
    if kind == "narcotic_pca":
        return [fixtures._drug(1)], fixtures._pca(1, proof)
    return [line("合成加工薬", 1, amount="1", unit="錠", days=14)], fixtures._crush(1, proof)


class InstructionConfirmationLevel(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))

    def fresh(self):
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "confirmation.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.pharmacist = self.w.actor
        self.clerk = kit.staff(self.db, self.pharmacist)["staff_id"]
        self.proof = {"status": "confirmed", "evidence_date": "2026-12-19", "evidence_version": "合成原本1",
                      "confirmed_by": self.pharmacist}
        self.serial = 0

    def write(self, op, body, staff, *, signed_in):
        context = ({"staff_id": staff, "resident": True, "auth_method": "session"} if signed_in
                   else {"staff_id": None, "resident": False, "auth_method": "none"})
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": staff, **body}, registry=kit.REGISTRY,
                                  allowed=None, actor_context=context)

    def request(self, values, staff, *, signed_in, editing=None, source=None):
        """保存の要求。試算は通常起動でもでき、何も書かない。"""
        body = {"values": deepcopy(values)}
        if editing:
            body.update(id=editing["prescription_id"], expected_version=editing["version"])
        if source:
            body["values"]["copied_from"] = source["prescription_id"]
            body["expected_source_version"] = source["version"]
        before = list(self.db.iterdump())
        shown = self.write("prescription.preview", body, staff, signed_in=signed_in)
        self.assertEqual(list(self.db.iterdump()), before)
        body.update(separate_decision(shown) if "registration" in shown else {"expected_digest": shown["digest"]})
        if not editing:
            self.serial += 1
            body["request_key"] = f"{int(time.time() * 1000)}-synthetic-confirmation-{self.serial:04}"
        return body

    def save(self, values, staff, *, signed_in, **target):
        op = "prescription.update" if target.get("editing") else "prescription.create"
        body = self.request(values, staff, signed_in=signed_in, **target)
        return self.write(op, body, staff, signed_in=signed_in)["record"]

    def refused(self, error, op, body, staff, *, signed_in):
        """台帳・監査・受付キーのどれにも書かない。"""
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(ValueError, error) as caught:
            self.write(op, body, staff, signed_in=signed_in)
        self.assertEqual(list(self.db.iterdump()), before)
        return caught.exception

    def values(self, kind, proof=None, *, day=DAY, **extra):
        drugs, item = _case(kind, proof)
        return self.w.values(day, drugs, instructions=[item], **extra)

    def changes(self, kind, proof=None):
        """訂正で送る欄。患者や医療機関は送らない。"""
        values = self.values(kind, proof)
        return {key: values[key] for key in ("lines", "prep_groups", "mixes", "instructions")}

    def stored(self, record):
        item, = self.w.saved_course(record)["instructions"]
        return item["value"]["confirmation"]

    def assert_needs_login(self, values, **target):
        """通常起動は薬剤師でも事務でも拒否し、ログインした薬剤師だけが同じ要求を保存できる。"""
        op = "prescription.update" if target.get("editing") else "prescription.create"
        body = self.request(values, self.pharmacist, signed_in=False, **target)
        for staff in (self.pharmacist, self.clerk):
            self.refused("auth_required", op, body, staff, signed_in=False)
        error = self.refused("invalid_fields", op, body, self.clerk, signed_in=True)
        self.assertEqual(error.fields, ["instructions.1.confirmed_by"])
        record = self.write(op, body, self.pharmacist, signed_in=True)["record"]
        self.assertEqual(self.stored(record), self.proof)
        return record

    def test_new_prescription_with_a_new_check(self):
        for kind in ("narcotic_pca", "processing"):
            with self.subTest(kind):
                self.fresh()
                self.assert_needs_login(self.values(kind, self.proof))

    def test_correction_that_adds_a_new_check(self):
        for kind in ("narcotic_pca", "processing"):
            with self.subTest(kind):
                self.fresh()
                # 未確認の転記は通常起動の事務でも保存できる。
                draft = self.save(self.values(kind), self.clerk, signed_in=False)
                self.assertEqual(self.stored(draft), {"status": "unconfirmed"})
                record = self.assert_needs_login(self.changes(kind, self.proof), editing=draft)
                self.assertEqual((record["prescription_id"], record["version"]), (draft["prescription_id"], 2))

    def test_copy_with_a_new_check(self):
        for kind in ("narcotic_pca", "processing"):
            with self.subTest(kind):
                self.fresh()
                source = self.save(self.values(kind), self.clerk, signed_in=False)
                values = self.values(kind, self.proof, day=COPY_DAY)
                if kind == "narcotic_pca":  # 前回の適用日時は複製に流用できない。
                    values["instructions"][0]["value"]["applied_at"] = f"{COPY_DAY}T09:00"
                record = self.assert_needs_login(values, source=source)
                self.assertEqual(record["copied_from"], source["prescription_id"])
                self.assertEqual(self.stored(source), {"status": "unconfirmed"})

    def test_note_correction_keeps_an_earlier_check_from_the_normal_launch(self):
        for kind in ("narcotic_pca", "processing"):
            for resent in (False, True):
                with self.subTest(kind, resent=resent):
                    self.fresh()
                    record = self.save(self.values(kind, self.proof), self.pharmacist, signed_in=True)
                    values = ({**self.changes(kind, self.proof), "note": "合成の追記"} if resent
                              else {"note": "合成の追記"})
                    for staff in (self.clerk, self.pharmacist):
                        record = self.save(values, staff, signed_in=False, editing=record)
                        self.assertEqual((record["note"], self.stored(record)), ("合成の追記", self.proof))

    def test_rechecking_a_changed_order_needs_the_login(self):
        for kind in ("narcotic_pca", "processing"):
            with self.subTest(kind):
                self.fresh()
                record = self.save(self.values(kind, self.proof), self.pharmacist, signed_in=True)
                values = self.changes(kind, self.proof)
                values["instructions"][0]["starts_on"] = DAY
                if kind == "narcotic_pca":  # 内容を変えた指示に古い根拠を流用できないことは変わらない。
                    error = self.refused("invalid_fields", "prescription.preview",
                                         {"id": record["prescription_id"], "expected_version": record["version"],
                                          "values": values}, self.pharmacist, signed_in=True)
                    self.assertEqual(error.fields, ["instructions.1.reconfirm"])
                self.proof = dict(self.proof, evidence_version="合成原本2")
                values["instructions"][0]["value"]["confirmation"] = self.proof
                updated = self.assert_needs_login(values, editing=record)
                self.assertEqual(updated["version"], 2)
