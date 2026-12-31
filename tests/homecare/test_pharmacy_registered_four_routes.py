"""#1793 A 同じ履歴から、処方せんQR・電子お薬手帳QR・前回Do・手入力を実際に登録して比べる。すべて合成。

経路ごとに別の合成DBへ、同じ前々回・前回と他施設の臨時を入れる。QRは中身の合成文字列を
実際の読取り操作へ渡す（画像からのコードの解読は検証していない）。
"""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_settings
from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_copy
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
from techo_testkit import encode
from test_pharmacy_medication_changes import _World, _drug

ROUTES = ("paper_qr", "techo_qr", "previous_do", "manual")
ISSUED, DISPENSED = "2026-12-29", "2026-12-30"
TERM = ("2026-12-29", "2027-01-25")  # 前回(12-01から28日分)の翌日から28日分
FOLLOWING = ("2027-01-26", "2027-02-22")
ITEMS = {f"69000000{n}": {"name": "合成薬" + key, "unit": "錠", "form_code": "1",
                          "generic_name": "合成成分" + key, "generic": False}
         for n, key in enumerate("ABC", 1)}
USAGE = "１日１回朝食後　服用"

# 院外処方箋と手帳に書く薬は A 1錠・B 2錠、各28日分。臨時の C はどちらにも書かない。
PAPER_QR = ("\r\n".join([
    "JAHIS11", "1,1,9100003,13,合成診療所", "4,1,,合成内科", "5,,,合成 医師", "11,,合成 花子,", "12,2",
    "13,3300101", "22,99989898", "23,TESTPOLICY,TESTID,1,01", "51,5081229",
    "101,1,1,,28", f"111,1,1,,{USAGE},1", "201,1,1,1,2,690000001,,1,1,錠", "201,1,2,1,2,690000002,,2,1,錠",
]) + "\r\n\x1a").encode("shift_jis")
TECHO_QR = encode([
    "JAHISTC08,1", "1,合成 花子,2,S300101,100-0000,合成県合成市一丁目,000-0000-0000,,,,ゴウセイ ハナコ",
    "5,R081230,1", "11,合成薬局 本店,13,4,9000001,,,,1", "15,合成 薬剤師,,1", "51,合成診療所,13,1,9100003,1",
    "55,合成 医師,合成内科,1", "201,1,合成薬A,1,錠,2,690000001,1,,,", "201,1,合成薬B,2,錠,2,690000002,1,,,",
    f"301,1,{USAGE},28,日分,1,1,,1",
])


def _row(key, rp=1, **extra):
    """履歴と手入力の行。用法の根拠を読取りとそろえ、服用時点は画面の既定どおり指定しない（用法コードから分かる）。"""
    row = _drug(key, rp, usage=USAGE, code="1011000400000000", **extra)
    del row["timings"]
    return row


def _facts(lines):
    return [(line["drug_code"], line["dosage"]["amount"], line["dosage"]["unit"], line["days"]) for line in lines]


