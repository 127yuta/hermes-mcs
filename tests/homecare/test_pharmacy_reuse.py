"""合成の訪問で、採用する範囲と手書きの欄、宛先ごとの根拠を照合する。"""
import pytest

import homecare_api
import homecare_store
import pharmacy_reuse
from test_pharmacy_hearings import BODY, kit, post, scene, select, sources


def session(actor):
    return {"resident": True, "auth_method": "session", "staff_id": actor}


def read(db, actor, patient, visit, fact, **params):
    return homecare_api.read(db, "pharmacy/hearing-reuse", {"patient": patient, "visit": visit, "id": fact, **params},
                             registry=kit.REGISTRY, allowed=None, actor_context=session(actor))


def example(db):
    actor, patient, visit = scene(db)
    memo, = sources(db, patient, visit)["sources"]
    fact, = post(db, actor, patient, visit, facts=[select(memo, 0, len(BODY), speaker="family",
        purposes=["record", "carryover", "profile", "schedule", "dispensing", "doctor", "care_manager"])])
    return actor, patient, visit, fact


def test_unconfirmed_memo_offers_only_explicit_internal_targets(db):
    args = example(db)
    actor, patient, visit, fact = args
    before = db.total_changes
    response = read(db, *args)
    assert {t["purpose"] for t in response["targets"]} == {"record", "carryover", "profile", "schedule", "dispensing"}
    assert all("token" not in t for t in response["targets"] if t.get("link"))
    assert all(t["ranges"] == [[0, len(BODY)]] and not t["value"] for t in response["targets"] if not t.get("link"))
    assert pharmacy_reuse.decisions(db, patient, [fact]) == {fact: []}
    assert db.total_changes == before
    with pytest.raises(ValueError):
        homecare_api.read(db, "pharmacy/hearing-reuse", {"patient": patient, "visit": visit, "id": fact, "actor": actor},
                          registry=kit.REGISTRY, allowed=None)
    with homecare_store.transaction(db):
        db.execute("UPDATE visits SET visit_date='2026-12-17',version=version+1 WHERE visit_id=?", (visit,))
    with pytest.raises(homecare_store.Conflict):
        read(db, *args)
