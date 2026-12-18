"""Synthetic regressions for Discord, LINE WORKS, and Care Board backend audit fixes."""
import asyncio
import io
import sqlite3
from types import SimpleNamespace

from adapters.discord import actions as discord_actions
from adapters.lineworks import actions as lw_actions
import homecare_store
import local_chat_files
import local_chat_homecare


def test_discord_followup_authorized_accepts_non_primary_route_channel():
    settings = {
        "application_id": "app-1",
        "profile": "prof-1",
        "guild_id": "guild-1",
        "channel_id": "chan-main",
        "project_ids": [1],
        "allowed_user_ids": ["u1"],
        "allowed_chat_ids": ["chan-main", "chan-route2"],
        "routes": [
            {"transport": "discord", "profile": "prof-1", "application_id": "app-1",
             "guild_id": "guild-1", "channel_id": "chan-main"},
            {"transport": "discord", "profile": "prof-1", "application_id": "app-1",
             "guild_id": "guild-1", "channel_id": "chan-route2"},
        ],
    }
    act = discord_actions.Actions(
        bot=SimpleNamespace(), settings=settings, root="/tmp/nonexistent-mcs",
        reg=SimpleNamespace(), log=lambda *a, **kw: None,
    )
    ok_record = {
        "actor": "discord:u1",
        "application_id": "app-1",
        "project_ids": [1],
        "origin": {"application_id": "app-1", "guild_id": "guild-1",
                   "profile": "prof-1", "channel_id": "chan-route2"},
    }
    bad_record = {
        **ok_record,
        "origin": {**ok_record["origin"], "channel_id": "chan-unknown"},
    }
    assert act._followup_authorized(ok_record) is True
    assert act._followup_authorized(bad_record) is False


def test_discord_on_confirm_passes_parent_channel_not_thread_id_to_interactive():
    checked_channels = []
    settings = {
        "application_id": "app-1",
        "profile": "prof-1",
        "guild_id": "guild-1",
        "channel_id": "chan-main",
        "project_ids": [1],
        "allowed_user_ids": ["u1"],
        "allowed_chat_ids": ["chan-main", "chan-route2"],
        "routes": [
            {"transport": "discord", "profile": "prof-1", "application_id": "app-1",
             "guild_id": "guild-1", "channel_id": "chan-main"},
            {"transport": "discord", "profile": "prof-1", "application_id": "app-1",
             "guild_id": "guild-1", "channel_id": "chan-route2"},
        ],
    }

    class FakeReg:
        def confirm(self, cid):
            return {
                "actor": "discord:u1",
                "origin": {"application_id": "app-1", "guild_id": "guild-1",
                           "profile": "prof-1", "channel_id": "chan-route2",
                           "thread_id": "thread-999"},
                "payload": {"project_id": 1, "cmd": "mark_read", "command_id": "c1"},
            }

        def take_confirm(self, cid, is_cancel, *, allowed):
            return "denied"

    act = discord_actions.Actions(
        bot=SimpleNamespace(), settings=settings, root="/tmp/nonexistent-mcs",
        reg=FakeReg(), log=lambda *a, **kw: None,
    )

    async def fake_interactive(channel_id=None):
        checked_channels.append(channel_id)
        return False

    async def fake_ephemeral(interaction, msg):
        return None

    act._interactive = fake_interactive
    act._ephemeral = fake_ephemeral
    interaction = SimpleNamespace(
        application_id="app-1",
        guild_id="guild-1",
        channel_id="thread-999",
        channel=SimpleNamespace(parent_id="chan-route2"),
        user=SimpleNamespace(id="u1", roles=[]),
        message=SimpleNamespace(id="m1"),
    )
    asyncio.run(act._on_confirm(interaction, "confirm-1"))
    assert checked_channels == ["chan-route2"]


def test_lineworks_deliver_followup_splits_navigation_over_10_buttons(monkeypatch):
    sent = []

    class FakeReg:
        def modal(self, _k):
            return None

        def put_tokens(self, _tokens, durable=True):
            return None

    act = lw_actions.Actions(
        settings={"project_ids": [1]},
        dirs={"cmd_int": "/tmp", "cmd_results": "/tmp"},
        reg=FakeReg(),
        sender=SimpleNamespace(),
        log=lambda *a, **kw: None,
    )

    async def fake_say(user, body, actions=None):
        sent.append((body, actions))

    act._say = fake_say
    monkeypatch.setattr(lw_actions.text, "view_answer", lambda *a, **kw: [("合成ビュー本文", [])])
    nav = [{"label": f"ボタン{i}", "token": f"t{i}"} for i in range(13)]
    result = {"outcome": "applied", "navigation": nav, "token_ctx": {}}
    rec = {"kind": "view", "actor": "lw:u1", "origin": {"channel_id": "c1", "route_epoch": 1}}
    asyncio.run(act._deliver_followup("u1", rec, result))
    action_chunks = [acts for _, acts in sent if acts is not None]
    assert [len(chunk) for chunk in action_chunks] == [10, 3]


def test_careboard_upload_and_enroll_return_503_when_homecare_connect_fails(monkeypatch):
    def boom(*a, **kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(homecare_store, "connect", boom)

    errors = []

    class FakeHandler:
        headers = {"Content-Length": "4"}
        rfile = io.BytesIO(b"data")
        user = {"staff_id": "s1"}
        login = "user@example.invalid"
        server = SimpleNamespace(
            tailnet_host="tailnet.invalid",
            homecare="/tmp/hc.db",
            homecare_registry=SimpleNamespace(modules=()),
        )

        def _csrf_ok(self, content_type):
            return True

        def _error(self, status, code):
            errors.append((status, code))

    local_chat_files.upload(FakeHandler(), "patient=1&kind=photo&title=t&taken_on=2026-04-01")
    local_chat_homecare.enroll(FakeHandler(), {"token": "tok-1"})
    assert errors == [(503, "storage_unavailable"), (503, "storage_unavailable")]
