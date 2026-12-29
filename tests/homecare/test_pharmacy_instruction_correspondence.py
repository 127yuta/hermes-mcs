"""処方と手帳、訪問、調剤の追加指示を、各版の薬品行と照合した対応だけで比較する。"""
from contextlib import contextmanager
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

import homecare_auth
from homecare_document_context import ContextError
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents
import homecare_links
import homecare_organizations as organizations
from homecare_records import InvalidFields
from homecare_store import Conflict, audit, transaction
from homecare_testkit import REGISTRY, staff
import homecare_visits
import pharmacy_api
import pharmacy_change_documents as change_documents
import pharmacy_copy as copying
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_comparison as comparison
import pharmacy_dispensing_sources as documents
import pharmacy_instruction_diff as diff
from pharmacy_instructions import MAX_INSTRUCTIONS
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_previsit as previsit
import pharmacy_read_session as session
import pharmacy_records_reports as reports
import pharmacy_visit_report as visit_report
from rx_testkit import historical, line
from scope_read_testkit import confirmed_report
from techo_testkit import encode, example, oral_rp
from test_pharmacy_missing_target_prep import _injection
import test_pharmacy_paper_trace as trace


def _packing(*numbers, scope="line", method="one_pack"):
    targets = [{"scope": scope, "number": n} for n in numbers] or [{"scope": "prescription"}]
    return {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": targets, "value": {"method": method}}


def _pairs(*sources):
    return [{"prescription_position": n, "source_position": source} for n, source in enumerate(sources, 1)]


def _course(order, *instructions):
    rows = [line(f"合成薬{name}錠５ｍｇ", pos, days=7, drug_code={"A": "690000001", "B": "690000002"}[name])
            for pos, name in enumerate(order, 1)]
    return {"lines": rows, "prep_groups": [], "mixes": [], "instructions": list(instructions)}


def _morning_group():
    course = _course("AB", _packing(1, scope="group"))
    course["prep_groups"] = [{"group_no": 1, "kind": "one_pack", "timings": ["morning"], "positions": [2]}]
    return course


def _mixture():
    course = _course("AB", {"kind": "mixing", "origin": {"kind": "manual"}, "status": "confirmed",
                             "targets": [{"scope": "mix", "number": 1}], "value": {"method": "compound"}})
    for row in course["lines"]:
        row.update(rp_no=1, mix_no=1)
    course["mixes"] = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2"}]
    return course


def _missing_members():
    return ((2, _morning_group(), "DELETE FROM pharmacy_prescription_prep_members WHERE prescription_id=?",
             "prep_groups.1.positions"),
            (5, _mixture(), "DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=2",
             "mixes.1"))


def _timed_packing():
    # 用法の全角・半角は比較では同じ。旧原本との照合では各行の表記が一致し、時点で2行を区別できる。
    rows = [line("合成薬A錠５ｍｇ", pos, usage=usage, days=7, per_day=2, amount="2", portions=["1.5", "0.5"])
            for pos, usage in enumerate(("合成用法１", "合成用法1"), 1)]
    origin = {"lines": [dict(rp_no=row["rp_no"], drug_name=row["drug_name"], drug_code=row["drug_code"],
                             code_system=row["code_system"], usage=row["usage"], days=row["days"],
                             **row["dosage"], portion_codes=codes)
                        for row, codes in zip(rows, (["C1", "C2"], ["C2", "C1"]), strict=True)]}
    return {"lines": rows, "instructions": [_packing(1), _packing(2, method="excluded")]}, origin


@contextmanager
def _line_reads(db, expected, *, origins=None):
    before, reads, papers = db.total_changes, [], []

    def count(sql):
        if "FROM pharmacy_prescription_lines " in sql:
            reads.append(1)
        if "FROM pharmacy_paper_prescriptions " in sql:
            papers.append(1)

    db.set_trace_callback(count)
    try:
        yield
    finally:
        db.set_trace_callback(None)
    assert db.total_changes == before and len(reads) == expected
    if origins is not None:
        assert len(papers) == origins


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

    def request(self, day, course, **values):
        return {"values": {"patient_id": self.case.pid, "issued_on": day, "institution": "合成医院",
                           "prescription_kind": "regular", **course, **values}}

    def correct(self, rx, course):
        return self.case.save({"id": rx["prescription_id"], "expected_version": rx["version"], "values": course})

    def start(self, order):
        return pharmacy_api.write(self.case.db, "dispensing.step", {
            "id": order["order_id"], "expected_version": order["version"], "step": order["step"], "action": "start"},
            actor=self.case.actor, registry=REGISTRY)["record"]

    def confirmed_visit_report(self, day):
        case = self.case
        org = organizations.create(case.db, {"name": "合成医院", "kind": "medical"}, actor=case.actor)["organization_id"]
        with transaction(case.db):
            organizations.link_tx(case.db, {"patient_id": case.pid, "organization_id": org,
                                  "relation": "physician", "started_on": day}, actor=case.actor)
        return confirmed_report(case.db, REGISTRY, case.actor, case.pid, org, "合成の記録", day)["id"]

    def test_changed_drugs_agree_in_preview_visit_and_report_and_do_not_rewrite_a_confirmed_report(self):
        case, day = self.case, "2026-12-12"
        items = [_packing(1), _packing(2, method="excluded")]
        prior = case.save(self.request("2026-12-01", _course("AB", *items)))
        request = self.request(day, _course("BA", *items))
        preview = case.write("preview", request)
        compared = preview["instruction_comparison"]["items"]
        assert [(i["current_positions"], i["changed_axes"]) for i in compared] == [([2], ["method"]), ([1], ["method"])]
        rx = case.save(request, expected_digest=preview["digest"])
        with _line_reads(case.db, 1):
            visits = reports.instruction_summaries_for_visits(case.db, {(case.pid, day), (case.pid, "2026-12-13")})
        review = visits[case.pid, day]
        assert len(visits) == 2 and review["previous_prescription_id"] == prior["prescription_id"]
        for section in ("visit_sheet", "report"):
            assert [(i["targets"], i["changed_axes"]) for i in review[section]["items"]] == [
                (items[1]["targets"], ["method"]), (items[0]["targets"], ["method"])]
        with _line_reads(case.db, 2):
            changes, _, _ = visit_report._prescription_lines(case.db, Mock(), rx["prescription_id"], ("prescription_changes",))
        assert visit_report.NO_CHANGE not in changes and sum("変更あり" in row for row in changes) == 2

        key = self.confirmed_visit_report(day)

        def frozen():
            return case.db.execute("SELECT values_json,binding_json,header_json,digest FROM document_versions "
                                   "WHERE document_id=?", (key,)).fetchall()

        saved = frozen()
        doc = homecare_documents.get(case.db, REGISTRY, key)
        assert len(saved) == 1 and doc["values"]["prescription_changes"][-len(changes):] == changes
        assert ["pharmacy.prescription", prior["prescription_id"]] in doc["evidence"]["prescription_changes"]
        assert ["pharmacy.prescription", prior["prescription_id"]] not in doc["evidence"]["prescription_list"]
        self.correct(rx, _course("BA", _packing(2), _packing(1, method="excluded")))
        assert reports.instruction_summary_for_visit(case.db, case.pid, day, section="visit_sheet") is None
        status, = pharmacy_api.read(case.db, "report-status", {"from": day, "to": day}, registry=REGISTRY)["items"]
        assert "instruction_summary" not in status and frozen() == saved

    def legacy_packing(self, day):
        case = self.case
        course, origin = _timed_packing()
        rx = case.save(self.request(day, course))
        key = rx["prescription_id"]
        with transaction(case.db):
            paper.save_paper_origin_tx(case.db, key, 1, case.pid, case.actor, origin)
        assert all("portion_codes" not in row for row in rx["lines"])
        return prescriptions.prescription(case.db, key)

    def test_stored_timings_need_no_paper_read_and_ambiguous_paper_rows_do_not_change_evidence(self):
        case = self.case
        course, origin = _timed_packing()
        modern = case.save(self.request("2026-12-01", course, paper_origin=origin))
        assert all(row.get("portion_codes") for row in modern["lines"])
        plain = case.save(self.request("2026-12-02", _course("B")))
        ids = {rx["prescription_id"] for rx in (modern, plain)}
        with _line_reads(case.db, 1, origins=0):
            assert set(visit_report.prescription_contents(case.db, ids)) == ids

        # 原本のどちらの行か決められなければ、その時点は書面にも根拠にも使わない。
        key = case.save(self.request("2026-12-03", {"lines": course["lines"][:1]}))["prescription_id"]
        before = visit_report.PRESCRIPTION.observe(case.db, key)
        origin["lines"][1]["usage"] = origin["lines"][0]["usage"]
        with transaction(case.db):
            paper.save_paper_origin_tx(case.db, key, 1, case.pid, case.actor, origin)
        with _line_reads(case.db, 1, origins=1):
            assert visit_report.PRESCRIPTION.observe(case.db, key) == before

    def test_paper_only_timing_changes_on_either_side_block_confirmation_until_regenerated(self):
        case, day = self.case, "2026-12-12"
        self.enterContext(patch("pharmacy_drug_search.config", return_value={}))
        prior, current = self.legacy_packing("2026-12-01"), self.legacy_packing(day)
        key = self.confirmed_visit_report(day)
        saved = homecare_documents.version(case.db, REGISTRY, key, 1)
        assert visit_report.NO_CHANGE in saved["values"]["prescription_changes"]
        with transaction(case.db):
            draft = lifecycle.start_correction_tx(case.db, REGISTRY, key, "合成の訂正",
                                                  expected_version=saved["version"], actor=case.actor)

        def confirm(document, *, actor=case.actor, allowed=None):
            with transaction(case.db):
                return lifecycle.confirm_tx(case.db, REGISTRY, key, expected_version=document["version"],
                                            expected_digest=document["digest"], actor=actor, allowed=allowed)

        current = self.correct(current, {"note": "合成の内部メモ"})
        current = self.correct(current, {"paper_origin": {**current["paper_origin"], "expires_on": "2026-12-20"}})
        assert homecare_documents.get(case.db, REGISTRY, key)["changed"] == []
        for rx, fields, expected in ((current, {"prescription_changes", "prescription_list"}, 2),
                                     (prior, {"prescription_changes"}, 0)):
            edited = deepcopy(rx["paper_origin"])
            for row in edited["lines"]:
                row["portion_codes"].reverse()
            updated = self.correct(rx, {"paper_origin": edited})
            assert updated["lines"] == rx["lines"] and updated["instructions"] == rx["instructions"]
            stale = homecare_documents.get(case.db, REGISTRY, key)
            assert stale["changed"] == [[visit_report.PRESCRIPTION.code, rx["prescription_id"]]]
            assert stale["problems"] == ["evidence_corrected"]
            with self.assertRaisesRegex(ContextError, "evidence_corrected"):
                confirm(draft)
            with _line_reads(case.db, 1, origins=1):
                reasons = change_documents.document_reasons(case.db, case.pid, [key])
            assert {(r["field"], r["prescription_id"]) for r in reasons} == {(f, rx["prescription_id"]) for f in fields}
            draft = pipeline.generate(case.db, REGISTRY, key, actor=case.actor)["document"]
            changes = draft["values"]["prescription_changes"]
            assert (visit_report.NO_CHANGE in changes) == (expected == 0)
            assert sum("一包化" in text and "変更あり" in text for text in changes) == expected

        clerk = staff(case.db, case.actor)["staff_id"]
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            confirm(draft, actor=clerk)
        with homecare_auth.bounded("clinical_draft"), self.assertRaisesRegex(ValueError, "auth_required"):
            confirm(draft)
        with _line_reads(case.db, 0, origins=0), self.assertRaisesRegex(ValueError, "project_not_allowed"):
            confirm(draft, allowed=set())
        assert confirm(draft)["confirmed_version"] == 2
        original = homecare_documents.version(case.db, REGISTRY, key, 1)
        assert original["digest"] == saved["digest"] and original["values"] == saved["values"]

    def test_each_order_compares_its_own_working_edition_after_a_move_and_a_correction(self):
        case = self.case
        items = [_packing(1), _packing(2, method="excluded")]
        rx = case.save(self.request("2026-12-01", _course("AB", *items)))
        order, = dispensing.for_prescription(case.db, rx)
        started = self.start(order)
        changed = self.correct(rx, _course("BA", *items))
        with _line_reads(case.db, 0):
            work, = dispensing.for_prescription(case.db, changed)
        summary = work["instruction_summary"]
        assert work["stale"] and summary["requires_recheck"] and summary["changed"]
        assert [i["changed_axes"] for i in summary["items"]] == [["method"], ["method"]]
        assert [i["targets"] for i in summary["items"]] == [items[1]["targets"], items[0]["targets"]]
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            pharmacy_api.write(case.db, "dispensing.step", {"id": started["order_id"],
                               "expected_version": started["version"], "step": started["step"], "action": "done",
                               "expected_digest": started["current_digest"]}, actor=case.actor, registry=REGISTRY)
        other = pharmacy_api.write(case.db, "dispensing.create", {"prescription": rx["prescription_id"],
                                   "expected_version": changed["version"], "kind": "partial"},
                                   actor=case.actor, registry=REGISTRY)["record"]
        self.start(other)
        moved = self.correct(changed, _course("BA", _packing(2), _packing(1, method="excluded")))
        with _line_reads(case.db, 1):
            board = pharmacy_api.read(case.db, "dispensing.board", {})["items"]
        by_version = {o["content_version"]: o["instruction_summary"] for o in board}
        assert not by_version[1]["requires_recheck"] and not by_version[1]["items"]
        assert by_version[2]["requires_recheck"] and len(by_version[2]["items"]) == 2
        revised = self.correct(moved, {"instructions": [_packing(1), _packing(2)]})
        first, second = dispensing.for_prescription(case.db, revised)
        for row, target in ((first, 1), (second, 2)):
            item, = row["instruction_summary"]["items"]
            assert item["changed_axes"] == ["method"] and item["targets"] == _packing(target)["targets"]

    def test_unresolved_targets_require_review_without_claiming_a_change_or_using_local_numbers(self):
        case = self.case
        prior = case.save(self.request("2026-12-01", _course("A", _packing(1))))
        order, = dispensing.for_prescription(case.db, prior)
        self.start(order)
        current = prior
        for order in ("AA", "B"):
            current = self.correct(current, _course(order, _packing(1)))
            board, = dispensing.for_prescription(case.db, current)
            summary = board["instruction_summary"]
            assert summary["requires_recheck"] and not summary["changed"]
            assert [i["status"] for i in summary["items"]] == ["uncomparable", "uncomparable"]
            notes = visit_report._instruction_report_lines(prior, current)
            assert len(notes) == 2 and all("要確認" in n and "変更あり" not in n for n in notes)
        # A second audit for the exact working version prevents any unique historical match.
        with transaction(case.db):
            audit(case.db, case.actor, "pharmacy.prescription.create", prior["prescription_id"], None, prior)
        current = self.correct(current, _course("A", _packing(1, method="excluded")))
        work, = dispensing.for_prescription(case.db, current)
        summary = work["instruction_summary"]
        assert summary["requires_recheck"] and all(i["status"] == "uncomparable" for i in summary["items"])

    def test_no_selected_partner_or_no_work_does_not_invent_a_change(self):
        case = self.case
        prior = case.save(self.request("2026-12-01", _course("A", _packing(1))))
        other = case.save(self.request("2026-12-05", _course("A", _packing(1, method="excluded")), institution="合成別院"))
        temporary = case.save(self.request("2026-12-08", _course("A", _packing(1, method="excluded")),
                                           prescription_kind="temporary"))
        with _line_reads(case.db, 0):
            assert reports.instruction_summaries_for_visits(
                case.db, {(case.pid, rx["issued_on"]) for rx in (prior, other, temporary)}, section="visit_sheet") == {}
        current = self.correct(prior, {"instructions": [_packing(1, method="excluded")]})
        work, = dispensing.for_prescription(case.db, current)
        assert work["content_version"] is None and not work["instruction_summary"]["requires_recheck"]
        assert not visit_report._instruction_report_lines(None, current)

    def test_rp_and_group_follow_their_members_and_an_empty_seal_needs_no_lines(self):
        case, day = self.case, "2026-12-12"

        def grouped(order, number):
            course = _course(order, _packing(number, scope="group"), _packing(3 - number, scope="rp"))
            course["prep_groups"] = [{"group_no": n, "kind": "one_pack", "positions": [n]} for n in (1, 2)]
            return course

        case.save(self.request("2026-12-01", grouped("AB", 1)))
        moved = case.save(self.request(day, grouped("BA", 2)))
        with _line_reads(case.db, 1):
            assert reports.instruction_summary_for_visit(case.db, case.pid, day, section="visit_sheet") is None
        changed = self.correct(moved, {"instructions": [_packing(1, scope="group"), _packing(2, scope="rp")]})
        review = reports.instruction_summary_for_visit(case.db, case.pid, day)
        assert review["visit_sheet"]["requires_attention"] and not review["has_changes"]
        items = review["visit_sheet"]["items"]
        assert len(items) == 4 and all(i["check_required"] and i["status"] == "uncomparable" for i in items)
        self.correct(changed, {"instructions": []})
        with _line_reads(case.db, 0):
            removed = reports.instruction_summary_for_visit(case.db, case.pid, day)
        assert [i["reason"] for i in removed["report"]["items"]] == ["prescribed_only"] * 2

    def test_visit_requires_a_stored_rp_before_reporting_an_addition_or_removal(self):
        case = self.case
        legacy = {"lines": [{"drug_name": "合成旧薬", "usage": "合成用法", "days": 7}]}
        historical(case.db, self.request("2026-12-01", legacy)["values"], actor=case.actor)
        added = case.save(self.request("2026-12-02", _course("AB", _packing(1, scope="rp"))))
        later = case.save(self.request("2026-12-03", _course("AB", _packing(1, scope="rp"))))
        cleared = self.correct(later, {"instructions": []})
        dates = {(case.pid, rx["issued_on"]) for rx in (added, cleared)}

        # The cleared edition no longer references its old RP. The legacy partner never had RP numbers.
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                            (cleared["prescription_id"],))
        with _line_reads(case.db, 0):
            valid = reports.instruction_summaries_for_visits(case.db, dates)
        for rx, reason in ((added, "dispensed_only"), (cleared, "prescribed_only")):
            summary = valid[case.pid, rx["issued_on"]]
            assert summary["has_changes"] and not summary["has_unconfirmed"]
            item, = summary["report"]["items"]
            assert item["reason"] == reason and item["targets"] == _packing(1, scope="rp")["targets"]

        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                            (added["prescription_id"],))
        assert case.history(added["prescription_id"])["instruction_state"] == "unreadable"
        with _line_reads(case.db, 1):
            broken = reports.instruction_summaries_for_visits(case.db, dates)
        for rx, reason in ((added, "missing_target"), (cleared, "missing_previous_target")):
            summary = broken[case.pid, rx["issued_on"]]
            assert not summary["has_changes"] and summary["has_unconfirmed"]
            for items in (summary["unconfirmed_items"], summary["visit_sheet"]["items"], summary["report"]["items"]):
                item, = items
                assert item["reason"] == reason and item["status"] == "uncomparable" and not item["targets"]

    def test_missing_group_member_is_neither_an_addition_nor_a_removal(self):
        case = self.case
        first, last = "2026-12-10", "2026-12-14"
        case.save(self.request("2026-12-01", _course("AB")))
        course = _course("AB", _packing(1, scope="group"))
        course["prep_groups"] = [{"group_no": 1, "kind": "one_pack", "positions": [1]}]
        rx = case.save(self.request("2026-12-08", course))
        case.save(self.request("2026-12-13", _course("AB")))
        dates = {(case.pid, day) for day in (first, last)}
        with _line_reads(case.db, 0):
            valid = reports.instruction_summaries_for_visits(case.db, dates)
        for day, reason in ((first, "dispensed_only"), (last, "prescribed_only")):
            review = valid[case.pid, day]
            assert review["has_changes"] and not review["has_unconfirmed"]
            assert [i["reason"] for i in review["report"]["items"]] == [reason]

        doc_id = self.confirmed_visit_report(first)
        saved = homecare_documents.version(case.db, REGISTRY, doc_id, 1)
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                            (rx["prescription_id"],))
        broken = prescriptions.prescription(case.db, rx["prescription_id"], for_review=True)
        assert broken["unreadable_targets"] == ["prep_groups.1.positions"]
        with _line_reads(case.db, 1):
            reviews = reports.instruction_summaries_for_visits(case.db, dates)
        for day, reason in ((first, "missing_target"), (last, "missing_previous_target")):
            review = reviews[case.pid, day]
            assert review == reports.instruction_summary_for_visit(case.db, case.pid, day)
            assert not review["has_changes"] and review["has_unconfirmed"]
            assert review["report"]["has_unconfirmed"] and review["visit_sheet"]["requires_attention"]
            for items in (review["unconfirmed_items"], review["visit_sheet"]["items"], review["report"]["items"]):
                item, = items
                assert item["reason"] == reason and not item["targets"] and item["status"] == "uncomparable"
        current = homecare_documents.version(case.db, REGISTRY, doc_id, 1)
        assert current["changed"] == [[visit_report.PRESCRIPTION.code, rx["prescription_id"]]]
        assert current["problems"] == ["evidence_corrected"]
        for field in ("values", "evidence", "header", "digest"):
            assert current[field] == saved[field]

    def test_empty_morning_group_and_single_surviving_mix_member_never_authorize_a_change_or_copy(self):
        case = self.case
        for day, course, delete, field in _missing_members():
            with self.subTest(field=field):
                source = f"合成医院{day}"
                first, current, last = (f"2026-12-0{n}" for n in (day - 1, day, day + 1))
                prior = case.save(self.request(first, _course("AB"), institution=source))
                saved = case.save(self.request(current, course, institution=source))
                key = saved["prescription_id"]
                params = {"patient": case.pid, "previous": "1"}
                page = pharmacy_api.read(case.db, "prescriptions", params)
                assert page["previous"][0]["prescription_id"] == key
                assert page["items"][0]["instruction_state"] == "present"
                with transaction(case.db):
                    case.db.execute(delete, (key,))
                page = pharmacy_api.read(case.db, "prescriptions", params)
                assert page["previous_omitted"] == "latest"
                assert not {key, prior["prescription_id"]} & {r["prescription_id"] for r in page["previous"]}
                for record in (page["items"][0], case.history(key)):
                    assert record["instruction_state"] == "unreadable" and "instructions" not in record
                    assert record["unreadable_targets"] == [field] and not record["prep_groups"] and not record["mixes"]
                with self.assertRaises(InvalidFields) as copy:
                    prescriptions.draft(case.db, self.request(last, course, copied_from=key)["values"],
                                        expected_source_version=1, expected_previous_key=f"source:{saved['source_id']}")
                assert copy.exception.fields == [field]
                case.save(self.request(last, _course("AB"), institution=source))
                with _line_reads(case.db, 1):
                    summaries = reports.instruction_summaries_for_visits(case.db, {(case.pid, d) for d in (current, last)})
                for date, reason in ((current, "missing_target"), (last, "missing_previous_target")):
                    summary = summaries[case.pid, date]
                    assert not summary["has_changes"] and summary["has_unconfirmed"]
                    for section in ("report", "visit_sheet"):
                        item, = summary[section]["items"]
                        assert item["reason"] == reason and item["status"] == "uncomparable"
                        assert not item["targets"] and "原本" in item["summary"]

    def test_missing_prior_preparation_keeps_current_correction_and_never_uses_an_older_course(self):
        case = self.case
        for day, course, delete, field in _missing_members():
            source = f"合成医院{day}"
            first, second, last = (f"2026-12-0{n}" for n in (day - 1, day, day + 1))
            case.save(self.request(first, _course("AB"), institution=source))
            prior = case.save(self.request(second, course, institution=source))
            current = case.save(self.request(last, _course("AB", _packing(1)), institution=source))
            key = current["prescription_id"]
            body = {"id": key, "expected_version": current["version"], "values": {"note": "合成の訂正"}}
            original = case.write("preview", body)
            with transaction(case.db):
                case.db.execute(delete, (prior["prescription_id"],))
            with self.subTest(field=field, route="previsit"), _line_reads(case.db, 2):
                section = previsit.sheet(case.db, case.pid, diff_only=True)["prescription_diff"]
                assert section == {"state": "unreadable_targets", "items": [], "evidence": [copying.reference(current)],
                                   "unchosen": copying.reference(prior)}
            with self.subTest(field=field, route="report"), _line_reads(case.db, 2):
                reading = Mock()
                changes, listed, shown = visit_report._prescription_lines(case.db, reading, key, ("prescription_changes",))
                reading.pin.assert_called_once_with(visit_report.PRESCRIPTION, prior["prescription_id"],
                                                    items=("prescription_changes",))
                assert shown and listed == copying.document_lines(current)
                assert len(changes) == 2 and "原本" in changes[1] and "比べられません" in changes[1]
                assert second in changes[1] and visit_report.NO_CHANGE not in changes
            with self.subTest(field=field, route="correction"):
                preview = case.write("preview", body)
                review = copying.review(case.db, key, "diff")
                for result in (preview, review):
                    assert result["comparison_state"] == "unreadable_targets" and result["previous"] is None
                    assert result["unchosen"] == copying.reference(prior)
                assert not preview["differences"] and not any(preview["marks"].values())
                assert "instruction_comparison" not in preview and original["digest"] != preview["digest"]
                with self.assertRaises(InvalidFields) as stale:
                    case.save(body, expected_digest=original["digest"])
                assert stale.exception.fields == ["expected_digest"]
                saved = case.save(body, expected_digest=preview["digest"])
                assert saved["note"] == body["values"]["note"] and saved["version"] == current["version"] + 1
                assert saved["instructions"] == current["instructions"] and saved["lines"] == current["lines"]
                assert case.history(prior["prescription_id"])["unreadable_targets"] == [field]

    def test_report_and_copy_review_bind_the_actual_unreadable_predecessor(self):
        case = self.case
        older = case.save(self.request("2026-12-01", _morning_group()))
        prior = case.save(self.request("2026-12-02", _morning_group()))
        current = case.save(self.request("2026-12-03", _course("AB")))
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_prep_members WHERE prescription_id IN (?,?)",
                            (older["prescription_id"], prior["prescription_id"]))
        key = current["prescription_id"]
        review = copying.review(case.db, key, "diff")
        assert review["unchosen"] == copying.reference(prior)
        doc = homecare_documents.get(case.db, REGISTRY, self.confirmed_visit_report(current["issued_on"]))
        evidence = doc["evidence"]["prescription_changes"]
        assert [visit_report.PRESCRIPTION.code, prior["prescription_id"]] in evidence
        assert [visit_report.PRESCRIPTION.code, older["prescription_id"]] not in evidence
        assert [visit_report.PRESCRIPTION.code, prior["prescription_id"]] not in doc["evidence"]["prescription_list"]
        assert "原本" in doc["values"]["prescription_changes"][-1]
        prescriptions.void(case.db, prior["prescription_id"], "entry_error", "",
                           expected_version=prior["version"], actor=case.actor)
        latest = copying.review(case.db, key, "diff")
        assert latest["comparison_state"] == review["comparison_state"] == "unreadable_targets"
        assert latest["unchosen"] == copying.reference(older)
        with self.assertRaises(Conflict):
            copying.copy_text(case.db, key, "diff", expected_digest=review["digest"], actor=case.actor)

    def test_missing_current_preparation_never_lists_partial_contents_or_allows_a_correction(self):
        case = self.case
        case.save(self.request("2026-12-01", _course("AB")))
        current = case.save(self.request("2026-12-02", _mixture()))
        key = current["prescription_id"]
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=2", (key,))
        with self.assertRaises(InvalidFields):
            case.write("preview", {"id": key, "expected_version": 1, "values": {"note": "合成の訂正"}})
        section = previsit.sheet(case.db, case.pid, diff_only=True)["prescription_diff"]
        assert section == {"state": "unreadable_targets", "items": [], "evidence": [copying.reference(current)],
                           "unchosen": None}
        doc = homecare_documents.get(case.db, REGISTRY, self.confirmed_visit_report(current["issued_on"]))
        for field in ("prescription_changes", "prescription_list"):
            notice, = doc["values"][field]
            assert "原本" in notice and "載せていません" in notice and "合成薬" not in notice
            assert [visit_report.PRESCRIPTION.code, key] in doc["evidence"][field]

    def test_every_group_and_mix_target_must_exist_on_both_sides(self):
        case = self.case
        groups = _course("AB", _packing(1, 2, scope="group"))
        groups["prep_groups"] = [{"group_no": n, "kind": "one_pack", "positions": [n]} for n in (1, 2)]
        prior = case.save(self.request("2026-12-01", groups))["prescription_id"]
        mixes = _mixture()
        mixes["lines"].extend(dict(row, mix_no=2, rp_no=2) for row in _course("AB")["lines"])
        mixes["mixes"].append({"mix_no": 2, "rp_no": 2, "ratio_text": "2:1"})
        item, = mixes["instructions"]
        item["value"]["method"] = "at_use"
        item["targets"].append({"scope": "mix", "number": 2})
        current = case.save(self.request("2026-12-02", mixes))["prescription_id"]
        with transaction(case.db):
            # The remaining preparations are valid. One target of each sealed instruction is missing.
            for table in ("pharmacy_prescription_prep_members", "pharmacy_prescription_prep_groups"):
                case.db.execute(f"DELETE FROM {table} WHERE prescription_id=? AND group_no=2", (prior,))
            case.db.execute("UPDATE pharmacy_prescription_lines SET mix_no=NULL WHERE prescription_id=? AND mix_no=2",
                            (current,))
            case.db.execute("DELETE FROM pharmacy_prescription_mixes WHERE prescription_id=? AND mix_no=2", (current,))
        for key in (prior, current):
            assert case.history(key)["unreadable_targets"] == ["instructions.1.targets"]
        with _line_reads(case.db, 1):
            summary = reports.instruction_summary_for_visit(case.db, case.pid)
        assert not summary["has_changes"] and summary["has_unconfirmed"]
        for section in ("report", "visit_sheet"):
            items = summary[section]["items"]
            assert [i["reason"] for i in items] == ["missing_target", "missing_previous_target"]
            assert all(not i["targets"] for i in items)

    def test_broken_preparations_without_a_seal_are_local_and_sparse_members_are_not_renumbered_in_storage(self):
        case = self.case
        good = _mixture()
        group = _morning_group()
        good["prep_groups"] = group["prep_groups"]
        good["instructions"] += group["instructions"]
        saved = case.save(self.request("2026-12-01", good))
        valid = saved["prescription_id"]
        with transaction(case.db):
            for table in ("pharmacy_prescription_lines", "pharmacy_prescription_prep_members"):
                case.db.execute(f"UPDATE {table} SET position=8 WHERE prescription_id=? AND position=2", (valid,))
        broken = set()
        for day, (course, damage) in enumerate((
                (_morning_group(), "DELETE FROM pharmacy_prescription_prep_groups WHERE prescription_id=?"),
                (_morning_group(), "UPDATE pharmacy_prescription_prep_members SET position=1 WHERE prescription_id=?"),
                (_mixture(), "DELETE FROM pharmacy_prescription_mixes WHERE prescription_id=?"),
                (_mixture(), "UPDATE pharmacy_prescription_mixes SET rp_no=2 WHERE prescription_id=?"),
                (_mixture(), "UPDATE pharmacy_prescription_lines SET rp_no=2 WHERE prescription_id=? AND position=2"),
        ), 2):
            course["instructions"] = []
            key = case.save(self.request(f"2026-12-0{day}", course, institution=f"合成別院{day}"))["prescription_id"]
            with transaction(case.db):
                case.db.execute(damage, (key,))
            broken.add(key)
        page = pharmacy_api.read(case.db, "prescriptions", {"patient": case.pid, "previous": "1"})
        assert page["previous_omitted"] == "latest" and [r["prescription_id"] for r in page["previous"]] == [valid]
        assert {r["prescription_id"] for r in page["items"] if r["instruction_state"] == "unreadable"} == broken
        current = page["items"][-1]
        assert current["instruction_state"] == "present" and current["instructions"] == saved["instructions"]
        assert current["prep_groups"] == saved["prep_groups"] and current["mixes"] == saved["mixes"]
        assert [row["position"] for row in prescriptions.prescription(case.db, valid, positions=True)["lines"]] == [1, 8]
        with _line_reads(case.db, 1):
            summaries = reports.instruction_summaries_for_visits(
                case.db, {(case.pid, row["issued_on"]) for row in page["items"]})
        intact = summaries.pop((case.pid, saved["issued_on"]))
        assert not intact["has_unconfirmed"] and not intact["has_changes"] and not intact["report"]["items"]
        assert {s["prescription_id"] for s in summaries.values()} == broken
        assert all(s["report"]["items"][0]["reason"] == "missing_target" and not s["has_changes"]
                   for s in summaries.values())

    def test_existing_component_or_diluent_that_left_the_mix_is_not_a_valid_target(self):
        case = self.case
        with patch("pharmacy_rx_products._lookup", return_value={}):
            for position in (2, 3):
                course = _injection()
                for row in course["lines"][1:]:
                    row["mix_no"] = 1
                course["mixes"] = [{"mix_no": 1, "rp_no": 1}]
                course["instructions"][0]["targets"] = [{"scope": "mix", "number": 1}]
                key = case.save(self.request(f"2026-12-0{position}", course))["prescription_id"]
                with transaction(case.db):
                    case.db.execute("UPDATE pharmacy_prescription_lines SET mix_no=NULL, mixing=NULL "
                                    "WHERE prescription_id=? AND position=?", (key, position))
                    case.db.execute("UPDATE pharmacy_prescription_lines SET mix_no=1, mixing=1 "
                                    "WHERE prescription_id=? AND position=1", (key,))
                assert case.history(key)["unreadable_targets"] == ["instructions.1.targets"]

    def test_first_missing_target_is_identical_in_daily_and_monthly_staff_views(self):
        case, first, last = self.case, "2026-12-10", "2026-12-14"
        homecare_links.link(case.db, case.pid, 11, actor=case.actor)

        def read(route, params, allowed=11):
            return pharmacy_api.read(case.db, route, params, registry=REGISTRY, allowed={allowed})

        def report(day):
            visit = homecare_visits.create(case.db, REGISTRY, {"patient_id": case.pid, "staff_id": case.actor,
                                            "visit_date": day, "kind": "pharmacy.home_visit", "status": "done",
                                            "start_time": "08:00"}, actor=case.actor)
            with transaction(case.db):
                record = reports.create_tx(case.db, {"visit_id": visit["visit_id"], "patient_id": case.pid,
                                           "patient_specific": "合成の所見", "guidance": "合成の指導"}, actor=case.actor)
                reports.confirm_tx(case.db, REGISTRY, record["record_id"], expected_version=record["version"], actor=case.actor)
                draft = reports.draft_report_tx(case.db, REGISTRY, record["record_id"], "physician",
                                                recipient="合成医院", actor=case.actor)
                return reports.confirm_report_tx(case.db, REGISTRY, draft["report_id"], expected_version=draft["version"],
                                                 actor=case.actor)

        paper = report(first)
        report(last)
        selected = {"id": paper["report_id"], "patient_id": case.pid, "version": paper["version"]}
        saved = read("report-document", selected)["document"]
        rx = case.save(self.request("2026-12-08", _course("AB", _packing(1))))
        case.save(self.request("2026-12-13", _course("AB")))
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                            (rx["prescription_id"],))
        daily, = read("report-status", {"from": first, "to": first})["items"]
        month = {"from": "2026-12-01", "to": "2026-12-31"}
        same, later = read("report-status", month)["items"]
        assert same == daily
        assert later["instruction_summary"]["report"]["items"][0]["reason"] == "missing_previous_target"
        run = read("visit-run", {"patient": case.pid, "visit": daily["visit_id"]})["instruction_summary"]
        doc = read("report-document", selected)["document"]
        context = doc.pop("instruction_summary")
        assert doc == saved and context["previous_prescription_id"] is None
        assert context["has_unconfirmed"] and not context["has_changes"]
        assert run["visit_sheet"] == context["visit_sheet"] and daily["instruction_summary"]["report"] == context["report"]
        for section in ("report", "visit_sheet"):
            item, = context[section]["items"]
            assert item["reason"] == "missing_target" and not item["targets"]
        with _line_reads(case.db, 0):
            assert read("report-status", month, 12)["items"] == []
            assert "instruction_summary" not in read("report-document", {"id": paper["report_id"]})["document"]
            with self.assertRaisesRegex(Conflict, "version_conflict"):
                read("report-document", {**selected, "version": paper["version"] - 1})

    def test_only_current_references_matter_even_without_a_partner(self):
        case = self.case
        old = case.save(self.request("2026-12-01", _course("AB", _packing(1))))
        moved = self.correct(old, {"instructions": [_packing(2)]})
        cleared = case.save(self.request("2026-12-02", _course("AB", _packing(1)), institution="合成別院"))
        cleared = self.correct(cleared, {"instructions": []})
        with patch("pharmacy_rx_products._lookup", return_value={}):
            injection = case.save(self.request("2026-12-03", _injection(), institution="合成注射薬"))
        with transaction(case.db):
            for rx, pos in ((moved, 1), (cleared, 1), (injection, 2)):
                case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=?",
                                (rx["prescription_id"], pos))
        with _line_reads(case.db, 0):
            assert not reports.instruction_summaries_for_visits(
                case.db, {(case.pid, rx["issued_on"]) for rx in (moved, cleared)}, section="report")
        with _line_reads(case.db, 1):
            review = reports.instruction_summary_for_visit(case.db, case.pid, injection["issued_on"])
        item, = review["report"]["items"]
        assert item["reason"] == "missing_target" and not item["targets"] and not review["has_changes"]

    def test_missing_prior_blocks_comparison_but_not_a_current_check_on_a_known_line(self):
        case, day = self.case, "2026-12-12"
        prior = case.save(self.request("2026-12-01", _course("BA", _packing(1))))
        check = {"kind": "processing", "origin": {"kind": "manual"}, "status": "confirmed",
                 "targets": [{"scope": "line", "number": 2}],
                 "value": {"method": "crush", "confirmation": {"status": "unconfirmed"}}}
        current = case.save(self.request(day, _course("AB", _packing(1), check)))
        for rx in (prior, current):
            with transaction(case.db):
                case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                                (rx["prescription_id"],))
            with _line_reads(case.db, 1):
                summaries = reports.instruction_summaries_for_visits(case.db, {(case.pid, day), (case.pid, "2026-12-14")})
            summary = summaries[case.pid, day]
            assert summary["has_unconfirmed"] and not summary["has_changes"]
            assert summary["previous_prescription_id"] == prior["prescription_id"]
            assert summary["visit_sheet"]["requires_attention"]
            expected = ["processing_unconfirmed", "missing_previous_target"]
            if rx is current:
                expected.insert(1, "missing_target")
            for items in (summary["unconfirmed_items"], summary["visit_sheet"]["items"], summary["report"]["items"]):
                assert [i["reason"] for i in items] == expected
                assert items[0]["targets"] == (check["targets"] if rx is prior else [])
                assert all(not i["targets"] for i in items[1:])

    def test_unpaired_check_follows_the_remaining_drug_not_its_old_number(self):
        case = self.case
        check = {"kind": "processing", "origin": {"kind": "manual"}, "status": "confirmed",
                 "targets": [{"scope": "line", "number": 2}],
                 "value": {"method": "crush", "confirmation": {"status": "unconfirmed"}}}
        rx = case.save(self.request("2026-12-01", _course("AB", check)))
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1",
                            (rx["prescription_id"],))
        summary = reports.instruction_summary_for_visit(case.db, case.pid)
        for section in ("report", "visit_sheet"):
            item, = summary[section]["items"]
            assert item["reason"] == "processing_unconfirmed" and item["targets"] == _packing(1)["targets"]

    def test_unconfirmed_instruction_stays_visible_without_a_partner_and_hides_its_note(self):
        case = self.case
        item = {"kind": "processing", "origin": {"kind": "manual"}, "status": "confirmed",
                "targets": [{"scope": "line", "number": 1}], "value": {"method": "crush",
                "confirmation": {"status": "unconfirmed"}, "note": "合成の内部メモ"}}
        first = case.save(self.request("2026-12-01", _course("A", item)))
        work, = dispensing.for_prescription(case.db, first)
        assert work["instruction_summary"]["blocked_steps"] == ["packaging", "audit", "set"]
        review = reports.instruction_summary_for_visit(case.db, case.pid)
        assert review["has_unconfirmed"] and not review["has_changes"]
        note, = visit_report._instruction_report_lines(None, first)
        assert "薬剤師未確認" in note and "合成の内部メモ" not in str((note, review, work["instruction_summary"]))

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

    def test_history_distinguishes_empty_and_cleared_only_on_display_reads(self):
        case = self.case
        empty = case.save(self.request("2026-12-01", _course("A")))
        prior = case.save(self.request("2026-12-02", _course("A", _packing(1))))
        cleared = self.correct(prior, {"instructions": []})
        cleared = self.correct(cleared, {"note": "合成の追記"})
        present = case.save(self.request("2026-12-03", _course("B", _packing(1))))
        saved = [present, cleared, empty]
        assert prescriptions.for_patient(case.db, case.pid) == saved
        assert all("instruction_state" not in row for row in saved)
        assert not case.db.execute("""
            SELECT 1 FROM audit_events WHERE kind LIKE 'pharmacy.prescription.%' AND
              (json_type(before_json, '$.instruction_state') IS NOT NULL OR
               json_type(after_json, '$.instruction_state') IS NOT NULL)""").fetchone()

        params = {"patient": case.pid}
        before, statements = case.db.total_changes, []
        case.db.set_trace_callback(statements.append)
        try:
            page = pharmacy_api.read(case.db, "prescriptions", params)
        finally:
            case.db.set_trace_callback(None)
        assert sum("pharmacy_instruction_versions" in sql for sql in statements) == 1
        assert sum("pharmacy_instruction_targets" in sql for sql in statements) == 1
        assert page["history_revision"] == str(sum(row["version"] for row in saved))
        residual = pharmacy_api.read(case.db, "prescriptions", {**params, "residual": "1"})["items"]
        for row, shown, remaining, state in zip(saved, page["items"], residual, ("present", "cleared", "empty"), strict=True):
            key = row["prescription_id"]
            for record in (shown, case.history(key)):
                assert record["instruction_state"] == state and "instruction_version" not in record
                assert prescriptions.public_record(record) == row
                assert dispensing.content_digest(record) == dispensing.content_digest(row)
                assert ("instructions" in record) == (state == "present")
            detail, = pharmacy_api.read(case.db, "prescriptions", {**params, "residual": "1", "id": key})["items"]
            for record in (remaining, detail):
                assert not {"instruction_state", "instruction_version"} & record.keys()
                assert record["instructions"] == row.get("instructions", []) and "residual_day_reasons" in record
        assert case.db.total_changes == before

    def test_history_preserves_ordered_targets_and_never_infers_empty_from_missing_information(self):
        case = self.case
        retained = case.save(self.request("2026-12-01", _course("AB", _packing(2))))
        broken = case.save(self.request("2026-12-02", _course("AB", _packing(1), _packing(2))))
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE position=1 AND prescription_id IN (?,?)",
                            (retained["prescription_id"], broken["prescription_id"]))
        missing, current = pharmacy_api.read(case.db, "prescriptions", {"patient": case.pid})["items"]
        for record in (current, case.history(retained["prescription_id"])):
            assert record["instruction_state"] == "present" and record["instructions"] == [_packing(1)]
            assert "position" not in record["lines"][0]
        for record in (missing, case.history(broken["prescription_id"])):
            assert record["instruction_state"] == "unreadable" and "instructions" not in record
            assert record["unreadable_targets"] == ["instructions.1.targets"]

        # An older projection without the exact pointer cannot establish a zero count.
        headers = case.db.execute("SELECT prescription_id, patient_id, version FROM pharmacy_prescriptions")
        records = prescriptions._with_lines(case.db, headers, for_review=True, include_instruction_state=True)
        assert len(records) == 2
        assert all(row["instruction_state"] == "unavailable" and "instructions" not in row for row in records)

    def test_missing_first_rp_blocks_both_a_lost_target_and_a_shifted_survivor(self):
        case = self.case
        lost = case.save(self.request("2026-12-01", _course("ABA", _packing(1, scope="rp"))))
        course = _course("ABA", _packing(2, scope="rp"))
        course["prep_groups"] = [{"group_no": 1, "kind": "one_pack", "positions": [3]}]
        current = case.save(self.request("2026-12-02", course))
        key = current["prescription_id"]
        with transaction(case.db):
            case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE position=1 AND prescription_id IN (?,?)",
                            (lost["prescription_id"], key))

        page = pharmacy_api.read(case.db, "prescriptions", {"patient": case.pid, "previous": "1"})
        assert page["previous"] == [] and page["previous_omitted"] == "latest"
        for record in (*page["items"], case.history(key), case.history(lost["prescription_id"])):
            assert record["rp_numbers"] == [2, 3]
            assert record["instruction_state"] == "unreadable" and "instructions" not in record
            assert record["unreadable_targets"] == ["instructions.1.targets"] and not record["prep_groups"]
        with _line_reads(case.db, 1):
            changes = pharmacy_api.read(case.db, "prep-changes", {"patient_id": case.pid})
        assert changes == {"items": [], "unreadable": 2, "more": False}
        with _line_reads(case.db, 1):
            summary = reports.instruction_summary_for_visit(case.db, case.pid, current["issued_on"])
        assert not summary["has_changes"] and summary["has_unconfirmed"]
        assert [item["reason"] for item in summary["report"]["items"]] == ["missing_target", "missing_previous_target"]

        # Even an editor that already renumbered the remaining rows must not transfer RP 2 to the former RP 3.
        edited = _course("BA", _packing(2, scope="rp"))
        with self.assertRaises(InvalidFields) as preview:
            prescriptions.draft(case.db, edited, prescription_id=key)
        with self.assertRaises(InvalidFields) as update:
            prescriptions.update(case.db, key, edited, expected_version=1, actor=case.actor)
        with self.assertRaises(InvalidFields) as copy:
            values = self.request("2026-12-03", edited, copied_from=key)["values"]
            prescriptions.draft(case.db, values, expected_source_version=1)
        for error in (preview, update, copy):
            assert error.exception.fields == ["instructions.1.targets"]
        assert case.history(key)["version"] == 1

    def test_repeated_nonadjacent_rp_cannot_reassign_line_or_group_by_display_order(self):
        case = self.case
        for n, scope in enumerate(("line", "group"), 1):
            course = _course("ABA", _packing(2 if scope == "line" else 1, scope=scope))
            if scope == "group":
                course["prep_groups"] = [{"group_no": 1, "kind": "one_pack", "positions": [2]}]
            saved = case.save(self.request(f"2026-12-0{n}", course))
            key = saved["prescription_id"]
            with transaction(case.db):
                case.db.execute("UPDATE pharmacy_prescription_lines SET rp_no=1 WHERE prescription_id=? AND position=3",
                                (key,))
            record = case.history(key)
            assert record["rp_numbers"] == [1, 2, 1]
            assert record["instruction_state"] == "unreadable" and "instructions" not in record
            assert not record["prep_groups"] and record["unreadable_targets"]
            page = pharmacy_api.read(case.db, "prescriptions", {"patient": case.pid, "previous": "1"})
            assert page["previous"] == [] and page["previous_omitted"] == "latest"
            with self.assertRaises(InvalidFields):
                self.correct(saved, course)
            assert case.history(key)["version"] == 1

    def test_each_rp_target_needs_a_complete_ordered_numbering_even_after_a_valid_line_target(self):
        case = self.case
        course = _course("ABA", _packing(2), _packing(3, 1, scope="rp"))
        key = case.save(self.request("2026-12-01", course))["prescription_id"]
        for numbers in ((1, 2, 2), (1, 3, 3), (1, 3, 2), (1, None, 3), (None, None, None)):
            with self.subTest(numbers=numbers):
                with transaction(case.db):
                    case.db.executemany("UPDATE pharmacy_prescription_lines SET rp_no=? WHERE prescription_id=? AND position=?",
                                        [(n, key, pos) for pos, n in enumerate(numbers, 1)])
                record = case.history(key)
                assert record["unreadable_targets"] == ["instructions.2.targets"]
                assert record["instruction_state"] == "unreadable" and "instructions" not in record
                with _line_reads(case.db, 1):
                    summary = reports.instruction_summary_for_visit(case.db, case.pid, record["issued_on"])
                item, = summary["visit_sheet"]["items"]
                assert item["reason"] == "missing_target" and not item["targets"] and not summary["has_changes"]

    def test_rp_components_and_diluent_must_still_belong_to_the_selected_rp(self):
        case = self.case
        with patch("pharmacy_rx_products._lookup", return_value={}):
            for component, diluent in ((2, 3), (3, 2)):
                course = _injection()
                value = course["instructions"][0]["value"]
                value["components"][0]["line_no"], value["diluent"]["line_no"] = component, diluent
                key = case.save(self.request(f"2026-12-0{component}", course))["prescription_id"]
                with transaction(case.db):
                    case.db.execute("UPDATE pharmacy_prescription_lines SET rp_no=2 WHERE prescription_id=? AND position=3",
                                    (key,))
                assert case.history(key)["unreadable_targets"] == ["instructions.1.targets"]

    def test_sparse_positions_keep_valid_rp_targets_and_legacy_rows_need_no_rp(self):
        case = self.case
        legacy = {"lines": [{"drug_name": f"合成旧薬{name}", "usage": "合成用法", "days": 7} for name in "AB"]}
        legacy["lines"][0].update(one_pack=True, mixing=True)
        old = historical(case.db, self.request("2026-12-01", legacy, institution="合成別院")["values"], actor=case.actor)
        course = _course("ABA", _packing(2, 1, scope="rp"))
        course["lines"][1]["rp_no"], course["lines"][2]["rp_no"] = 1, 2
        saved = case.save(self.request("2026-12-02", course))
        with transaction(case.db):
            case.db.execute("UPDATE pharmacy_prescription_lines SET position=7 WHERE prescription_id=? AND position=3",
                            (saved["prescription_id"],))
        page = pharmacy_api.read(case.db, "prescriptions", {"patient": case.pid, "previous": "1"})
        assert [item["prescription_id"] for item in page["previous"]] == [saved["prescription_id"], old["prescription_id"]]
        current, previous = page["items"]
        assert current["instruction_state"] == "present" and current["instructions"] == course["instructions"]
        assert current["rp_numbers"] == [1, 1, 2]
        assert previous["instruction_state"] == "empty" and "unreadable_targets" not in previous
        assert previous["rp_numbers"] == [1, 1] and all(row["rp_no"] is None for row in previous["lines"])
        assert previous["lines"][0]["one_pack"] and previous["lines"][0]["mixing"]
        assert not previous["prep_groups"] and not previous["mixes"]
        with _line_reads(case.db, 0):
            assert not reports.instruction_summaries_for_visits(
                case.db, {(case.pid, rx["issued_on"]) for rx in (old, saved)}, section="report")
        assert self.correct(saved, {"note": "合成追記"})["instructions"] == course["instructions"]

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
