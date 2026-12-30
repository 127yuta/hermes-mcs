"""#1867 「今回だけ」の印の保存・訂正・前回Do。すべて架空の患者と一時DB。"""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_store
import homecare_testkit as kit
import pharmacy_change_impact as impact
import pharmacy_onetime_packaging as packaging
import pharmacy_onetime_store as store
import pharmacy_prep
import pharmacy_prescriptions as prescriptions
import pharmacy_registration_evidence as registration_evidence
from test_pharmacy_medication_changes import _drug, _item, _ref, _world

FIRST, SECOND, THIRD = "2026-10-01", "2026-11-01", "2026-12-01"


def _lines(day, *, names="AB", **extra):
    return [_drug(key, days=28, slots=("evening", "morning"), usage="１日２回朝夕食後　服用",
                  code="1012040400000000", started_on=day, pack_exclusion="", one_pack=None, **extra) for key in names]


def _group(number, kind, timings, *positions):
    return dict(group_no=number, kind=kind, timings=list(timings), positions=list(positions), label="", note="")


ONE_PACK = [_group(1, "one_pack", ["evening", "morning"], 1, 2)]
EVENING_APART = [_group(1, "one_pack", ["morning"], 1, 2), _group(2, "separate", ["evening"], 1),
                 _group(3, "separate", ["evening"], 2)]


