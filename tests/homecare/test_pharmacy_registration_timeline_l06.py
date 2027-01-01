"""L06: 応答が届かず同じ要求を送り直しても、処方・調剤指図・訂正を重ねない（処方せんQRと訂正。完全合成）。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import homecare_api
import homecare_settings
import homecare_testkit as kit
from homecare_store import Conflict, transaction
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_timeline_cases as catalog

CODES = {"A": "690000001", "Z": "690000002"}
USAGE = "１日１回朝食後　服用"
STARTED = "2026-12-18"
TABLES = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_read_sources",
          "pharmacy_read_prescriptions", "pharmacy_dispensing_orders", "pharmacy_dispensing_events",
          "pharmacy_paper_prescriptions", "audit_events", "write_requests")
# 訂正で内容が変わってはならない、指図と原資料の行。
KEPT = ("pharmacy_dispensing_orders", "pharmacy_dispensing_events", "pharmacy_read_sources",
        "pharmacy_read_prescriptions", "pharmacy_paper_prescriptions")
REGISTERED_AUDIT = dict.fromkeys(("pharmacy.prescription.create", "pharmacy.prescription.confirm-periods",
                                  "pharmacy.dispensing.create", "pharmacy.dispensing.done"), 1)


def _paper_qr(lines):
    rows = ["JAHIS11", "1,1,9100001,13,合成医療法人 合成病院", "4,1,,内科", "5,,,合成 医師", "11,,合成 花子,",
            "12,2", "13,3300101", "22,L06INSURE", "23,L06POLICY,L06MEMBER,1,01", "51,5081217"]
    for rp, (key, row) in enumerate(lines.items(), 1):
        rows += [f"101,{rp},1,,{row['days']}", f"111,{rp},1,,{USAGE},1",
                 f"201,{rp},1,1,2,{CODES[key]},{row['name']}錠,{row['daily']},1,{row['unit']}"]
    return ("\r\n".join(rows) + "\r\n\x1a").encode("shift_jis")


class RegistrationRetryL06(unittest.TestCase):
    def setUp(self):
        self.case = catalog.replay("L06")
        master = {CODES[key]: {"name": row["name"] + "錠", "unit": row["unit"], "form_code": "1",
                               "generic_name": "合成成分" + key, "generic": False}
                  for key, row in self.case["lines"].items()}
        store = session.Store()
        for target, name, value in ((session, "STORE", store), (session, "_candidate_lookup", lambda *args: {}),
                                    (products, "_lookup", lambda codes: {c: master[c] for c in codes if c in master})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        connection = closing(kit.connect(Path(temp.name) / "l06.db"))
        self.db = connection.__enter__()
        self.addCleanup(connection.__exit__, None, None, None)
        admin = kit.first_staff(self.db)["staff_id"]
        # 管理者とは別の薬剤師を登録担当にして、記録に残る担当を取り違えないようにする。
        self.actor = kit.staff(self.db, admin, name="合成 登録薬剤師", codes=("pharmacy.pharmacist",))["staff_id"]
        self.patient = kit.patient(self.db, admin, birth_date="1955-01-01")["patient_id"]
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, admin, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成の理由", admin=True, resident=True)
        self.addCleanup(store.discard_staff, self.actor)
        self.audit_mark = self.db.execute("SELECT coalesce(max(rowid),0) FROM audit_events").fetchone()[0]

    def write(self, op, body):
        return homecare_api.write(
            self.db, "pharmacy/prescription." + op, {"actor": self.actor, **body}, registry=kit.REGISTRY,
            allowed=None, actor_context={"staff_id": self.actor, "resident": True, "auth_method": "session"})

    def read(self, route, **params):
        return homecare_api.read(
            self.db, "pharmacy/" + route, params, registry=kit.REGISTRY, allowed=None,
            actor_context={"staff_id": self.actor, "resident": True, "auth_method": "session"})["items"]

    def counts(self):
        return {table: self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLES}

    def audit(self):
        """準備より後の監査を種別ごとに数える。"""
        return dict(self.db.execute(
            "SELECT kind,count(*) FROM audit_events WHERE rowid>? GROUP BY kind", (self.audit_mark,)).fetchall())

    def rows(self):
        return {table: [dict(row) for row in self.db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in KEPT}

    def assert_lines_from_source(self, lines):
        """薬A・Zの明細を、登録の応答ではなく読取り元の合成値と比べる。"""
        self.assertEqual(
            [(line["drug_name"], line["drug_code"], line["dosage"]["amount"], line["dosage"]["unit"], line["days"],
              line["usage"], line["rp_no"], line["started_on"]) for line in lines],
            [(row["name"] + "錠", CODES[key], row["daily"], row["unit"], row["days"], USAGE, rp, STARTED)
             for rp, (key, row) in enumerate(self.case["lines"].items(), 1)])

    def reviewed_request(self):
        draft, = self.write("scan", {"patient_id": self.patient, "unreadable": 0,
                                     "symbols": [(_paper_qr(self.case["lines"]), None)]})["drafts"]
        values = {key: draft["record"][key]
                  for key in ("institution", "department", "prescriber", "issued_on", "lines")}
        values["patient_id"] = self.patient
        for line in values["lines"]:
            line["started_on"] = STARTED
        body = {"values": values, "confirm_periods": True,
                "read": {"id": draft["read_id"], "row_ids": [1, 2], "excluded": []}}
        digest = self.write("preview", {k: body[k] for k in ("values", "read")})["digest"]
        return {**body, "expected_digest": digest,
                "request_key": f"{int(time.time() * 1000)}-synthetic-l06-retry"}

    def register_and_lose_answer(self, request):
        def lose(read_id):
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(read_id, request["read"]["id"])
            self.assertEqual(self.counts()["write_requests"], 1)
            raise ConnectionError("synthetic_loss")

        with patch.object(session, "consume", lose), self.assertRaisesRegex(ConnectionError, "synthetic_loss"):
            self.write("create", request)

    def assert_registered_once(self, record):
        counts = self.counts()
        self.assertEqual({table: counts[table] for table in TABLES if table != "audit_events"}, {
            "pharmacy_prescriptions": self.case["expected"]["facts"]["registrations"],
            "pharmacy_prescription_lines": len(self.case["lines"]), "pharmacy_read_sources": 1,
            "pharmacy_read_prescriptions": 1, "pharmacy_dispensing_orders": 1, "pharmacy_dispensing_events": 1,
            "pharmacy_paper_prescriptions": 1, "write_requests": 1})
        saved, = self.read("prescriptions", patient=str(self.patient))
        self.assertEqual((saved["prescription_id"], saved["version"], saved["lines"]),
                         (record["prescription_id"], record["version"], record["lines"]))
        order, = self.read("dispensing.board")
        self.assertEqual((order["prescription_id"], order["step"]), (record["prescription_id"], "packaging"))
        event, = self.db.execute("SELECT actor_staff_id,step,action FROM pharmacy_dispensing_events")
        self.assertEqual(tuple(event), (self.actor, "input", "done"))
        rows = self.rows()
        paper, = rows["pharmacy_paper_prescriptions"]
        self.assertEqual((paper["prescription_id"], paper["patient_id"], paper["actor_staff_id"],
                          paper["basis"], paper["source_version"]),
                         (record["prescription_id"], self.patient, self.actor, "rx_original", "11"))
        link, = rows["pharmacy_read_prescriptions"]
        source, = rows["pharmacy_read_sources"]
        self.assertEqual((link["prescription_id"], link["read_source_id"], source["patient_id"]),
                         (record["prescription_id"], source["read_source_id"], self.patient))
        self.assertEqual(self.audit(), REGISTERED_AUDIT)
        self.assert_lines_from_source(saved["lines"])

    def test_paper_qr_retry_after_read_session_is_gone_writes_nothing(self):
        request = self.reviewed_request()
        self.register_and_lose_answer(request)
        session.STORE.discard_staff(self.actor)
        with self.assertRaisesRegex(ValueError, "scan_expired"):
            self.write("preview", {k: request[k] for k in ("values", "read")})
        counts, changes = self.counts(), self.db.total_changes

        answer = self.write("create", request)
        self.assertEqual(self.write("create", request), answer)
        record = answer["record"]
        self.assertEqual((record["entry_method"], record["version"], record["period_confirmed_by"]),
                         ("read", 2, self.actor))
        self.assert_registered_once(record)
        # 消えた読取りを新しいキーで送っても、別の処方にはしない。
        with self.assertRaisesRegex(ValueError, "scan_expired"):
            self.write("create", {**request, "request_key": request["request_key"] + "-new"})
        self.assertEqual((self.counts(), self.db.total_changes), (counts, changes))

    def test_memo_correction_resent_with_old_version_applies_once(self):
        record = self.write("create", self.reviewed_request())["record"]
        self.assert_registered_once(record)
        edit = {"id": record["prescription_id"], "expected_version": record["version"],
                "values": {"note": "合成の注記訂正"}}
        edit["expected_digest"] = self.write("preview", edit)["digest"]
        counts, rows = self.counts(), self.rows()
        order, = self.read("dispensing.board")
        self.write("update", edit)  # この応答は画面に届かなかったものとする。

        # メモだけの訂正では指図・イベント・原資料を書き換えない。ボードは処方の新しい版だけを映す。
        self.assertEqual(self.rows(), rows)
        corrected, = self.read("dispensing.board")
        self.assertEqual(corrected, {**order, "current_version": record["version"] + 1})
        self.assertEqual((corrected["status"], corrected["step"], corrected["stale"], corrected["changed"]),
                         ("open", "packaging", False, False))
        self.assertEqual(self.counts(), {**counts, "audit_events": counts["audit_events"] + 1})
        self.assertEqual(self.audit(), {**REGISTERED_AUDIT, "pharmacy.prescription.update": 1})
        counts, rows, changes = self.counts(), self.rows(), self.db.total_changes

        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.write("update", edit)
        saved, = self.read("prescriptions", patient=str(self.patient), id=str(record["prescription_id"]))
        self.assertEqual((saved["version"], saved["note"]), (record["version"] + 1, "合成の注記訂正"))
        self.assertEqual(saved["lines"], record["lines"])
        self.assert_lines_from_source(saved["lines"])
        self.assertEqual(self.read("dispensing.board"), [corrected])
        self.assertEqual((self.db.total_changes, self.counts(), self.rows()), (changes, counts, rows))


if __name__ == "__main__":
    unittest.main()