class RegisteredFourRoutes(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch.object(products, "_lookup",
                                       lambda codes: {c: ITEMS[c] for c in codes if c in ITEMS}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", lambda: None))
        self.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        self.enterContext(patch.object(session, "STORE", session.Store()))

    def world(self):
        """経路ごとに新しいDB。前々回(Aは2錠)、前回(Aは1錠)、他施設の臨時(C)の順に登録する。"""
        folder = self.enterContext(TemporaryDirectory())
        db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor, birth_date="1955-01-01")["patient_id"]
        with transaction(db):
            homecare_settings.update_tx(db, REGISTRY, actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0},
            ], reason="合成試験", admin=True, resident=True)
        self.addCleanup(self.stop_reading, actor)
        w = _World(db, staff_and_patient=(actor, pid))
        history = {}
        for name, issued, start, end, amount in (("before_last", "2026-11-03", "2026-11-03", "2026-11-30", "2"),
                                                 ("last", "2026-12-01", "2026-12-01", "2026-12-28", "1")):
            saved = w.create(issued, [_row("A", amount=amount, started_on=start, ended_on=end),
                                      _row("B", amount="2", started_on=start, ended_on=end)])
            history[name] = self.confirm(w, saved)
        history["temporary"] = w.create("2026-12-10", [_row("C", days=3, started_on="2026-12-10",
                                                             ended_on="2026-12-12")],
                                        kind="temporary", institution="合成別院")
        return w, history

    def stop_reading(self, actor):
        session.STORE.discard_staff(actor)
        if timer := session.STORE._timer:
            timer.cancel()
            timer.join()

    def confirm(self, w, rx):
        return w.write("prescription.confirm-periods",
                       {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def patient_version(self, w):
        return w.db.execute("SELECT version FROM patients WHERE patient_id=?", (w.pid,)).fetchone()[0]

    def draft(self, w, history, route):
        """登録する入力と、経路ごとの確認操作に添える項目。日付はまだ入れない。"""
        if route == "manual":
            values = w.values(ISSUED, [_row("A"), _row("B", amount="2")])
            return values, {"read_carryover": self.carryover_request(history["last"], route)}
        if route == "previous_do":
            offered = w.read(previous="1")["previous"]
            source, = (rx for rx in offered if rx["institution"] == "合成診療所")
            # 同じ処方元の最新は前回。他施設の臨時は別の処方元として並び、混ざらない。
            self.assertEqual(source["prescription_id"], history["last"]["prescription_id"])
            lines = [{k: v for k, v in line.items()
                      if k in prescriptions.LINE_FIELDS and k not in ("started_on", "ended_on") and v is not None}
                     for line in w.read(id=source["prescription_id"])["items"][0]["lines"]]
            values = w.values(ISSUED, lines, copied_from=source["prescription_id"])
            return values, {"expected_source_version": source["version"],
                            "expected_previous_key": f"source:{source['effective_source_id']}"}
        raw = PAPER_QR if route == "paper_qr" else TECHO_QR
        draft, = w.write("prescription.scan", {"patient_id": w.pid, "unreadable": 0,
                                               "symbols": [(raw, None)]})["drafts"]
        self.assertIsNone(draft["blocked"])
        values = {k: draft["record"][k] for k in prescriptions.FIELDS if k in draft["record"]}
        # どちらのQRにも処方の区分はなく、手帳には交付日もないので、人が入力する。
        values.update(patient_id=w.pid, issued_on=ISSUED, prescription_kind="regular")
        body = {"read": {"id": draft["read_id"], "row_ids": [1, 2]},
                "read_carryover": self.carryover_request(history["last"], route)}
        if route == "techo_qr":
            self.assertEqual((draft["dispensed_on"], draft["record"]["issued_on"]), (DISPENSED, ""))
            body["dispensing_link"] = {"read_id": draft["read_id"],
                                       "pairs": [{"source_position": i, "prescription_position": i} for i in (1, 2)]}
            body["expected_patient_version"] = self.patient_version(w)
        else:
            self.assertEqual(draft["record"]["issued_on"], ISSUED)
        return values, body

    def carryover_request(self, previous, route):
        return {"entry_route": route, "previous": {k: previous[k] for k in ("prescription_id", "version")}}

    def register(self, route):
        """提示された前回の翌日からの日付を人が採用し、確認してから登録する。"""
        w, history = self.world()
        values, body = self.draft(w, history, route)
        self.assertEqual(_facts(values["lines"]), _facts(history["last"]["lines"]), route)
        self.assertEqual([(line.get("started_on"), line.get("ended_on")) for line in values["lines"]],
                         [(None, None)] * 2, "読取りや転写だけで期間は入らない")
        shown = w.write("prescription.preview", dict(body, values=values, regular_starts=True))
        plan = shown["regular_starts"]["carryover"]
        self.assertIsNotNone(plan, (route, shown["regular_starts"]))
        self.assertEqual(plan["prescription_id"], history["last"]["prescription_id"])
        self.assertEqual([(t["target"]["number"], t["on"], t["through"]) for t in plan["targets"]],
                         [(1, *TERM), (2, *TERM)])
        for line in values["lines"]:
            line.update(started_on=TERM[0], ended_on=TERM[1])
        if "read_carryover" in body:
            body["read_carryover"].update(adopted={}, candidate_digest=shown["read_carryover"]["candidate_digest"])
        body.update(values=values, carryover=plan, expected_patient_version=self.patient_version(w),
                    period_context={"generation": 1, "auto_used": True}, period_origins=[{"origin": "auto"}] * 2)
        reviewed = w.write("prescription.preview", body)
        request = w.request(**body, expected_period_digest=reviewed["period_review"]["digest"])
        result = w.write("prescription.create", request)
        return w, history, result["record"]

    def rows(self, w, sql, *args):
        return [tuple(row) for row in w.db.execute(sql, args)]

    def assert_audited_periods(self, w, rx, previous):
        """登録の監査から、各行の期間が前回のどの版・どの行から自動で入ったかを確かめる。"""
        (raw,), = self.rows(w, "SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                               "AND entity_id=?", rx["prescription_id"])
        periods = json.loads(raw)["period_origins"]
        self.assertEqual([(p["rp_no"], p["origin"], p["started_on"], p["ended_on"], p["previous_end"])
                          for p in periods], [(1, "auto", *TERM, "2026-12-28")] * 2)
        keys = ("previous_prescription_id", "previous_version", "previous_position", "previous_started_on",
                "previous_ended_on", "previous_days", "current_days")
        self.assertEqual([tuple(p["basis"][key] for key in keys) for p in periods],
                         [(previous["prescription_id"], previous["version"], position,
                           "2026-12-01", "2026-12-28", 28, 28) for position in (1, 2)])

    def test_equal_evidence_registers_equal_doses_and_periods_with_separate_provenance(self):
        saved = {}
        for route in ROUTES:
            with self.subTest(route=route):
                w, history, rx = self.register(route)
                key = rx["prescription_id"]
                saved[route] = [(*fact, line["timings"], line["started_on"], line["ended_on"])
                                for fact, line in zip(_facts(rx["lines"]), rx["lines"], strict=True)]
                self.assertEqual(rx["issued_on"], ISSUED)
                self.assertEqual([(line["rp_no"], line["usage"]) for line in rx["lines"]], [(1, USAGE)] * 2)
                self.assert_audited_periods(w, rx, history["last"])
                # 臨時のCは転写されず、元の履歴も変わらない。
                self.assertNotIn("690000003", [line["drug_code"] for line in rx["lines"]])
                for name, rx_before in history.items():
                    self.assertEqual(prescriptions.prescription(w.db, rx_before["prescription_id"])["version"],
                                     rx_before["version"], name)
                # 登録方法
                self.assertEqual(rx["entry_method"], {"paper_qr": "read", "techo_qr": "read",
                                                      "previous_do": "copy", "manual": "manual"}[route])
                self.assertEqual(rx.get("copied_from"),
                                 history["last"]["prescription_id"] if route == "previous_do" else None)
                self.assertEqual(rx.get("read_source_kind"), {"paper_qr": "rx", "techo_qr": "techo"}.get(route))
                # 処方せん原本の記録
                self.assertEqual(
                    self.rows(w, "SELECT prescription_id,version,basis FROM pharmacy_paper_prescriptions"),
                    [(key, 1, "rx_original")] if route == "paper_qr" else [])
                # 手帳の調剤記録
                self.assertEqual(
                    self.rows(w, "SELECT dispensed_on,state FROM pharmacy_dispensing_sources"),
                    [(DISPENSED, "linked")] if route == "techo_qr" else [])
                self.assertEqual(rx.get("dispensed_on"), DISPENSED if route == "techo_qr" else None)
        expected = [("690000001", "1", "錠", 28, [], *TERM),
                    ("690000002", "2", "錠", 28, [], *TERM)]
        self.assertEqual(saved, {route: expected for route in ROUTES})

    def test_only_a_paper_based_previous_does_not_fill_the_next_dates(self):
        for route in ROUTES:
            with self.subTest(route=route):
                w, _history, rx = self.register(route)
                current = self.confirm(w, rx)
                values = w.values("2027-01-20", [_row("A"), _row("B", amount="2"), _row("C", 2, days=3)])
                # 次回は手入力で、今回登録した処方を前回として照合する。
                shown = w.write("prescription.preview", {"values": values, "regular_starts": True,
                                                         "read_carryover": self.carryover_request(current, "manual")})
                plan = shown["regular_starts"]["carryover"]
                if route == "paper_qr":
                    self.assertIsNone(plan)
                    self.assertEqual([line["reference_started_on"] for line in shown["regular_starts"]["lines"][:2]],
                                     [FOLLOWING[0]] * 2)
                else:
                    self.assertEqual(plan["prescription_id"], current["prescription_id"])
                    # 臨時だったCには、次回の日付も自動で入らない。
                    self.assertEqual([(t["target"]["number"], t["on"], t["through"]) for t in plan["targets"]],
                                     [(1, *FOLLOWING), (2, *FOLLOWING)])
                self.assertEqual([line.get("started_on") for line in values["lines"]], [None] * 3)
