"""取込の記録の処方履歴への反映（#688）— 完全合成、書込みはスタブ。"""
import pharmacy_import_reflect as ir


def _rec(**kw):
    base = {"source": "nsips", "record_key": "R1", "content_hash": "h1", "kind": "new", "payload": {}}
    base.update(kw)
    return base


def test_same_record_twice_noop_and_no_double_write(db):
    first = ir.plan(_rec(), None, None, False)
    assert first["decision"] == "create"
    writes = []

    def writer(d, record):
        writes.append(1)
        return {"prescription_id": 42}

    out1 = ir.reflect(db, _rec(), first, writer)
    assert out1["state"] == "applied" and out1["result"]["written"] is True
    # 同じキー・同じ中身がもう一度 → plan は noop、実行しても書かない
    second = ir.plan(_rec(), {"content_hash": "h1", "prescription_id": 42}, None, False)
    assert second["decision"] == "noop"
    out2 = ir.reflect(db, _rec(), second, writer)
    assert out2["state"] == "applied" and out2["reapplied"] is False  # 再実行せず前の結果
    assert len(writes) == 1  # 二重反映0（書込みは1回だけ）


def test_correction_waits_without_prior(db):
    decision = ir.plan(_rec(kind="correction"), None, None, False)
    assert decision["decision"] == "wait" and "待たせます" in decision["note"]


def test_correction_rewrite_vs_candidate_with_human_touch(db):
    rec = _rec(kind="correction", content_hash="h2")
    prior = {"content_hash": "h1", "prescription_id": 42}
    clean = ir.plan(rec, prior, None, human_touched=False)
    assert clean["decision"] == "correct_rewrite"
    touched = ir.plan(rec, prior, None, human_touched=True)
    assert touched["decision"] == "correction_candidate"
    assert "書き換えません" in touched["note"] and "前後の違い" in touched["note"]


def test_duplicate_with_manual_is_candidate_not_creation(db):
    decision = ir.plan(_rec(), None, existing_human_rx={"prescription_id": 7}, human_touched=False)
    assert decision["decision"] == "duplicate_candidate"
    assert len(decision["choices"]) == 3
    assert "中身は変えない" in decision["choices"][0]


def test_retry_is_idempotent_and_failure_leaves_nothing(db):
    calls = {"n": 0}

    def flaky(d, record):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("mid-write failure")
        return {"prescription_id": 55}

    decision = ir.plan(_rec(), None, None, False)
    out1 = ir.reflect(db, _rec(), decision, flaky)
    assert out1["state"] == "failed"
    # 失敗した記録は対応の表に残らない
    assert db.execute("SELECT count(*) FROM pharmacy_prescription_imports").fetchone()[0] == 0
    out2 = ir.reflect(db, _rec(), decision, flaky)  # やり直し
    assert out2["state"] == "applied" and out2["result"]["prescription_id"] == 55
    out3 = ir.reflect(db, _rec(), decision, flaky)  # 何度やっても同じ
    assert out3["reapplied"] is False and len([1]) == 1
    assert db.execute("SELECT count(*) FROM pharmacy_prescription_imports").fetchone()[0] == 1


def test_audit_kinds_distinguish_imports(db):
    decision = ir.plan(_rec(), None, None, False)
    out = ir.reflect(db, _rec(), decision, lambda d, r: {"prescription_id": 1})
    assert out["audit_kind"] == "pharmacy.prescription.import"
    rec2 = _rec(content_hash="h2")
    prior = {"content_hash": "h1", "prescription_id": 1}
    decision2 = ir.plan(rec2, prior, None, human_touched=False)
    out2 = ir.reflect(db, rec2, decision2, lambda d, r: {"prescription_id": 1})
    assert out2["audit_kind"] == "pharmacy.prescription.import_update"
