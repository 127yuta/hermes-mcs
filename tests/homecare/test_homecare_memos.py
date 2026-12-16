"""Visit memos: append-only writing with hash-only audit, rewrite keeps the old version, cancelled visits refuse."""
import json

import pytest

import homecare_api
import homecare_catalog
import homecare_memos as memos
import homecare_records as records
import homecare_store
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _setup(db):
    actor = records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]
    visit = visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": "2026-12-01",
                                         "start_time": "10:00"}, actor=actor)
    return actor, patient, visit["visit_id"]


def test_memos_stack_and_the_old_version_stays_open(db):
    actor, patient, visit_id = _setup(db)
    first = memos.add(db, visit_id, "気になったこと", actor=actor)
    second = memos.add(db, visit_id, "書き直した内容", actor=actor)
    assert second["supersedes"] == first["memo_id"]
    both = memos.for_visits(db, [visit_id])[visit_id]
    assert both["latest"]["body"] == "書き直した内容"
    assert [row["body"] for row in both["versions"]] == ["気になったこと"]
    # the audit holds the hash and length, never the text
    audit = db.execute("SELECT after_json FROM audit_events WHERE kind='visit-memo.add' AND entity_id=?",
                       (second["memo_id"],)).fetchone()
    payload = json.loads(audit["after_json"])
    assert payload["length"] == len("書き直した内容") and "sha256" in payload
    assert "書き直した内容" not in audit["after_json"]


def test_visit_memo_compare_and_read_back(db):
    actor, patient, visit_id = _setup(db)
    base = {"visit": visit_id, "actor": actor, "body": "合成のメモ", "expected_visit_version": 1}

    def post(previous):
        return homecare_api.write(db, "visit_memo.add", {**base, "expected_memo_id": previous},
                                  registry=REGISTRY, allowed=set(), mcs_patients=list)["record"]

    def read(owner):
        return homecare_api.read(db, "visits", {"patient": str(owner), "visit": str(visit_id)},
                                 registry=REGISTRY, mcs_patients=list)["items"]

    first = post(0)
    for stale in (0, True, str(first["memo_id"])):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            post(stale)
    visits.update(db, REGISTRY, visit_id, {"start_time": "11:00"}, expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        post(first["memo_id"])
    other = records.create(db, "patient", {"name": "別の合成患者", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]
    assert read(other) == []
    visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit",
                                 "visit_date": "2026-12-02"}, actor=actor)
    [current] = read(patient)
    assert current["memo"] == {"latest": first, "versions": []}
    assert current["start_time"] == "11:00"
    base.update(body="訪問日の確認後", expected_visit_version=current["version"])
    assert post(first["memo_id"])["supersedes"] == first["memo_id"]


def test_guards_and_limits(db):
    actor, patient, visit_id = _setup(db)
    with pytest.raises(records.InvalidFields):
        memos.add(db, visit_id, "  ", actor=actor)
    with pytest.raises(records.InvalidFields):
        memos.add(db, visit_id, "x" * 4001, actor=actor)
    assert memos.add(db, visit_id, "x" * 4000, actor=actor)["memo_id"]
    with pytest.raises(ValueError, match="not_found"):
        memos.add(db, 99999, "存在しない訪問", actor=actor)
    # a cancelled visit never takes a memo
    visits.update(db, REGISTRY, visit_id, {"status": "cancelled"}, expected_version=1, actor=actor)
    with pytest.raises(ValueError, match="visit_cancelled"):
        memos.add(db, visit_id, "書けないはず", actor=actor)
