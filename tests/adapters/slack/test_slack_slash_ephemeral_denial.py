"""Synthetic tests for Slack slash-command scope denials (ack body) and snapshot readiness."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from adapters.common import commands, dispatch as command_dispatch
from plugin_testkit import _Context, _context
from slack_actions_testkit import SCOPE, fixture


class _Ack:
    """Records every slash ack; the refusal text rides the ack body."""

    def __init__(self):
        self.calls = []

    async def __call__(self, text=None, *, response_type=None):
        # A refusal is shown to the caller only, never to the channel.
        assert (text is None) == (response_type is None)
        assert response_type in (None, "ephemeral")
        self.calls.append(text)

    @property
    def text(self):
        assert self.calls and len(self.calls) == 1
        return self.calls[0]


async def _refusal(handler, body):
    acked = _Ack()
    await handler(acked, body)
    return acked.text


def _enable_live_route(actions, dirs, epoch: int = 7) -> Path:
    actions._settings["snapshot"] = "/synthetic/snap.db"
    actions._settings["route_epoch"] = epoch
    flag_path = Path(dirs["flags"], "notify.json")
    flag_path.write_text(
        json.dumps({"interactive": True, "transport": "slack", "route_epoch": epoch}),
        encoding="utf-8",
    )
    return flag_path


def test_slash_commands_explain_user_and_channel_denials_in_the_ack(tmp_path, monkeypatch):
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

        assert await _refusal(actions._summary, {**base, "user_id": "U_UNLISTED"}) == "権限がありません。"
        assert await _refusal(actions._summary, {**base, "channel_id": "C_MCSLOG"}) == (
            "このコマンドは患者通知用の指定チャンネルでのみ実行できます。")
        text = await _refusal(
            actions._command, {**base, "user_id": "U_UNLISTED", "text": '{"op":"status"}'})
        assert json.loads(text) == {"ok": False, "error": "user_not_allowed"}
        text = await _refusal(
            actions._command, {**base, "channel_id": "C_MCSLOG", "text": '{"op":"status"}'})
        assert json.loads(text) == {"ok": False, "error": "chat_not_allowed"}

        # The refusal is only in the ack: nothing is posted and no command ran.
        assert app.client.messages == []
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
            for handler in (actions._summary, actions._command):
                assert await _refusal(handler, payload) is None
        assert app.client.messages == []

        flag_path.write_text(
            json.dumps({"interactive": False, "transport": "slack", "route_epoch": 7}),
            encoding="utf-8",
        )
        assert await _refusal(actions._summary, {**base, "user_id": "U_UNLISTED"}) is None
        assert await _refusal(actions._command, {**base, "channel_id": "C_MCSLOG"}) is None
        assert app.client.messages == []

    asyncio.run(scenario())


def test_slash_denial_reaches_the_caller_where_the_app_cannot_post(tmp_path, monkeypatch):
    """A private channel or DM the app has not joined refuses chat.postEphemeral;
    the refusal must still reach the caller through the ack body."""
    async def scenario():
        actions, _app, _reg, dirs = fixture(tmp_path)
        _enable_live_route(actions, dirs)
        posts = []

        async def not_in_channel(**kwargs):
            posts.append(kwargs)
            raise RuntimeError("channel_not_found")

        monkeypatch.setattr(
            actions, "_client", lambda: SimpleNamespace(chat_postEphemeral=not_in_channel)
        )
        body = {
            "team_id": SCOPE["team_id"],
            "api_app_id": SCOPE["application_id"],
            "user_id": "U_OPERATOR",
            "channel_id": "D_DM_SYNTHETIC",
            "text": "",
        }
        assert await _refusal(actions._summary, body) == (
            "このコマンドは患者通知用の指定チャンネルでのみ実行できます。")
        text = await _refusal(actions._command, {**body, "text": '{"op":"status"}'})
        assert json.loads(text) == {"ok": False, "error": "chat_not_allowed"}
        assert posts == []

    asyncio.run(scenario())


def _plugin_settings(tmp_path: Path, *, auto: bool = False) -> dict:
    return {
        "snapshot": str(tmp_path / "snapshots" / "ledger-snapshot.db"),
        "inbox": str(tmp_path / "cmd"),
        "allowed_user_ids": ["user-1"],
        "allowed_chat_ids": ["chat-1"],
        "project_ids": [] if auto else [1],
        "project_ids_auto": auto,
    }


def test_dispatch_reports_snapshot_not_ready_when_absent_and_operation_failed_when_corrupt(
    tmp_path,
):
    (tmp_path / "cmd").mkdir()
    handler = command_dispatch.make_handler(
        _Context(_plugin_settings(tmp_path, auto=False)).get_config)
    auto_handler = command_dispatch.make_handler(
        _Context(_plugin_settings(tmp_path, auto=True)).get_config)
    ctx = _context()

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
