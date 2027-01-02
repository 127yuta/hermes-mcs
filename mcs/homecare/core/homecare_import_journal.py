"""取込の適用の段の冪等性と内部ジャーナル（#937）。

#632 の「重複の排除」は検疫の段で同じファイルの再受付を除くもの。このジャーナルは**適用の段**で
再実行・途中停止からの二重反映を防ぐ。両方必要で、どちらかで代替しない。
- 受領（意図）と適用を分けて記録し、途中停止後の再開で 適用済み・未適用・失敗を判別できる
- 適用と状態の翻訳は1つのトランザクション——反映後応答前の停止でも二重反映にならない
- 1件ごとの失敗とバッチ全体の失敗を区別する（取込種別ごと）
- 人でない実行者の監査に source と冪等キーが残る
- 失敗した行を自動で正しいデータへ推測修正しない"""
from __future__ import annotations

import json
import time


def begin(db, idempotency_key, record_ref, action, actor_source="system", now=None):
    """意図を記録する。同じ鍵があれば新たに作らず今の状態を返す（重複した意図は増やさない）。"""
    now = time.time() if now is None else now
    existing = db.execute("SELECT * FROM import_journal WHERE idempotency_key=?", (idempotency_key,)).fetchone()
    if existing is not None:
        return dict(existing)
    db.execute("INSERT INTO import_journal(idempotency_key, record_ref, action, state, actor_source, created_at, updated_at)"
               " VALUES(?,?,?,'received',?,?,?)", (idempotency_key, record_ref, action, actor_source, now, now))
    db.commit()
    return dict(db.execute("SELECT * FROM import_journal WHERE idempotency_key=?", (idempotency_key,)).fetchone())


def apply(db, idempotency_key, apply_fn, now=None):
    """冪等キーつきの適用。state=applied なら再実行せず前の結果を返す（二重反映0）。
    received（=前回の途中停止）か failed なら apply_fn を実行し、結果と状態の翻訳を同じトランザクションで
    記録する。apply_fn(db) は台帳への書込みを行い、結果の辞書を返す。例外は失敗として記録して再送出しない。"""
    now = time.time() if now is None else now
    row = db.execute("SELECT * FROM import_journal WHERE idempotency_key=?", (idempotency_key,)).fetchone()
    if row is None:
        raise ValueError("unknown_key")
    if row["state"] == "applied":
        return {"state": "applied", "result": json.loads(row["result_json"]), "reapplied": False}
    try:
        result = apply_fn(db)
        db.execute("UPDATE import_journal SET state='applied', result_json=?, attempts=attempts+1,"
                   " failure_code=NULL, updated_at=? WHERE idempotency_key=?",
                   (json.dumps(result or {}), now, idempotency_key))
        db.commit()  # 適用と翻訳は同じトランザクション——ここで止まっても両方残るか両方残らない
        return {"state": "applied", "result": result, "reapplied": row["state"] == "received" and row["attempts"] > 0}
    except Exception as exc:
        db.rollback()
        db.execute("UPDATE import_journal SET state='failed', failure_code=?, attempts=attempts+1, updated_at=?"
                   " WHERE idempotency_key=?", (type(exc).__name__[:60], now, idempotency_key))
        db.commit()
        return {"state": "failed", "failure_code": type(exc).__name__[:60]}


def resume_pending(db):
    """再開の判別: 適用済み・未適用（received のまま=途中停止）・失敗を分けて返す。"""
    rows = db.execute("SELECT idempotency_key, record_ref, action, state, attempts FROM import_journal"
                      " WHERE state IN ('received','failed') ORDER BY journal_id").fetchall()
    return {"unapplied": [dict(r) for r in rows if r["state"] == "received"],
            "failed": [dict(r) for r in rows if r["state"] == "failed"],
            "note": "受領のままのものは途中停止です。失敗とは区別します。失敗した行を推測で修正しません"}


def apply_batch(db, entries, mode, now=None):
    """entries: [(idempotency_key, apply_fn)]。mode: 'per_record' は1件の失敗だけ保留にして他を進める、
    'all_or_nothing' は1件の失敗で残りを進めない（進めた分はジャーナルどおり）。"""
    outcomes = []
    for key, fn in entries:
        outcome = apply(db, key, fn, now=now)
        outcomes.append({"key": key, **outcome})
        if mode == "all_or_nothing" and outcome["state"] == "failed":
            outcomes.append({"key": None, "state": "batch_aborted",
                             "note": "残りは進めていません。適用済み・未適用はジャーナルで判別できます"})
            break
    return outcomes
