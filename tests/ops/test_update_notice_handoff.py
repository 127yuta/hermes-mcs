"""Update notices are handed off before a Hermes gateway restart."""
import json
import sys
from types import SimpleNamespace

import ledger as ledger_mod
import mcs_util
import notify_flush
import notify_sender
import update_services


def _notice_db(tmp_path):
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    eid = db.outbox_add("update_notice", None, {
        "text": "[MCS] 更新を適用しました: v9.9.9",
        "notice_code": "applied", "tag": "v9.9.9"})
    db.db.close()
    return eid


def _patch_sender(monkeypatch, result, calls):
    monkeypatch.setattr(notify_flush, "_config", lambda: {"notify_system_target": "slack:#ops"})
    # flush gates text sends on the hermes executable existing; the send itself is
    # stubbed, so point the probe at the running interpreter (CI has no hermes install)
    monkeypatch.setattr(mcs_util, "hermes_exe", lambda *args, **kwargs: sys.executable)
    monkeypatch.setattr(notify_sender, "target", lambda *args: "slack:#ops")
    monkeypatch.setattr(notify_sender, "send_argv", lambda *args, kind=None: ["hermes", "send"])
    monkeypatch.setattr(notify_flush, "_format_event", lambda led, ev: ("synthetic update", []))

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return result

    monkeypatch.setattr(notify_sender.subprocess, "run", run)


def _restart(monkeypatch, tmp_path, cfg=None, handoff=True):
    monkeypatch.setattr(update_services, "LEDGER", str(tmp_path / "ledger.db"))
    restarts = []
    monkeypatch.setattr(update_services, "_request_gateway_restart",
                        lambda *args: restarts.append(args) or True)
    update_services.restart_gateway(cfg or {}, notice_handoff=handoff)
    return restarts


def test_update_notice_is_accepted_before_restart_request(tmp_path, monkeypatch):
    eid = _notice_db(tmp_path)
    calls = []
    _patch_sender(monkeypatch, SimpleNamespace(returncode=0, stdout="", stderr=""), calls)

    restarts = _restart(monkeypatch, tmp_path)

    assert len(calls) == len(restarts) == 1
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    row = db.db.execute("SELECT state,attempts,progress FROM notify_outbox WHERE event_id=?", (eid,)).fetchone()
    assert row["state"] == "accepted" and row["attempts"] == 1
    db.db.close()


def test_uncertain_update_notice_is_held_once_and_restart_continues(tmp_path, monkeypatch):
    eid = _notice_db(tmp_path)
    calls = []
    _patch_sender(monkeypatch, SimpleNamespace(returncode=1, stdout="", stderr="lost"), calls)

    restarts = _restart(monkeypatch, tmp_path)

    assert len(calls) == len(restarts) == 1
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    row = db.db.execute("SELECT state,attempts,progress FROM notify_outbox WHERE event_id=?", (eid,)).fetchone()
    progress = json.loads(row["progress"])
    assert row["state"] == "failed" and row["attempts"] == 0
    assert progress["hold_reason"] == "send_outcome_unknown"
    db.db.close()


def test_pre_send_failure_keeps_bounded_retry_receipt(tmp_path, monkeypatch):
    eid = _notice_db(tmp_path)
    calls = []

    def refused(*args, **kwargs):
        calls.append((args, kwargs))
        raise OSError("cannot start")

    monkeypatch.setattr(notify_flush, "_config", lambda: {"notify_system_target": "slack:#ops"})
    monkeypatch.setattr(mcs_util, "hermes_exe", lambda *args, **kwargs: sys.executable)
    monkeypatch.setattr(notify_sender, "target", lambda *args: "slack:#ops")
    monkeypatch.setattr(notify_sender, "send_argv", lambda *args, kind=None: ["hermes", "send"])
    monkeypatch.setattr(notify_flush, "_format_event", lambda led, ev: ("synthetic update", []))
    monkeypatch.setattr(notify_sender.subprocess, "run", refused)

    restarts = _restart(monkeypatch, tmp_path)

    assert len(calls) == len(restarts) == 1
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    row = db.db.execute("SELECT state,attempts,next_try,progress FROM notify_outbox WHERE event_id=?", (eid,)).fetchone()
    progress = json.loads(row["progress"])
    assert row["state"] == "failed" and row["attempts"] == 1 and row["next_try"] is not None
    assert progress["sending"] is None and progress["next"] == 0
    db.db.close()


