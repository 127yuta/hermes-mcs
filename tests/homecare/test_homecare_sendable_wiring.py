"""#726 の読取りと送信の境界の配線（完全合成、一時台帳、スタブだけ）。"""
import homecare_catalog
import homecare_links as links
import homecare_notice_drafts as notices
import homecare_reply_drafts as replies
import homecare_outbound_sender as sender_mod
import homecare_records as records

REGISTRY = homecare_catalog.registry(["pharmacy"])
ROOM = {"project_id": 55, "patient_name": "合成 花子", "project_type": "patient", "is_archived": 0,
        "fetch_state": "ok"}
CFG_ON = {"outbound_post": {"enabled": True}}


def _world(db):
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ", "phone": "0"},
                         actor=actor, registry=REGISTRY)["patient_id"]
    return actor, pid


def _approved_notice(db, pid, generation):
    notices.generate(db, pid, "2027-01-10",
                     notified={"time_slot": "10:00", "day": "2027-01-10"},
                     current={"time_slot": "13:00", "day": "2027-01-10"},
                     office_name="合成薬局", schedule_version=3, now=100.0,
                     link_generation=generation)
    draft = notices.list_drafts(db)[-1]
    return notices.approve_tx(db, draft["draft_id"], approver="s1", reason="r", now=110.0)


def test_sendable_room_passes_precheck(db, tmp_path):
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    generation = links.history_heads(db, patient_id=pid)[pid]
    _approved_notice(db, pid, generation)
    calls = []
    checkers = sender_mod.sendable_checker(db, [ROOM])
    out = sender_mod.run_once(db, lambda r: calls.append(1) or "ok", str(tmp_path / "w"),
                              cfg=CFG_ON, now=200.0, checkers=checkers)
    assert out[0]["result"] == "渡した" and len(calls) == 1


def test_unlink_or_rejoin_bumps_generation_and_blocks_stale_draft(db, tmp_path):
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    generation = links.history_heads(db, patient_id=pid)[pid]
    receipt = _approved_notice(db, pid, generation)
    # 解除（または再参加）で世代が進む
    links.unlink(db, pid, 55, actor=actor)
    calls = []
    out = sender_mod.run_once(db, lambda r: calls.append(1) or "ok", str(tmp_path / "w"),
                              cfg=CFG_ON, now=200.0, checkers=sender_mod.sendable_checker(db, [ROOM]))
    assert out[0]["sent"] is False and "古い下書き" in out[0]["refused"] and calls == []
    assert sender_mod.read_witness(str(tmp_path / "w"), receipt["receipt_id"]) is None


def test_unsendable_room_refuses_with_reason(db, tmp_path):
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    generation = links.history_heads(db, patient_id=pid)[pid]
    _approved_notice(db, pid, generation)
    archived = dict(ROOM, is_archived=1)
    out = sender_mod.run_once(db, lambda r: "ok", str(tmp_path / "w"), cfg=CFG_ON, now=200.0,
                              checkers=sender_mod.sendable_checker(db, [archived]))
    assert out[0]["sent"] is False and "inactive" in out[0]["refused"]


def test_unbound_generation_refuses(db, tmp_path):
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    _approved_notice(db, pid, None)  # 世代を結ばない下書き
    out = sender_mod.run_once(db, lambda r: "ok", str(tmp_path / "w"), cfg=CFG_ON, now=200.0,
                              checkers=sender_mod.sendable_checker(db, [ROOM]))
    assert out[0]["sent"] is False and "世代" in out[0]["refused"]


def test_same_room_lost_response_room_change_and_internal_reference(db, tmp_path):
    """同じ部屋で、内部参考案の送信0・手書き返信の応答消失・部屋変更を通す。"""
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    generation = links.history_heads(db, patient_id=pid)[pid]
    notice_receipt = _approved_notice(db, pid, generation)
    try:
        replies.create_tx(db, pid, 55, "post-ref", 2, "内部参考の案", machine_generated=True,
                          link_generation=generation, now=100.0)
        assert False
    except ValueError as e:
        assert str(e) == "approval_required"
    assert db.execute("SELECT COUNT(*) c FROM reply_receipts").fetchone()["c"] == 0

    first = replies.create_tx(db, pid, 55, "post-1", 2, "承知しました",
                              link_generation=generation, now=101.0)["reply_id"]
    first_receipt = replies.approve_tx(db, first, approver="s1", reason="r", now=111.0)
    calls = []
    def stub(receipt):
        calls.append(receipt["receipt_id"])
        return "lost" if receipt["receipt_id"] == first_receipt["receipt_id"] else "ok"
    out = sender_mod.run_once(db, stub, str(tmp_path / "w"), cfg=CFG_ON, now=200.0,
                              checkers=sender_mod.sendable_checker(db, [ROOM]))
    assert calls == [notice_receipt["receipt_id"], first_receipt["receipt_id"]]
    assert {row["result"] for row in out} == {"渡した", "不明"}
    assert db.execute("SELECT state FROM reply_receipts WHERE receipt_id=?",
                      (first_receipt["receipt_id"],)).fetchone()["state"] == "unknown"
    review = sender_mod.reconcile(db, lambda receipt: None, str(tmp_path / "w"), now=210.0)["review"]
    assert [row["receipt_id"] for row in review] == [first_receipt["receipt_id"]]

    second = replies.create_tx(db, pid, 55, "post-2", 2, "確認して連絡します",
                               link_generation=generation, now=211.0)["reply_id"]
    replies.approve_tx(db, second, approver="s1", reason="r", now=212.0)
    links.unlink(db, pid, 55, actor=actor)
    calls.clear()
    out = sender_mod.run_once(db, stub, str(tmp_path / "w"), cfg=CFG_ON, now=220.0,
                              checkers=sender_mod.sendable_checker(db, [ROOM]))
    assert calls == [], "応答不明と部屋変更後の古い承認は送り直さない"
    assert any(row.get("refused") and "古い下書き" in row["refused"] for row in out)
    assert db.execute("SELECT COUNT(*) c FROM reply_drafts WHERE body LIKE '内部参考%'").fetchone()["c"] == 0
