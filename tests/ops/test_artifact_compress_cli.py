"""The compression migration command: dry run by default, human-confirmed apply, record and decode (fully synthetic)."""
import json
import os
import stat

import pytest

import artifact_compress_cli
import artifact_content
import mcs_artifact_compress
import mcs_util
from common_testkit import make_ledger

KIND = "semantic_summary"


def _text(i):
    return json.dumps({"claims": [{"text": f"合成の要約 {i}-{n}", "section": "medication"} for n in range(40)]},
                      ensure_ascii=False)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    # Rows start as TEXT, as written before compression; each test enables the kind it needs.
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
    led = make_ledger(tmp_path, data_dir=True)
    try:
        for i in range(3):
            led.artifact_add(KIND, _text(i), project_id=1)
    finally:
        led.close()
    return tmp_path


def _contents(root):
    led = make_ledger(root / "data")
    try:
        return led.db.execute("SELECT typeof(content),content FROM artifacts WHERE kind=? "
                              "ORDER BY artifact_id", (KIND,)).fetchall()
    finally:
        led.close()


def _run(capsys, *args):
    code = mcs_artifact_compress.main(list(args))
    return code, json.loads(capsys.readouterr().out)


def test_encode_is_refused_while_this_version_writes_no_kind_compressed(root, capsys):
    code, out = _run(capsys)
    assert code == 1 and out == {"ok": False, "error": "artifact_compress_kinds_required"}
    code, out = _run(capsys, "--kinds", KIND)
    assert code == 1 and out["error"] == "artifact_compress_kind_not_enabled"
    assert [kind for kind, _ in _contents(root)] == ["text"] * 3


def test_dry_run_counts_without_changing_and_apply_needs_human_confirmation(root, capsys, monkeypatch):
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
    code, out = _run(capsys)
    assert code == 0 and out["dry_run"] is True and out["kinds"][KIND]["rows"] == 3
    for args in (("--apply",), ("--apply", "--confirm-human"), ("--apply", "--reason", "合成の理由")):
        code, out = _run(capsys, *args)
        assert code == 1 and out["error"] == "artifact_compress_confirmation_required"
    assert [kind for kind, _ in _contents(root)] == ["text"] * 3
    assert not (root / "data" / "artifact_compress").exists()


def test_apply_records_and_decode_restores_the_exact_text(root, capsys, monkeypatch):
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
    before = _contents(root)
    code, out = _run(capsys, "--apply", "--confirm-human", "--reason", "合成の容量確認")
    assert code == 0 and out["status"] == "complete" and out["totals"]["rewritten"] == 3
    after = _contents(root)
    assert [kind for kind, _ in after] == ["blob"] * 3
    assert [artifact_content.text(value) for _, value in after] == [value for _, value in before]
    record_path = root / "data" / "artifact_compress" / f"{out['command_id']}.json"
    assert stat.S_IMODE(os.stat(record_path).st_mode) == 0o600
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["status"] == "complete" and record["human_confirmed"] is True
    assert record["mode"] == "encode" and record["kinds"] == [KIND] and record["totals"]["rewritten"] == 3
    assert all(_text(i) not in record_path.read_text(encoding="utf-8") for i in range(3))

    code, again = _run(capsys, "--apply", "--confirm-human", "--reason", "合成の再実行")
    assert code == 0 and again["totals"]["rewritten"] == 0

    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
    code, out = _run(capsys, "--decode", "--kinds", KIND, "--apply", "--confirm-human", "--reason", "合成の巻き戻し")
    assert code == 0 and out["mode"] == "decode" and out["totals"]["rewritten"] == 3
    assert _contents(root) == before


@pytest.mark.parametrize("cursor", [-1, 2**63])
def test_invalid_cursor_refused_before_lock_or_record(root, capsys, monkeypatch, cursor):
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
    monkeypatch.setattr(mcs_artifact_compress.locked_command, "run_locked", lambda *a, **k: pytest.fail("locked"))
    code, out = _run(capsys, "--apply", "--confirm-human", "--reason", "合成の確認", "--after-id", str(cursor))
    assert code == 1 and out == {"ok": False, "error": "artifact_compress_cursor_invalid"}
    assert not (root / "data" / "artifact_compress").exists()


def test_decode_hint_reports_rows_that_were_not_rewritten_and_calls_for_a_final_check():
    hint = artifact_compress_cli.result_hint({"dry_run": False, "status": "complete", "mode": "decode",
                                             "totals": {"unreadable": 2, "conflict": 1}})
    assert "読み取れない行が2件" in hint and "競合した行が1件" in hint
    assert "--decode" in hint and "圧縮行が0件" in hint


def test_busy_writer_lock_stops_with_a_resumable_record(root, capsys, monkeypatch):
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
    monkeypatch.setattr(mcs_artifact_compress.locked_command, "run_locked", lambda work, **kwargs: None)
    code, out = _run(capsys, "--apply", "--confirm-human", "--reason", "合成の待機")
    assert code == 0 and out["status"] == "lock_busy" and out["next_after_id"] == 0
    assert [kind for kind, _ in _contents(root)] == ["text"] * 3


def test_default_kinds_are_the_kinds_this_version_writes_compressed(root, capsys, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    code, out = _run(capsys)
    assert code == 0 and out["dry_run"] is True
    assert sorted(out["kinds"]) == sorted(artifact_content.ENCODE_KINDS)
    assert out["kinds"][KIND]["rows"] == 3


def test_a_lock_taken_after_the_time_limit_rewrites_nothing(root, capsys, monkeypatch):
    # The lock wait is bounded by the time left, and a lock that only comes after the limit
    # starts no batch: the rows stay as they were and the record says time_limit.
    import time as real_time
    from types import SimpleNamespace
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
    clock = [1000.0]
    monkeypatch.setattr(mcs_artifact_compress, "time", SimpleNamespace(
        monotonic=lambda: clock[0], time=real_time.time, sleep=lambda seconds: None))
    real_run_locked = mcs_artifact_compress.locked_command.run_locked
    waits = []

    def late(work, **kwargs):
        waits.append(kwargs["wait_s"])
        clock[0] += 3600  # another writer held run.lock past the limit
        return real_run_locked(work, **kwargs)
    monkeypatch.setattr(mcs_artifact_compress.locked_command, "run_locked", late)
    code, out = _run(capsys, "--apply", "--confirm-human", "--reason", "合成の期限", "--max-seconds", "5")
    assert code == 0 and out["status"] == "time_limit" and out["next_after_id"] == 0
    assert waits == [5.0]
    assert out["totals"]["rewritten"] == 0
    assert [kind for kind, _ in _contents(root)] == ["text"] * 3
