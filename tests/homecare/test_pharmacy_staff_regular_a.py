"""#1735 #1747 #1749 #1751 #1768 A01〜A06 の前回定期・手入力を、事務の受付と薬剤師の再読で通す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
前回の処方の登録も要求処理を通し、期間の確定だけを薬剤師が行う。
手入力は、前回を選ばない通常の入力と、#1874「定期(前回の続き)」を明示した入力(``read_carryover``)を分けて通す。処方せんQR・お薬手帳QRは通さない。
A05は薬剤師が14日へ直した版の保存と事務の再読まで、A06は前回の確定後の訂正で確定が外れた場合も通す。試算の回数は保存の結果と分けて照合する。
交付日の入力欄はないので、交付の記録は作らない。日付の正解は test_pharmacy_regular_timeline_a と同じ正解表。"""
from copy import deepcopy
import json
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

    def unchanged_preview(self, body):
        """薬剤師の試算。台帳を変えない。"""
        before = self.ledger()
        shown = self.call("薬剤師", "prescription.preview", body)
        self.assertEqual(self.ledger(), before)
        return shown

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

    # ---- 手入力の「定期(前回の続き)」。画面(pharmacy_defaults.js の rxReadCarry)が送る順に写す ----
    def manual(self, day, data, keys, *, groups=(), exclusions=()):
        drugs = self.drugs(data, keys)
        for number in exclusions:
            drugs[number - 1].update(pack_exclusion="preference", pack_exclusion_note="")
        return self.w.values(day, drugs, prescription_kind="regular", prep_groups=list(groups))

    def periods_of(self, values, origins=None, used=False):
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        return {"period_origins": origins or [{"origin": "unknown_draft"} for _ in values["lines"]],
                "period_context": {"generation": 1, "auto_used": used}, "expected_patient_version": version}

    def choose(self, values, *, protected=None, **extra):
        """通常の試算で返る前回を照合キーにし、「前回の続き」を選んだ試算を事務と薬剤師に送る。何も書かない。"""
        before = self.ledger()
        first = self.call("事務", "prescription.preview", {"values": values, **extra})
        self.assertEqual(first["comparison_state"], "ok")
        request = {"entry_route": "manual", "protected": protected or {},
                   "previous": {key: first["previous"][key] for key in ("prescription_id", "version")}}
        body = {"values": values, "read_carryover": dict(request, preview=True), "regular_starts": True,
                **self.periods_of(values), **extra}
        shown, other = (self.call(role, "prescription.preview", body) for role in ("事務", "薬剤師"))
        self.assertEqual(self.ledger(), before)
        for key in ("read_carryover", "regular_starts"):
            self.assertEqual(shown[key], other[key])
        return request, shown["read_carryover"], shown["regular_starts"]

    def adopt(self, values, request, offered, plan, **extra):
        """候補の調剤方法と開始日を空欄へ入れ、自動分を外した下書きで再照合してから、登録する内容を組む。"""
        adopted, groups = {}, deepcopy(values["prep_groups"])
        if not groups and not any(line.get("pack_exclusion") for line in values["lines"]):
            adopted = deepcopy(offered["proposals"])
            groups = [{"group_no": n, "kind": item["kind"], "positions": item["positions"], "timings": item["timings"]}
                      for n, item in enumerate(adopted["prep_groups"], 1)]
        values = dict(deepcopy(values), prep_groups=groups)
        taking = any(adopted.values())
        probe = {"values": values, "read_carryover": dict(request, preview=True),
                 **self.periods_of(values), **extra}
        again = self.call("事務", "prescription.preview", probe)["read_carryover"]
        for name, items in adopted.items():
            for item in items:
                self.assertIn(item, again["proposals"][name])
        targets = self.proposed(plan)
        self.assertLessEqual(set(targets), {row["position"] for row in again["continuation"] if row["eligible"]})
        origins = [{"origin": "unknown_draft"} for _ in values["lines"]]
        for number, (on, through) in targets.items():
            values["lines"][number - 1].update(started_on=on, ended_on=through)
            origins[number - 1]["origin"] = "auto"
        body = {"values": values, **extra}
        if targets or taking:
            body.update(self.periods_of(values, origins, used=bool(targets)),
                        read_carryover=dict(request, adopted=adopted, candidate_digest=again["candidate_digest"]))
        if targets:
            body["carryover"] = plan["carryover"]
            review = self.call("事務", "prescription.preview", body)["period_review"]
            self.assertTrue(review["can_register"])
            body["expected_period_digest"] = review["digest"]
        return body

    def created_by(self, record):
        """作成の監査に残る、誰が何を明示したか。"""
        row, = self.db.execute("SELECT actor_staff_id, after_json FROM audit_events "
                               "WHERE kind='pharmacy.prescription.create' AND entity_id=?",
                               (record["prescription_id"],)).fetchall()
        saved = json.loads(row["after_json"])
        self.assertEqual(row["actor_staff_id"], self.clerk)
        carried = sorted(item["target"] for item in (saved.get("carryover") or {}).get("targets", ()))
        taken = (saved.get("read_carryover") or {}).get("adopted", {})
        return carried, [(g["kind"], g["positions"]) for g in taken.get("prep_groups", ())], saved.get("prep_default")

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
                # 既定で上書きしていないことは、保存された包装と包外で見る。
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

    def test_a01_manual_continuation_offers_the_previous_packs_despite_a_later_default(self):
        packs = [("one_pack", list(range(1, 12))), ("separate", [12])]
        for default in (False, True):
            with self.subTest(default=default):
                self.patient()
                data, keys, old, _ = self.a01()
                if default:
                    self.patient_default(old)
                values = self.manual(data["entry"]["issued_on"], data, keys)
                request, offered, plan = self.choose(values)
                self.assertEqual([(g["kind"], g["positions"]) for g in offered["proposals"]["prep_groups"]], packs)
                body = self.adopt(values, request, offered, plan)
                saved = self.create(body)
                found = self.reread(saved)
                self.assertEqual((self.packs(found), self.periods(found)), (packs, [(FIRST, LAST)] * 12))
                self.assertEqual([line["pack_exclusion"] for line in found["lines"]], [""] * 12)
                self.assertEqual(self.created_by(saved), (list(range(1, 13)), packs, None))

    def test_a01_manual_continuation_keeps_a_default_the_clerk_already_applied(self):
        data, keys, old, groups = self.a01()
        self.patient_default(old)
        values = self.manual(data["entry"]["issued_on"], data, keys, groups=[dict(groups[1], group_no=1)],
                             exclusions=range(1, 12))
        claim = {"revision": 1, "effective_on": "2026-12-01", "group_nos": [], "exclusion_positions": list(range(1, 12))}
        # 画面(protectedRows)の印。包外の行は original、時点を指定しない別包の行は manual。
        protected = {str(n): {"packing": "original", "pack_exclusion": "original"} for n in range(1, 12)}
        protected["12"] = {"packing": "manual", "pack_exclusion": "manual"}
        request, offered, plan = self.choose(values, protected=protected, prep_default=claim)
        self.assertEqual(offered["proposals"]["prep_groups"], [])
        self.assertTrue(offered["conflicts"])
        saved = self.create(self.adopt(values, request, offered, plan, prep_default=claim))
        found = self.reread(saved)
        self.assertEqual((self.packs(found), self.periods(found)), ([("separate", [12])], [(FIRST, LAST)] * 12))
        self.assertEqual([line["pack_exclusion"] for line in found["lines"]], ["preference"] * 11 + [""])
        carried, taken, default = self.created_by(saved)
        self.assertEqual((carried, taken, default["exclusion_positions"]),
                         (list(range(1, 13)), [], list(range(1, 12))))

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

    def test_a02_a03_a04_a06_manual_entry_without_choosing_continuation_gets_no_start(self):
        for ident in ("A02", "A03", "A04", "A06"):
            with self.subTest(ident):
                self.patient()
                data = replay(ident)
                keys = list(data["lines"])
                self.previous(data, keys, confirmed=ident != "A06")
                # 「前回の続き」を選ばない通常の入力(regular_startsだけ)には、前回が確定していても提案の行も持ち越し案もない。
                # 選んだ場合は下の test_..._continuation_... で、同じ入力に提案が出る。
                body = {"values": self.w.values(data["entry"]["issued_on"], self.drugs(data, keys))}
                plan, rows = self.starts(body)
                self.assertEqual((rows, plan["carryover"]), ({}, None))
                found = self.reread(self.create(body))
                self.assertEqual(self.periods(found), [(None, None)] * len(keys))

    def test_a02_a03_a04_a06_manual_continuation_fills_only_supported_dates(self):
        a02 = replay("A02")["expected"]["facts"]["starts"]
        blank = (None, None)
        expected = {"A02": [blank, (a02["B"], "2027-02-04"), (FIRST, LAST)], "A03": [(FIRST, LAST)] * 2,
                    "A04": [blank] * 2, "A06": [blank] * 2}
        # 行ごとの (参考の開始日, 前回の終了日)。開始日を入れない行にも返る。
        usual = (FIRST, "2027-01-03")
        references = {"A02": [(a02["A"], "2026-12-31"), (a02["B"], "2027-01-07"), usual],
                      "A03": [usual] * 2, "A04": [usual] * 2, "A06": [usual] * 2}
        stops = {"A02": {"A": "issued_on_after_next_day"}, "A03": {},
                 "A04": dict.fromkeys("AZ", "issued_on_after_next_day"), "A06": dict.fromkeys("AZ", "period_unconfirmed")}
        # 処方日が参考の開始日より後の剤だけに、手入力でも日数差を返す。
        gap = replay("A04")["expected"]["facts"]["gap_days"]
        self.assertEqual(gap, 3)
        gaps = {"A02": {"A": gap}, "A03": {}, "A04": dict.fromkeys("AZ", gap), "A06": {}}
        for ident, periods in expected.items():
            with self.subTest(ident):
                self.patient()
                data = replay(ident)
                keys = list(data["lines"])
                self.previous(data, keys, confirmed=ident != "A06")
                values = self.manual(data["entry"]["issued_on"], data, keys)
                request, offered, plan = self.choose(values)
                # 薬の対応は全行で取れる。開始日が入るかは、行ごとの提案で決まる。
                self.assertEqual([row["eligible"] for row in offered["continuation"]], [True] * len(keys))
                self.assertEqual(offered["proposals"]["prep_groups"], [])
                rows = {keys[row["position"] - 1]: row for row in plan["lines"]}
                for key, reference in zip(keys, references[ident], strict=True):
                    reason = stops[ident].get(key)
                    self.check_start(rows[key], "reference_only" if reason else "auto_initial", *reference, reason)
                # choose は事務と薬剤師の応答が一致することを確かめている。日数差は表示だけで、選択肢は出ない。
                self.assertEqual({key: row["before_issued_diff"] for key, row in rows.items()
                                  if "before_issued_diff" in row}, gaps[ident])
                self.assertFalse(any("start_choices" in row or "paper_source_check_required" in row
                                     for row in rows.values()))
                filled = [n for n, dates in enumerate(periods, 1) if dates != blank]
                self.assertEqual(sorted(self.proposed(plan)), filled)
                saved = self.create(self.adopt(values, request, offered, plan))
                found = self.reread(saved)
                self.assertEqual((found["issued_on"], self.periods(found)), (data["entry"]["issued_on"], periods))
                self.assertEqual(self.created_by(saved), (filled, [], None))

    def test_a03_manual_continuation_is_collated_again_at_registration(self):
        data = replay("A03")
        keys = list(data["lines"])
        old = self.previous(data, keys)
        values = self.manual(data["entry"]["issued_on"], data, keys)
        request, offered, plan = self.choose(values)
        body = self.adopt(values, request, offered, plan)
        reviewed = self.reviewed("事務", body)
        for field, request_body in (
                # 確認した候補を外すと確認値が合わず、照合キーの版を変えると候補の照合で止まる。
                ("expected_digest", {k: v for k, v in reviewed.items() if k != "read_carryover"}),
                ("read_carryover", dict(reviewed, read_carryover=dict(
                    reviewed["read_carryover"], previous=dict(request["previous"], version=1))))):
            with self.subTest(field):
                self.refused("事務", "prescription.create", request_body, error="invalid_fields", fields=[field])
        # 提案の後に薬剤師が前回の期間を訂正すると、事務の同じ登録要求は通らない。
        dates = {key: {"started_on": "2026-12-06", "ended_on": "2027-01-02"} for key in keys}
        edit = {"id": old["prescription_id"], "expected_version": old["version"],
                "values": {"lines": self.drugs(data, keys, **dates), "prep_groups": [], "mixes": []}}
        edit["expected_digest"] = self.call("薬剤師", "prescription.preview", edit)["digest"]
        self.call("薬剤師", "prescription.update", edit)
        self.refused("事務", "prescription.create", reviewed, error="invalid_fields", fields=["carryover"])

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
        # 薬剤師の試算で得た確認値を添えても、事務は確認済みの内容を登録できない。
        self.refused("事務", "prescription.create", self.reviewed("薬剤師", confirmed), error="pharmacist_required")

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
        # 薬剤師が訂正版で確認すると夕からの55回になる。事務は同じ訂正の試算も保存もできない。
        values = {key: found[key] for key in ("lines", "prep_groups", "mixes")}
        changes = [{key: value for key, value in change.items() if key != "pending_reason"}
                   | {"confirmation": "confirmed"} for change in found["medication_changes"]]
        edit = {"id": saved["prescription_id"], "expected_version": saved["version"],
                "values": dict(values, medication_changes=changes,
                               medication_withdrawals=[{"number": 1, "reason": "correction"}])}
        self.refused("事務", "prescription.preview", edit, error="pharmacist_required")
        edit["expected_digest"] = self.call("薬剤師", "prescription.preview", edit)["digest"]
        self.refused("事務", "prescription.update", edit, error="pharmacist_required")
        corrected = self.call("薬剤師", "prescription.update", edit)["record"]
        self.assertEqual(proposal(corrected), ("eligible", {"date": start, "timing": timing}, 55))

        def registered(record):
            """保存済みの版の回数。試算の適用前(``before``)だけを読み、Aの試算値は見ない。"""
            request = {"id": record["prescription_id"], "expected_version": record["version"], "values": {},
                       "schedule_preview": _request({"position": 1, "days": record["lines"][0]["days"]})}
            lines = self.unchanged_preview(request)["schedule_preview"]["lines"]
            return [tuple(line["before"][key] for key in ("first_dose", "last_dose", "planned_doses"))
                    for line in lines]

        def reread(record):
            """事務の別セッションが読む保存済みの版。"""
            answer = self.unchanged("事務", f"prescriptions?patient={self.w.pid}")
            found, = [item for item in answer["items"] if item["prescription_id"] == record["prescription_id"]]
            self.assertEqual(found["version"], record["version"])
            return [line["days"] for line in found["lines"]]

        def doses(last, count):
            return ({"date": start, "timing": "evening"}, {"date": last, "timing": "evening"}, count)

        z = ({"date": start, "timing": "morning"}, {"date": LAST, "timing": "morning"}, 28)
        self.assertEqual((reread(corrected), registered(corrected)), ([28, 28], [doses(LAST, 55), z]))

        # 14日の試算は27回を示すだけで、保存済みの版は28日・55回のまま。
        trial = {"id": corrected["prescription_id"], "expected_version": corrected["version"], "values": {},
                 "schedule_preview": _request({"position": 1, "days": 14})}
        tried = self.unchanged_preview(trial)["schedule_preview"]["lines"]
        self.assertEqual([line["after"]["planned_doses"] for line in tried], [27, 28])
        self.assertEqual((reread(corrected), registered(corrected)), ([28, 28], [doses(LAST, 55), z]))

        # 薬剤師がAだけを14日に直して登録する。事務は保存できず、再読すると27回でZは28回のまま。
        lines = deepcopy(corrected["lines"])
        lines[0]["days"] = 14
        # 画面と同じく変更指示も送り直す。前の指示は訂正として取り消す。
        shorten = {"id": corrected["prescription_id"], "expected_version": corrected["version"],
                   "values": {"lines": lines, "prep_groups": corrected["prep_groups"], "mixes": corrected["mixes"],
                              "medication_changes": corrected["medication_changes"],
                              "medication_withdrawals": [{"number": n, "reason": "correction"}
                                                         for n in range(1, len(corrected["medication_changes"]) + 1)]}}
        shorten["expected_digest"] = self.call("薬剤師", "prescription.preview", shorten)["digest"]
        self.refused("事務", "prescription.update", shorten, error="pharmacist_required")
        shortened = self.call("薬剤師", "prescription.update", shorten)["record"]
        self.assertEqual((reread(shortened), registered(shortened)), ([14, 28], [doses("2027-01-17", 27), z]))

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

    def test_a06_correction_that_unconfirms_the_previous_period_drops_the_candidate(self):
        data = replay("A06")
        keys = list(data["lines"])
        ended = data["events"][0]["detail"]["ended_on"]
        issued = data["entry"]["issued_on"]
        for route in ("do", "manual"):
            with self.subTest(route=route):
                self.patient()
                old = self.previous(data, keys)
                # 訂正の前は確定した前回から候補が出る。事務はその候補の登録要求を確認まで進める。
                if route == "do":
                    body = self.do_body(data, old, keys, issued=issued)
                    plan, _ = self.starts(body)
                    body = self.take_proposal(body, plan)
                else:
                    values = self.manual(issued, data, keys)
                    request, offered, plan = self.choose(values)
                    body = self.adopt(values, request, offered, plan)
                self.assertEqual(self.proposed(plan), {n: (FIRST, LAST) for n in (1, 2)})
                prepared = self.reviewed("事務", body)

                # 薬剤師が前回の開始日だけを訂正する。終了日は同じでも確定が外れる。
                dates = {key: {"started_on": "2026-12-06", "ended_on": ended} for key in keys}
                edit = {"id": old["prescription_id"], "expected_version": old["version"],
                        "values": {"lines": self.drugs(data, keys, **dates), "prep_groups": [], "mixes": []}}
                edit["expected_digest"] = self.call("薬剤師", "prescription.preview", edit)["digest"]
                corrected = self.call("薬剤師", "prescription.update", edit)["record"]
                self.assertIsNone(corrected["period_confirmed_at"])
                # 前回Doは複製元の版の不一致、手入力は持ち越し案の照合で止まる。どちらも何も書かない。
                if route == "do":
                    self.refused("事務", "prescription.create", prepared, status=409, error="version_conflict")
                else:
                    self.refused("事務", "prescription.create", prepared, error="invalid_fields", fields=["carryover"])

                # 同じ入力を開き直すと参考日だけになり、登録して再読しても開始日は空のまま。
                if route == "do":
                    body = self.do_body(data, corrected, keys, issued=issued)
                    plan, rows = self.starts(body)
                else:
                    values = self.manual(issued, data, keys)
                    request, offered, plan = self.choose(values)
                    body = self.adopt(values, request, offered, plan)
                    rows = {row["position"]: row for row in plan["lines"]}
                self.assertIsNone(plan["carryover"])
                for n in (1, 2):
                    self.check_start(rows[n], "reference_only", FIRST, ended, "period_unconfirmed")
                saved = self.create(body)
                self.assertEqual(self.periods(self.reread(saved)), [(None, None)] * 2)
                self.assertEqual(self.created_by(saved), ([], [], None))
