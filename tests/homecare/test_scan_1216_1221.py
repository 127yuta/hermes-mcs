"""スキャン #1216・#1221 の修正: 読取り失敗を保留や欠落と区別して明示する — 完全合成。

#1216: 患者一覧で MCS の部屋一覧が読めないとき、連携中の患者を「保留」とせず mcs_unavailable を返す。
#1221: 事業所統計でモジュールの集計がテーブル欠落以外で失敗したとき、unavailable_modules に名前を載せる。
"""
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_mcs_import
import homecare_statistics
import homecare_store

REGISTRY = homecare_catalog.registry(["pharmacy"])


def room(project_id, kind="medical", chart=90, name="合成 花子", **kw):
    return {"project_id": project_id, "project_type": kind, "karte_id": chart,
            "patient_name": name, "is_archived": 0, **kw}


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


@pytest.fixture
def linked(db):
    """A synthetic patient linked to a chart's rooms through the import, with pinned channels."""
    rows = [room(1, "patient"), room(2)]
    homecare_mcs_import.sync(db, rows, registry=REGISTRY, generation="synthetic")
    return rows, links.patient_of(db, 1)


def _failing(exc):
    def read_rooms():
        raise exc
    return read_rooms


@pytest.mark.parametrize("exc", [OSError("publication unreadable"), sqlite3.OperationalError("database is locked"),
                                 ValueError("snapshot malformed")])
def test_failed_room_read_is_explicit_and_never_marks_on_hold(db, linked, exc):
    rows, pid = linked

    answer = homecare_api.read(db, "patients", {}, registry=REGISTRY, mcs_patients=_failing(exc))
    assert answer["mcs_unavailable"] is True
    item, = [row for row in answer["items"] if row["patient_id"] == pid]
    # The link itself is a ledger decision and stays visible; only the observation-dependent states vanish.
    assert item["project_id"] is not None
    assert "mcs_state" not in item


def test_a_successful_read_does_not_carry_the_unavailable_flag(db, linked):
    rows, pid = linked

    answer = homecare_api.read(db, "patients", {}, registry=REGISTRY, mcs_patients=lambda: rows)
    assert "mcs_unavailable" not in answer
    item, = [row for row in answer["items"] if row["patient_id"] == pid]
    assert "mcs_state" not in item


def test_an_empty_successful_read_still_differs_from_a_failure(db, linked):
    """A publication that succeeded but observes no rooms keeps the inactive (on_hold) reading."""
    rows, pid = linked

    answer = homecare_api.read(db, "patients", {}, registry=REGISTRY, mcs_patients=list)
    assert "mcs_unavailable" not in answer
    item, = [row for row in answer["items"] if row["patient_id"] == pid]
    assert item["mcs_state"] == "on_hold"


# --- #1221: office_counts distinguishes a missing table from a broken read --------------------------------

def _registry_with(parts):
    modules = [SimpleNamespace(name=name, label=label, statistics=SimpleNamespace(office_counts=collect))
               for name, label, collect in parts]
    return SimpleNamespace(bundled=modules)


def _raising(exc):
    def collect(db):
        raise exc
    return collect


def test_office_counts_omit_only_a_missing_table_like_an_old_ledger():
    registry = _registry_with([("nursing", "合成看護", _raising(sqlite3.OperationalError("no such table: nursing_notes")))])
    assert homecare_statistics.office_counts(None, registry) == {}


@pytest.mark.parametrize("exc", [sqlite3.OperationalError("database is locked"),
                                 sqlite3.OperationalError("no such column: nursing_notes.body"),
                                 sqlite3.DatabaseError("database disk image is malformed")])
def test_office_counts_name_a_module_whose_read_failed(exc):
    registry = _registry_with([("nursing", "合成看護", _raising(exc))])
    counts = homecare_statistics.office_counts(None, registry)
    assert counts == {"unavailable_modules": [{"module": "nursing", "label": "合成看護"}]}


def test_office_counts_keep_the_healthy_modules_counts_beside_the_failed_one():
    registry = _registry_with([
        ("nursing", "合成看護", lambda db: {"nursing_notes_total": 2}),
        ("pharmacy", "合成薬局", _raising(sqlite3.OperationalError("database is locked"))),
    ])
    counts = homecare_statistics.office_counts(None, registry)
    assert counts["nursing_notes_total"] == 2
    assert counts["unavailable_modules"] == [{"module": "pharmacy", "label": "合成薬局"}]


def test_office_counts_let_non_sqlite_errors_propagate():
    registry = _registry_with([("nursing", "合成看護", _raising(RuntimeError("synthetic bug")))])
    with pytest.raises(RuntimeError, match="synthetic bug"):
        homecare_statistics.office_counts(None, registry)
