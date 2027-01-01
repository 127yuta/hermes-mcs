"""#1793 A の未接続部分。登録確認の後に残数を数え直し、登録から調剤・次の前回Doまでをつなぐ。すべて合成。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_evidence_resume as resume
from test_pharmacy_medication_changes import _copy, _drug, _world

FIRST, PREVIOUS, TEMPORARY, ISSUED, NEXT = (
    "2026-11-15", "2026-12-13", "2027-01-05", "2027-01-10", "2027-02-07")
NAMES = ["合成薬A", "合成薬B"]


def _lines(**dates):
    return [_drug("A", 1, usage="1日1回朝食後", **dates), _drug("B", 2, **dates)]


class RegistrationAfterRecount(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        store = resume.Store(clock=lambda: 1000)
        self.enterContext(patch.object(resume, "STORE", store))
        self.enterContext(patch.object(store, "_arm"))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "recount.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.auditor = kit.staff(self.db, self.w.actor, "合成 監査", ("pharmacy.pharmacist",))["staff_id"]

    def scalar(self, sql, *params):
        return self.db.execute(sql, params).fetchone()[0]

    def counts(self):
        return tuple(self.scalar(f"SELECT count(*) FROM pharmacy_{name}")
                     for name in ("prescriptions", "dispensing_orders", "residual_uses"))

    def order(self, rx):
        key = self.scalar("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                          rx["prescription_id"])
        return homecare_api.read(self.db, "pharmacy/dispensing.order", {"id": key}, registry=kit.REGISTRY,
                                 actor_context={"staff_id": self.w.actor, "resident": True,
                                                "auth_method": "session"})["record"]

    def recheck(self, source, action, **fields):
        before = self.db.total_changes
        reply = homecare_api.write(
            self.db, "pharmacy/prescription.recheck",
            dict(action=action, patient_id=self.w.pid, id=source["prescription_id"],
                 expected_version=source["version"], **fields),
            registry=kit.REGISTRY, allowed=None,
            actor_context=dict(staff_id=self.w.actor, resident=True, auth_method="session", session_tag="synthetic"))
        self.assertEqual(self.db.total_changes, before)
        return reply

    def differing(self, left, right):
        self.assertEqual(left.keys(), right.keys())
        return {name for name in left if left[name] != right[name]}

    def confirmed_request(self, source):
        """前回Doの登録確認を開き、表示された引継ぎを採用した登録要求を作る。まだ登録しない。"""
        values = self.w.values(ISSUED, _lines(), copied_from=source["prescription_id"])
        body = dict(values=values, expected_source_version=source["version"],
                    expected_previous_key=f"source:{source['source_id']}")
        carry = self.w.write("prescription.preview", dict(body, regular_starts=True))["regular_starts"]["carryover"]
        # 残薬がある A は自動で引き継がず、人が期間を入れる。B だけを引き継ぐ。
        self.assertEqual([t["target"]["number"] for t in carry["targets"]], [2])
        target, = carry["targets"]
        values["lines"][0].update(started_on=ISSUED, ended_on="2027-02-06")
        values["lines"][1].update(started_on=target["on"], ended_on=target["through"])
        body.update(carryover=carry, period_context=dict(generation=1, auto_used=True),
                    period_origins=[dict(origin="manual"), dict(origin="auto")],
                    expected_patient_version=self.scalar("SELECT version FROM patients WHERE patient_id=?",
                                                         self.w.pid))
        review = self.w.write("prescription.preview", body)["period_review"]
        self.assertTrue(review["can_register"])
        return self.w.request(**body, expected_period_digest=review["digest"])

    def dispense_through_set(self, rx):
        checks = {key: {"staff_id": self.w.actor, "result": "done", "reason": ""}
                  for key in ("prescription", "drug", "packaging", "label", "patient")}
        for step in ("input", "packaging", "audit", "stapling", "set"):
            order = self.order(rx)
            if order["step"] != step:  # 入力は処方の登録で済んでいる。
                self.assertEqual(step, "input", order)
                continue
            body = dict(id=order["order_id"], expected_version=order["version"], step=step, action="done",
                        expected_digest=order["current_digest"])
            if step == "audit":
                body["checks"] = checks
            self.w.write("dispensing.step", body, actor=self.auditor if step == "audit" else self.w.actor)
        order = self.order(rx)
        self.assertEqual((order["step"], order["status"], order["ready"]), ("set", "ready", True))
        return order

    def assert_lines(self, lines, started_on, ended_on):
        self.assertEqual([(row["drug_name"], row["dosage"]["amount"], row["dosage"]["unit"], row["days"],
                           row.get("started_on"), row.get("ended_on")) for row in lines],
                         [(name, "1", "錠", 28, started_on, ended_on) for name in NAMES])

    def assert_regular_only(self, items):
        self.assertEqual([[row["line"]["drug_name"] for row in item["rows"]] for item in items], [NAMES])

    def test_recount_after_confirmation_through_dispensing_and_next_do(self):
        first = self.w.create(FIRST, _lines())
        previous = self.w.create(PREVIOUS, _lines(started_on=PREVIOUS, ended_on="2027-01-09"))
        previous = self.w.write("prescription.confirm-periods", dict(
            id=previous["prescription_id"], expected_version=previous["version"]))["record"]
        temporary = self.w.create(TEMPORARY, [_drug("Z", days=3)], kind="temporary", institution="合成別施設")
        stock = self.w.write("residual.save", {"values": dict(
            patient_id=self.w.pid, drug_name="合成薬A", code_system="mhlw_medicine", drug_code="690000001",
            quantity=7, unit="錠", reuse=True)})["record"]

        earlier = {rx["prescription_id"]: self.order(rx) for rx in (first, previous, temporary)}

        # 登録確認と、その時点の残数を採用した照合。
        stale = self.confirmed_request(previous)
        # 残数が同じなら、確認を開き直しても要求番号以外は変わらない。
        self.assertEqual(self.differing(self.confirmed_request(previous), stale), {"request_key"})
        prepared = self.recheck(previous, "prepare")
        key = self.recheck(previous, "capture", expected_revision=prepared["revision"],
                           targets=[{"position": 1, "sources": ["counts"]}])["recheck_id"]
        self.assertEqual(self.recheck(previous, "compare", recheck_id=key)["status"], "unchanged")

        recounted = self.w.write("residual.save", dict(
            item_key=stock["item_key"], expected_version=stock["version"], values={"quantity": 4}))["record"]
        compared = self.recheck(previous, "compare", recheck_id=key)
        self.assertEqual((compared["status"], compared["targets"][1]["invalidated_axes"]),
                         ("changed", ["current_quantity"]))
        before, counts = self.db.total_changes, self.counts()
        with self.assertRaises(InvalidFields) as refused:
            self.w.write("prescription.create", stale)
        self.assertEqual(refused.exception.fields, ["expected_period_digest"])
        self.assertEqual((self.db.total_changes, self.counts()), (before, counts))

        # 最新の残数で照合し直して登録する。
        prepared = self.recheck(previous, "prepare")
        key = self.recheck(previous, "capture", expected_revision=prepared["revision"],
                           targets=[{"position": 1, "sources": ["counts"]}])["recheck_id"]
        self.assertEqual(self.recheck(previous, "compare", recheck_id=key)["status"], "unchanged")
        fresh = self.confirmed_request(previous)
        # 入力は同じで、残数を含む2つの確認値と要求番号だけが変わる。
        self.assertEqual(self.differing(fresh, stale), {"expected_digest", "expected_period_digest", "request_key"})
        saved = self.w.write("prescription.create", fresh)["record"]
        self.assertEqual(saved["issued_on"], "2027-01-10")
        self.assert_lines(saved["lines"], "2027-01-10", "2027-02-06")

        use = dict(item_key=stock["item_key"], prescription=saved["prescription_id"],
                   prescription_version=saved["version"], days=4)
        before, counts = self.db.total_changes, self.counts()
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.w.write("residual.use", dict(use, expected_version=stock["version"]))
        self.assertEqual((self.db.total_changes, self.counts()), (before, counts))
        used = self.w.write("residual.use", dict(use, expected_version=recounted["version"]))["record"]
        # 数え直した4錠を1日1錠で4日分使い、残りはない。
        self.assertEqual(self.counts(), (counts[0], counts[1], counts[2] + 1))
        self.assertEqual((used["quantity"], used["remaining"]), (4, 0))
        entry, = used["uses"]
        self.assertEqual({key: entry[key] for key in (
            "prescription_id", "prescription_version", "line_no", "used_quantity", "suggested_days",
            "started_on", "suggested_end", "cancelled_at")}, {
            "prescription_id": saved["prescription_id"], "prescription_version": saved["version"], "line_no": 1,
            "used_quantity": 4, "suggested_days": 4, "started_on": "2027-01-10", "suggested_end": "2027-01-13",
            "cancelled_at": None})

        registered = self.order(saved)
        finished = self.dispense_through_set(saved)
        self.assertGreater(len(finished["events"]), len(registered["events"]))
        history = self.w.read()["items"]

        # 次の前回Doを実際に登録する。
        sources = self.w.regular(NEXT)
        self.assert_regular_only(sources)
        source, = sources
        self.assertEqual((source["prescription_id"], source["positions"]), (saved["prescription_id"], [1, 2]))
        self.assert_lines([row["line"] for row in source["rows"]], "2027-01-10", "2027-02-06")
        body = _copy(self.w, source, NEXT, _lines(), positions=source["positions"],
                     institution=source["institution"])
        counts = self.counts()
        following = self.w.write("prescription.create", self.w.request(**body))["record"]
        self.assertEqual(self.counts(), (counts[0] + 1, counts[1] + 1, counts[2]))
        # 次回は量と日数が同じで、交付日は次回の日。服用期間はまだ入らない。
        self.assertEqual(following["issued_on"], "2027-02-07")
        self.assert_lines(following["lines"], None, None)

        order = self.order(following)
        self.assertNotEqual(order["order_id"], finished["order_id"])
        self.assertEqual([(e["step"], e["action"]) for e in order["events"]],
                         [(e["step"], e["action"]) for e in registered["events"]])
        self.assertFalse({e["event_id"] for e in order["events"]} & {e["event_id"] for e in finished["events"]})
        self.assertEqual((order["step"], order["status"], order["workers"]),
                         (registered["step"], registered["status"], registered["workers"]))

        # 元の指図と処方の履歴は変わらず、臨時は定期の候補にも新しい登録にも現れない。
        self.assertEqual(self.order(saved), finished)
        now = {item["prescription_id"]: item for item in self.w.read()["items"]}
        self.assertEqual(len(now), len(history) + 1)
        for item in history:
            self.assertEqual(now[item["prescription_id"]], item)
        self.assertLessEqual({rx["prescription_id"] for rx in (first, previous, temporary, saved)}, set(now))
        self.assertEqual({rx["prescription_id"]: self.order(rx) for rx in (first, previous, temporary)}, earlier)
        self.assert_regular_only(self.w.regular("2027-03-07"))
