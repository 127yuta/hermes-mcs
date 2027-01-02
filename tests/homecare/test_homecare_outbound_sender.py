"""送信の処理の境界（#942 の配線）— 完全合成、一時台帳、スタブだけ。"""
import homecare_notice_drafts as notices
import homecare_outbound_send as outbound
import homecare_outbound_sender as sender_mod
import homecare_reply_drafts as replies

CFG_ON = {"outbound_post": {"enabled": True}}
CFG_OFF = {}


def _notice(db, pid=1):
    db.execute("INSERT OR IGNORE INTO patients(patient_id, name, phone, created_at, updated_at)"
               " VALUES(?, '患者', '000', 0, 0)", (pid,))
    db.commit()
    notices.generate(db, pid, "2027-01-10",
                     notified={"time_slot": "10:00", "day": "2027-01-10"},
                     current={"time_slot": "13:00", "day": "2027-01-10"},
                     office_name="合成薬局", schedule_version=3, now=100.0)
    draft = notices.list_drafts(db)[0]
    return notices.approve_tx(db, draft["draft_id"], approver="s1", reason="r", now=110.0)


def test_disabled_by_default(db, tmp_path):
    receipt = _notice(db)
    out = sender_mod.run_once(db, lambda r: "ok", str(tmp_path / "w"), cfg=CFG_OFF, now=200.0)
    assert out[0]["skipped"] is True
    # 受付は accepted のまま（送られていない）
    row = db.execute("SELECT state FROM notice_receipts WHERE receipt_id=?",
                     (receipt["receipt_id"],)).fetchone()
    assert row["state"] == "accepted"


def test_no_sender_boundary_is_honest(db, tmp_path):
    _notice(db)
    out = sender_mod.run_once(db, None, str(tmp_path / "w"), cfg=CFG_ON, now=200.0)
    assert "未実装" in out[0]["note"]


def test_single_attempt_and_witness_blocks_resend(db, tmp_path):
    receipt = _notice(db)
    calls = []
    def stub(rec):
        calls.append(rec["receipt_id"])
        return "ok"
    wdir = str(tmp_path / "w")
    out = sender_mod.run_once(db, stub, wdir, cfg=CFG_ON, now=200.0)
    assert out[0]["result"] == outbound.HANDED and len(calls) == 1
    # witness が送る前に書かれ、結果で更新される
    witness = sender_mod.read_witness(wdir, receipt["receipt_id"])
    assert witness["state"] == outbound.HANDED and "body" not in witness
    # DB を復元したつもりで receipts だけ元に戻っても、witness があれば送り直さない
    db.execute("UPDATE notice_receipts SET state='accepted' WHERE receipt_id=?", (receipt["receipt_id"],))
    db.commit()
    out = sender_mod.run_once(db, stub, wdir, cfg=CFG_ON, now=300.0)
    assert out[0]["skipped"] is True and len(calls) == 1  # 再送0


def test_unknown_not_retried_and_reconcile_is_readonly(db, tmp_path):
    receipt = _notice(db)
    wdir = str(tmp_path / "w")
    out = sender_mod.run_once(db, lambda r: "lost", wdir, cfg=CFG_ON, now=200.0)
    assert out[0]["result"] == outbound.UNKNOWN
    # 照合で確定しない分は不明のまま、人が確かめる一覧へ
    res = sender_mod.reconcile(db, lambda r: None, wdir, now=300.0)
    assert res["resolved"] == [] and len(res["review"]) == 1
    # 照合で渡したと分かれば確定する
    res = sender_mod.reconcile(db, lambda r: outbound.HANDED, wdir, now=310.0)
    assert res["resolved"][0]["resolved"] == outbound.HANDED


def test_precheck_refusal_sends_nothing(db, tmp_path):
    receipt = _notice(db)
    calls = []
    checkers = {"notice": lambda r: "宛先が確かめられません"}
    out = sender_mod.run_once(db, lambda r: calls.append(1) or "ok", str(tmp_path / "w"),
                              cfg=CFG_ON, now=200.0, checkers=checkers)
    assert out[0]["sent"] is False and calls == []
    assert sender_mod.read_witness(str(tmp_path / "w"), receipt["receipt_id"]) is None


def test_reply_receipts_same_boundary(db, tmp_path):
    db.execute("INSERT OR IGNORE INTO patients(patient_id, name, phone, created_at, updated_at)"
               " VALUES(1, '患者', '000', 0, 0)")
    db.commit()
    rid = replies.create_tx(db, 1, 55, "post-1", 2, "承知しました", now=100.0)["reply_id"]
    receipt = replies.approve_tx(db, rid, approver="s1", reason="r", now=110.0)
    out = sender_mod.run_once(db, lambda r: "ok", str(tmp_path / "w"), cfg=CFG_ON, now=200.0)
    assert out[0]["result"] == outbound.HANDED
    row = db.execute("SELECT state FROM reply_receipts WHERE receipt_id=?",
                     (receipt["receipt_id"],)).fetchone()
    assert row["state"] == "sent"
