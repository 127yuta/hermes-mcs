"""Absolute written dates and entity tokens preserve the original source contract."""
import pytest

import clinical_dates
import semantic_extraction
import semantic_facts
import semantic_projection


@pytest.mark.parametrize("text,expected", [
    ("2026-11-17", "2026-11-17"),
    ("2026/1/5 訪問", "2026-01-05"),
    ("2026年10月1日採血", "2026-10-01"),
    ("次回1/20受診予定", None),
    ("  2026-3-4", "2026-03-04"),
    ("2026年13月1日", None),
    ("R8.11.17", None),
    ("1999-12-31", None), ("2000/1/1予定", "2000-01-01"),
    ("2100年12月31日", "2100-12-31"), ("2101-01-01", None),
    ("2024-02-29", "2024-02-29"), ("2026-02-29", None),
    ("2026-02-31", None), ("次回1月", None), ("明日", None),
    ("2026-01-123", None), ("2026年1月１２３日", None), ("2026/1/029", None),
    (" 2026年1月12日9時", "2026-01-12"), ("2026-01-12T09:00", "2026-01-12"),
    ("予定 2026-10-01", None), (None, None), (True, None),
])
def test_original_absolute_date_contract_is_conservative(text, expected):
    assert clinical_dates.absolute_date(text) == expected


def test_malformed_day_keeps_both_fact_versions_and_request_deadline_verbatim():
    text = "2026-01-123"
    note = text + "までに確認"
    item = {"statement": note, "time_text": text, "evidence_quote": note}
    rows, dropped = semantic_extraction._normalise_facts([item], {"message_id": 1}, note, 0)
    doc = {"facts": [{"kind": "request_pending", "fact_id": "f1", "statement": note, "event_time": text,
                      "validation_status": "verified", "evidence_ids": ["e1"]}],
           "evidence": [{"evidence_id": "e1", "message_id": 1, "start": 0, "end": len(note), "quote": note}]}
    assert dropped == 0 and len(rows) == 1
    for fact in (rows[0], semantic_projection.project_v2_facts(doc)[0]):
        assert fact["occurred_at"] is None and fact["time_text"] == text
    request, = semantic_projection.project_v2_doc_legacy(doc)["requests"]
    assert request["due"] is None and request["due_text"] == text


@pytest.mark.parametrize("statement,expected", [
    (None, set()), ("", set()), ("アムロジピン 5mg", {"アムロジピン", "5mg"}),
    ("DrugＡ 投与", {"drug", "投与"}), ("同一対象を中止", {"同一対象", "中止"}),
])
def test_entity_token_identity_is_not_the_generic_word_filter(statement, expected):
    assert semantic_facts.entity_tokens(statement) == expected


def test_projection_longest_entity_and_tie_break_are_unchanged():
    assert semantic_projection._v2_drug_ref("DrugB DrugA") == "druga"
    assert semantic_projection._v2_drug_ref("AB LONGER") == "longer"
