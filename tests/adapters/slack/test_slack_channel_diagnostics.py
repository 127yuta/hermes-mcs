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


def test_channel_name_targets_are_excluded_from_flags_and_warned_without_leaking_name(tmp_path):
    import notify_spool
    import setup_check_warnings
    from adapters.common import paths as adapter_paths

    data_root = tmp_path / "data"
    notify_spool.ensure_dirs(str(data_root))
    secret_name = "#synthetic-private-room"
    cfg = {
        "notify_target": f"slack:{secret_name}",
        "notify_system_target": "slack:C0SYSTEM99",
    }
    assert notify_spool.publish_flags(cfg, str(data_root))
    raw_flags = (data_root / "flags" / "notify.json").read_bytes()
    assert secret_name.encode() not in raw_flags
    flags = adapter_paths.read_flags(str(data_root))
    assert flags["slack_diagnostic_channels"] == ["C0SYSTEM99"]
    warnings = setup_check_warnings._slack_channel_warnings(cfg, home=tmp_path)
    joined = "\n".join(warnings)
    assert secret_name not in joined
    assert "チャンネル名で指定されている" in joined
    assert "C0SYSTEM99" in joined


def test_text_only_hermes_factory_classifies_slack_channels_without_card_worker(tmp_path):
    import notify_spool
    import setup_check_warnings
    from hermes_plugin import card_workers

    data_root = tmp_path / "data"
    notify_spool.ensure_dirs(str(data_root))
    cfg = {
        "notify_target": "slack:C0TEXT0001",
        "notify_system_target": "slack:C0SYSTEM99",
        "periodic_summary": {"enabled": True, "target": "slack:C0SUMMARY99"},
        "notify": {"interactive": "off"},
    }
    assert notify_spool.publish_flags(cfg, str(data_root))

    client = FakeClient()

    async def info(**_kwargs):
        return {"ok": True, "channel": {"is_private": True}}

    client.conversations_info = info
    spawned = []
    config_map = {
        "slack_adapter_enabled": False,
        "data_root": str(data_root),
        "slack_team_id": SCOPE["team_id"],
        "slack_profile": SCOPE["profile"],
    }

    class FakeCtx:
        profile_name = SCOPE["profile"]

        def get_config(self, key, default=None):
            return config_map.get(key, default)

        def spawn_task(self, coro, name=None):
            spawned.append((name, coro))

            class _DoneTask:
                def done(self):
                    return True

                def cancelled(self):
                    return False

                def exception(self):
                    return None

                def add_done_callback(self, _cb):
                    return None

                def cancel(self):
                    return None

            return _DoneTask()

    adapter = SimpleNamespace(
        _owner_profile=SCOPE["profile"],
        _team_clients={SCOPE["team_id"]: client},
        _get_client=lambda _tok, team_id=None: client if team_id == SCOPE["team_id"] else None,
    )
    owner = card_workers.make_slack_factory(FakeCtx())(SimpleNamespace(client=client), adapter)
    assert owner is not None and owner.supervisor is None
    assert len(spawned) == 1 and spawned[0][0] == "mcs-slack-channel-diagnostics"
    asyncio.run(spawned[0][1])
    assert setup_check_warnings._slack_channel_warnings(cfg, home=tmp_path) == []


def test_parallel_kind_updates_keep_other_observations(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from adapters.slack.channel_kind_store import write_channel_kinds

    ids = {f"C_TEST_{i}" for i in range(12)}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda cid: write_channel_kinds(str(tmp_path), {cid: "private"}), ids))
    path = tmp_path / "slack_state" / "channel_kinds.json"
    before = json.loads(path.read_bytes())["channels"]
    assert set(before) == ids
    assert path.stat().st_mode & 0o777 == 0o600
    write_channel_kinds(str(tmp_path), {"C_TEST_0": "public"}, configured={"C_TEST_0", "C_TEST_1"})
    after = json.loads(path.read_bytes())["channels"]
    assert set(after) == {"C_TEST_0", "C_TEST_1"}
    assert after["C_TEST_1"] == before["C_TEST_1"]


