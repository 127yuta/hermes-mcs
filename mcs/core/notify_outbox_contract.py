"""Delivery-route classification and transactional insertion of durable notification intents."""
import json
import time

INTERACTIVE_KINDS = frozenset({"new_messages", "signal", "daily_digest", "urgent_notice", "patient_history"})


def insert_intent_tx(db, kind, project_id, payload, next_try=None, route=None, now=None):
    """Insert one pending intent into the caller's active write transaction.

    The caller owns BEGIN/commit/rollback, so the intent commits or rolls back
    with the ledger state that justifies it. ``next_try`` delays first pickup
    (scheduled digests); default is immediately."""
    if not db.in_transaction:
        raise ValueError("outbox_transaction_required")
    now = time.time() if now is None else now
    # eligible kinds are marked 'interactive' at insert; the interactive flag
    # itself is evaluated at delivery time, so a kill switch never strands a
    # sealed card pipeline
    if route not in ("interactive", "text"):
        route = "interactive" if kind in INTERACTIVE_KINDS else "text"
    cur = db.execute("""
      INSERT INTO notify_outbox(kind,project_id,payload,state,next_try,
        route,created_at,updated_at)
      VALUES(?,?,?,'pending',?,?,?,?)
    """, (kind, project_id, json.dumps(payload, ensure_ascii=False),
          next_try if next_try is not None else now, route, now, now))
    return cur.lastrowid
