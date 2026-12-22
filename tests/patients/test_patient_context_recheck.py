"""One patient's receipted patient-context recheck: release its holds, keep every result, touch no one else (#901 item 1).

Fully synthetic: a temporary ledger, stubbed local model and the worker's own readers.
"""
import copy
import io
import json
import os
import time

import pytest

import ledger as ledger_module
from llm_switch import Refused
import mcs_requests
import mcs_view
import notify_views
import patient_context_plan as context_plan
import patient_context_quality_controller
import patient_context_recheck as recheck
import patient_context_refresh_readiness as readiness
import patient_context_refresh_selection as selection
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_status
import patient_context_view
from test_patient_context_refresh import CFG, _prepare_summary, document, runtime as runtime, seed, step

# the real ``local_llm.resolve``, captured before the runtime fixture replaces the attribute
_REAL_RESOLVE = readiness.local_llm.resolve

COMMAND_ID = "00000000-0000-4000-8000-0000000000{:02d}"
_SCAN_FAILURE = "cloud_result_discarded"


def _hold_scan(runtime, monkeypatch, pid=1):
    """Fail the patient's source scan five times with one reason, which the worker holds (lane B)."""
    led, clock, _ = runtime
    calls = []

    def fail_scan(*args, **kwargs):
        calls.append(True)
        raise ValueError(_SCAN_FAILURE)
    monkeypatch.setattr(patient_context_quality_controller, "_scan", fail_scan)
    for _ in range(80):
        step(runtime)
        scan = document(led, state.SCAN, pid)
        if scan and scan.get("held"):
            return calls
        clock.wall += 20000
        clock.mono += 20000
    pytest.fail("the synthetic scan was not held")


def _hold_overview(runtime):
    """Hold the patient's overview (lane A) after real scans and audits, as the worker stores it."""
    led, clock, _ = runtime
    _prepare_summary(runtime)
    snapshot = sources._snapshot(led.db, 1, CFG, hydrate=False)
    progress = {**document(led, state.PROGRESS), "source_sig": snapshot["source_sig"], "attempts": 3,
                "next_try": clock.wall + 3600, "failure": "patient_context_length_stop", "held": True,
                "failure_at": clock.wall, "checks": state._checks(), "retry_generation": state.RETRY_GENERATION,
                "retry_model": readiness.local_llm.resolve(CFG)[1]}
    with led.db:
        state._replace(led, state.PROGRESS, 1, progress, {})


def _request(led, pid=1, *, n=1, preview_hash=None, cfg=CFG, **extra):
    found = recheck.preview(led.db, pid, cfg=cfg, now=state.time.time())
    return {"version": 1, "cmd": recheck.COMMAND, "command_id": COMMAND_ID.format(n), "actor": "synthetic-human",
            "human_confirmed": True, "project_id": pid, "reason": "合成の再確認",
            "preview_hash": preview_hash or found["preview_hash"], **extra}


def _rows(led, *, exclude_pid=None):
    """Every artifact and job row, byte for byte, optionally without one patient's."""
    def rows(table, key):
        return [tuple(row) for row in led.db.execute(f"SELECT * FROM {table} ORDER BY {key}")
                if exclude_pid is None or row["project_id"] != exclude_pid]
    return rows("artifacts", "artifact_id"), rows("fetch_jobs", "job_id"), rows("notify_outbox", "event_id")


def _kinds(led, pid, kinds):
    return [tuple(row) for row in led.db.execute(
        "SELECT * FROM artifacts WHERE project_id=? AND kind IN (" + ",".join("?" * len(kinds)) + ") "
        "ORDER BY artifact_id", (pid, *kinds))]


