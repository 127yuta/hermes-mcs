"""Synthetic published snapshots: measurement panels reuse one verified read only inside its boundary."""
import copy
import os
from contextlib import closing
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import generation_store
import ledger
import local_chat_view as chat
import mcs_view
import measurement_reader
from extract_testkit import _ledger, _message


def _publish(tmp_path, name):
    return ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / name))


@pytest.fixture
def measurement_snapshot(tmp_path):
    store = _ledger(tmp_path)
    for project_id in (1, 2):
        store.ensure_patient(project_id)
        with store.db:
            store.db.execute(
                "UPDATE patients SET fetch_state='complete', history_floor=-1 WHERE project_id=?",
                (project_id,))
    store.save_messages([_message(mid=1, body="合成の測定メモ")])
    try:
        yield store, _publish(tmp_path, "snap")
    finally:
        store.close()


@pytest.fixture
def measurement_reads(monkeypatch):
    generation_store._CACHE.clear()
    calls = []

    def fake_read(db, project_id, *, cfg=None, checkpoint=None, message_id=None):
        calls.append((project_id, cfg, checkpoint, message_id))
        rows = [{
            "project_id": project_id,
            "message_id": 100 + index,
            "state": "observed",
            "kind": "vital",
            "key": "bt",
            "value": 36.0 + index / 10.0,
            "unit": "℃",
            "condition": None,
            "measured_on": "2026-10-01",
            "posted_at": "2026-10-01T09:00:00+09:00",
            "subject": "patient",
            "verification": "quote_supported",
        } for index in range(25)]
        return {"coverage": {"reader_state": "bounded", "scope_state": "observed"},
                "projection_coverage": {"invalid_count": 0}, "records": rows}

    monkeypatch.setattr(measurement_reader, "patient_scope_valid", lambda db, project_id: True)
    monkeypatch.setattr(measurement_reader, "read_measurements", fake_read)
    yield calls
    generation_store._CACHE.clear()


def test_measurement_panel_reuses_one_read_and_isolates_mutations(measurement_reads, measurement_snapshot):
    _, path = measurement_snapshot
    with closing(mcs_view.View(path)) as view:
        first = chat._measurements_panel(view, 1, 0, {})
        expected = copy.deepcopy(first)
        assert len(measurement_reads) == 1
        assert len(first["measurements"]) == 20
        assert {row["name"] for row in first["measurements"]} == {"体温"}

        # The panel writes display names into its own rows. Neither that nor a caller's later
        # mutation may reach the stored projection or the next hit.
        first["measurements"][0]["name"] = "呼び出し元で書換え"
        first["items"][0]["text"] = "呼び出し元で書換え"
        second = chat._measurements_panel(view, 1, 1, {})
        again = chat._measurements_panel(view, 1, 0, {})
        assert len(measurement_reads) == 1
        assert len(second["measurements"]) == 5
        assert again == expected

        # A hit is a copy too: changing it never changes what a later hit returns.
        again["measurements"][0]["name"] = "キャッシュ複写を書換え"
        third = chat._measurements_panel(view, 1, 0, {})
        assert len(measurement_reads) == 1
        assert third == expected

        generation_store._CACHE.clear()
        fresh = chat._measurements_panel(view, 1, 0, {})
        assert len(measurement_reads) == 2
        assert fresh == expected


def test_settings_expiry_generation_and_file_change_read_again(
        measurement_reads, measurement_snapshot, tmp_path, monkeypatch):
    store, path = measurement_snapshot
    clock = [100.0]
    monkeypatch.setattr(chat, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    with closing(mcs_view.View(path)) as view:
        chat.verified_measurements(view, 1, {})
        chat.verified_measurements(view, 1, {"attachment_ocr": {"enabled": True}})
        chat.verified_measurements(view, 1, {})
        assert len(measurement_reads) == 2
        clock[0] += chat._MEASUREMENTS_REUSE_S
        chat.verified_measurements(view, 1, {})
        assert len(measurement_reads) == 3

    store.save_messages([_message(mid=2, body="次の世代の合成投稿")])
    newer = _publish(tmp_path, "snap-next")
    with closing(mcs_view.View(newer)) as view:
        chat.verified_measurements(view, 1, {})
    assert len(measurement_reads) == 4

    with closing(mcs_view.View(path)) as view:
        chat.verified_measurements(view, 1, {})
    assert len(measurement_reads) == 4
    changed = os.stat(path)
    os.utime(path, ns=(changed.st_atime_ns, changed.st_mtime_ns + 1_000_000_000))
    with closing(mcs_view.View(path)) as view:
        chat.verified_measurements(view, 1, {})
    assert len(measurement_reads) == 5


def test_live_recorded_and_checkpointed_reads_are_never_reused(measurement_reads, measurement_snapshot):
    store, path = measurement_snapshot
    view = SimpleNamespace(db=store.db)
    chat.verified_measurements(view, 1, {})
    chat.verified_measurements(view, 1, {})
    assert len(measurement_reads) == 2

    class Recorded(sqlite3.Connection):
        read_witness = object()

    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, factory=Recorded)) as recorded:
        recorded.row_factory = sqlite3.Row
        recorded_view = SimpleNamespace(db=recorded)
        chat.verified_measurements(recorded_view, 1, {})
        chat.verified_measurements(recorded_view, 1, {})
    assert len(measurement_reads) == 4

    with closing(mcs_view.View(path)) as published:
        def checkpoint():
            return None

        chat.verified_measurements(published, 1, {}, checkpoint=checkpoint)
        chat.verified_measurements(published, 1, {}, checkpoint=checkpoint)
        assert len(measurement_reads) == 6
        # The interrupted path neither reuses nor fills the published-snapshot projection.
        chat.verified_measurements(published, 1, {})
        chat.verified_measurements(published, 1, {})
        assert len(measurement_reads) == 7
    assert [call[2] is checkpoint for call in measurement_reads[4:6]] == [True, True]
    assert measurement_reads[6][2] is None


def test_measurement_reuse_is_bounded_per_patient(measurement_reads, measurement_snapshot, monkeypatch):
    _, path = measurement_snapshot
    monkeypatch.setattr(chat, "_MEASUREMENTS_KEPT", 1)
    with closing(mcs_view.View(path)) as view:
        for project_id in (1, 2, 1, 1):
            chat.verified_measurements(view, project_id, {})
    assert [project_id for project_id, *_ in measurement_reads] == [1, 2, 1]