def test_update_restart_hands_off_without_any_marker(tmp_path, monkeypatch):
    """Production ordering: the marker is already gone mid-post-merge, so the
    handoff must not depend on it — the restart stub must see the notice sent."""
    eid = _notice_db(tmp_path)
    calls = []
    _patch_sender(monkeypatch, SimpleNamespace(returncode=0, stdout="", stderr=""), calls)
    assert not (tmp_path / "update_in_progress.marker").exists()

    monkeypatch.setattr(update_services, "LEDGER", str(tmp_path / "ledger.db"))
    states_at_restart = []

    def restart_request(*args):
        db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
        row = db.db.execute("SELECT state FROM notify_outbox WHERE event_id=?", (eid,)).fetchone()
        states_at_restart.append(row["state"])
        db.db.close()
        return True

    monkeypatch.setattr(update_services, "_request_gateway_restart", restart_request)
    update_services.restart_gateway({}, notice_handoff=True)

    assert len(calls) == 1
    assert states_at_restart == ["accepted"]


def test_settings_like_restart_does_not_hand_off(tmp_path, monkeypatch):
    eid = _notice_db(tmp_path)
    calls = []
    _patch_sender(monkeypatch, SimpleNamespace(returncode=0, stdout="", stderr=""), calls)

    restarts = _restart(monkeypatch, tmp_path, handoff=False)

    assert calls == [] and len(restarts) == 1
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    row = db.db.execute("SELECT state,attempts FROM notify_outbox WHERE event_id=?", (eid,)).fetchone()
    assert row["state"] == "pending" and row["attempts"] == 0
    db.db.close()


def test_lineworks_target_is_not_handed_off(tmp_path, monkeypatch):
    eid = _notice_db(tmp_path)
    calls = []
    _patch_sender(monkeypatch, SimpleNamespace(returncode=0, stdout="", stderr=""), calls)
    monkeypatch.setattr(notify_sender, "target", lambda *args: "lineworks:room-ops")

    restarts = _restart(monkeypatch, tmp_path)

    assert calls == [] and len(restarts) == 1
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    row = db.db.execute("SELECT state,attempts FROM notify_outbox WHERE event_id=?", (eid,)).fetchone()
    assert row["state"] == "pending" and row["attempts"] == 0
    db.db.close()


def test_completion_notice_is_not_crowded_out_by_a_stale_backlog(tmp_path, monkeypatch):
    """A deep backlog must not push the fresh completion notice out of the
    handoff window: the kinds batch is newest-first, so the notice enqueued
    last is both inside the limit and sent before older rows."""
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    stale = [db.outbox_add("update_notice", None, {
        "text": f"[MCS] 古い更新通知 {i}", "notice_code": "applied", "tag": "v0.0.1"})
        for i in range(25)]
    completion = db.outbox_add("update_notice", None, {
        "text": "[MCS] 更新を適用しました: v9.9.9",
        "notice_code": "applied", "tag": "v9.9.9"})
    assert completion == max(stale) + 1
    db.db.close()
    calls = []
    _patch_sender(monkeypatch, SimpleNamespace(returncode=0, stdout="", stderr=""), calls)

    restarts = _restart(monkeypatch, tmp_path)

    assert len(restarts) == 1
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    row = db.db.execute("SELECT state FROM notify_outbox WHERE event_id=?", (completion,)).fetchone()
    assert row["state"] == "accepted"
    remaining = db.db.execute(
        "SELECT COUNT(*) AS n FROM notify_outbox WHERE state IN ('pending','failed')").fetchone()["n"]
    assert remaining > 0  # the backlog drains post-restart, never blocking the restart
    db.db.close()


def test_unreadable_schema_version_is_not_handed_off(tmp_path, monkeypatch):
    # database_version は sqlite3.Error で None を返す。版が読めない DB を
    # 書き込みで開けば旧 schema のまま移行しかねないので、引き継ぎは行わず
    # 再起動後の tick に任せる（restart 自体は止めない）
    import restore_evidence
    eid = _notice_db(tmp_path)
    calls = []
    _patch_sender(monkeypatch, SimpleNamespace(returncode=0, stdout="", stderr=""), calls)
    monkeypatch.setattr(restore_evidence, "database_version", lambda *args: None)

    restarts = _restart(monkeypatch, tmp_path)

    assert not calls, "schema 版が読めない DB では引き継ぎ送信をしない"
    assert len(restarts) == 1, "restart は行われる"
    db = ledger_mod.Ledger(str(tmp_path / "ledger.db"))
    row = db.db.execute("SELECT state FROM notify_outbox WHERE event_id=?", (eid,)).fetchone()
    assert row["state"] == "pending"
    db.db.close()
