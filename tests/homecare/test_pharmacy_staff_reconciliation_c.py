"""#1735 C03・C04・L03 を、常駐版の職員セッション（事務・薬剤師）の公開APIで通す。すべて合成。

HTTPハンドラをソケットなしで呼ぶ。手帳QR・処方せんQRの画像解読だけを差し替え、実画面と認証基盤は通さない。
職員・患者・薬局設定の準備は非HTTP。担当範囲は職員ごとではなく、起動時の server.allowed。
"""
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_links
import homecare_testkit as kit
from homecare_store import transaction
import local_chat_homecare as hc
import local_chat_qr
import mcs_local_chat as chat
import pharmacy_copy
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
from techo_testkit import encode, example, oral_rp
from test_pharmacy_inquiry_source_order import DAY, NAMES, _key, _lookup, _paper_qr
from test_pharmacy_regular_history import _Routes

A = NAMES["690000001"]


class Screen(_Routes):
    def call(self, path, body=None, *, image=None):
        h = chat.ChatHandler.__new__(chat.ChatHandler)
        h.server, h.serve_peer = self.server, True
        h.path = "/api/hc/pharmacy/" + path
        h.headers = Message()
        raw = image if image is not None else json.dumps(body).encode() if body is not None else b""
        h.rfile = BytesIO(raw)
        kind = "application/octet-stream" if image is not None else "application/json"
        for key, value in (("Host", self.server.tailnet_host), ("Origin", "https://" + self.server.tailnet_host),
                           ("Content-Type", kind), ("Content-Length", str(len(raw))), (chat.IDENTITY, self.login),
                           ("Cookie", f"{hc.SESSION_COOKIE}={self.cookie}"), ("X-MCS-CSRF", self.csrf),
                           ("X-MCS-Patient", str(self.patient))):
            h.headers[key] = value
        replies = []
        h._send = lambda code, data=b"", *args, **kwargs: replies.append((code, data))
        if body is None and image is None:
            h.do_GET()
        else:
            h.do_POST()
        (code, data), = replies
        return code, json.loads(data) if data and data.startswith(b"{") else None


