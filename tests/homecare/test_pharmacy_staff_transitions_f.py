"""#1735 F01〜F06 を常駐版の職員セッションで通す。薬剤師2人と事務の対照。すべて合成。

実際の操作は ChatHandler の do_GET・do_POST を通す（ログインの見出し、Cookie のセッション解決、
CSRF、本文の actor の照合、振り分け）。ソケット、TLS、接続元の確認、パスキー、画面は通さない。
職員・患者・ログイン・セッションの用意だけは台帳の関数で行う。
"""
import io
import json
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

import homecare_links
import homecare_sessions
from homecare_store import transaction
import homecare_testkit as kit
import local_chat_homecare as hc
import mcs_local_chat as chat
import mcs_util
import pharmacy_copy
import pharmacy_rx_products
from rx_testkit import line
from rx_timeline_cases import replay
from test_pharmacy_medication_changes import _World

HOST = "unit.test.ts.net"
CSRF = "synthetic-launch-secret"
THROUGH = "2027-01-28"
TABLES = ("audit_events", "pharmacy_prescriptions", "pharmacy_dispensing_orders", "pharmacy_discharge_entries",
          "pharmacy_home_observations", "pharmacy_residual_items", "pharmacy_residual_uses", "patient_absences",
          "patient_residencies", "facilities", "visits")


class Staff(_World):
    """1人の職員の画面。書込みも読取りも常駐版の要求として送る。"""

    def __init__(self, case, staff_id, patient):
        super().__init__(case.db, staff_and_patient=(staff_id, patient))
        self.case, self.login = case, f"staff{staff_id}@example.invalid"
        case.db.execute("UPDATE staff SET tailscale_login=? WHERE staff_id=?", (self.login, staff_id))
        case.db.commit()
        self.sign_in()

    def sign_in(self):
        with transaction(self.db):
            self.cookie = homecare_sessions.create_session(self.db, self.actor, self.login)

    def send(self, method, route, query="", body=None, *, csrf=None):
        handler = chat.ChatHandler.__new__(chat.ChatHandler)
        handler.server, handler.serve_peer, handler.command = self.case.server, True, method
        handler.path = f"/api/hc/{route}" + (f"?{query}" if query else "")
        data = b"" if body is None else json.dumps(body).encode()
        handler.rfile = io.BytesIO(data)
        handler.headers = Message()
        headers = {"Host": HOST, chat.IDENTITY: self.login, "Cookie": f"{hc.SESSION_COOKIE}={self.cookie}"}
        if method == "POST":
            user = homecare_sessions.resolve(self.db, self.cookie, self.login)
            headers |= {"Origin": "https://" + HOST, "Content-Type": "application/json",
                        "Content-Length": str(len(data)),
                        "X-MCS-CSRF": csrf or (user and hc.browser_csrf(CSRF, self.cookie, user)) or "signed-out"}
        for name, value in headers.items():
            handler.headers[name] = value
        answers = []
        handler._send = lambda status, data=b"", mime=None, headers=(): answers.append(
            (status, json.loads(data) if data[:1] == b"{" else None, headers))
        handler._json = lambda status, payload, headers=(), **kwargs: answers.append((status, payload, headers))
        handler._error = lambda status, code: answers.append((status, {"error": code}, ()))
        getattr(handler, "do_" + method)()
        (status, payload, headers), = answers
        # 画面の再読込（refresh）と再サインイン（required）を分ける応答の見出し。
        self.session_header = dict(headers).get("X-MCS-Session")
        return status, payload

    def post(self, route, body, **options):
        status, payload = self.send("POST", route, body={"actor": self.actor, **body}, **options)
        self.case.assertEqual(status, 200, (route, payload))
        return payload

    def write(self, op, body, **_):
        return self.post("pharmacy/" + op, body)

    def record(self, route, values, **body):
        return self.post(route, {"values": values, **body})["record"]


