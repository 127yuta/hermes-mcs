"""Synthetic tenant, snapshot and SQL-work helpers shared by the care-board collaboration tests."""
from __future__ import annotations

import pytest

import homecare_store

import homecare_testkit

REGISTRY = homecare_testkit.REGISTRY
first_staff = homecare_testkit.first_staff
staff = homecare_testkit.staff
patient = homecare_testkit.patient


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _saved(operation, db, *args, **kwargs):
    """Run one write in its own transaction, as the API does."""
    with homecare_store.transaction(db):
        return operation(db, *args, **kwargs)


def _setup_tenant(db):
    s1 = first_staff(db, name="合成管理者A")["staff_id"]
    s2 = staff(db, s1, name="合成職員B")["staff_id"]
    s3 = staff(db, s1, name="合成職員C")["staff_id"]
    p1 = patient(db, s1, name="合成患者1")["patient_id"]
    return s1, s2, s3, p1


def _sqlite_work(db, read):
    """Count SQLite progress callbacks instead of measuring wall time on a shared runner."""
    calls = 0

    def tick():
        nonlocal calls
        calls += 1
        return 0

    db.set_progress_handler(tick, 100)
    try:
        read()
    finally:
        db.set_progress_handler(None, 0)
    return calls
