"""複製コマンドの診断表示と照合（#1196）— 合成 install と合成媒体で固定する。"""
import json
import os

import access_log
import mcs_compliance
import mcs_util


def _install(tmp_path, monkeypatch):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    (tmp_path / "data").mkdir()
    return tmp_path / "data"


def _run(capsys, argv):
    code = mcs_compliance.main(argv)
    out = capsys.readouterr().out.strip()
    return code, json.loads(out) if out.startswith("{") else out


def test_replicate_status_and_reconcile_roundtrip(tmp_path, monkeypatch, capsys):
    data = _install(tmp_path, monkeypatch)
    medium = tmp_path / "medium"
    medium.mkdir()
    access_log.record(str(data), via="local_chat", actor="合成", op="read", patients=[1], now=1_790_000_000)
    # 複製前の診断: まだ複製していないと分かる（複製できたことにしない）
    code, out = _run(capsys, ["status"])
    assert out["access_replication"]["reason"] == "never_replicated"
    assert out["access_replication"]["replicating"] is False
    # 複製すると最後に複製した時刻が診断に出る
    code, out = _run(capsys, ["access-log", "replicate", "--replica-dir", str(medium)])
    assert code == 0 and out["ok"] and out["copied"] == 1
    code, out = _run(capsys, ["status"])
    assert out["access_replication"]["replicating"] is True
    assert out["access_replication"]["last_replicated_at"] is not None
    # 照合は一致。端末の記録を消すと検知され非0
    code, out = _run(capsys, ["access-log", "reconcile"])
    assert code == 0 and out["ok"]
    name = sorted(n for n in os.listdir(data / access_log.DIR_NAME) if n.startswith("access-"))[0]
    path = data / access_log.DIR_NAME / name
    lines = open(path, "rb").readlines()
    open(path, "wb").writelines(lines[:-1])
    code, out = _run(capsys, ["access-log", "reconcile"])
    assert code == 1 and out["tampered"]


def test_medium_absent_is_reported_not_claimed(tmp_path, monkeypatch, capsys):
    data = _install(tmp_path, monkeypatch)
    access_log.record(str(data), via="local_chat", actor="合成", op="read", patients=[1], now=1_790_000_000)
    medium = tmp_path / "medium"
    medium.mkdir()
    _run(capsys, ["access-log", "replicate", "--replica-dir", str(medium)])
    # 媒体が外れると「複製できていません」と出る
    import shutil
    shutil.rmtree(medium)
    code, out = _run(capsys, ["status"])
    assert out["access_replication"]["replicating"] is False
    assert out["access_replication"]["reason"] == "replica_medium_absent"
    code, out = _run(capsys, ["access-log", "replicate"])
    assert code == 1 and out["error"] == "replica_medium_absent"
