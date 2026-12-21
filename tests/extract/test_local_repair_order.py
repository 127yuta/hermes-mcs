"""Synthetic checkpoint layouts for local repair scheduling."""

import extract_llm_engine as engine


def test_rotate_nested_pending_leaf(monkeypatch):
    monkeypatch.setattr(engine, "plan_chunks", lambda text, size: [text[:size], text[size:]])
    saved = {0: {}, "1:0": {}, "1:1:0": {}, "1:1:1": {"_quality_status": "pending"}, 2: {}}
    plan = engine._repair_plan(["ab", "cdef", "gh"], saved, {1: 2, "1:1": 1}, "1:1:1")
    assert plan == [("1:1:1", "f", 5, 0), (2, "gh", 6, 0), (0, "ab", 0, 0),
                    ("1:0", "cd", 2, 0), ("1:1:0", "e", 4, 0)]


def test_rotate_only_pending_and_keep_first_call_reserve(monkeypatch):
    monkeypatch.setattr(engine, "plan_chunks", lambda text, size: list(text))
    saved = {0: {}, 1: {"_quality_status": "pending"}, "2:0": {}}
    chunks = ["a", "b", "cd"]
    splits = {2: 1}
    roots = [(0, "a", 0, 1), (1, "b", 1, 1), (2, "cd", 2, 0)]
    assert engine._repair_plan(chunks, saved, splits, 1) == roots
    saved["2:1"] = {}
    for first in (0, True, "1", "2:9", []):
        assert engine._repair_plan(chunks, saved, splits, first) == list(
            engine._piece_plan(chunks, saved, splits))
    assert [span[0] for span in engine._repair_plan(chunks, saved, splits, 1)] == [
        1, "2:0", "2:1", 0]
