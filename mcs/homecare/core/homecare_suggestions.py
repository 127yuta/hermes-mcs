"""候補（確認待ちの提案）の器（#631）。採用は homecare_api.write と同じ入口を同じ取引で通す。

行の削除と内容の書換えは台帳が拒む。変わるのは状態と決定の記録だけ。同じ重複の鍵の候補は再び作らない。
"""
import json
import time

import homecare_links
import homecare_records as records
import homecare_states
from homecare_store import Conflict, audit
from mcs_util import positive

STATUSES = {"pending": "確認待ち", "adopted": "採用", "rejected": "不採用"}
REJECT_REASONS = {"incorrect": "内容が違う", "duplicate": "重複している", "not_needed": "必要ない",
                  "unclear": "投稿では分からない", "other": "その他"}
MANUAL = "manual"  # mechanism of a staff proposal: its kind is text the caller chose, not a code we declared
RETENTION_DAYS = 90  # 確認待ちのまま画面から外れるまでの目安。記録は消さない


def _json(value, field, limit=8000):
    if not isinstance(value, (dict, list)):
        raise records.InvalidFields([field])
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(text) > limit:
        raise records.InvalidFields([field])
    return text


def propose_tx(db, kind, patient_id, payload, evidence, dedupe_key, *, mechanism="", actor=None):
    """Offer a candidate; an existing dedupe key returns the stored row unchanged (never revived, never duplicated)."""
    if not db.in_transaction:
        raise RuntimeError("suggestion write outside transaction")
    if not isinstance(kind, str) or not 1 <= len(kind) <= 60:
        raise records.InvalidFields(["kind"])
    if patient_id is not None and not positive(patient_id):
        raise records.InvalidFields(["patient_id"])
    if not isinstance(dedupe_key, str) or not 8 <= len(dedupe_key) <= 200:
        raise records.InvalidFields(["dedupe_key"])
    payload_text, evidence_text = _json(payload, "payload"), _json(evidence, "evidence")
    existing = db.execute("SELECT * FROM suggestions WHERE dedupe_key=?", (dedupe_key,)).fetchone()
    if existing is not None:
        return {"record": dict(existing), "reused": True}
    db.execute("INSERT INTO suggestions(kind,patient_id,payload_json,evidence_json,dedupe_key,mechanism,"
               "created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
               (kind, patient_id, payload_text, evidence_text, dedupe_key, mechanism or "", actor, time.time()))
    row = db.execute("SELECT * FROM suggestions WHERE suggestion_id=last_insert_rowid()").fetchone()
    audit(db, actor, "suggestion.propose", row["suggestion_id"], None,
          {"kind": kind, "dedupe_key": dedupe_key[:32]})
    return {"record": dict(row), "reused": False}


def _row(db, suggestion_id):
    row = db.execute("SELECT * FROM suggestions WHERE suggestion_id=?", (suggestion_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def pending(db, *, patient_id=None, kind=None, limit=100, patient_ids=None, before=None, allowed_projects=None,
            scope_patients=None):
    """Open candidates for the board; rows older than the retention guide stay in the ledger but leave the list.

    ``scope_patients`` is the launch scope's patient set (None for the whole office): a candidate about a patient
    is listed only while that patient is in scope, the same rule its accept/reject writes apply (#1206).
    Candidates naming no patient keep their existing rule."""
    query = ("SELECT s.*, p.name AS patient_name, p.version AS patient_version "
             "FROM suggestions s LEFT JOIN patients p USING(patient_id) WHERE s.status='pending' AND s.created_at>=?")
    args = [time.time() - RETENTION_DAYS * 86400]
    if allowed_projects is not None:
        # Filter before pagination. Neither the original evidence nor a post-based dedupe key may escape.
        query += (" AND (json_extract(s.evidence_json,'$.project_id') IS NULL OR "
                  "json_extract(s.evidence_json,'$.project_id') IN (SELECT value FROM json_each(?)))")
        args.append(json.dumps(sorted(allowed_projects)))
    if scope_patients is not None:
        inside, inside_args = homecare_links.patients_clause(scope_patients, "s.patient_id")
        query += f" AND (s.patient_id IS NULL OR ({inside.strip().removeprefix('AND ')}))"
        args.extend(inside_args)
    if patient_id is not None:
        query += " AND s.patient_id=?"
        args.append(patient_id)
    if kind is not None:
        query += " AND s.kind=?"
        args.append(kind)
    if patient_ids is not None:
        if not patient_ids:
            return []
        query += f" AND s.patient_id IN ({','.join('?' for _ in patient_ids)})"
        args.extend(patient_ids)
    if before is not None:
        query += (" AND (s.created_at, s.suggestion_id) < "
                  "(SELECT created_at, suggestion_id FROM suggestions WHERE suggestion_id=?)")
        args.append(before)
    query += " ORDER BY s.created_at DESC, s.suggestion_id DESC LIMIT ?"
    args.append(limit)
    rows = []
    for row in db.execute(query, args):
        item = dict(row)
        item["payload"] = json.loads(row["payload_json"])
        item["evidence"] = json.loads(row["evidence_json"])
        payload = item["payload"]
        if isinstance(payload, dict) and payload.get("op") == "visit.update":
            body = payload.get("body")
            if (isinstance(body, dict) and type(body.get("id")) is int
                    and 0 < body["id"] < 2**63):
                visit = db.execute(
                    "SELECT visit_id,patient_id,visit_date,start_time,staff_id,kind,status,version "
                    "FROM visits WHERE visit_id=? AND patient_id=?", (body["id"], row["patient_id"])).fetchone()
                if visit:
                    item["visit"] = dict(visit)
        rows.append(item)
    return rows


def decide_tx(db, suggestion_id, status, *, expected_version, actor, reason="", note="", adopted_record=None):
    """The only state change a candidate allows; the trigger keeps the content itself fixed."""
    if not db.in_transaction:
        raise RuntimeError("suggestion write outside transaction")
    row = _row(db, suggestion_id)
    if row["version"] != expected_version:
        raise Conflict("version_conflict")
    if not homecare_states.SUGGESTION[row["status"]]:
        raise Conflict("already_decided")
    if not homecare_states.allows(homecare_states.SUGGESTION, row["status"], status):
        raise records.InvalidFields(["status"])
    if status == "rejected" and reason not in REJECT_REASONS:
        raise records.InvalidFields(["reason"])
    if len(note) > 200:
        raise records.InvalidFields(["note"])
    adopted_text = json.dumps(adopted_record, ensure_ascii=False, separators=(",", ":")) if adopted_record else ""
    db.execute("UPDATE suggestions SET status=?,decided_by=?,decided_at=?,decision_reason=?,decision_note=?,"
               "adopted_record_json=?,version=version+1 WHERE suggestion_id=?",
               (status, actor, time.time(), reason, note[:200], adopted_text, suggestion_id))
    return dict(_row(db, suggestion_id))
