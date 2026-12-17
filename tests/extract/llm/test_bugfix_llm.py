"""Regression tests for LLM-lane fixes that must not move the semantic candidate identity."""

import extract_llm_resident
import semantic_candidate


def test_the_quiet_semantic_hold_limit_stays_out_of_the_candidate_meaning_witness(monkeypatch):
    """The C-8 hold limit is a drain order, not meaning: changing it must not move the
    constants witness, or a shadow/canonical fact_source would see every candidate as stale."""
    before = semantic_candidate._constants_witness()['extract_llm_resident']
    monkeypatch.setattr(extract_llm_resident, '_quiet_semantic_hold_max_s', 1.0)
    assert semantic_candidate._constants_witness()['extract_llm_resident'] == before
