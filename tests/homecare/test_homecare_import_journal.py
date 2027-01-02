"""取込の適用の冪等性とジャーナル（#937）— 完全合成、途中停止の再現。"""
import homecare_import_journal as ij


def test_double_apply_never_double_reflects(db):
    db.execute("CREATE TABLE IF NOT EXISTS probe (n INTEGER)")
    ij.begin(db, "key-1", "src/rec1", "rx_reflect")
    count = {"n": 0}

    def write(d):
        count["n"] += 1
        d.execute("INSERT INTO probe VALUES(1)")
        return {"rows": 1}

    first = ij.apply(db, "key-1", write)
    second = ij.apply(db, "key-1", write)  # 同じ取込を2回実行
    assert first["state"] == "applied" and second["state"] == "applied"
    assert count["n"] == 1  # 二重反映0
    assert db.execute("SELECT count(*) FROM probe").fetchone()[0] == 1


def test_crash_resume_distinguishes_states(db):
    ij.begin(db, "key-crash", "src/rec2", "rx_reflect")
    ij.begin(db, "key-ok", "src/rec3", "rx_reflect")
    ij.apply(db, "key-ok", lambda d: {"done": True})
    found = ij.resume_pending(db)
    assert [r["idempotency_key"] for r in found["unapplied"]] == ["key-crash"]  # received のまま=途中停止
    assert found["failed"] == []
    # 再開: 未適用のものを適用できる
    out = ij.apply(db, "key-crash", lambda d: {"resumed": True})
    assert out["state"] == "applied"
    assert ij.resume_pending(db)["unapplied"] == []


def test_failure_recorded_and_retryable_not_silent(db):
    ij.begin(db, "key-bad", "src/rec4", "rx_reflect")

    def broken(d):
        raise KeyError("bad row")

    out = ij.apply(db, "key-bad", broken)
    assert out["state"] == "failed" and out["failure_code"] == "KeyError"
    found = ij.resume_pending(db)
    assert [r["idempotency_key"] for r in found["failed"]] == ["key-bad"]
    assert "推測で修正しません" in found["note"]
    # 失敗は再試行できる（人が直した後）
    assert ij.apply(db, "key-bad", lambda d: {"fixed": True})["state"] == "applied"


def test_batch_modes(db):
    entries = [("b1", lambda d: {"ok": 1}),
               ("b2", lambda d: 1 / 0),
               ("b3", lambda d: {"ok": 3})]
    for key, _ in entries:
        ij.begin(db, key, "src/x", "rx_reflect")
    per = ij.apply_batch(db, entries, "per_record")
    states = [o["state"] for o in per]
    assert states == ["applied", "failed", "applied"]  # 1件だけ保留にして他を進める
    # all_or_nothing は失敗で残りを進めない
    entries2 = [("c1", lambda d: 1 / 0), ("c2", lambda d: {"ok": 2})]
    for key, _ in entries2:
        ij.begin(db, key, "src/y", "rx_reflect")
    out = ij.apply_batch(db, entries2, "all_or_nothing")
    assert out[-1]["state"] == "batch_aborted"
    row = db.execute("SELECT state FROM import_journal WHERE idempotency_key='c2'").fetchone()
    assert row["state"] == "received"  # 手つかずで判別できる


def test_audit_fields(db):
    ij.begin(db, "key-audit", "src/rec9", "rx_reflect", actor_source="system:nsips")
    row = db.execute("SELECT actor_source, idempotency_key FROM import_journal WHERE idempotency_key='key-audit'").fetchone()
    assert row["actor_source"] == "system:nsips"  # 人でない実行者の監査に source と冪等キー
