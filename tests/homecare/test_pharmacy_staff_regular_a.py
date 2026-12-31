"""#1735 #1747 #1749 #1751 #1768 A01〜A06 の前回定期・手入力を、事務の受付と薬剤師の再読で通す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
前回の処方の登録も要求処理を通し、期間の確定だけを薬剤師が行う。処方せんQR・お薬手帳QRは通さない。
交付日の入力欄はないので、交付の記録は作らない。日付の正解は test_pharmacy_regular_timeline_a と同じ正解表。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_links
import homecare_testkit as kit
from rx_timeline_cases import replay
import test_pharmacy_regular_timeline_a as timeline
import test_pharmacy_staff_mixed_registration as flow
from test_pharmacy_medication_changes import _item, _world
from test_pharmacy_regular_history import _Routes
from test_pharmacy_schedule_proposal import _request

ROOM = 11
FIRST, LAST = timeline.FIRST, timeline.LAST


class StaffRegularA(TestCase):
    # 要求の送信、拒否と読取りで台帳が変わらない照合、登録要求の組立て。
    call = flow.StaffMixedRegistration.call
    ledger = flow.StaffMixedRegistration.ledger
    refused = flow.StaffMixedRegistration.refused
    unchanged = flow.StaffMixedRegistration.unchanged
    reviewed = flow.StaffMixedRegistration.reviewed
    # 正解表の行を画面の入力へ写す処理と、開始日の提案の照合。
    drugs = timeline.RegularTimelineA.drugs
    check_start = timeline.RegularTimelineA.check_start
    proposed = timeline.RegularTimelineA.proposed

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        self.serial, self.room = 0, ROOM
        self.patient(self.w.pid)

    def patient(self, pid=None):
        """患者を担当の部屋に連携し、その患者の事務と薬剤師の画面を開く。"""
        self.w.pid = pid or kit.patient(self.db, self.w.actor)["patient_id"]
        self.room += 1  # 部屋は患者ごとに分ける。
        homecare_links.link(self.db, self.w.pid, self.room, actor=self.w.actor)
        self.screens = {"薬剤師": _Routes(self.db, self.w.actor, self.w.pid),
                        "事務": _Routes(self.db, self.clerk, self.w.pid)}
        for screen in self.screens.values():
            screen.server.allowed = {self.room}

    # ---- 公開 API の操作 ----
    def create(self, body):
        """事務の受付。確認した内容をそのまま登録し、登録と同時の期間確定は事務には通らない。"""
        request = self.reviewed("事務", body)
        self.refused("事務", "prescription.create", dict(request, confirm_periods=True), error="pharmacist_required")
        record = self.call("事務", "prescription.create", request)["record"]
        self.assertIsNone(record["period_confirmed_at"])
        return record

    def reread(self, record):
        """薬剤師の再読。台帳を変えず、事務が受けた版がそのまま読める。"""
        answer = self.unchanged("薬剤師", f"prescriptions?patient={self.w.pid}")
        found, = [item for item in answer["items"] if item["prescription_id"] == record["prescription_id"]]
        self.assertEqual((found["version"], found["period_confirmed_at"]), (record["version"], None), sorted(found))
        return found

    def periods(self, record):
        return [(line.get("started_on"), line.get("ended_on")) for line in record["lines"]]

    def previous(self, data, keys, *, groups=(), confirmed=True):
        """前回の定期。事務が受付し、確定するときは薬剤師が行う。"""
        source = data["previous"]
        dates = {key: {"started_on": source.get("starts", {}).get(key, source["started_on"]),
                       "ended_on": source.get("ends", {}).get(key, source["ended_on"])} for key in keys}
        record = self.create({"values": self.w.values(source["issued_on"], self.drugs(data, keys, **dates),
                                                      prep_groups=list(groups))})
        if not confirmed:
            return record
        body = {"id": record["prescription_id"], "expected_version": record["version"]}
        self.refused("事務", "prescription.confirm-periods", body, error="pharmacist_required")
        return self.call("薬剤師", "prescription.confirm-periods", body)["record"]

    def do_body(self, data, old, keys, *, issued, **extra):
        """前回Do。日付欄は空のままで、保存済みの一包化の印は画面と同じく写す。"""
        marks = {line["drug_name"]: {"one_pack": line["one_pack"]} for line in old["lines"] if line.get("one_pack")}
        blank = {key: {"started_on": None, "ended_on": None, **marks.get(data["lines"][key]["name"], {})}
                 for key in keys}
        return {"values": self.w.values(issued, self.drugs(data, keys, **blank), copied_from=old["prescription_id"],
                                        **extra),
                "expected_source_version": old["version"], "expected_previous_key": f"source:{old['source_id']}"}

    def starts(self, body):
        """開始日の提案。事務と薬剤師に同じ内容が返り、何も書かない。"""
        before = self.ledger()
        plan, other = (self.call(role, "prescription.preview", dict(body, regular_starts=True))["regular_starts"]
                       for role in ("事務", "薬剤師"))
        self.assertEqual(self.ledger(), before)
        self.assertEqual(plan, other)
        return plan, {row["position"]: row for row in plan["lines"]}

    def take_proposal(self, body, plan):
        """提案された行だけに日付を入れる。提案のない行は空欄のまま。"""
        targets = self.proposed(plan)
        origins = [{"origin": "unknown_draft"} for _ in body["values"]["lines"]]
        for number, (on, through) in targets.items():
            body["values"]["lines"][number - 1].update(started_on=on, ended_on=through)
            origins[number - 1]["origin"] = "auto"
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        body.update(period_origins=origins, period_context={"generation": 1, "auto_used": True},
                    expected_patient_version=version, carryover=plan["carryover"])
        review = self.call("事務", "prescription.preview", body)["period_review"]
        self.assertTrue(review["can_register"])
        body["expected_period_digest"] = review["digest"]
        return body

    # ---- A01 ----
    def a01(self):
        data = replay("A01")
        keys = list(data["lines"])
        packed = [n for n, key in enumerate(keys, 1) if data["lines"][key]["pack"] == "one_pack"]
        self.assertEqual((len(keys), [keys[n - 1] for n in packed]), (12, list(timeline.ONE_PACK)))
        groups = [{"kind": "one_pack", "group_no": 1, "positions": packed, "timings": ["morning"]},
                  {"kind": "separate", "group_no": 2, "positions": [keys.index("Z") + 1], "timings": []}]
        return data, keys, self.previous(data, keys, groups=groups), groups

    def patient_default(self, old):
        """前回の後に届く患者既定。12薬中11薬を本人希望で包外にする。事務が保存できる。"""
        drugs = [{"kind": "exclude", "reason": "preference", "note": "",
                  **{key: line[key] for key in ("code_system", "drug_code", "drug_name")}}
                 for line in old["lines"][:11]]
        self.call("事務", "prep-default.save", {"patient": self.w.pid, "expected_revision": 0,
                                                "effective_on": "2026-12-01", "values": {"drugs": drugs}})

    def packs(self, record):
        return [(group["kind"], group["positions"]) for group in record["prep_groups"]]

    def test_a01_do_keeps_both_packs_with_or_without_a_later_patient_default(self):
        for default in (False, True):
            with self.subTest(default=default):
                self.patient()
                data, keys, old, groups = self.a01()
                if default:
                    self.patient_default(old)
                body = self.do_body(data, old, keys, issued=data["entry"]["issued_on"], prep_groups=groups)
                shown = self.call("事務", "prescription.preview", body)
                self.assertNotIn("prep_default", shown)
                # 前回の包装のままでは、既定を使ったという申告は照合で拒否する。
                if default:
                    claim = {"revision": 1, "effective_on": "2026-12-01", "group_nos": [1], "exclusion_positions": []}
                    self.refused("事務", "prescription.preview", dict(body, prep_default=claim),
                                 error="invalid_fields", fields=["prep_default"])
                plan, rows = self.starts(body)
                for n in range(1, 13):
                    self.check_start(rows[n], "auto_initial", FIRST, "2027-01-03")
                saved = self.create(self.take_proposal(body, plan))
                found = self.reread(saved)
                self.assertEqual(self.periods(found), [(FIRST, LAST)] * 12)
                self.assertEqual(self.packs(found), [("one_pack", list(range(1, 12))), ("separate", [12])])
                self.assertEqual([line["pack_exclusion"] for line in found["lines"]], [""] * 12)

    def test_a01_clerk_applies_the_patient_default_only_by_stating_it(self):
        data, keys, old, groups = self.a01()
        self.patient_default(old)
        body = self.do_body(data, old, keys, issued=data["entry"]["issued_on"], prep_groups=[dict(groups[1], group_no=1)])
        for line in body["values"]["lines"][:11]:
            line.update(pack_exclusion="preference", pack_exclusion_note="", one_pack=None)
        body["prep_default"] = {"revision": 1, "effective_on": "2026-12-01", "group_nos": [],
                                "exclusion_positions": list(range(1, 12))}
        found = self.reread(self.create(body))
        self.assertEqual([line["pack_exclusion"] for line in found["lines"]], ["preference"] * 11 + [""])
        self.assertEqual(self.packs(found), [("separate", [12])])

    def test_a01_manual_entry_without_packing_saves_none(self):
        data, keys, old, _ = self.a01()
        for default in (False, True):
            with self.subTest(default=default):
                if default:
                    self.patient_default(old)
                    day = "2027-01-05"
                else:
                    day = data["entry"]["issued_on"]
                body = {"values": self.w.values(day, self.drugs(data, keys))}
                found = self.reread(self.create(body))
                self.assertEqual((self.packs(found), [line["pack_exclusion"] for line in found["lines"]]),
                                 ([], [""] * 12))

    # ---- A02〜A04 ----
    def test_a02_only_the_supported_dates_are_filled_for_each_drug(self):
        data = replay("A02")
        keys = list(data["lines"])
        old = self.previous(data, keys)
        body = self.do_body(data, old, keys, issued=data["entry"]["issued_on"])
        plan, rows = self.starts(body)
        expected = data["expected"]["facts"]["starts"]
        a, b, z = (rows[keys.index(key) + 1] for key in "ABZ")
        self.check_start(a, "reference_only", expected["A"], "2026-12-31", "issued_on_after_next_day")
        self.check_start(b, "auto_initial", expected["B"], "2027-01-07")
        self.check_start(z, "auto_initial", FIRST, "2027-01-03")
        found = self.reread(self.create(self.take_proposal(body, plan)))
        by_key = dict(zip(keys, self.periods(found)))
        self.assertEqual(by_key, {"A": (None, None), "B": (expected["B"], "2027-02-04"), "Z": (FIRST, LAST)})

    def test_a03_early_delivery_starts_after_the_previous_end(self):
        data = replay("A03")
        keys = list(data["lines"])
        old = self.previous(data, keys)
        issued = data["entry"]["issued_on"]
        self.assertEqual(issued, data["events"][0]["detail"]["delivered_on"])
        body = self.do_body(data, old, keys, issued=issued)
        plan, rows = self.starts(body)
        start = data["expected"]["facts"]["starts"]["A"]
        for n in (1, 2):
            self.check_start(rows[n], "auto_initial", start, "2027-01-03")
        found = self.reread(self.create(self.take_proposal(body, plan)))
        self.assertEqual((found["issued_on"], self.periods(found)), (issued, [(start, LAST)] * 2))

    def test_a04_late_issue_keeps_the_three_day_gap_and_saves_no_date(self):
        data = replay("A04")
        keys = list(data["lines"])
        old = self.previous(data, keys)
        body = self.do_body(data, old, keys, issued=data["entry"]["issued_on"])
        plan, rows = self.starts(body)
        self.assertIsNone(plan["carryover"])
        for n in (1, 2):
            self.check_start(rows[n], "reference_only", FIRST, "2027-01-03", "issued_on_after_next_day")
            self.assertEqual(rows[n]["before_issued_diff"], data["expected"]["facts"]["gap_days"])
            self.assertEqual([(c["kind"], c["started_on"]) for c in rows[n]["start_choices"]],
                             [("from_previous_next_day", FIRST), ("specify_start_date", None)])
        self.assertEqual(self.periods(self.reread(self.create(body))), [(None, None)] * 2)

    def test_a02_a03_a04_a06_manual_entry_gets_no_start_proposal(self):
        for ident in ("A02", "A03", "A04", "A06"):
            with self.subTest(ident):
                self.patient()
                data = replay(ident)
                keys = list(data["lines"])
                self.previous(data, keys, confirmed=ident != "A06")
                # 前回を複製せずに打ち込むと、前回が確定していても提案の行も持ち越し案もない。
                body = {"values": self.w.values(data["entry"]["issued_on"], self.drugs(data, keys))}
                plan, rows = self.starts(body)
                self.assertEqual((rows, plan["carryover"]), ({}, None))
                found = self.reread(self.create(body))
                self.assertEqual(self.periods(found), [(None, None)] * len(keys))

    # ---- A05・A06 ----
    def test_a05_clerk_cannot_confirm_the_first_evening(self):
        data = replay("A05")
        keys = list(data["lines"])
        entry = data["entry"]
        start, timing = data["events"][0]["detail"]["date"], entry["first_timing"]
        drugs = self.drugs(data, keys, **{key: {"started_on": start} for key in keys})
        item = _item(role="continue", start=start, first_timing=timing)
        confirmed = {"values": self.w.values(entry["issued_on"], drugs, changes=[item])}
        self.refused("事務", "prescription.preview", confirmed, error="pharmacist_required")

        pending = dict(item, confirmation="pending", pending_reason="relation")
        body = {"values": self.w.values(entry["issued_on"], deepcopy(drugs), changes=[pending])}
        saved = self.create(deepcopy(body))
        found = self.reread(saved)
        self.assertEqual([(c["confirmation"], c.get("first_timing")) for c in found["medication_changes"]],
                         [("pending", timing)])
        # 未確認の版を薬剤師が試算すると保留になり、初回の時点も回数も出さない(朝を足して56回にしない)。
        def proposal(record):
            request = {"id": record["prescription_id"], "expected_version": record["version"], "values": {},
                       "schedule_preview": _request({"position": 1, "days": 28})}
            row = self.call("薬剤師", "prescription.preview", request)["schedule_preview"]["lines"][0]
            return row["decision"], row["after"]["first_dose"], row["after"]["planned_doses"]

        self.assertEqual(proposal(saved), ("hold", None, None))
        # 薬剤師が訂正版で確認すると夕からの55回になる。事務は同じ訂正を送れない。
        values = {key: found[key] for key in ("lines", "prep_groups", "mixes")}
        changes = [{key: value for key, value in change.items() if key != "pending_reason"}
                   | {"confirmation": "confirmed"} for change in found["medication_changes"]]
        edit = {"id": saved["prescription_id"], "expected_version": saved["version"],
                "values": dict(values, medication_changes=changes,
                               medication_withdrawals=[{"number": 1, "reason": "correction"}])}
        self.refused("事務", "prescription.preview", edit, error="pharmacist_required")
        edit["expected_digest"] = self.call("薬剤師", "prescription.preview", edit)["digest"]
        corrected = self.call("薬剤師", "prescription.update", edit)["record"]
        self.assertEqual(proposal(corrected), ("eligible", {"date": start, "timing": timing}, 55))

    def test_a06_unconfirmed_previous_period_saves_no_date(self):
        data = replay("A06")
        keys = list(data["lines"])
        ended = data["events"][0]["detail"]["ended_on"]
        old = self.previous(data, keys, confirmed=False)
        body = self.do_body(data, old, keys, issued=data["entry"]["issued_on"])
        plan, rows = self.starts(body)
        self.assertIsNone(plan["carryover"])
        for n in (1, 2):
            self.check_start(rows[n], "reference_only", FIRST, ended, "period_unconfirmed")
            self.assertNotIn("start_choices", rows[n])
        self.assertEqual(self.periods(self.reread(self.create(body))), [(None, None)] * 2)
