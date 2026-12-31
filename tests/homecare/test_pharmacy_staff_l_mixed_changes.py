"""#1735 薬剤師の変更確認。L01・L02 に独立の頓用・混合・注射を1つずつ重ねる。すべて合成。

重ねる薬は今回の変更の対象外で、前回の保存内容をそのまま写して渡す。量と時点は打ち直さない。
L01 の期間確定は全行の開始日を求めるので、重ねる薬の開始日だけは今回の処方日にする。
L01 は B の夕からの置換・A の残薬7日分の使用・臨時 C を同じ処方にする。
L02 は直前版から A を外した処方の次の回で、A が自動で戻らないことを見る。
操作は薬剤師の職員で公開 API の関数を呼ぶ。HTTP の要求処理と画面は通さない。
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_reconciliation as reconciliation
from pharmacy_zero_dispense_followups import evaluate
from rx_testkit import line
from rx_timeline_cases import replay
from test_pharmacy_medication_changes import _drug, _item, _ref, _world
import test_pharmacy_omission_timeline_cl as omission

OLD_DAY, FIRST, END, TEMP_END = "2026-12-07", "2027-01-04", "2027-01-31", "2027-01-06"
# 重ねる薬の行に保存された値。版ごとの位置と剤番号は比べない。
MOVED = ("position", "rp_no", "mix_no", "started_on")


def _instruction(kind, scope, number, **value):
    return {"kind": kind, "targets": [{"scope": scope, "number": number}], "origin": {"kind": "manual"},
            "status": "confirmed", "value": value}


def _grams(amount):
    return {"amount": str(amount), "unit": "g", "basis": "product", "meaning": "total"}


def _prn(position, rp):
    rows = [line("合成頓用P", rp, form="2", amount="1", unit="錠", times=10, drug_code="690000041")]
    item = _instruction("schedule", "line", position, pattern="prn_conditional", condition="合成の疼痛時",
                        min_interval_hours=6, quantity={"amount": "1", "unit": "錠", "basis": "product",
                                                        "meaning": "single"})
    return rows, [], [item]


def _mix(position, rp):
    rows = [line(f"合成外用{name}", rp, form="3", amount=str(amount), unit="g", total_quantity=amount,
                 total_unit="g", drug_code=f"6900000{code}", mix_no=1)
            for name, amount, code in (("甲", 10, 51), ("乙", 20, 52))]
    item = _instruction("topical_mix", "mix", 1, components=[
        {"line_no": position, "quantity": _grams(10)}, {"line_no": position + 1, "quantity": _grams(20)}],
        finish_quantity=_grams(30), site={"location": "前腕", "laterality": "left"})
    return rows, [{"mix_no": 1, "rp_no": rp, "ratio_text": "1:2", "note": ""}], [item]


def _injection(position, rp):
    rows = [line("合成自己注射Q", rp, form="5", amount="2", unit="本", total_quantity=2, total_unit="本",
                 route="subcutaneous", drug_code="690000061")]
    item = _instruction("injection", "line", position, route="subcutaneous", technique="self_injection",
                        device="pen", dispensed_units={"count": 2, "unit": "本"})
    return rows, [], [item]


EXTRAS = {"頓用": _prn, "混合": _mix, "注射": _injection}


def _kept(row):
    return {key: value for key, value in row.items() if key not in MOVED}


def _retarget(items, numbers, origin):
    """保存済みの指示を、今回の行番号へ付け替えて写す。値は変えない。"""
    moved = deepcopy(items)
    for item in moved:
        item["origin"] = {"kind": "prescription", "id": origin["prescription_id"], "version": origin["version"]}
        for target in item["targets"]:
            if target["scope"] == "line":
                target["number"] = numbers[target["number"]]
        for part in item["value"].get("components", ()):
            part["line_no"] = numbers[part["line_no"]]
    return moved


def _values_of(items):
    return [(item["kind"], item["status"], item["value"]) for item in items]


def _components(item):
    return [(part["quantity"]["amount"], part["quantity"]["unit"]) for part in item["value"]["components"]]


class _Base(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "l.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def stored(self, record):
        return prescriptions.prescription(self.db, record["prescription_id"])

    def extra_rows(self, record, rows):
        names = {row["drug_name"] for row in rows}
        return [row for row in self.stored(record)["lines"] if row["drug_name"] in names]

    def assert_extra_amounts(self, label, record):
        """重ねた薬の処方量と配合量。合成の入力値そのものと照合する。"""
        rows = self.extra_rows(record, EXTRAS[label](1, 1)[0])
        item, = self.stored(record)["instructions"]
        amounts = [(row["dosage"]["amount"], row["dosage"]["unit"]) for row in rows]
        if label == "頓用":
            self.assertEqual((amounts, [row["times"] for row in rows]), ([("1", "錠")], [10]))
            self.assertEqual((item["value"]["quantity"]["amount"], item["value"]["min_interval_hours"]), ("1", 6))
        elif label == "混合":
            self.assertEqual(amounts, [("10", "g"), ("20", "g")])
            self.assertEqual([(row["total_quantity"], row["total_unit"]) for row in rows], [(10, "g"), (20, "g")])
            self.assertEqual(_components(item), [("10", "g"), ("20", "g")])
            self.assertEqual(item["value"]["finish_quantity"]["amount"], "30")
        else:
            self.assertEqual((amounts, [(row["total_quantity"], row["total_unit"]) for row in rows]),
                             ([("2", "本")], [(2, "本")]))
            self.assertEqual(item["value"]["dispensed_units"], {"count": 2, "unit": "本"})


class L01WithIndependentDrug(_Base):
    def previous(self, label):
        """A・B・D の内服と、重ねる薬。薬剤師が期間を確定した版を前回にする。"""
        rows, mixes, instructions = EXTRAS[label](4, 4)
        drugs = [_drug(key, rp, started_on=OLD_DAY, ended_on="2027-01-03")
                 for key, rp in (("A", 1), ("B", 2), ("D", 3))]
        rows = [dict(row, started_on=OLD_DAY) for row in rows]
        old = self.w.create(OLD_DAY, drugs + rows, mixes=mixes, instructions=instructions)
        return self.w.write("prescription.confirm-periods", {
            "id": old["prescription_id"], "expected_version": old["version"]})["record"]

    def body(self, old):
        """今回の入力。重ねる薬は前回の保存行と指示を写すだけにする。"""
        saved = self.stored(old)
        copied = [{key: value for key, value in row.items() if key in prescriptions.LINE_FIELDS}
                  | {"rp_no": 5, "started_on": FIRST, "direction": row["direction"], "dosage": row["dosage"]}
                  for row in saved["lines"][3:]]
        mixes = [{**mix, "rp_no": 5} for mix in saved["mixes"]]
        numbers = {4 + n: 5 + n for n in range(len(copied))}
        lines = [_drug("A", 1, started_on=FIRST, ended_on=END),
                 _drug("B", 2, slots=("evening",), started_on=FIRST, ended_on=END),
                 _drug("D", 3),
                 _drug("C", 4, days=3, started_on=FIRST, ended_on=TEMP_END), *copied]
        changes = [_item("replace", role="continue", position=2, previous=_ref(old, 2), start=FIRST,
                         first_timing="evening", ends_on=END),
                   _item(position=4, start=FIRST, ends_on=TEMP_END)]
        values = self.w.values(FIRST, lines, changes=changes, mixes=mixes, copied_from=old["prescription_id"],
                               instructions=_retarget(saved["instructions"], numbers, old))
        return {"values": values, "expected_source_version": old["version"],
                "expected_previous_key": f"source:{old['source_id']}"}

    def register(self, old):
        """次回定期の試算で D の期間を受け取り、薬剤師が期間を一度だけ確定して保存する。"""
        body = self.body(old)
        carry = self.w.write("prescription.preview", {**body, "regular_starts": True})["regular_starts"]["carryover"]
        target, = [t for t in carry["targets"] if t["target"]["number"] == 3]
        self.assertEqual([t["target"]["number"] for t in carry["targets"]], [3])
        body["values"]["lines"][2].update(started_on=target["on"], ended_on=target["through"])
        self.assertEqual((target["on"], target["through"]), (FIRST, END))
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        count = len(body["values"]["lines"])
        body.update(carryover=carry, expected_patient_version=version,
                    period_context={"generation": 1, "auto_used": True},
                    period_origins=[{"origin": "auto" if n == 3 else "manual"} for n in range(1, count + 1)])
        before = self.db.total_changes
        shown = self.w.write("prescription.preview", body)
        self.assertEqual(self.db.total_changes, before)
        request = self.w.request(**body, expected_period_digest=shown["period_review"]["digest"],
                                 confirm_periods=True)
        return self.w.write("prescription.create", request)["record"], shown

    def test_evening_change_residual_and_temporary_leave_the_independent_drug_alone(self):
        for label in EXTRAS:
            with self.subTest(extra=label):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old = self.previous(label)
                old_saved = self.stored(old)
                residual = self.w.write("residual.save", {"values": {
                    "patient_id": self.w.pid, "drug_name": "合成薬A", "code_system": "mhlw_medicine",
                    "drug_code": "690000001", "quantity": 7, "unit": "錠", "reuse": True}})["record"]

                saved, shown = self.register(old)
                # 試算の差分と印は B の時点と臨時 C の2件だけ。重ねた薬には同じ注意が付かない。
                self.assertEqual([text[:7] for text in shown["differences"]], ["変更 合成薬B", "追加 合成薬C"])
                marks = shown["marks"]
                self.assertEqual([(row["position"], row["state"]) for row in marks["lines"]],
                                 [(2, "changed"), (4, "added")])
                self.assertEqual((marks["missing"], marks["groups"], marks["mixes"]), ([], [], []))
                comparison = shown["instruction_comparison"]
                self.assertEqual((comparison["status"], [item["status"] for item in comparison["items"]]),
                                 ("same", ["same"]))
                self.w.write("residual.use", {
                    "item_key": residual["item_key"], "expected_version": residual["version"],
                    "prescription": saved["prescription_id"], "prescription_version": saved["version"], "days": 7})

                before = self.db.total_changes
                rx = self.stored(saved)
                self.assertEqual((rx["version"], rx["period_confirmed_by"]), (2, self.w.actor))
                a, b, d, c, *extra = rx["lines"]
                self.assertEqual((a["days"], a["timings"], a["started_on"], a["ended_on"]),
                                 (28, ["morning"], FIRST, END))
                self.assertEqual((b["days"], b["timings"], b["started_on"], b["ended_on"]),
                                 (28, ["evening"], FIRST, END))
                self.assertEqual((c["days"], c["started_on"], c["ended_on"]), (3, FIRST, TEMP_END))
                self.assertEqual((d["days"], d["timings"]), (28, ["morning"]))
                self.assertEqual([(row["dosage"]["amount"], row["dosage"]["unit"]) for row in (a, b, c, d)],
                                 [("1", "錠")] * 4)
                # 変更の記録は B と C の2件だけ。重ねた薬には付かない。
                self.assertEqual([(item["position"], item["relation"]) for item in rx["medication_changes"]],
                                 [(2, "replace"), (4, "none")])
                self.assertEqual([_kept(row) for row in extra], [_kept(row) for row in old_saved["lines"][3:]])
                self.assertEqual([(row["started_on"], row["ended_on"]) for row in extra], [(FIRST, None)] * len(extra))
                self.assertEqual(_values_of(rx["instructions"]), _values_of(
                    _retarget(old_saved["instructions"], {4 + n: 5 + n for n in range(len(extra))}, old)))
                self.assertEqual([(mix["ratio_text"], mix["note"]) for mix in rx["mixes"]],
                                 [(mix["ratio_text"], mix["note"]) for mix in old_saved["mixes"]])
                self.assert_extra_amounts(label, saved)

                supply = reconciliation.read(self.db, self.w.pid, rx["prescription_id"], actor=self.w.actor,
                                             allowed=None, registry=kit.REGISTRY, expected_version=rx["version"])
                self.assertEqual([row["active_days"] for row in supply["lines"]], [7] + [None] * (3 + len(extra)))
                use, = supply["uses"]
                self.assertEqual((use["drug_key"], use["suggested_days"]), ("690000001", 7))

                impact = pharmacy_api.read(
                    self.db, "change-impact",
                    {"patient": self.w.pid, "prescription": rx["prescription_id"], "version": rx["version"]},
                    registry=kit.REGISTRY, allowed=None,
                    actor_context={"staff_id": self.w.actor, "resident": True, "auth_method": "session"})
                # 影響先は今回の指図と A の残薬だけ。重ねた薬の行を指す項目はない。
                self.assertEqual([(item["kind"], item.get("position")) for item in impact["items"]],
                                 [("order", None), ("residual", 1)])
                self.assertEqual(self.stored(old), old_saved)
                self.assertEqual(self.db.total_changes, before)

                # 注記だけの訂正では、期間の確定し直しを求めない。
                fields = {key: deepcopy(rx[key]) for key in ("lines", "prep_groups", "mixes", "instructions",
                                                             "medication_changes")}
                fields["lines"] = [{key: value for key, value in row.items() if key in prescriptions.LINE_FIELDS}
                                   | {"direction": row["direction"], "dosage": row["dosage"]}
                                   for row in fields["lines"]]
                fields["note"] = "合成の注記訂正"
                view = self.w.write("prescription.preview", {
                    "values": fields, "id": rx["prescription_id"], "expected_version": rx["version"]})
                self.assertTrue(view["period_confirmation_kept"])
                self.w.update(rx, **fields)
                again = self.stored(saved)
                self.assertEqual((again["version"], again["note"], again["period_confirmed_by"],
                                  again["period_confirmed_at"]),
                                 (3, "合成の注記訂正", self.w.actor, rx["period_confirmed_at"]))
                self.assertEqual([_kept(row) for row in again["lines"]], [_kept(row) for row in rx["lines"]])
                self.assertEqual(again["instructions"], rx["instructions"])
                self.assert_extra_amounts(label, saved)


class L02WithIndependentDrug(omission.OmissionWithoutRecordProductRoute):
    """L02 の調整記録がない製品の経路。重ねる薬は3つの版で同じ内容にする。

    基底の試験は import 先で実行するので、ここでは組立てだけを借りる。
    """
    test_c05_previous_listing_shows_only_the_missing_drug_and_never_revives_it = None
    test_l02_missing_drug_is_not_restored_from_an_older_prescription = None
    stored = _Base.stored
    extra_rows = _Base.extra_rows
    assert_extra_amounts = _Base.assert_extra_amounts

    def test_missing_a_stays_missing_and_the_independent_drug_is_copied_unchanged(self):
        case = replay("L02")
        day = case["entry"]["issued_on"]
        earlier = {"started_on": omission.SOURCE_DAY, "ended_on": "2026-12-06"}
        later = self.previous_period(case)
        for label, build in EXTRAS.items():
            with self.subTest(extra=label):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]

                def content(keys, period):
                    rows, mixes, instructions = build(len(keys) + 1, len(keys) + 1)
                    return {"lines": omission._drugs(case, *keys, period=period) + rows,
                            "prep_groups": omission._groups(case, *keys), "mixes": mixes,
                            "instructions": instructions}

                def create(on, period):
                    fields = content(("A", "Z"), period)
                    return self.w.create(on, fields.pop("lines"), **fields, **self.site(case))

                source = create(omission.SOURCE_DAY, earlier)
                previous = create(case["previous"]["issued_on"], later)
                previous = self.w.update(previous, **content(("Z",), later))
                history = [self.stored(source), self.stored(previous)]
                saved_extra = [_kept(row) for row in history[1]["lines"][1:]]

                fields = content(("Z",), {})
                values = self.w.values(day, fields.pop("lines"), copied_from=previous["prescription_id"],
                                       **{**fields, "instructions": _retarget(
                                           history[1]["instructions"], {n: n for n in range(1, 4)}, previous)},
                                       **self.site(case))
                body = {"values": values, "expected_source_version": previous["version"]}
                sent, before = deepcopy(values), self.db.total_changes
                shown = self.w.write("prescription.preview", {**body, "next_regular_outlook": True})
                self.assertEqual((self.db.total_changes, values), (before, sent))
                names = [row["drug_name"] for row in history[1]["lines"][1:]]
                self.assertEqual([row["drug_name"] for row in shown["lines"]], [case["lines"]["Z"]["name"], *names])
                self.assertEqual(shown["differences"], [])
                self.assertEqual(shown["marks"], {"lines": [], "missing": [], "groups": [], "mixes": []})
                comparison = shown["instruction_comparison"]
                self.assertEqual((comparison["status"], [item["status"] for item in comparison["items"]]),
                                 ("same", ["same"]))

                record = self.w.write("prescription.create", self.w.request(
                    values, expected_source_version=previous["version"]))["record"]
                rx = self.stored(record)
                self.assertEqual((rx["entry_method"], rx["copied_from"]), ("copy", previous["prescription_id"]))
                z, *extra = rx["lines"]
                spec = case["lines"]["Z"]
                self.assertEqual((z["drug_name"], z["dosage"]["amount"], z["days"], z["timings"]),
                                 (spec["name"], spec["daily"], spec["days"], spec["timings"]))
                self.assertEqual([_kept(row) for row in extra], saved_extra)
                self.assertEqual(_values_of(rx["instructions"]), _values_of(history[1]["instructions"]))
                self.assertEqual([(g["kind"], g["positions"]) for g in rx["prep_groups"]], [("separate", [1])])
                self.assert_extra_amounts(label, record)
                offered, = self.w.regular("2027-02-01")
                self.assertNotIn("合成薬A", [row["line"]["drug_name"] for row in offered["rows"]])
                self.assertEqual([self.stored(source), self.stored(previous)], history)

                # 明示の非交付記録を渡した純粋判定も、候補は A の行だけ。DB と API は通らない。
                papers = [omission._paper(case, source["prescription_id"], omission.SOURCE_DAY, history[0]["lines"]),
                          omission._paper(case, previous["prescription_id"], case["previous"]["issued_on"],
                                          history[1]["lines"], version=previous["version"]),
                          omission._paper(case, record["prescription_id"], day, rx["lines"])]
                adjustment = dict(omission._record(papers[1], "removed"),
                                  source_prescription_id=source["prescription_id"])
                result = evaluate(7, record["prescription_id"], prescriptions=papers, adjustments=[adjustment],
                                  decisions=[], confirmations=[])
                self.assertEqual([(c["source_prescription_id"], c["source_position"]) for c in result["candidates"]],
                                 [(source["prescription_id"], 1)])
                self.assertEqual((result["references"], result["unresolved"]), ([], []))
