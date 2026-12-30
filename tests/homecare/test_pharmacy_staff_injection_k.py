"""#1735 K01〜K06（注射・PCA）の操作を、常駐画面の職員セッションで薬剤師と事務に分けて通す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤（tailnet・
パスキー）は確かめない。処方は手入力だけで、処方せんQR・お薬手帳QRと年表の比較表示（K05 の比較不能など）は
通さない。「準備」は台帳や職員の用意だけで、操作の結果は公開 API の応答と台帳で確かめる。"""
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
import uuid

import homecare_links
import homecare_testkit as kit
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
import rx_timeline_cases as catalog
from test_pharmacy_regular_history import _Routes

ROOM, OTHER_ROOM = 11, 12


def _instruction(kind, number, scope="line", **value):
    return {"kind": kind, "targets": [{"scope": scope, "number": number}], "origin": {"kind": "manual"},
            "status": "confirmed", "value": value}


def _volume(amount):
    return {"amount": str(amount), "unit": "mL", "basis": "product", "meaning": "preparation"}


def _injection(name, rp_no, route, **fields):
    return line(name, rp_no, form="5", amount="1", unit="袋", route=route, total_quantity=1, total_unit="袋", **fields)


def _z(rp_no=2):
    return line("合成内服Z", rp_no, form="1", amount="1", unit="錠", days=7, drug_code="690000009")


def _clinical(values):
    """訂正で送る内容(処方日と医療機関は変えない)。"""
    return {key: values[key] for key in ("lines", "prep_groups", "mixes", "instructions")}


