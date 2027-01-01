"""#1735 結合回帰3。処方せんQR、後着の手帳、照会の一部反映、前回Doの再送を通す。すべて合成。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_api
import homecare_settings
import homecare_testkit as kit
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_origin_cases as origin
from scripts.development import check_pharmacy_qr as qr

ISSUED, DISPENSED, START = "2026-12-17", "2026-12-18", "2026-12-18"
END_28, END_21 = "2027-01-14", "2027-01-07"
NEXT = "2027-01-07"
PAIRS = [{"source_position": n, "prescription_position": n} for n in (1, 2)]
USAGE = "１日２回朝夕食後　服用"


def _symbols():
    """R09 の原本を2剤・28日にする。電子お薬手帳は同じ2剤を28日で渡した合成記録。"""
    (paper, _), (book, _) = qr.r09_scenario("correction_and_book")["symbols"]

    def edit(raw, old, new, added):
        text = raw.decode("cp932")
        assert text.count(old) == 1
        end = "\x1a" if text.endswith("\x1a") else ""  # 原本の終端記号より前に行を足す。
        body = text.replace(old, new).removesuffix(end).removesuffix("\r\n")
        return "\r\n".join([body, *added, end]).encode("cp932")

    return (edit(paper, "101,1,1,,14", "101,1,1,,28",
                 ["101,2,1,,28", f"111,2,1,,{USAGE},2", "201,2,1,1,2,690000002,合成薬B錠５ｍｇ,1,1,錠"]),
            edit(book, "10,日分", "28,日分",
                 ["201,2,合成薬B錠５ｍｇ,1,錠,2,690000002,1,,,", f"301,2,{USAGE},28,日分,1,1,,1"]))


class PaperInquiryRetry(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.enterContext(patch.object(products, "_lookup", origin.lookup))
        self.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        self.enterContext(patch.object(session, "STORE", session.Store()))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.db = kit.connect(self.path)
        self.addCleanup(self.db.close)
        self.actor = kit.first_staff(self.db)["staff_id"]
        self.pid = kit.patient(self.db, self.actor, name="合成 花子", birth_date="1955-01-01")["patient_id"]
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成の理由", admin=True, resident=True)
        self.serial = 0

    # 公開の書込みと読取り
    def context(self):
        return {"staff_id": self.actor, "resident": True, "auth_method": "session"}

    def write(self, op, body, *, db=None):
        return homecare_api.write(self.db if db is None else db, "pharmacy/" + op, {"actor": self.actor, **body},
                                  registry=kit.REGISTRY, allowed=None, actor_context=self.context())

    def read(self, route, **params):
        with closing(kit.connect(self.path)) as db:
            return homecare_api.read(db, "pharmacy/" + route, {"patient": str(self.pid), **params},
                                     registry=kit.REGISTRY, allowed=None, actor_context=self.context())

    def count(self, table):
        return self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def counts(self):
        return {name: self.count("pharmacy_" + name) for name in
                ("prescriptions", "dispensing_sources", "dispensing_orders", "inquiries")}

    def patient_version(self):
        return self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.pid,)).fetchone()[0]

    def key(self):
        self.serial += 1
        return f"{int(time.time() * 1000)}-synthetic-retry-{self.serial:04}"

    def scan(self, raw):
        result = self.write("prescription.scan", {"patient_id": self.pid, "unreadable": 0, "symbols": [(raw, None)]})
        self.assertEqual(len(result["drafts"]), 1, result)
        draft = result["drafts"][0]
        return draft

    def create_losing_the_response(self, body):
        """別の接続で保存できた直後に応答を失い、元の接続から同じ要求を送り直す。"""
        with closing(kit.connect(self.path)) as other:
            saved = self.write("prescription.create", body, db=other)["record"]
        counts, changes = self.counts(), self.db.total_changes
        replay = self.write("prescription.create", body)["record"]
        self.assertEqual(replay, saved)
        self.assertEqual((self.counts(), self.db.total_changes), (counts, changes))
        return saved

    def detail(self, rid):
        item, = self.read("prescriptions", id=str(rid))["items"]
        return item

    def days(self, rid):
        layers = self.detail(rid)["three_layer"]["layers"]
        return {name: [row["days"] for row in layers[name]["lines"]]
                for name in ("paper_origin", "registered", "dispensed") if layers[name].get("lines")}

    def dispensing(self):
        return self.read("dispensing-sources", id=str(self.source_id))["record"]

    def order(self, rid):
        order, = [row for row in pharmacy_api.read(self.db, "dispensing.board", {})["items"]
                  if row["prescription_id"] == rid]
        return pharmacy_api.read(self.db, "dispensing.order", {"id": order["order_id"]})["record"]

    def dispense(self, rid):
        """手帳が届く前に、調剤と監査を済ませて交付できる状態にする。"""
        auditor = kit.staff(self.db, self.actor, "合成 監査", ("pharmacy.pharmacist",))["staff_id"]
        checks = {key: {"staff_id": self.actor, "result": "done", "reason": ""}
                  for key in ("prescription", "drug", "packaging", "label", "patient")}
        order = self.order(rid)
        for _ in range(8):
            if order["ready"]:
                return order
            audit = order["step"] == "audit"
            body = {"id": order["order_id"], "expected_version": order["version"], "step": order["step"],
                    "action": "done", **({"checks": checks} if audit else {})}
            if audit:
                body["actor"] = auditor
                homecare_api.write(self.db, "pharmacy/dispensing.step", body, registry=kit.REGISTRY, allowed=None,
                                   actor_context={**self.context(), "staff_id": auditor})
            else:
                self.write("dispensing.step", body)
            order = self.order(rid)
        self.fail(order)

    def inquiry(self):
        item, = self.read("inquiries")["items"]
        return item

    def inquiry_step(self, op, **body):
        current = self.inquiry()
        return self.write("inquiry." + op, {"id": current["inquiry_id"],
                                            "expected_version": current["version"], **body})

    # 前回Do
    def do_body(self, source, *, issued, lines=None):
        values = {"patient_id": self.pid, "copied_from": source["prescription_id"], "issued_on": issued,
                  "institution": source["institution"], "department": source["department"],
                  "prescriber": source["prescriber"], "prescription_kind": "regular", "prep_groups": [], "mixes": [],
                  "lines": lines or [{k: v for k, v in row.items() if k in prescriptions.LINE_FIELDS
                                      and v not in (None, "") and k not in ("started_on", "ended_on")}
                                     for row in source["lines"]]}
        key = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                              (source["prescription_id"],)).fetchone()[0]
        return {"values": values, "expected_source_version": source["version"],
                "expected_previous_key": f"source:{key}"}

    def register_paper_and_book(self):
        paper, book = _symbols()
        draft = self.scan(paper)
        record = draft["record"]
        self.assertEqual(([row["days"] for row in record["lines"]], record["issued_on"]), ([28, 28], ISSUED))
        values = {k: record[k] for k in ("issued_on", "institution", "department", "prescriber", "lines")}
        values.update(patient_id=self.pid, prescription_kind="regular")  # 区分は人が選ぶ。
        for row in values["lines"]:  # 服用期間は原本にないため、人が入力する。
            row.update(started_on=START, ended_on=END_28)
        body = {"values": values, "expected_patient_version": self.patient_version(),
                "read": {"id": draft["read_id"], "row_ids": [1, 2], "excluded": []}}
        preview = self.write("prescription.preview", body)
        rx = self.create_losing_the_response({**body, "expected_digest": preview["digest"],
                                              "request_key": self.key()})
        self.assertEqual((rx["version"], rx["entry_method"]), (1, "read"))
        self.assertEqual(self.counts(), {"prescriptions": 1, "dispensing_sources": 0, "dispensing_orders": 1,
                                         "inquiries": 0})

        ready = self.dispense(rx["prescription_id"])
        late = self.scan(book)  # 手帳は処方の登録後に届く。
        self.assertEqual(late["dispensed_on"], DISPENSED)
        request = {"patient_id": self.pid, "expected_patient_version": self.patient_version(), "action": "link",
                   "read_id": late["read_id"], "prescription_id": rx["prescription_id"],
                   "prescription_version": 1, "pairs": PAIRS}
        shown = self.write("prescription.reconcile-preview", request)
        linked = self.write("prescription.reconcile", {**request, "request_key": self.key(),
                                                       "expected_digest": shown["digest"]})["record"]
        self.assertEqual((linked["state"], linked["prescription_version"]), ("linked", 1))
        self.source_id = linked["read_source_id"]
        self.assertEqual(self.days(rx["prescription_id"]),
                         {"paper_origin": [28, 28], "registered": [28, 28], "dispensed": [28, 28]})
        self.assertEqual(self.order(rx["prescription_id"]), ready)
        return self.detail(rx["prescription_id"])

    def test_answer_correction_partial_reflection_and_replayed_previous_do(self):
        rx = self.register_paper_and_book()
        rid, paper_origin = rx["prescription_id"], rx["paper_origin"]
        done_events = self.order(rid)["events"]

        self.write("inquiry.save", {"values": {
            "patient_id": self.pid, "prescription_id": rid, "kind": "inquiry", "category": "other",
            "target_drug": "合成先発錠５ｍｇ", "content": "合成の日数確認", "rationale": "合成の理由",
            "channel": "phone", "to_whom": "合成 医師"}})
        self.inquiry_step("send", sent_at="2026-12-19T09:00", prescription_version=1)
        self.assertEqual((self.inquiry()["status"], self.inquiry()["answered_at"]), ("sent", None))
        untouched = (self.detail(rid), self.dispensing(), self.order(rid))
        answer = {"answered_at": "2026-12-19T10:00", "answer_source": "合成 医師から電話"}
        self.inquiry_step("answer", answer="合成薬は14日分へ", **answer)
        with self.assertRaises(InvalidFields) as missing:
            self.inquiry_step("answer", answer="合成薬は21日分へ", **answer)
        self.assertEqual(missing.exception.fields, ["reason"])
        self.inquiry_step("answer", answer="合成薬は21日分へ", reason="合成の聞き違いを訂正", **answer)
        self.assertEqual((self.inquiry()["status"], self.inquiry()["answer"]), ("sent", "合成薬は21日分へ"))
        # 回答の記録と訂正だけでは、処方、手帳の対応、調剤作業を変えない。
        self.assertEqual((self.detail(rid)["version"], self.detail(rid)["lines"]),
                         (1, untouched[0]["lines"]))
        self.assertEqual((self.dispensing(), self.order(rid)), untouched[1:])
        self.assertEqual(self.days(rid)["registered"], [28, 28])

        lines = [{k: v for k, v in row.items() if k in prescriptions.LINE_FIELDS and v not in (None, "")}
                 for row in rx["lines"]]
        lines[0].update(days=21, ended_on=END_21)
        edit = {"id": rid, "expected_version": 1, "values": {
            "lines": lines, "prep_groups": [], "mixes": [], "paper_origin": paper_origin}}
        preview = self.write("prescription.preview", edit)
        self.assertTrue(preview["three_layer"]["recheck_dispensing"])
        revised = self.write("prescription.update", {**edit, "expected_digest": preview["digest"]})["record"]
        self.assertEqual((revised["version"], revised["paper_origin"]), (2, paper_origin))
        self.assertEqual([row["days"] for row in revised["lines"]], [21, 28])
        self.assertIsNone(revised["period_confirmed_at"])

        before = self.counts()
        resolve = {"status": "partial", "reflected_prescription_id": rid, "prescription_version": 2}
        with self.assertRaises(InvalidFields) as unscoped:
            self.inquiry_step("resolve", **resolve)
        self.assertEqual(unscoped.exception.fields, ["reflected_scope"])
        self.inquiry_step("resolve", reflected_scope="合成先発錠だけ21日分", **resolve)
        item = self.inquiry()
        self.assertEqual((item["status"], item["sent_prescription_version"], item["reflected_version"],
                          item["reflected_scope"]), ("partial", 1, 2, "合成先発錠だけ21日分"))
        self.assertEqual(self.counts(), before)

        def assert_old_link_stays_stale():
            self.assertEqual(self.days(rid), {"paper_origin": [28, 28], "registered": [21, 28]})
            source = self.dispensing()
            self.assertEqual((source["state"], source["versions"][0]["reason"]), ("stale", "prescription_changed"))
            old = source["versions"][1]
            self.assertEqual((old["state"], old["prescription_version"], old["pairs"]), ("linked", 1, PAIRS))
            self.assertEqual([(row["quantity"], row["quantity_unit"]) for row in source["lines"]], [(28, "日分")] * 2)  # 手帳の調剤は28日のまま。
            order = self.order(rid)
            self.assertTrue(order["stale"])
            self.assertFalse(order["ready"])
            self.assertEqual(order["events"], done_events)  # 作業の記録は残し、自動では復活させない。
            self.assertEqual(self.count("pharmacy_dispensing_sources"), 1)

        assert_old_link_stays_stale()

        confirmed = self.write("prescription.confirm-periods", {"id": rid, "expected_version": 2})["record"]
        self.assertIsNotNone(confirmed["period_confirmed_at"])
        assert_old_link_stays_stale()

        source = self.detail(rid)
        body = self.do_body(source, issued=NEXT)
        changes = self.db.total_changes
        plan = self.write("prescription.preview", {**body, "regular_starts": True})["regular_starts"]
        self.assertEqual(self.db.total_changes, changes)
        # 手帳は訂正前の版に結び付いたままなので両剤の交付内訳が未確認。A は一部反映の照会も残る。
        self.assertIsNone(plan["carryover"])
        self.assertEqual([(row["decision"], row["reasons"], row["previous_ended_on"]) for row in plan["lines"]],
                         [("reference_only", ["ambiguous_dispense_breakdown", "inquiry_pending"], END_21),
                          ("reference_only", ["ambiguous_dispense_breakdown"], END_28)])
        # B の自動案を画面の外から組み立てても、引継ぎの検査で拒む。
        window = {"started_on": "2027-01-15", "ended_on": "2027-02-11"}
        forced = {"patient_id": self.pid, "prescription_id": rid, "version": source["version"],
                  "source_key": body["expected_previous_key"], "targets": [
                      {"target": {"scope": "line", "number": 2}, "source": {"scope": "line", "number": 2},
                       "on": window["started_on"], "through": window["ended_on"],
                       "fields": ["started_on", "ended_on"], "manual": []}]}
        adopted = {**body["values"], "lines": [dict(row) for row in body["values"]["lines"]]}
        adopted["lines"][1].update(window)
        with self.assertRaises(InvalidFields) as refused:
            self.write("prescription.preview", {**body, "values": adopted, "carryover": forced})
        self.assertEqual(refused.exception.fields, ["carryover"])

        # 次の開始日は手で入力する。由来を manual と申告し、期間は確定しない。
        manual = [("2027-01-08", "2027-01-28"), ("2027-01-15", "2027-02-11")]
        for row, (start, end) in zip(body["values"]["lines"], manual, strict=True):
            row.update(started_on=start, ended_on=end)
        body.update(period_origins=[{"origin": "manual"}] * 2, expected_patient_version=self.patient_version(),
                    period_context={"generation": 1, "auto_used": False})
        shown = self.write("prescription.preview", body)
        self.assertEqual([row["origin"] for row in shown["period_review"]["periods"]], ["manual", "manual"])
        self.assertTrue(shown["period_review"]["can_register"])
        body.update(expected_digest=shown["digest"], expected_period_digest=shown["period_review"]["digest"],
                    request_key=self.key())
        before = self.counts()
        done = self.create_losing_the_response(body)
        self.assertEqual(self.counts(), {**before, "prescriptions": 2,
                                         "dispensing_orders": before["dispensing_orders"] + 1})
        nid = done["prescription_id"]

        # 再表示。前回Doは手入力の日付を保ち、紙の原指示と手帳の対応を引き継がない。
        again = self.detail(nid)
        self.assertEqual((again["version"], again["entry_method"], again["copied_from"]), (1, "copy", rid))
        self.assertIsNone(again["period_confirmed_at"])
        self.assertEqual([(row["days"], row["started_on"], row["ended_on"]) for row in again["lines"]],
                         [(21, *manual[0]), (28, *manual[1])])
        self.assertFalse(again.get("paper_origin"))
        self.assertFalse(again.get("has_linked_dispensing"))
        self.assertEqual({row["prescription_id"] for row in self.read("prescriptions")["items"]}, {rid, nid})
        assert_old_link_stays_stale()
        self.assertEqual(self.inquiry()["status"], "partial")

        # その次の前回Doでも、未確定の手入力期間から日付を自動で作らない。
        changes = self.db.total_changes
        later = self.write("prescription.preview", {**self.do_body(again, issued="2027-02-04"),
                                                    "regular_starts": True})["regular_starts"]
        self.assertIsNone(later["carryover"])
        self.assertEqual([(row["decision"], "period_unconfirmed" in row["reasons"]) for row in later["lines"]],
                         [("reference_only", True)] * 2)
        self.assertEqual((later["unconfirmed"]["eligible_rps"], later["unconfirmed"]["initial_filled_count"]), ([], 0))
        self.assertEqual(self.db.total_changes, changes)