def test_a_held_scan_is_released_and_the_worker_scans_it_again_keeping_every_result(runtime, monkeypatch):
    led, clock, _ = runtime
    seed(led)
    calls = _hold_scan(runtime, monkeypatch)
    assert patient_context_status.state_counts(led.db)["partition"]["held"] >= 1
    # the hold stands: a day later the worker still does not scan the patient again
    clock.wall += 86400
    clock.mono += 86400
    held_calls = len(calls)
    step(runtime)
    assert len(calls) == held_calls

    found = recheck.preview(led.db, 1, cfg=CFG, now=state.time.time())
    assert found["refusal"] is None and found["other_patients"] == 0
    assert found["released"]["scan"] == {"held": 1, "failed": 0, "quality_held": 0}
    assert found["rows"] == 1 + sum(found["released"]["progress"].values())
    assert set(found["codes"]) <= {"other", *patient_context_status._context_codes()}
    kept = _kinds(led, 1, (state.CHUNK, state.KIND, state.LEGACY_KIND))
    others = _rows(led, exclude_pid=1)
    scan_before = led.db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind=? AND project_id=1",
                                 (state.SCAN,)).fetchall()

    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
    assert receipt["outcome"] == "applied", receipt
    assert receipt["released"] == found["released"] and receipt["rows"] == found["rows"]
    scan = document(led, state.SCAN, 1)
    # only the retry signal reads as older code: the failure stays until the worker's own retry clears it
    assert scan["held"] and scan["failure"] == _SCAN_FAILURE and recheck.RETRY_SIGNAL not in scan
    assert readiness._retry_signal_changed(scan, CFG)
    # rewritten in place: the same rows, ids and metadata the readers choose from
    assert led.db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind=? AND project_id=1",
                          (state.SCAN,)).fetchall() == scan_before
    assert _kinds(led, 1, (state.CHUNK, state.KIND, state.LEGACY_KIND)) == kept
    assert _rows(led, exclude_pid=1) == others
    # the worker's own reader now has the scan due, and its next turn scans it again
    _, _, pending = readiness._pending(led.db, 1, CFG, now=state.time.time())
    assert pending["B"]
    for _ in range(5):
        step(runtime)
    assert len(calls) > held_calls


def test_a_held_overview_is_released_and_its_fence_moves(runtime):
    led, clock, _ = runtime
    seed(led)
    _hold_overview(runtime)
    _, progress, pending = readiness._pending(led.db, 1, CFG, now=clock.wall)
    assert progress["held"] and not pending["A"]
    fence = state._published_version(led.db, 1)
    kept = _kinds(led, 1, (state.SCAN, state.CHUNK, state.KIND, state.LEGACY_KIND))
    found = recheck.preview(led.db, 1, cfg=CFG, now=clock.wall)
    assert found["released"]["progress"] == {"held": 1, "failed": 0, "quality_held": 0}
    assert found["codes"] == {"patient_context_length_stop": 1}

    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
    assert receipt["outcome"] == "applied", receipt
    released = document(led, state.PROGRESS)
    assert released["held"] and released["failure"] == "patient_context_length_stop"
    assert recheck.RETRY_SIGNAL not in released and readiness._retry_signal_changed(released, CFG)
    assert released["source_sig"] and released["checks"] == state._checks()
    # a new progress row: a unit suspended before the release cannot save its retry state over it
    assert state._published_version(led.db, 1) != fence
    assert _kinds(led, 1, (state.SCAN, state.CHUNK, state.KIND, state.LEGACY_KIND)) == kept
    _, progress, pending = readiness._pending(led.db, 1, CFG, now=clock.wall)
    # still held on disk until the unit that binds it clears it (_reopened); due now all the same
    assert progress["held"] and pending["A"]


def _scan_view(led, cfg=CFG):
    snapshot = sources._snapshot(led.db, 1, cfg, hydrate=False)
    [source] = [item for item in snapshot["sources"] if context_plan.source_usable(item)]
    key = context_plan.source_key(source)
    scans = sources._current_scans(led.db, 1, snapshot["sources"],
                                                                      snapshot["route"], cfg=cfg)
    return source, scans[key]