def test_failed_workspace_bind_does_not_probe_channels(tmp_path):
    client = FakeClient(team="T_OTHER")
    lookups = []

    async def info(channel):
        lookups.append(channel)

    client.conversations_info = info
    adapter = SlackCardAdapter(SimpleNamespace(client=client), team_id=SCOPE["team_id"],
                               application_id=SCOPE["application_id"], channel_id=SCOPE["channel_id"],
                               profile=SCOPE["profile"], root=str(tmp_path), settings=dict(SCOPE))
    assert not asyncio.run(adapter.bind())
    assert not lookups
    assert not (tmp_path / "slack_state").exists()


def test_standalone_recovers_only_failed_routes_and_adds_hold(tmp_path, monkeypatch):
    from adapters.slack import delivery

    root = str(tmp_path)
    main = SCOPE["channel_id"]
    settings = {**SCOPE, "runtime_mode": "standalone", "data_root": root,
                "diagnostic_channel_ids": {main, "C_SYSTEM"}}
    client = FakeClient()
    lookups = []
    delays = []

    async def info(channel):
        lookups.append(channel)
        if channel == main and lookups.count(main) == 1:
            raise TimeoutError
        return {"ok": True, "channel": {"is_private": True, "is_ext_shared": channel == main}}

    async def advance(delay):
        delays.append(delay)
        path = tmp_path / "slack_state" / "channel_kinds.json"
        record = json.loads(path.read_bytes())
        record["channels"][main]["observed_at"] -= delay
        path.write_text(json.dumps(record))

    client.conversations_info = info
    adapter = SlackCardAdapter(SimpleNamespace(client=client), team_id=SCOPE["team_id"],
                               application_id=SCOPE["application_id"], channel_id=main,
                               profile=SCOPE["profile"], root=root, settings=settings)
    assert asyncio.run(adapter.bind())
    assert not adapter.channel_hold(main)
    assert lookups == [main]  # extra diagnostics cannot delay the initial bind
    monkeypatch.setattr(delivery.asyncio, "sleep", advance)
    asyncio.run(adapter.recover_channel_kinds(lambda: True))
    assert lookups.count(main) == 2 and lookups.count("C_SYSTEM") == 1
    assert adapter.channel_hold(main)
    assert len(delays) <= 3
    assert not any(op == "create" for op, _ in client.calls)


def test_failed_lookup_keeps_concurrent_hold_even_if_other_write_fails(tmp_path, monkeypatch):
    from adapters.slack import channel_kind_store
    from adapters.slack.channel_kind import classify_channels

    root = str(tmp_path)
    main = SCOPE["channel_id"]

    def fail_write(*_args, **_kwargs):
        raise OSError

    async def info(channel):
        if channel == main:
            channel_kind_store.write_channel_kinds(root, {main: "external_shared"})
            monkeypatch.setattr(channel_kind_store, "atomic_write", fail_write)
            raise TimeoutError
        return {"ok": True, "channel": {"is_private": True}}

    client = SimpleNamespace(conversations_info=info)
    assert asyncio.run(classify_channels(client, root, [main, "C_SYSTEM"])) == {
        main: "external_shared", "C_SYSTEM": "private"}


def test_clock_step_and_a_writer_lock_error_do_not_lift_a_known_slack_hold(tmp_path, monkeypatch):
    from adapters.slack import channel_kind_store
    from adapters.slack.channel_kind import classify_channels
    import safe_io

    root = str(tmp_path)
    main = SCOPE["channel_id"]
    channel_kind_store.write_channel_kinds(root, {main: "external_shared", "C_SYSTEM": "private"})
    monkeypatch.setattr(channel_kind_store, "time", SimpleNamespace(time=lambda: 1000.0))
    with channel_kind_store.pending_channels(root, {main, "C_SYSTEM"}) as (pending, kinds):
        assert pending == ["C_SYSTEM"] and kinds == {main: "external_shared"}
    channel_kind_store.write_channel_kinds(root, {"C_SYSTEM": "private"})

    def read_only(*args, **kwargs):
        raise OSError

    with monkeypatch.context() as failure:
        failure.setattr(safe_io, "open_lock_file", read_only)
        assert asyncio.run(classify_channels(None, root, [main])) == {main: "external_shared"}
    # A verified fresh bind may clear a hold after a clock adjustment.
    channel_kind_store.write_channel_kinds(root, {main: "private"}, started=999)
    assert channel_kind_store.known_holds(root, [main]) == set()
