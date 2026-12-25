"""cmd_int drain → card sweep gating: transport-only drains skip the
all-card sweep (begin/settle issue their own renders); a drain that
applies an interaction still sweeps. Temp DB + stubs only."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: F401

import notify_action_tokens
import notify_card_maintenance
import notify_spool
import notify_cmds
from notify_testkit import (
    CFG, ORIGIN, SCOPE, _begin, _dispatch, _intent, _latest_render,
    _seed_thread, _uuid, led,
)

__all__ = ["led"]  # shared isolated-ledger fixture

_NOTIF = {"version": 1, "op": "notification",
          "command_id": f"{'c' * 32}:{'ee' * 8}", "actor": "nurse-1",
          "token": "c" * 32, "origin": ORIGIN}


def _ready_receipt(led):
    _seed_thread(led)
    assert _dispatch(led, _intent(led))["dispatched"]
    render = _latest_render(led)
    assert _begin(led, render, n=7)["granted"]
    return {"version": 1, "op": "transport_receipt",
            "command_id": _uuid(2), "attempt_id": f"{7:016x}",
            "delivery_id": render["delivery_id"], "render_rev": render["render_rev"],
            "payload_hash": render["payload_hash"], "route_epoch": 1,
            "correlation": render["correlation"], **SCOPE,
            "result": "delivered", "message_id": "m-7"}


def _drain(led, tmp_path, monkeypatch, reqs):
    root = tmp_path / "data"
    notify_spool.ensure_dirs(str(root))
    for i, req in enumerate(reqs):
        (root / "cmd_int" / f"{i}.json").write_text(json.dumps(req))
    def sweep(_ledger, _cfg, *, observation):
        observation.update(writer_wait_s=0.125, writer_hold_s=0.25)

    monkeypatch.setattr(notify_card_maintenance, "sweep", sweep)
    result = {"errors": []}
    n = notify_cmds.drain_int_commands(led, result, CFG, str(root))
    assert n == len(reqs)
    assert led.db.execute(
        "SELECT state,message_id FROM notification_delivery_attempts WHERE attempt_id=?",
        (f"{7:016x}",)).fetchone()[:] == ("delivered", "m-7")
    assert not result["errors"]
    return result


def test_transport_only_drain_skips_sweep(led, tmp_path, monkeypatch):
    result = _drain(led, tmp_path, monkeypatch, [_ready_receipt(led)])
    assert "command_card_sweeps" not in result


def test_drain_with_notification_sweeps(led, tmp_path, monkeypatch):
    result = _drain(led, tmp_path, monkeypatch, [_ready_receipt(led), _NOTIF])
    assert result["command_card_sweeps"] == [
        {"stage": "cmd_int_sweep", "writer_wait_s": 0.125, "writer_hold_s": 0.25}]


def test_sweep_separates_writer_hold_from_wait_and_publication(led, monkeypatch):
    clock = SimpleNamespace(now=1.0, time=lambda: 1_000, perf_counter=lambda: clock.now)
    monkeypatch.setattr(notify_card_maintenance, "time", clock)

    def trace(sql):
        if sql == "BEGIN IMMEDIATE":
            clock.now += 0.125
        elif sql == "COMMIT":
            clock.now += 0.25

    def fail_publication(db, _dirs, _specs, _now):
        assert not db.in_transaction
        clock.now += 1.0
        raise OSError("synthetic")

    monkeypatch.setattr(notify_spool, "publish_specs", fail_publication)
    led.db.set_trace_callback(trace)
    result = {"errors": []}
    try:
        notify_card_maintenance.sweep_after_commands(led, CFG, result, stage="cmd_sweep")
    finally:
        led.db.set_trace_callback(None)
    assert result == {
        "errors": ["cmd_sweep:OSError"],
        "command_card_sweeps": [{"stage": "cmd_sweep", "writer_wait_s": 0.125, "writer_hold_s": 0.25}],
    }


def _deliver_live_card(led, tmp_path, monkeypatch):
    _seed_thread(led)
    assert _dispatch(led, _intent(led), now=time.time())["dispatched"]
    render = _latest_render(led)
    assert _begin(led, render, n=7)["granted"]
    receipt = {
        "version": 1, "op": "transport_receipt",
        "command_id": _uuid(2), "attempt_id": f"{7:016x}",
        "delivery_id": render["delivery_id"], "render_rev": render["render_rev"],
        "payload_hash": render["payload_hash"], "route_epoch": 1,
        "correlation": render["correlation"], **SCOPE,
        "result": "delivered", "message_id": "m-7",
    }
    root = tmp_path / "data"
    notify_spool.ensure_dirs(str(root))
    (root / "cmd_int" / "00.json").write_text(json.dumps(receipt))

    def sweep(_ledger, _cfg, *, observation):
        observation.update(writer_wait_s=0.125, writer_hold_s=0.25)

    monkeypatch.setattr(notify_card_maintenance, "sweep", sweep)
    result = {"errors": []}
    assert notify_cmds.drain_int_commands(led, result, CFG, str(root)) == 1
    assert "command_card_sweeps" not in result
    return root, {**SCOPE, "message_id": "m-7"}


def _token_req(led, action, origin, *, actor="discord:nurse-1", suffix="aa" * 8):
    row = led.db.execute(
        "SELECT token FROM notification_action_tokens WHERE action=? ORDER BY created_at DESC LIMIT 1",
        (action,),
    ).fetchone()
    assert row is not None, f"missing token for {action}"
    tok = row["token"]
    return {
        "version": 1, "op": "notification",
        "command_id": f"{tok}:{suffix}", "actor": actor,
        "token": tok, "origin": origin,
    }


def _drain_batch(led, root, reqs):
    for i, req in enumerate(reqs):
        (root / "cmd_int" / f"cmd_{i:02d}.json").write_text(json.dumps(req))
    result = {"errors": []}
    assert notify_cmds.drain_int_commands(led, result, CFG, str(root)) == len(reqs)
    assert not result["errors"]
    return result


def test_view_only_and_modal_notifications_skip_sweep(led, tmp_path, monkeypatch):
    root, origin = _deliver_live_card(led, tmp_path, monkeypatch)
    for idx, action in enumerate(("body", "summary", "request")):
        req = _token_req(led, action, origin, suffix=f"{idx:016x}")
        result = _drain_batch(led, root, [req])
        assert "command_card_sweeps" not in result
        res_file = root / "cmd_results" / f"{req['command_id'].replace(':', '_')}.json"
        out = json.loads(res_file.read_text())
        assert out["outcome"] == "applied"


def test_write_refresh_and_human_commands_still_sweep(led, tmp_path, monkeypatch):
    root, origin = _deliver_live_card(led, tmp_path, monkeypatch)
    expected = [{"stage": "cmd_int_sweep", "writer_wait_s": 0.125, "writer_hold_s": 0.25}]

    # Applied write notification (ack) sweeps.
    ack_res = _drain_batch(led, root, [_token_req(led, "ack", origin, suffix="11" * 8)])
    assert ack_res["command_card_sweeps"] == expected

    # Mixed view + write batch sweeps.
    mixed_res = _drain_batch(led, root, [
        _token_req(led, "body", origin, suffix="22" * 8),
        _token_req(led, "assign", origin, suffix="33" * 8),
    ])
    assert mixed_res["command_card_sweeps"] == expected

    # Refresh command sweeps.
    refresh_res = _drain_batch(led, root, [{
        "version": 1, "op": "refresh", "command_id": _uuid(50),
        "actor": "discord:nurse-1", "origin": origin,
    }])
    assert refresh_res["command_card_sweeps"] == expected

    # Human command sweeps.
    human_res = _drain_batch(led, root, [{
        "version": 1, "cmd": "ops.signal_dismiss", "command_id": _uuid(51),
        "actor": "discord:nurse-1", "human_confirmed": True,
        "reason": "確認済み", "project_id": 1, "expected_signal_artifact_id": 1,
    }])
    assert human_res["command_card_sweeps"] == expected


def test_view_result_actions_exclude_write_and_page_actions():
    assert notify_action_tokens.VIEW_RESULT_ACTIONS.isdisjoint(
        notify_action_tokens.WRITE_ACTIONS)
    assert "page" not in notify_action_tokens.VIEW_RESULT_ACTIONS
    assert "prev" not in notify_action_tokens.VIEW_RESULT_ACTIONS
    assert "next" not in notify_action_tokens.VIEW_RESULT_ACTIONS