def test_a_held_source_audit_runs_again_but_its_refusal_stands_until_verified(runtime):
    led, clock, _ = runtime
    seed(led)
    _prepare_summary(runtime)
    source, scan = _scan_view(led)
    chunks = scan["_chunks_sig"]
    # the audit held its judgement on these chunks (lane C), as _save_audit_hold stores it
    hold = sources._source_quality_state_key(led.db, 1, CFG, source, chunks)
    row = led.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=? AND project_id=1 "
                         "ORDER BY artifact_id DESC LIMIT 1", (state.SCAN,)).fetchone()
    held = {**json.loads(row[1]), "audited": False, "quality_state": "held", "quality_hold_key": hold,
            "quality_refused_sig": chunks, "next_try": clock.wall + 3 * 3600}
    with led.db:
        led.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(held), row[0]))
    _, scan = _scan_view(led)
    _, _, pending = readiness._pending(led.db, 1, CFG, now=clock.wall)
    assert scan["_quality_held"] and not pending["C"]
    found = recheck.preview(led.db, 1, cfg=CFG, now=clock.wall)
    assert found["released"]["scan"] == {"held": 0, "failed": 0, "quality_held": 1}

    assert mcs_requests.apply_command(led, _request(led), cfg=CFG)["outcome"] == "applied"
    stored = document(led, state.SCAN)
    # the judgement and its refusal marker stay; only the wait is released
    assert stored["quality_state"] == "held" and stored["quality_refused_sig"] == chunks
    assert "quality_hold_key" not in stored and "next_try" not in stored
    _, scan = _scan_view(led)
    _, _, pending = readiness._pending(led.db, 1, CFG, now=clock.wall)
    assert not scan["_quality_held"] and pending["C"]
    assert not sources._scan_ready(scan)


def test_the_receipt_records_the_audit_without_names_or_text(runtime, monkeypatch):
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    outbox = _rows(led)[2]
    req = _request(led)
    receipt = mcs_requests.apply_command(led, req, cfg=CFG)
    stored = led.db.execute("SELECT project_id,outcome,receipt_json FROM command_receipts WHERE command_id=?",
                            (req["command_id"],)).fetchone()
    assert (stored[0], stored[1]) == (1, "applied")
    body = json.loads(stored[2])
    assert body == receipt
    assert body["actor"] == "synthetic-human" and body["reason"] == "合成の再確認"
    assert set(body) == {"command_id", "payload_hash", "project_id", "request_id", "outcome", "error", "actor",
                         "reason", "loop_ref", "revision", "before", "after", "processed_at",
                         "released", "rows", "codes"}
    assert "synthetic-1" not in stored[2] and "合成の居住記録" not in stored[2]
    # no notification is sent; a replay of the same command returns the stored receipt and changes nothing
    assert _rows(led)[2] == outbox
    before = _rows(led)
    assert mcs_requests.apply_command(led, req, cfg=CFG) == receipt
    assert _rows(led) == before


def _disabled(cfg):
    out = copy.deepcopy(cfg)
    out["extract"]["patient_context"]["enabled"] = False
    return out