class StaffReconciliation(TestCase):
    def setUp(self):
        for target, name, value in ((products, "_lookup", _lookup), (session, "_candidate_lookup", lambda c, n: {}),
                                    (pharmacy_copy, "generic_resolver", lambda: None)):
            self.enterContext(patch.object(target, name, value))
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(session, "STORE", session.Store()))
        self.db = kit.connect(folder / "synthetic.db")
        self.addCleanup(self.db.close)
        boss = kit.first_staff(self.db, admin=True)["staff_id"]
        clerk = kit.staff(self.db, boss, name="合成 事務")["staff_id"]
        self.patient = kit.patient(self.db, boss, name="合成 花子", birth_date="1955-01-01")["patient_id"]
        homecare_links.link(self.db, self.patient, 11, actor=boss)
        homecare_api.write(self.db, "settings.update", {"actor": boss, "reason": "合成試験", "changes": [
            {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
            {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}]},
            registry=kit.REGISTRY, allowed=None,
            actor_context={"staff_id": boss, "auth_method": "session", "resident": True})
        self.boss = boss
        self.P, self.K = Screen(self.db, boss, self.patient), Screen(self.db, clerk, self.patient)
        for screen in (self.P, self.K):
            screen.actor = boss if screen is self.P else clerk
            screen.server.allowed = {11}
            screen.server.access_log_dir = folder / "access"

    # ---- 公開APIの呼出し ----
    def ok(self, screen, path, body=None, **kwargs):
        code, data = screen.call(path, body, **kwargs)
        self.assertEqual(code, 200, (path, data))
        return data

    def ledger(self):
        """全表の内容。職員セッションの利用時刻だけは、認証のたびに更新され得るので比べない。"""
        tables = [name for name, in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND (sql IS NULL OR sql NOT LIKE 'CREATE VIRTUAL%')")]
        rows = {name: [dict(row) for row in self.db.execute(f'SELECT * FROM "{name}"')] for name in tables}
        for row in rows["staff_sessions"]:
            del row["last_used_at"]
        return rows

    def denied(self, screen, path, body, error, code=400, **detail):
        """拒否された操作は、業務記録・監査・職員のどの表も変えない。"""
        before = self.ledger()
        self.assertEqual(screen.call(path, body), (code, {"error": error, **detail}), path)
        self.assertEqual(self.ledger(), before, path)

    def scan(self, raw):
        with patch.object(local_chat_qr, "extract", lambda image: ([local_chat_qr.Symbol(raw, None)], 0)):
            draft, = self.ok(self.K, "prescription.scan", image=b"\xff\xd8synthetic")["drafts"]
        return draft

    def book(self, days):
        return self.scan(encode(example(date="R090104")[:7] + oral_rp(1, name=A, days=days)))

    def register(self):
        """事務が原本を登録し、期間の確定だけを薬剤師が行う。"""
        draft = self.scan(_paper_qr())
        values = {key: draft["record"][key] for key in ("issued_on", "institution", "department", "prescriber")}
        values["patient_id"] = self.patient
        values["lines"] = [{**line, "started_on": DAY, "ended_on": "2027-01-31"} for line in draft["record"]["lines"]]
        body = {"values": values, "read": {"id": draft["read_id"], "row_ids": [1, 2], "excluded": []}}
        body["expected_digest"] = self.ok(self.K, "prescription.preview", body)["digest"]
        self.denied(self.K, "prescription.create", {**body, "request_key": _key(), "confirm_periods": True},
                    "pharmacist_required")
        rx = self.ok(self.K, "prescription.create", {**body, "request_key": _key()})["record"]
        target = {"id": rx["prescription_id"], "expected_version": rx["version"]}
        self.denied(self.K, "prescription.confirm-periods", target, "pharmacist_required")
        return self.ok(self.P, "prescription.confirm-periods", target)["record"]

    def count_stock(self):
        """手元の7日分（1日2錠で14錠）は、事務が数えて登録できる。"""
        return self.ok(self.K, "residual.save", {"values": {
            "patient_id": self.patient, "drug_name": A, "code_system": "mhlw_medicine", "drug_code": "690000001",
            "quantity": 14, "unit": "錠", "reuse": True, "storage": "合成", "appearance": "合成",
            "reason": "surplus"}})["record"]

    def use(self, item, rx, **over):
        return {"item_key": item["item_key"], "expected_version": item["version"],
                "prescription": rx["prescription_id"], "prescription_version": rx["version"],
                "days": 7, "line_no": 1, **over}

    def hold(self, days):
        body = {"patient_id": self.patient, "expected_patient_version": 1, "read_id": self.book(days)["read_id"],
                "action": "hold"}
        body["expected_digest"] = self.ok(self.K, "prescription.reconcile-preview", body)["digest"]
        return self.ok(self.K, "prescription.reconcile", {**body, "request_key": _key()})["record"]

    def link(self, held, rx):
        """手帳の対応付けは薬剤師だけ。事務は、薬剤師が確認した内容を引き継いでも確定できない。"""
        body = {"patient_id": self.patient, "expected_patient_version": 1, "action": "link",
                "read_source_id": held["read_source_id"], "expected_version": held["version"],
                "prescription_id": rx["prescription_id"], "prescription_version": rx["version"],
                "pairs": [{"source_position": 1, "prescription_position": 1},
                          {"prescription_position": 2, "unmatched_reason": "partial"}]}
        self.denied(self.K, "prescription.reconcile-preview", body, "pharmacist_required")
        digest = self.ok(self.P, "prescription.reconcile-preview", body)["digest"]
        saved = {**body, "expected_digest": digest, "request_key": _key()}
        self.denied(self.K, "prescription.reconcile", saved, "pharmacist_required")
        self.denied(self.K, "prescription.reconcile", {**saved, "actor": self.boss}, "actor_mismatch", 403)
        self.assertEqual(self.ok(self.P, "prescription.reconcile", saved)["record"]["state"], "linked")

    # ---- 読取り ----
    def views(self, rx):
        """事務と薬剤師に同じ根拠が返ることも確かめる。"""
        answers = []
        for screen in (self.P, self.K):
            common = f"?patient={self.patient}&actor={screen.actor}"
            answers.append((
                self.ok(screen, f"residuals{common}&part=evidence&prescription={rx['prescription_id']}"),
                self.ok(screen, f"prescriptions{common}&part=source-comparison"
                                f"&id={rx['prescription_id']}&version={rx['version']}")))
        self.assertEqual(answers[0], answers[1])
        return answers[0]

    def days(self, compared):
        return [{e["role"]: e["value"] for e in row["evidence"] if e["field"] == "days"}
                for row in compared["rows"]]

    def assert_not_delivered(self, evidence):
        basis = evidence["reconciliation"]["basis"]
        self.assertEqual(basis["explicit_deliveries"], [])
        self.assertIs(basis["receipt_confirmed"], False)
        self.assertIs(basis["intake_confirmed"], False)

    def test_c03_c04_seven_days_on_hand_is_used_once(self):
        rx = self.register()
        item = self.count_stock()
        self.denied(self.K, "residual.preview", self.use(item, rx), "pharmacist_required")
        self.denied(self.K, "residual.use", self.use(item, rx), "pharmacist_required")
        self.link(self.hold(21), rx)
        plan = self.ok(self.P, "residual.preview", self.use(item, rx))["plan"]
        self.assertEqual((plan["used_quantity"], plan["line_no"]), (14, 1))
        used = self.ok(self.P, "residual.use", self.use(item, rx))["record"]

        # C04: 同じ7日は、薬剤師でも二度使えない。事務は取り消せない。
        again = self.use(used, rx)
        self.denied(self.P, "residual.use", again, "residual_duplicate", 409)
        self.denied(self.K, "residual.use", again, "pharmacist_required")
        self.denied(self.K, "residual.cancel-use", {
            "item_key": item["item_key"], "expected_version": used["version"],
            "prescription": rx["prescription_id"], "reason": "合成"}, "pharmacist_required")
        first_evidence, first_compared = self.views(rx)

        # 同じ手帳QRの再読は登録済みと返り、保存に使う read_id を出さない。数えた量と使用記録も増えない。
        draft = self.book(21)
        self.assertEqual((draft["blocked"], draft["read_id"]), ("already_registered", None))
        evidence, compared = self.views(rx)
        self.assertEqual(evidence["counts"], first_evidence["counts"])
        self.assertEqual(compared, first_compared)
        count, = evidence["counts"]
        self.assertEqual((count["quantity"], count["remaining"], len(count["uses"])), (14, 0, 1))
        # C03: 原本28日、手元から使う7日、手帳の21日を別々に持つ。予定は28日のまま。
        # 交付量（disp_days）を渡す公開APIはなく、手帳の21日を交付確認とは扱わない。
        line, other = evidence["reconciliation"]["lines"]
        self.assertEqual((line["original_days"], line["active_days"], line["planned_days"], line["disp_days"]),
                         (28, 7, 28, None))
        self.assertEqual((other["active_days"], other["planned_days"]), (None, 28))
        record = evidence["reconciliation"]["basis"]["dispensing_records"][0]
        self.assertEqual((record["days"], record["receipt_confirmed"], record["intake_confirmed"]), (21, False, False))
        self.assertEqual(self.days(compared)[1], {"paper_qr": 28, "original": 28, "saved": 28, "proposal": 28})
        self.assertEqual({role: self.days(compared)[0][role]
                          for role in ("paper_qr", "original", "saved", "notebook_actual")},
                         {"paper_qr": 28, "original": 28, "saved": 28, "notebook_actual": 21})
        self.assert_not_delivered(evidence)

        # 担当範囲外では、薬剤師も事務も読めず書けない。
        for screen in (self.P, self.K):
            screen.server.allowed = {999}
            self.denied(screen, "residual.save", {"values": {
                "patient_id": self.patient, "drug_name": "合成薬Q", "quantity": 1, "unit": "錠"}},
                "project_not_allowed")
            self.denied(screen, "residual.use", again, "project_not_allowed")
            self.denied(screen, f"residuals?patient={self.patient}", None, "project_not_allowed")

    def test_l03_inquiry_correction_then_late_notebook(self):
        rx = self.register()
        item = self.count_stock()
        row = self.ok(self.K, "inquiry.save", {"values": {
            "patient_id": self.patient, "prescription_id": rx["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": A, "content": "合成", "rationale": "合成",
            "to_whom": "合成医", "channel": "phone"}})["record"]
        send = {"id": row["inquiry_id"], "expected_version": row["version"], "sent_at": DAY + "T09:00",
                "prescription_version": rx["version"]}
        self.denied(self.K, "inquiry.send", send, "pharmacist_required")
        row = self.ok(self.P, "inquiry.send", send)["record"]
        row = self.ok(self.K, "inquiry.answer", {
            "id": row["inquiry_id"], "expected_version": row["version"], "answered_at": DAY + "T10:00",
            "answer": "合成薬Aは21日", "answer_source": "合成医"})["record"]

        # 事務の訂正は通るが、照会の反映は薬剤師が確定するまで行われない。
        lines = [{key: line[key] for key in prescriptions.LINE_FIELDS if key in line} for line in rx["lines"]]
        lines[0].update(days=21, ended_on=None)
        target = {"id": rx["prescription_id"], "expected_version": rx["version"], "values": {
            **{key: rx[key] for key in ("issued_on", "institution", "department", "prescriber", "paper_origin")},
            "lines": lines, "prep_groups": [], "mixes": []}}
        target["expected_digest"] = self.ok(self.K, "prescription.preview", target)["digest"]
        new = self.ok(self.K, "prescription.update", target)["record"]
        evidence, _ = self.views(new)
        basis = evidence["reconciliation"]["basis"]
        self.assertEqual(basis["inquiries"]["undecided_count"], 1)
        self.assertEqual([line["applied_inquiry_id"] for line in basis["effective_after_inquiry"]["lines"]],
                         [None, None])
        resolve = {"id": row["inquiry_id"], "expected_version": row["version"], "status": "partial",
                   "reflected_prescription_id": rx["prescription_id"], "prescription_version": new["version"],
                   "reflected_scope": A}
        self.denied(self.K, "inquiry.resolve", resolve, "pharmacist_required")
        self.ok(self.P, "inquiry.resolve", resolve)

        # 原本の28日を書いた手帳QRが後から届く。
        self.link(self.hold(28), new)
        evidence, compared = self.views(new)
        count, = evidence["counts"]
        self.assertEqual((count["quantity"], count["remaining"], count["uses"]), (14, 14, []))
        self.assert_not_delivered(evidence)
        first, second = self.days(compared)
        self.assertEqual({role: first[role] for role in ("paper_qr", "original", "saved", "notebook_actual")},
                         {"paper_qr": 28, "original": 28, "saved": 21, "notebook_actual": 28})
        self.assertEqual(second, {"paper_qr": 28, "original": 28, "saved": 28, "proposal": 28})
        self.assertEqual([line["days"] for line in evidence["reconciliation"]["basis"]["dispensing_plan"]], [21, 28])

        # 訂正前の版と別の薬の行には使えず、現行版のAの行に一度だけ使える。
        self.denied(self.P, "residual.use", self.use(item, rx), "version_conflict", 409)
        self.denied(self.P, "residual.use", self.use(item, new, line_no=2), "invalid_fields", fields=["line_no"])
        used = self.ok(self.P, "residual.use", self.use(item, new))["record"]
        self.denied(self.P, "residual.use", self.use(used, new), "residual_duplicate", 409)
        evidence, compared = self.views(new)
        count, = evidence["counts"]
        self.assertEqual((count["quantity"], count["remaining"], len(count["uses"])), (14, 0, 1))
        # 手元の7日を使っても、21日からさらに引いて14日にはしない。期間の選択がないAだけを保留する。
        # 照会と残薬の記録は結び付けていないので、Aの行は「残薬の確認が必要」のまま。
        self.assertEqual([(line["original_days"], line["effective_days"], line["active_days"], line["planned_days"],
                           line["disp_days"], line["reasons"]) for line in evidence["reconciliation"]["lines"]],
                         # 手帳の28日分は減数前の量で比べられず、Bは手帳に行がないので交付の内訳がそろわない。
                         [(28, 21, 7, None, None, ["residual_item_unconfirmed", "delivery_incomparable"]),
                          (28, 28, None, 28, None, ["delivery_incomplete"])])
        a, b = evidence["reconciliation"]["lines"]
        self.assertEqual((a["course_decision"]["status"], a["started_on"], a["ended_on"]), ("review", None, None))
        self.assertNotIn("course_decision", b)
        first, second = self.days(compared)
        self.assertEqual({role: first[role] for role in ("paper_qr", "original", "saved", "notebook_actual")},
                         {"paper_qr": 28, "original": 28, "saved": 21, "notebook_actual": 28})
        self.assertEqual(second, {"paper_qr": 28, "original": 28, "saved": 28, "proposal": 28})
        basis = evidence["reconciliation"]["basis"]
        self.assertEqual([line["days"] for line in basis["dispensing_plan"]], [21, 28])
        self.assertEqual([record["days"] for record in basis["dispensing_records"]], [28, None])
        stored = prescriptions.prescription(self.db, new["prescription_id"])
        self.assertEqual([line["days"] for line in stored["lines"]], [21, 28])
        self.assert_not_delivered(evidence)

    def test_second_count_of_same_drug_and_out_of_scope(self):
        rx = self.register()
        item = self.count_stock()
        used = self.ok(self.P, "residual.use", self.use(item, rx))["record"]
        # 数え直しとして同じ薬の2件目は登録できる。同じ処方への使用は、薬剤師でも重ねられない。
        second = self.count_stock()
        self.assertNotEqual(second["item_key"], item["item_key"])
        for op in ("residual.preview", "residual.use"):
            self.denied(self.P, op, self.use(second, rx), "residual_duplicate", 409)
            self.denied(self.K, op, self.use(second, rx), "pharmacist_required")
        evidence, _ = self.views(rx)
        self.assertEqual([(count["item_key"], count["remaining"], len(count["uses"])) for count in evidence["counts"]],
                         [(item["item_key"], 0, 1), (second["item_key"], 14, 0)])
        # 数えた時刻がなく順序が分からないので、台帳上の残りは示しても、どちらも使える量にはしない。
        for count in evidence["counts"]:
            self.assertIsNone(count["available_quantity"])
            self.assertIn("count_order", count["reasons"])
        self.assertEqual([line["active_days"] for line in evidence["reconciliation"]["lines"]], [7, None])

        # 担当範囲外の患者の残薬は、担当範囲内の処方にも使えない。
        other = kit.patient(self.db, self.boss, name="合成 次郎", birth_date="1950-01-01")["patient_id"]
        homecare_links.link(self.db, other, 12, actor=self.boss)
        self.P.server.allowed = {11, 12}
        theirs = self.ok(self.P, "residual.save", {"values": {
            "patient_id": other, "drug_name": A, "code_system": "mhlw_medicine", "drug_code": "690000001",
            "quantity": 14, "unit": "錠", "reuse": True}})["record"]
        self.P.server.allowed = {11}
        for op in ("residual.preview", "residual.use"):
            self.denied(self.P, op, self.use(theirs, rx), "project_not_allowed")
        self.denied(self.P, f"residuals?patient={other}", None, "project_not_allowed")

        # 範囲から外れた後は、試算・取消・根拠と原本比較の参照も拒否する。
        self.P.server.allowed = {999}
        common = f"?patient={self.patient}&actor={self.boss}"
        for path, body in (
                ("residual.preview", self.use(second, rx)),
                ("residual.cancel-use", {"item_key": item["item_key"], "expected_version": used["version"],
                                         "prescription": rx["prescription_id"], "reason": "合成"}),
                (f"residuals{common}&part=evidence&prescription={rx['prescription_id']}", None),
                (f"prescriptions{common}&part=source-comparison&id={rx['prescription_id']}"
                 f"&version={rx['version']}", None)):
            self.denied(self.P, path, body, "project_not_allowed")

    def test_ledger_ignores_only_the_session_use_time(self):
        rx = self.register()
        item = self.count_stock()
        for stale in (None, 0):  # どちらも、次の要求で利用時刻が書き換わる条件。
            with transaction(self.db):
                self.db.execute("UPDATE staff_sessions SET last_used_at=?", (stale,))
            self.denied(self.K, "residual.use", self.use(item, rx), "pharmacist_required")
            times = sorted((row[0] for row in self.db.execute("SELECT last_used_at FROM staff_sessions")), key=str)
            self.assertNotEqual(times, [stale, stale])
        # 監査は追記専用なので、1行増える場合を確かめる。
        audit = ",".join(row["name"] for row in self.db.execute("PRAGMA table_info(audit_events)") if not row["pk"])
        for change in ("UPDATE staff_sessions SET expires_at=expires_at+1", "UPDATE staff SET name=name||'x'",
                       f"INSERT INTO audit_events({audit}) SELECT {audit} FROM audit_events LIMIT 1",
                       "UPDATE pharmacy_residual_items SET note='x'"):
            before = self.ledger()
            with transaction(self.db):
                self.db.execute(change)
            self.assertNotEqual(self.ledger(), before, change)
