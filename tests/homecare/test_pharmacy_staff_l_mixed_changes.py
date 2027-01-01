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
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_reconciliation as reconciliation
from pharmacy_zero_dispense_followups import evaluate
from rx_testkit import line
from rx_timeline_cases import replay
from test_pharmacy_medication_changes import _drug, _item, _ref, _world
import test_pharmacy_omission_timeline_cl as omission

OLD_DAY, FIRST, END, TEMP_END = "2026-12-07", "2027-01-04", "2027-01-31", "2027-01-06"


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
# 定期候補で重ねる薬が要確認になる理由。
REVIEW_REASONS = {"頓用": "prn", "混合": "timing", "注射": "timing"}
# 入力しなかった保存項目の値。期間や服用時点が後から補われたら一致しない。
UNSET = {"dose": "", "days": None, "started_on": None, "ended_on": None, "timings": [], "per_day": None,
         "daily_quantity": None, "quantity_unit": "", "interval_days": None, "usage_read": "manual",
         "one_pack": None, "mixing": None, "comment": "", "times": None, "total_quantity": None, "total_unit": "",
         "route": "", "administration": "", "mix_no": None, "pack_exclusion": "", "pack_exclusion_note": "",
         "kind_source": ""}
# 定期候補の行が返す項目。route や mix_no は含まれない。
CANDIDATE_KEYS = ("drug_name", "code_system", "drug_code", "rp_no", "line_kind", "direction", "usage", "usage_read",
                  "timings", "per_day", "interval_days", "dose", "dosage", "daily_quantity", "quantity_unit",
                  "total_quantity", "total_unit", "days", "times", "started_on", "ended_on")


def _first_saved(rows):
    """重ねる薬の初回保存の全項目。製品が入力から導くのは、混合の mixing と頓用の1回量・総量だけ。"""
    prn = {"dose": "1錠", "total_quantity": 10, "total_unit": "錠"}
    return [{**UNSET, **row, **(prn if row["line_kind"] == "prn" else {}),
             "mixing": True if row.get("mix_no") else None} for row in rows]


def _from_previous(items, previous):
    """写した指示の期待値。対象と値は生成関数のまま、由来だけが前回の版になる。"""
    origin = {"kind": "prescription", "id": previous["prescription_id"], "version": previous["version"]}
    return [dict(item, origin=origin) for item in items]


def _sent(rows, inputs):
    """保存行のうち、入力した項目だけを取り出す。"""
    return [{key: row[key] for key in sent} for row, sent in zip(rows, inputs, strict=True)]


def _same_comparison(label, previous, current):
    kind = {"頓用": "schedule", "混合": "topical_mix", "注射": "injection"}[label]
    return {"status": "same", "items": [{"kind": kind, "status": "same", "changed_axes": [], "uncomparable_axes": [],
                                         "previous_positions": previous, "current_positions": current}]}


