"""交付のなかった回の前後を、完全合成の処方と照会だけで照合する。"""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from pharmacy_zero_dispense_followups import evaluate
from rx_testkit import line

ACCESS = dict(patient_id=7, authorized=True)
REF = dict(source_prescription_id=31, source_prescription_version=3, source_position=1)
EMPTY = dict(status="ok", current_id=35, issue_versions=[[35, 1]], candidates=[], references=[], excluded=[], unresolved=[])
A = line("合成薬A", drug_code="690000001", days=10, ended_on="2026-12-10", one_pack=True)
B = line("合成薬B", drug_code="690000002", days=14)
C = line("合成薬C", drug_code="690000003", days=2)


def paper(ident, day, *lines, **fields):
    return {**ACCESS, "prescription_id": ident, "version": 1, "voided_at": None, "lines": deepcopy(list(lines)),
            "issued_on": f"2026-12-{day:02}", "prescription_kind": "regular", "original_read": True,
            "source_key": 8, "institution": "合成医院", "department": "合成科", **fields}


def decision(relation, **fields):
    return {**ACCESS, **REF, "prescription_id": 35, "prescription_version": 1, "confirmation": "confirmed",
            "scope": "linked", "relation": relation, **fields}


class ZeroDispenseTest(TestCase):
    def setUp(self):
        self.source = paper(31, 1, dict(A, position=9), dict(B, position=10, one_pack=True), version=3,
                            prep_groups=[dict(kind="one_pack", group_no=1, positions=[1, 2], timings=[])])
        self.previous = paper(32, 11, B)
        self.current = paper(35, 25, B)
        self.adjustment = dict(ACCESS, **REF, prescription_id=32, prescription_version=1, adjustment_id=4,
                               version=2, category="residual", outcome="not_dispensed", role="continue",
                               scope="linked", cancelled_at=None)
        self.missing_position = dict(self.adjustment, adjustment_id=5, source_position=None)
        self.answer = dict(ACCESS, inquiry_id=6, version=4, category="residual", status="reflected",
                           reflected_prescription_id=32, reflected_version=1)
        self.history = [self.current, self.source, self.previous]
        self.data = dict(prescriptions=self.history, adjustments=[self.adjustment], decisions=[], confirmations=[])

    def read(self, **changes):
        data = {**self.data, **changes}
        before = deepcopy(data)
        result = evaluate(7, 35, **data)
        for field, rows in data.items():
            if rows and len(rows) > 1:
                assert result == evaluate(7, 35, **{**data, field: rows[-1:] + rows[:-1]})
        assert before == data
        return result

    def pending_only(self, **changes):
        result = self.read(**changes)
        assert result["unresolved"] and not any(result[k] for k in ("candidates", "references", "excluded"))
        return result["unresolved"]

    def test_older_source_once_across_routes_with_and_without_temporary_papers(self):
        expected = self.read()
        evidence = dict(adjustment_id=4, version=2, prescription_id=32, prescription_version=1, outcome="not_dispensed")
        candidate = dict(REF, revision=expected["candidates"][0]["revision"], evidence=[evidence])
        assert expected == dict(EMPTY, candidates=[candidate])
        self.history.extend(paper(n, n - 15, C, prescription_kind="temporary") for n in (33, 34))
        routes = [dict(self.adjustment, via=path) for path in ("previous", "paper", "forecast")]
        assert self.read(adjustments=routes) == self.read() == expected
        assert self.current["lines"] == [B]
        assert self.read(adjustments=[dict(self.adjustment, outcome="removed")])["candidates"]

    def test_two_explicit_sources_do_not_share_a_confirmation_or_restore_a_group(self):
        self.source["lines"][1] = dict(A, position=10)
        self.data["adjustments"].append(dict(self.adjustment, source_position=2, adjustment_id=5))
        first, second = self.read()["candidates"]
        assert (first["source_position"], second["source_position"]) == (1, 2)
        self.data["confirmations"] = [dict(ACCESS, **first)]
        assert self.read()["candidates"] == [second]
        self.current["lines"].append(A)
        links = [decision("resume", position=2, source_position=index) for index in (1, 2)]
        result = self.read(decisions=links)
        assert not result["references"] and not result["candidates"]

    def test_same_day_late_arrival_void_and_date_correction(self):
        first, = self.read()["candidates"]
        checked = [dict(ACCESS, **first)]
        assert self.read(confirmations=checked)["excluded"] == [dict(REF, reason="confirmed")]
        extra = paper(36, 25, A)
        for fields in (dict(original_read=False), dict(source_key=9), dict(department="別科")):
            self.pending_only(prescriptions=self.history + [dict(extra, **fields)])
        self.history.append(extra)
        listed = dict(EMPTY, excluded=[dict(REF, reason="listed")], issue_versions=[[35, 1], [36, 1]])
        assert self.read() == listed == self.read()
        for fields in (dict(voided_at=20), dict(issued_on="2026-12-26")):
            amended = dict(extra, version=2, **fields)
            result = self.read(prescriptions=self.history + [amended])
            assert result["issue_versions"] == [[35, 1]]
            assert result["candidates"][0]["revision"] != first["revision"]
            assert self.read(prescriptions=[amended] + self.history, confirmations=checked) == result

    def test_exclusions_are_specific_to_a_confirmed_line(self):
        for relation in ("stop", "transfer", "replace", "switch"):
            assert self.read(decisions=[decision(relation)])["excluded"] == [dict(REF, reason=relation)]
        for fields in (dict(scope="unknown"), dict(confirmation="pending"), dict(prescription_version=2)):
            self.pending_only(decisions=[decision("stop", **fields)])
        assert self.read(decisions=[decision("stop", source_position=2)])["candidates"]
        for role in ("temporary", "bridge"):
            assert self.read(adjustments=[dict(self.adjustment, role=role)])["excluded"] == [dict(REF, reason="ended")]
        self.source["prescription_kind"] = "temporary"
        assert self.read()["excluded"] == [dict(REF, reason="ended")]

    def test_absence_and_uncertainty_never_supply_a_reason(self):
        assert self.read(adjustments=[]) == EMPTY
        for changes in (dict(scope="unknown"), dict(category="other"), dict(role="unknown"), dict(outcome=None),
                        dict(source_position=0), dict(source_position=9), dict(source_prescription_version=2)):
            self.pending_only(adjustments=[dict(self.adjustment, **changes)])
        for rx in self.history:
            for changes in (dict(source_key=9), dict(source_key=None), dict(department="別科"), dict(original_read=False)):
                self.pending_only(prescriptions=[dict(r, **changes) if r is rx else r for r in self.history])
        self.previous["issued_on"] = self.current["issued_on"]
        assert self.read()["unresolved"] == [dict(REF, reason="period_unknown")]

    def test_excluded_product_code_never_establishes_identity(self):
        self.current["lines"].append(A)
        with patch("pharmacy_rx_exclusions.unavailable_codes", return_value=frozenset({A["drug_code"]})):
            for links in ([], [decision("resume", position=2)]):
                assert self.pending_only(decisions=links) == [dict(REF, reason="product_unknown")]

    def test_product_identity_and_explicit_packaging_reference_only(self):
        link = decision("none", role="continue", position=2)
        for changes in (dict(drug_code=None), dict(drug_code="690000099"), dict(code_system="yj"),
                        dict(drug_name="合成薬A 別規格")):
            self.current["lines"] = [B, dict(A, **changes)]
            for links in ([], [link]):
                self.pending_only(decisions=links)
        self.current["lines"] = [B, dict(A, days=5, dosage={"amount": "3"}, started_on=None, one_pack=None)]
        self.history.append(paper(33, 14, dict(A, dosage={"amount": "2"}), prescription_kind="temporary"))
        assert self.read()["excluded"] == [dict(REF, reason="listed")]
        assert not self.read(decisions=[dict(link, position=1)])["references"]
        reference = dict(REF, prescription_id=35, version=1, position=2, group_numbers=[1])
        assert self.read(decisions=[link]) == dict(EMPTY, references=[reference])
        self.current["lines"].append(dict(A))
        assert not self.read(decisions=[link])["references"]

    def test_confirmations_follow_evidence_and_each_edition(self):
        self.adjustment.update(inquiry_id=6, inquiry_version=4)
        self.data["inquiries"] = [self.answer]
        candidate, = self.read()["candidates"]
        self.data["confirmations"] = [dict(ACCESS, **REF, revision=candidate["revision"])]
        assert self.read()["excluded"] == [dict(REF, reason="confirmed")]
        assert self.read(prescriptions=self.history + [paper(36, 25, C)])["candidates"]
        assert self.read(prescriptions=self.history + [dict(self.current, version=2)])["candidates"]
        for fields in (dict(status="sent"), dict(content_changed=True)):
            assert self.pending_only(inquiries=[dict(self.answer, **fields)]) == [dict(REF, reason="answer_changed")]
        for fields in (dict(authorized=False), dict(target_wrong_patient=True), dict(patient_id=8)):
            assert self.read(inquiries=[dict(self.answer, **fields)]) == self.read(adjustments=[])
        self.answer["version"] += 1
        assert self.read()["unresolved"] == [dict(REF, reason="answer_changed")]
        self.adjustment["inquiry_version"] = 5
        assert self.read()["candidates"]
        withdrawn = [dict(self.answer, status="withdrawn")]
        assert self.read(inquiries=withdrawn) == dict(EMPTY, excluded=[dict(REF, reason="withdrawn")])
        linked = dict(self.missing_position, version=3, inquiry_id=6, inquiry_version=5)
        result = self.read(adjustments=[self.missing_position, linked], inquiries=withdrawn)
        assert result == dict(EMPTY, excluded=[dict(reason="withdrawn")])
        self.current["version"] += 1
        assert self.read()["candidates"][0]["revision"] != candidate["revision"]
        for row, ref in ((self.adjustment, REF), (self.missing_position, {})):
            result = self.read(adjustments=[row, dict(row, version=3, cancelled_at=12)])
            assert result == dict(EMPTY, issue_versions=[[35, 2]], excluded=[dict(ref, reason="cancelled")])
        self.previous["version"] += 1
        assert self.read()["unresolved"] == [dict(REF, reason="previous_changed")]

    def test_missing_referenced_input_is_unresolved_not_zero_evidence(self):
        without_source = [rx for rx in self.history if rx is not self.source]
        without_previous = [rx for rx in self.history if rx is not self.previous]
        assert self.pending_only(prescriptions=without_source) == [dict(REF, reason="source_changed")]
        assert self.pending_only(prescriptions=without_previous) == [dict(REF, reason="previous_changed")]

        linked = dict(self.adjustment, inquiry_id=6, inquiry_version=4)
        assert self.pending_only(adjustments=[linked]) == [dict(REF, reason="answer_changed")]
        hidden = dict(self.answer, authorized=False)
        assert self.read(adjustments=[linked], inquiries=[hidden]) == self.read(adjustments=[])

    def test_invalidated_or_superseded_source_is_not_reused(self):
        for voided in (10, None):
            history = self.history + [dict(self.source, version=4, voided_at=voided)]
            assert self.pending_only(prescriptions=history) == [dict(REF, reason="source_changed")]

    def test_newer_adjustment_does_not_inherit_an_earlier_confirmation(self):
        first, = self.read()["candidates"]
        self.data["confirmations"] = [dict(ACCESS, **first)]
        recent = paper(34, 21, B)
        later = dict(self.adjustment, adjustment_id=5, prescription_id=34, inquiry_id=6, inquiry_version=4)
        answer = dict(self.answer, reflected_prescription_id=34)
        self.data.update(prescriptions=self.history + [recent], adjustments=[later, self.adjustment], inquiries=[answer])
        candidate, = self.read()["candidates"]
        assert [r["prescription_id"] for r in candidate["evidence"]] == [32, 34]
        assert self.pending_only(inquiries=[dict(answer, version=5)]) == [dict(REF, reason="answer_changed")]
        for fields, reason in ((dict(version=2), "previous_changed"), (dict(original_read=False), "unreadable")):
            assert self.pending_only(prescriptions=self.history + [dict(recent, **fields)]) == [dict(REF, reason=reason)]
        later.update(cancelled_at=23, version=3)
        assert self.read()["excluded"] == [dict(REF, reason="confirmed")]

    def test_closed_adjustment_does_not_hide_a_later_candidate_or_reference(self):
        later = dict(self.adjustment, adjustment_id=5, prescription_id=34)
        self.history.append(paper(34, 21, B))
        self.data.update(adjustments=[later], inquiries=[self.answer, dict(self.answer, version=5, status="withdrawn")])
        for links in ([], [decision("resume", position=2)]):
            self.current["lines"] = [B, A] if links else [B]
            expected = self.read(decisions=links)
            assert expected["references" if links else "candidates"]
            for fields in ({}, dict(version=2, note="合成訂正"), dict(original_read=False)):
                history = [dict(rx, **fields) if rx is self.previous else rx for rx in self.history]
                for old in (dict(self.adjustment, role="bridge"), dict(self.adjustment, inquiry_id=6, inquiry_version=4)):
                    assert self.read(prescriptions=history, adjustments=[old, later], decisions=links) == expected

    def test_wrong_patient_void_hides_all_dependent_evidence(self):
        assert self.pending_only(adjustments=[self.missing_position]) == [dict(reason="origin_unknown")]
        for rx in (self.source, self.previous):
            void = dict(rx, version=rx["version"] + 1, voided_at=10, void_kind="wrong_patient")
            for record in (self.adjustment, self.missing_position):
                assert self.read(prescriptions=self.history + [void], adjustments=[record]) == self.read(adjustments=[])

    def test_patient_and_access_checks_precede_matching(self):
        base = self.read()
        for denied in (dict(patient_id=8), dict(authorized=False), dict(authorized=None)):
            for collection, index in (("prescriptions", 1), ("prescriptions", 2), ("adjustments", 0)):
                fields = deepcopy(self.data)
                fields[collection][index].update(denied)
                assert evaluate(7, 35, **fields) == self.read(adjustments=[])
            assert self.read(prescriptions=self.history + [paper(37, 25, A, **denied)],
                             decisions=[decision("stop", **denied)],
                             confirmations=[{**REF, **ACCESS, **denied, "revision": base["candidates"][0]["revision"]}]) == base
        self.current.update(authorized=False)
        assert self.read()["status"] == "failed"

    def test_unavailable_is_distinct_from_no_evidence(self):
        failed = dict(status="failed", candidates=[], references=[], excluded=[], unresolved=[])
        for field in (*self.data, "inquiries"):
            assert self.read(**{field: None}) == failed
        old = dict(self.adjustment, version=1)
        assert self.read(adjustments=[self.adjustment, dict(self.adjustment, cancelled_at=12)]) == failed
        assert self.read(adjustments=[old, dict(old, cancelled_at=12), self.adjustment]) == failed
        assert self.read(prescriptions=self.history + [dict(self.current, original_read=1)]) == failed
        with patch("pharmacy_rx_exclusions.unavailable_codes", side_effect=ValueError):
            assert self.read(adjustments=[self.missing_position, self.adjustment]) == failed
