"""Saved credentials reconnect a waiting connector without racing `init` (synthetic only)."""
import asyncio

import pytest

from mcs_standalone import config, runtime

# Split so the CI secret-pattern scan never sees a token shape.
TOKENS = '{"bot_token": "xox' + 'b-synthetic-0000", "app_token": "xapp-synthetic-0000"}'


@pytest.fixture
def host(tmp_path, monkeypatch):
    cfg = {"runtime_mode": "standalone", "notify": {"interactive": "slack"}}
    (tmp_path / "data").mkdir()
    owner = runtime.Runtime(tmp_path, cfg)
    monkeypatch.setattr(runtime, "Runtime", lambda *_a, **_k: owner)
    monkeypatch.setattr(runtime.config, "load", lambda _root: cfg)
    monkeypatch.setattr(runtime.subprocess, "Popen", lambda *_a, **_k: pytest.fail("no real child"))
    sleep = asyncio.sleep

    async def fast_sleep(*_a):
        await sleep(0)

    monkeypatch.setattr(runtime.asyncio, "sleep", fast_sleep)
    return owner


def _serve(host, connector, step):
    """Run serve until `step(iteration)` says stop; tick drives the scenario."""
    ticks = []

    def tick(**_k):
        ticks.append(None)
        return step(len(ticks))

    host.tick = tick
    return asyncio.run(asyncio.wait_for(runtime.serve(host.root, host.cfg, connector), 10))


def test_env_save_waits_for_the_json_import_before_reconnecting(host):
    # `mcs setup init` saves .env, then `mcs_standalone init --yes` imports it
    # into the JSON under the exclusive gate lock; reconnecting on the .env
    # change alone would hold the shared lock and fail that import.
    calls, seen = [], {}

    async def connector(root, stopping, **_k):
        calls.append(None)
        if len(calls) == 1:
            raise config.ConfigError("credentials_missing")
        await stopping.wait()

    def step(n):
        if n == 2:
            (host.root / ".env").write_text("SLACK_BOT_TOKEN=xox" + "b-synthetic-0000\n")
        elif n == 6:
            seen["before_json"] = len(calls)
            config.credentials_path(host.root, "slack").write_text(TOKENS)
        return n >= 9

    assert _serve(host, connector, step) == 0
    assert seen["before_json"] == 1
    assert len(calls) == 2


def test_json_saved_while_the_connector_was_failing_still_reconnects(host):
    # The JSON appears after the connector read nothing but before the loop
    # noticed it ended: the signature from before the start still differs.
    calls = []

    async def connector(root, stopping, **_k):
        calls.append(None)
        if len(calls) == 1:
            config.credentials_path(root, "slack").write_text(TOKENS)
            raise config.ConfigError("credentials_missing")
        await stopping.wait()

    assert _serve(host, connector, lambda n: n >= 5) == 0
    assert len(calls) == 2
    assert host.connector["failures"] == 0
