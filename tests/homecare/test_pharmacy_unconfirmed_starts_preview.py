"""#1869 前回期間未確定の前回Doで、定期開始日の手動候補だけを preview へ返す。すべて架空の患者と一時DB。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
import pharmacy_carryover_registration as registration
from rx_testkit import line as rx_line
from test_pharmacy_medication_changes import _drug, _world

START, END = "2026-12-08", "2026-12-14"


class UnconfirmedStartsPreview(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def source_key(self, rx):
        source_id = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                                    (rx["prescription_id"],)).fetchone()[0]
        return f"source:{source_id}"

    def regular(self, key, rp, *, blank=True):
        dates = {} if blank else {"started_on": "2026-12-01", "ended_on": "2026-12-07"}
        return _drug(key, rp, days=7, **dates)

    def prn(self):
        return rx_line("合成頓服薬", 3, form="2", drug_code="690000003", times=5)

    def make_source(self, *, with_prn=True):
        lines = [self.regular("A", 1, blank=False), self.regular("B", 2, blank=False)]
        if with_prn:
            lines.append(self.prn())
        return self.w.create("2026-12-01", lines)

    def copy_values(self, source, *, with_prn=True):
        lines = [self.regular("A", 1), self.regular("B", 2)]
        if with_prn:
            lines.append(self.prn())
        return self.w.values(START, lines, copied_from=source["prescription_id"])

    def preview(self, source, values=None, **extra):
        body = {"values": values or self.copy_values(source, with_prn=len(source["lines"]) == 3),
                "expected_source_version": source["version"], "expected_previous_key": self.source_key(source),
                "regular_starts": True, **extra}
        return self.w.write("prescription.preview", body)["regular_starts"]

    def test_unconfirmed_previous_do_returns_manual_candidates_without_dates_or_confirmation(self):
        source = self.make_source()
        result = self.preview(source)
        self.assertIsNone(result["carryover"])
        self.assertEqual([(row["position"], row["reference_started_on"], row["previous_ended_on"]) for row in result["lines"]],
                         [(1, START, "2026-12-07"), (2, START, "2026-12-07"), (3, None, None)])
        candidates = result["unconfirmed"]
        self.assertEqual((candidates["reference_prescription_id"], candidates["reference_previous_version"],
                          candidates["reference_previous_ended_on"]), (source["prescription_id"], source["version"], "2026-12-07"))
        self.assertEqual(candidates["unconfirmed_reason"], {"code": "non_regular_mixed", "has_non_regular_mix": True,
                                                             "non_regular_reasons": ["prn_not_eligible"]})
        self.assertEqual([(group["rp_no"], group["positions"], group["days"], group["previous_ended_on"], group["selected"])
                          for group in candidates["eligible_rps"]],
                         [(1, [1], 7, "2026-12-07", False), (2, [2], 7, "2026-12-07", False)])
        self.assertTrue(all("lines" not in group and "started_on" not in group and "ended_on" not in group
                            for group in candidates["eligible_rps"]))
        self.assertEqual([(group["rp_no"], group["reasons"]) for group in candidates["excluded_rps"]],
                         [(3, ["direction", "match_unconfirmed", "prn_not_eligible"])])
        self.assertEqual((candidates["initial_filled_count"], candidates["preselected_rp_nos"],
                          candidates["confirm_periods"], candidates["initial_confirm_periods"],
                          candidates["period_confirmed_history"], candidates["next_continuation_basis"]),
                         (0, [], False, False, False, None))

    def test_current_prn_does_not_explain_an_unconfirmed_source(self):
        source = self.make_source(with_prn=False)
        candidates = self.preview(source, self.copy_values(source))["unconfirmed"]
        self.assertEqual(candidates["unconfirmed_reason"], {"code": "previous_period_unconfirmed",
                                                             "has_non_regular_mix": False, "non_regular_reasons": []})

    def test_unknown_window_does_not_mask_other_holds_or_missing_recorded_end(self):
        row = {"current_line": {"position": 1}, "assessment": {"reasons": ["period_unknown", "previous_period_unknown",
               "proposed_end_unknown", "residual_conflict", "schedule_unconfirmed"]},
               "previous_prescription": {"prescription_id": 1, "version": 2}}
        for end in (None, "2026-12-07"):
            with self.subTest(end=end):
                plan = {1: {"basis": {"previous_ended_on": end}, "reasons": ["period_unconfirmed"]}}
                _, scoped = registration._scoped_unconfirmed_entries([row], plan, 1, 2, ())
                self.assertEqual(scoped[0]["assessment"]["reasons"], ["residual_conflict", "schedule_unconfirmed"]
                                 if end else row["assessment"]["reasons"])

    def test_original_dates_retain_their_origin_and_unknown_input_stays_protected(self):
        source = self.make_source(with_prn=False)
        for origin in ("original", "paper_origin", "paper_source", "unrecognized"):
            with self.subTest(origin=origin):
                values = self.copy_values(source, with_prn=False)
                values["lines"][0].update(started_on="2026-12-09", ended_on="2026-12-15")
                candidates = self.preview(source, values, period_origins=[{"origin": origin},
                                                                          {"origin": "unknown_draft"}])["unconfirmed"]
                self.assertEqual([group["rp_no"] for group in candidates["eligible_rps"]], [2])
                group = candidates["excluded_rps"][0]
                row = group["preserved_lines"][0]
                self.assertEqual((row["rp_no"], row["started_on"]), (1, "2026-12-09"))
                if origin == "unrecognized":
                    self.assertIn("manual_edited", group["reasons"])
                else:
                    self.assertIn("original_start_specified", group["reasons"])
                    self.assertEqual((row["origin"], row["original_started_on"]), ("original", "2026-12-09"))

    def test_stale_auto_is_not_manual_or_accepted_as_a_verified_date(self):
        source = self.make_source(with_prn=False)
        origins = [{"origin": "auto"}, {"origin": "unknown_draft"}]
        values = self.copy_values(source, with_prn=False)
        values["lines"][0].update(started_on=START, ended_on=END)
        # 照合前の候補抽出と、照合後の公開応答を分けて検査する。
        entry = {"current_line": {**values["lines"][0], "position": 1, "manual_override": True}}
        _, scoped = registration._scoped_unconfirmed_entries([entry], {}, 1, 2, origins)
        row = scoped[0]["current_line"]
        self.assertEqual((row["origin"], row["manual_override"]), ("auto", False))
        with self.assertRaises(InvalidFields) as error:
            self.preview(source, values, period_origins=origins)
        self.assertEqual(error.exception.fields, ["period_origins"])

    def test_manual_input_is_excluded_without_losing_its_value(self):
        source = self.make_source()
        manual = self.copy_values(source)
        manual["lines"][0].update(started_on="2026-12-09", ended_on="2026-12-15")
        origins = [{"origin": "manual"}, {"origin": "unknown_draft"}, {"origin": "unknown_draft"}]
        candidates = self.preview(source, manual, period_origins=origins)["unconfirmed"]
        self.assertEqual([group["rp_no"] for group in candidates["eligible_rps"]], [2])
        excluded = {group["rp_no"]: group for group in candidates["excluded_rps"]}
        self.assertIn("manual_edited", excluded[1]["reasons"])
        self.assertEqual((excluded[1]["preserved_lines"][0]["started_on"], excluded[1]["preserved_lines"][0]["ended_on"]),
                         ("2026-12-09", "2026-12-15"))

    def test_cleared_start_is_not_selected(self):
        source = self.make_source()
        origins = [{"origin": "cleared"}, {"origin": "unknown_draft"}, {"origin": "unknown_draft"}]
        candidates = self.preview(source, period_origins=origins)["unconfirmed"]
        self.assertEqual([group["rp_no"] for group in candidates["eligible_rps"]], [2])
        excluded = {group["rp_no"]: group for group in candidates["excluded_rps"]}
        self.assertIn("explicitly_cleared", excluded[1]["reasons"])
        self.assertEqual((excluded[1]["preserved_lines"][0]["started_on"], excluded[1]["preserved_lines"][0]["origin"]),
                         (None, "cleared"))

    def test_confirmed_or_paper_sources_do_not_return_unconfirmed_candidates(self):
        confirmed = self.make_source(with_prn=False)
        confirmed = self.w.write("prescription.confirm-periods",
                                 {"id": confirmed["prescription_id"], "expected_version": confirmed["version"]})["record"]
        result = self.preview(confirmed, self.copy_values(confirmed, with_prn=False))
        self.assertIsNotNone(result["carryover"])
        self.assertNotIn("unconfirmed", result)

    def test_paper_source_is_not_selected(self):
        source = self.make_source()
        read_source = registration._source
        with patch.object(registration, "_source",
                          side_effect=lambda db, key: {**read_source(db, key), "read_source_kind": "rx"}):
            result = self.preview(source)
        self.assertNotIn("unconfirmed", result)


if __name__ == "__main__":
    import unittest
    unittest.main()
