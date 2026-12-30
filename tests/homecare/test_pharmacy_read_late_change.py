"""#1735・#1874 前回を引き継いで登録した後に、別の処方元が元の前回のAだけを中止する。すべて合成。

前回(A・B)を手入力・処方せんQR・電子お薬手帳QRの単独経路で引き継ぎ、独立して手入力したDを加える。
``test_stopped_a_*`` は現行の製品では失敗する再現試験。中止は元の版・行を指定するため、引き継いだ後の版の行へ
及ぼすかは仕様に書かれていない。失敗は期待値の合意待ちで、現行の動作を合格には固定しない。
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_store import Conflict
import test_pharmacy_read_carryover_registration as reg
from test_pharmacy_medication_changes import _drug, _item, _ref

ROUTES = {None: "manual", "rx": "paper_qr", "techo": "techo_qr"}
NEXT_DAY = "2027-01-26"  # 今回(2026-12-29から28日分)の翌日


class ReadLateChange(TestCase):
    scan = reg.ReadCarryoverApi.scan

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = reg.kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(reg._world(self.db))
        self.lines = [_drug("A", 1), _drug("B", 2)]
        old = self.w.create("2026-12-01", [_drug(k, i, started_on="2026-12-01", ended_on="2026-12-28")
                                           for i, k in enumerate("AB", 1)])
        self.old = self.confirm(old)

    def confirm(self, rx, **extra):
        return self.w.write("prescription.confirm-periods",
                            {"id": rx["prescription_id"], "expected_version": rx["version"], **extra})["record"]

    def review_digest(self, rx):
        return self.w.write("prescription.preview", {
            "review_carryover": True, "id": rx["prescription_id"],
            "expected_version": rx["version"]})["carryover_review"]

    def preview_next(self, previous, values, kind=None):
        body = {"values": values, "read_carryover": {
            "entry_route": ROUTES[kind], "previous": {k: previous[k] for k in ("prescription_id", "version")}}}
        if kind:
            self.values = values  # 読取りの試験部品は入力中の値を参照する
            body["read"], _ = self.scan(kind)
            body["read"]["row_ids"] = [1, 2, None]  # Dは読取りに無い手入力の行
        return body, self.w.write("prescription.preview", dict(body, regular_starts=True))

    def register(self, previous, values, kind=None):
        """画面と同じ順で、提示された前回の日付を採用して確認・登録する。"""
        body, shown = self.preview_next(previous, values, kind)
        plan = shown["regular_starts"]["carryover"]
        self.assertIsNotNone(plan, shown["regular_starts"])
        adopted = {item["target"]["number"] for item in plan["targets"]}
        for item in plan["targets"]:
            values["lines"][item["target"]["number"] - 1].update(started_on=item["on"], ended_on=item["through"])
        body["read_carryover"].update(adopted={}, candidate_digest=shown["read_carryover"]["candidate_digest"])
        patient = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        body.update(carryover=plan, expected_patient_version=patient,
                    period_context={"generation": 1, "auto_used": True},
                    period_origins=[{"origin": "auto" if n in adopted else "manual"}
                                    for n in range(1, len(values["lines"]) + 1)])
        reviewed = self.w.write("prescription.preview", body)
        request = self.w.request(**body, expected_period_digest=reviewed["period_review"]["digest"])
        return self.w.write("prescription.create", request)["record"]

    def today(self, kind):
        """今回分。AとBは前回の翌日から、Dは別の期間を手入力する。"""
        values = self.w.values("2026-12-29", [_drug("A", 1), _drug("B", 2), _drug(
            "D", 3, days=7, started_on="2027-01-05", ended_on="2027-01-11")])
        return self.register(self.old, values, kind)

    def stop_old_a(self):
        """今回分の登録後に、別の処方元の別の処方が元の前回のAだけを中止する。"""
        return self.w.create("2026-12-30", [_drug("C", days=3)], institution="合成別院",
                             changes=[_item("stop", start="2026-12-29", previous=_ref(self.old, 1))])

    def audit(self, rx):
        row, = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                               "AND entity_id=?", (rx["prescription_id"],)).fetchall()
        return json.loads(row[0])

    def assert_trace(self, rx, previous, targets, origins):
        saved = self.audit(rx)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["carryover"]["prescription_id"], previous["prescription_id"])
        self.assertEqual([(t["target"], t["source"], t["on"], t["through"]) for t in saved["carryover"]["targets"]],
                         targets)
        self.assertEqual([o["origin"] for o in saved["period_origins"]], origins)
        for target, source, *_ in targets:
            basis = saved["period_origins"][target - 1]["basis"]
            self.assertEqual((basis["previous_prescription_id"], basis["previous_version"], basis["previous_position"]),
                             (previous["prescription_id"], previous["version"], source))

    def candidates(self):
        return {item["prescription_id"]: item["positions"] for item in self.w.regular(NEXT_DAY)}

    def check_unrelated_drugs_survive(self, kind):
        current = self.today(kind)
        self.assert_trace(current, self.old, [(n, n, "2026-12-29", "2027-01-25") for n in (1, 2)],
                          ["auto", "auto", "manual"])
        stopping = self.stop_old_a()
        for name in ("carryover", "period_origins"):  # 中止を指示した側の処方は引継ぎの根拠を持たない
            self.assertNotIn(name, self.audit(stopping))
        matches = self.w.read(part="previous-regular", current=current["prescription_id"],
                              current_version=current["version"])["matches"]
        self.assertEqual((matches[0]["source"], matches[0]["reasons"]), (None, ["intervening_change", "stop"]))
        self.assertEqual((matches[1]["source"]["position"], matches[1]["reasons"]), (2, []))
        # 根拠が変わった今回分は通常の確定を拒み、確定するまで次回の日付は自動にならない。
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.confirm(current)
        _, shown = self.preview_next(current, self.w.values("2027-01-20", [_drug("B", 1)]))
        self.assertIsNone(shown["regular_starts"]["carryover"])
        review = self.review_digest(current)
        self.assertEqual(review["reason"], "basis_changed")
        current = self.w.saved_course(self.confirm(current, carryover_review_digest=review["digest"]))
        self.assertEqual([(line["started_on"], line["ended_on"]) for line in current["lines"]],
                         [("2026-12-29", "2027-01-25")] * 2 + [("2027-01-05", "2027-01-11")])
        offered = self.candidates()[current["prescription_id"]]
        self.assertIn(2, offered)
        self.assertIn(3, offered)
        values = self.w.values("2027-01-20", [_drug("B", 1)])
        if kind == "rx":  # 処方せんQRで登録した前回は、中止と関係なく日付を自動にしない
            _, shown = self.preview_next(current, values)
            self.assertIsNone(shown["regular_starts"]["carryover"])
            self.assertEqual(shown["regular_starts"]["lines"][0]["reference_started_on"], NEXT_DAY)
            return
        following = self.register(current, values)
        self.assert_trace(following, current, [(1, 2, NEXT_DAY, "2027-02-22")], ["auto"])

    def test_manual_keeps_b_and_the_typed_drug(self):
        self.check_unrelated_drugs_survive(None)

    def test_paper_qr_keeps_b_and_the_typed_drug(self):
        self.check_unrelated_drugs_survive("rx")

    def test_notebook_qr_keeps_b_and_the_typed_drug(self):
        self.check_unrelated_drugs_survive("techo")

    def check_stopped_a_is_not_offered(self, kind):
        current = self.today(kind)
        self.stop_old_a()
        self.assertNotIn(1, self.candidates()[current["prescription_id"]],
                         "中止した前回のAを引き継いだ今回のAが、次回の定期候補に残る")

    def test_stopped_a_is_not_offered_after_manual(self):
        self.check_stopped_a_is_not_offered(None)

    def test_stopped_a_is_not_offered_after_paper_qr(self):
        self.check_stopped_a_is_not_offered("rx")

    def test_stopped_a_is_not_offered_after_notebook_qr(self):
        self.check_stopped_a_is_not_offered("techo")

    def check_stopped_a_gets_no_date(self, kind):
        current = self.today(kind)
        self.stop_old_a()
        review = self.review_digest(current)  # 理由は basis_changed だけで、中止とは示されない
        current = self.w.saved_course(self.confirm(current, carryover_review_digest=review["digest"]))
        _, shown = self.preview_next(current, self.w.values("2027-01-20", [_drug("A", 1), _drug("B", 2)]))
        plan = shown["regular_starts"]["carryover"]
        self.assertEqual([item["target"]["number"] for item in (plan or {}).get("targets", ())], [2],
                         "期間の再確認後、中止したAにも次回の開始日が自動で入る")

    def test_stopped_a_gets_no_date_after_manual_reconfirmation(self):
        self.check_stopped_a_gets_no_date(None)

    def test_stopped_a_gets_no_date_after_notebook_reconfirmation(self):
        self.check_stopped_a_gets_no_date("techo")
