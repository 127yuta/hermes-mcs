"""#1194 配線: 返信の下書きの台帳と承認（完全合成、一時台帳）。"""
import homecare_reply_drafts as rd
import homecare_outbound_send as outbound
import pytest


def _patient(db):
    db.execute("INSERT OR IGNORE INTO patients(patient_id, name, phone, created_at, updated_at)"
               " VALUES(1, '患者', '000', 0, 0)")
    db.commit()


def test_machine_generated_rejected(db):
    _patient(db)
    with pytest.raises(ValueError):
        rd.create_tx(db, 1, 55, "post-1", 2, "AI の案", machine_generated=True)
    with pytest.raises(ValueError):
        rd.create_tx(db, 1, 55, "post-1", 2, "   ")
    out = rd.create_tx(db, 1, 55, "post-1", 2, "承知しました", now=100.0)
    assert out["reply_id"]


def test_approval_binds_versions_edit_invalidates(db):
    _patient(db)
    rid = rd.create_tx(db, 1, 55, "post-1", 2, "承知しました", now=100.0)["reply_id"]
    receipt = rd.approve_tx(db, rid, approver="s1", reason="返信のため", now=110.0)
    assert receipt["duplicate"] is False
    # 承認は版に結ぶ: 元の投稿が訂正されれば無効
    check = rd.validity(db, rid, parent_version=3)
    assert check["valid"] is False and check["reason"] == "changed"
    assert rd.validity(db, rid, parent_version=2)["valid"] is True


def test_room_unavailable_never_sent(db):
    _patient(db)
    rid = rd.create_tx(db, 1, 55, "post-1", 2, "はい", now=100.0)["reply_id"]
    rd.approve_tx(db, rid, approver="s1", reason="r", now=110.0)
    assert rd.validity(db, rid, parent_version=2, room_linked=False)["valid"] is False
    assert rd.validity(db, rid, parent_version=2, room_archived=True)["valid"] is False


def test_double_submit_and_concurrent_approval_one_receipt(db):
    _patient(db)
    rid = rd.create_tx(db, 1, 55, "post-1", 2, "はい", now=100.0)["reply_id"]
    first = rd.approve_tx(db, rid, approver="s1", reason="r", now=110.0)
    # approved 以降は再承認できない
    with pytest.raises(ValueError):
        rd.approve_tx(db, rid, approver="s2", reason="r2", now=111.0)
    assert first["receipt_id"]


def test_approved_but_unsent_reply_can_be_cancelled(db):
    _patient(db)
    rid = rd.create_tx(db, 1, 55, "post-1", 2, "はい", now=100.0)["reply_id"]
    receipt = rd.approve_tx(db, rid, approver="s1", reason="r", now=110.0)
    out = rd.cancel_tx(db, rid, now=120.0)
    assert out["cancelled"] is True
    assert db.execute("SELECT state FROM reply_drafts WHERE reply_id=?", (rid,)).fetchone()["state"] == "cancelled"
    assert db.execute("SELECT state FROM reply_receipts WHERE receipt_id=?",
                      (receipt["receipt_id"],)).fetchone()["state"] == "cancelled"


def test_result_words_and_unknown_not_cancelled(db):
    _patient(db)
    rid = rd.create_tx(db, 1, 55, "post-1", 2, "はい", now=100.0)["reply_id"]
    receipt = rd.approve_tx(db, rid, approver="s1", reason="r", now=110.0)
    with pytest.raises(ValueError):
        rd.record_result(db, receipt["receipt_id"], "届いた")
    rd.record_result(db, receipt["receipt_id"], outbound.UNKNOWN, note="応答なし", now=120.0)
    out = rd.cancel_tx(db, rid, now=130.0)
    assert out["cancelled"] is False  # 不明は人が確かめる


def test_api_cancel_uses_the_registered_write_route(db):
    import homecare_api
    import homecare_catalog

    _patient(db)
    registry = homecare_catalog.registry(["pharmacy"])
    made = homecare_api.write(db, "reply.create",
                              {"patient_id": 1, "project_id": 55, "parent_post": "post-1",
                               "parent_version": 2, "text": "承知しました", "actor": 9},
                              registry=registry, allowed=None)
    approved = homecare_api.write(db, "reply.approve",
                                  {"reply_id": made["reply_id"], "actor": 9, "reason": "内容を確認"},
                                  registry=registry, allowed=None)
    assert approved["receipt_id"]
    out = homecare_api.write(db, "reply.cancel", {"reply_id": made["reply_id"], "actor": 9},
                             registry=registry, allowed=None)
    assert out["cancelled"] is True
    assert db.execute("SELECT state FROM reply_drafts WHERE reply_id=?",
                      (made["reply_id"],)).fetchone()["state"] == "cancelled"


def test_routes_registered():
    import homecare_api
    assert "reply-drafts" in homecare_api.READS
    for op in ("reply.create", "reply.edit", "reply.approve", "reply.cancel"):
        assert op in homecare_api.WRITES
