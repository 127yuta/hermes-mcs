"""訪問前・聞き取りの背景処理に共通の実行期限。画面は状態を読むだけで、失効の記録は背景処理が担う。"""
import time

import homecare_inference_contract as contract
import homecare_store as store

LEASE = contract.LIMIT + 60
MAX_ATTEMPTS = 2
_TABLES = {
    "pharmacy.brief_digest": ("pharmacy_brief_digests", "visit_id"),
    "pharmacy.hearing_organize": ("pharmacy_hearing_indexes", "fact_id"),
}


def pending(row, revision, now):
    """At the expiry boundary only a remaining retry can keep the same revision pending."""
    if not row or row["revision"] != revision:
        return True
    if row["state"] == "running" and row["updated_at"] > now - LEASE:
        return True
    return row["state"] in ("running", "stale") and row["attempt"] < MAX_ATTEMPTS


def active(db, code, entity, request):
    table, key = _TABLES[code]
    return db.execute(f"SELECT 1 FROM {table} WHERE {key}=? AND request=? AND state='running' AND updated_at>?",
                      (entity, request, time.time() - LEASE)).fetchone() is not None


def result(db, registry, code, entity, request, state, *, seconds=None):
    """A late return and recovery may race. Record only the first disposition of this request."""
    if (seconds is None or state == "stale") and db.execute(
            "SELECT 1 FROM audit_events WHERE kind='inference.result' AND entity_id=? AND system_code=? "
            "AND CASE WHEN json_valid(after_json) THEN json_extract(after_json,'$.request')=? END LIMIT 1",
            (entity, code, request)).fetchone():
        return
    detail = {"reason": "lease_expired"} if seconds is None else {"seconds": seconds}
    store.system_audit(db, registry, code, "inference.result", entity, None,
                       {"request": request, "state": state, **detail})


def recover(db, registry, code):
    """Close interrupted final attempts once, rechecking the deadline under the writer lock."""
    table, key = _TABLES[code]
    due = "state='running' AND attempt=? AND updated_at<=?"
    now = time.time()
    args = (MAX_ATTEMPTS, now - LEASE)
    if not db.execute(f"SELECT 1 FROM {table} WHERE {due} LIMIT 1", args).fetchone():
        return
    with store.transaction(db):
        expired = db.execute(f"UPDATE {table} SET state='failed',updated_at=? WHERE {due} RETURNING {key},request",
                             (now, *args)).fetchall()
        for entity, request in expired:
            result(db, registry, code, entity, request, "failed")
