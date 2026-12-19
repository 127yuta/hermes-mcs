"""Synthetic published snapshots: the patient-context evidence is read once per generation and settings."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import generation_store
import ledger
import mcs_view
import patient_context_view as pcv
from extract_testkit import _ledger, _message


@pytest.fixture
def reads(monkeypatch):
    generation_store._CACHE.clear()
    calls = []
    real = pcv._evidence

    def counted(db, project_id, *, cfg=None):
        calls.append((project_id, cfg))
        return real(db, project_id, cfg=cfg)

    monkeypatch.setattr(pcv, "_evidence", counted)
    yield calls
    generation_store._CACHE.clear()


def _publish(tmp_path, name):
    return ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / name))


@pytest.fixture
def snapshot(tmp_path):
    with closing(_ledger(tmp_path)) as db:
        db.ensure_patient(1)
        db.ensure_patient(2)
        db.save_messages([_message(mid=1, body="合成の連絡です。体温36.5℃。"),
                          _message(mid=2, body="別の部屋の合成投稿", project_id=2)])
        yield db, _publish(tmp_path, "snap")


def test_views_of_one_generation_share_one_read(reads, snapshot):
    _, path = snapshot
    with closing(mcs_view.View(path)) as first, closing(mcs_view.View(path)) as second:
        fresh = pcv.evidence(first.db, 1, cfg={})
        fresh["items"].append({"changed": "by the caller"})
        fresh["coverage"]["read_model"] = None
        again = pcv.evidence(second.db, 1, cfg={})
        assert reads == [(1, {})]
        assert again["coverage"]["read_model"] is not None
        assert {"changed": "by the caller"} not in again["items"]
        # A hit is a copy too: changing what the hit returned never reaches the next hit.
        again["items"].append({"changed": "cached copy"})
        again["coverage"]["read_model"] = None
        third = pcv.evidence(second.db, 1, cfg={})
        assert third["coverage"]["read_model"] is not None
        assert {"changed": "cached copy"} not in third["items"]
        assert reads == [(1, {})]
        assert pcv.evidence(second.db, 2, cfg={})["project_id"] == 2
        assert reads == [(1, {}), (2, {})]


def test_reused_result_equals_a_fresh_read(reads, snapshot):
    _, path = snapshot
    with closing(mcs_view.View(path)) as view:
        first = pcv.evidence(view.db, 1, cfg={})
        reused = pcv.evidence(view.db, 1, cfg={})
        generation_store._CACHE.clear()
        assert reused == first == pcv.evidence(view.db, 1, cfg={})
    assert len(reads) == 2


def test_settings_generation_and_expiry_read_again(reads, snapshot, tmp_path, monkeypatch):
    db, path = snapshot
    clock = [100.0]
    monkeypatch.setattr(pcv, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    with closing(mcs_view.View(path)) as view:
        pcv.evidence(view.db, 1, cfg={})
        pcv.evidence(view.db, 1, cfg={"attachment_ocr": {"enabled": True}})
        pcv.evidence(view.db, 1, cfg=None)
        pcv.evidence(view.db, 1, cfg={})
        assert len(reads) == 3
        clock[0] += pcv.EVIDENCE_REUSE_S
        pcv.evidence(view.db, 1, cfg={})
        assert len(reads) == 4
    db.save_messages([_message(mid=3, body="次の世代の合成投稿")])
    newer = _publish(tmp_path, "snap-next")
    with closing(mcs_view.View(newer)) as view:
        pcv.evidence(view.db, 1, cfg={})
    assert len(reads) == 5


def test_live_recorded_and_written_reads_are_never_reused(reads, snapshot):
    db, path = snapshot
    pcv.evidence(db.db, 1, cfg={})
    pcv.evidence(db.db, 1, cfg={})
    assert len(reads) == 2

    class Recorded(sqlite3.Connection):
        read_witness = object()

    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, factory=Recorded)) as recorded:
        recorded.row_factory = sqlite3.Row
        pcv.evidence(recorded, 1, cfg={})
        pcv.evidence(recorded, 1, cfg={})
    assert len(reads) == 4
    with closing(mcs_view.View(path)) as view:
        pcv.evidence(view.db, 1, cfg={})
    with closing(sqlite3.connect(path)) as writer, writer:
        writer.execute("UPDATE messages SET sender_name='合成の別名' WHERE message_id=1")
    changed = os.stat(path)
    os.utime(path, ns=(changed.st_atime_ns, changed.st_mtime_ns + 1_000_000_000))
    with closing(mcs_view.View(path)) as view:
        pcv.evidence(view.db, 1, cfg={})
    assert len(reads) == 6


def test_only_a_bounded_number_of_patients_is_kept(reads, snapshot, monkeypatch):
    _, path = snapshot
    monkeypatch.setattr(pcv, "_EVIDENCE_KEPT", 1)
    with closing(mcs_view.View(path)) as view:
        for project_id in (1, 2, 1, 1):
            pcv.evidence(view.db, project_id, cfg={})
    assert [project_id for project_id, _ in reads] == [1, 2, 1]


def test_re_storing_existing_evidence_key_does_not_evict_sibling(reads, snapshot, monkeypatch):
    _, path = snapshot
    clock = [100.0]
    monkeypatch.setattr(pcv, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(pcv, "_EVIDENCE_KEPT", 2)
    with closing(mcs_view.View(path)) as view:
        pcv.evidence(view.db, 1, cfg={})
        clock[0] += 10.0
        pcv.evidence(view.db, 2, cfg={})
        # Refresh patient 1 right as its entry expires; patient 2 is still fresh and must stay cached.
        clock[0] = 100.0 + pcv.EVIDENCE_REUSE_S
        pcv.evidence(view.db, 1, cfg={})
        pcv.evidence(view.db, 2, cfg={})
    assert [project_id for project_id, _ in reads] == [1, 2, 1]


def test_re_storing_an_unexpired_evidence_key_does_not_count_it_twice(reads, snapshot, monkeypatch):
    _, path = snapshot
    clock = [100.0]
    monkeypatch.setattr(pcv, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(pcv, "_EVIDENCE_KEPT", 2)
    with closing(mcs_view.View(path)) as view:
        pcv.evidence(view.db, 2, cfg={})
        clock[0] += 10.0
        pcv.evidence(view.db, 1, cfg={})
        key = pcv._evidence_key(view.db, 1, {})
        # Force one more real read of patient 1 while its first entry is still fresh. Rewriting that
        # same key must not count it as another patient and evict patient 2, whose expiry is earlier.
        clock[0] += 10.0
        real_get = generation_store.get
        bypassed = []

        def miss_once(generation, name, default=None):
            if name == key and not bypassed:
                bypassed.append(name)
                return default
            return real_get(generation, name, default)

        monkeypatch.setattr(generation_store, "get", miss_once)
        pcv.evidence(view.db, 1, cfg={})
        monkeypatch.setattr(generation_store, "get", real_get)
        assert bypassed == [key]
        assert pcv.evidence(view.db, 2, cfg={})["project_id"] == 2
    assert [project_id for project_id, _ in reads] == [2, 1, 1]


def test_generation_store_keeps_two_generations_and_bounds_grouped_keys():
    generation_store._CACHE.clear()
    try:
        generation_store.set("g1", "k", 1)
        generation_store.set("g2", "k", 2)
        assert generation_store.get("g1", "k") == 1
        assert generation_store.get("g2", "k") == 2
        generation_store.set("g3", "k", 3)
        assert generation_store.get("g1", "k") is None
        assert generation_store.get("g2", "k") == 2
        assert generation_store.get("g3", "k") == 3
        for idx in range(5):
            generation_store.set_bounded("g3", ("identity", idx), idx, group="identity", limit=3)
        kept = [idx for idx in range(5) if generation_store.get("g3", ("identity", idx)) is not None]
        assert kept == [2, 3, 4]
    finally:
        generation_store._CACHE.clear()
