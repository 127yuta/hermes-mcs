"""固定 L01(2027/1/4 夕の B 置換)の8通りを、登録・並替え・訂正・再読の実経路に通す。すべて合成。

固定条件では旧処方が 1/3 で終わる。旧包の見直し行と回収の事実は、固定条件では期待値にしない。
旧処方を 1/10 まで延ばした派生は別の試験にして、同じ朝の包だった A が見直しの相手に入る違いだけを見る。

固定表と実 API は数え方が違う。
- 版: 表の replays は 2→3→3。API は登録時の期間確定で版2、並替えで3、注記訂正で4になり、再読では増えない。
- 在庫: 表の a1 は 7「日分」。API は数量と単位で持つので、A が1日1回1錠であることから 7錠で記録する。

下書きの持ち越し比較は test_pharmacy_carryover、1/10 夕へずらした派生の登録と旧包の見直し範囲は
test_pharmacy_mixed_residual_registration が扱う。
"""
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_reconciliation as reconciliation
from rx_timeline_cases import CASES, replay
import test_pharmacy_care_transitions as care
from test_pharmacy_medication_changes import _drug, _item, _ref, _world


def _dose(row):
    return (row["dosage"]["amount"], row["dosage"]["unit"], row["per_day"], row["daily_quantity"], row["quantity_unit"])


def _packs(rx):
    """包装の構成を行番号ではなく薬で表す。"""
    names = [row["drug_name"][-1] for row in rx["lines"]]
    return sorted((group["kind"], sorted(names[p - 1] for p in group["positions"]), group["timings"])
                  for group in rx["prep_groups"])


def _line(rx, key):
    """薬1行の保存内容。並替えで変わる位置と剤番号は除く。"""
    row, = [row for row in rx["lines"] if row["drug_name"] == "合成薬" + key]
    return {k: v for k, v in row.items() if k not in ("position", "rp_no")}


def _groups(members):
    return [{"group_no": n, "kind": "one_pack", "positions": positions, "timings": [slot], "label": "", "note": ""}
            for n, (positions, slot) in enumerate(members, 1)]