@pytest.mark.parametrize("case, expected", [
    ("unconfirmed", "human_confirmation_required"),
    ("stale_hash", "preview_changed"),
    ("target_changed", "preview_changed"),
    ("disabled", "patient_context_disabled"),
    ("config_unreadable", "config_unreadable"),
    ("unknown_patient", "patient_not_active"),
    ("archived_patient", "patient_not_active"),
    ("forbidden", "patient_out_of_scope"),
    ("permission_denied", "patient_out_of_scope"),
    ("access_revoked", "patient_out_of_scope"),
    ("patient_busy", "patient_busy"),
    ("quality_claim", "quality_claim_active"),
    ("generation_running", "generation_active"),
    ("released_already", "nothing_to_release"),
])
def test_every_refusal_changes_no_row_of_any_patient(runtime, monkeypatch, case, expected):
    led, _, _ = runtime
    seed(led)
    seed(led, mid=2, pid=2)
    _hold_scan(runtime, monkeypatch)
    req, cfg, pid = _request(led), CFG, 1
    if case == "unconfirmed":
        req["human_confirmed"] = False
    elif case == "stale_hash":
        req["preview_hash"] = "0" * 64
    elif case == "target_changed":
        # the target's version moves after the preview: one more stored attempt
        row = led.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=? AND project_id=1 "
                             "ORDER BY artifact_id DESC LIMIT 1", (state.SCAN,)).fetchone()
        with led.db:
            led.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                           (json.dumps({**json.loads(row[1]), "attempts": 6}), row[0]))
    elif case == "disabled":
        cfg = _disabled(CFG)
    elif case == "config_unreadable":
        cfg = None
        monkeypatch.setattr(recheck, "load_config_checked", lambda **kwargs: None)
    elif case == "unknown_patient":
        req = _request(led, 99)
        pid = 99
    elif case == "archived_patient":
        with led.db:
            led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    elif case in ("forbidden", "permission_denied", "access_revoked"):
        # MCS refused the patient after the hold: the worker never selects it again (_out_of_scope)
        with led.db:
            led.db.execute("UPDATE patients SET fetch_state='failed',fetch_reason=? WHERE project_id=1", (case,))
        assert recheck.preview(led.db, 1, cfg=CFG, now=time.time())["refusal"] == expected
    elif case == "patient_busy":
        monkeypatch.setattr(recheck, "_patient_lock", lambda db, pid: None)   # the real lock: below
    elif case == "quality_claim":
        # a live lease on the receipt's own clock (apply_command stamps the wall clock)
        lease = time.time() + 3600
        with led.db:
            led.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state,next_try,created_at,"
                           "updated_at) VALUES(?,1,0,'{}','pending',?,?,?)", (state.QUALITY_CLAIM, lease, lease, lease))
    elif case == "generation_running":
        at = time.time() - 60   # a generation started a minute ago on the receipt's clock, lease still held
        doc = {"version": 1, "input_key": "a" * 64, "token": "0" * 32, "state": "started", "reserved_at": at,
               "lease_until": at + 600, "started_at": at + 1, "finished_at": None, "resumes": 0}
        with led.db:
            led.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                           "VALUES(?,1,NULL,?,'','{}',?)", (recheck.patient_context_quota.KIND,
                                                            json.dumps(doc, sort_keys=True, separators=(",", ":")), at))
    elif case == "released_already":
        assert mcs_requests.apply_command(led, _request(led), cfg=CFG)["outcome"] == "applied"
        req = _request(led, n=2)
    before = _rows(led)
    receipt = mcs_requests.apply_command(led, req, cfg=cfg)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", expected), receipt
    assert receipt["project_id"] == pid and "released" not in receipt
    assert _rows(led) == before


@pytest.mark.parametrize("broken", ["source_id", "blob", "progress_blob", "duplicate", "surrogate"])
def test_an_unreadable_target_is_counted_without_stopping_the_receipt_writer(runtime, broken):
    led, clock, _ = runtime
    seed(led)
    kind = state.PROGRESS if broken == "progress_blob" else state.SCAN
    meta = {state.VERSION_KEY: state.CURRENT_VERSION, "source_key": 2**63 if broken == "source_id" else 1}
    content = '{"quality_state":"held","quality_hold_key":"synthetic"}'
    if broken in ("blob", "progress_blob"):
        content = content.encode()
    elif broken == "duplicate":
        content = '{"quality_state":"complete",' + content[1:]
    elif broken == "surrogate":
        content = r'{"other":"\ud800",' + content[1:]
    with led.db:
        led.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                       "VALUES(?,1,?,?,?,?)", (kind, None if kind == state.PROGRESS else 1,
                                               content, json.dumps(meta), clock.wall))
    before = _rows(led)
    preview = recheck.preview(led.db, 1, cfg=CFG, now=clock.wall)
    assert preview["unreadable_rows"] == 1 and preview["rows"] == 0
    req = _request(led)
    receipt = mcs_requests.apply_command(led, req, cfg=CFG)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "nothing_to_release")
    assert mcs_requests.apply_command(led, req, cfg=CFG) == receipt
    assert _rows(led) == before


@pytest.mark.parametrize("legacy", [False, True])
def test_approval_never_follows_a_reassigned_scan_with_the_same_failure(runtime, monkeypatch, legacy):
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    if legacy:
        with led.db:
            led.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.source_binding','$.source_key') "
                           "WHERE kind=? AND project_id=1", (state.SCAN,))
    req = _request(led)
    seed(led, mid=2)
    # Rebind the same artifact in place to another live source, leaving its retry state intact.
    with led.db:
        led.db.execute("UPDATE artifacts SET message_id=2, meta=CASE WHEN ? THEN meta "
                       "ELSE json_set(json_remove(meta,'$.source_binding'),'$.source_key',2) END "
                       "WHERE kind=? AND project_id=1", (legacy, state.SCAN))
    before = _rows(led)
    assert recheck.preview(led.db, 1, cfg=CFG, now=time.time())["released"]["scan"]["held"] == 1
    receipt = mcs_requests.apply_command(led, req, cfg=CFG)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "preview_changed")
    assert _rows(led) == before


