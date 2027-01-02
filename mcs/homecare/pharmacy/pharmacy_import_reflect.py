"""取込の記録を処方履歴へ反映する決め方（#688）。冪等性は #937 のジャーナルを通す。

- 同じ取込元・同じキーで中身が同じ記録がもう一度届いても何もしない
- キーが同じで中身が違えば訂正: 前の処方に人の手が付いていなければ書き換える。
  付いていれば書き換えず「訂正が届いた」候補に前後の違いを付ける
- 前の記録が無いのに届いた訂正・取消しは反映せず待たせる（#689 が数える）
- 同じ患者に処方元・交付日・行が同じ処方が手入力で既にあれば、処方を作らず「同じ処方の候補」にする
- やり直しは何度やっても結果が同じ（冪等キー）
- 監査の種類は手入力と見分けられる符号（pharmacy.prescription.import / import_update）
- 失敗した記録は処方も対応の表も残さず、やり直すと1回分だけ入る"""
from __future__ import annotations

import time

import homecare_import_journal as journal

IMPORT_AUDIT = "pharmacy.prescription.import"
UPDATE_AUDIT = "pharmacy.prescription.import_update"


def plan(record, prior_link, existing_human_rx, human_touched):
    """record: {record_key, content_hash, kind: new|correction|cancel, payload}。
    prior_link: 同じキーの前の反映（あれば {content_hash, prescription_id}）。
    existing_human_rx: 手入力の同じ処方の候補（あれば）。
    human_touched: 前の処方に人の手が付いているか。
    返り値は決定（何をするか）。実行は reflect が行う。"""
    if record.get("kind", "new") in ("correction", "cancel") and prior_link is None:
        return {"decision": "wait", "note": "前の記録が無い訂正・取消しは反映せず待たせます"}
    if prior_link is not None:
        if prior_link["content_hash"] == record["content_hash"]:
            return {"decision": "noop", "note": "同じ記録です。何もしません"}
        if human_touched:
            return {"decision": "correction_candidate",
                    "note": "人の手が付いているので書き換えません。「訂正が届いた」候補に前後の違いを付けます"}
        return {"decision": "correct_rewrite", "note": "人の手が付いていないので同じ行を書き換えます"}
    if existing_human_rx is not None:
        return {"decision": "duplicate_candidate",
                "note": "同じ処方が手入力で既にあります。処方は作らず候補にします",
                "choices": ["同じものとして結ぶ（中身は変えない）", "別の処方として入れる", "取り込まない"]}
    return {"decision": "create"}


def reflect(db, record, decision, writer, actor_source="pharmacy.import", now=None):
    """決定を冪等に実行する。writer(db, record) は decision に従った書込みを行い結果の辞書を返す。
    何度実行しても結果は同じ（冪等キーは source+record_key+content_hash）。"""
    now = time.time() if now is None else now
    key = f"{record['source']}:{record['record_key']}:{record['content_hash']}"
    journal.begin(db, key, record["record_key"], "rx_reflect", actor_source=actor_source, now=now)

    def _write(d):
        if decision["decision"] in ("noop", "wait", "duplicate_candidate", "correction_candidate"):
            return {"decision": decision["decision"], "written": False}  # 台帳を書かない決定
        result = writer(d, record)
        d.execute("INSERT OR IGNORE INTO pharmacy_prescription_imports"
                  " (prescription_id, record_ref, reflection_kind, idempotency_key, created_at) VALUES(?,?,?,?,?)",
                  (result["prescription_id"], record["record_key"],
                   "correction" if decision["decision"] == "correct_rewrite" else "create", key, now))
        return {"decision": decision["decision"], "written": True, **result}

    outcome = journal.apply(db, key, _write, now=now)
    outcome["idempotency_key"] = key
    outcome["audit_kind"] = UPDATE_AUDIT if decision["decision"] == "correct_rewrite" else IMPORT_AUDIT
    return outcome