class ResidentStaffTransitions(TestCase):
    def setUp(self):
        self.enterContext(patch.object(mcs_util, "load_config", return_value={}))
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = kit.connect(folder / "resident.db")
        self.addCleanup(self.db.close)
        first, self.patient = kit.staff_and_patient(self.db)
        second = kit.staff(self.db, first, name="合成 交代薬剤師", qualifications=["pharmacy.pharmacist"])["staff_id"]
        clerk = kit.staff(self.db, first, name="合成 事務", qualifications=["core.clerk"])["staff_id"]
        self.other = kit.patient(self.db, first)["patient_id"]
        for patient, project in ((self.patient, 11), (self.other, 22)):
            homecare_links.link(self.db, patient, project, actor=first)
        self.server = SimpleNamespace(
            tailnet_host=HOST, https_identity=None, server_port=8443, csrf=CSRF, homecare=str(folder / "resident.db"),
            homecare_registry=kit.REGISTRY, allowed=None, snapshot=folder / "unused", route_settings=None,
            access_log_dir=folder / "access", read_only=False, viewer_login=None,
            denials=SimpleNamespace(due=lambda *args, **kwargs: False))
        self.pharmacist, self.successor, self.clerk = (Staff(self, who, self.patient) for who in (first, second, clerk))

    # ---- 共通の操作 ----

    def rows(self):
        return {name: self.db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in TABLES}

    def refused(self, staff, route, body, status, code, **options):
        """拒否された要求で、業務データと監査が書かれていないことを確かめる。

        数える表の件数と、他の接続の確定を示す data_version を比べる。セッションの最終利用時刻などは、
        この確認が保証する範囲に含めない。
        """
        before = self.db.execute("PRAGMA data_version").fetchone()[0], self.rows()
        got, payload = staff.send("POST", route, body={"actor": staff.actor, **body}, **options)
        self.assertEqual((got, (payload or {}).get("error")), (status, code), (route, payload))
        self.assertEqual((self.db.execute("PRAGMA data_version").fetchone()[0], self.rows()), before, route)

    def lines(self, ident):
        case = replay(ident)
        previous = case["previous"]
        present = [row for key, row in case["lines"].items() if key not in previous.get("absent", ())]
        return case, [line(row["name"], n, drug_code=f"6900000{n:02}", amount=row["daily"], days=row["days"],
                           timings=row["timings"], started_on=previous["started_on"], ended_on=previous["ended_on"])
                      for n, row in enumerate(present, 1)]

    def register(self, drugs, *, day="2027-01-01", **fields):
        """事務が受付内容を登録し、期間の確定だけは薬剤師が行う。"""
        rx = self.clerk.create(day, drugs, **fields)
        body = {"id": rx["prescription_id"], "expected_version": rx["version"]}
        self.refused(self.clerk, "pharmacy/prescription.confirm-periods", body, 400, "pharmacist_required")
        return self.pharmacist.write("prescription.confirm-periods", body)["record"]

    def scenario(self, ident, **fields):
        case, drugs = self.lines(ident)
        previous = case["previous"]
        return case, self.register(drugs, day=previous["issued_on"], **fields)

    def read(self, staff, rx, **fields):
        params = {"part": "care-transitions", "patient": self.patient, "prescription": rx["prescription_id"],
                  "version": rx["version"], "through": THROUGH, **fields}
        before = self.db.execute("PRAGMA data_version").fetchone()[0]
        status, payload = staff.send("GET", "pharmacy/discharge", urlencode(params))
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.db.execute("PRAGMA data_version").fetchone()[0], before)
        return payload

    def discharge_record(self):
        """事務と薬剤師が同じ退院時の薬の記録（1行）と、未確認の件数を読む。"""
        query = urlencode({"patient": self.patient})
        status, result = self.clerk.send("GET", "pharmacy/discharge", query)
        self.assertEqual((status, result), self.pharmacist.send("GET", "pharmacy/discharge", query))
        self.assertEqual(status, 200, result)
        row, = [item for item in result["items"] if item["transition_id"]]
        record = {"root_id": row["original_id"] or row["entry_id"], "version": row["version"]}
        return {**row, "record": {**row, **record}}, result["counts"]["pending"]

    def items(self, rx, reason=None, **fields):
        """事務と薬剤師が同じ確認候補を読む。"""
        result = self.read(self.clerk, rx, **fields)
        self.assertEqual(result, self.read(self.pharmacist, rx, **fields))
        return [item for item in result["items"] if reason is None or reason in item["reasons"]]

    def header(self, staff, previous=None, **values):
        return staff.record("pharmacy/discharge.save",
                            {"patient_id": self.patient, "hospital": "合成病院", **values},
                            root=previous and previous["root_id"],
                            expected_version=previous["version"] if previous else 0)

    def medicine_body(self, header, rx, position=1, previous=None, state="unchecked", **values):
        return {"values": {"patient_id": self.patient, "drug": "合成薬（原記録のみ）", "state": state,
                           "transition_id": header["root_id"], "transition_version": header["version"],
                           "prescription_id": rx["prescription_id"], "prescription_version": rx["version"],
                           "position": position, **values},
                "root": previous and previous["root_id"],
                "expected_version": previous["version"] if previous else 0}

    def confirmation(self, **values):
        return {"state": "confirmed", "instruction": "合成指示", "used": "未使用", "use_source": "本人",
                "evidence": "合成資料", "observed": "合成現物", "observed_source": "職員", **values}

    def absence(self, staff, start, kind="hospital", end=None):
        return staff.record("absence.start", {"patient_id": self.patient, "kind": kind, "started_on": start,
                                              "ended_on": end, "note": "合成非公開メモ"})

    def visit(self):
        """事務が薬剤師の訪問を予定する。"""
        return self.clerk.record("visit.create", {"patient_id": self.patient, "staff_id": self.pharmacist.actor,
                                                  "kind": "pharmacy.home_visit", "visit_date": "2027-01-04"})

    def observation_body(self, staff, visit, rx, *, previous=None, cancelled=False, **fields):
        status, payload = staff.send("GET", "pharmacy/home-observations", urlencode({"patient": self.patient}))
        self.assertEqual(status, 200, payload)
        targets = [{key: target[key] for key in ("prescription_id", "prescription_version", "position", "digest")}
                   for target in payload["targets"]
                   if target["prescription_id"] == rx["prescription_id"] and target["position"] == 1]
        values = {"patient_id": self.patient, "visit_id": visit["visit_id"], "visit_version": visit["version"]}
        body = {"values": values, "expected_version": 0,
                "request_key": f"{int(time.time() * 1000)}-synthetic-observation-{time.monotonic_ns()}"}
        if previous:
            body.update(expected_version=previous["version"], supersedes=previous["observation_id"], reason="合成訂正")
        if cancelled:
            body["cancelled"] = True
        else:
            values.update({"source": "facility", "place": "合成施設の旧包", "place_kind": "bag", "result": "set",
                           "timing": "morning", "precision": "day", "observed_at": "2027-01-04",
                           "starts_on": "2027-01-04", "ends_on": "2027-01-04", "targets": targets, **fields})
        return body

    def no_residual_use(self):
        self.assertEqual(self.rows()["pharmacy_residual_uses"], 0)

    # ---- F01〜F06 ----

    def test_f01_admission_recorded_by_the_clerk_stays_unconfirmed_until_a_pharmacist_judges(self):
        case, rx = self.scenario("F01")
        event, = case["events"]
        affected, = (list(case["lines"]).index(key) + 1 for key in event["lines"])
        untouched, = (list(case["lines"]).index(key) + 1 for key in case["expected"]["untouched"])
        header = self.header(self.clerk)
        brought = f"持参{event['detail']['brought']}錠"
        saved = self.clerk.post("pharmacy/discharge.save",
                                self.medicine_body(header, rx, affected, before=brought))["record"]
        known, = self.items(rx)
        self.assertIn("use_unknown", known["reasons"])
        self.assertEqual((known["positions"], known["hold"]), ([affected], True))
        stay = self.absence(self.clerk, event["effective"][:10])
        open_stay, = self.items(rx, "open_end", position=affected)
        self.assertEqual((open_stay["ends_on"], open_stay["hold"]), (None, True))
        uncertain, = self.items(rx, position=untouched)
        self.assertEqual((uncertain["scope"], uncertain["hold"]), ("unknown", True))
        judgement = self.medicine_body(header, rx, affected, saved, before=brought, **self.confirmation())
        self.refused(self.clerk, "pharmacy/discharge.save", judgement, 400, "pharmacist_required")
        self.clerk.post("absence.end", {"id": stay["absence_id"], "ended_on": "2027-01-05",
                                        "expected_version": stay["version"]})
        actual = self.header(self.clerk, header, discharged_on="2027-01-05")
        self.pharmacist.post("pharmacy/discharge.save",
                             self.medicine_body(actual, rx, affected, saved, before=brought))
        self.assertEqual(self.items(rx, "hospital")[0]["positions"], [affected])
        self.assertTrue(self.items(rx, "use_unknown"))
        self.assertEqual(self.items(rx, position=untouched), [])
        # ここまでは未確認。薬剤師が判断すると、事務と薬剤師が読む記録が確認済みに変わる。
        unchecked = self.discharge_record()
        self.assertEqual((unchecked[0]["state"], unchecked[1]), ("unchecked", 1))
        judged = self.pharmacist.post("pharmacy/discharge.save", self.medicine_body(
            actual, rx, affected, unchecked[0]["record"], before=brought, **self.confirmation()))["record"]
        row, pending = self.discharge_record()
        self.assertEqual((row["record"]["entry_id"], row["state"], bool(row["stale"]), pending),
                         (judged["entry_id"], "confirmed", False, 0))
        self.assertEqual(self.items(rx, "use_unknown"), [])
        self.no_residual_use()

    def test_f02_clerk_keeps_the_plan_apart_from_the_actual_discharge(self):
        case, rx = self.scenario("F02")
        day = case["events"][0]["detail"]["planned"]
        header = self.header(self.clerk, planned_on=day)
        self.clerk.post("pharmacy/discharge.save", self.medicine_body(header, rx))
        pending, = self.items(rx, "planned_only")
        self.assertEqual((pending["hold"], pending["positions"]), (True, [1]))
        self.assertEqual(self.items(rx, "discharged"), [])
        moved = self.header(self.clerk, header, planned_on="2027-01-07")
        self.assertEqual(self.items(rx, "plan_replaced")[0]["starts_on"], day)
        stale = {"values": {"patient_id": self.patient, "hospital": "合成病院", "planned_on": day},
                 "root": header["root_id"], "expected_version": header["version"]}
        self.refused(self.clerk, "pharmacy/discharge.save", stale, 409, "version_conflict")
        self.header(self.clerk, moved, planned_on="2027-01-07", cancelled_on="2027-01-05")
        self.assertTrue(self.items(rx, "plan_cancelled"))
        self.assertFalse(any(item["hold"] for item in self.items(rx)))
        actual = self.header(self.clerk, discharged_on="2027-01-09")
        self.clerk.post("pharmacy/discharge.save", self.medicine_body(actual, rx))
        self.assertEqual(self.items(rx, "discharged")[0]["starts_on"], "2027-01-09")
        self.assertEqual(self.items(rx, "planned_only"), [])

    def test_f03_pack_and_instruction_follow_the_assigned_pharmacist_through_a_handover(self):
        case, rx = self.scenario("F03")
        event, = case["events"]
        lot, = case["stock"]
        header = self.header(self.clerk, discharged_on=event["effective"][:10])
        visit = self.visit()
        pack = self.observation_body(self.pharmacist, visit, rx)
        # この拒否は訪問の担当者でないためで、資格の差ではない（事務も後任の薬剤師も同じ version_conflict）。
        # 資格の差は、後の判断の保存と引き下げの pharmacist_required。
        for staff in (self.clerk, self.successor):
            self.refused(staff, "pharmacy/home-observation.save", pack, 409, "version_conflict")
        observed = self.pharmacist.write("home-observation.save", pack)["record"]
        judgement = self.medicine_body(
            header, rx, state="different", difference="合成用量変更", before=str(event["detail"]["old_dose"]),
            instruction=str(event["detail"]["dose"]), remaining=str(lot["amount"]), unit=lot["unit"],
            observation_id=observed["observation_id"], observation_version=observed["version"])
        self.refused(self.clerk, "pharmacy/discharge.save", judgement, 400, "pharmacist_required")
        saved = self.pharmacist.post("pharmacy/discharge.save", judgement)["record"]
        difference, = self.items(rx, "instruction_difference")
        set_pack, = self.items(rx, "pack_set")
        self.assertIn("check_remaining", difference["reasons"])
        self.assertIn("not_witnessed", set_pack["reasons"])
        self.assertTrue(all(item["hold"] and item["positions"] == [1] for item in self.items(rx)))
        downgrade = self.medicine_body(header, rx, previous=saved)
        self.refused(self.clerk, "pharmacy/discharge.save", downgrade, 400, "pharmacist_required")

        # 訪問の担当を交代すると、後任の薬剤師だけが前任の現物記録を取り消せる。
        cancel = self.observation_body(self.successor, visit, rx, previous=observed, cancelled=True)
        self.refused(self.successor, "pharmacy/home-observation.save", cancel, 409, "version_conflict")
        moved = self.clerk.post("visit.update", {"id": visit["visit_id"], "expected_version": visit["version"],
                                                 "values": {"staff_id": self.successor.actor}})["record"]
        # 交代後の前任薬剤師と事務も、資格ではなく担当者でないための拒否。
        for staff in (self.pharmacist, self.clerk):
            body = self.observation_body(staff, moved, rx, previous=observed, cancelled=True)
            self.refused(staff, "pharmacy/home-observation.save", body, 409, "version_conflict")
        self.successor.write("home-observation.save",
                             self.observation_body(self.successor, moved, rx, previous=observed, cancelled=True))
        self.assertEqual(self.items(rx, "pack_set"), [])
        self.assertTrue(self.items(rx, "evidence_changed"))

    def test_f04_unconfirmed_preoperative_pause_never_gets_a_restart_date(self):
        day = replay("F04")["events"][0]["effective"][:10]
        instruction = {"kind": "schedule", "status": "unknown", "origin": {"kind": "manual"},
                       "targets": [{"scope": "line", "number": 1}], "starts_on": day, "timings": ["morning"]}
        _, rx = self.scenario("F04", instructions=[instruction])
        check, = self.items(rx)
        self.assertEqual((check["positions"], check["hold"], check["destination"]), ([1], True, "prescriptions"))
        self.assertEqual((check["starts_on"], check["ends_on"], check["reasons"]),
                         (day, None, ["schedule_unconfirmed"]))
        self.assertNotIn("restart_on", check)
        self.assertEqual(self.items(rx, position=2), [])
        self.no_residual_use()

    def test_f05_moves_and_leave_recorded_by_the_clerk_are_not_an_interruption(self):
        case, rx = self.scenario("F05")
        transfer, leave = case["events"]
        self.assertEqual(self.items(rx), [])
        facility = self.clerk.record("facility.create", {"name": transfer["detail"]["destination"]})
        self.clerk.record("residency.start", {"patient_id": self.patient, "facility_id": facility["facility_id"],
                                              "started_on": transfer["effective"][:10]})
        self.absence(self.clerk, leave["effective"][:10], "overnight", "2027-01-05")
        visit = self.visit()
        self.pharmacist.write("home-observation.save", self.observation_body(
            self.pharmacist, visit, rx, source="self", starts_on=leave["effective"][:10],
            ends_on=leave["effective"][:10], place="合成の持参分"))
        self.absence(self.clerk, "2027-01-06", "short_stay", "2027-01-06")
        self.absence(self.clerk, "2027-01-08", "pause")
        for reason in ("residency_start", "overnight", "short_stay", "visit_pause"):
            self.assertTrue(self.items(rx, reason), reason)
        self.assertFalse(any(item["hold"] for item in self.items(rx)))
        self.assertEqual(self.items(rx, "check_inpatient_use"), [])
        stock = self.clerk.write("residual.save", {"values": {
            "patient_id": self.patient, "drug_name": "合成持参薬", "quantity": 7, "unit": "錠", "reuse": True,
            "code_system": "mhlw_medicine", "drug_code": "690000001"}})["record"]
        use = {"item_key": stock["item_key"], "expected_version": stock["version"],
               "prescription": rx["prescription_id"], "prescription_version": rx["version"], "days": 1}
        self.refused(self.clerk, "pharmacy/residual.use", use, 400, "pharmacist_required")
        self.no_residual_use()

    def test_f06_same_day_other_department_is_not_merged_or_confirmed_by_the_clerk(self):
        case, old = self.scenario("F06")
        day = case["events"][0]["effective"][:10]
        drug = [line("合成薬1", 1, drug_code="690000001", days=14, timings=["morning"],
                     started_on="2027-01-01", ended_on="2027-01-14")]
        first = self.register(drug, day=day)
        other = self.register(drug, day=day, department="合成外科")
        header = self.header(self.clerk, discharged_on=day)
        for state, extra in (("excluded", {"reason": "合成対象外"}), ("confirmed", self.confirmation())):
            body = self.medicine_body(header, other, **({"state": state} | extra))
            self.refused(self.clerk, "pharmacy/discharge.save", body, 400, "pharmacist_required")
        self.clerk.post("pharmacy/discharge.save", self.medicine_body(header, other))
        self.assertEqual(self.items(first), [])
        pair = {"current": other["prescription_id"], "current_version": other["version"]}
        self.assertTrue(self.items(first, "other_source", **pair)[0]["hold"])
        self.assertTrue(self.items(other, "discharged"))
        self.assertEqual(self.items(old, current=first["prescription_id"], current_version=first["version"]), [])
        self.no_residual_use()

    # ---- 担当範囲と職員の交代 ----

    def test_a_page_left_from_the_previous_staff_member_writes_nothing(self):
        _, rx = self.scenario("F01")
        header = self.header(self.clerk)
        self.assertIsNone(self.clerk.session_header)
        writes = (
            ("pharmacy/discharge.save", self.medicine_body(header, rx, **self.confirmation())),
            ("absence.start", {"values": {"patient_id": self.patient, "kind": "hospital",
                                          "started_on": "2027-01-05"}}),
            ("facility.create", {"values": {"name": "合成施設"}}),
            ("visit.create", {"values": {"patient_id": self.patient, "staff_id": self.pharmacist.actor,
                                         "kind": "pharmacy.home_visit", "visit_date": "2027-01-04"}}),
            ("pharmacy/prescription.confirm-periods",
             {"id": rx["prescription_id"], "expected_version": rx["version"]}),
        )
        for route, body in writes:
            with self.subTest(route=route):
                # 事務の画面に残った薬剤師の番号は、事務の操作にも薬剤師の操作にもならない。
                self.refused(self.clerk, route, {**body, "actor": self.pharmacist.actor}, 403, "actor_mismatch")
                self.assertIsNone(self.clerk.session_header)
        # 同じ端末で事務に替わった後、前の薬剤師の画面の CSRF は使えない。
        stale = hc.browser_csrf(CSRF, self.pharmacist.cookie, {"staff_id": self.pharmacist.actor, "admin": False})
        route, body = writes[0]
        self.refused(self.clerk, route, body, 403, "screen_changed", csrf=stale)
        self.assertEqual(self.clerk.session_header, "refresh")
        # 失効したセッションは、その職員の番号を名乗っても書けない。
        with transaction(self.db):
            homecare_sessions.revoke_staff(self.db, self.pharmacist.actor)
        self.refused(self.pharmacist, route, body, 403, None)
        self.assertEqual(self.pharmacist.session_header, "required")
        self.pharmacist.sign_in()
        self.pharmacist.post(route, body)
        self.assertIsNone(self.pharmacist.session_header)

    def test_a_launch_limited_to_one_room_refuses_the_other_patient_for_every_staff_member(self):
        _, rx = self.scenario("F01")
        self.server.allowed = {11}
        own = self.header(self.clerk, planned_on="2027-01-12")
        self.assertEqual(own["patient_id"], self.patient)
        self.absence(self.clerk, "2027-01-08")
        foreign = (
            ("pharmacy/discharge.save", {"values": {"patient_id": self.other, "hospital": "合成病院"},
                                         "root": None, "expected_version": 0}),
            ("absence.start", {"values": {"patient_id": self.other, "kind": "hospital", "started_on": "2027-01-05"}}),
            ("pharmacy/prescription.preview", {"values": self.clerk.values("2027-01-05", [line("合成薬", days=7)])
                                               | {"patient_id": self.other}}),
        )
        for staff in (self.clerk, self.pharmacist):
            for route, body in foreign:
                with self.subTest(route=route, staff=staff.actor):
                    self.refused(staff, route, body, 400, "project_not_allowed")
            status, payload = staff.send("GET", "pharmacy/discharge", urlencode({"patient": self.other}))
            self.assertEqual((status, payload["error"]), (400, "project_not_allowed"))
        self.assertEqual(self.read(self.clerk, rx)["patient_id"], self.patient)
