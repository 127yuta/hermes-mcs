"""#1793 #1874 時点の欄が片側だけ空でも、正式な用法コードで同じ時点と分かる定期薬は開始日を引き継ぐ。すべて合成。

QRは服用時点の欄を持たないので、前回に時点を記録していると今回だけ空になる。
時点を確かめられない用法や別の時点は引き継がない。記録済みの用法と時点は、前回・今回とも書き換えない。
登録の手順は四経路の試験と同じものを使う。
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_settings
from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_usage_master as usage_master
import test_pharmacy_registered_four_routes as routes
from test_pharmacy_medication_changes import _World, _drug

AM, PM = ("morning",), ("evening",)
BLANK = ()
MORNING = ("１日１回朝食後　服用", "1011000400000000")
EVENING = ("１日１回夕食後　服用", "1011040000000000")
TWICE = ("１日２回朝夕食後　服用", "1012040400000000")
CLOCK = ("１日１回８時に　服用", "1031I00000000000")  # 正式コードだが、服用時点は決まらない
FREE = ("合成の独自用法", "0X0XXXXXXXXX0000")


def _qr(usage, per_day):
    """薬Aを1剤だけ書いた院外処方箋の合成QR。服用時点の欄はない。"""
    return ("\r\n".join([
        "JAHIS11", "1,1,9100003,13,合成診療所", "4,1,,合成内科", "5,,,合成 医師", "11,,合成 花子,", "12,2",
        "13,3300101", "22,99989898", "23,TESTPOLICY,TESTID,1,01", "51,5081229",
        "101,1,1,,28", f"111,1,1,,{usage},{per_day}", "201,1,1,1,2,690000001,,1,1,錠",
    ]) + "\r\n\x1a").encode("shift_jis")


def _previous(usage, slots):
    """前回の行。slots が空なら時点を記録せず、1日の回数だけを持つ。"""
    text, code = usage
    row = _drug("A", usage=text, code=code, slots=slots or AM, started_on="2026-12-01", ended_on="2026-12-28")
    if not slots:
        del row["timings"]
        row["per_day"] = 2 if usage == TWICE else 1
    return row


def _recorded(lines):
    """保存された用法と時点。"""
    return [(line["usage"], line["direction"]["code"], line["timings"]) for line in lines]


class RegularCodeTimings(TestCase):
    setUp = routes.RegisteredFourRoutes.setUp
    stop_reading = routes.RegisteredFourRoutes.stop_reading
    draft = routes.RegisteredFourRoutes.draft
    register = routes.RegisteredFourRoutes.register
    confirm = routes.RegisteredFourRoutes.confirm
    patient_version = routes.RegisteredFourRoutes.patient_version
    carryover_request = routes.RegisteredFourRoutes.carryover_request
    rows = routes.RegisteredFourRoutes.rows

    def world(self):
        """四経路と同じ履歴のうち、過去の行にだけ朝の時点を記録する。"""
        row = routes._row
        with patch.object(routes, "_row", lambda *args, **extra: dict(row(*args, **extra), timings=list(AM))):
            return routes.RegisteredFourRoutes.world(self)

    def stored(self, w, rx):
        return routes.prescriptions.prescription(w.db, rx["prescription_id"])

    def single_world(self):
        """前回1件だけを比べるため、他の履歴がない新しいDBを使う。"""
        folder = self.enterContext(TemporaryDirectory())
        db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor, birth_date="1955-01-01")["patient_id"]
        with transaction(db):
            homecare_settings.update_tx(db, REGISTRY, actor, [
                {"key": routes.session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": routes.session.SETTING_CODE, "value": "1349000001", "expected_version": 0},
            ], reason="合成試験", admin=True, resident=True)
        self.addCleanup(self.stop_reading, actor)
        return _World(db, staff_and_patient=(actor, pid))

    def offer(self, previous_usage, previous_slots, current_usage, current_slots=BLANK, *, copies=1):
        """前回を登録して今回のQRを読み、引継ぎの提示を受ける。時点と独自用法は画面で人が入れる。"""
        w = self.single_world()
        saved = w.create("2026-12-01", [dict(_previous(previous_usage, previous_slots), rp_no=n)
                                        for n in range(1, copies + 1)])
        previous = self.confirm(w, saved)
        per_day = 2 if current_usage == TWICE else 1
        draft, = w.write("prescription.scan", {"patient_id": w.pid, "unreadable": 0,
                                               "symbols": [(_qr(current_usage[0], per_day), None)]})["drafts"]
        self.assertIsNone(draft["blocked"])
        values = {k: draft["record"][k] for k in routes.prescriptions.FIELDS if k in draft["record"]}
        values.update(patient_id=w.pid, issued_on=routes.ISSUED, prescription_kind="regular")
        line, = values["lines"]
        self.assertNotIn("timings", line, "QRから服用時点は入らない")
        if current_usage == FREE:
            self.assertEqual(line["direction"]["code"], "", "読取りは独自用法に正式コードを当てない")
            line["usage"] = FREE[0]
            line["direction"]["code"] = usage_master.DUMMY_CODE
        else:
            self.assertEqual(line["direction"]["code"], current_usage[1], "今回は正式な用法コードで読めている")
        if current_slots:
            line["timings"] = list(current_slots)
        body = {"read": {"id": draft["read_id"], "row_ids": [1]},
                "read_carryover": self.carryover_request(previous, "paper_qr")}
        shown = w.write("prescription.preview", dict(body, values=values, regular_starts=True))
        return w, previous, values, body, shown

    def assert_registers(self, usage, previous_slots, current_slots):
        w, previous, values, body, shown = self.offer(usage, previous_slots, usage, current_slots)
        plan = shown["regular_starts"]["carryover"]
        self.assertIsNotNone(plan, (shown["regular_starts"]["lines"], shown["read_carryover"]["comparisons"]))
        self.assertEqual(plan["prescription_id"], previous["prescription_id"])
        self.assertEqual([(t["source"]["number"], t["target"]["number"], t["on"], t["through"])
                          for t in plan["targets"]], [(1, 1, *routes.TERM)])
        values["lines"][0].update(started_on=routes.TERM[0], ended_on=routes.TERM[1])
        body["read_carryover"].update(adopted={}, candidate_digest=shown["read_carryover"]["candidate_digest"])
        body.update(values=values, carryover=plan, expected_patient_version=self.patient_version(w),
                    period_context={"generation": 1, "auto_used": True}, period_origins=[{"origin": "auto"}])
        reviewed = w.write("prescription.preview", body)
        rx = w.write("prescription.create", w.request(
            **body, expected_period_digest=reviewed["period_review"]["digest"]))["record"]
        saved = self.stored(w, rx)
        self.assertEqual(_recorded(saved["lines"]), [(*usage, sorted(current_slots))])
        self.assertEqual((saved["lines"][0]["started_on"], saved["lines"][0]["ended_on"]), routes.TERM)
        self.assertEqual(saved["read_source_kind"], "rx")
        self.assertEqual(self.stored(w, previous), previous, "前回の記録は変えない")

    def test_recorded_morning_and_blank_qr_register_the_same_evidence_and_period(self):
        for route in ("paper_qr", "techo_qr"):
            with self.subTest(route=route):
                w, history, rx = self.register(route)
                self.assertEqual(_recorded(rx["lines"]), [(*MORNING, [])] * 2)
                self.assertEqual([(line["started_on"], line["ended_on"]) for line in rx["lines"]], [routes.TERM] * 2)
                self.assertEqual(rx["read_source_kind"], {"paper_qr": "rx", "techo_qr": "techo"}[route])
                for name, before in history.items():
                    self.assertEqual(self.stored(w, before), before, name)
                self.assertEqual(_recorded(history["last"]["lines"]), [(*MORNING, list(AM))] * 2)

    def test_recorded_morning_evening_and_blank_qr_register_the_period(self):
        self.assert_registers(TWICE, ("morning", "evening"), BLANK)

    def test_blank_previous_and_recorded_current_register_the_period(self):
        for usage, slots in ((MORNING, AM), (TWICE, ("morning", "evening"))):
            with self.subTest(usage=usage[0]):
                self.assert_registers(usage, BLANK, slots)

    def assert_not_carried(self, w, previous, values, shown):
        self.assertIsNone(shown["regular_starts"]["carryover"])
        self.assertEqual([(line["decision"], line["reference_started_on"])
                          for line in shown["regular_starts"]["lines"]], [("reference_only", None)])
        self.assertEqual([(line.get("started_on"), line.get("ended_on")) for line in values["lines"]], [(None, None)])
        self.assertEqual(self.stored(w, previous), previous)

    def test_different_or_unverifiable_time_is_not_carried(self):
        for name, before, slots, now in (
                ("朝の記録と夕の用法", MORNING, AM, EVENING),
                ("夕の記録と朝の用法", EVENING, PM, MORNING),
                ("朝夕の記録と朝だけの用法", TWICE, ("morning", "evening"), MORNING),
                ("時刻指定", CLOCK, AM, CLOCK),
                ("独自用法", FREE, AM, FREE),
        ):
            with self.subTest(name):
                w, previous, values, _body, shown = self.offer(before, slots, now)
                self.assert_not_carried(w, previous, values, shown)
                self.assertEqual(_recorded(previous["lines"]), [(*before, sorted(slots))])

    def test_the_same_drug_written_twice_is_not_chosen_by_a_blank_qr(self):
        w, previous, values, _body, shown = self.offer(MORNING, AM, MORNING, copies=2)
        self.assert_not_carried(w, previous, values, shown)
        self.assertEqual([(hold["position"], hold["reason"]) for hold in shown["read_carryover"]["holds"]],
                         [(1, "ambiguous_previous_match")])
        self.assertEqual(_recorded(previous["lines"]), [(*MORNING, list(AM))] * 2)
