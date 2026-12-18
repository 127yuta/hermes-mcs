"""Synthetic regressions for the resident care board's startup guidance."""
import pytest

import mcs_local_chat as chat

TAILNET = "synthetic-board.example-tail.ts.net"
FIRST_DAY = "初回収集のsnapshotができるまで"
FAULT = "公開済みのスナップショットを開けないため、MCSの閲覧APIは503を返します"


class _StubServer:
    """Stands in for ChatServer so main() prints its guidance without opening a socket."""

    def __init__(self, snapshot, project, port, **kwargs):
        self.https_identity = None
        self.tailnet_host = kwargs["tailnet_host"]
        self.socket_path = kwargs["socket_path"]
        self.url = f"https://{self.tailnet_host}/"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def serve_forever(self):
        raise KeyboardInterrupt


def _resident_start(tmp_path, snapshot):
    chat.main([
        "--snapshot", str(snapshot), "--all-patients",
        "--homecare-db", str(tmp_path / "homecare.db"), "--homecare-module", "pharmacy",
        "--tailnet-host", TAILNET, "--socket", str(tmp_path / "board.sock"),
        "--access-log-dir", str(tmp_path / "access"),
    ])


@pytest.mark.parametrize("state", ["first_day", "corrupt", "vanished_after_publish"])
def test_resident_startup_separates_the_first_day_from_a_snapshot_fault(tmp_path, monkeypatch, capsys, state):
    monkeypatch.setattr(chat, "ChatServer", _StubServer)
    snapshot = tmp_path / "snaps" / "ledger-snapshot.db"
    snapshot.parent.mkdir()
    if state == "corrupt":
        snapshot.write_bytes(b"corrupt-not-a-sqlite-file")
    elif state == "vanished_after_publish":
        (snapshot.parent / chat.hc.PUBLISH_MARKER).write_text('{"sig": {}, "published_at": 1797000000.0}',
                                                             encoding="utf-8")

    _resident_start(tmp_path, snapshot)

    out = capsys.readouterr().out
    if state == "first_day":
        assert FIRST_DAY in out and FAULT not in out
    else:
        assert FAULT in out and FIRST_DAY not in out