def test_a_busy_patient_lock_refuses_through_the_real_lock(runtime, monkeypatch):
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    fd = selection._patient_lock(led.db, 1)
    assert fd is not None
    try:
        before = _rows(led)
        receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
        assert receipt["error"] == "patient_busy" and _rows(led) == before
    finally:
        os.close(fd)
    # the lock taken by the applied command is released once its receipt commits
    assert mcs_requests.apply_command(led, _request(led, n=2), cfg=CFG)["outcome"] == "applied"
    again = selection._patient_lock(led.db, 1)
    assert again is not None
    os.close(again)


def test_the_other_patient_keeps_its_hold(runtime, monkeypatch):
    led, clock, _ = runtime
    seed(led)
    seed(led, mid=2, pid=2)
    _hold_scan(runtime, monkeypatch, pid=1)
    for _ in range(80):
        if (document(led, state.SCAN, 2) or {}).get("held"):
            break
        step(runtime)
        clock.wall += 20000
        clock.mono += 20000
    assert document(led, state.SCAN, 2)["held"]
    other = _kinds(led, 2, (state.SCAN, state.PROGRESS, state.CHUNK, state.KIND))
    other_preview = recheck.preview(led.db, 2, cfg=CFG, now=state.time.time())
    assert mcs_requests.apply_command(led, _request(led, 1), cfg=CFG)["outcome"] == "applied"
    assert _kinds(led, 2, (state.SCAN, state.PROGRESS, state.CHUNK, state.KIND)) == other
    assert recheck.preview(led.db, 2, cfg=CFG, now=state.time.time())["preview_hash"] == other_preview["preview_hash"]


@pytest.mark.parametrize("change, error", [
    ({"human_confirmed": False}, "human_confirmation_required"),
    ({"project_id": None}, "bad_project_id"),
    ({"project_id": 0}, "bad_project_id"),
    ({"reason": ""}, "bad_reason"),
    ({"preview_hash": "x"}, "bad_preview_hash"),
    ({"scope": "all"}, "unknown_field"),
])
def test_the_envelope_requires_one_named_patient_and_a_human_approval(change, error):
    req = {"version": 1, "cmd": recheck.COMMAND, "command_id": COMMAND_ID.format(1), "actor": "synthetic-human",
           "human_confirmed": True, "project_id": 1, "reason": "合成", "preview_hash": "a" * 64}
    assert mcs_requests.validate(req) is None
    assert mcs_requests.validate({**req, **change}) == error


def test_the_cli_previews_counts_only_then_queues_the_approved_command(runtime, monkeypatch, tmp_path, capsys):
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    led.db.commit()
    path = led.db.execute("PRAGMA database_list").fetchone()[2]
    snap = ledger_module.publish_snapshot(path, str(tmp_path / "snapshots"))
    monkeypatch.setattr("mcs_util.load_config_checked", lambda *a, **k: CFG)
    assert mcs_view.main(["--snapshot", str(snap), "patient_context_recheck_plan", "--project", "1"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["refusal"] is None and shown["released"]["scan"]["held"] == 1
    assert set(shown) == {"project_id", "refusal", "released", "rows", "codes", "unreadable_rows", "kept",
                          "other_patients", "preview_hash"}
    assert "synthetic-1" not in json.dumps(shown, ensure_ascii=False)
    inbox = tmp_path / "cmd"
    inbox.mkdir()
    body = {"command_id": COMMAND_ID.format(7), "actor": "synthetic-human", "reason": "合成の再確認",
            "preview_hash": shown["preview_hash"]}
    monkeypatch.setattr(mcs_view.sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(body).encode())))
    assert mcs_view.main(["--snapshot", str(snap), "--cmd-dir", str(inbox), "control", "patient_context_recheck",
                          "--project", "1", "--confirm-human"]) == 0
    queued = json.loads(capsys.readouterr().out)
    assert queued["outcome"] == "queued"
    [written] = list(inbox.glob("*.json"))
    req = json.loads(written.read_text())
    assert req["cmd"] == recheck.COMMAND and req["project_id"] == 1 and req["human_confirmed"] is True
    assert mcs_requests.apply_command(led, req, cfg=CFG)["outcome"] == "applied"
    # without --project the command is not accepted at all
    monkeypatch.setattr(mcs_view.sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(body).encode())))
    with pytest.raises(SystemExit):
        mcs_view.main(["--snapshot", str(snap), "--cmd-dir", str(inbox), "control", "patient_context_recheck",
                       "--confirm-human"])


