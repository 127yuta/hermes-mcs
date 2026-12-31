"""#1886 合成処方だけで共有状態と薬・時点別の読取を検証する。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_next_regular_disclosure as disclosure
import pharmacy_onetime_packaging as pack
import rx_timeline_cases as catalog
from rx_testkit import line
from test_pharmacy_medication_changes import _world
from test_pharmacy_onetime_store import FIRST, SECOND, THIRD, _group, _lines


def drug(name, number, **kw):
    return line(name, drug_code=f"69000000{number}", usage="１日２回朝夕食後　服用", code="1012040400000000", timings=["morning", "evening"], days=28, pack_exclusion="", one_pack=True, **kw)


def group(no, kind, slots, *positions):
    return dict(group_no=no, kind=kind, timings=slots, positions=list(positions), label="", note="")


def course(number, lines, groups, **kw):
    return dict(patient_id=7, source_key=8, institution="合成医院", department="合成科", prescription_id=number, version=1, issued_on=f"2026-{number:02d}-01",
                prescription_kind="regular", voided_at=None, original_read=True, authorized=True, content_changed=False, defaults_revision=2, period_applicable=False,
                original_specified=False, pharmacist_confirmation=False, crush_restricted=False, stopped=False, lines=lines, prep_groups=groups, mixes=[], instructions=[], **kw)


def med_change(relation, confirmation="confirmed", **kw):
    item = dict(relation=relation, previous=dict(position=2), confirmation=confirmation, starts_on="2026-02-01", evidence="prescription")
    return {**item, **(dict(position=1, role="new") if relation == "switch" else {}), **kw}


class DisclosureTest(unittest.TestCase):
    def setUp(self):
        lines = [drug("合成A", 1, started_on="2026-02-01"), drug("合成B", 2, started_on="2026-02-01")]
        self.normal = course(1, deepcopy(lines), [group(1, "one_pack", ["morning", "evening"], 1, 2)])
        self.draft = course(2, lines, [group(1, "one_pack", ["morning"], 1, 2), group(2, "separate", ["evening"], 1), group(3, "separate", ["evening"], 2)],
                            copied_from=1, copy_origin=dict(kind="previous_do", source_version=1), copy_row_ids=[1, 2])
        self.draft["onetime"] = pack.mark(self.draft, [2, 3], normal=self.normal)
        self.args = dict(patient_id=7, authorized=True, valid=True, inquiry_revision=1, tab_revision=1, history=[self.normal], normal=self.normal,
                         comparison=dict(comparison_state="ok", previous=dict(prescription_id=1, version=1), marks=dict(lines=[dict(position=p, state="same") for p in (1, 2)])))
        self.slot = disclosure.Disclosure()

    def read(self, site="edit", slot=None, **kw):
        slot = slot or self.slot
        return slot.read(site, self.draft, request=slot.begin(), **{**self.args, **kw})

    def opened(self, **kw):
        self.assertFalse(self.read(**kw)["expanded"])
        result = self.read(expanded=True, **kw)
        self.assertTrue(result["expanded"], result)
        undated = dict(result, details=[{k: v for k, v in row.items() if k != "transfer_on"} for row in result["details"] or ()])
        self.assertNotRegex(str(undated), r"\d{4}-\d\d-\d\d")
        self.assertTrue(all(row["recheck_required"] for row in result["details"]))
        return result

    def change_view(self, changes, **kw):
        self.draft["medication_changes"] = changes
        return self.opened(**kw)

    def zero_inputs(self, adjust=None, line_update=None, source_update=None, decisions=()):
        self.draft = course(4, [drug("合成C", 3, started_on="2026-04-01")], [])
        f = drug("合成F", 6, started_on="2026-02-01")
        f.update(line_update or {})
        b = drug("合成B", 2, started_on="2026-02-01")
        src, prev = course(10, [f, b], []), course(11, [b], [])
        src["issued_on"], prev["issued_on"] = "2026-02-01", "2026-03-01"
        src.update(source_update or {})
        record = dict(patient_id=7, authorized=True, source_prescription_id=10, source_prescription_version=1,
                      source_position=1, prescription_id=11, prescription_version=1, adjustment_id=4, version=1,
                      category="residual", outcome="not_dispensed", role="continue", scope="linked", cancelled_at=None)
        record.update(adjust or {})
        return dict(prescriptions=[src, prev], adjustments=[record], decisions=list(decisions)), prev

    @staticmethod
    def zero_decision(relation):
        return dict(patient_id=7, authorized=True, source_prescription_id=10, source_prescription_version=1,
                    source_position=1, prescription_id=11, prescription_version=1, version=1, relation=relation,
                    confirmation="confirmed", scope="linked", cancelled_at=None)

    def zero_view(self, **kw):
        inputs, prev = self.zero_inputs(**kw)
        return self.opened(previous=prev, zero_dispense_inputs=inputs)

    @staticmethod
    def zero_rows(view, key="current"):
        return [row for row in view[key] if row["position"] is None]

    def assert_change_recheck(self, view, index=2):
        self.assertIn("変更要確認。次回は要確認", view["current"][index]["text"])
        row = view["details"][index]
        self.assertEqual((row["label"], row["classification"], row["period_status"]), ("次回要確認", disclosure.outlook.NEEDS_RECHECK, "unknown"))
        self.assertIn("medication_change_recheck", row["reasons"])
        self.assertNotIn("medication_change_stop", row["reasons"])

    def test_shared(self):
        before = deepcopy((self.draft, self.args))
        with patch.object(disclosure.outlook, "evaluate", wraps=disclosure.outlook.evaluate) as calc, patch.object(disclosure.entry, "summarize_entry", wraps=disclosure.entry.summarize_entry) as summary:
            initial = self.read(expanded=True)
            self.assertEqual((initial["details"], self.slot._details), (None, None))
            self.assertIn("夕は別包。次回は同じ構成なら一包化が候補", initial["current"][1]["text"])
            self.assertIn("朝は一包化", initial["current"][0]["text"])
            opened = self.opened()
            self.assertEqual(opened["details"][1]["label"], "次回に照合する")
            cached = self.slot._details
            for site in ("registration", "edit"):
                view = self.read(site)
                self.assertEqual((view["owner"], view["details"]), (site, opened["details"]))
                self.assertIs(self.slot._details, cached)
                view["details"].clear()
            self.read("registration", expanded=False)
            self.assertEqual(initial, self.read())
            self.assertEqual((calc.call_count, summary.call_count), (1, 1))
        self.assertEqual(before, (self.draft, self.args))

    def test_invalidation(self):
        self.opened()
        for obj, key, value in [(self.draft, "onetime", None), (self.draft["prep_groups"][1], "positions", [2]), (self.args, "inquiry_revision", 2),
                                (self.args, "tab_revision", 2), (self.draft, "version", 2), (self.args["comparison"]["previous"], "version", 3)]:
            obj[key] = value
            self.assertFalse(self.read()["expanded"])
            self.assertTrue(self.read(expanded=True)["expanded"])
        self.assertEqual(self.read(valid=False)["status"], "expired")
        self.assertFalse(self.read()["expanded"])

    def test_void_discards_current_and_details(self):
        event = dict(patient_id=7, authorized=True, kind="void", prescription_id=2)
        for comparison in (None, self.args["comparison"]):
            self.opened()
            view = self.read(comparison=comparison, latest_events=[event])
            self.assertEqual((view["status"], view["current"], view["details"]), ("expired", [], None))
            self.assertEqual(vars(self.slot), vars(disclosure.Disclosure()))

    def test_not_empty_and_clear(self):
        for state, expected in [("failed", "failed"), ("first", "new_patient"), ("temporary", "temporary_only"), ("loading", "loading"), ("unlinked", "no_comparison"), (None, "not_fetched")]:
            self.opened()
            view = self.read(comparison=dict(state=state) if state else None)
            self.assertEqual((view["status"], view["details"]), (expected, None))
            self.assertTrue(view["reason"])
            self.assertIn("夕は別包", view["current"][1]["text"])
        unknown = self.opened(comparison=dict(previous=dict(prescription_id=1, version=1), comparison_state="ok"))
        self.assertEqual(unknown["status"], "unknown")
        self.assertIn("comparison_unknown", unknown["details"][0]["reasons"])
        for change in (dict(patient_id=8), dict(authorized=False), dict(normal=dict(self.normal, authorized=False))):
            self.opened()
            view = self.read(**change)
            self.assertEqual(view["status"], "denied")
            self.assertNotIn("合成", str(view))
            self.assertEqual(vars(self.slot), vars(disclosure.Disclosure()))

    def test_empty_drug_rows_are_omitted(self):
        blank = drug("", 9, started_on="2026-02-01")
        blank["timings"] = []
        self.draft["lines"].append(blank)
        view = self.opened()
        self.assertEqual((view["status"], len(view["current"])), ("ready", 4))
        self.assertTrue(all(row["drug_name"] for row in view["current"] + view["details"]))
        self.assertNotIn("時点不明", str(view))

    def test_current_instruction_without_comparison_respects_latest_changes(self):
        for kind, label in (("stop", "中止"), ("transfer", "別包")):  # 転院は今回の包装を消さない。
            event = dict(patient_id=7, authorized=True, kind=kind, position=2)
            view = self.read(comparison=None, latest_events=[event])
            self.assertEqual(view["status"], "not_fetched")
            self.assertIn("朝は一包化", view["current"][0]["text"])
            self.assertIn(f"夕は{label}。", view["current"][3]["text"])
        self.draft["stopped"] = True
        view = self.read(comparison=dict(state="failed"))
        self.assertEqual(len(view["current"]), 4)
        self.assertTrue(all("中止" in row["text"] for row in view["current"]))

    def test_blocked(self):
        stopped = self.opened(latest_events=[dict(patient_id=7, authorized=True, kind="stop", position=2)])
        self.assertIn("onetime_restore_blocked", stopped["details"][1]["reasons"])
        self.assertIn("composition_changed_by_stop", stopped["details"][1]["reasons"])
        self.assertIn("copack_member_departed", stopped["details"][1]["reasons"])
        plain = self.opened()
        self.assertEqual(self.opened(latest_events=[dict(patient_id=7, authorized=True, kind="transfer", position=2)]), plain)
        for kind in ("strength_change",):
            with self.subTest(kind=kind):
                changed = self.opened(latest_events=[dict(patient_id=7, authorized=True, kind=kind, position=2)])
                reasons = changed["details"][1]["reasons"]
                self.assertIn("copack_member_departed", reasons)
                self.assertIn("onetime_restore_blocked", reasons)
                self.assertNotIn("composition_changed_by_stop", reasons)
        self.assertIn("latest_stop", stopped["details"][3]["reasons"])
        self.assertEqual(stopped["details"][3]["label"], "今回で終了")
        prior = self.draft
        self.draft = dict(prior, prescription_id=3, copied_from=2, issued_on="2026-03-01", onetime=None)
        self.draft["onetime"] = pack.mark(self.draft, [2, 3], normal=prior)
        blocked = self.opened(normal=prior, history=[self.normal, prior])
        self.assertIn("consecutive_or_missing_normal", blocked["details"][1]["reasons"])
        self.assertEqual(blocked["details"][1]["label"], "次回要確認")

    def test_normal_and_mixed(self):
        self.draft = deepcopy(self.normal)
        self.draft["lines"][0].update(position=8, confirmed_period_saved=True)
        normal = self.opened()
        self.assertEqual((normal["details"][0]["position"], normal["details"][0]["period_confirmed"], normal["details"][0]["reference"]), (8, True, "dispensing_same"))
        b = self.draft["lines"][1]
        self.draft = course(4, [drug("合成C", 3, role="temporary"), drug("合成D", 4, started_on=None)], [])
        f = drug("合成F", 6, started_on="2026-02-01", ended_on="2026-02-28")
        src, prev = course(10, [f, b], []), course(11, [b], [])
        src["issued_on"], prev["issued_on"] = "2026-02-01", "2026-03-01"
        zd = dict(prescriptions=[src, prev], adjustments=[dict(patient_id=7, authorized=True, source_prescription_id=10, source_prescription_version=1,
                  source_position=1, prescription_id=11, prescription_version=1, adjustment_id=4, version=1, category="residual", outcome="not_dispensed", role="continue", scope="linked", cancelled_at=None)])
        view = self.opened(previous=prev, zero_dispense_inputs=zd)
        c, d, follow = view["details"][::2]
        self.assertEqual((c["label"], d["label"], follow["label"]), ("今回で終了", "次回要確認", "次回要確認"))
        self.assertIn("temporary_addition", c["reasons"])
        self.assertIn("period_unconfirmed", d["reasons"])
        self.assertFalse(d["period_confirmed"])
        self.assertTrue(follow["confirmation_only"])
        self.assertEqual((follow["drug_name"], follow["timing"]), ("合成F", "morning"))
        self.assertIn("残薬で交付なし", view["current"][-1]["text"])

    def test_zero_dispense_projection_uses_explicit_evidence_only(self):
        inputs, prev = self.zero_inputs()
        args = dict(previous=prev, zero_dispense_inputs=inputs)
        closed = self.read(**args)
        self.assertFalse(closed["expanded"])
        view = self.read(expanded=True, **args)
        rows = self.zero_rows(view)
        self.assertEqual([row["text"] for row in rows],
                         ["前回は残薬で交付なし。次回は自動追加せず確認", "前回は残薬で交付なし。次回は自動追加せず確認"])
        moved = self.read("registration", **args)
        self.assertEqual((moved["current"], moved["details"]), (view["current"], view["details"]))
        detail = self.zero_rows(view, "details")[0]
        self.assertEqual((detail["label"], detail["classification"]), ("次回要確認", disclosure.outlook.NEEDS_RECHECK))
        self.assertEqual(detail["reasons"].count("zero_dispense_previous_not_dispensed"), 1)
        self.assertNotIn("前回非交付", str(view))

    def test_zero_dispense_unknown_scope_is_not_called_not_dispensed(self):
        view = self.zero_view(adjust={"scope": "unknown"})
        rows = self.zero_rows(view)
        self.assertEqual([row["text"] for row in rows],
                         ["朝は前回の調整範囲を確認。次回は自動追加せず確認", "夕は前回の調整範囲を確認。次回は自動追加せず確認"])
        detail = self.zero_rows(view, "details")[0]
        self.assertEqual((view["status"], detail["classification"]), ("unknown", disclosure.outlook.INSUFFICIENT_BASIS))
        self.assertIn("scope_unknown", detail["reasons"])
        self.assertNotIn("交付なし", str(rows))

    def test_zero_dispense_without_a_timing_does_not_invent_one(self):
        view = self.zero_view(line_update={"timings": []})
        rows = self.zero_rows(view)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["timing"])
        self.assertEqual(rows[0]["text"], "前回は残薬で交付なし。次回は自動追加せず確認")
        self.assertNotIn("時点不明", str(view))
        unknown = self.zero_view(adjust={"scope": "unknown"}, line_update={"timings": []})
        self.assertEqual(self.zero_rows(unknown)[0]["text"], "前回の調整範囲を確認。次回は自動追加せず確認")

    def test_zero_dispense_unreadable_and_changed_versions_keep_the_actual_state(self):
        unreadable = self.zero_view(source_update={"original_read": False})
        self.assertIn("前回の処方を読み取れません", self.zero_rows(unreadable)[0]["text"])
        changed = self.zero_view(source_update={"voided_at": "2026-03-01T00:00:00"})
        self.assertIn("元の処方が変わっています", self.zero_rows(changed)[0]["text"])
        for view in (unreadable, changed):
            self.assertNotIn("交付なし", str(self.zero_rows(view)))

    def test_zero_dispense_resolved_reasons_are_not_called_not_dispensed(self):
        for relation, label in (("stop", "中止"), ("switch", "切替"), ("replace", "差替"), ("transfer", "移行")):
            with self.subTest(relation=relation):
                view = self.zero_view(decisions=[self.zero_decision(relation)])
                row = self.zero_rows(view)[0]
                detail = self.zero_rows(view, "details")[0]
                self.assertEqual(row["text"], f"朝は前回の{label}を確認。次回の追加なし")
                self.assertEqual((detail["label"], detail["classification"]), ("今回で終了", disclosure.outlook.ENDS_THIS_TIME))
                self.assertNotIn("交付なし", row["text"])
        ended = self.zero_view(line_update={"ended_on": "2026-02-20"}, source_update={"prescription_kind": "temporary"})
        self.assertIn("前回の終了を確認。次回の追加なし", self.zero_rows(ended)[0]["text"])

    def test_late_response(self):
        old = self.slot.begin()
        latest = self.opened(tab_revision=2)
        self.assertIsNone(self.slot.read("edit", self.draft, request=old, **self.args))
        self.assertEqual(self.read(tab_revision=2), latest)
        for change in (None, dict(patient_id=8), dict(valid=False), dict(authorized=False)):
            old = self.slot.begin()
            if change is None:
                self.slot.clear()
            else:
                self.read(**change)
            self.assertIsNone(self.slot.read("edit", self.draft, request=old, **self.args))
            self.assertEqual(vars(self.slot), vars(disclosure.Disclosure()))

    def test_care_transfer_shows_the_date_in_details_only(self):
        plain = self.opened()
        change = dict(relation="care_transfer", position=2, starts_on="2026-03-10", timings=[], confirmation="confirmed", evidence="pharmacist")
        view = self.change_view([change])
        self.assertEqual(view["status"], "ready")
        for row, before in zip(view["details"], plain["details"], strict=True):
            if row["position"] == 2:
                self.assertEqual((row["transfer_on"], row["transfer_evidence"], row["label"]), ("2026-03-10", "pharmacist", "次回要確認"))
                self.assertIn("care_transfer", row["reasons"])
                self.assertEqual(row["drug_name"], before["drug_name"])
            else:
                self.assertEqual(row, before)
        for row, before in zip(view["current"], plain["current"], strict=True):
            self.assertNotIn("transfer_on", row)
            self.assertEqual(row["text"].split("。")[0], before["text"].split("。")[0])  # 薬の包装の説明は残る。
        self.assertNotIn("中止", str(view))
        self.assertNotIn("staff", str(view))
        self.assertEqual(self.change_view([])["details"], plain["details"])  # 撤回すれば元に戻る。
        self.assertEqual(self.change_view([change], next_issued_on="2026-03-09")["details"], plain["details"])
        self.draft["lines"][0]["care_transfer_on"] = "2026-03-05"
        carried = self.change_view([])["details"]
        self.assertEqual([row.get("transfer_on") for row in carried], ["2026-03-05", "2026-03-05", None, None])

    def test_change_instruction(self):
        plain = self.change_view([])
        for confirmation in ("confirmed", "pending", "conflict"):  # 旧い転院の指定は表示も区分も変えない。
            self.assertEqual(self.change_view([med_change("transfer", confirmation)]), plain)
        for relation, label in (("stop", "中止"), ("switch", "切替前の薬")):
            view = self.change_view([med_change(relation)])
            self.assertIn("medication_change_stop", view["details"][2]["reasons"])
            self.assertIn(f"朝は{label}。", view["current"][2]["text"])
            self.assertIn("朝は一包化", view["current"][0]["text"])
            if relation != "stop":
                self.assertNotIn("中止", str(view))
                self.assertNotIn("composition_changed_by_stop", str(view))

        for relation in ("stop", "switch"):
            for confirmation in ("pending", "conflict"):
                view = self.change_view([med_change(relation, confirmation)])
                self.assert_change_recheck(view)

    def test_conflicting_or_scoped_changes_are_recheck(self):
        for confirmation in ("pending", "confirmed"):
            view = self.change_view([med_change("stop"), med_change("switch", confirmation)])
            self.assert_change_recheck(view)
            self.assertIn("medication_change_recheck", view["details"][0]["reasons"])
        latest = self.opened(latest_events=[dict(patient_id=7, authorized=True, kind="stop", position=2)])
        self.assertIn("朝は中止。次回の追加なし", latest["current"][2]["text"])
        self.assert_change_recheck(self.change_view([med_change("stop", timings=["evening"])]))
        view = self.change_view([med_change("stop", timings=["evening"]), med_change("switch", timings=["morning"])])
        self.assertEqual((view["current"][2]["text"], view["current"][3]["text"], view["details"][2]["label"]),
                         ("今回の朝は切替前の薬。次回の追加なし", "今回の夕は中止。次回の追加なし", "今回で終了"))
        view = self.change_view([med_change("stop", previous=dict(prescription_id=1, version=1, position=2))])
        self.assertEqual((view["details"][2]["label"], "中止" in view["current"][2]["text"]), ("次回要確認", False))

    def test_one_pack_mark_does_not_extend_a_group_to_other_timings(self):
        self.draft["prep_groups"] = [group(1, "one_pack", ["morning"], 1)]
        self.draft["onetime"] = None
        for comparison in (None, self.args["comparison"]):
            rows = self.read(comparison=comparison)["current"]
            self.assertIn("朝は一包化", rows[0]["text"])
            self.assertIn("夕は包装指定なし", rows[1]["text"])
            self.assertIn("夕は一包化", rows[3]["text"])  # 群のない旧形式の行印。

    def test_explicit_exclusion_shows_only_for_a_line_outside_packing_groups(self):
        self.draft.update(onetime=None, prep_groups=[])
        row = self.draft["lines"][0]

        def shown():
            return [r["text"].split("。")[0] for r in self.read(comparison=None)["current"][:2]]

        for reason in ("preference", "moisture"):
            row.update(one_pack=None, pack_exclusion=reason)
            self.assertEqual(shown(), ["今回の朝は包外", "今回の夕は包外"], reason)
        row["role"] = "temporary"
        self.assertEqual(shown(), ["今回の朝は臨時・包外", "今回の夕は臨時・包外"])
        row["role"] = ""
        # 未指定、未知の理由、行の一包化との競合は包外にしない。
        for one_pack, reason, label in ((None, "", "包装指定なし"), (None, "unknown", "包装指定なし"),
                                        (True, "preference", "一包化")):
            row.update(one_pack=one_pack, pack_exclusion=reason)
            self.assertEqual(shown(), [f"今回の朝は{label}", f"今回の夕は{label}"], (one_pack, reason))
        # 群と時点が優先し、群にある薬の指定外の時点も包外にしない。
        row.update(one_pack=None, pack_exclusion="preference")
        for kind, label in (("one_pack", "一包化"), ("separate", "別包")):
            self.draft["prep_groups"] = [group(1, kind, ["morning"], 1)]
            self.assertEqual(shown(), [f"今回の朝は{label}", "今回の夕は包装指定なし"])
        self.draft["prep_groups"] = []
        for change, label in ((dict(stopped=True), "中止"), (dict(stopped=False), "包外")):
            row.update(change)
            self.assertEqual(shown(), [f"今回の朝は{label}", f"今回の夕は{label}"])

    def test_zero_dispense_status_and_cache_without_comparison(self):
        with patch.object(disclosure.outlook, "evaluate", wraps=disclosure.outlook.evaluate) as calc, patch.object(disclosure.entry, "summarize_entry", wraps=disclosure.entry.summarize_entry) as summary:
            other = disclosure.Disclosure()
            for inputs, expected in ((None, "not_requested"), ({}, "ok"), (dict(prescriptions=None), "failed")):
                args = dict(comparison=None, zero_dispense_inputs=inputs)
                first = self.read(**args)
                self.assertEqual(self.read("registration", expanded=True, **args), first)
                self.assertEqual((first["status"], first["zero_dispense_status"], first["expanded"]), ("not_fetched", expected, False))
                view = self.read(slot=other, zero_dispense_inputs=inputs)
                self.assertEqual((view["zero_dispense_status"], len(view["current"])), (expected, 4))
                self.assertIn("夕は別包", view["current"][1]["text"])
                if expected == "failed":
                    self.assertEqual(view["status"], "failed")
                    self.assertIn("前回非交付", view["reason"])
            self.assertEqual((calc.call_count, summary.call_count), (6, 6))


class ExclusionPreviewTest(unittest.TestCase):
    """I03: 今回だけの包外を、登録確認の公開 API が返す短文で確かめる。"""

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def shown(self, values, **params):
        body = dict(values=values, next_regular_outlook=True, entry_summary=True, **params)
        before = self.db.total_changes
        result = self.w.write("prescription.preview", body)["next_regular_outlook"]
        self.assertEqual(self.db.total_changes, before)
        return {(row["position"], row["timing"]): row["text"] for row in result["current"]}

    def test_i03_once_only_exclusion_does_not_become_the_usual_packing(self):
        case = catalog.replay("I03")
        self.assertEqual((case["entry"]["usual"], case["events"][0]["detail"]["valid_for"]), ("one_pack", "once"))
        slots = ["evening", "morning"]
        usual = [_group(1, "one_pack", slots, 1), _group(2, "separate", slots, 2)]
        first = self.w.create(FIRST, _lines(FIRST), prep_groups=usual)
        lines = _lines(SECOND)
        lines[0]["pack_exclusion"] = "preference"
        source = dict(expected_source_version=first["version"], expected_previous_key=f"source:{first['source_id']}",
                      onetime={"exclusion_positions": [1]})
        values = self.w.values(SECOND, lines, copied_from=first["prescription_id"], prep_groups=[_group(1, "separate", slots, 2)])
        once = self.shown(values, **source)
        for slot, word in (("morning", "朝"), ("evening", "夕")):
            self.assertEqual(once[1, slot], f"今回の{word}は包外。次回は同じ構成なら一包化が候補")
            self.assertEqual(once[2, slot], f"今回の{word}は別包。次回は同じ構成なら別包が候補")
        second = self.w.write("prescription.create", self.w.request(values, **source))["record"]
        # 次回の前回Do。写し元の印は1回限りで、通常の一包化を指定した下書きは包外を引き継がない。
        following = self.shown(
            self.w.values(THIRD, _lines(THIRD), copied_from=second["prescription_id"], prep_groups=usual),
            expected_source_version=second["version"], expected_previous_key=f"source:{second['source_id']}",
            onetime={"source_binding": pack.source_binding(second)})
        for slot, word in (("morning", "朝"), ("evening", "夕")):
            self.assertTrue(following[1, slot].startswith(f"今回の{word}は一包化。"), following)
