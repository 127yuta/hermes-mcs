"""The resident lane waits long for the run lock on its semantic slot only
when its extraction has nothing more to commit (synthetic stubs, no services)."""
import pytest

import cloud_inference
import extract_llm
import extract_llm_context
import extract_llm_prepare
import extract_llm_provider
import extract_llm_qc
import extract_llm_resident
import extract_llm_runner
import extract_llm_selection
import extract_llm_store
import writer_lock
from common_testkit import ledger_fixture
from extract_testkit import _message

db = ledger_fixture(name="db")


def _resident(monkeypatch, passes, waits, limits, drains=None, progressed=False, windows=None):
    """Run main() over the given extraction results; record each semantic slot's lock wait
    (and, given ``drains``, whether the slot was an idle drain; given ``windows``,
    whether each extraction turn was normal, oldest-first or narrowed to recent arrivals)."""
    for module in (extract_llm, extract_llm_context, extract_llm_prepare, extract_llm_provider,
                   extract_llm_qc, extract_llm_resident, extract_llm_runner,
                   extract_llm_selection, extract_llm_store):
        monkeypatch.setattr(module, "load_config", lambda: {})
    monkeypatch.setattr(cloud_inference, "load_config", lambda: {})
    monkeypatch.setattr(extract_llm.sys, "argv",
                        ["extract_llm", "--all", "--semantic", "--stop-after", "3600"])
    monkeypatch.setattr(extract_llm_resident, "Ledger",
                        lambda *a: type("DB", (), {"close": lambda self: None})())
    monkeypatch.setattr(extract_llm_resident, "_next_due_in", lambda *a, **k: None)
    monkeypatch.setattr(extract_llm_resident, "_next_retry", lambda *a, **k: None)
    monkeypatch.setattr(extract_llm.time, "sleep", lambda *a: None)

    def run_pending(*a, **k):
        if not passes:
            raise KeyboardInterrupt("synthetic stop")
        limits.append(k["limit"])
        if windows is not None:
            windows.append("oldest" if k.get("oldest_first")
                           else "windowed" if k.get("approved_fill") else "normal")
        return passes.pop(0)

    def background(ledger, stop, wait_s, *, idle_drain=False, prioritize_patients=True):
        waits.append(wait_s)
        if drains is not None:
            drains.append(idle_drain)
        if progressed:
            # a finished semantic job opens the semantic-first (recent-only) window
            return {"errors": [], "progressed": True,
                    "job_metrics": [{"kind": "semantic", "status": "done"}]}
        return {"errors": []}

    monkeypatch.setattr(extract_llm_resident, "_recent_arrivals", lambda ledger: set())
    monkeypatch.setattr(extract_llm_resident, "run_pending", run_pending)
    monkeypatch.setattr(extract_llm_resident, "_background_semantic", background)


def _real_reports(db, monkeypatch, *, limit, admitted, passes):
    """Reports of the real run_pending over three synthetic posts with a stubbed model."""
    db.save_messages([_message(mid=mid, body=f"合成の投稿{mid}です") for mid in (1, 2, 3)])
    monkeypatch.setattr(extract_llm, "llm_extract", lambda *args, **kw: {"summary": "合成"})
    monkeypatch.setattr(extract_llm_runner, "llm_extract", extract_llm.llm_extract)
    return [extract_llm.run_pending(db, limit=limit, admitted_ids=admitted) for _ in range(passes)]


@pytest.mark.parametrize("admitted", [{1, 2, 3}, None])
def test_semantic_slot_waits_short_while_the_one_row_lane_commits(db, monkeypatch, admitted):
    # The --all --semantic lane extracts one row per pass and passes its admission set.
    reports = _real_reports(db, monkeypatch, limit=1, admitted=admitted, passes=4)
    assert [r["done"] for r in reports] == [1, 1, 1, 0]
    limits, waits = [], []
    _resident(monkeypatch, [dict(r) for r in reports], waits, limits)
    with pytest.raises(KeyboardInterrupt):
        extract_llm.main()
    short, long = extract_llm_resident._RESIDENT_WRITE_WAIT_S, extract_llm_resident._SEMANTIC_LOCK_WAIT_S
    assert limits == [1, 1, 1, 1]
    # A pass that committed its full selection may have more behind it; an empty one has none.
    assert waits == [short, short, short, long]
    assert short < long


def test_a_pass_that_drained_its_selection_or_committed_nothing_waits_long(db, monkeypatch):
    drained, = _real_reports(db, monkeypatch, limit=5, admitted={1, 2, 3}, passes=1)
    assert drained["done"] == 3 and drained["left"] is None
    assert not extract_llm_resident._extraction_left(drained, 5)
    assert not extract_llm_resident._extraction_left({**drained, "done": 0}, 3)
    # A counted backlog decides by its count.
    assert extract_llm_resident._extraction_left({"done": 2, "left": 3, "selected": 2}, 8)
    assert not extract_llm_resident._extraction_left({"done": 2, "left": 0, "selected": 2}, 8)
    # An early return reports no selection at all.
    assert not extract_llm_resident._extraction_left({"done": 1, "left": None, "selected": None}, 1)


