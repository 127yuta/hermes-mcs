"""外部媒体への閲覧記録の複製と照合（#1196）— 合成の一時ディレクトリで固定する。"""
import json
import os

import pytest

import access_log
import access_replication as replication


def _entries(data_dir, count, *, base=1_790_000_000):
    for index in range(count):
        access_log.record(data_dir, via="local_chat", actor="合成 職員", op="read", patients=[1],
                          now=base + index)


def test_replicate_then_detects_terminal_deletion_and_alteration(tmp_path):
    terminal, medium = tmp_path / "terminal", tmp_path / "medium"
    terminal.mkdir(), medium.mkdir()
    _entries(terminal, 3)
    first = replication.replicate(terminal, medium, now=1_790_100_000)
    assert first["ok"] and first["copied"] == 3 and first["files"] == 1
    assert replication.reconcile(terminal, medium)["ok"]
    # 追加分だけが複製される（追記専用）
    _entries(terminal, 2, base=1_790_000_100)
    second = replication.replicate(terminal, medium, now=1_790_100_100)
    assert second["copied"] == 2
    # 端末側の1行を消すと照合で検知される
    name = replication._files(access_log.directory(terminal))[0]
    path = os.path.join(access_log.directory(terminal), name)
    lines = open(path, "rb").readlines()
    open(path, "wb").writelines(lines[:-1])
    result = replication.reconcile(terminal, medium)
    assert result["tampered"] and not result["ok"]
    assert result["files"][0]["missing_on_terminal"] == 1
    # 複製は証跡を上書きしない: 発散したファイルは手つかずで報告する
    third = replication.replicate(terminal, medium)
    assert third["diverged"] == [name] and third["copied"] == 0
    assert len(replication._complete_lines(os.path.join(medium, name))) == 5
    # 端末の行を書き換えた場合も検知される
    terminal2, medium2 = tmp_path / "t2", tmp_path / "m2"
    terminal2.mkdir(), medium2.mkdir()
    _entries(terminal2, 2)
    replication.replicate(terminal2, medium2)
    name2 = replication._files(access_log.directory(terminal2))[0]
    path2 = os.path.join(access_log.directory(terminal2), name2)
    original = open(path2, "rb").readlines()
    original[1] = original[1].replace(b'"ok"', b'"xx"')
    open(path2, "wb").writelines(original)
    altered = replication.reconcile(terminal2, medium2)
    assert altered["tampered"] and altered["files"][0]["altered_at"] == 2


def test_medium_absent_unwritable_and_never_replicated_status(tmp_path):
    terminal = tmp_path / "terminal"
    terminal.mkdir()
    _entries(terminal, 1)
    missing = replication.status(terminal, tmp_path / "absent")
    assert missing["replicating"] is False and missing["reason"] == "replica_medium_absent"
    with pytest.raises(replication.ReplicationError, match="replica_medium_absent"):
        replication.replicate(terminal, tmp_path / "absent")
    medium = tmp_path / "medium"
    medium.mkdir()
    never = replication.status(terminal, medium)
    assert never["replicating"] is False and never["reason"] == "never_replicated"
    replication.replicate(terminal, medium, now=1_790_100_000)
    ready = replication.status(terminal, medium)
    assert ready["replicating"] is True and ready["last_replicated_at"] == 1_790_100_000
    readonly = tmp_path / "readonly"
    readonly.mkdir()
    os.chmod(readonly, 0o555)
    try:
        if os.access(readonly, os.W_OK):
            pytest.skip("root は書込み権限を無視する")
        assert replication.status(terminal, readonly)["reason"] == "replica_medium_unwritable"
    finally:
        os.chmod(readonly, 0o755)


def test_unreplicated_is_not_tampering_and_state_is_machine_readable(tmp_path):
    terminal, medium = tmp_path / "terminal", tmp_path / "medium"
    terminal.mkdir(), medium.mkdir()
    _entries(terminal, 2)
    replication.replicate(terminal, medium)
    _entries(terminal, 1, base=1_790_000_100)
    result = replication.reconcile(terminal, medium)
    assert result["ok"] and result["files"][0]["unreplicated"] == 1
    state = json.load(open(medium / replication.STATE_NAME))
    assert set(state["files"]) == set(replication._files(access_log.directory(terminal)))
