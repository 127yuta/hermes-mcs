"""#726 の読取りと送信の境界の配線（完全合成、一時台帳、スタブだけ）。"""
import homecare_catalog
import homecare_links as links
import homecare_notice_drafts as notices
import homecare_outbound_sender as sender_mod
import homecare_records as records
import homecare_sendable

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
    receipt = _approved_notice(db, pid, generation)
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
