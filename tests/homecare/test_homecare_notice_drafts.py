"""#674/#677 配線: 知らせの下書きの台帳と承認の受付（完全合成、一時台帳）。"""
import homecare_notice_drafts as nd
import homecare_outbound_send as outbound


def _patient(db, pid=1):
    db.execute("INSERT OR IGNORE INTO patients(patient_id, name, phone, created_at, updated_at)"
               " VALUES(?, '患者', '000', 0, 0)", (pid,))
    db.execute("INSERT OR IGNORE INTO staff(staff_id, name, created_at, updated_at) VALUES(9, '職員', 0, 0)")
    db.commit()


def _link(db, pid=1, project=55):
    db.execute("INSERT INTO patient_mcs_links(patient_id, project_id, action, reason, actor_staff_id, at)"
               " VALUES(?, ?, 'link', '', 9, 0)", (pid, project))
    db.commit()


def _gen(db, before="10:00", after="13:00", version=3, pid=1):
    return nd.generate(db, pid, "2027-01-10",
                       notified={"time_slot": before, "day": "2027-01-10"},
                       current={"time_slot": after, "day": "2027-01-10"},
                       office_name="合成薬局", schedule_version=version, now=100.0)


def test_generate_bundles_one_per_patient_day(db):
    _patient(db)
    _link(db)
    out = _gen(db)
    assert out["drafted"] and not out["bundled"]
    # さらに変更: 新しく作らず束ねて更新（前の案内に乗せる）
    out2 = nd.generate(db, 1, "2027-01-10",
                       notified={"time_slot": "10:00", "day": "2027-01-10"},
                       current={"time_slot": "15:00", "day": "2027-01-10"},
                       office_name="合成薬局", schedule_version=4, now=110.0)
    assert out2["bundled"] is True
    rows = nd.list_drafts(db, day="2027-01-10")
    assert len(rows) == 1 and rows[0]["time_after"] == "15:00" and rows[0]["project_id"] == 55


def test_resolved_diff_obsoletes_but_protects_hand_edited(db):
    _patient(db)
    _gen(db)
    # 10時→13時案→10時確定: 差が解消で不要の明示
    out = nd.generate(db, 1, "2027-01-10",
                      notified={"time_slot": "10:00", "day": "2027-01-10"},
                      current={"time_slot": "10:00", "day": "2027-01-10"},
                      office_name="合成薬局", schedule_version=5, now=120.0)
    assert out.get("obsoleted")
    # 手編集は protected
    _gen(db, version=6)
    rows = nd.list_drafts(db, states=("unsent",))
    nd.edit_tx(db, rows[0]["draft_id"], "手で直した文", actor="s1", now=130.0)
    out = nd.generate(db, 1, "2027-01-10",
                      notified={"time_slot": "10:00", "day": "2027-01-10"},
                      current={"time_slot": "10:00", "day": "2027-01-10"},
                      office_name="合成薬局", schedule_version=7, now=140.0)
    assert out.get("kept") and "一括で破棄しません" in out["note"]


def test_approval_binding_and_double_submit(db):
    _patient(db)
    _gen(db)
    draft = nd.list_drafts(db)[0]
    first = nd.approve_tx(db, draft["draft_id"], approver="s1", reason="家族の依頼", now=200.0)
    assert first["duplicate"] is False
    # approved 以降は再承認できない（二重の受付を作らない）
    try:
        nd.approve_tx(db, draft["draft_id"], approver="s2", reason="x", now=201.0)
        assert False
    except ValueError as e:
        assert str(e) == "not_approvable"
    # 同じ内容で別draftがあれば受付の重複を防ぐ
    assert first["receipt_id"]


def test_approved_but_unsent_notice_can_be_cancelled(db):
    _patient(db)
    _gen(db)
    draft = nd.list_drafts(db)[0]
    receipt = nd.approve_tx(db, draft["draft_id"], approver="s1", reason="r", now=200.0)
    out = nd.cancel_tx(db, draft["draft_id"], now=210.0)
    assert out["cancelled"] is True
    assert db.execute("SELECT state FROM notice_drafts WHERE draft_id=?",
                      (draft["draft_id"],)).fetchone()["state"] == "cancelled"
    assert db.execute("SELECT state FROM notice_receipts WHERE receipt_id=?",
                      (receipt["receipt_id"],)).fetchone()["state"] == "cancelled"


def test_stale_approval_listed_after_version_change(db):
    _patient(db)
    _gen(db, version=3)
    draft = nd.list_drafts(db)[0]
    nd.approve_tx(db, draft["draft_id"], approver="s1", reason="r", now=200.0)
    stale = nd.stale_approvals(db, {draft["draft_id"]: 4})
    assert len(stale) == 1 and stale[0]["stale_version"] == 3
    assert nd.stale_approvals(db, {draft["draft_id"]: 3}) == []


def test_cancel_only_before_trial_and_result_words(db):
    _patient(db)
    _gen(db)
    draft = nd.list_drafts(db)[0]
    receipt = nd.approve_tx(db, draft["draft_id"], approver="s1", reason="r", now=200.0)
    nd.record_result(db, receipt["receipt_id"], outbound.UNKNOWN, note="応答なし", now=210.0)
    out = nd.cancel_tx(db, draft["draft_id"], now=220.0)
    assert out["cancelled"] is False  # 結果不明は取消さない（人が確かめる）
    try:
        nd.record_result(db, receipt["receipt_id"], "届いた")  # 3語以外は受け付けない
        assert False
    except ValueError:
        pass


def test_basis_unknown_creates_nothing(db):
    _patient(db)
    out = nd.generate(db, 1, "2027-01-10", notified={"basis_unknown": True},
                      current={"time_slot": "13:00", "day": "2027-01-10"},
                      office_name="合成薬局", schedule_version=3, now=100.0)
    assert out["drafted"] is False and out["reason"] == "basis_unknown"
    assert nd.list_drafts(db) == []


def test_api_cancel_uses_the_registered_write_route(db):
    import homecare_api
    import homecare_catalog

    _patient(db)
    _gen(db)
    draft = nd.list_drafts(db)[0]
    registry = homecare_catalog.registry(["pharmacy"])
    approved = homecare_api.write(db, "notice-draft.approve",
                                  {"draft_id": draft["draft_id"], "actor": 9, "reason": "内容を確認"},
                                  registry=registry, allowed=None)
    assert approved["receipt_id"]
    out = homecare_api.write(db, "notice-draft.cancel", {"draft_id": draft["draft_id"], "actor": 9},
                             registry=registry, allowed=None)
    assert out["cancelled"] is True
    assert nd.list_drafts(db, states=("cancelled",))[0]["draft_id"] == draft["draft_id"]


def test_routes_registered():
    import homecare_api
    assert "notice-drafts" in homecare_api.READS
    for op in ("notice.generate", "notice-draft.edit", "notice-draft.approve", "notice-draft.cancel"):
        assert op in homecare_api.WRITES
