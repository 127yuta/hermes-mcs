"""Office-shared report favorites: validation, idempotency and the actor requirement. Synthetic only."""
import pytest

import homecare_report_favorites as favorites
import homecare_records as records

from homecare_testkit import connect, first_staff


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "homecare.db")
    try:
        yield conn
    finally:
        conn.close()


def test_favorites_roundtrip_idempotent(db):
    staff = first_staff(db)
    actor = staff["staff_id"]
    assert favorites.sections(db) == []
    favorites.set(db, "訪問日別の実績", True, actor=actor)
    favorites.set(db, "訪問日別の実績", True, actor=actor)  # pinning twice changes nothing
    favorites.set(db, "患者の増減", True, actor=actor)
    assert favorites.sections(db) == ["訪問日別の実績", "患者の増減"]
    favorites.set(db, "訪問日別の実績", False, actor=actor)
    favorites.set(db, "訪問日別の実績", False, actor=actor)  # unpinning what is not pinned changes nothing
    assert favorites.sections(db) == ["患者の増減"]


def test_favorites_audit_only_real_changes(db):
    staff = first_staff(db)
    actor = staff["staff_id"]
    favorites.set(db, "訪問日別の実績", True, actor=actor)
    favorites.set(db, "訪問日別の実績", True, actor=actor)  # a repeated pin changes nothing and writes no audit
    rows = list(db.execute("SELECT actor_staff_id,kind,before_json,after_json FROM audit_events WHERE kind='statistics.favorite'"))
    assert len(rows) == 1
    import json
    _, _, before, after = rows[0]
    assert json.loads(before) == {"section": "訪問日別の実績", "favorite": False}
    assert json.loads(after) == {"section": "訪問日別の実績", "favorite": True}
    favorites.set(db, "訪問日別の実績", False, actor=actor)
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='statistics.favorite'").fetchone()[0] == 2


def test_favorites_validate_input_and_actor(db):
    staff = first_staff(db)
    actor = staff["staff_id"]
    with pytest.raises(records.InvalidFields):
        favorites.set(db, "", True, actor=actor)
    with pytest.raises(records.InvalidFields):
        favorites.set(db, "x" * 101, True, actor=actor)
    with pytest.raises(records.InvalidFields):
        favorites.set(db, "訪問日別の実績", "yes", actor=actor)
    with pytest.raises(ValueError, match="actor_required"):
        favorites.set(db, "訪問日別の実績", True, actor=None)
    with pytest.raises(ValueError, match="actor_required"):
        favorites.set(db, "訪問日別の実績", True, actor=999)
    assert favorites.sections(db) == []
