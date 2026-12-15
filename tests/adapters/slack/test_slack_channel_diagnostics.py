"""Slack channel-kind diagnostic records."""
import asyncio
import json
from types import SimpleNamespace

from slack_testkit import FakeClient, SCOPE
from adapters.slack.delivery import SlackCardAdapter


def _bind(tmp_path, payload):
    client = FakeClient()
    async def info(**_kwargs):
        return payload
    client.conversations_info = info
    settings = dict(SCOPE)
    adapter = SlackCardAdapter(SimpleNamespace(client=client), team_id=SCOPE["team_id"],
                               application_id=SCOPE["application_id"], channel_id=SCOPE["channel_id"],
                               profile=SCOPE["profile"], root=str(tmp_path), settings=settings)
    assert asyncio.run(adapter.bind())
    return client


def test_bind_records_channel_kind_without_channel_content(tmp_path):
    secret = "SYNTHETIC-SECRET-CHANNEL-NAME"
    _bind(tmp_path, {"ok": True, "channel": {"is_private": False, "name": secret}})
    raw = (tmp_path / "slack_state" / "channel_kinds.json").read_bytes()
    assert secret.encode() not in raw
    record = json.loads(raw)
    entry = record["channels"][SCOPE["channel_id"]]
    assert entry["kind"] == "public"
    assert isinstance(entry["observed_at"], float)
    assert set(record) == {"version", "updated_at", "channels"}


def test_bind_lookup_failure_records_unverified(tmp_path):
    class ExplodingClient(FakeClient):
        async def conversations_info(self, **_kwargs):
            raise TimeoutError("synthetic")
    client = ExplodingClient()
    adapter = SlackCardAdapter(SimpleNamespace(client=client), team_id=SCOPE["team_id"],
                               application_id=SCOPE["application_id"], channel_id=SCOPE["channel_id"],
                               profile=SCOPE["profile"], root=str(tmp_path), settings=dict(SCOPE))
    assert asyncio.run(adapter.bind())
    record = json.loads((tmp_path / "slack_state" / "channel_kinds.json").read_bytes())
    assert record["channels"][SCOPE["channel_id"]]["kind"] == "unverified"


def test_bind_classifies_diagnostic_channels_without_widening_card_routes(tmp_path):
    import notify_spool
    import setup_check_warnings
    from adapters.common import paths as adapter_paths, routes
    from hermes_plugin import card_workers

    data_root = tmp_path / "data"
    notify_spool.ensure_dirs(str(data_root))
    cfg = {
        "notify_target": f"slack:{SCOPE['channel_id']}",
        "notify_system_target": "slack:C0SYSTEM99",
        "periodic_summary": {"enabled": True, "target": "slack:C0SUMMARY99"},
        "notify": {
            "interactive": "slack",
            "slack": {
                "profile": SCOPE["profile"],
                "application_id": SCOPE["application_id"],
                "team_id": SCOPE["team_id"],
                "channel_id": SCOPE["channel_id"],
            },
        },
    }
    assert notify_spool.publish_flags(cfg, str(data_root))
    flags = adapter_paths.read_flags(str(data_root))
    assert flags["slack_diagnostic_channels"] == sorted(
        [SCOPE["channel_id"], "C0SYSTEM99", "C0SUMMARY99"]
    )
    settings = {
        "transport": "slack",
        "team_id": SCOPE["team_id"],
        "application_id": SCOPE["application_id"],
        "channel_id": SCOPE["channel_id"],
        "profile": SCOPE["profile"],
    }
    assert card_workers._attach_published_routes(settings, "slack", flags)
    assert routes.channel_ids(settings, "slack") == frozenset({SCOPE["channel_id"]})
    assert set(settings["diagnostic_channel_ids"]) == {
        SCOPE["channel_id"], "C0SYSTEM99", "C0SUMMARY99"
    }

    client = FakeClient()

    async def info(**_kwargs):
        return {"ok": True, "channel": {"is_private": True}}

    client.conversations_info = info
    adapter = SlackCardAdapter(
        SimpleNamespace(client=client),
        team_id=SCOPE["team_id"],
        application_id=SCOPE["application_id"],
        channel_id=SCOPE["channel_id"],
        profile=SCOPE["profile"],
        root=str(data_root),
        settings=settings,
    )
    assert asyncio.run(adapter.bind())
    assert setup_check_warnings._slack_channel_warnings(cfg, home=tmp_path) == []