def test_the_care_board_shows_a_waiting_place_but_none_while_a_failure_stays_on_the_row_even_once_released(runtime, monkeypatch):
    """The waiting line is judged on the coverage the real reader builds, not on a hand-written one."""
    led, clock, _ = runtime
    seed(led)

    def queue_lines():
        ev = patient_context_view.evidence(led.db, 1, cfg=CFG)
        lines = notify_views.context_status_lines(led.db, 1, ev, now=clock.wall, history=False, next_run=True)
        return ev, lines, [line for line in lines if line.startswith("順番待ち")]
    # a waiting patient with nothing held has its place shown
    ev, _, waiting = queue_lines()
    assert ev["coverage"]["inference"]["status"] == "scan_pending" and len(waiting) == 1

    _hold_scan(runtime, monkeypatch)
    ev, lines, held = queue_lines()
    # every other condition of the waiting line holds: the generation is open and newer posts wait
    assert "直近の作成より後に取り込んだ投稿があります" in lines
    assert (ev["coverage"]["inference"]["status"], notify_views._held_or_failed(ev), held) == ("held", True, [])

    # released, the failure stays on the row until the worker retries it, so the coverage still names
    # the hold and shows no place; the worker's reader has the scan due all the same
    assert mcs_requests.apply_command(led, _request(led), cfg=CFG)["outcome"] == "applied"
    ev, _, waiting = queue_lines()
    assert notify_views._held_or_failed(ev) and waiting == []
    assert readiness._pending(led.db, 1, CFG, now=state.time.time())[2]["B"]


def test_a_published_overview_stays_shown_until_the_released_scan_is_redone(runtime, monkeypatch):
    """A recheck of a failed scan never hides the published overview: the scan stays an explicit gap
    until the worker scans it again, and the redone scan then reaches the overview."""
    from test_patient_context_refresh import finish
    led, clock, _ = runtime
    seed(led)
    finish(runtime)
    published = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert published is not None
    seed(led, mid=2, body="生活環境: 合成の新着報告。")
    real_scan = patient_context_quality_controller._scan
    _hold_scan(runtime, monkeypatch)
    shown = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert shown is not None and shown["summary"] == published["summary"]

    assert mcs_requests.apply_command(led, _request(led), cfg=CFG)["outcome"] == "applied"
    # before any rescan the overview is still read, with the held source still counted as unreflected
    after = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert after is not None and after["summary"] == published["summary"]
    assert after["coverage"]["unreflected"] == shown["coverage"]["unreflected"] >= 1
    assert readiness._pending(led.db, 1, CFG, now=state.time.time())[2]["B"]

    monkeypatch.setattr(patient_context_quality_controller, "_scan", real_scan)
    finish(runtime)
    scan = document(led, state.SCAN, 1)
    assert scan["complete"] and not scan.get("failure") and not scan.get("held")
    redone = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert any(fact["quote"] == "生活環境: 合成の新着報告。" for fact in redone["facts"])