def test_background_semantic_passes_the_callers_wait(monkeypatch):
    waited = []
    monkeypatch.setattr(extract_llm_resident, "load_config", lambda: {})
    monkeypatch.setattr(writer_lock, "code_stamp", lambda: 7)
    monkeypatch.setattr(writer_lock, "wait_run_lock",
                        lambda *a, **k: waited.append(k["wait_s"]) or None)
    out = extract_llm_resident._background_semantic(
        object(), None, extract_llm_resident._RESIDENT_WRITE_WAIT_S)
    assert out == {"skipped": "lock_busy"}
    assert waited == [extract_llm_resident._RESIDENT_WRITE_WAIT_S]


def test_only_an_extraction_turn_that_found_nothing_drains_several_semantic_jobs(db, monkeypatch):
    # Three committing passes keep one semantic job per turn; the empty fourth drains.
    reports = _real_reports(db, monkeypatch, limit=1, admitted={1, 2, 3}, passes=4)
    limits, waits, drains = [], [], []
    _resident(monkeypatch, [dict(r) for r in reports], waits, limits, drains)
    with pytest.raises(KeyboardInterrupt):
        extract_llm.main()
    assert drains == [False, False, False, True]
    assert not extract_llm_resident._extraction_idle({"done": 0, "failed": 1, "selected": 1})
    assert extract_llm_resident._extraction_idle({"done": 0, "failed": 0, "selected": 0, "left": 0})


@pytest.mark.parametrize("idle_drain", [False, True])
def test_idle_drain_bounds_the_semantic_pass_by_jobs_and_start_window(monkeypatch, idle_drain):
    import os
    import semantic_drain
    fd = os.open(os.devnull, os.O_RDONLY)
    seen = []
    monkeypatch.setattr(extract_llm_resident, "load_config", lambda: {})
    monkeypatch.setattr(extract_llm_resident, "_jev_only_semantic", lambda cfg: False)
    monkeypatch.setattr(writer_lock, "code_stamp", lambda: 7)
    monkeypatch.setattr(writer_lock, "wait_run_lock", lambda *a, **k: fd)
    monkeypatch.setattr(semantic_drain, "run_due", lambda *a, **k: seen.append(k) or {"done": 0})
    started = extract_llm_resident.time.monotonic()
    extract_llm_resident._background_semantic(object(), None, 1.0, idle_drain=idle_drain)
    kwargs, = seen
    assert kwargs["lane"] == "backlog"
    if idle_drain:
        assert kwargs["max_jobs"] == extract_llm_resident._IDLE_SEMANTIC_MAX_JOBS
        assert started + extract_llm_resident._IDLE_SEMANTIC_BUDGET_S <= kwargs["start_by"]
        assert kwargs["start_by"] <= (extract_llm_resident.time.monotonic()
                                      + extract_llm_resident._IDLE_SEMANTIC_BUDGET_S)
    else:
        assert kwargs["max_jobs"] == 1 and kwargs["start_by"] is None


def test_a_recent_only_turn_that_selects_nothing_does_not_drain(monkeypatch):
    """The semantic-first window narrows extraction to recent arrivals: selecting
    nothing there leaves the wider extraction queue (left > 0) untouched, so it
    must not start a semantic drain that would keep extending the window."""
    passes = [{"done": 1, "failed": 0, "left": 5, "selected": 1},
              {"done": 0, "failed": 0, "left": 5, "selected": 0}]
    limits, waits, drains, windows = [], [], [], []
    _resident(monkeypatch, passes, waits, limits, drains, progressed=True, windows=windows)
    with pytest.raises(KeyboardInterrupt):
        extract_llm.main()
    assert windows == ["normal", "windowed"]   # the second turn is the recent-only one
    assert drains == [False, False]
    # an early return that reports no selection is not an idle turn either
    assert not extract_llm_resident._extraction_idle({"done": 0, "failed": 0, "left": 0})
    assert not extract_llm_resident._extraction_idle({"done": 0, "failed": 0, "selected": None})


def test_an_oldest_turn_inside_the_semantic_first_window_still_drains(monkeypatch):
    """Semantic progress keeps extending the semantic-first window, so the lane
    never returns to a normal turn; its unnarrowed oldest turn that selects
    nothing must still drain, while the windowed turns between do not."""
    empty = {"done": 0, "failed": 0, "left": 5, "selected": 0}
    passes = [{"done": 1, "failed": 0, "left": 5, "selected": 1}] + [dict(empty) for _ in range(8)]
    limits, waits, drains, windows = [], [], [], []
    _resident(monkeypatch, passes, waits, limits, drains, progressed=True, windows=windows)
    with pytest.raises(KeyboardInterrupt):
        extract_llm.main()
    assert windows[0] == "normal" and "normal" not in windows[1:]
    assert "oldest" in windows and "windowed" in windows
    assert drains == [False] + [kind == "oldest" for kind in windows[1:]]
