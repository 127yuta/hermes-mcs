"""Interrupted empty repairs must stay in their original meaning generation."""
import json

import pytest

import artifact_content
import semantic_drain
import semantic_summary_chunks as chunks
from test_optional_empty_summary import _SyntheticCrash, interrupted_empty_repair  # noqa: F401


@pytest.mark.parametrize("phase", ["crash", "partial"])
def test_regenerate_interrupted_repair(request, monkeypatch, phase):
    monkeypatch.setattr(chunks, "SUMMARY_MEANING_GENERATION", 1)
    state = request.getfixturevalue("interrupted_empty_repair")
    state.phase = phase
    state.retry()
    if phase == "crash":
        with pytest.raises(_SyntheticCrash):
            state.run()
    else:
        state.run()
    old = dict(state.db.artifacts(semantic_drain.KIND_CANDIDATE, message_id=1)[-1])
    meta = json.loads(old["meta"])
    assert meta["stage"] == "empty_repair" and chunks.META_KEY not in meta
    if phase == "partial":
        assert "claim_contradicts" in old["meta"]

    state.restart()
    monkeypatch.setattr(chunks, "SUMMARY_MEANING_GENERATION", 2)
    state.db.db.execute("UPDATE fetch_jobs SET state='pending' WHERE kind='semantic'")
    state.db.db.commit()
    state.phase = "recovered"
    for _ in range(3):
        state.retry()
        state.run()
        if state.db.job_state("semantic", 1, 1) != "pending":
            break
    assert state.summaries == [False, True, False]
    assert state.audits[-1] == "recovered"
    summary = state.db.artifacts("semantic_summary", message_id=1)[-1]
    assert json.loads(summary["meta"])[chunks.META_KEY] == 2
    assert "synthetic-interrupted-repair" not in artifact_content.text(summary["content"])
    assert old in [dict(row) for row in state.db.artifacts(semantic_drain.KIND_CANDIDATE, message_id=1)]
    assert len(state.db.artifacts("semantic_repair", message_id=1)) == 1