@pytest.mark.parametrize("switch_after", [1, 0])
def test_a_model_switch_never_splits_what_is_approved_written_and_counted(runtime, monkeypatch, switch_after):
    """The active model is read again on every resolve and can be switched apart from the lock and the
    transaction. One recheck resolves it once, so the approved, written and counted rows are one set.
    ``switch_after`` 1: switched inside the apply; 0: switched between the preview and the apply."""
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    req = _request(led)
    real = readiness.local_llm.resolve
    calls = []

    def switching(cfg, *args, **kwargs):
        calls.append(True)
        found = real(cfg, *args, **kwargs)
        return found if len(calls) <= switch_after else (found[0], "synthetic-switched-model", *found[2:])
    monkeypatch.setattr(readiness.local_llm, "resolve", switching)
    before = led.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=? AND project_id=1 ORDER BY artifact_id",
                            (state.SCAN,)).fetchall()
    others = _rows(led, exclude_pid=1)
    receipt = mcs_requests.apply_command(led, req, cfg=CFG)
    assert len(calls) == 1   # one recheck resolves the model once
    after = led.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=? AND project_id=1 ORDER BY artifact_id",
                           (state.SCAN,)).fetchall()
    written = [row for row, old in zip(after, before) if row[1] != old[1]]
    if switch_after:
        # approved under the first model: exactly that row is written, and the receipt counts it
        assert receipt["outcome"] == "applied", receipt
        assert receipt["rows"] == len(written) == 1 and receipt["released"]["scan"]["held"] == 1
        assert recheck.RETRY_SIGNAL not in json.loads(written[0][1])
    else:
        # under the switched model the hold is already due for the worker's own retry: nothing to release
        assert (receipt["outcome"], receipt["error"]) == ("rejected", "nothing_to_release"), receipt
        assert written == []
    assert _rows(led, exclude_pid=1) == others


def _broken_resolve(monkeypatch, error):
    """Make every read of the active model fail with ``error``; return the list counting the calls."""
    calls = []

    def broken(cfg, *args, **kwargs):
        calls.append(True)
        raise error
    monkeypatch.setattr(readiness.local_llm, "resolve", broken)
    return calls


@pytest.mark.parametrize("error", [Refused("empty model marker"), OSError("permission denied"),
                                   UnicodeError("not utf-8")])
def test_an_unreadable_model_marker_refuses_a_recheck_that_needs_it_without_raising(runtime, monkeypatch, error):
    """A failure row whose checks and generation are current needs the model comparison. An empty or
    unreadable marker raises out of ``selected_model``; the recheck must refuse as ``model_unreadable``
    instead of raising into the command drain, where the exception is not a per-command data failure
    and would stop every later command."""
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    calls = _broken_resolve(monkeypatch, error)
    before = _rows(led)
    found = recheck.preview(led.db, 1, cfg=CFG, now=time.time())
    assert found["refusal"] == "model_unreadable" and calls
    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)   # a receipt, never an exception
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "model_unreadable"), receipt
    assert _rows(led) == before


def test_a_quality_wait_recheck_never_reads_the_active_model(runtime, monkeypatch):
    """A quality wait holds no failure, so its release never needs the model comparison: the marker
    is not read at all, and a broken one cannot stop the release."""
    led, clock, _ = runtime
    seed(led)
    _prepare_summary(runtime)
    source, scan = _scan_view(led)
    chunks = scan["_chunks_sig"]
    hold = sources._source_quality_state_key(led.db, 1, CFG, source, chunks)
    row = led.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=? AND project_id=1 "
                         "ORDER BY artifact_id DESC LIMIT 1", (state.SCAN,)).fetchone()
    held = {**json.loads(row[1]), "audited": False, "quality_state": "held", "quality_hold_key": hold,
            "quality_refused_sig": chunks, "next_try": clock.wall + 3 * 3600}
    with led.db:
        led.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(held), row[0]))
    calls = _broken_resolve(monkeypatch, Refused("empty model marker"))
    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
    assert receipt["outcome"] == "applied" and receipt["released"]["scan"]["quality_held"] == 1, receipt
    assert calls == []
    assert "quality_hold_key" not in document(led, state.SCAN)


