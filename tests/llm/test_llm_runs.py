"""What a comparison keeps on disk, and what the screen can tell from it (#1327). Synthetic only."""
import json
import os

import pytest

import error_codes
import llm_candidates as lc
import llm_operation
import llm_runs
import llm_switch as sw
import llm_transition as moves
from fake_launchd import FakeMac


@pytest.fixture
def mac(tmp_path, monkeypatch):
    mac = FakeMac(tmp_path / "mac", monkeypatch)
    mac.run_original("q")
    return mac


@pytest.fixture
def run(mac):
    selection = [item.opaque for item in lc.inventory(baseline=False).candidates if item.key in ("a", "b")]
    return llm_runs.create(lc.plan(selection), selection)


def refused(call, *args):
    with pytest.raises(sw.Refused) as caught:
        call(*args)
    return caught.value.code


def test_a_plan_is_private_and_can_be_confirmed_again(mac, run):
    kept = llm_runs.read_plan(run)
    assert lc.confirm(kept["plan_id"], kept["selection"]).plan_id == kept["plan_id"]
    folder = mac.root / "runs" / run
    assert folder.stat().st_mode & 0o777 == (folder / "results").stat().st_mode & 0o777 == 0o700
    assert {path.stat().st_mode & 0o777 for path in folder.glob("*.json")} == {0o600}
    # The place of the tenant is the only path. Models, commands and files are not named.
    text = json.dumps(dict(kept, tenant_home=None)) + (folder / "state.json").read_text()
    assert str(mac.models) not in text and "strata serve" not in text
    state = llm_runs.status(run)
    assert (state["phase"], state["candidates"], state["alive"], state["interrupted"]) == ("planned", 3, False, False)
    assert mac.events == []


@pytest.mark.parametrize("name", ["", "../x", "a/b", "A", None, "x" * 41, "missing"])
def test_only_a_known_run_is_read_or_stopped(mac, name):
    for call in (llm_runs.read_plan, llm_runs.read_state, llm_runs.cancel, llm_runs.status):
        assert refused(call, name) == "llm_run_invalid"
    assert not (mac.root / "runs" / "missing").exists()


@pytest.mark.parametrize("body", ["", "[]", "{}", '{"version": 2}', '{"version": 1, "version": 1}', "{" * 5000])
def test_a_damaged_plan_or_state_is_refused(mac, run, body):
    for name, read in (("plan.json", llm_runs.read_plan), ("state.json", llm_runs.read_state)):
        (mac.root / "runs" / run / name).write_text(body)
        assert refused(read, run) == "llm_run_invalid"


def test_the_lock_tells_whether_it_runs(run):
    with llm_runs.held(run):
        assert llm_runs.alive(run) and llm_runs.status(run)["alive"]
        assert refused(llm_runs.held(run).__enter__) == "llm_operation_busy"
    assert not llm_runs.alive(run)


def test_a_stop_can_be_asked_for_twice_and_from_elsewhere(run):
    assert not llm_runs.cancelled(run)
    llm_runs.cancel(run)
    llm_runs.cancel(run)
    assert llm_runs.cancelled(run) and llm_runs.status(run)["cancel_requested"]


def test_what_an_interrupted_run_left_is_told_from_its_files(mac, run):
    kept = llm_runs.read_plan(run)
    order = lc.confirm(kept["plan_id"], kept["selection"]).order
    record = moves.reserve(run, order[0], order[1:])
    llm_runs.write_state(run, dict(llm_runs.read_state(run), phase="measuring"))
    with llm_runs.held(run):
        state = llm_runs.status(run)
        assert (state["interrupted"], state["recovery_required"], state["transition"]) == (False, False, "measuring")
    state = llm_runs.status(run)
    assert state["interrupted"] and state["recovery_required"]
    moves.restore(record)
    state = llm_runs.status(run)
    assert state["interrupted"] and not state["recovery_required"] and state["transition"] is None
    assert llm_runs.read_plan(run) == kept          # only the job definitions went with the record


def test_another_runs_recovery_record_is_not_this_ones(mac, run):
    (mac.root / "restore.json").write_text(json.dumps({"run": "other", "phase": "starting"}))
    assert llm_runs.status(run)["transition"] is None


def test_results_are_kept_by_position(mac, run):
    llm_runs.write_result(run, 0, "short", {"attempts": [1]})
    llm_runs.write_result(run, 1, "short", {"attempts": [2]})
    assert [llm_runs.read_result(run, position, "short")["attempts"] for position in (0, 1)] == [[1], [2]]
    assert llm_runs.read_result(run, 1, "long") is None
    for position, name in ((-1, "short"), (True, "short"), (99, "short"), (0, "../x"), (0, "")):
        with pytest.raises(ValueError):
            llm_runs.write_result(run, position, name, {})
    path = mac.root / "runs" / run / "results/0/short.json"
    path.unlink()
    os.symlink(mac.root / "profile.json", path)
    assert refused(llm_runs.read_result, run, 0, "short") == "llm_run_invalid"


def test_every_reason_is_registered_and_has_a_text():
    assert set(llm_runs.MESSAGES) == error_codes.LLM_RUN_CODES
    assert error_codes.LLM_RUN_CODES.isdisjoint(llm_operation.MESSAGES)