class StaffInjectionK(TestCase):
    def setUp(self):
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        first, self.pid = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.pid, ROOM, actor=first)
        self.ids = {"薬剤師A": first,
                    "薬剤師B": kit.staff(self.db, first, "合成 薬剤師B", ("pharmacy.pharmacist",))["staff_id"],
                    "事務": kit.staff(self.db, first)["staff_id"]}
        self.screens = {role: _Routes(self.db, staff, self.pid) for role, staff in self.ids.items()}
        for screen in self.screens.values():
            screen.server.allowed = {ROOM}

    # ---- 公開 API の操作 ----
    def call(self, role, op, body, *, status=200):
        return self.screens[role].request(op, body, status=status)

    def request(self, role, values, record=None):
        """確認を開き、その確認をそのまま保存する要求を作る。"""
        body = {"values": values if record else dict(values, patient_id=self.pid)}
        if record:
            body.update(id=record["prescription_id"], expected_version=record["version"])
        body["expected_digest"] = self.call(role, "prescription.preview", body)["digest"]
        if not record:
            body["request_key"] = f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"
        return body

    def save(self, role, values, record=None):
        operation = "prescription.update" if record else "prescription.create"
        return self.call(role, operation, self.request(role, values, record))["record"]

    def step(self, role, order, action="done", *, status=200, **body):
        answer = self.call(role, "dispensing.step", {"id": order["order_id"], "expected_version": order["version"],
                                                     "step": order["step"], "action": action, **body}, status=status)
        return answer["record"] if status == 200 else answer

    def order(self, record):
        """登録で自動に作られた指図の現在の状態（読取りの照合用）。"""
        order, = dispensing.for_prescription(self.db, record)
        return order

    # ---- 台帳の照合 ----
    def ledger(self):
        """全表の内容。職員セッションの利用時刻は要求のたびに更新され得るので、業務の書込みに数えない。"""
        tables = [name for name, in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
        rows = {name: [dict(row) for row in self.db.execute(f'SELECT * FROM "{name}"')] for name in tables}
        for session in rows["staff_sessions"]:
            del session["last_used_at"]
        return rows

    def stored(self, record):
        return prescriptions.prescription(self.db, record["prescription_id"])

    def refused(self, role, op, body, *, status=400, error=None, fields=None):
        """指定の理由で拒否し、台帳のどの表も変わらない。"""
        before = self.ledger()
        answer = self.call(role, op, body, status=status)
        if error:
            self.assertEqual(answer["error"], error, answer)
        if fields:
            self.assertEqual(answer["fields"], fields, answer)
        self.assertEqual(self.ledger(), before)

    def preview_writes_nothing(self, role, body):
        """確認（プレビュー）は通るが何も保存しない。"""
        before = self.ledger()
        digest = self.call(role, "prescription.preview", body)["digest"]
        self.assertEqual(self.ledger(), before)
        return digest

    def refused_edit(self, role, record, values, field, *, at_preview=True):
        """保存を拒否する。``at_preview`` でなければ、確認は通り保存だけが拒否される。"""
        request = {"id": record["prescription_id"], "expected_version": record["version"], "values": values}
        digest = "0" * 64
        with self.subTest(role=role, field=field):
            if at_preview:
                self.refused(role, "prescription.preview", request, fields=[field])
            else:
                digest = self.preview_writes_nothing(role, request)
            self.refused(role, "prescription.update", {**request, "expected_digest": digest}, fields=[field])

    def refused_create(self, role, values, *, at_preview):
        body = {"values": dict(values, patient_id=self.pid)}
        field = ["instructions.1.confirmed_by"]
        if at_preview:
            self.refused(role, "prescription.preview", body, fields=field)
            body["expected_digest"] = "0" * 64
        else:
            body["expected_digest"] = self.preview_writes_nothing(role, body)
        self.refused(role, "prescription.create", {**body, "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"},
                     fields=field)

    # ---- 合成の処方 ----
    def pca(self, confirmed_by=None, *, evidence="合成根拠1", route="continuous_sc", device="合成ポンプ1", rate="1",
            applied_at="2027-01-04T09:00", scope="line", bolus=None):
        """持続投与。``bolus`` が無ければ PCA 無効、``confirmed_by`` が無ければ未確認。"""
        confirmation = ({"status": "confirmed", "evidence_version": evidence, "evidence_date": "2027-01-04",
                         "confirmed_by": self.ids[confirmed_by]} if confirmed_by else {"status": "unconfirmed"})
        added = ({"pca_status": "enabled", "lockout_minutes": 15,
                  "bolus": {"amount": bolus, "unit": "mL", "basis": "product"}}
                 if bolus else {"pca_status": "disabled"})
        return _instruction(
            "narcotic_pca", 1, scope=scope, narcotic_status="narcotic", route=route, **added,
            applied_at=applied_at, device_kind=device,
            basal_rate={"amount": rate, "numerator_unit": "mL", "time_unit": "hour"},
            concentration={"numerator_amount": "10", "numerator_unit": "mg", "denominator_amount": "1",
                           "denominator_unit": "mL"},
            delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                           "tamper_evident_checked": True, "flow_lock_checked": True},
            confirmation=confirmation)

    def values(self, instructions, route="continuous_sc", **fields):
        return {"issued_on": "2027-01-04", "institution": "合成病院",
                "lines": [_injection("合成麻薬持続注", 1, route), _z()], "prep_groups": [], "mixes": [],
                "instructions": instructions, **fields}

    def test_k06_k03_confirmation_belongs_to_the_signed_in_pharmacist(self):
        first = self.save("薬剤師A", self.values([self.pca("薬剤師A")]))
        # 事務は、自分の名前でも薬剤師の名前でも確認を記録できない。新規登録も同じ。
        # 資格のない名前は確認の段階で、別の薬剤師の名前は保存で拒否する。
        for role, name, at_preview in (("事務", "事務", True), ("事務", "薬剤師A", False), ("薬剤師B", "薬剤師A", False)):
            with self.subTest(role=role, name=name):
                self.refused_create(role, self.values([self.pca(name, evidence="合成根拠2")], institution="合成別院"),
                                    at_preview=at_preview)

        # K03 流量と適用日時の変更。古い根拠は、確認した A 本人を含め誰も持ち越せない。
        def edited(name, evidence):
            return _clinical(self.values([self.pca(name, evidence=evidence, rate="2", applied_at="2027-01-04T14:30")]))

        record = self.stored(first)
        for role in ("薬剤師A", "事務", "薬剤師B"):
            self.refused_edit(role, record, edited("薬剤師A", "合成根拠1"), "instructions.1.reconfirm")
        # 根拠を新しくしても、別の人は A の名前で記録できない。
        for role in ("事務", "薬剤師B"):
            self.refused_edit(role, record, edited("薬剤師A", "合成根拠3"), "instructions.1.confirmed_by",
                              at_preview=False)
        self.refused_edit("事務", record, edited("事務", "合成根拠3"), "instructions.1.confirmed_by")

        # 交代: A が開いた確認済みの下書きを、B も事務も保存できない。
        values = _clinical(self.values([self.pca("薬剤師A", evidence="合成根拠4", device="合成ポンプ2")]))
        draft = self.request("薬剤師A", values, first)
        for role in ("薬剤師B", "事務"):
            with self.subTest(role=role):
                self.refused(role, "prescription.update", draft, fields=["instructions.1.confirmed_by"])
        # 事務の書き写し（未確認）は受け付け、確認は残らない。
        written = self.save("事務", dict(values, instructions=[self.pca(device="合成ポンプ2")]), first)
        self.assertEqual(written["instructions"][0]["value"]["confirmation"], {"status": "unconfirmed"})
        # 事務の保存で版が進んだので、A の下書きは古い。
        self.refused("薬剤師A", "prescription.update", draft, status=409, error="version_conflict")
        checked = self.save("薬剤師B", dict(values, instructions=[
            self.pca("薬剤師B", evidence="合成根拠5", device="合成ポンプ2")]), written)
        self.assertEqual(checked["instructions"][0]["value"]["confirmation"]["confirmed_by"], self.ids["薬剤師B"])

    def test_k06_device_and_route_each_save_after_a_recheck(self):
        record = self.save("薬剤師A", self.values([self.pca("薬剤師A")]))
        # 機器だけ、次に経路だけを変える。直前の確認の根拠は拒否し、再確認した薬剤師が保存する。
        cases = (("機器", "薬剤師B", {"device": "合成ポンプ2"}, {}),
                 ("経路", "薬剤師A", {"device": "合成ポンプ2", "route": "continuous_iv"}, {"route": "continuous_iv"}))
        for case, checker, pca_fields, line_fields in cases:
            with self.subTest(case=case):
                previous = record["instructions"][0]["value"]["confirmation"]
                old_name, = [role for role, staff in self.ids.items() if staff == previous["confirmed_by"]]
                old = self.pca(old_name, evidence=previous["evidence_version"], **pca_fields)
                for role in ("薬剤師A", "薬剤師B", "事務"):
                    self.refused_edit(role, record, _clinical(self.values([old], **line_fields)),
                                      "instructions.1.reconfirm")
                new = self.pca(checker, evidence=f"合成{case}再確認", **pca_fields)
                record = self.save(checker, _clinical(self.values([new], **line_fields)), record)
                self.assertEqual(record["instructions"], [new])
                self.assertEqual(record["lines"][0]["route"], line_fields.get("route", "continuous_sc"))

    def test_k04_additional_dose_and_separate_rescue_are_corrected_separately(self):
        rescue = _instruction("schedule", 2, pattern="prn_conditional", condition="合成の突出痛時",
                              min_interval_hours=2,
                              quantity={"amount": "1", "unit": "錠", "basis": "product", "meaning": "single"})
        lines = [_injection("合成麻薬持続注", 1, "continuous_sc"),
                 line("合成レスキュー内服", 2, form="2", times=2, drug_code="690000003"), _z(3)]
        pca = self.pca("薬剤師A", bolus="0.5")
        first = self.save("薬剤師A", self.values([pca, rescue], lines=lines))
        self.assertEqual(first["instructions"], [pca, rescue])

        # 別のレスキューだけの訂正は事務も保存でき、追加投与量と薬剤師の確認は変わらない。
        more_rescue = deepcopy(rescue)
        more_rescue["value"]["quantity"]["amount"] = "2"
        second = self.save("事務", {"instructions": [pca, more_rescue]}, first)
        self.assertEqual(second["instructions"], [pca, more_rescue])

        # 追加投与量の訂正は、古い確認のままでは誰も保存できず、再確認してもレスキューは変わらない。
        old = self.pca("薬剤師A", bolus="1")
        for role in ("薬剤師A", "薬剤師B", "事務"):
            self.refused_edit(role, second, {"instructions": [old, more_rescue]}, "instructions.1.reconfirm")
        claimed = self.pca("薬剤師A", evidence="合成追加投与再確認", bolus="1")
        for role in ("薬剤師B", "事務"):
            self.refused_edit(role, second, {"instructions": [claimed, more_rescue]}, "instructions.1.confirmed_by",
                              at_preview=False)
        checked = self.pca("薬剤師B", evidence="合成追加投与再確認", bolus="1")
        third = self.save("薬剤師B", {"instructions": [checked, more_rescue]}, second)
        self.assertEqual(third["instructions"], [checked, more_rescue])
        self.assertEqual(third["lines"], first["lines"])

    def test_retained_confirmation_allows_office_edits_of_other_fields(self):
        first = self.save("薬剤師A", self.values([self.pca("薬剤師A")]))
        for role, note in (("事務", "合成メモ1"), ("薬剤師B", "合成メモ2")):
            with self.subTest(role=role):
                edited = self.save(role, {"note": note}, self.stored(first))
                self.assertEqual((edited["note"], edited["instructions"]), (note, first["instructions"]))

    def test_k05_office_transcription_is_not_refused_and_fills_no_weight(self):
        # K05: 事務が体重あり・なしの指示を未確認で保存する。体重は補わず、調剤は確認待ちで止まる。
        weighed = self.pca()
        weighed["value"]["basal_rate"].update(per_kg=True, weight_kg="50")
        first = self.save("事務", self.values([weighed]))
        unweighed = deepcopy(weighed)
        del unweighed["value"]["basal_rate"]["weight_kg"]
        corrected = self.save("事務", {"instructions": [unweighed]}, first)
        self.assertEqual(corrected["instructions"], [unweighed])
        order = self.order(corrected)  # 着手前の指図は訂正後の版へ追随する
        self.assertEqual((order["step"], order["changed"], [b["reason"] for b in order["blocked_reasons"]]),
                         ("packaging", False, ["narcotic_pca_unconfirmed"]))
        for role in ("事務", "薬剤師A"):
            with self.subTest(role=role):
                self.refused(role, "dispensing.step", {"id": order["order_id"], "expected_version": order["version"],
                             "step": "packaging", "action": "done"}, status=409, error="unconfirmed_instruction")

    def test_k01_self_injection_alone_has_no_next_date(self):
        # 自己注射の本数から投与日を作らない。注射だけなら次回日は不明、内服 7 日分を加えると日付が出る。
        scenario = catalog.replay("K01")
        detail = scenario["events"][0]["detail"]
        count, unit = detail["quantity"], detail["unit"]
        pen = line("合成自己注射", 1, form="5", amount=str(count), unit=unit, total_quantity=count, total_unit=unit,
                   route="subcutaneous")
        injection = _instruction("injection", 1, route="subcutaneous", technique="self_injection", device="pen",
                                 dispensed_units={"count": count, "unit": unit})
        values = self.values([injection], lines=[pen], issued_on="2027-02-01", institution="合成医院")
        saved = self.save("事務", values)
        self.assertEqual([saved["lines"][0][key] for key in ("started_on", "days", "ended_on")], [None, None, None])
        route = f"expected-next?patient_id={self.pid}"
        self.assertIsNone(self.screens["事務"].request(route)["expected"])
        self.save("事務", _clinical(self.values([injection], lines=[pen, _z()])), saved)
        shown = self.screens["事務"].request(route)["expected"]
        self.assertEqual(shown["expected"], (date(2027, 2, 1) + timedelta(days=7)).isoformat(), shown)

    def test_k02_dispensing_order_after_a_diluent_correction(self):
        mixture = _instruction("injection_mix", 1, scope="mix", prep_mode="dilute_add", bags=1, container="bag",
                               components=[{"line_no": 1, "role": "active", "withdraw_volume": _volume(10)}],
                               diluent={"name": "合成希釈液甲", "line_no": 2, "volume": _volume(40), "mode": "added"},
                               total_volume=_volume(50))
        lines = [_injection("合成主薬", 1, "continuous_iv", mix_no=1),
                 _injection("合成希釈液", 1, "continuous_iv", mix_no=1), _z()]
        pca = self.pca("薬剤師A", route="continuous_iv", scope="mix")
        values = self.values([pca, mixture], lines=lines,
                             mixes=[{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}])
        created = self.save("薬剤師A", values)
        order = self.order(created)
        self.assertEqual((order["step"], order["blocked_reasons"]), ("packaging", []))
        order = self.step("事務", order, "start")

        corrected = deepcopy(mixture)
        corrected["value"]["diluent"]["name"] = "合成希釈液乙"
        self.refused_edit("事務", created, {"instructions": [pca, corrected]}, "instructions.1.reconfirm")
        checked = self.pca("薬剤師B", evidence="合成再確認", route="continuous_iv", scope="mix")
        updated = self.save("薬剤師B", {"instructions": [checked, corrected]}, created)

        stale = self.order(updated)
        self.assertTrue(stale["changed"] and stale["stale"])
        body = {"id": stale["order_id"], "expected_version": stale["version"], "step": "packaging", "action": "done"}
        for role in ("事務", "薬剤師A"):
            with self.subTest(role=role):
                self.refused(role, "dispensing.step", body, status=409, error="version_conflict")
        # 梱包の段階のやり直しは事務もできる。やり直し後の工程を進め、監査だけは薬剤師が行う。
        restarted = self.step("事務", stale, "restart", expected_digest=stale["current_digest"])
        working = self.step("事務", self.step("事務", restarted), "start")
        audit = self.step("事務", working)
        self.assertEqual((audit["step"], audit["blocked_reasons"]), ("audit", []))
        self.refused("事務", "dispensing.step", {"id": audit["order_id"], "expected_version": audit["version"],
                     "step": "audit", "action": "done"}, error="pharmacist_required")
        self.assertEqual([(e["step"], e["action"], e["actor_staff_id"] == self.ids["事務"]) for e in audit["events"]][-4:],
                         [("input", "restart", True), ("input", "done", True), ("packaging", "start", True),
                          ("packaging", "done", True)])

    def test_out_of_scope_staff_cannot_open_save_or_dispense(self):
        first = self.save("薬剤師A", self.values([self.pca("薬剤師A")]))
        order = self.order(first)
        edit = self.request("薬剤師A", {"note": "合成訂正"}, first)
        create = self.request("薬剤師A", self.values([self.pca()], institution="合成別院"))
        operations = [("prescription.preview", {k: edit[k] for k in ("id", "expected_version", "values")}),
                      ("prescription.update", edit), ("prescription.create", create),
                      ("dispensing.create", {"prescription": first["prescription_id"], "expected_version": 1,
                                             "kind": "partial"}),
                      ("dispensing.step", {"id": order["order_id"], "expected_version": order["version"],
                                           "step": "packaging", "action": "start"}),
                      (f"expected-next?patient_id={self.pid}", None),
                      (f"drug-timeline?patient={self.pid}&from=2027-01-01&to=2027-03-31", None)]
        for role in ("薬剤師A", "事務"):
            self.screens[role].server.allowed = {OTHER_ROOM}
            for op, body in operations:
                with self.subTest(role=role, op=op):
                    self.refused(role, op, body, error="project_not_allowed")
        # 対照: 範囲を戻せば同じ要求を事務も使える。拒否の理由は範囲だけ。訂正は版を進めるので最後にする。
        self.screens["事務"].server.allowed = {ROOM}
        for op, body in sorted(operations, key=lambda item: item[0] == "prescription.update"):
            with self.subTest(allowed_again=op):
                self.call("事務", op, body)
