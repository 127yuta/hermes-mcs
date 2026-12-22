"""What a comparison keeps on disk, and what the screen can tell from it (#1327, #1328). Synthetic only."""
import json
import os
import time

import pytest

import error_codes
import llm_candidates as lc
import llm_operation
import llm_runs
import llm_switch as sw
import llm_transition as moves
from fake_launchd import FakeMac
from local_results_testkit import Model, conclude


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


def test_a_link_cannot_relocate_the_run_or_its_answers(mac, run, tmp_path):
    folder = llm_runs.folder(run)
    other = tmp_path / "elsewhere"
    (folder / "results").rename(other)
    (folder / "results").symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError):
        llm_runs.write_result(run, 0, "short", {"attempts": []})
    assert refused(llm_runs.read_result, run, 0, "short") == "llm_run_invalid"
    assert not list(other.iterdir())
    runs = mac.root / "runs"
    runs.rename(tmp_path / "moved")
    runs.symlink_to(tmp_path / "moved", target_is_directory=True)
    assert refused(llm_runs.cancel, run) == "llm_run_invalid"
    llm_runs.tidy(None)
    assert (folder / "plan.json").exists() and not (folder / "cancel").exists()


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
        assert refused(llm_runs.read_result, run, position, name) == "llm_run_invalid"
    path = mac.root / "runs" / run / "results/0/short.json"
    path.unlink()
    os.symlink(mac.root / "profile.json", path)
    assert refused(llm_runs.read_result, run, 0, "short") == "llm_run_invalid"


@pytest.mark.parametrize("damage", [{"position": 1}, {"position": False}, {"condition": "long"}, {"version": True}])
def test_a_result_must_belong_to_the_requested_model_and_condition(run, damage):
    llm_runs.write_result(run, 0, "short", {"condition": "short", "attempts": []})
    path = llm_runs.folder(run) / "results/0/short.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), **damage)))
    assert refused(llm_runs.read_result, run, 0, "short") == "llm_run_invalid"


def test_duplicate_result_keys_are_refused(run):
    llm_runs.write_result(run, 0, "short", {"attempts": []})
    path = llm_runs.folder(run) / "results/0/short.json"
    path.write_text('{"position":1,' + path.read_text()[1:])
    assert refused(llm_runs.read_result, run, 0, "short") == "llm_run_invalid"


def test_every_reason_is_registered_and_has_a_text():
    assert set(llm_runs.MESSAGES) == error_codes.LLM_RUN_CODES
    assert error_codes.LLM_RUN_CODES.isdisjoint(llm_operation.MESSAGES)


def test_a_mac_that_cannot_be_read_is_none(mac):
    assert llm_runs.machine() == {"model": "Mac99,1", "chip": "Imaginary M9", "cores": 10, "memory_bytes": 16 * 1024 ** 3}
    mac.unreadable.add("sysctl")
    assert llm_runs.machine() is None
    mac.unreadable.clear()
    mac.hardware = ["Mac99,1", "", "x", "1"]
    assert llm_runs.machine() is None


# ---- reports ----

def report(kind="result", recorded=1, **changes):
    return conclude(Model("a"), Model("b"), kind=kind) | {"recorded": recorded, **changes}


def test_the_first_report_of_a_run_stands(mac, run):
    assert llm_runs.read_report(run) is None and llm_runs.status(run)["published"] is None
    kept = llm_runs.publish(run, report())
    assert llm_runs.publish(run, report("diagnosis", 2)) == kept == llm_runs.read_report(run)
    assert llm_runs.status(run)["published"] == "result"
    assert not (mac.root / "runs" / run / "diagnosis.json").exists()


@pytest.mark.parametrize("changes", [{"restored": False}, {"restored": None}, {"outcome": "stopped"}])
def test_a_result_needs_the_whole_run_and_the_way_back(run, changes):
    with pytest.raises(ValueError):
        llm_runs.publish(run, report(**changes))
    assert llm_runs.read_report(run) is None


def test_no_report_is_written_beside_a_recovery_record_or_over_the_size_limit(mac, run):
    (mac.root / "restore.json").write_text("{")
    assert refused(llm_runs.publish, run, report()) == "llm_recovery_required"
    (mac.root / "restore.json").unlink()
    assert refused(llm_runs.publish, run, report(models=["x" * llm_runs.LIMIT])) == "llm_run_publish_failed"
    mac.full = True
    assert refused(llm_runs.publish, run, report()) == "llm_run_publish_failed"
    assert llm_runs.read_report(run) is None


def test_a_state_of_the_earlier_version_can_be_read(mac, run):
    path = mac.root / "runs" / run / "state.json"
    state = json.loads(path.read_text())
    for name in ("measured", "history", "publish_code"):
        del state[name]
    path.write_text(json.dumps(state))
    assert (llm_runs.status(run)["history"], llm_runs.status(run)["publish_code"]) == (None, None)


def another(mac, *, kind=None, days=0, recorded=1, tenant=None):
    """One more run of this Mac, last written some days ago."""
    selection = [item.opaque for item in lc.inventory(baseline=False).candidates if item.key == "a"]
    run = llm_runs.create(lc.plan(selection), selection)
    folder = mac.root / "runs" / run
    if tenant:
        (folder / "plan.json").write_text(json.dumps(dict(llm_runs.read_plan(run), tenant_home=tenant)))
    if kind:
        llm_runs.publish(run, report(kind, recorded))
    for path in [*folder.glob("*.json"), folder]:
        os.utime(path, (time.time() - days * llm_runs.DAY,) * 2)
    return run


