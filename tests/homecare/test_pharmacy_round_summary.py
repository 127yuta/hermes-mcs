"""同じ本人・同じ基準日・同じ閲覧範囲に限って、集計の内訳から元の版に戻る。"""
import pytest

from round_testkit import Rounds


def test_detail_separates_patient_words_from_staff_and_keeps_prior_assessment(db):
    w = Rounds(db)
    first = w.four()
    data = w.review()
    assert data["count"] == data["total"] == len(data["items"]) == 4
    query = dict(detail=first["round_id"], patient=w.patient, revision=data["revision"])
    before = db.total_changes
    detail = w.review(**query)["detail"]
    assert [e["result"] for e in detail["history"] if e["kind"] == "assessment"] == ["better", "worse"]
    assert len(detail["goals"]) == 2 and sum(bool(g["reports"]) for g in detail["goals"]) == 1
    assert [r["words"] for g in detail["goals"] for r in g["reports"]] == ["準備しにくい"]
    assert not w.review(**query, aggregate="1").keys() & {"items", "detail", "actor", "revision"}
    assert not w.review(scope="person:999")["total"]
    assert w.review(closure="hospital")["count"] == 1
    with pytest.raises(ValueError, match="version_conflict"):
        w.review(**query, filter="pending")
    assert db.total_changes == before
    w.wish(None, w.wish_id, response="withdrawn")
    with pytest.raises(ValueError, match="version_conflict"):
        w.review(**query)
    query["revision"] = w.review()["revision"]
    assert not w.review(**query)["detail"]["goals"]


def test_page_with_filter_does_not_reveal_stale_or_unrelated_episodes(db):
    w = Rounds(db)
    for _ in range(22):
        ident = w.proposal()
        w.record(ident, [w.outcome(ident)])
    first = w.review(filter="pending")
    query = dict(filter="pending", offset=20, revision=first["revision"])
    second = w.review(**query)
    assert first["count"] == 22 and first["more"] and len(first["items"]) == 20
    assert not second["more"] and len(second["items"]) == 2
    assert {r["round_id"] for r in first["items"]}.isdisjoint(r["round_id"] for r in second["items"])
    ident = second["items"][0]["round_id"]
    assert w.review(**query, detail=ident, patient=w.patient)["detail"]["round_id"] == ident
    w.allowed = set()
    with pytest.raises(ValueError):
        w.review(**query, detail=ident, patient=w.patient)
    assert not w.review()["total"]
