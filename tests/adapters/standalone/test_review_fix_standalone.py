"""Synthetic checks: run() waits only for unregistered credentials; the waiting probe takes no lock."""
from __future__ import annotations

import json

import pytest

import scheduled_jobs
from adapters.lineworks import __main__ as lineworks_main
from adapters.lineworks.client import ClientError
from adapters.lineworks.config import credentials_path as lineworks_credentials_path
from mcs_standalone import __main__ as cli
from mcs_standalone import config, credential_gate, runtime


def _lineworks_only(monkeypatch):
    monkeypatch.setattr(cli.config, "load", lambda root: {"runtime_mode": "standalone"})
    monkeypatch.setattr(scheduled_jobs, "configured_cron_jobs", lambda cfg: [])
    monkeypatch.setattr(cli.config, "interactive", lambda cfg: None)
    monkeypatch.setattr(cli.config, "text_targets", lambda cfg: [])
    monkeypatch.setattr(cli.config, "transports", lambda root: {"lineworks"})

    def invalid(root):
        raise ClientError("lineworks_credentials_invalid")

    monkeypatch.setattr(lineworks_main, "check", invalid)


def test_run_check_waits_only_for_unregistered_lineworks_credentials(tmp_path, monkeypatch):
    _lineworks_only(monkeypatch)
    assert cli.check(str(tmp_path), require_credentials=False) == 0
    with pytest.raises(config.ConfigError, match="lineworks_credentials_invalid"):
        cli.check(str(tmp_path))

    # A present but invalid file (here: readable by others) still stops startup.
    path = lineworks_credentials_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"bot_id": "synthetic"}), encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(config.ConfigError, match="lineworks_credentials_invalid"):
        cli.check(str(tmp_path), require_credentials=False)


def test_waiting_probe_sees_saved_credentials_while_init_holds_the_gate(tmp_path):
    (tmp_path / "data").mkdir(mode=0o700)
    before = runtime._credential_file(tmp_path, "slack")
    # init holds the gate exclusively while it saves; the probe must neither
    # contend for that lock nor read secrets, only notice the file appearing.
    with credential_gate._reader(tmp_path, exclusive=True):
        assert runtime._credential_file(tmp_path, "slack") == before
        path = config.credentials_path(tmp_path, "slack")
        path.write_text("{}", encoding="utf-8")
        path.chmod(0o600)
        assert runtime._credential_file(tmp_path, "slack") != before
    assert runtime._credential_file(tmp_path, "lineworks") is None


def test_lineworks_child_waits_uncounted_for_init_then_starts_next_tick(tmp_path, monkeypatch):
    # First day: the host runs before `lineworks_adapter init`. The child must
    # not crash-loop into the 30 min backoff (and the failing-child alert);
    # it starts on the first tick after the credentials file appears.
    (tmp_path / "data").mkdir(mode=0o700)
    launched = []

    class Child:
        def __init__(self, argv, **kw):
            self.pid = 2000 + len(launched)
            launched.append(argv)

        def poll(self):
            return None

    monkeypatch.setattr(runtime.subprocess, "Popen", Child)
    host = runtime.Runtime(tmp_path, {"runtime_mode": "standalone",
                                      "notify": {"interactive": "lineworks"}})
    assert "lineworks" in host.argv
    now = 1_790_000_000.0
    host.tick(now)
    assert "lineworks" not in host.children and "lineworks" not in host.exits
    # A backoff left from an earlier failure does not delay the registered start.
    host.retry_at["lineworks"] = now + runtime.BACKOFF_CAP_S
    host.tick(now + 1)
    assert "lineworks" not in host.children and "lineworks" not in host.retry_at

    path = lineworks_credentials_path(tmp_path)
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o600)
    host.tick(now + 2)
    assert "lineworks" in host.children
    assert any("lineworks_adapter" in argv for argv in launched)


def test_lineworks_child_is_not_started_when_not_the_interactive_transport(tmp_path):
    (tmp_path / "data").mkdir(mode=0o700)
    path = lineworks_credentials_path(tmp_path)
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o600)
    host = runtime.Runtime(tmp_path, {"runtime_mode": "standalone"})
    assert host._lineworks_registered() is False
