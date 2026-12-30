"""残薬の使用と後から届いた手帳で前回の期間を引き継ぐ登録に、確認の後の割込みを入れる（#1735）。すべて合成。

登録前の割込みは登録を拒否して書き込まない。登録後に応答を失った再送は、根拠の変化では保存済みの回答を返し
（期間確認で止める）、患者・起動範囲・担当者の変化では拒否する。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
import homecare_api
import homecare_links
import homecare_settings
import homecare_testkit as kit
import pharmacy_read_session as session
from techo_testkit import encode, example, oral_rp
from test_pharmacy_medication_changes import _drug, _item, _ref

USAGE, CODE = "１日１回朝食後　服用", "1011000400000000"
NAMES = {"690000001": "合成薬A", "690000002": "合成薬B", "690000003": "合成薬C"}


def lookup(codes):
    return {c: dict(name=NAMES[c], unit="錠", form_code="1", generic_name="", generic=False)
            for c in codes if c in NAMES}


class EvidenceRetry(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.enterContext(patch("pharmacy_rx_products._lookup", lookup))
        self.enterContext(patch.object(session, "STORE", session.Store()))
        self.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = kit.first_staff(self.db)["staff_id"]
        self.pid = kit.patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
        homecare_links.link(self.db, self.pid, 11, actor=self.actor)
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成の理由", admin=True, resident=True)
        self.serial = 0

    def write(self, op, allowed=(11, 12), **body):
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": self.actor, **body}, registry=kit.REGISTRY,
                                  allowed=set(allowed), actor_context=dict(
                                      staff_id=self.actor, resident=True, auth_method="session"))

    def read(self, path="prescriptions", **params):
        return homecare_api.read(self.db, "pharmacy/" + path, {"patient": self.pid, **params},
                                 registry=kit.REGISTRY, allowed={11, 12}, actor_context=dict(
                                     staff_id=self.actor, resident=True, auth_method="session"))

    def key(self):
        self.serial += 1
        return f"{int(time.time() * 1000)}-synthetic-evidence-retry-{self.serial:04}"

    def drugs(self, **dates):
        return [_drug(k, i, days=28, usage=USAGE, code=CODE, **dates) for i, k in enumerate("AB", 1)]

    def values(self, day, drugs, institution="合成診療所", **extra):
        return dict(patient_id=self.pid, issued_on=day, institution=institution, department="合成内科",
                    prescription_kind="regular", lines=drugs, prep_groups=[], mixes=[], **extra)

    def create(self, values, **params):
        digest = self.write("prescription.preview", values=values)["digest"]
        return self.write("prescription.create", values=values, expected_digest=digest, request_key=self.key(),
                          **params)["record"]

    def prepare(self):
        """前回28日のAを7日分残薬で使い、手帳の21日分を後から結ぶ。結ぶ前はAの開始日を自動で引き継がない。"""
        old = self.create(self.values("2026-12-04", self.drugs(started_on="2026-12-04", ended_on="2026-12-31")),
                          confirm_periods=True)
        line = old["lines"][0]
        count = self.write("residual.save", values=dict(
            drug_name=line["drug_name"], code_system=line["code_system"], drug_code=line["drug_code"],
            patient_id=self.pid, quantity=7, unit="錠", reuse=True))["record"]
        self.write("residual.use", item_key=count["item_key"], expected_version=count["version"],
                   prescription=old["prescription_id"], prescription_version=old["version"], days=7)
        plan = self.plan(old)
        self.assertEqual(self.adopted(plan), [2])
        self.assertIn("residual_review", plan["lines"][0]["reasons"])
        rows = example(date="R081204")[:7]
        for i, (drug, days) in enumerate(zip(old["lines"], (21, 28)), 1):
            rows += oral_rp(i, name=drug["drug_name"], code=drug["drug_code"], usage=USAGE, days=days, amount="1")
        draft, = self.write("prescription.scan", patient_id=self.pid, unreadable=0,
                            symbols=[(encode(rows), None)])["drafts"]
        link = dict(patient_id=self.pid, expected_patient_version=1, read_id=draft["read_id"], action="link",
                    prescription_id=old["prescription_id"], prescription_version=old["version"],
                    pairs=[dict(source_position=i, prescription_position=i) for i in (1, 2)])
        digest = self.write("prescription.reconcile-preview", **link)["digest"]
        self.write("prescription.reconcile", **link, expected_digest=digest, request_key=self.key())
        return old

    def start_body(self, old):
        return dict(values=self.values("2027-01-01", self.drugs(), copied_from=old["prescription_id"]),
                    expected_source_version=old["version"], expected_previous_key=self.source_key(old))

    def source_key(self, old):
        row = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                              (old["prescription_id"],)).fetchone()
        return f"source:{row[0]}"

    def plan(self, old):
        return self.write("prescription.preview", **self.start_body(old), regular_starts=True)["regular_starts"]

    @staticmethod
    def adopted(plan):
        return [t["target"]["number"] for t in (plan["carryover"] or {}).get("targets", ())]

    def request(self, old):
        """画面で自動の開始日を確認し終えた create の要求。"""
        body = self.start_body(old)
        carry = self.plan(old)["carryover"]
        self.assertEqual([(t["target"]["number"], t["on"], t["through"]) for t in carry["targets"]],
                         [(n, "2027-01-01", "2027-01-28") for n in (1, 2)])
        for target in carry["targets"]:
            body["values"]["lines"][target["target"]["number"] - 1].update(started_on=target["on"],
                                                                          ended_on=target["through"])
        body.update(carryover=carry, period_origins=[{"origin": "auto"}] * 2,
                    period_context={"generation": 1, "auto_used": True}, expected_patient_version=1)
        shown = self.write("prescription.preview", **body)
        body.update(expected_digest=shown["digest"], request_key=self.key())
        return body

    def recount(self, old):
        line = old["lines"][0]
        self.write("residual.save", values=dict(
            drug_name=line["drug_name"], code_system=line["code_system"], drug_code=line["drug_code"],
            patient_id=self.pid, quantity=3, unit="錠", reuse=True))

    def stop(self, old):
        values = self.values("2026-12-28", [_drug("C", 1, days=3, usage=USAGE, code=CODE)], institution="合成別院",
                             medication_changes=[_item("stop", start="2027-01-01", previous=_ref(old, 1))])
        return self.create(values)["prescription_id"]

    def regular(self):
        return [(r["prescription_id"], r["positions"]) for r in
                self.read(part="previous-regular", on="2027-02-01")["items"]]

    def refused(self, error, message, call, *, fields=None):
        """拒否され、処方・指図・監査・受領記録を含む全表が変わらない。"""
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(error, message) as caught:
            call()
        if fields is not None:
            self.assertEqual(caught.exception.fields, fields)
        self.assertEqual(list(self.db.iterdump()), before)

    def assert_one_use(self):
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM pharmacy_residual_uses WHERE cancelled_at IS NULL").fetchone()[0], 1)

    def send(self, body, **kwargs):
        return self.write("prescription.create", **body, **kwargs)["record"]

    def confirm(self, record):
        return self.write("prescription.confirm-periods", id=record["prescription_id"],
                          expected_version=record["version"])["record"]

    def replayed(self, body, record):
        before = list(self.db.iterdump())
        self.assertEqual(self.send(body), record)
        self.assertEqual(list(self.db.iterdump()), before)

    def registered(self):
        """登録は成立したが、画面は回答を受け取れなかった状態。回答は再送との比較にだけ使う。"""
        old = self.prepare()
        body = self.request(old)
        return old, body, self.send(body)

    def test_without_interruption_the_same_request_registers_replays_and_confirms(self):
        _, body, record = self.registered()
        self.replayed(body, record)
        self.assertIsNotNone(self.confirm(record)["period_confirmed_at"])
        self.assertEqual(self.regular(), [(record["prescription_id"], [1, 2])])
        self.assert_one_use()

    def test_a_recount_before_registration_refuses_the_reviewed_request(self):
        old = self.prepare()
        body = self.request(old)
        self.recount(old)
        self.refused(InvalidFields, "invalid_fields", lambda: self.send(body), fields=["carryover"])
        self.assertEqual(self.regular(), [(old["prescription_id"], [1, 2])])
        self.assert_one_use()

    def test_a_recount_after_registration_replays_but_stops_the_confirmation(self):
        old, body, record = self.registered()
        self.recount(old)
        self.replayed(body, record)
        self.refused(Conflict, "version_conflict", lambda: self.confirm(record))
        self.assertEqual(self.regular(), [(record["prescription_id"], [1, 2])])
        self.assert_one_use()

    def test_a_stop_from_another_source_before_registration_refuses_and_keeps_only_b(self):
        old = self.prepare()
        body = self.request(old)
        stopping = self.stop(old)
        self.refused(InvalidFields, "invalid_fields", lambda: self.send(body), fields=["carryover"])
        # 前回からはBだけが候補に残る。もう1件は中止を指示した処方自身の薬C。
        self.assertEqual(self.regular(), [(stopping, [1]), (old["prescription_id"], [2])])
        self.assert_one_use()

    def test_a_stop_from_another_source_after_registration_replays_but_stops_the_confirmation(self):
        old, body, record = self.registered()
        stopping = self.stop(old)
        self.replayed(body, record)
        self.refused(Conflict, "version_conflict", lambda: self.confirm(record))
        matches = self.read(part="previous-regular", current=record["prescription_id"],
                            current_version=record["version"])["matches"]
        self.assertEqual((matches[0]["source"], matches[0]["reasons"]), (None, ["intervening_change", "stop"]))
        self.assertEqual((matches[1]["source"]["prescription_id"], matches[1]["source"]["position"],
                          matches[1]["reasons"]), (old["prescription_id"], 2, []))
        # 中止より前に登録した今回分のAが次回の候補に残る扱いは仕様の確認が必要なため、ここでは照合しない。
        offered = dict(self.regular())
        self.assertIn(2, offered[record["prescription_id"]])
        self.assertEqual(offered[stopping], [1])
        self.assert_one_use()

    def other_patient(self):
        other = kit.patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
        homecare_links.link(self.db, other, 13, actor=self.actor)
        return other

    def test_a_swapped_patient_is_refused_before_and_after_registration(self):
        old = self.prepare()
        body = self.request(old)
        swapped = dict(body, values=dict(body["values"], patient_id=self.other_patient()))
        both = (11, 12, 13)
        self.refused(ValueError, "copy_not_allowed", lambda: self.send(swapped, allowed=both))
        self.assertEqual(self.regular(), [(old["prescription_id"], [1, 2])])
        record = self.send(body)
        self.refused(InvalidFields, "invalid_fields", lambda: self.send(swapped, allowed=both), fields=["request_key"])
        self.assertEqual(self.regular(), [(record["prescription_id"], [1, 2])])
        self.assert_one_use()

    def test_a_narrowed_scope_is_refused_before_and_after_registration(self):
        old = self.prepare()
        body = self.request(old)
        self.refused(ValueError, "project_not_allowed", lambda: self.send(body, allowed=(12,)))
        self.assertEqual(self.regular(), [(old["prescription_id"], [1, 2])])
        record = self.send(body)
        self.refused(ValueError, "project_not_allowed", lambda: self.send(body, allowed=(12,)))
        self.replayed(body, record)
        self.assertEqual(self.regular(), [(record["prescription_id"], [1, 2])])
        self.assert_one_use()

    def set_active(self, value):
        self.db.execute("UPDATE staff SET active=? WHERE staff_id=?", (value, self.actor))
        self.db.commit()

    def test_a_deactivated_staff_is_refused_before_and_after_registration(self):
        old = self.prepare()
        body = self.request(old)
        self.set_active(0)
        self.refused(ValueError, "actor_required", lambda: self.send(body))
        self.set_active(1)
        self.assertEqual(self.regular(), [(old["prescription_id"], [1, 2])])
        record = self.send(body)
        self.set_active(0)
        self.refused(ValueError, "actor_required", lambda: self.send(body))
        self.set_active(1)
        self.replayed(body, record)
        self.assertEqual(self.regular(), [(record["prescription_id"], [1, 2])])
        self.assert_one_use()
