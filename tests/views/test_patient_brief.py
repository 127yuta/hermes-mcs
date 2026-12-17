"""Synthetic visit-sheet reads: scoped, read-only, one snapshot."""
import hashlib
import json
from pathlib import Path

import pytest

import mcs_view
import patient_brief
from test_local_chat import snapshot as snapshot  # noqa: F401 - shared synthetic snapshot fixture


def _brief(snapshot, **kwargs):
    view = mcs_view.View(snapshot)
    try:
        return patient_brief.visit_brief(view, 1, cfg={}, **kwargs)
    finally:
        view.close()


def test_brief_has_every_visit_section_scoped_to_the_patient(snapshot):
    before = hashlib.sha256(Path(snapshot).read_bytes()).digest()
    brief = _brief(snapshot)
    assert [s["key"] for s in brief["sections"]] == list(patient_brief.VISIT_SECTIONS)
    assert all(s["title"] for s in brief["sections"])
    assert all(set(item) <= set(patient_brief.ITEM_KEYS) for s in brief["sections"] for item in s["items"])
    assert brief["signals"]["key"] == "signals" and brief["read_only"] is True
    text = json.dumps(brief, ensure_ascii=False)
    assert "非対象" not in text and "合成疾患123" not in text  # another patient's facts never leak
    assert hashlib.sha256(Path(snapshot).read_bytes()).digest() == before


def test_since_the_previous_visit_is_used_for_changes(snapshot):
    brief = _brief(snapshot, since=0, sections=("changes",))
    assert brief["since"] == 0 and [s["key"] for s in brief["sections"]] == ["changes"]


@pytest.mark.parametrize("kwargs", [{"since": -1}, {"since": True}, {"sections": ("measurements",)},
                                    {"sections": ("unknown",)}, {"role": "nope"}])
def test_arguments_are_strict(snapshot, kwargs):
    with pytest.raises(ValueError):
        _brief(snapshot, **kwargs)


def test_unknown_patient_is_refused(snapshot):
    view = mcs_view.View(snapshot)
    try:
        with pytest.raises(ValueError, match="unknown_project"):
            patient_brief.visit_brief(view, 99, cfg={})
    finally:
        view.close()


def test_signals_without_a_completed_run_do_not_claim_none(snapshot):
    signals = _brief(snapshot)["signals"]
    assert signals["items"] == []
    assert signals["empty"] == "確認できた範囲では該当なし。"
    assert signals["notes"] == ["判定完了は未確認です。"]


def test_unreadable_signals_keep_the_limit_visible_even_after_a_run(monkeypatch):
    import mcs_signals

    found = {"items": [], "pipeline_last_run_at": 1.0, "errors": ["signal_state_corrupt"], "truncated": False}
    monkeypatch.setattr(mcs_signals, "current_open", lambda *args, **kwargs: found)
    partial = patient_brief.open_signals(None, 1)
    assert partial["empty"] == "確認できた範囲では該当なし。"
    assert partial["notes"] == ["一部のシグナルの状態を読み取れません。"]
    found["errors"] = []
    observed = patient_brief.open_signals(None, 1)
    assert observed["empty"] == "未解消シグナルなし。"
    assert not observed["notes"]


def test_the_brief_reads_the_patients_evidence_once_for_every_section(snapshot, monkeypatch):
    import patient_context_view
    calls = []
    real = patient_context_view.evidence
    monkeypatch.setattr(patient_context_view, "evidence",
                        lambda db, pid, *, cfg=None: calls.append(pid) or real(db, pid, cfg=cfg))
    brief = _brief(snapshot)
    assert calls == [1]
    # The same sections as each card reading its own evidence.
    view = mcs_view.View(snapshot)
    try:
        now = view.meta["generated_at"]
        alone = [patient_brief.section(view.db, 1, key, cfg={}, now=now) for key in patient_brief.VISIT_SECTIONS]
    finally:
        view.close()
    assert brief["sections"] == alone and len(calls) == 1 + len(patient_brief.VISIT_SECTIONS)
    # A refused argument reads nothing.
    with pytest.raises(ValueError):
        _brief(snapshot, sections=("changes", "unknown"))
    assert len(calls) == 1 + len(patient_brief.VISIT_SECTIONS)
