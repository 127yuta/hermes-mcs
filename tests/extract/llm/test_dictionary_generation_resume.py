"""Interrupted local extraction keeps generation-specific checkpoints and ownership fences."""
import json
from unittest.mock import patch

import pytest

import drug_map
import extract_llm
import extract_llm_context as context
import extract_llm_engine as engine
import extract_llm_prepare as prepare
import extract_llm_runner as runner
import extraction_context as frames
from extract_testkit import _hash, _message, _v2_artifact
from medications_testkit import DOCUMENT, _dictionary, store

__all__ = ["store"]
_BODY = "本日訪問しました。キラナを服用中です。" + "特記事項はありません。" * 320


def _activate(store, tmp_path, cfg, version):
    document = {**DOCUMENT, "dict_id": f"fictional-v{version}"}
    dictionary = _dictionary(tmp_path, document)
    cfg["drug_map"] = {"path": str(tmp_path / "fictional-drug-map.json"), "sha256": dictionary.sha256}
    with store.db:
        drug_map._save_progress(store.db, {"dictionary": [dictionary.dict_id, dictionary.sha256, False,
                                                           drug_map.RESOLVER_VERSION], "cursor": 0})
    assert drug_map.active_dictionary(store.db, cfg)[1] == "active"
    return drug_map.generation_signature(store.db)


def _saved(store, kind):
    return [dict(row) for row in store.db.execute(
        "SELECT * FROM artifacts WHERE kind=? AND message_id=1 ORDER BY artifact_id", (kind,))]


def _run(store, cfg, *, interrupt=False, before_commit=None):
    calls = []

    def local(prompt, **kwargs):
        assert kwargs.get("provider") is None
        calls.append(prompt)
        runner._CALL_NOTES.provider_response = "local"
        if len(calls) == 2:
            if interrupt:
                runner._CALL_NOTES.defer_reason = "deadline"
                return runner._DEFERRED
            if before_commit:
                before_commit()
        return {"symptoms": [], "summary": "合成の要約", "urgency": "routine"}

    with (patch.object(prepare, "load_config", return_value=cfg),
          patch.object(context, "load_config", return_value=cfg),
          patch.object(runner, "_resolved_llm", return_value=("", "synthetic-local")),
          patch.object(runner, "_probe_format", return_value="plain"),
          patch.object(runner, "_llm_up", return_value=True),
          patch.object(engine, "_llm_call", local)):
        report = extract_llm.run_pending(store, limit=1, workers=1, budget_s=90, allow_cloud=False)
    if interrupt:
        assert report["defer_reasons"] == {"deadline": 1} and len(calls) == 2
    return report, calls


def _interrupt(store, tmp_path, cfg):
    store.save_messages([_message(body=_BODY)])
    first = _activate(store, tmp_path, cfg, 1)
    _run(store, cfg, interrupt=True)
    [old] = _saved(store, frames.KIND)
    [chunk] = _saved(store, "extract_llm_chunk")
    assert json.loads(old["content"])["medication_hints"]["generation"] == first
    second = _activate(store, tmp_path, cfg, 2)
    assert first != second
    return old, chunk, second


@pytest.mark.parametrize("resume", [None, 1, 2, 3])
def test_reprepare_and_resume_only_the_active_generation(store, tmp_path, resume):
    cfg = {}
    old, chunk, second = _interrupt(store, tmp_path, cfg)
    expected = second
    checkpoints = [chunk]
    if resume:
        _run(store, cfg, interrupt=True)
        checkpoints = _saved(store, "extract_llm_chunk")
        assert len(checkpoints) == 2 and checkpoints[0] == chunk
        expected = _activate(store, tmp_path, cfg, resume)
    report, calls = _run(store, cfg)
    assert report["done"] == 1 and len(calls) == (1 if resume in (1, 2) else 2)
    [final] = _saved(store, extract_llm.KIND)
    current = json.loads(final["meta"])["context_snapshot"]
    saved = _saved(store, frames.KIND)
    assert saved[0] == old and len(saved) == (3 if resume == 3 else 2)
    selected = next(row for row in saved if row["artifact_id"] == current)
    assert json.loads(selected["content"])["medication_hints"]["generation"] == expected
    remaining = [row for i, row in enumerate(checkpoints, 1) if i != resume]
    assert _saved(store, "extract_llm_chunk") == remaining


def _reserve(store, kind="cloud_usage_reserve"):
    store.artifact_add(kind, "{}", project_id=1, message_id=1, meta={"route": "reextract", "unit_key": "1"})


@pytest.mark.parametrize("fault", ["inactive", "unreadable", "missing_proof", "repair", "reservation",
                                   "foreign_chunk", "same_generation", "prior_before_commit",
                                   "orphan_result", "feedback", "active_claim", "before_send", "before_commit"])
def test_unknown_or_owned_generation_stays_pending(store, tmp_path, fault):
    cfg = {}
    old, chunk, _ = _interrupt(store, tmp_path, cfg)
    if fault == "inactive":
        cfg.clear()
    elif fault == "unreadable":
        (tmp_path / "fictional-drug-map.json").unlink()
    elif fault in ("missing_proof", "repair"):
        meta = json.loads(chunk["meta"])
        if fault == "missing_proof":
            meta.pop("provider_leaf")
        else:
            meta["quality_status"] = "started"
        with store.db:
            store.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta), chunk["artifact_id"]))
    elif fault == "same_generation":
        _activate(store, tmp_path, cfg, 1)
        cfg["drug_map"]["sha256"] = "0" * 64
    elif fault == "foreign_chunk":
        store.artifact_add("extract_llm_chunk", "{}", project_id=1, message_id=1, model="unknown")
    elif fault == "reservation":
        _reserve(store)
    elif fault == "orphan_result":
        _reserve(store, "cloud_usage_result")
    elif fault == "feedback":
        store.artifact_add("extract_feedback_v1", "{}", project_id=1, message_id=1)
    elif fault == "active_claim":
        rows, _ = extract_llm._select_pending(store, 1, None, None, False)
        assert extract_llm._claim(store, dict(rows[0]), 600)
    before = _saved(store, "extract_llm_chunk")
    claimed = list(store.db.execute("SELECT * FROM fetch_jobs WHERE kind='extract_claim'"))
    infer = runner.llm_extract

    def guarded(*args, **kwargs):
        if fault == "before_send":
            _reserve(store)
        return infer(*args, **kwargs)

    prior = []

    def late_change():
        if fault == "before_commit":
            _reserve(store)
        elif fault == "prior_before_commit":
            _v2_artifact(store, 1, _hash(store))
            prior.extend(_saved(store, extract_llm.KIND))

    with patch.object(runner, "llm_extract", guarded):
        report, calls = _run(store, cfg, before_commit=late_change)
    assert not report.get("done") and _saved(store, extract_llm.KIND) == prior
    assert len(calls) == (2 if fault in ("before_commit", "prior_before_commit") else 0)
    assert _saved(store, frames.KIND)[0] == old
    assert _saved(store, "extract_llm_chunk")[:len(before)] == before
    if fault in ("before_send", "before_commit", "reservation"):
        assert len(_saved(store, "cloud_usage_reserve")) == 1
    if fault not in ("before_send", "before_commit", "prior_before_commit"):
        assert _saved(store, frames.KIND) == [old]
        assert list(store.db.execute("SELECT * FROM fetch_jobs WHERE kind='extract_claim'")) == claimed
