"""定期の送信境界（homecare_outbound_tick）の合成検証。"""
import homecare_catalog
import homecare_links as links
import homecare_notice_drafts as notices
import homecare_outbound_tick as tick_mod
import homecare_records as records

REGISTRY = homecare_catalog.registry(["pharmacy"])
ROOM = {"project_id": 55, "patient_name": "合成 花子", "project_type": "patient", "is_archived": 0,
        "fetch_state": "ok"}
CFG_ON = {"outbound_post": {"enabled": True}}


def _db(tmp_path):
    import homecare_store
    return homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)


def _world(db):
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ", "phone": "0"},
                         actor=actor, registry=REGISTRY)["patient_id"]
    return actor, pid


def _approved(db, pid, generation):
    notices.generate(db, pid, "2027-01-10",
                     notified={"time_slot": "10:00", "day": "2027-01-10"},
                     current={"time_slot": "13:00", "day": "2027-01-10"},
                     office_name="合成薬局", schedule_version=3, now=100.0,
                     link_generation=generation)
    draft = notices.list_drafts(db)[-1]
    return notices.approve_tx(db, draft["draft_id"], approver="s1", reason="r", now=110.0)


def test_disabled_config_is_silent_noop(tmp_path):
    db = _db(tmp_path)
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    out = tick_mod.tick(db, cfg={}, witness_dir=str(tmp_path / "w"), now=200.0)
    assert out["results"] == [{"skipped": True, "note": "既定は無効です。明示の有効化が要ります。"}]
    assert db.execute("SELECT COUNT(*) c FROM notice_receipts").fetchone()["c"] == 0
    db.close()


def test_missing_sender_sends_nothing(tmp_path):
    db = _db(tmp_path)
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    generation = links.history_heads(db, patient_id=pid)[pid]
    _approved(db, pid, generation)
    out = tick_mod.tick(db, cfg=CFG_ON, witness_dir=str(tmp_path / "w"), now=200.0)
    assert out["results"] == [{"skipped": True, "note": "送信の境界（sender）が未実装です。"}]
    assert not (tmp_path / "w").exists() or not list((tmp_path / "w").glob("outbound-*"))
    db.close()


def test_stub_sender_passes_wired_checker(tmp_path):
    db = _db(tmp_path)
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    generation = links.history_heads(db, patient_id=pid)[pid]
    _approved(db, pid, generation)
    calls = []
    out = tick_mod.tick(db, cfg=CFG_ON, witness_dir=str(tmp_path / "w"), now=200.0,
                        sender=lambda r: calls.append(1) or "ok", rooms=[ROOM])
    assert out["results"][0]["result"] == "渡した" and len(calls) == 1
    db.close()


def test_reconcile_leaves_unknown_in_review(tmp_path):
    db = _db(tmp_path)
    actor, pid = _world(db)
    links.link(db, pid, 55, actor=actor)
    generation = links.history_heads(db, patient_id=pid)[pid]
    receipt = _approved(db, pid, generation)
    import homecare_outbound_send as outbound
    notices.record_result(db, receipt["receipt_id"], outbound.UNKNOWN, now=150.0)
    out = tick_mod.tick(db, cfg=CFG_ON, witness_dir=str(tmp_path / "w"), now=200.0)
    assert out["reviewed"] == 0
    assert out["in_review"] == 1  # 確定しない分は人の一覧に残る
    db.close()