class OnetimeStore(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.first = self.w.create(FIRST, _lines(FIRST), prep_groups=ONE_PACK)

    def copy(self, source, day, *, groups=ONE_PACK, lines=None, onetime=None, confirm=False, history=False):
        values = self.w.values(day, lines or _lines(day), copied_from=source["prescription_id"], prep_groups=groups)
        params = {"expected_source_version": source["version"]}
        if not history:
            params["expected_previous_key"] = f"source:{source['source_id']}"
        if onetime is not None:
            params["onetime"] = onetime
        if confirm:
            params["confirm_periods"] = True
        return values, params

    def register(self, source, day, **options):
        values, params = self.copy(source, day, **options)
        return self.w.write("prescription.create", self.w.request(values, **params))["record"]

    def preview_draft(self, source, day=THIRD, **options):
        source = prescriptions.prescription(self.db, source["prescription_id"])
        values, params = self.copy(source, day, **options)
        checked = {"expected_source_version": params["expected_source_version"]}
        if "expected_previous_key" in params:
            checked["expected_previous_key"] = params["expected_previous_key"]
        return prescriptions.draft(self.db, values, **checked)

    def marked(self, **options):
        return self.register(self.first, SECOND, groups=EVENING_APART, onetime={"group_nos": [2, 3]}, **options)

    def carry(self, source, day=THIRD, **options):
        source = prescriptions.prescription(self.db, source["prescription_id"])
        values, params = self.copy(source, day, **options)
        return self.w.write("prescription.preview", {"values": values, **params})["onetime_carry"]

    def update(self, rx, *, onetime=None, **fields):
        rx = prescriptions.prescription(self.db, rx["prescription_id"])
        body = self.w.request(fields, editing=rx, **({} if onetime is None else {"onetime": onetime}))
        return self.w.write("prescription.update", body)["record"]

    def column(self, rx):
        return self.db.execute("SELECT onetime FROM pharmacy_prescriptions WHERE prescription_id=?",
                               (rx["prescription_id"],)).fetchone()[0]

    def audited(self, rx, kind="create"):
        rows = self.db.execute("SELECT after_json FROM audit_events WHERE kind=? AND entity_id=? ORDER BY rowid",
                               (f"pharmacy.prescription.{kind}", rx["prescription_id"])).fetchall()
        return json.loads(rows[-1][0])

    def refused(self, code, call, *args, **kwargs):
        before = self.db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        with self.assertRaises(ValueError) as caught:
            call(*args, **kwargs)
        error = caught.exception
        self.assertEqual(error.fields if isinstance(error, InvalidFields) else str(error),
                         [code] if isinstance(error, InvalidFields) else code)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0], before)

    def test_evening_only_change_returns_on_the_third_previous_do(self):
        second = self.marked()
        self.assertEqual(second["onetime"]["normal"]["positions"], [1, 2])
        self.assertEqual(self.audited(second)["onetime"], second["onetime"])
        self.assertEqual(self.carry(second), {
            "action": "restore", "one_pack": [True, True],
            "prep_groups": [EVENING_APART[0], _group(2, "one_pack", ["evening"], 1, 2)]})

    def test_exclusion_is_audited_and_protects_the_other_member_after_switch(self):
        groups = [_group(1, "one_pack", ["evening", "morning"], 2)]
        lines, draft = _lines(SECOND), _lines(THIRD)
        lines[0]["pack_exclusion"] = draft[0]["pack_exclusion"] = "preference"
        second = self.register(self.first, SECOND, lines=lines, groups=groups, onetime={"exclusion_positions": [1]})
        marker = second["onetime"]
        self.assertEqual((marker["targets"], marker["exclusions"][0]["position"]), ([], 1))
        self.assertEqual(self.audited(second)["onetime"], marker)
        self.assertEqual(self.carry(second, groups=groups, lines=draft), {
            "action": "restore", "clear_exclusion_positions": [1], "one_pack": [True, True], "prep_groups": ONE_PACK})
        self.assertEqual(self.carry(second)["clear_exclusion_positions"], [])
        self.refused("stale_client", self.update, second, note="旧画面")
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("switch", start="2026-11-10", role="new", previous=_ref(second, 2))])
        self.assertEqual(self.carry(second, groups=groups, lines=draft), {"action": "unset"})
        self.assertEqual(json.loads(self.column(second)), marker)
        self.update(second, onetime={"echo": marker, "clear": True})
        self.assertIsNone(self.column(second))

    def check_temporary_member(self, change):
        groups = [_group(1, "one_pack", ["evening", "morning"], 2)]
        lines = _lines(SECOND)
        lines[0]["pack_exclusion"] = "preference"
        values, params = self.copy(self.first, SECOND, lines=lines, groups=groups, onetime={"exclusion_positions": [1]})
        values["medication_changes"] = [change]
        second = self.w.write("prescription.create", self.w.request(values, **params))["record"]
        marker = second["onetime"]
        self.assertIsNotNone(marker["normal"])
        self.assertEqual(self.carry(second), {"action": "unset"})
        self.assertEqual(json.loads(self.column(second)), marker)
        self.update(second, onetime={"echo": marker, "clear": True})
        self.assertIsNone(self.column(second))

    def test_temporary_exclusion_keeps_the_mark_without_restoring_the_pair(self):
        self.check_temporary_member(_item(start=SECOND))

    def test_unconfirmed_role_blocks_only_the_restoration(self):
        self.check_temporary_member(_item("unknown", position=2, start=SECOND, role="unknown",
                                          confirmation="pending", pending_reason="relation"))

    def test_conflicting_partner_blocks_only_the_restoration(self):
        self.check_temporary_member(_item("none", position=2, start=SECOND, role="continue",
                                          confirmation="conflict", pending_reason="conflict"))

    def test_bridge_partner_cannot_be_restored(self):
        self.check_temporary_member(_item(position=2, role="bridge", start=SECOND, ends_on="2026-11-10"))

    def test_replacement_partner_cannot_be_restored(self):
        self.check_temporary_member(_item("replace", role="new", position=2, previous=_ref(self.first, 2),
                                          start=SECOND, ends_on="2026-11-10"))

    def test_replacement_of_another_member_only_blocks_restoration(self):
        second = self.marked()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("replace", start="2026-11-10", ends_on="2026-11-16", previous=_ref(second, 2))])
        self.assertEqual(self.carry(second), {"action": "unset"})
        self.update(second, onetime={"echo": second["onetime"], "clear": True})
        self.assertIsNone(self.column(second))

    def test_pending_reference_to_partner_blocks_the_restoration(self):
        first = self.update(self.first, lines=_lines(FIRST, names="ABC"), prep_groups=ONE_PACK, mixes=[])
        values, params = self.copy(first, SECOND, lines=_lines(SECOND, names="ABC"), groups=EVENING_APART,
                                   onetime={"group_nos": [2, 3]})
        values["medication_changes"] = [_item("unknown", position=3, previous={"position": 2}, start=SECOND,
                                               role="unknown", confirmation="pending", pending_reason="relation")]
        second = self.w.write("prescription.create", self.w.request(values, **params))["record"]
        self.assertEqual(self.carry(second, lines=_lines(THIRD, names="ABC")), {"action": "unset"})

    def test_pending_reference_from_another_prescription_blocks_the_restoration(self):
        second = self.marked()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("unknown", start="2026-11-10", role="unknown", previous=_ref(second, 2),
                                     confirmation="pending", pending_reason="relation")])
        self.assertEqual(self.carry(second), {"action": "unset"})

    def test_confirmed_switch_into_the_normal_group_does_not_block_restoration(self):
        old = self.w.create("2026-09-01", _lines("2026-09-01", names="X"), kind="temporary", institution="合成別院")
        change = _item("switch", start=FIRST, role="new", position=2, previous=_ref(old))
        self.first = self.update(self.first, medication_changes=[change])
        self.assertEqual(self.carry(self.marked())["action"], "restore")

    def test_temporary_prescription_cannot_restore_a_group(self):
        values, params = self.copy(self.first, SECOND, groups=EVENING_APART, onetime={"group_nos": [2, 3]})
        values["prescription_kind"] = "temporary"
        second = self.w.write("prescription.create", self.w.request(values, **params))["record"]
        self.assertIsNotNone(second["onetime"]["normal"])
        self.assertEqual(self.carry(second), {"action": "unset"})

    def test_empty_draft_does_not_revive_the_unmarked_partner(self):
        groups = [_group(1, "one_pack", ["evening", "morning"], 2)]
        lines = _lines(SECOND)
        lines[0]["pack_exclusion"] = "preference"
        second = self.register(self.first, SECOND, lines=lines, groups=groups, onetime={"exclusion_positions": [1]})
        self.assertEqual(self.carry(second, groups=[]), {"action": "unset"})

    def test_exclusion_with_group_can_be_remade_and_cleared_without_changing_lines(self):
        groups = [_group(1, "separate", ["evening", "morning"], 2)]
        lines = _lines(SECOND)
        lines[0]["pack_exclusion"] = "preference"
        selection = {"group_nos": [1], "exclusion_positions": [1]}
        second = self.register(self.first, SECOND, lines=lines, groups=groups, onetime=selection)
        self.assertEqual(self.carry(second)["prep_groups"], ONE_PACK)
        remade = self.update(second, onetime=selection)
        cleared = self.update(remade, onetime={"echo": remade["onetime"], "clear": True})
        self.assertIsNone(self.column(cleared))
        self.assertEqual(cleared["lines"][0]["pack_exclusion"], "preference")
        self.assertEqual(cleared["prep_groups"], groups)

    def three_drugs(self, extra=(), *, mixing=False):
        first = self.update(self.first, lines=_lines(FIRST, names="ABC"), prep_groups=ONE_PACK, mixes=[])
        lines = _lines(SECOND, names="ABC")
        if mixing:
            lines[2]["mixing"] = True
        return self.register(first, SECOND, lines=lines,
                             groups=[*EVENING_APART, *extra], onetime={"group_nos": [2, 3]})

    def test_unmarked_drug_with_new_mixing_flag_keeps_its_instruction(self):
        second = self.three_drugs()
        lines = _lines(THIRD, names="ABC")
        lines[2]["mixing"] = True
        self.assertEqual(self.carry(second, lines=lines), {"action": "unset"})

    def test_unmarked_drug_with_previous_mixing_flag_is_not_restored(self):
        second = self.three_drugs(mixing=True)
        self.assertTrue(second["lines"][2]["mixing"])
        self.assertEqual(self.carry(second, lines=_lines(THIRD, names="ABC", mixing=None)), {"action": "unset"})

    def test_third_drug_draft_changes_are_not_discarded(self):
        second = self.three_drugs()
        lines = _lines(THIRD, names="ABC")
        for groups in (ONE_PACK, EVENING_APART):
            self.assertEqual(self.carry(second, groups=groups, lines=lines)["action"], "restore")
        for kind in ("crush", "separate"):
            groups = [*ONE_PACK, _group(2, kind, ["morning"], 3)]
            self.assertEqual(self.carry(second, groups=groups, lines=lines), {"action": "unset"})

        values, params = self.copy(second, THIRD, lines=lines)
        values["instructions"] = [{"kind": "processing", "origin": {"kind": "manual"}, "status": "confirmed",
                                   "targets": [{"scope": "line", "number": 3}],
                                   "value": {"method": "crush", "confirmation": {"status": "unconfirmed"}}}]
        preview = self.w.write("prescription.preview", {"values": values, **params})
        self.assertEqual(preview["onetime_carry"], {"action": "unset"})

    def test_empty_draft_does_not_revive_other_drug_group(self):
        second = self.three_drugs([_group(4, "separate", ["morning"], 3)])
        self.assertEqual(self.carry(second, groups=[], lines=_lines(THIRD, names="ABC")), {"action": "unset"})

    def test_previous_crush_is_not_restored(self):
        second = self.three_drugs([_group(4, "crush", ["morning"], 3)])
        self.assertIsNotNone(second["onetime"]["normal"])
        self.assertEqual(self.carry(second, lines=_lines(THIRD, names="ABC")), {"action": "unset"})

    def test_ordinary_change_carries_and_keeps_the_old_shape(self):
        second = self.register(self.first, SECOND, groups=EVENING_APART)
        self.assertNotIn("onetime", second)
        self.assertNotIn("onetime", self.audited(second))
        self.assertIsNone(self.column(second))
        self.assertEqual(self.carry(second), {"action": "carry"})

    def test_unmarked_carry_unsets_explicitly_bad_read_states(self):
        second = self.register(self.first, SECOND, groups=EVENING_APART)
        read = store._read
        order = {"kind": "schedule", "status": "confirmed", "targets": [{"scope": "prescription"}],
                 "value": {"pattern": "daily"}}
        changes = tuple({"instruction_state": state}
                        for state in ("present", "unknown", "unreadable", "unavailable", None, "")) + (
            {"unreadable_targets": ["instructions.1.targets"]},
            {"instruction_state": "empty", "unreadable_targets": False},
            {"instruction_state": "empty", "instructions": [order]},
            {"instruction_state": "cleared", "instructions": [order]})
        for change in changes:
            with self.subTest(change=change):
                def patched(db, key, change=change):
                    rx = read(db, key)
                    return {**rx, **change} if key == second["prescription_id"] else rx

                with patch.object(store, "_read", patched):
                    self.assertEqual(self.carry(second), {"action": "unset"})
        draft = self.preview_draft(second)
        for change in changes:
            with self.subTest(change=change):
                self.assertEqual(store.carry_proposal(self.db, {**draft, **change}),
                                 {"onetime_carry": {"action": "unset"}})

    def test_unknown_read_state_refuses_a_new_mark(self):
        read = store._read

        def patched(db, key):
            rx = read(db, key)
            return rx if key == self.first["prescription_id"] else {**rx, "instruction_state": "unknown"}

        with patch.object(store, "_read", patched):
            self.refused("onetime.invalid_packaging", self.register, self.first, SECOND,
                         groups=EVENING_APART, onetime={"group_nos": [2, 3]})

    def test_unknown_normal_state_leaves_no_reference(self):
        read = store._read

        def patched(db, key):
            rx = read(db, key)
            return {**rx, "instruction_state": "unknown"} if key == self.first["prescription_id"] else rx

        with patch.object(store, "_read", patched):
            second = self.register(self.first, SECOND, groups=EVENING_APART, onetime={"group_nos": [2, 3]})
        self.assertIsNone(second["onetime"]["normal"])
        self.assertEqual(self.carry(second), {"action": "unset"})

    def test_unknown_read_state_unsets_restore(self):
        second = self.marked()
        read = store._read

        def patched(db, key):
            rx = read(db, key)
            return {**rx, "instruction_state": "unknown"} if key == second["prescription_id"] else rx

        with patch.object(store, "_read", patched):
            self.assertEqual(self.carry(second), {"action": "unset"})
        draft = self.preview_draft(second)
        self.assertEqual(store.carry_proposal(self.db, {**draft, "instruction_state": "unknown"}),
                         {"onetime_carry": {"action": "unset"}})

    def test_legacy_missing_read_state_remains_compatible(self):
        second = self.marked()
        read = store._read
        ids = {self.first["prescription_id"], second["prescription_id"]}

        def patched(db, key):
            rx = read(db, key)
            if key in ids:
                rx = {k: v for k, v in rx.items() if k not in ("instruction_state", "unreadable_targets")}
            return rx

        with patch.object(store, "_read", patched):
            self.assertEqual(self.carry(second)["action"], "restore")

    def test_version_only_operations_keep_the_mark(self):
        second = self.marked(confirm=True)  # 同時登録で第2版へ進む。
        self.assertEqual((second["version"], second["onetime"]["version"]), (2, 1))
        self.assertEqual(self.carry(second)["action"], "restore")
        for rx in (self.first, second):
            current = prescriptions.prescription(self.db, rx["prescription_id"])
            self.w.write("prescription.confirm-periods",
                         {"id": rx["prescription_id"], "expected_version": current["version"]})
        current = prescriptions.prescription(self.db, second["prescription_id"])
        voided = prescriptions.void(self.db, second["prescription_id"], "entry_error", "",
                                    expected_version=current["version"], actor=self.w.actor)
        self.assertEqual(store.packaging.classify(store._saved_inputs(self.db, store._read(
            self.db, second["prescription_id"]))), "expired")
        prescriptions.restore(self.db, second["prescription_id"], "合成の戻し", expected_version=voided["version"],
                              actor=self.w.actor)
        self.assertEqual(self.carry(second)["action"], "restore")

    def test_correction_keeps_remakes_or_clears_only_on_request(self):
        second = self.marked()
        self.refused("stale_client", self.update, second, note="旧画面の訂正")
        kept = self.update(second, onetime={"echo": second["onetime"]}, note="合成の訂正")
        self.assertEqual(kept["onetime"], second["onetime"])
        self.assertEqual(self.carry(kept)["action"], "restore")
        cleared = self.update(second, onetime={"echo": second["onetime"], "clear": True})
        self.assertIsNone(self.column(cleared))
        self.assertEqual(cleared["prep_groups"], second["prep_groups"])
        self.assertEqual(self.carry(cleared), {"action": "carry"})
        remade = self.update(cleared, onetime={"group_nos": [2, 3]})
        self.assertEqual(remade["onetime"]["normal"]["positions"], [1, 2])
        self.assertEqual(self.audited(remade, "update")["onetime"], remade["onetime"])
        self.assertEqual(self.carry(remade)["action"], "restore")

    def test_remake_cannot_move_or_drop_an_existing_target(self):
        second = self.marked()
        for groups in ([1], [2], [1, 2, 3]):
            with self.subTest(groups=groups):
                self.refused("stale_client", self.update, second, onetime={"group_nos": groups})
        self.refused("stale_client", self.update, second, onetime={"group_nos": [2, 3]},
                     lines=_lines(SECOND, names="AC"), prep_groups=EVENING_APART, mixes=[])
        self.assertEqual(self.carry(second)["action"], "restore")
        changed = self.update(second, onetime={"echo": second["onetime"]}, lines=_lines(SECOND, names="AC"),
                              prep_groups=EVENING_APART, mixes=[])
        self.refused("stale_client", self.update, changed, onetime={"group_nos": [2, 3]})
        self.refused("stale_client", self.update, changed, onetime={"group_nos": [1]})
        self.assertEqual(self.carry(changed), {"action": "unset"})

    def test_remake_keeps_the_mark_for_every_excluded_drug(self):
        groups = [_group(1, "separate", ["evening", "morning"], 2)]
        lines = _lines(SECOND)
        lines[0]["pack_exclusion"] = "preference"
        selection = {"group_nos": [1], "exclusion_positions": [1]}
        second = self.register(self.first, SECOND, lines=lines, groups=groups, onetime=selection)
        for field in selection:
            self.refused("stale_client", self.update, second, onetime={field: selection[field]})
        self.assertEqual(json.loads(self.column(second)), second["onetime"])

    def test_recovery_disables_marks_and_restoration_but_preserves_saved_entries(self):
        with patch.object(store, "RECOVERY", True):
            self.assertEqual(self.carry(self.first, SECOND), {"action": "carry"})
        second = self.marked()
        with patch.object(store, "RECOVERY", True):
            self.refused("onetime.disabled", self.register, second, THIRD, groups=EVENING_APART,
                         onetime={"source_binding": second["onetime"]["binding"], "group_nos": [2, 3]})
            self.refused("onetime.disabled", self.update, second, onetime={"group_nos": [2, 3]})
            self.refused("stale_client", self.update, second, note="印のない旧画面")
            kept = self.update(second, onetime={"echo": second["onetime"]}, note="合成の訂正")
            self.assertEqual(self.carry(kept), {"action": "unset"})
            self.assertEqual(self.audited(kept, "update")["onetime"], second["onetime"])
            self.assertEqual(self.audited(second)["onetime"], second["onetime"])
        self.assertEqual(self.carry(kept)["action"], "restore")

    def test_first_mark_on_correction_after_source_period_confirmation(self):
        second = self.register(self.first, SECOND, groups=EVENING_APART)
        self.w.write("prescription.confirm-periods",
                     {"id": self.first["prescription_id"], "expected_version": self.first["version"]})
        marked = self.update(second, onetime={"group_nos": [2, 3]})
        self.assertEqual(self.carry(marked)["action"], "restore")
        self.assertEqual(marked["onetime"]["normal"]["version"], self.first["version"])

    def test_first_mark_must_not_use_revised_source_packaging(self):
        second = self.register(self.first, SECOND, groups=EVENING_APART)
        self.update(self.first, lines=_lines(FIRST), prep_groups=EVENING_APART, mixes=[])
        marked = self.update(second, onetime={"group_nos": [2, 3]})
        self.assertIsNone(marked["onetime"]["normal"])
        self.assertEqual(self.carry(marked), {"action": "unset"})

    def test_restored_backup_preserves_the_mark_and_audit(self):
        second = self.marked(confirm=True)
        proposal = self.carry(second)
        self.assertEqual(proposal["action"], "restore")
        folder = Path(self.enterContext(TemporaryDirectory()))
        with closing(kit.connect(folder / "backup.db")) as backup:
            self.assertFalse(self.db.in_transaction)
            self.db.backup(backup)
            with closing(kit.connect(folder / "restored.db")) as restored:
                backup.backup(restored)
        with closing(kit.connect(folder / "restored.db")) as db, patch.object(self.w, "db", db), patch.object(self, "db", db):
            count = db.total_changes
            self.assertEqual(json.loads(self.column(second)), second["onetime"])
            self.assertEqual(self.audited(second)["onetime"], second["onetime"])
            self.assertEqual(self.carry(second), proposal)
            self.assertEqual(db.total_changes, count)

    def test_changed_dose_expires_and_never_becomes_an_ordinary_copy(self):
        second = self.marked()
        changed = self.update(second, onetime={"echo": second["onetime"]}, lines=_lines(SECOND, amount="2"),
                              prep_groups=EVENING_APART, mixes=[])
        self.assertEqual(changed["onetime"], second["onetime"])
        self.assertEqual(self.carry(changed, lines=_lines(THIRD, amount="2")), {"action": "unset"})
        # 失効した印は残したまま訂正できる。解除は次回が通常の引継ぎになるので断る。
        noted = self.update(changed, onetime={"echo": second["onetime"]}, note="合成の訂正")
        self.assertEqual((noted["onetime"], noted["note"]), (second["onetime"], "合成の訂正"))
        self.assertEqual(self.carry(noted, lines=_lines(THIRD, amount="2")), {"action": "unset"})
        self.refused("onetime.expired", self.update, noted,
                     onetime={"echo": second["onetime"], "clear": True})
        for request in (None, {"echo": {**second["onetime"], "binding": "x"}}, {"echo": None}):
            self.refused("stale_client", self.update, noted, onetime=request, note="不一致")
        self.assertEqual(json.loads(self.column(noted)), second["onetime"])
        self.refused("stale_client", self.register, noted, THIRD, groups=EVENING_APART)
        remade = self.update(noted, onetime={"group_nos": [2, 3]})
        self.assertNotEqual(remade["onetime"]["binding"], second["onetime"]["binding"])
        # 用量は包装の対応条件ではないので、作り直した印は判定モジュールの条件で通常の包装へ戻せる。
        self.assertEqual(self.carry(remade, lines=_lines(THIRD, amount="2"))["action"], "restore")

    def test_previous_do_needs_proof_and_does_not_chain_two_temporary_changes(self):
        second = self.marked()
        binding = second["onetime"]["binding"]
        for request in (None, {"source_binding": "x"}, {"group_nos": [2, 3]}):
            self.refused("stale_client", self.register, second, THIRD, groups=EVENING_APART, onetime=request)
        again = self.register(second, THIRD, groups=EVENING_APART,
                              onetime={"source_binding": binding, "group_nos": [2, 3]})
        self.assertIsNone(again["onetime"]["normal"])
        self.assertEqual(self.carry(again, "2026-12-29"), {"action": "unset"})

    def test_previous_do_with_proof_registers_an_ordinary_third(self):
        second = self.marked()
        third = self.register(second, THIRD, onetime={"source_binding": second["onetime"]["binding"]})
        self.assertNotIn("onetime", third)
        self.assertEqual(self.carry(third, "2026-12-29"), {"action": "carry"})

    def test_every_copy_route_needs_proof_of_a_marked_source(self):
        second = self.marked()
        self.refused("stale_client", self.register, second, THIRD, history=True)
        values, params = self.copy(second, THIRD, history=True)
        del params["expected_source_version"]
        self.refused("stale_client", lambda: self.w.write("prescription.create", self.w.request(values, **params)))
        proof = {"source_binding": second["onetime"]["binding"]}
        self.assertNotIn("onetime", self.register(second, THIRD, history=True, onetime=proof))

    def test_unreadable_saved_mark_is_never_an_ordinary_copy(self):
        second = self.marked()
        self.db.execute("UPDATE pharmacy_prescriptions SET onetime='{}' WHERE prescription_id=?",
                        (second["prescription_id"],))
        self.assertEqual(self.carry(second), {"action": "unset"})
        for request in (None, {"source_binding": "x"}):
            self.refused("stale_client", self.register, second, THIRD, onetime=request)
        self.refused("onetime.expired", self.update, second, onetime={"echo": {}, "clear": True})
        self.update(second, onetime={"echo": {}}, note="合成の訂正")
        self.assertEqual(self.column(second), "{}")

    def test_corrupt_marker_cannot_authorize_any_copy_even_with_its_own_binding(self):
        second = self.marked()
        saved = second["onetime"]
        for broken in ({"binding": "x"}, {"binding": saved["binding"]}, dict(saved, binding="0" * 64),
                       dict(saved, prescription_id=self.first["prescription_id"]), dict(saved, targets=[]),
                       dict(saved, version=True), dict(saved, digest="1" * 64),
                       dict(saved, normal=dict(saved["normal"], positions=[2, 1]))):
            self.db.execute("UPDATE pharmacy_prescriptions SET onetime=? WHERE prescription_id=?",
                            (json.dumps(broken), second["prescription_id"]))
            self.assertEqual(self.carry(second), {"action": "unset"})
            for history in (False, True):
                values, params = self.copy(second, THIRD, history=history, onetime={"source_binding": broken["binding"]})
                body = self.w.request(values, **params)
                self.refused("stale_client", self.w.write, "prescription.create", body)
                self.assertFalse(self.db.execute("SELECT 1 FROM write_requests WHERE request_key=?",
                                                 (body["request_key"],)).fetchone())
                self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], 2)

    def test_binding_cannot_replace_structure_or_immutable_origin(self):
        second = self.marked()
        marker = second["onetime"].copy()
        binding = marker.pop("binding")
        ids = marker["normal"]["positions"]
        for record in (dict(second, copied_from=999), dict(second, copy_origin={"kind": "history", "source_version": 1})):
            with self.assertRaisesRegex(ValueError, "stale_client"):
                packaging.source_binding(record)
        for malformed in (dict(marker, targets=[]), dict(marker, prescription_id=self.first["prescription_id"]),
                          dict(marker, normal=dict(marker["normal"], positions=[1, 1]))):
            proof = packaging._binding(malformed, second, malformed["normal"]["positions"])
            with self.assertRaisesRegex(ValueError, "stale_client"):
                packaging.source_binding(dict(second, onetime=dict(malformed, binding=proof)))
        self.assertEqual(packaging._binding(marker, second, ids), binding)

    def test_expired_marker_still_authorizes_reviewed_copy_and_replay(self):
        second = self.marked()
        changed = self.update(second, onetime={"echo": second["onetime"]}, lines=_lines(SECOND, amount="2"),
                              prep_groups=EVENING_APART, mixes=[])
        self.assertEqual(self.carry(changed), {"action": "unset"})
        for history in (False, True):
            values, params = self.copy(changed, THIRD if not history else "2026-12-29", history=history,
                                       onetime={"source_binding": second["onetime"]["binding"]})
            body = self.w.request(values, **params)
            third = self.w.write("prescription.create", body)["record"]
            self.assertNotIn("onetime", third)
            self.assertNotIn("onetime", self.audited(third))
            count = self.db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
            self.assertEqual(self.w.write("prescription.create", body)["record"], third)
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0], count)

    def test_remake_over_an_unreadable_mark_drops_the_normal_reference(self):
        second = self.marked()
        current = prescriptions.prescription(self.db, self.first["prescription_id"])
        self.w.write("prescription.confirm-periods",  # 写し元の版だけを進める。
                     {"id": current["prescription_id"], "expected_version": current["version"]})
        self.db.execute("""UPDATE pharmacy_prescriptions SET onetime='{"binding":"x"}' WHERE prescription_id=?""",
                        (second["prescription_id"],))
        remade = self.update(second, onetime={"group_nos": [2, 3]})
        self.assertIsNone(remade["onetime"]["normal"])
        self.assertEqual(self.carry(remade), {"action": "unset"})

    def test_hold_in_the_same_prescription_is_protected(self):
        held = _item("hold", start=SECOND, previous={"position": 1}, confirmation="pending", pending_reason="period")
        values, params = self.copy(self.first, SECOND, groups=EVENING_APART, onetime={"group_nos": [2, 3]})
        values["medication_changes"] = [held]
        self.refused("onetime.protected", lambda: self.w.write(
            "prescription.create", self.w.request(values, **params)))

    def test_paper_on_this_or_the_source_prescription_is_protected(self):
        read = store._read
        for paper in (1, 2):
            with patch.object(store, "_read", lambda db, key: {
                    **read(db, key), **({"read_source_kind": "rx"} if key == paper else {})}):
                self.refused("onetime.protected", self.register, self.first, SECOND, groups=EVENING_APART,
                             onetime={"group_nos": [2, 3]})

    def test_history_copy_has_no_normal_edition(self):
        second = self.register(self.first, SECOND, groups=EVENING_APART, onetime={"group_nos": [2, 3]}, history=True)
        self.assertIsNone(second["onetime"]["normal"])
        self.assertEqual(self.carry(second), {"action": "unset"})
        self.assertNotIn("onetime", self.register(second, THIRD, onetime={"source_binding": second["onetime"]["binding"]}))

    def test_later_changes_leave_the_next_packaging_unset(self):
        second = self.marked()
        lines = _lines(THIRD)
        twice = [lines[0], dict(lines[1], drug_name=lines[0]["drug_name"], drug_code=lines[0]["drug_code"])]
        self.assertEqual(self.carry(second, lines=twice, groups=[]), {"action": "unset"})
        self.assertEqual(self.carry(second, lines=_lines(THIRD, names="ABC")), {"action": "unset"})
        read = store._read
        with patch.object(store, "_read", lambda db, key: {**read(db, key), "instruction_state": "unreadable"}):
            self.assertEqual(self.carry(second), {"action": "unset"})
        current = prescriptions.prescription(self.db, self.first["prescription_id"])
        voided = prescriptions.void(self.db, current["prescription_id"], "entry_error", "",
                                    expected_version=current["version"], actor=self.w.actor)
        self.assertEqual(self.carry(second), {"action": "unset"})
        prescriptions.restore(self.db, current["prescription_id"], "合成の戻し", expected_version=voided["version"],
                              actor=self.w.actor)
        self.assertEqual(self.carry(second)["action"], "restore")
        pharmacy_prep.save(self.db, self.w.pid, {"expected_revision": 0, "effective_on": FIRST, "values": {
            "packs": [], "drugs": [], "holder": "", "crush_all": False, "print": [], "note": ""}}, actor=self.w.actor)
        self.assertEqual(self.carry(second), {"action": "unset"})

    def test_stop_in_another_prescription_expires_the_mark(self):
        second = self.marked()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start="2026-11-10", previous=_ref(second), confirmation="pending",
                                     pending_reason="period")])
        self.assertEqual(self.carry(second), {"action": "unset"})
        noted = self.update(second, onetime={"echo": second["onetime"]}, note="合成の訂正")
        self.assertEqual((noted["onetime"], noted["note"]), (second["onetime"], "合成の訂正"))
        self.assertEqual(self.carry(noted), {"action": "unset"})
        self.refused("onetime.expired", self.update, noted,
                     onetime={"echo": second["onetime"], "clear": True})

    def test_switch_protects_the_previous_drug_even_if_the_new_one_is_elsewhere(self):
        second = self.marked()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("switch", start="2026-11-10", role="new", previous=_ref(second))])
        self.assertEqual(self.carry(second), {"action": "unset"})
        self.refused("onetime.expired", self.update, second,
                     onetime={"echo": second["onetime"], "clear": True})

    def test_switch_away_from_an_unmarked_drug_does_not_move_the_mark(self):
        second = self.three_drugs()
        self.w.create("2026-11-10", _lines("2026-11-10", names="D"), kind="temporary", institution="合成別院",
                      changes=[_item("switch", start="2026-11-10", role="new", previous=_ref(second, 3))])
        self.assertEqual(self.carry(second, lines=_lines(THIRD, names="ABC"))["action"], "restore")

    def test_unmarked_stop_does_not_expire_the_mark_after_a_note_correction(self):
        second = self.three_drugs()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start="2026-11-10", previous=_ref(second, 3), confirmation="pending",
                                     pending_reason="period")])
        lines = _lines(THIRD, names="ABC")
        self.assertEqual(self.carry(second, lines=lines)["action"], "restore")
        noted = self.update(second, onetime={"echo": second["onetime"]}, note="合成の訂正")
        self.assertEqual(self.carry(noted, lines=lines)["action"], "restore")
        cleared = self.update(noted, onetime={"echo": second["onetime"], "clear": True}, note="合成の解除")
        self.assertIsNone(self.column(cleared))
        self.assertEqual(self.carry(cleared, lines=lines), {"action": "carry"})

    def test_marked_stop_still_expires_the_mark_after_a_note_correction(self):
        second = self.three_drugs()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start="2026-11-10", previous=_ref(second, 1), confirmation="pending",
                                     pending_reason="period")])
        self.assertEqual(self.carry(second), {"action": "unset"})
        noted = self.update(second, onetime={"echo": second["onetime"]}, note="合成の訂正")
        self.assertEqual(self.carry(noted), {"action": "unset"})
        self.refused("onetime.expired", self.update, noted,
                     onetime={"echo": second["onetime"], "clear": True})

    def test_correcting_the_dose_of_a_stopped_drug_cannot_recreate_the_mark(self):
        second = self.marked()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start="2026-11-10", previous=_ref(second))])
        changed = self.update(second, onetime={"echo": second["onetime"]}, lines=_lines(SECOND, amount="2"),
                              prep_groups=EVENING_APART, mixes=[])
        self.refused("onetime.protected", self.update, changed, onetime={"group_nos": [2, 3]})
        self.assertEqual(self.carry(changed, lines=_lines(THIRD, amount="2")), {"action": "unset"})
        self.refused("onetime.expired", self.update, changed, onetime={"echo": second["onetime"], "clear": True})

    def test_corrected_normal_dose_cannot_restore_a_held_drug(self):
        self.w.create("2026-10-10", _lines("2026-10-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("hold", start="2026-10-10", previous=_ref(self.first),
                                     confirmation="pending", pending_reason="period")])
        normal = self.update(self.first, lines=_lines(FIRST, amount="2"), prep_groups=ONE_PACK, mixes=[])
        second = self.register(normal, SECOND, lines=_lines(SECOND, amount="2"), groups=EVENING_APART,
                               onetime={"group_nos": [2, 3]})
        self.assertIsNone(second["onetime"]["normal"])
        self.assertEqual(self.carry(second, lines=_lines(THIRD, amount="2")), {"action": "unset"})

    def test_missing_prior_edition_keeps_the_stop_unknown_and_protected(self):
        second = self.three_drugs()
        self.w.create("2026-11-10", _lines("2026-11-10", names="C"), kind="temporary", institution="合成別院",
                      changes=[_item("stop", start="2026-11-10", previous=_ref(second, 3), confirmation="pending",
                                     pending_reason="period")])
        noted = self.update(second, onetime={"echo": second["onetime"]}, note="合成の訂正")
        lines = _lines(THIRD, names="ABC")
        with patch.object(impact, "archived_prescriptions", return_value={}):
            self.assertEqual(self.carry(noted, lines=lines), {"action": "unset"})
            self.refused("onetime.expired", self.update, noted,
                         onetime={"echo": second["onetime"], "clear": True})

    def test_evidence_never_overwrites_an_audited_field(self):
        second = self.marked()
        rows = self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0]

        def clash(db, key, evidence, **_):
            return {"note": "合成の上書き"}

        with patch.object(registration_evidence, "write_tx", clash):
            with self.assertRaisesRegex(RuntimeError, "evidence overwrites audited field: note"):
                self.register(self.first, THIRD, history=True)
            with self.assertRaisesRegex(RuntimeError, "evidence overwrites audited field: note"):
                self.update(second, onetime={"echo": second["onetime"]})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], rows)

    def test_protected_or_unknown_rows_refuse_the_mark(self):
        def make(code="protected", **options):
            options = {"groups": EVENING_APART, "onetime": {"group_nos": [2, 3]}, **options}
            self.refused(f"onetime.{code}", self.register, self.first, SECOND, **options)

        make(groups=EVENING_APART + [_group(4, "crush", ["morning"], 1)])
        for kind, text in (("2", "一包化"), ("4", "粉砕")):
            lines = _lines(SECOND)
            for row in lines:
                row["direction"] = dict(row["direction"], supplements=[{"kind": kind, "text": text}])
            make(lines=lines)
        make("invalid_packaging", onetime={"group_nos": [9]})
        order = {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed", "starts_on": SECOND,
                 "ends_on": "2026-11-05", "targets": [{"scope": "line", "number": 1}],
                 "value": {"method": "separate", "reason": "physician"}}
        values, params = self.copy(self.first, SECOND, groups=EVENING_APART, onetime={"group_nos": [2, 3]})
        values["instructions"] = [order]
        self.refused("onetime.use_period", lambda: self.w.write(
            "prescription.create", self.w.request(values, **params)))
        for shape in ({"echo": None}, {"group_nos": [1], "extra": 1}, []):
            with self.assertRaises(InvalidFields):
                self.register(self.first, SECOND, onetime=shape)

    def test_onetime_registration_needs_a_request_key_and_the_previewed_digest(self):
        values, params = self.copy(self.first, SECOND, groups=EVENING_APART, onetime={"group_nos": [2, 3]})
        body = self.w.request(values, **params)
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.create", {k: v for k, v in body.items() if k != "request_key"})
        with self.assertRaises(InvalidFields):
            self.w.write("prescription.create", {**body, "onetime": {"group_nos": [2]}})
        record = self.w.write("prescription.create", body)["record"]
        self.assertEqual(self.w.write("prescription.create", body)["record"], record)


class OnetimeMigration(TestCase):
    def test_existing_prescriptions_stay_unmarked_after_migration(self):
        tmp_path = Path(self.enterContext(TemporaryDirectory()))
        core, pharmacy = kit.REGISTRY.modules
        prior = kit.through(pharmacy, "onetime_packaging", tmp_path / "previous", before=True)
        path = tmp_path / "synthetic.db"
        with closing(homecare_store.connect(path, [core, prior])) as db, _world(db) as w:
            old = w.create("2026-12-07", [_drug("A")])
        with closing(kit.connect(path)) as db:
            assert prescriptions.prescription(db, old["prescription_id"]) == old
            assert db.execute("SELECT onetime FROM pharmacy_prescriptions").fetchone()[0] is None
