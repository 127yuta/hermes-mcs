"""Synthetic tests for Slack slash-command ephemeral scope denials and snapshot readiness."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from adapters.common import commands, dispatch as command_dispatch
from slack_actions_testkit import SCOPE, ack, fixture


def _enable_live_route(actions, dirs, epoch: int = 7) -> Path:
    actions._settings["snapshot"] = "/synthetic/snap.db"
    actions._settings["route_epoch"] = epoch
    flag_path = Path(dirs["flags"], "notify.json")
    flag_path.write_text(
        json.dumps({"interactive": True, "transport": "slack", "route_epoch": epoch}),
        encoding="utf-8",
    )
    return flag_path


def test_slash_commands_explain_user_and_channel_denials_ephemerally(tmp_path, monkeypatch):
    from adapters.common import summary

    calls = []
    monkeypatch.setattr(summary, "answer_recorded", lambda *a, **kw: calls.append(("summary", a, kw)))
    monkeypatch.setattr(commands, "answer", lambda *a, **kw: calls.append(("mcs", a, kw)))

    async def scenario():
        actions, app, _reg, dirs = fixture(tmp_path)
        _enable_live_route(actions, dirs)
        base = {
            "team_id": SCOPE["team_id"],
            "api_app_id": SCOPE["application_id"],
            "user_id": "U_OPERATOR",
            "channel_id": SCOPE["channel_id"],
            "text": "",
        }

        await actions._summary(ack, {**base, "user_id": "U_UNLISTED"})
        assert (
            app.client.messages[-1]["user"],
            app.client.messages[-1]["channel"],
            app.client.messages[-1]["text"],
        ) == ("U_UNLISTED", SCOPE["channel_id"], "権限がありません。")

        await actions._summary(ack, {**base, "channel_id": "C_MCSLOG"})
        assert (
            app.client.messages[-1]["user"],
            app.client.messages[-1]["channel"],
            app.client.messages[-1]["text"],
        ) == ("U_OPERATOR", "C_MCSLOG", "このコマンドは患者通知用の指定チャンネルでのみ実行できます。")

        await actions._command(ack, {**base, "user_id": "U_UNLISTED", "text": '{"op":"status"}'})
        msg = app.client.messages[-1]
        assert (msg["user"], msg["channel"]) == ("U_UNLISTED", SCOPE["channel_id"])
        assert json.loads(msg["text"]) == {"ok": False, "error": "user_not_allowed"}

        await actions._command(ack, {**base, "channel_id": "C_MCSLOG", "text": '{"op":"status"}'})
        msg = app.client.messages[-1]
        assert (msg["user"], msg["channel"]) == ("U_OPERATOR", "C_MCSLOG")
        assert json.loads(msg["text"]) == {"ok": False, "error": "chat_not_allowed"}

        assert calls == []

    asyncio.run(scenario())


def test_slash_commands_stay_silent_for_unverified_origins_bots_or_closed_authority(tmp_path):
    async def scenario():
        actions, app, _reg, dirs = fixture(tmp_path)
        flag_path = _enable_live_route(actions, dirs)
        base = {
            "team_id": SCOPE["team_id"],
            "api_app_id": SCOPE["application_id"],
            "user_id": "U_OPERATOR",
            "channel_id": SCOPE["channel_id"],
            "text": '{"op":"status"}',
        }
        silent_payloads = [
            {**base, "user_id": "U_UNLISTED", "channel_id": "C_MCSLOG"},
            {**base, "team_id": "T_FOREIGN"},
            {**base, "api_app_id": "A_FOREIGN"},
            {**base, "bot_id": "B_SYNTHETIC"},
            {**base, "channel_id": ""},
            {k: v for k, v in base.items() if k != "channel_id"},
            {**base, "user_id": ""},
            {k: v for k, v in base.items() if k != "user_id"},
        ]
        for payload in silent_payloads:
            await actions._summary(ack, payload)
            await actions._command(ack, payload)
        assert app.client.messages == []

        flag_path.write_text(
            json.dumps({"interactive": False, "transport": "slack", "route_epoch": 7}),
            encoding="utf-8",
        )
        await actions._summary(ack, {**base, "user_id": "U_UNLISTED"})
        await actions._command(ack, {**base, "channel_id": "C_MCSLOG"})
        assert app.client.messages == []

    asyncio.run(scenario())


def test_slash_denial_swallows_ephemeral_transport_errors(tmp_path, monkeypatch):
    async def scenario():
        actions, _app, _reg, dirs = fixture(tmp_path)
        _enable_live_route(actions, dirs)

        async def broken_post(**_kwargs):
            raise RuntimeError("channel_not_found")

        monkeypatch.setattr(
            actions, "_client", lambda: SimpleNamespace(chat_postEphemeral=broken_post)
        )
        body = {
            "team_id": SCOPE["team_id"],
            "api_app_id": SCOPE["application_id"],
            "user_id": "U_OPERATOR",
            "channel_id": "D_DM_SYNTHETIC",
            "text": "",
        }
        await actions._summary(ack, body)
        await actions._command(ack, {**body, "text": '{"op":"status"}'})

    asyncio.run(scenario())


def _native_context():
    return {
        "platform": "slack",
        "authorized": True,
        "internal": False,
        "is_bot": False,
        "via_upstream_relay": False,
        "native_input": True,
        "user_id": "U_OPERATOR",
        "chat_id": "C_SYNTHETIC",
        "scope_id": "T_SYNTHETIC",
        "profile": "cco",
        "message_id": "1790000000.000001",
    }


def _plugin_settings(tmp_path: Path, *, auto: bool = False) -> dict:
    return {
        "slack_adapter_enabled": True,
        "slack_team_id": "T_SYNTHETIC",
        "slack_application_id": "A_SYNTHETIC",
        "slack_channel_id": "C_SYNTHETIC",
        "slack_allowed_user_ids": ["U_OPERATOR"],
        "slack_profile": "cco",
        "project_ids": [] if auto else [1],
        "project_ids_auto": auto,
        "snapshot": str(tmp_path / "snapshots" / "ledger-snapshot.db"),
        "inbox": str(tmp_path / "cmd"),
        "data_root": str(tmp_path),
    }


def test_dispatch_reports_snapshot_not_ready_when_absent_and_operation_failed_when_corrupt(
    tmp_path,
):
    (tmp_path / "cmd").mkdir()
    handler = command_dispatch.make_handler(lambda: _plugin_settings(tmp_path, auto=False))
    auto_handler = command_dispatch.make_handler(lambda: _plugin_settings(tmp_path, auto=True))
    ctx = _native_context()

    commands_to_check = [
        {"op": "status", "project_id": 1},
        {"op": "status"},
        {"op": "read", "kind": "timeline", "project_id": 1},
        {
            "op": "read",
            "kind": "notification_receipt",
            "command_id": "00000000-0000-0000-0000-000000000001",
        },
        {
            "op": "request",
            "phase": "preview",
            "action": "create",
            "project_id": 1,
            "source_message_id": 1,
            "title": "合成の依頼確認",
            "reason": "合成の確認理由",
        },
    ]
    for payload in commands_to_check:
        assert json.loads(handler(json.dumps(payload), command_context=ctx)) == {
            "ok": False,
            "error": "snapshot_not_ready",
        }
        assert json.loads(auto_handler(json.dumps(payload), command_context=ctx)) == {
            "ok": False,
            "error": "snapshot_not_ready",
        }

    snap_dir = tmp_path / "snapshots"
    snap_dir.mkdir()
    snap_path = snap_dir / "ledger-snapshot.db"
    snap_path.symlink_to(tmp_path / "missing-target.db")
    assert json.loads(
        handler(json.dumps({"op": "status", "project_id": 1}), command_context=ctx)
    ) == {"ok": False, "error": "operation_failed"}

    snap_path.unlink()
    snap_path.write_bytes(b"not-a-sqlite-database")
    assert json.loads(
        handler(json.dumps({"op": "status", "project_id": 1}), command_context=ctx)
    ) == {"ok": False, "error": "operation_failed"}
