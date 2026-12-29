"""前回Doと調製変更が、追加指示の対象を失った合成処方だけを除く。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
from homecare_testkit import REGISTRY, connect, staff_and_patient
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_drug_timeline as timeline
import pharmacy_prep as prep
import pharmacy_prescriptions as rx
import pharmacy_rx_products as products
import pharmacy_sources as sources
from rx_testkit import line


def _injection():
    volume = {"amount": "1", "unit": "mL", "basis": "product", "meaning": "preparation"}
    drugs = [line("合成注射薬" + name, form="5", unit="本", total_quantity=1, total_unit="本",
                  drug_code=f"69000000{n}", route="intravenous") for n, name in enumerate("甲乙丙", 1)]
    mixture = {"kind": "injection_mix", "status": "confirmed", "origin": {"kind": "manual"},
               "targets": [{"scope": "rp", "number": 1}],
               "value": {"prep_mode": "single_fill", "bags": 1,
                         "components": [{"line_no": 3, "role": "active", "withdraw_volume": volume}],
                         "diluent": {"line_no": 2, "name": "合成溶解液", "volume": volume, "mode": "added"}}}
    return {"lines": drugs, "instructions": [mixture]}


def _oral(*, pack=None, crush=False):
    rows = [line("合成薬" + name, days=7, drug_code=f"69000000{n}", started_on="2026-12-01")
            for n, name in enumerate("甲乙丙", 1)]
    values = {"lines": rows, "prep_groups": [{"group_no": 1, "kind": "crush", "positions": [3]}] if crush else []}
    if pack:
        values["instructions"] = [{"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
                                   "targets": [{"scope": "line", "number": pack}], "value": {"method": "one_pack"}}]
    return values


class MissingTargetPrep(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(products, "_lookup", lambda codes: {}))
        self.enterContext(patch.object(copying, "generic_resolver", lambda: None))
        self.db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        self.actor, self.pid = staff_and_patient(self.db)

    def issue(self, day, values, source="合成医院"):
        data = dict(values, patient_id=self.pid, issued_on=f"2026-12-{day:02}", institution=source)
        digest = rx.draft(self.db, data)["digest"]
        return rx.create(self.db, data, actor=self.actor, expected_digest=digest)

    def remove(self, key, position):
        self.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=?", (key, position))

    def preview(self, record, *, version=1):
        key = record["prescription_id"]
        origin = {"kind": "prescription", "id": key, "version": version}
        data = {field: record[field] for field in ("patient_id", "institution", "lines", "prep_groups", "mixes")}
        data.update(copied_from=key, issued_on="2026-12-03",
                    instructions=[dict(item, origin=origin) for item in record["instructions"]])
        return rx.draft(self.db, data, expected_source_version=version, expected_previous_key=f"source:{record['source_id']}")

    def test_manual_registration_keeps_unreadable_partner_and_never_copies_it(self):
        self.issue(1, _oral())
        prior = self.issue(2, _injection())
        self.remove(prior["prescription_id"], 2)
        values = dict(_oral(), patient_id=self.pid, issued_on="2026-12-03", institution="合成医院")
        shown = rx.draft(self.db, values)
        selection = shown["selection"]
        self.assertEqual(selection["state"], "unreadable_targets")
        self.assertIsNone(selection["previous"])
        self.assertEqual(selection["unchosen"], copying.reference(prior))
        self.assertEqual(selection["differences"], [])
        with self.assertRaises(InvalidFields):
            self.preview(prior)
        saved = rx.create(self.db, values, actor=self.actor, expected_digest=shown["digest"])
        self.assertFalse(saved.get("instructions"))
        self.assertFalse(saved.get("copied_from"))
        self.assertEqual([line["drug_name"] for line in saved["lines"]],
                         [line["drug_name"] for line in values["lines"]])

    def test_cancelling_unreadable_partner_invalidates_the_registration_review(self):
        older = self.issue(1, _oral())
        prior = self.issue(2, _oral(pack=3))
        self.remove(prior["prescription_id"], 3)
        values = dict(_oral(), patient_id=self.pid, issued_on="2026-12-03", institution="合成医院")
        shown = rx.draft(self.db, values)
        self.assertEqual(shown["selection"]["state"], "unreadable_targets")
        rx.void(self.db, prior["prescription_id"], "entry_error", "", expected_version=1, actor=self.actor)
        with self.assertRaises(InvalidFields) as stale:
            rx.create(self.db, values, actor=self.actor, expected_digest=shown["digest"])
        self.assertEqual(stale.exception.fields, ["expected_digest"])
        current = rx.draft(self.db, values)["selection"]
        self.assertEqual(current["previous"]["prescription_id"], older["prescription_id"])
        self.assertEqual(current["state"], "ok")

    def test_previous_filters_missing_component_and_diluent_after_selecting_latest(self):
        for position, source in ((2, "合成希釈液"), (3, "合成成分")):
            self.issue(1, _oral(), source)
            latest = self.issue(2, _injection(), source)
            self.remove(latest["prescription_id"], position)
            with self.assertRaises(InvalidFields) as failed:
                self.preview(latest)
            self.assertEqual(failed.exception.fields, ["instructions.1.targets"])
        key = self.issue(2, _injection(), "合成別院")["prescription_id"]
        self.remove(key, 1)  # 対象外の行が欠けても、元の2・3行目は使える。
        page = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "offset": "0", "previous": "1"})
        self.assertEqual(page.get("previous_omitted"), "other")
        self.assertEqual([row["prescription_id"] for row in page["previous"]], [key])
        choice, = page["previous"]
        self.assertEqual((choice["version"], choice["rp_count"], choice["drug_count"]), (1, 1, 2))
        self.assertFalse({"instruction_version", "instructions", "lines"} & choice.keys())
        self.assertFalse(sources.previous_for_patient(self.db, self.pid, used={key}))
        current = next(row for row in page["items"] if row["prescription_id"] == key)
        shown = self.preview(current)["instructions"][0]["value"]
        self.assertEqual((shown["components"][0]["line_no"], shown["diluent"]["line_no"]), (2, 1))
        with self.assertRaises(Conflict):
            self.preview(current, version=2)

    def test_latest_is_not_replaced_by_another_institution_beyond_the_first_page(self):
        def read(**params):
            return pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1", **params})

        older = self.issue(1, _oral(pack=1), "合成別院")["prescription_id"]
        self.assertNotIn("previous_omitted", read())
        latest = self.issue(2, _injection())["prescription_id"]
        for day in range(3, 23):
            voided = self.issue(day, _oral())["prescription_id"]
            rx.void(self.db, voided, "entry_error", "", expected_version=1, actor=self.actor)
        self.remove(latest, 2)
        page = read(offset="0")
        self.assertTrue(page["more"])
        self.assertTrue(all(row["voided_at"] for row in page["items"]))
        self.assertEqual(page.get("previous_omitted"), "latest")
        self.assertEqual([row["prescription_id"] for row in page["previous"]], [older])
        self.assertEqual(read(used=str(older))["previous"], [])
        self.assertEqual(read(used=str(older))["previous_omitted"], "latest")
        self.assertNotIn("previous_omitted", read(used=str(latest)))
        rx.void(self.db, latest, "entry_error", "", expected_version=1, actor=self.actor)
        self.assertNotIn("previous_omitted", read())
        self.assertEqual(read()["previous"][0]["prescription_id"], older)

    def test_previous_tracks_missing_prep_members_before_filtering_and_after_source_selection(self):
        valid = self.issue(1, _oral(), "合成別院")["prescription_id"]
        latest = self.issue(1, _oral(crush=True))["prescription_id"]
        self.remove(latest, 3)
        page = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "previous": "1"})
        self.assertEqual(page.get("previous_omitted"), "latest")
        self.assertEqual([item["prescription_id"] for item in page["previous"]], [valid])
        self.assertNotIn("missing_member", page["previous"][0])
        self.assertNotIn("previous_omitted", pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid}))

    def check_changes(self, unreadable, expected):
        result = pharmacy_api.read(self.db, "prep-changes", {"patient_id": self.pid})
        report = timeline.timeline(self.db, self.pid, start="2026-12-01", end="2026-12-31", today="2026-12-24")
        self.assertEqual(report["prep_unreadable"], unreadable)
        self.assertEqual([item["prescription_id"] for item in report["prep_changes"]], expected)
        self.assertEqual(result, {"items": report["prep_changes"], "unreadable": unreadable, "more": False})

    def test_missing_packing_target_blocks_crush_comparison_on_both_sides(self):
        self.issue(1, _oral())
        broken = self.issue(2, _oral(pack=1, crush=True))
        self.issue(3, _oral(crush=True))
        valid = self.issue(4, _oral(pack=2))
        self.remove(broken["prescription_id"], 1)
        self.remove(valid["prescription_id"], 1)
        self.check_changes(1, [valid["prescription_id"]])
        for day in ("2026-12-02", "2026-12-03"):
            self.assertEqual(prep.changes(self.db, self.pid, start=day, end=day),
                             {"items": [], "unreadable": 1, "more": False})

    def test_missing_target_counts_once_even_without_prep_groups(self):
        self.issue(1, _oral())
        broken = self.issue(2, _injection())
        self.issue(3, _oral())
        self.remove(broken["prescription_id"], 2)
        self.check_changes(1, [])

    def test_mix_number_without_definition_or_seal_counts_once_for_both_neighbours(self):
        self.issue(1, _oral())
        course = _oral()
        for row in course["lines"]:
            row["mix_no"] = 1
        course["mixes"] = [{"mix_no": 1, "rp_no": 1}]
        broken = self.issue(2, course)
        current = self.issue(3, _oral())
        self.check_changes(0, [current["prescription_id"], broken["prescription_id"]])
        self.db.execute("DELETE FROM pharmacy_prescription_mixes WHERE prescription_id=?", (broken["prescription_id"],))
        self.check_changes(1, [])
        for day in (broken["issued_on"], current["issued_on"]):
            self.assertEqual(prep.changes(self.db, self.pid, start=day, end=day),
                             {"items": [], "unreadable": 1, "more": False})

    def test_version_only_confirmation_keeps_the_seal_but_explicit_removal_replaces_it(self):
        self.issue(1, _oral(), "合成確認")
        confirmed = self.issue(2, _oral(pack=1, crush=True), "合成確認")["prescription_id"]
        rx.confirm_periods(self.db, confirmed, expected_version=1, actor=self.actor, registry=REGISTRY)
        self.issue(1, _oral(), "合成解除")
        cleared = self.issue(2, _oral(pack=1, crush=True), "合成解除")["prescription_id"]
        edit = {"instructions": []}
        digest = rx.draft(self.db, edit, prescription_id=cleared)["digest"]
        rx.update(self.db, cleared, edit, actor=self.actor, expected_version=1, expected_digest=digest)
        for key in (confirmed, cleared):
            self.remove(key, 1)
        self.check_changes(1, [cleared])
        choice, = sources.previous_for_patient(self.db, self.pid)
        self.assertEqual((choice["prescription_id"], choice["version"]), (cleared, 2))
        self.assertNotIn("instruction_version", choice)

    def test_out_of_scope_patient_is_rejected_before_either_read(self):
        for route, params in (("prescriptions", {"patient": self.pid, "previous": "1"}),
                              ("prep-changes", {"patient_id": self.pid})):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                pharmacy_api.read(self.db, route, params, allowed=set())

    def test_sql_count_does_not_grow_with_the_number_of_prescriptions(self):
        def reads(count):
            before = self.db.total_changes
            totals = []
            for read in (sources.previous_for_patient, prep.changes):
                sql = []
                self.db.set_trace_callback(sql.append)
                try:
                    result = read(self.db, self.pid)
                finally:
                    self.db.set_trace_callback(None)
                if read is prep.changes:
                    self.assertEqual(sum("FROM pharmacy_prescription_lines " in q for q in sql), 1)
                    result = result["items"]
                self.assertEqual(len(result), count)
                totals.append(len(sql))
            self.assertEqual(self.db.total_changes, before)
            return totals

        def add_pair(source):
            self.issue(1, _oral(), source)
            self.issue(2, _oral(pack=2, crush=True), source)

        add_pair("合成医院")
        single = reads(1)
        for i in range(7):
            add_pair(f"合成医院{i}")
        self.assertEqual(reads(8), single)
