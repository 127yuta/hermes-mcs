"""The comparison from registration to evidence, with models named while the test runs (#1330).

Everything goes through the commands a person uses, on the fake Mac. What a real Mac does with memory, launchd
and processes is not shown here; docs/development/STRATA_ACCEPTANCE.md keeps those items apart."""
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
from types import SimpleNamespace

import pytest

import llm_candidates as lc
import llm_operation
import llm_runs
import llm_switch as sw
import llm_transition as moves
import local_results_testkit as kit
import local_run_testkit as runs
import update_apply
import update_journal
from fake_launchd import FakeMac, reason

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts/evaluation"


def _script(name):
    spec = importlib.util.spec_from_file_location("acceptance_" + name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench, proof = _script("compare_local_backends"), _script("local_backend_evidence")


@pytest.fixture
def mac(tmp_path, monkeypatch):
    mac = FakeMac(tmp_path / "mac", monkeypatch)
    monkeypatch.setenv("MCS_ROOT", str(mac.data.parent))
    return mac


@pytest.fixture
def engine(mac, monkeypatch):
    suite = runs.small_suite(runs.SHORT)
    monkeypatch.setattr(kit.absolute, "load_suite", lambda: suite)
    monkeypatch.setattr(proof, "time", sw.time)
    return runs.Engine(mac, monkeypatch)


@pytest.fixture
def call(engine, monkeypatch, capsys):
    """One command line in this process: its exit status and everything it showed."""
    def command(module, *arguments):
        capsys.readouterr()  # A direct call such as change_model() may also have printed.
        monkeypatch.setattr(sys, "argv", ["command", *arguments])
        code = 0
        try:
            module.main()
        except SystemExit as stop:
            code = stop.code
        shown = capsys.readouterr()
        return code, shown.out + shown.err
    return command


@pytest.fixture
def listed(call):
    return lambda: {row["key"]: row for row in json.loads(call(lc, "list")[1])["candidates"]}


def registration(key):
    return next(item for item in lc.inventory(baseline=False).candidates if item.key == key)


def correct():
    (case,) = kit.absolute.load_suite().cases.values()
    return json.dumps(kit.answer(case), ensure_ascii=False)


def test_a_model_named_at_run_time_passes_through_its_whole_life(mac, engine, call, listed, monkeypatch):
    suite = runs.judgeable(kit.absolute.load_suite())
    monkeypatch.setattr(kit.absolute, "load_suite", lambda: suite)
    mac.profile["monitor"] = True
    mac.save()
    mac.run_original("q")
    wrong, right = engine.answer, correct()
    key, model = "x" + secrets.token_hex(4), "Unseen-" + secrets.token_hex(4)
    good = {"Q", model}

    def answering(_count):
        engine.answer = right if engine.model in good else wrong
        engine.seconds = 1 if engine.model == model else 2
    engine.before = answering

    def compare(candidate):
        return call(bench, "series", "--select", candidate)

    # An earlier comparison, whose registration and result must survive everything below.
    assert compare(listed()["a"]["candidate"])[0] == 0
    (first,) = llm_runs.reports()
    scoring, here = call(bench, "series", "--scoring")[1].strip(), llm_runs.machine()

    def standing(name):
        return llm_runs.standing(registration(name), llm_runs.reports(), scoring, here)["state"]

    def decided(report):
        row = report["decisions"]["extraction"]
        return row["decision"], row["reason"], row["positions"]

    # Not registered, then registered but not yet checked: refused, and nothing stops.
    before = list(mac.events)
    assert key not in listed() and compare("c-" + "0" * 20) == (bench.REFUSED, "candidate_changed\n")
    mac.register(key, model, quantization="SQ-6")
    row = listed()[key]
    assert (row["status"], row["reasons"]) == ("recheck", ["fingerprint_needed"])
    code, shown = compare(row["candidate"])
    assert code == bench.REFUSED and "fingerprint_needed" in shown and mac.events == before

    # Checked, measured, judged, and back to the original model.
    assert call(lc, "fingerprint")[0] == 0
    row = listed()[key]
    assert row["status"] == "ready" and standing(key) == "unmeasured"
    code, shown = compare(row["candidate"])
    assert code == 0 and str(mac.home) not in shown
    assert mac.starts() == ["a", "Q", key, "Q"] and sw.verified_backend() == "Q" and mac.record() is None
    second = llm_runs.reports()[0]
    assert (second["kind"], second["restored"], second["models"][1]["model"]) == ("result", True, model)
    assert [row["critical"] for row in second["models"]] == [0, 0]
    assert decided(second) == ("recommend", "faster_with_quality", [1])
    assert standing(key) == "measured" and llm_runs.outdated(second, lc.inventory(), scoring, here) == []

    # Other weights under the same id: the result ends, and the new contents are measured and judged anew.
    (mac.models / f"{key}.strata").write_text("synthetic, retrained")
    assert listed()[key]["status"] == "recheck" and compare(row["candidate"])[0] == bench.REFUSED
    assert call(lc, "fingerprint")[0] == 0
    changed = listed()[key]["candidate"]
    assert changed != row["candidate"] and standing(key) == "changed"
    assert llm_runs.outdated(second, lc.inventory(), scoring, here) == ["model_changed"]
    good.remove(model)              # as fast as before, but wrong now
    assert compare(changed)[0] == 0 and standing(key) == "measured"
    third = llm_runs.reports()[0]
    assert third["models"][1]["identity"] != second["models"][1]["identity"] and third["models"][1]["critical"] > 0
    assert third["models"][0]["critical"] == 0 and decided(third) == ("none", "no_eligible_candidate", [])
    assert not any(1 in row["positions"] for row in third["decisions"].values())

    # Taken out of the list: the results keep their names, and the other registration is what it was.
    mac.rows = [row for row in mac.rows if row["id"] != key]
    mac.save()
    assert key not in listed() and [row["models"][1]["key"] for row in llm_runs.reports()] == [key, key, "a"]
    assert llm_runs.reports()[-1] == first and standing("a") == "measured" and listed()["a"]["status"] == "ready"
    assert [row[1] for row in json.loads((mac.data / "llm-monitor/comparisons.json").read_text())] == [
        first["run"], second["run"], third["run"]]
    mac.assert_one_at_a_time()
    assert engine.most == 1


def test_every_registered_form_is_measured_and_an_unknown_one_is_refused_alone(mac, engine, call, listed):
    """The smallest entry, two quantizations of one name, no draft file, and split weights with another file."""
    mac.run_original("q")
    word = secrets.token_hex(3)
    small, large, split, later, command = (name + word for name in ("s", "l", "p", "v", "c"))
    mac.register(small, "Same-" + word, quantization="SQ-4")
    mac.register(large, "Same-" + word, quantization="SQ-8")
    files = [mac.file(f"{word}-0000{number}-of-00002.strata") for number in (1, 2)] + [mac.file(f"{word}.ple")]
    mac.register(split, "Split-" + word, weights=files[:2], aux=[{"role": "ple", "path": files[2], "required": True}],
                 structured_output="native", metrics=["server_timings"])
    mac.file(f"{split}.json", json.dumps({"files": files, "served": "Split-" + word}))
    mac.register(later, "Later", launch="strata-serve-v9")
    mac.register(command, "Command", command="/bin/sh")
    call(lc, "fingerprint")
    rows = listed()
    assert {key: rows[key]["reasons"] for key in (small, large, split, later, command)} == {
        small: [], large: [], split: [], later: ["launch_unsupported"], command: ["definition_fields"]}
    chosen = [rows[key]["candidate"] for key in (small, large, split)]
    code, shown = call(bench, "series", "--select", *chosen, rows[later]["candidate"])
    assert code == bench.REFUSED and "launch_unsupported" in shown and mac.events == []
    assert call(bench, "series", "--select", *chosen)[0] == 0
    assert mac.starts() == [small, large, split, "Q"] and engine.most == 1
    (report,) = llm_runs.reports()
    assert {model["status"] for model in report["models"]} == {"measured"}
    assert len({model["identity"] for model in report["models"]}) == 4
    mac.assert_one_at_a_time()


# ---- updates, reservations, stops and going back ----

def test_an_update_and_a_comparison_wait_for_each_other_and_a_stop_frees_both(mac, engine, call, listed):
    run, waiting, met = runs.planned(mac, "Q", "b"), [listed()["c"]["candidate"]], []
    other = llm_runs.create(lc.plan(waiting), waiting)

    def during(count):
        if mac.loaded == "b" and not met:
            # Both ways back to an earlier version and a reservation that has come up take the same lock.
            met.extend([llm_operation.update_refusal(), reason(llm_operation.hold_for_update, 0),
                        call(bench, "series", other)[0]])
            llm_runs.cancel(run)
    engine.before = during
    assert call(bench, "series", run)[0] == 20
    assert met == ["llm_operation_busy", "llm_operation_busy", bench.REFUSED]
    assert mac.starts() == ["b", "Q"] and llm_runs.status(run)["outcome"] == "stopped"
    held, before = llm_operation.hold_for_update(), list(mac.events)
    try:
        assert call(bench, "series", other)[0] == bench.REFUSED and mac.events == before
    finally:
        os.close(held)
    assert call(bench, "series", other)[0] == 0         # refused only: the plan is still good
    mac.assert_one_at_a_time()


def test_an_unfinished_way_back_holds_updates_and_is_not_followed_by_the_comparison(mac, engine, call, listed):
    run = runs.planned(mac, "Q", "b")
    engine.before = lambda _count: mac.never_ready.add("Q")
    assert "llm_start_failed" in call(bench, "series", run)[0]
    assert llm_operation.update_refusal() == reason(llm_operation.hold_for_update, 0) == "llm_recovery_required"
    assert call(bench, "series", "--select", listed()["c"]["candidate"])[0] == bench.REFUSED
    with pytest.raises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Q"}):
        pytest.fail("an ordinary request must wait")
    mac.never_ready.clear()
    moves.recover()
    before = list(mac.events)
    assert llm_operation.update_refusal() is None and mac.loaded == "Q"
    with sw.wire(sw.ENDPOINT, {"model": "Q"}) as body:
        assert body["model"] == "Q"
    assert call(bench, "series", run)[0] == bench.REFUSED and mac.events == before


@pytest.mark.parametrize("ledger", [False, True])
def test_a_rollback_with_or_without_the_ledger_comes_before_a_comparison(mac, engine, call, ledger):
    run, state = runs.planned(mac, "Q", "b"), update_journal.default_state()
    state["applying"] = update_apply._rollback_applying(
        {"tag": "v9.9.9", "prev_sha": "b" * 40, "schema_bump": ledger, "backup_path": "/synthetic" if ledger else None},
        "a" * 40, None)
    path = str(mac.data / "update_state.json")
    update_journal.save_state(path, state)
    code, shown = call(bench, "series", run)
    assert code == bench.REFUSED and "llm_update_pending" in shown and mac.events == []
    update_journal.save_state(path, dict(state, applying=None))
    assert call(bench, "series", run)[0] == 0 and mac.starts() == ["b", "Q"]


def test_going_to_an_earlier_version_and_back_loses_neither_the_selection_nor_the_results(mac, engine, call, listed):
    """Files stand for the earlier version: the record it leaves, and what it reads after this version ran."""
    mac.run_original("a")
    (mac.root / "comparison.json").write_text('{"synthetic": 1}')
    read_by_both = [mac.qwen, *(mac.root / name for name in (
        "profile.json", "preset", "active", "inkling.plist", "comparison.json"))]
    (mac.root / "restore.json").write_text(json.dumps({"original": "inkling", "model": "Model-A"}))
    candidate = listed()["b"]["candidate"]
    assert call(bench, "series", "--select", candidate)[0] == bench.REFUSED and mac.events == []
    moves.recover()
    before = [path.read_bytes() for path in read_by_both]
    assert call(bench, "series", "--select", candidate)[0] == 0
    assert before == [path.read_bytes() for path in read_by_both]
    assert llm_operation.leftover() is None and mac.loaded == "a"
    assert not list(mac.root.glob("runs/*/*.plist"))
    # There the person chose Qwen by hand. Back here the result remains, but not as one of the current model.
    sw.change_model("qwen")
    (first,) = llm_runs.reports()
    scoring = call(bench, "series", "--scoring")[1].strip()
    assert llm_runs.outdated(first, lc.inventory(), scoring, llm_runs.machine()) == ["baseline_changed"]
    assert call(bench, "series", "--select", candidate)[0] == 0
    assert mac.starts() == ["b", "a", "Q", "b", "Q"] and llm_runs.reports()[-1] == first
    mac.assert_one_at_a_time()


# ---- evidence ----

def watching(mac, engine, run):
    """The second terminal: it looks whenever time passes."""
    watch = proof.Watch(run)
    engine.before, mac.on_sleep = lambda _count: watch.sample(), watch.sample
    watch.sample()
    return watch


@pytest.mark.parametrize("original, targets", [("Q", ["b", "c"]), ("a", ["b"])])
def test_the_evidence_of_both_routes_shows_each_change_and_names_nothing_private(
        mac, engine, call, monkeypatch, original, targets):
    monkeypatch.setattr(proof.socket, "gethostname", lambda: "synthetic-host.local")
    mac.rows[0].update(quantization="synthetic-host build", name="/private/someone")
    mac.save()
    engine.answer = correct()
    run = runs.planned(mac, original, *targets)
    watch = watching(mac, engine, run)
    assert call(bench, "series", run)[0] == 0
    watch.follow()
    code, shown = call(proof, "export", run)
    found = json.loads(shown)
    count = len(targets)
    assert code == 0 and found["restored"] and found["watch"]["one_at_a_time"] is True
    assert [(row["from"], row["to"]) for row in found["transitions"]] == [
        *((index, index + 1) for index in range(count)), (count, 0)]
    for row in found["transitions"]:
        seconds = row["seconds"]
        assert 0 <= seconds["processes_gone"] < seconds["released"] < seconds["ready"] and row["most_servers"] == 1
    assert [model["status"] for model in found["models"]] == ["measured"] * (count + 1)
    assert found["models"][1]["quantization"] == {"missing": "withheld"} and found["models"][1]["model"] == "Imaginary-B"
    (case,) = kit.absolute.load_suite().cases.values()
    for private in (str(mac.home), "/", "synthetic-host", "someone", "架空", run, runs.SHORT, case["body"][:12],
                    json.loads(engine.answer)["meds"][0]["evidence"]):
        assert private not in shown
    kept = llm_runs.folder(run) / proof.FILE
    assert kept.stat().st_mode & 0o777 == 0o600
    # The hold lasts from the reservation until the original model is back, longer than all the changes.
    assert found["watch"]["held_seconds"] > sum(row["seconds"]["ready"] for row in found["transitions"])
    # Watching a finished run again, much later, leaves its evidence as it is.
    before = kept.read_bytes()
    mac.now += 600
    assert call(proof, "watch", run) == (0, "") and kept.read_bytes() == before
    assert json.loads(call(proof, "export", run)[1])["watch"] == found["watch"]


@pytest.mark.parametrize("trouble, verdict", [("second", False), ("unread", None), ("late", None), ("gap", None)])
def test_an_incomplete_watch_does_not_prove_that_one_model_was_loaded(mac, engine, call, monkeypatch, trouble, verdict):
    run = runs.planned(mac, "Q", "b")
    watch = watching(mac, engine, run) if trouble != "late" else proof.Watch(run)

    def during(count):
        if count == 6 and trouble == "second":
            mac.groups[9] = SimpleNamespace(pid=9, argv=list(moves.registered("b").argv), model=None, opened=[],
                                            started=int(mac.now), ends=mac.now + 1, leader=True)
        elif count == 6 and trouble == "gap":
            mac.now += 60
        elif count == 6 and trouble == "late":
            mac.on_sleep = watch.sample
        if trouble == "unread":
            with monkeypatch.context() as patch:
                if count == 6:
                    patch.setattr(proof, "servers", lambda _record: None)
                watch.sample()
        elif trouble != "late" or count >= 6:
            watch.sample()
    engine.before = during
    assert call(bench, "series", run)[0] == 0
    watch.follow()
    found = json.loads(call(proof, "export", run)[1])["watch"]
    assert found["one_at_a_time"] is verdict and found["most_servers"] == (2 if trouble == "second" else 1)
    assert (found["unread"] > 0, found["whole_run"], found["longest_gap"] >= 60) == (
        trouble == "unread", trouble != "late", trouble == "gap")


@pytest.mark.parametrize("gap, verdict", [(5, True), (5.01, None), (-1, None)])
def test_the_watch_checks_the_unrounded_gap_and_the_direction_of_time(mac, engine, gap, verdict):
    run = runs.planned(mac, "Q", "b")
    record = moves.reserve(run, moves.registered("qwen"), [moves.registered("b")])
    watch = proof.Watch(run)
    assert not watch.sample()
    mac.now += gap
    assert not watch.sample()
    moves.restore(record)
    assert watch.sample()
    found = proof.watched(proof.stored(run))
    assert found["one_at_a_time"] is verdict
    if gap < 0:
        assert found["held_seconds"] == {"missing": "clock_changed"}


def test_every_measured_model_must_have_been_seen(mac, engine, call):
    run = runs.planned(mac, "Q", "b")
    watch = watching(mac, engine, run)
    assert call(bench, "series", run)[0] == 0
    watch.follow()
    assert proof.evidence(run)["watch"]["one_at_a_time"] is True
    watch.data["rows"] = [row for row in watch.data["rows"]
                         if not (row["phase"] == "measuring" and row["current"] == 0)]
    watch.save()
    assert proof.evidence(run)["watch"]["one_at_a_time"] is None


def test_evidence_without_a_watch_says_so_and_without_a_result_there_is_none(mac, engine, call):
    run = runs.planned(mac, "Q", "b")
    assert call(proof, "export", run) == ("この比較の結果はまだ保存されていません", "")
    assert call(bench, "series", run)[0] == 0
    found = json.loads(call(proof, "export", run)[1])
    assert found["watch"] == found["transitions"] == {"missing": "not_watched"}