class FixedTimelineL01(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "l01.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.actor = self.w.actor

    def read(self, route, **params):
        return pharmacy_api.read(self.db, route, params, registry=kit.REGISTRY, allowed=None)

    def previous(self, case, *, days=None, last=None):
        """12/7 開始。B が A と同剤か、同じ朝の包かを派生ごとに変える。既定は固定表の28日分、1/3 まで。"""
        lines, before = case["lines"], case["previous"]
        same = lines["A"]["rp"] == lines["B"]["rp"]
        shared = lines["A"]["group"] == lines["B"]["group"]
        drugs = [_drug(key, rp, usage="1日1回", days=days or lines[key]["days"], started_on=before["started_on"],
                       ended_on=last or before["ended_on"], one_pack=None)
                 for key, rp in (("A", 1), ("B", 1 if same else 2), ("D", 2 if same else 3))]
        members = [([1, 2], "morning")] if shared else [([1], "morning"), ([2], "morning")]
        old = self.w.create(before["issued_on"], drugs, prep_groups=_groups([*members, ([3], "morning")]))
        old = self.w.write("prescription.confirm-periods", {
            "id": old["prescription_id"], "expected_version": old["version"]})["record"]
        order, = [order for order in self.read("dispensing.board")["items"]
                  if order["prescription_id"] == old["prescription_id"]]
        # A physical old pack exists only after it was packed, which also seals the edition it was made from.
        while order["step"] in ("input", "packaging"):
            order = self.w.write("dispensing.step", {"id": order["order_id"], "expected_version": order["version"],
                                                     "step": order["step"], "action": "done"})["record"]
        return old, shared

    def register(self, case, old, *, d_period=("2027-01-04", "2027-01-31")):
        """1/4 の処方。D の開始日だけは製品の持ち越し案を使い、ほかは処方の記載として入力する。"""
        entry, days = case["entry"], case["entry"]["prescribed_days"]
        day, slot = entry["issued_on"], entry["timing"]["B"]
        lines = [_drug("A", 1, usage="1日1回", days=days["A"], started_on=day, ended_on="2027-01-31", one_pack=None),
                 _drug("B", 2, slots=(slot,), usage="1日1回", days=days["B"], started_on=day, ended_on="2027-01-31", one_pack=None),
                 _drug("C", 3, usage="1日1回", days=days["C"], started_on=day, ended_on="2027-01-06", one_pack=None),
                 _drug("D", 4, usage="1日1回", days=days["D"], one_pack=None)]
        changes = [_item(entry["relation"], start=day, first_timing=slot, previous=_ref(old, 2), role="continue",
                         position=2, ends_on="2027-01-31"),
                   _item(start=day, position=3, ends_on="2027-01-06")]
        values = self.w.values(day, lines, changes=changes, copied_from=old["prescription_id"],
                               prep_groups=_groups([([1], "morning"), ([2], slot), ([4], "morning")]))
        body = {"values": values, "expected_source_version": old["version"],
                "expected_previous_key": f"source:{old['source_id']}"}
        carry = self.w.write("prescription.preview", {**body, "regular_starts": True})["regular_starts"]["carryover"]
        offered = [(t["target"]["number"], t["on"], t["through"]) for t in carry["targets"]]
        self.assertEqual(offered, [(4, *d_period)])
        lines[3].update(started_on=offered[0][1], ended_on=offered[0][2])
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        body.update(carryover=carry, expected_patient_version=version,
                    period_context={"generation": 1, "auto_used": True},
                    period_origins=[{"origin": "auto" if n == 4 else "manual"} for n in range(1, 5)])
        review = self.w.write("prescription.preview", body)["period_review"]
        request = self.w.request(**body, expected_period_digest=review["digest"], confirm_periods=True)
        return self.w.write("prescription.create", request)["record"]

    def reordered(self, record, order, **extra):
        """行の並びを替え、行番号を指す指示と包の対象も同じ薬へ付け替えた訂正内容。"""
        rx = prescriptions.prescription(self.db, record["prescription_id"])
        names = [row["drug_name"][-1] for row in rx["lines"]]
        moved = {names.index(key) + 1: n for n, key in enumerate(order, 1)}
        lines = [rx["lines"][names.index(key)] for key in order]
        lines = [{k: v for k, v in row.items() if k in prescriptions.LINE_FIELDS} | {"rp_no": n}
                 for n, row in enumerate(lines, 1)]
        for n, row in enumerate(lines, 1):
            old_row = rx["lines"][names.index(order[n - 1])]
            row.update(direction=old_row["direction"], dosage=old_row["dosage"])
        changes = [{**item, "position": moved[item["position"]]} for item in rx["medication_changes"]]
        groups = [{**group, "positions": sorted(moved[p] for p in group["positions"])} for group in rx["prep_groups"]]
        return rx, dict(lines=lines, medication_changes=changes, prep_groups=groups, mixes=[], **extra)

    def reorder(self, record, order, **extra):
        rx, fields = self.reordered(record, order, **extra)
        return self.w.update(rx, **fields)

    def facts(self, record):
        """薬ごとの用量・時点・期間、包装構成、指示の時点と期間と由来、次回定期の候補を読む。"""
        rx = prescriptions.prescription(self.db, record["prescription_id"])
        names = [row["drug_name"][-1] for row in rx["lines"]]
        rows = {name: (row["days"], row["timings"], row["started_on"], row["ended_on"])
                for name, row in zip(names, rx["lines"])}
        doses = {name: _dose(row) for name, row in zip(names, rx["lines"])}
        changes = {names[item["position"] - 1]: {k: v for k, v in item.items() if k != "position"}
                   for item in rx["medication_changes"]}
        source, = [row for row in self.w.regular("2027-01-07") if row["prescription_id"] == rx["prescription_id"]]
        return rows, doses, _packs(rx), changes, sorted(names[position - 1] for position in source["positions"])

    def supply(self, rx):
        """保存済みの交付記録はなく、残薬の使用を読む。"""
        def read(**options):
            return reconciliation.read(self.db, self.w.pid, rx["prescription_id"], actor=self.actor, allowed=None,
                                       registry=kit.REGISTRY, expected_version=rx["version"], **options)

        plain = read()
        self.assertEqual(plain["basis"]["dispensing_records"], [])
        self.assertTrue(all(row["disp_days"] is None for row in plain["lines"]))
        return plain, read

    def observed(self):
        """旧包の現物記録が指す処方と行。回収の欄はないので、記録しなければ何もない。"""
        return [(t["prescription_id"], t["position"])
                for row in self.read("home-observations", patient=self.w.pid)["items"] for t in row["targets"]]

    def test_fixed_l01_eight_variants_keep_identity_through_reorder_correction_and_reread(self):
        seen, transitions = set(), 0
        for variant in CASES["L01"]["variants"]:
            with self.subTest(variant=variant["id"]):
                self.patient = self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                case = replay("L01", variant["id"])
                lot, stock = case["stock"]
                old, shared = self.previous(case)
                present = lot["state"] == "present"
                seen.add((case["lines"]["A"]["rp"] == case["lines"]["B"]["rp"], shared, present))
                members = [1, 2] if shared else [2]
                self.assertEqual(lot["lines"], ["A", "B"] if shared else ["B"])
                same = case["lines"]["A"]["rp"] == case["lines"]["B"]["rp"]
                self.assertEqual([row["rp_no"] for row in old["lines"]], [1, 1, 2] if same else [1, 2, 3])
                self.assertEqual([_dose(row) for row in old["lines"]], [("1", "錠", 1, 1.0, "錠")] * 3)
                self.assertEqual(_packs(old), [("one_pack", keys, ["morning"]) for keys in
                                               ([["A", "B"], ["D"]] if shared else [["A"], ["B"], ["D"]])])
                # A present pack can be recorded. Collection has no storage, so the other half records nothing.
                if present:
                    care.CareTransitions.observe(self, old, positions=members, ends_on="2027-01-06")
                # 表の 7日分 = 7錠。上で確かめた A の1日量1錠が根拠。
                self.assertEqual((stock["amount"], stock["unit"], old["lines"][0]["daily_quantity"]), (7, "日分", 1.0))
                residual = self.w.write("residual.save", {"values": {
                    "patient_id": self.w.pid, "drug_name": "合成薬A", "code_system": "mhlw_medicine",
                    "drug_code": "690000001", "quantity": stock["amount"], "unit": "錠", "reuse": True}})["record"]
                saved = self.register(case, old)
                self.w.write("residual.use", {"item_key": residual["item_key"], "expected_version": residual["version"],
                                              "prescription": saved["prescription_id"],
                                              "prescription_version": saved["version"],
                                              "days": case["events"][0]["detail"]["days"]})
                before_old = prescriptions.prescription(self.db, old["prescription_id"])
                # Before any correction A's recorded 7 days apply. 21 delivered days are a proposal, never a record.
                plain, read = self.supply(saved)
                self.assertEqual([row["active_days"] for row in plain["lines"]], [7, None, None, None])
                use, = plain["uses"]
                self.assertEqual((use["drug_key"], use["suggested_days"]), ("690000001", 7))
                a = read(explicit_deliveries=[{"position": 1, "days": case["entry"]["delivered_days"]["A"]}])["lines"][0]
                self.assertEqual((a["disp_days"], a["planned_days"]), (21, 28))
                self.assertEqual(read(), plain)
                observed = self.observed()
                self.assertEqual(observed, [(old["prescription_id"], n) for n in members] if present else [])
                # 登録時の期間確定で版2。
                self.assertEqual((saved["version"], saved["period_confirmed_by"]), (2, self.actor))
                expected = self.facts(saved)
                rows, doses, packs, changes, carried = expected
                self.assertEqual(rows, {"A": (28, ["morning"], "2027-01-04", "2027-01-31"),
                                        "B": (28, ["evening"], "2027-01-04", "2027-01-31"),
                                        "C": (3, ["morning"], "2027-01-04", "2027-01-06"),
                                        "D": (28, ["morning"], "2027-01-04", "2027-01-31")})
                self.assertEqual(doses, dict.fromkeys("ABCD", ("1", "錠", 1, 1.0, "錠")))
                self.assertEqual(packs, [("one_pack", ["A"], ["morning"]), ("one_pack", ["B"], ["evening"]),
                                         ("one_pack", ["D"], ["morning"])])
                common = {"starts_on": "2027-01-04", "confirmation": "confirmed", "evidence": "prescription",
                          "timings": []}
                self.assertEqual(changes, {
                    "B": dict(common, relation="replace", role="continue", first_timing="evening",
                              ends_on="2027-01-31", previous=_ref(old, 2)),
                    "C": dict(common, relation="none", role="temporary", ends_on="2027-01-06")})
                self.assertEqual(carried, variant["facts"]["carry"])
                # D は対象外。前回から変わるのは服用期間だけで、訂正しても同じ。
                period = ("started_on", "ended_on")
                self.assertEqual({k: v for k, v in _line(saved, "D").items() if k not in period},
                                 {k: v for k, v in _line(old, "D").items() if k not in period})
                untouched = _line(saved, "D")
                first = prescriptions.prescription(self.db, saved["prescription_id"])
                confirmed = (first["period_confirmed_by"], first["period_confirmed_at"])
                self.assertIsNotNone(confirmed[1])
                record = saved
                for step in case["replays"]:
                    order = step["order"]
                    # The catalog's reread is a display order only: reading never rewrites the stored rows.
                    if step["id"] != "reread":
                        extra = {"note": step["note"]} if "note" in step else {}
                        record = self.reorder(record, order, **extra)
                        stored = order
                    self.assertEqual(record["version"], {"reorder": 3, "correct": 4, "reread": 4}[step["id"]])
                    before = self.db.total_changes
                    self.assertEqual(self.facts(record), expected, step["id"])
                    current = prescriptions.prescription(self.db, record["prescription_id"])
                    self.assertEqual(_line(current, "D"), untouched)
                    self.assertEqual(current["note"], step.get("note", ""))
                    self.assertEqual((current["period_confirmed_by"], current["period_confirmed_at"]), confirmed)
                    self.assertEqual([row["drug_name"][-1] for row in
                                      prescriptions.prescription(self.db, record["prescription_id"])["lines"]], stored)
                    # The old version's use is kept but must be rechecked; it never moves to another row.
                    plain, _ = self.supply(record)
                    self.assertEqual([row["active_days"] for row in plain["lines"]], [None] * 4)
                    kept, = plain["uses"]
                    self.assertEqual((kept["use_id"], kept["drug_key"], kept["suggested_days"], kept["state"],
                                      kept["line_key"], kept["prescription_version"], kept["current_version"]),
                                     (use["use_id"], "690000001", 7, "recheck", None, saved["version"],
                                      record["version"]))
                    self.assertEqual(self.observed(), observed)
                    self.assertEqual(self.db.total_changes, before)
                    transitions += 1
                self.assertEqual(prescriptions.prescription(self.db, old["prescription_id"]), before_old)
        self.assertEqual(seen, set(product((False, True), repeat=3)))
        self.assertEqual(transitions, 24)

    def test_period_confirmation_survives_the_same_order_a_note_and_line_moves(self):
        """同じ順、注記だけ、B と C の位置が動かない入替、B と C の入替の順に訂正する(#1754)。"""
        steps = (("ABCD", ""), ("ABCD", "合成の注記訂正"), ("DBCA", "合成の注記訂正"), ("DCBA", "合成の注記訂正"))
        for variant in CASES["L01"]["variants"]:
            with self.subTest(variant=variant["id"]):
                self.patient = self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                case = replay("L01", variant["id"])
                old, _ = self.previous(case)
                record = self.register(case, old)
                first = prescriptions.prescription(self.db, record["prescription_id"])
                confirmed = (first["period_confirmed_by"], first["period_confirmed_at"])
                self.assertEqual(first["version"], 2)
                self.assertIsNotNone(confirmed[1])
                expected = self.facts(record)
                for version, (order, note) in enumerate(steps, 3):
                    rx, fields = self.reordered(record, list(order), note=note)
                    view = self.w.write("prescription.preview", {
                        "values": fields, "id": rx["prescription_id"], "expected_version": rx["version"]})
                    self.assertFalse(view["carryover_invalidated"])
                    record = self.w.update(rx, **fields)
                    now = prescriptions.prescription(self.db, record["prescription_id"])
                    self.assertEqual(("".join(row["drug_name"][-1] for row in now["lines"]), now["version"]),
                                     (order, version))
                    self.assertEqual(self.facts(record), expected)
                    for key in "ABCD":
                        self.assertEqual(_line(now, key), _line(first, key))
                    self.assertTrue(view["period_confirmation_kept"])
                    self.assertEqual((now["period_confirmed_by"], now["period_confirmed_at"]), confirmed)

    def pack_reviews(self, rx):
        impact = pharmacy_api.read(
            self.db, "change-impact",
            {"patient": self.w.pid, "prescription": rx["prescription_id"], "version": rx["version"]},
            registry=kit.REGISTRY, allowed=None,
            actor_context={"staff_id": self.actor, "resident": True, "auth_method": "session"})
        return [review for row in impact["items"] if row["kind"] == "home" for review in row.get("pack_review", ())]

    def test_derived_old_course_to_january_10_reviews_a_only_when_it_shared_the_pack(self):
        """固定 L01 ではない派生。旧処方だけを 35日分・1/10 までにして、現物を記録した4通りを比べる。

        現物記録がない4通りは、回収の有無を推測することになるので扱わない。
        """
        held = [variant for variant in CASES["L01"]["variants"] if variant["id"].startswith("held-")]
        self.assertEqual(len(held), 4)
        for variant in held:
            with self.subTest(variant=variant["id"]):
                self.patient = self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                case = replay("L01", variant["id"])
                old, shared = self.previous(case, days=35, last="2027-01-10")
                care.CareTransitions.observe(self, old, positions=[1, 2] if shared else [2], ends_on="2027-01-06")
                saved = self.register(case, old, d_period=("2027-01-11", "2027-02-07"))
                before = self.db.total_changes
                reviews = self.pack_reviews(saved)
                self.assertEqual(self.db.total_changes, before)
                now = [r for r in reviews if r["reference"]["change"]["version"] == saved["version"]]
                # 1/4 朝は夕の置換より前なので入らない。回収は記録がないので未確認のまま。
                self.assertEqual([(r["reference"]["date"], r["reference"]["timing"]) for r in now],
                                 [("2027-01-05", "morning"), ("2027-01-06", "morning")])
                for row in now:
                    self.assertEqual(row["reference"]["origin"],
                                     {"prescription_id": old["prescription_id"], "version": old["version"]})
                    self.assertEqual([d["drug_name"] for d in row["changed"]], ["合成薬B"])
                    self.assertEqual([d["drug_name"] for d in row["planned_companions"]],
                                     ["合成薬A"] if shared else [])
                    self.assertEqual((row["group"], row["reasons"]), ("unknown", ["collection_unknown"]))
