"""処方と手帳の追加指示を、各版の薬品行と照合した対応だけで比較する。"""
from copy import deepcopy
from unittest import TestCase

from homecare_store import transaction
from homecare_testkit import REGISTRY
import pharmacy_dispensing_comparison as comparison
import pharmacy_dispensing_sources as documents
import pharmacy_instruction_diff as diff
from pharmacy_instructions import MAX_INSTRUCTIONS
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
from rx_testkit import line
from techo_testkit import encode, example, oral_rp
import test_pharmacy_paper_trace as trace


def _packing(*numbers, scope="line", method="one_pack"):
    targets = [{"scope": scope, "number": n} for n in numbers] or [{"scope": "prescription"}]
    return {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": targets, "value": {"method": method}}


def _pairs(*sources):
    return [{"prescription_position": n, "source_position": source} for n, source in enumerate(sources, 1)]


_UNMATCHED = [{"prescription_position": 1, "unmatched_reason": "missing"},
              {"source_position": 1, "unmatched_reason": "added"}]


class TestInstructionCorrespondence(TestCase):
    def test_only_omitting_correspondence_allows_local_numbers(self):
        items = [_packing(1)]
        local = diff.compare_instructions(items, items)
        assert local["status"] == "same"
        split = _pairs(1) + [{"prescription_position": 1, "source_position": 2}]
        for pairs in ([], _UNMATCHED, split, _pairs(1, 1)):
            with self.subTest(pairs=pairs):
                result = diff.compare_instructions(items, items, line_pairs=pairs)
                assert result["status"] == "uncomparable" and result["digest"] != local["digest"]
                assert [row["reason"] for row in result["items"]] == ["prescribed_only", "dispensed_only"]
                assert all(not row["axes"] for row in result["items"])

    def test_partial_matching_never_reuses_a_number_or_drops_a_target(self):
        items = [_packing(1), _packing(2)]
        partial = _pairs(1) + [{"prescription_position": 2, "unmatched_reason": "partial"},
                               {"source_position": 2, "unmatched_reason": "added"}]
        split = _pairs(1, 2) + [{"prescription_position": 2, "source_position": 3}]
        for pairs in (_pairs(1), partial, _pairs(1, 2, 2), split):
            with self.subTest(pairs=pairs):
                result = diff.compare_instructions(items, items, line_pairs=pairs)
                first, left, right = result["items"]
                assert first["status"] == "same" and first["prescribed"] == first["dispensed"] == items[0]
                assert left["dispensed"] is right["prescribed"] is None
                assert left["prescribed"] == right["dispensed"] == items[1]
                both = [_packing(1, 2)]
                assert diff.compare_instructions(both, both, line_pairs=pairs)["status"] == "uncomparable"

    def test_whole_prescription_needs_every_row_on_both_sides(self):
        whole = [_packing()]
        for pairs, expected in (([], "uncomparable"), (_pairs(1), "uncomparable"), (_pairs(2, 1), "same")):
            result = diff.compare_instructions(whole, whole, line_pairs=pairs,
                                               prescribed_lines=[{}, {}], dispensed_lines=[{}, {}])
            assert result["status"] == expected

    def test_reordered_targets_compare_method_and_keep_original_references(self):
        before, after = [_packing(1, 2)], [_packing(1, 2, method="excluded")]
        original = deepcopy((before, after))
        pairs = _pairs(2, 1)
        result = diff.compare_instructions(before, after, line_pairs=pairs)
        assert result["status"] == "different"
        row, = result["items"]
        assert row["status"] == "different" and row["changed_axes"] == ["method"]
        assert result == diff.compare_instructions(before, after, line_pairs=pairs[::-1])
        assert diff.compare_instructions(before, before, line_pairs=pairs)["status"] == "same"
        assert (before, after) == original

    def test_each_rp_requires_its_own_complete_set_of_corresponding_rows(self):
        def compare(before, after, pairs, left=(1, 1, 2, 2), right=(1, 1, 2, 2)):
            rx = {"instructions": [before], "lines": [{"rp_no": n} for n in left]}
            book = {"instructions": [after], "lines": [{"rp_no": n} for n in right]}
            return comparison.compare_instructions(None, rx, book, pairs)

        first, second = _packing(1, scope="rp"), _packing(2, scope="rp")
        both = _packing(1, 2, scope="rp")
        swapped = _pairs(4, 3, 2, 1)
        assert compare(first, first, swapped)["status"] == "uncomparable"
        assert compare(first, second, swapped)["status"] == "same"
        assert compare(first, second, _pairs(4, 3))["status"] == "same"
        assert compare(first, second, _pairs(4))["status"] == "uncomparable"
        assert compare(both, both, swapped)["status"] == "same"
        # 同じ4行でも各剤の内訳が変わった場合、行の和集合では一致にしない。
        assert compare(both, both, _pairs(1, 3, 2, 4))["status"] == "uncomparable"
        assert compare(both, both, _pairs(1, 2, 3, 4), right=(1, 2, 2, 2))["status"] == "uncomparable"
        assert compare(first, first, _pairs(1, 2), left=(None, None))["status"] == "uncomparable"
        assert diff.compare_instructions([first], [first], line_pairs=_pairs(1))["status"] == "uncomparable"

    def test_components_and_diluent_follow_the_same_mapped_targets_as_prior_prescriptions(self):
        def edition(active, diluent):
            item = {"kind": "injection_mix", "status": "confirmed", "targets": [{"scope": "rp", "number": 1}],
                    "value": {"prep_mode": "single_fill", "components": [{"line_no": active, "role": "active"}],
                              "diluent": {"line_no": diluent, "name": "合成溶解液", "mode": "added"}}}
            return {"lines": [{"rp_no": 1}] * 3, "instructions": [item]}

        rx = edition(1, 2)
        for book, expected in ((edition(3, 1), "same"), (edition(3, 2), "uncomparable")):
            result = comparison.compare_instructions(None, rx, book, _pairs(3, 1, 2))
            prior = diff.compare_prior_instructions(rx, book, {1: 3, 2: 1, 3: 2})
            assert result["status"] == prior["status"] == expected


class TestStoredInstructionCorrespondence(TestCase):
    def setUp(self):
        self.case = trace.TestPaperTrace()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def hold(self, read_id, instructions=None):
        case = self.case
        with transaction(case.db):
            return documents.create_tx(case.db, REGISTRY, case.pid, read_id, actor=case.actor, allowed=None,
                                       expected_patient_version=1, instructions=instructions)["read_source_id"]

    def compare(self, rx, source, **options):
        case = self.case
        before, reads = case.db.total_changes, []

        def count_editions(sql):
            if "pharmacy_instruction_versions" in sql and "'dispensing'" in sql:
                reads.append(1)

        case.db.set_trace_callback(count_editions)
        try:
            result = comparison.compare(case.db, REGISTRY, case.pid, actor=case.actor, allowed=None,
                                        expected_patient_version=1, prescription_id=rx["prescription_id"],
                                        prescription_version=rx["version"], read_source_id=source, **options)
        finally:
            case.db.set_trace_callback(None)
        assert case.db.total_changes == before
        assert len(reads) == 1
        return result

    def test_unmatched_review_survives_combined_save_and_three_layer_history(self):
        case = self.case
        key = self.hold(case.scan("book")["read_id"], [_packing(1)])
        link = {"read_source_id": key, "expected_version": 1, "pairs": _UNMATCHED}
        body = {**case.request(instructions=[_packing(1)]), "expected_patient_version": 1, "dispensing_link": link}
        preview = case.write("preview", body)
        reviewed = preview["dispensing_link"]["instruction_comparison"]
        assert reviewed["status"] == "uncomparable" and reviewed["summary"]["same"] == 0
        paired = case.write("preview", {**body, "dispensing_link": {**link, "pairs": _pairs(1)}})
        assert paired["dispensing_link"]["instruction_comparison"]["status"] == "same"
        assert paired["digest"] != preview["digest"]
        saved = case.save(body, expected_digest=preview["digest"])
        history, = case.history(saved["prescription_id"])["three_layer"]["dispensing_sources"]
        result = self.compare(saved, key, expected_version=2)
        assert not result["proposals"] and not result["comparisons"]
        assert history["instruction_comparison"] == reviewed
        assert comparison.instruction_summary(result["instruction_comparison"]) == reviewed
        assert all(side is None or set(side) == {"targets"} for row in reviewed["items"]
                   for side in (row["prescribed"], row["dispensed"]))

    def test_absent_instruction_key_in_loaded_history_needs_no_second_read(self):
        key = self.hold(self.case.scan("book")["read_id"])
        saved = self.case.save(self.case.request(instructions=[_packing(1)]))
        result = self.compare(saved, key, expected_version=1, pairs=_pairs(1))
        assert result["instruction_comparison"]["summary"]["prescribed_only"] == 1

    def test_full_instruction_summary_uses_all_pairs_even_outside_the_line_page(self):
        case = self.case
        size = prescriptions.MAX_LINES
        rows, lines, items = example(date="R081218")[:7], [], []
        for n in range(1, size + 1):
            rows.extend(oral_rp(n, name="合成薬A錠５ｍｇ", usage="合成用法"))
            lines.append(line("合成薬A錠５ｍｇ", n, days=14))
            for slot in ("morning", "noon", "evening", "bedtime"):
                items.append({**_packing(n, scope="rp"), "timings": [slot]})
        assert len(items) == MAX_INSTRUCTIONS
        draft, = session.scan(case.db, REGISTRY, {"patient_id": case.pid, "scan_id": None,
                              "symbols": [(encode(rows), None)], "unreadable": 0},
                              actor=case.actor, staff_id=case.actor, allowed=None)["drafts"]
        book = deepcopy(items)
        book[-1]["value"]["method"] = "excluded"
        key = self.hold(draft["read_id"], book)
        values = {"patient_id": case.pid, "issued_on": "2026-12-17", "lines": lines, "instructions": items}
        saved = case.save({"values": values})
        unmatched = self.compare(saved, key, expected_version=1)
        assert not unmatched["proposals"]
        assert unmatched["instruction_comparison"]["summary"]["uncomparable"] == 2 * MAX_INSTRUCTIONS
        pairs = _pairs(*range(size, 0, -1))
        first = self.compare(saved, key, expected_version=1, pairs=pairs, comparison_page=(0, 1))
        saving = self.compare(saved, key, expected_version=1, pairs=pairs, comparison_page=(0, 0))
        assert len(first["comparisons"]) == 1 and not saving["comparisons"]
        assert first["instruction_comparison"] == saving["instruction_comparison"]
        shown = comparison.instruction_summary(first["instruction_comparison"])
        assert len(shown["items"]) == MAX_INSTRUCTIONS and shown["summary"]["same"] == MAX_INSTRUCTIONS - 1
        changed, = [item for item in shown["items"] if item["status"] == "different"]
        assert changed["changed_axes"] == ["method"]
        assert changed["prescribed"]["targets"] == [{"scope": "rp", "number": 1}]
        assert changed["dispensed"]["targets"] == [{"scope": "rp", "number": size}]