class _Base(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "l.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def stored(self, record):
        return prescriptions.prescription(self.db, record["prescription_id"])



class L01WithIndependentDrug(_Base):
    def previous(self, label):
        """A・B・D の内服と、重ねる薬。薬剤師が期間を確定した版を前回にする。"""
        rows, mixes, instructions = EXTRAS[label](4, 4)
        drugs = [_drug(key, rp, started_on=OLD_DAY, ended_on="2027-01-03", usage="1日1回")
                 for key, rp in (("A", 1), ("B", 2), ("D", 3))]
        rows = [dict(row, started_on=OLD_DAY) for row in rows]
        old = self.w.create(OLD_DAY, drugs + rows, mixes=mixes, instructions=instructions)
        old = self.w.write("prescription.confirm-periods", {
            "id": old["prescription_id"], "expected_version": old["version"]})["record"]
        saved = self.stored(old)
        self.assertEqual(_sent(saved["lines"][:3], drugs), drugs)
        self.assertEqual(saved["lines"][3:], _first_saved(rows))
        self.assertEqual((saved["mixes"], saved["instructions"]), (mixes, instructions))
        return old

    def body(self, label, old):
        """今回の入力。重ねる薬は前回の保存行を写し、指示は値を変えず行番号と由来だけを付け替える。"""
        saved = self.stored(old)
        copied = [{key: value for key, value in row.items() if key in prescriptions.LINE_FIELDS}
                  | {"rp_no": 5, "started_on": FIRST, "direction": row["direction"], "dosage": row["dosage"]}
                  for row in saved["lines"][3:]]
        _, mixes, instructions = EXTRAS[label](5, 5)
        lines = [_drug("A", 1, started_on=FIRST, ended_on=END, usage="1日1回"),
                 _drug("B", 2, slots=("evening",), started_on=FIRST, ended_on=END, usage="1日1回"),
                 _drug("D", 3, usage="1日1回"),
                 _drug("C", 4, days=3, started_on=FIRST, ended_on=TEMP_END), *copied]
        changes = [_item("replace", role="continue", position=2, previous=_ref(old, 2), start=FIRST,
                         first_timing="evening", ends_on=END),
                   _item(position=4, start=FIRST, ends_on=TEMP_END)]
        values = self.w.values(FIRST, lines, changes=changes, mixes=mixes, copied_from=old["prescription_id"],
                               instructions=_from_previous(instructions, old))
        return {"values": values, "expected_source_version": old["version"],
                "expected_previous_key": f"source:{old['source_id']}"}

    def register(self, label, old):
        """次回定期の試算で D の期間を受け取り、薬剤師が期間を一度だけ確定して保存する。"""
        body = self.body(label, old)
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
        return self.w.write("prescription.create", request)["record"], shown, body["values"]

    def test_evening_change_residual_and_temporary_leave_the_independent_drug_alone(self):
        for label in EXTRAS:
            with self.subTest(extra=label):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old = self.previous(label)
                old_saved = self.stored(old)
                residual = self.w.write("residual.save", {"values": {
                    "patient_id": self.w.pid, "drug_name": "合成薬A", "code_system": "mhlw_medicine",
                    "drug_code": "690000001", "quantity": 7, "unit": "錠", "reuse": True}})["record"]

                saved, shown, sent = self.register(label, old)
                count = len(old_saved["lines"]) - 3
                before_positions, after_positions = list(range(4, 4 + count)), list(range(5, 5 + count))
                _, mixes, instructions = EXTRAS[label](5, 5)
                instructions = _from_previous(instructions, old)
                extra_expected = [dict(row, rp_no=5, started_on=FIRST) for row in old_saved["lines"][3:]]
                self.assertEqual((shown["mixes"], shown["instructions"], shown["prep_groups"]),
                                 (mixes, instructions, []))
                self.assertEqual(shown["previous"]["prescription_id"], old["prescription_id"])
                self.assertEqual(shown["previous"]["version"], old["version"])
                self.assertEqual(shown["line_pairs"],
                                 [[1, 1], [2, 2], [3, 3], *map(list, zip(before_positions, after_positions))])
                # 試算の差分と印は B の時点と臨時 C の2件だけ。重ねた薬には同じ注意が付かない。
                self.assertEqual(shown["differences"], [
                    "変更 合成薬B（服用時点 朝 → 夕）",
                    "追加 合成薬C 1日量 1錠 内服 合成用法［内訳 服用時点 朝、1日1回］ 3日分"])
                marks = shown["marks"]
                self.assertEqual([(row["position"], row["state"]) for row in marks["lines"]],
                                 [(2, "changed"), (4, "added")])
                self.assertEqual((marks["missing"], marks["groups"], marks["mixes"]), ([], [], []))
                self.assertEqual(shown["instruction_comparison"],
                                 _same_comparison(label, before_positions, after_positions))
                self.w.write("residual.use", {
                    "item_key": residual["item_key"], "expected_version": residual["version"],
                    "prescription": saved["prescription_id"], "prescription_version": saved["version"], "days": 7})

                before = self.db.total_changes
                rx = self.stored(saved)
                self.assertEqual((rx["version"], rx["period_confirmed_by"]), (2, self.w.actor))
                self.assertEqual(_sent(rx["lines"][:4], sent["lines"][:4]), sent["lines"][:4])
                self.assertEqual([(row["one_pack"], row["mixing"], row["mix_no"]) for row in rx["lines"][:4]],
                                 [(None, None, None)] * 4)
                # 重ねた薬は剤番号と開始日だけが変わり、他の保存項目はすべて前回のまま。
                self.assertEqual(rx["lines"][4:], extra_expected)
                self.assertEqual(rx["rp_numbers"], [1, 2, 3, 4] + [5] * count)
                self.assertEqual((rx["mixes"], rx["instructions"], rx["prep_groups"]), (mixes, instructions, []))
                common = {"starts_on": FIRST, "confirmation": "confirmed", "evidence": "prescription", "timings": []}
                self.assertEqual(rx["medication_changes"], [
                    dict(common, position=2, relation="replace", role="continue", first_timing="evening",
                         ends_on=END, previous=_ref(old, 2)),
                    dict(common, position=4, relation="none", role="temporary", ends_on=TEMP_END)])

                supply = reconciliation.read(self.db, self.w.pid, rx["prescription_id"], actor=self.w.actor,
                                             allowed=None, registry=kit.REGISTRY, expected_version=rx["version"])
                use, = supply["uses"]
                self.assertEqual([(row["position"], row["active_days"], row["use_id"]) for row in supply["lines"]],
                                 [(1, 7, use["use_id"])] + [(n, None, None) for n in range(2, 5 + count)])
                self.assertEqual((use["line_key"], use["line_no"], use["rp_no"], use["drug_key"],
                                  use["used_quantity"], use["suggested_days"], use["state"]),
                                 (supply["lines"][0]["line_key"], 1, 1, "690000001", 7, 7, "active"))

                impact = pharmacy_api.read(
                    self.db, "change-impact",
                    {"patient": self.w.pid, "prescription": rx["prescription_id"], "version": rx["version"]},
                    registry=kit.REGISTRY, allowed=None,
                    actor_context={"staff_id": self.w.actor, "resident": True, "auth_method": "session"})
                # 取得できなかった領域はなく、影響先は今回の指図と A の残薬だけ。
                self.assertEqual((impact["unavailable"], impact["more"]), ([], False))
                order, = dispensing.for_prescription(self.db, rx)
                items = [dict(item) for item in impact["items"]]
                for item in items:
                    self.assertGreater(item.pop("at"), 0)
                self.assertEqual(items, [
                    {"kind": "order", "id": order["order_id"], "version": 2, "saved_version": None,
                     "reasons": ["unrecorded"], "group": "unknown", "status": "open", "step": "packaging",
                     "ready": False, "stale": False},
                    {"kind": "residual", "id": use["use_id"], "version": 1, "saved_version": rx["version"],
                     "reasons": ["same"], "group": "history", "item_key": residual["item_key"], "position": 1}])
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
                self.assertEqual((again["version"], again["note"]), (3, "合成の注記訂正"))
                # 注記・版・更新時刻のほかは、行・混合・指示・変更の記録・期間確定まで訂正前と同じ。
                changed = ("version", "note", "updated_at")
                self.assertEqual({k: v for k, v in again.items() if k not in changed},
                                 {k: v for k, v in rx.items() if k not in changed})


class L02WithIndependentDrug(_Base):
    """L02 の調整記録がない製品の経路。重ねる薬は3つの版で同じ内容にする。"""
    site = omission.OmissionWithoutRecordProductRoute.site
    previous_period = omission.OmissionWithoutRecordProductRoute.previous_period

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
                    record = self.w.create(on, fields.pop("lines"), **fields, **self.site(case))
                    self.assertEqual(self.stored(record)["lines"][2:], _first_saved(build(3, 3)[0]))
                    return record

                source = create(omission.SOURCE_DAY, earlier)
                previous = create(case["previous"]["issued_on"], later)
                previous = self.w.update(previous, **content(("Z",), later))
                history = [self.stored(source), self.stored(previous)]
                fields = content(("Z",), {})
                extra_input, mixes, instructions = build(2, 2)
                self.assertEqual(history[1]["lines"][1:], _first_saved(extra_input))
                self.assertEqual((history[1]["mixes"], history[1]["instructions"]), (mixes, instructions))
                instructions = _from_previous(instructions, previous)
                values = self.w.values(day, fields.pop("lines"), copied_from=previous["prescription_id"],
                                       **{**fields, "instructions": instructions}, **self.site(case))
                body = {"values": values, "expected_source_version": previous["version"]}
                sent, before = deepcopy(values), self.db.total_changes
                shown = self.w.write("prescription.preview", {**body, "next_regular_outlook": True})
                self.assertEqual((self.db.total_changes, values), (before, sent))
                names = [case["lines"]["Z"]["name"], *(row["drug_name"] for row in extra_input)]
                positions = list(range(1, len(names) + 1))
                self.assertEqual([row["drug_name"] for row in shown["lines"]], names)
                self.assertEqual((shown["mixes"], shown["instructions"]), (mixes, instructions))
                self.assertEqual(shown["previous"], {
                    "prescription_id": previous["prescription_id"], "version": previous["version"],
                    "issued_on": case["previous"]["issued_on"], **self.site(case)})
                self.assertEqual(shown["line_pairs"], [[n, n] for n in positions])
                self.assertEqual(shown["differences"], [])
                self.assertEqual(shown["marks"], {"lines": [], "missing": [], "groups": [], "mixes": []})
                self.assertEqual(shown["instruction_comparison"],
                                 _same_comparison(label, positions[1:], positions[1:]))
                timings = ["morning"] + [None] * len(extra_input)
                texts = ["今回の朝は別包。次回は要確認"] + ["今回の時点不明は包装指定なし。次回は要確認"] * len(extra_input)

                def entry(n, **more):
                    return dict(position=n, drug_name=names[n - 1], timing=timings[n - 1], source_ref=None, **more)

                self.assertEqual(shown["next_regular_outlook"], {
                    "status": "ready", "zero_dispense_status": "ok", "reason": None, "expanded": True,
                    "owner": "edit",
                    "current": [entry(n, text=texts[n - 1]) for n in positions],
                    "details": [entry(n, label="次回要確認", classification="needs_recheck_next",
                                      reference="dispensing_same", reasons=["period_unconfirmed", "ordinary_carry"],
                                      period_confirmed=False, period_status="unconfirmed", recheck_required=True,
                                      confirmation_only=False) for n in positions]})

                record = self.w.write("prescription.create", self.w.request(
                    values, expected_source_version=previous["version"]))["record"]
                rx = self.stored(record)
                self.assertEqual((rx["entry_method"], rx["copied_from"]), ("copy", previous["prescription_id"]))
                z, *extra = rx["lines"]
                z_input, = omission._drugs(case, "Z")
                self.assertEqual(_sent([z], [z_input]), [z_input])
                self.assertEqual((z["started_on"], z["ended_on"], z["mix_no"]), (None, None, None))
                # 重ねた薬は期間を持たず、保存項目はすべて前回の版と同じ。
                self.assertEqual(extra, history[1]["lines"][1:])
                self.assertEqual((rx["mixes"], rx["instructions"]), (mixes, instructions))
                self.assertEqual(rx["rp_numbers"], [1] + [2] * len(extra))
                self.assertNotIn("medication_changes", rx)
                self.assertIsNone(rx["period_confirmed_by"])
                self.assertEqual([(g["kind"], g["positions"], g["timings"]) for g in rx["prep_groups"]],
                                 [("separate", [1], ["morning"])])
                offered, = self.w.regular("2027-02-01")
                self.assertEqual((offered["prescription_id"], offered["positions"]), (record["prescription_id"], [1]))
                sources = [_first_saved([z_input])[0] | {
                    "rp_no": 1, "per_day": 1, "daily_quantity": 1.0, "quantity_unit": "錠"},
                    *_first_saved(extra_input)]
                checks = [{"timing": "morning", "status": "eligible", "reasons": []}] + [
                    {"timing": "unknown", "status": "review", "reasons": [REVIEW_REASONS[label]]}] * len(extra_input)
                self.assertEqual(offered["rows"], [
                    {"prescription_id": record["prescription_id"], "version": 1, "position": n, "issued_on": day,
                     "line": {key: source_line[key] for key in CANDIDATE_KEYS}, "checks": [check],
                     "references": [], "status": check["status"]}
                    for n, source_line, check in zip(positions, sources, checks, strict=True)])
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
                candidate, = result.pop("candidates")
                self.assertTrue(candidate.pop("revision"))
                self.assertEqual(candidate, {
                    "source_prescription_id": source["prescription_id"], "source_prescription_version": 1,
                    "source_position": 1, "evidence": [{
                        "adjustment_id": 4, "version": 1, "prescription_id": previous["prescription_id"],
                        "prescription_version": previous["version"], "outcome": "removed"}]})
                self.assertEqual(result, {"status": "ok", "current_id": record["prescription_id"],
                                          "issue_versions": [[record["prescription_id"], 1]],
                                          "references": [], "excluded": [], "unresolved": []})
