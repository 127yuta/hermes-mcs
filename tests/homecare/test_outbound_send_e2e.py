"""#942 外部送信の停止・再開・重複防止のE2E（完全合成・スタブのみ）。"""
import homecare_outbound_send as ob


def _intent(rid, dest="room-1", body="1月10日午前", version=3, **over):
    base = dict(destination=dest, body=body, record_version=version,
                approver="staff-2", reason="家族の依頼", receipt_id=rid,
                approved_at=100.0, expires_at=10_000.0, now=100.0)
    base.update(over)
    return ob.make_intent(**base)


def test_no_approval_no_send():
    try:
        ob.make_intent(destination="r", body="b", record_version=1, approver="",
                       reason="", receipt_id="x", approved_at=0, expires_at=None)
        assert False
    except ValueError as e:
        assert str(e) == "approval_required"


def test_restart_with_success_unsent_unknown_resends_none():
    """追加の受入条件: 3件中成功1・未送信1・応答不明1で再起動。成功と不明の再送0。"""
    calls = []
    def sender(dest, body):
        calls.append(dest)
        return "ok"
    ok = ob.execute(_intent("r1"), sender, current_destination="room-1",
                    current_version=3, now=200.0)
    assert ok["result"] == ob.HANDED
    unknown = ob.execute(_intent("r2"), lambda d, b: "lost", current_destination="room-1",
                         current_version=3, now=200.0)
    assert unknown["result"] == ob.UNKNOWN and unknown["attempted"] is True
    unsent = _intent("r3")
    calls.clear()
    ledger = {"r1": ob.HANDED, "r2": ob.UNKNOWN}
    resumed, review = ob.resume([ok, unknown, unsent], sender, now=300.0, ledger=ledger)
    sent_dests = calls  # 再開で送ったのは未送信の1件だけ
    assert sent_dests == ["room-1"]
    assert sum(1 for i in resumed if i["result"] == ob.HANDED) == 2
    assert any(r["receipt_id"] == "r2" for r in review)  # 不明は人が確かめる一覧へ
    # 成功と不明は二度と送らない
    again, _ = ob.resume(resumed, sender, now=400.0, ledger=dict(ledger, r3=ob.HANDED))
    assert len(calls) == 1


def test_unknown_inquiry_resolves_only_with_evidence():
    unknown = {**_intent("r9"), "attempted": True, "result": ob.UNKNOWN, "state": "unknown"}
    out, review = ob.resume([unknown], None, inquire=lambda i: None, now=1.0,
                            ledger={"r9": ob.UNKNOWN})
    assert out[0]["result"] == ob.UNKNOWN and review  # 照合不能なら不明を維持
    out, review = ob.resume([unknown], None, inquire=lambda i: ob.HANDED, now=1.0,
                            ledger={"r9": ob.UNKNOWN})
    assert out[0]["result"] == ob.HANDED and not review


def test_stale_approval_not_used():
    intent = _intent("r5")
    out = ob.execute(intent, lambda d, b: "ok", current_destination="room-1",
                     current_version=4, now=200.0)  # 予定の版が変わった
    assert out["result"] == ob.REJECTED and out["state"] == "stale"
    assert not out.get("attempted")
    out = ob.execute(intent, lambda d, b: "ok", current_destination="room-2",
                     current_version=3, now=200.0)  # 宛先が変わった
    assert out["state"] == "stale"
    expired = ob.execute(intent, lambda d, b: "ok", current_destination="room-1",
                         current_version=3, now=20_000.0)  # 期限切れ
    assert expired["state"] == "stale"


def test_stop_release_alone_does_not_batch_resend():
    held = ob.execute(_intent("r7"), lambda d, b: "ok", current_destination="room-1",
                      current_version=3, now=1.0, stopped={"pause_route"})
    assert held["state"] == "held" and not held.get("attempted")
    # 解除後も resume の検査を通るまで送らない（execute を直接呼ばない設計）
    assert "解除だけでは再送しません" in held["note"]


def test_cancel_and_consent_withdrawal_reach_delivery():
    intent = _intent("r8")
    cancelled = ob.cancel_before_send(intent)
    assert cancelled["state"] == "cancelled"
    out = ob.execute(cancelled, lambda d, b: "ok", current_destination="room-1",
                     current_version=3, now=200.0, consent_valid=False)
    assert out["result"] == ob.REJECTED  # 同意撤回は配送へ反映
    sent = ob.execute(intent, lambda d, b: "ok", current_destination="room-1",
                    current_version=3, now=200.0)
    still = ob.cancel_before_send(sent)  # 試行済みは取消しない
    assert still["state"] == "sent"
