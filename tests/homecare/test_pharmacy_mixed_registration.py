"""#1793 L01、L02、L04 の派生。合成20薬の登録から指図・次回定期・中断後の再照合まで。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_entry_summary as entry_summary
import pharmacy_evidence_resume as resume
from test_pharmacy_medication_changes import _drug, _item, _world


# A は残薬あり、B は夕、C は臨時、D は定期、E は B の同包薬。F は今回に行がない。
_PRIOR = "ABDEFGHIJKLMNOPQRSTU"
_NOW = "ABCDEGHIJKLMNOPQRSTU"


def _lines(keys, *, previous=False):
    lines = []
    for n, key in enumerate(keys, 1):
        slots = ("morning", "evening") if key == "A" else ("evening",) if key in "BE" else ("morning",)
        dates = {"started_on": "2026-12-13", "ended_on": "2027-01-09"} if previous else {}
        lines.append(_drug(key, n, slots=slots, days=3 if key == "C" else 28,
                           amount=str(len(slots)), one_pack=key in "ABE", **dates))
    return lines


def _group(number, kind, positions, *timings):
    return dict(group_no=number, kind=kind, positions=positions, timings=list(timings))


class MixedRegistration(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "mixed.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        self.earlier = self.w.create("2026-11-15", _lines(_PRIOR))
        self.old = self.w.create("2026-12-13", _lines(_PRIOR, previous=True), prep_groups=[
            _group(1, "one_pack", [1], "morning", "evening"), _group(2, "one_pack", [2, 4], "evening")])
        self.w.create("2027-01-05", [_drug("Z", days=3)], kind="temporary", institution="合成別施設")

    def draft(self, *, confirmed):
        if confirmed:
            self.old = self.w.write("prescription.confirm-periods", dict(
                id=self.old["prescription_id"], expected_version=self.old["version"]))["record"]
        groups = [_group(1, "separate", [1], "morning", "evening"),
                  _group(2, "one_pack", [2, 5], "evening"), _group(3, "crush", [2], "evening")]
        values = self.w.values("2027-01-10", _lines(_NOW), copied_from=self.old["prescription_id"],
                               prep_groups=groups, changes=[_item(position=3, start="2027-01-10", ends_on="2027-01-12")])
        return dict(values=values, expected_source_version=self.old["version"],
                    expected_previous_key=f"source:{self.old['source_id']}")

    def check_preview(self, body):
        original, before = deepcopy(body), self.db.total_changes
        result = self.w.write("prescription.preview", dict(body, entry_summary=True, regular_starts=True))
        self.assertEqual((body, self.db.total_changes), (original, before))
        summary = result["entry_summary"]
        totals = summary["dispensing"]
        self.assertEqual((totals["total_drugs"], totals["same_count"], totals["changed_count"],
                          totals["new_only_count"], totals["uncomparable_count"]), (20, 17, 2, 1, 0))
        groups = summary["references"]
        self.assertEqual([r["position"] for r in groups["dispensing_changed"]], [1, 2])
        self.assertEqual([r["position"] for r in groups["new_only"]], [3])
        self.assertIn(5, [r["position"] for r in groups["dispensing_same"]])
        previous = summary["previous_only"]
        self.assertEqual((previous["total_count"], previous["asserted_discontinued"]), (1, False))
        self.assertEqual([item["drug_name"] for item in previous["items"]], ["合成薬F"])
        return result["regular_starts"]

    def test_l02_previous_name_is_tied_to_edition_and_comparison_order(self):
        previous = dict(prescription_id=8, version=3, lines=[dict(drug_name="合成薬F", position=42)])
        missing = dict(position=1, state="missing", text="前回だけの薬の説明")
        for key, version, expected in ((8, 3, "合成薬F"), (8, 2, missing["text"]), (9, 3, missing["text"])):
            with self.subTest(key=key, version=version):
                mark = dict(missing, prescription_id=key, version=version)
                result = entry_summary.summarize_entry(self.w.values("2027-01-10", _lines("A")), comparison={
                    "previous": previous, "state": "ok", "marks": {"missing": [mark], "lines": []}})
                row, = result["previous_only"]["items"]
                self.assertEqual(row["drug_name"], expected)
                self.assertEqual(row["source"]["position"], 1)

    def test_l01_changing_package_membership_does_affect_the_companion(self):
        body = self.draft(confirmed=False)
        body["values"]["prep_groups"][1:] = [
            _group(2, "separate", [2], "evening"), _group(3, "one_pack", [5], "evening")]
        summary = self.w.write("prescription.preview", dict(body, entry_summary=True))["entry_summary"]
        self.assertEqual([r["position"] for r in summary["references"]["dispensing_changed"]], [1, 2, 5])
        self.assertEqual(summary["dispensing"]["same_count"], 16)

    def test_l01_unconfirmed_previous_gives_no_start(self):
        self.assertIsNone(self.check_preview(self.draft(confirmed=False))["carryover"])

    def test_l01_only_confirmed_regular_lines_continue(self):
        plan = self.check_preview(self.draft(confirmed=True))
        starts = {item["target"]["number"]: item["on"] for item in plan["carryover"]["targets"]}
        self.assertEqual(starts[4], "2027-01-10")
        self.assertNotIn(3, starts)

    def registered(self):
        body = self.draft(confirmed=True)
        plan = self.check_preview(body)
        origins = [dict(origin="unknown_draft") for _ in _NOW]
        for target in plan["carryover"]["targets"]:
            n = target["target"]["number"] - 1
            body["values"]["lines"][n].update(started_on=target["on"], ended_on=target["through"])
            origins[n]["origin"] = "auto"
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        body.update(period_origins=origins, period_context=dict(generation=1, auto_used=True),
                    expected_patient_version=version, carryover=plan["carryover"])
        period = self.w.write("prescription.preview", body)["period_review"]
        self.assertTrue(period["can_register"])
        self.assertFalse(period["initial_checked"])
        request = self.w.request(**body, expected_period_digest=period["digest"])
        self.original_request = deepcopy(request)
        saved = self.w.write("prescription.create", request)["record"]
        before = self.db.total_changes
        repeat = self.w.write("prescription.create", request)["record"]
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(saved, repeat)
        self.assertIsNone(saved["period_confirmed_at"])
        self.assertEqual(saved["lines"][3]["started_on"], "2027-01-10")
        self.assertFalse(saved["lines"][2].get("started_on"))
        return saved

    def order(self, rx, actor):
        key, = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                               (rx["prescription_id"],))
        session = dict(staff_id=actor, resident=True, auth_method="session")
        return homecare_api.read(self.db, "pharmacy/dispensing.order", dict(id=key[0], part="pharmacist-diff"),
                                 actor_context=session, registry=kit.REGISTRY)["record"]

    def test_l02_retry_and_two_roles_resolve_one_order_and_no_automatic_revival(self):
        saved = self.registered()
        before = self.db.total_changes
        for actor in (self.clerk, self.w.actor, self.w.actor):
            current = self.order(saved, actor)
            self.assertEqual((current["prescription_id"], current["step"]), (saved["prescription_id"], "packaging"))
            self.assertEqual("pharmacist_diff" in current, actor == self.w.actor)
        next_regular = next(row for row in self.w.regular("2027-02-07")
                            if row["prescription_id"] == saved["prescription_id"])
        rows = next_regular["rows"]
        eligible = [row["position"] for row in rows if row["status"] == "eligible"]
        self.assertEqual(next_regular["positions"], eligible)
        by_position = {row["position"]: row["line"]["drug_name"] for row in rows}
        self.assertEqual(len(by_position), len(rows))
        names = [by_position[position] for position in next_regular["positions"]]
        self.assertNotIn("合成薬C", names)
        self.assertNotIn("合成薬F", by_position.values())
        self.assertIn("合成薬D", names)
        self.assertEqual(self.db.total_changes, before)

    def check_after_edit(self, rx, started, *, changed, voided=False):
        before = self.db.total_changes
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.w.write("prescription.create", self.original_request)
        order = self.order(rx, self.w.actor)
        for field in ("order_id", "content_version", "content_digest", "events"):
            self.assertEqual(order[field], started[field], field)
        self.assertEqual(order["voided"], voided)
        if not voided:
            self.assertEqual(order["changed"], changed)
            self.assertEqual(order["current_digest"] != started["content_digest"], changed)
            record, = self.w.read(id=rx["prescription_id"])["items"]
            for field in ("version", "note", "lines"):
                self.assertEqual(record[field], rx[field], field)

        source, = self.w.regular("2027-02-07")
        # 取消後は前回の処方が基点。F はその行で、非交付の根拠はこの例に含めない。
        base = self.old if voided else rx
        self.assertEqual((source["prescription_id"], source["version"]), (base["prescription_id"], base["version"]))
        lines = {row["position"]: row["line"] for row in source["rows"]}
        names = [lines[n]["drug_name"] for n in source["positions"]]
        self.assertEqual(names, ["合成薬" + key for key in (_PRIOR if voided else _NOW.replace("C", ""))])
        self.assertEqual((lines[2]["dosage"]["amount"], lines[2]["days"]),
                         ("1", 28) if voided else (rx["lines"][1]["dosage"]["amount"], rx["lines"][1]["days"]))
        self.assertEqual(self.db.total_changes, before)

    def check_correction_and_void(self, *, amount="1", days=28):
        saved = self.registered()
        initial = self.order(saved, self.clerk)
        self.assertIsNone(initial["content_digest"])
        self.assertEqual([r["reason"] for r in initial["blocked_reasons"]], ["processing_unconfirmed"])
        confirmation = dict(status="confirmed", confirmed_by=self.w.actor, evidence_version="合成版",
                            evidence_date="2027-01-10")
        crush = dict(kind="processing", origin=dict(kind="manual"), status="confirmed", timings=["evening"],
                     targets=[dict(scope="group", number=3)], value=dict(method="crush", confirmation=confirmation))
        values = deepcopy(self.original_request["values"])
        saved = self.w.update(saved, instructions=[crush], medication_changes=values["medication_changes"])
        order = self.order(saved, self.clerk)
        self.assertEqual(order["order_id"], initial["order_id"])
        self.assertEqual(order["blocked_reasons"], [])
        started = self.w.write("dispensing.step", dict(id=order["order_id"], expected_version=order["version"],
                                                       action="start", step="packaging",
                                                       expected_digest=order["current_digest"]), actor=self.clerk)["record"]
        self.assertEqual(started["content_version"], saved["version"])
        noted = self.w.update(saved, note="合成の備考訂正")
        self.assertEqual(noted["note"], "合成の備考訂正")
        self.check_after_edit(noted, started, changed=False)

        # B の変更で粉砕の確認も失効するため、薬剤師が訂正版で確認し直す。
        confirmation["evidence_version"] = "合成訂正版"
        b = values["lines"][1]
        b["dosage"]["amount"] = amount
        if days == 14:
            b.update(days=14, ended_on="2027-01-23")
        corrected = self.w.update(noted, lines=values["lines"], prep_groups=values["prep_groups"],
                                  mixes=[], instructions=[crush], medication_changes=values["medication_changes"])
        for position, (old, new) in enumerate(zip(noted["lines"], corrected["lines"], strict=True), 1):
            if position != 2:
                self.assertEqual(old, new, position)
        line = corrected["lines"][1]
        self.assertEqual((line["drug_name"], line["dosage"]["amount"], line["days"]), ("合成薬B", amount, days))
        self.check_after_edit(corrected, started, changed=True)
        voided = self.w.write("prescription.void", dict(id=corrected["prescription_id"], kind="entry_error",
                                                        expected_version=corrected["version"]))["record"]
        self.check_after_edit(voided, started, changed=True, voided=True)

    def test_l02_started_order_after_dose_correction_and_void(self):
        self.check_correction_and_void(amount="2")

    def test_l02_started_order_after_days_correction_and_void(self):
        self.check_correction_and_void(days=14)

    def test_l04_count_changed_while_away_invalidates_only_the_adopted_target(self):
        saved = self.registered()
        store = resume.Store(clock=lambda: 1000)
        self.enterContext(patch.object(resume, "STORE", store))
        self.enterContext(patch.object(store, "_arm"))
        session = dict(staff_id=self.w.actor, resident=True, auth_method="session", session_tag="synthetic-A")

        def recheck(action, **fields):
            before = self.db.total_changes
            params = dict(action=action, patient_id=self.w.pid, id=saved["prescription_id"],
                          expected_version=saved["version"], **fields)
            reply = homecare_api.write(self.db, "pharmacy/prescription.recheck", params, registry=kit.REGISTRY, allowed=None,
                                       actor_context=session)
            self.assertEqual(before, self.db.total_changes)
            return reply

        stock = dict(patient_id=self.w.pid, drug_name="合成薬A", quantity=7, unit="錠", reuse=True)
        count = self.w.write("residual.save", {"values": stock})["record"]
        prepared = recheck("prepare")
        self.assertEqual(prepared["positions"], list(range(1, 21)))
        selected = [dict(position=n, sources=["counts"]) for n in (1, 2, 4)]
        capture = recheck("capture", expected_revision=prepared["revision"], targets=selected)
        key = capture["recheck_id"]
        self.assertEqual(recheck("compare", recheck_id=key)["status"], "unchanged")
        self.w.write("residual.save", dict(item_key=count["item_key"], expected_version=count["version"],
                                           values={"quantity": 4}))
        compared = recheck("compare", recheck_id=key)
        self.assertEqual(compared["status"], "changed")
        # 夕の同包薬 E は再照合の範囲に含むが、別包 A の残数変更で確認を外さない。
        self.assertEqual(set(compared["targets"]), {1, 2, 4, 5})
        invalidated = {n: r["invalidated_axes"] for n, r in compared["targets"].items() if r["invalidated_axes"]}
        self.assertEqual(invalidated, {1: ["current_quantity"]})
        self.assertEqual(recheck("compare", recheck_id=key), compared)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)