def test_a_failure_already_due_for_the_workers_retry_never_reads_the_active_model(runtime, monkeypatch):
    """A failure whose retry signal already reads as older code is due for the worker's own retry:
    it is excluded without the model comparison, so the marker is not read and the preview honestly
    answers ``nothing_to_release`` even while the marker is broken."""
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    row = led.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=? AND project_id=1 "
                         "ORDER BY artifact_id DESC LIMIT 1", (state.SCAN,)).fetchone()
    stale = {key: value for key, value in json.loads(row[1]).items() if key != recheck.RETRY_SIGNAL}
    with led.db:
        led.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(stale), row[0]))
    calls = _broken_resolve(monkeypatch, Refused("empty model marker"))
    before = _rows(led)
    found = recheck.preview(led.db, 1, cfg=CFG, now=time.time())
    assert found["refusal"] == "nothing_to_release" and calls == []
    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "nothing_to_release"), receipt
    assert _rows(led) == before


def test_a_targetless_refusal_takes_precedence_over_an_unreadable_model(runtime, monkeypatch):
    """A patient the worker never selects is refused as out of scope whether the marker reads or not:
    the refusal that needs no target rows takes precedence over ``model_unreadable``."""
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    with led.db:
        led.db.execute("UPDATE patients SET fetch_state='failed',fetch_reason='access_revoked' WHERE project_id=1")
    _broken_resolve(monkeypatch, Refused("empty model marker"))
    before = _rows(led)
    assert recheck.preview(led.db, 1, cfg=CFG, now=time.time())["refusal"] == "patient_out_of_scope"
    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "patient_out_of_scope"), receipt
    assert _rows(led) == before


def test_a_real_empty_marker_refuses_the_recheck_through_the_real_resolution(runtime, monkeypatch, tmp_path):
    """Not a stubbed ``resolve``: the real ``selected_model`` reads a real empty marker file and the
    recheck answers ``model_unreadable`` with a stored receipt instead of raising."""
    import llm_switch
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    monkeypatch.setattr(readiness.local_llm, "resolve", _REAL_RESOLVE)
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path)
    (tmp_path / "active").write_text("")
    before = _rows(led)
    assert recheck.preview(led.db, 1, cfg=CFG, now=time.time())["refusal"] == "model_unreadable"
    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "model_unreadable"), receipt
    assert _rows(led) == before


def test_a_failure_of_a_source_nobody_reads_never_reads_the_active_model(runtime, monkeypatch):
    """A scan row of a source that no longer exists is skipped before the retry-signal comparison:
    its failure cannot make an unrelated recheck read the marker, and the preview honestly answers
    ``nothing_to_release`` while the marker is broken."""
    led, _, _ = runtime
    seed(led)
    _hold_scan(runtime, monkeypatch)
    row = led.db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind=? AND project_id=1 "
                         "ORDER BY artifact_id DESC LIMIT 1", (state.SCAN,)).fetchone()
    meta = {**json.loads(row[1]), "source_key": "karte:999999"}   # well-formed, but no such source
    with led.db:
        led.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta), row[0]))
    calls = _broken_resolve(monkeypatch, Refused("empty model marker"))
    before = _rows(led)
    found = recheck.preview(led.db, 1, cfg=CFG, now=time.time())
    assert found["refusal"] == "nothing_to_release" and found["unreadable_rows"] == 0 and calls == []
    receipt = mcs_requests.apply_command(led, _request(led), cfg=CFG)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "nothing_to_release"), receipt
    assert _rows(led) == before


def test_a_row_holding_nothing_never_reaches_the_source_lookup(runtime, monkeypatch):
    """Rows with nothing to release are excluded before the original-source check, as the status
    aggregator does it: even a malformed source key is not counted as unreadable, and the preview
    does not pay the lookup for them."""
    led, _, _ = runtime
    seed(led)
    _prepare_summary(runtime)   # scans complete: nothing held, nothing failed
    row = led.db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind=? AND project_id=1 "
                         "ORDER BY artifact_id DESC LIMIT 1", (state.SCAN,)).fetchone()
    meta = {**json.loads(row[1]), "source_key": "synthetic-malformed-key"}
    with led.db:
        led.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta), row[0]))
    found = recheck.preview(led.db, 1, cfg=CFG, now=time.time())
    assert found["refusal"] == "nothing_to_release" and found["unreadable_rows"] == 0, found