def left(mac):
    return {path.name for path in (mac.root / "runs").iterdir()}


def test_only_this_tenants_readable_reports_are_listed(mac, run):
    older, newer = another(mac, kind="result", recorded=5), another(mac, kind="diagnosis", recorded=9)
    another(mac, kind="result", recorded=7, tenant=str(mac.home / "other"))
    broken = another(mac, kind="result", recorded=8)
    (mac.root / "runs" / broken / "result.json").write_text("{")
    assert [row["run"] for row in llm_runs.reports()] == [newer, older]


def test_old_runs_are_removed_and_the_newest_result_is_not(mac, run):
    result = another(mac, kind="result", days=400, recorded=3)
    older = another(mac, kind="result", days=500, recorded=2)
    fresh = [another(mac), another(mac, kind="diagnosis", days=10), another(mac, days=5)]
    old = [another(mac, days=8), another(mac, kind="diagnosis", days=91)]
    foreign = another(mac, days=400, tenant=str(mac.home / "other"))
    running = another(mac, days=400)
    with llm_runs.held(running):
        os.utime(mac.root / "runs" / running, (1, 1))
        llm_runs.tidy(run)
    assert left(mac) == {run, result, *fresh, foreign, running} and not {older, *old} & left(mac)
    llm_runs.tidy(run)
    assert running not in left(mac)


def test_the_number_of_runs_is_limited(mac, run, monkeypatch):
    monkeypatch.setattr(llm_runs, "KEEP", 2)
    result = another(mac, kind="result", days=9)
    diagnoses = [another(mac, kind="diagnosis", days=days) for days in (1, 2, 3)]
    llm_runs.tidy(run)
    assert left(mac) == {run, result, *diagnoses[:2]}


@pytest.mark.parametrize("damage", [
    lambda row: row.update(recorded=None), lambda row: row.update(models=[]),
    lambda row: row["models"][0].pop("identity"), lambda row: row["models"][1].update(tasks={}),
    lambda row: row.update(decisions=None), lambda row: row["decisions"]["extraction"].update(positions=[7]),
    lambda row: row["decisions"]["extraction"].update(positions=[1, 1]),
    lambda row: row["decisions"]["extraction"].update(pending=[1]),
    lambda row: row["decisions"]["extraction"].update(reason="faster_with_quality"),
    lambda row: row["models"][0].update(critical=1), lambda row: row["models"][1].update(critical=1),
    lambda row: row["models"][1].update(status="failed"),
    lambda row: row["models"][1]["tasks"]["extraction"].update(state="ineligible"),
    lambda row: row["models"][1]["tasks"]["extraction"].update(reasons=["review_pending"]),
    lambda row: row["models"][1]["tasks"]["extraction"].update(invalid=1),
    lambda row: row.update(restored=False), lambda row: row.update(scoring={"key": None}),
])
def test_cleanup_leaves_unknown_folders_unreadable_plans_and_damaged_reports_alone(mac, run, monkeypatch, damage):
    unknown = mac.root / "runs" / "other"
    unknown.mkdir()
    (unknown / "keep").write_text("synthetic")
    foreign = another(mac, tenant=str(mac.home / "other"))
    (llm_runs.folder(foreign) / "plan.json").write_text("{")
    saved = another(mac, kind="result", recorded=2)
    damaged = another(mac, kind="result", recorded=3)
    folder = llm_runs.folder(damaged)
    path = folder / "result.json"
    data = json.loads(path.read_text())
    damage(data)
    path.write_text(json.dumps(data))
    assert refused(llm_runs.read_report, damaged) == "llm_run_invalid"
    assert refused(llm_runs.drop_answers, damaged) == "llm_run_invalid"
    assert [row["run"] for row in llm_runs.reports()] == [saved]
    llm_runs.tidy(run)
    assert (folder / "results").is_dir()
    monkeypatch.setattr(llm_runs, "KEEP", 0)
    llm_runs.tidy(run)
    assert left(mac) == {"other", foreign, damaged, saved, run}
    assert (unknown / "keep").read_text() == "synthetic" and (folder / "results").is_dir()


def test_nothing_is_removed_while_a_recovery_record_is_left_or_through_a_link(mac, run, tmp_path):
    old = another(mac, days=400)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("x")
    os.symlink(outside, mac.root / "runs" / "link")
    os.utime(outside, (1, 1))
    (mac.root / "restore.json").write_text("not a record")
    llm_runs.tidy(run)
    assert old in left(mac)
    (mac.root / "restore.json").unlink()
    llm_runs.tidy(run)
    assert old not in left(mac) and (outside / "file").exists()


def test_answers_left_by_an_interrupted_clean_up_go_with_the_next_one(mac, run):
    done, waiting = another(mac, kind="result"), another(mac)
    llm_runs.tidy(run)
    assert not (mac.root / "runs" / done / "results").exists() and (mac.root / "runs" / waiting / "results").exists()


def test_a_run_without_a_report_keeps_its_answers(mac, run):
    llm_runs.write_result(run, 0, "short", {"attempts": []})
    llm_runs.drop_answers(run)
    assert llm_runs.read_result(run, 0, "short") is not None
