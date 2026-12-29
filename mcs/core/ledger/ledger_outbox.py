"""通知 outbox の登録・取り出し・送信結果の記録を借りた台帳接続で扱う。"""
import time

from ledger_capture import ATTACHMENT_PRIORITY_LIMIT
from mcs_util import loads_dict
from notify_outbox_contract import (
    DELIVERY_MATCH_SQL, delivery_params, insert_intent_once_tx, insert_intent_tx, text_progress_json,
)


class LedgerOutboxMixin:
    def _outbox_insert(self, kind, project_id, payload, next_try=None,
                       route=None):
        """In-transaction outbox insert — the caller must already hold a write transaction."""
        return insert_intent_tx(self.db, kind, project_id, payload, next_try, route)

    def _outbox_insert_once(self, kind, project_id, payload, dedupe_key,
                            next_try=None, route=None, *, suppressed=False):
        """In-transaction idempotent insert; returns the new or original event id."""
        return insert_intent_once_tx(self.db, kind, project_id, payload, dedupe_key,
                                     next_try, route, suppressed=suppressed)

    def pending_notify_message_ids(self, *, for_attachments: bool = False) -> list[int]:
        """Return all unsent message IDs, or just the prefix used by attachments_due.
        Count valid IDs in scan order, including repeats within and across events."""
        from mcs_util import positive
        out = []
        for r in self.db.execute("""
          SELECT payload FROM notify_outbox
          WHERE kind='new_messages' AND state IN ('pending','failed')
            AND next_try IS NOT NULL
        """):
            p = loads_dict(r["payload"])
            ids = p.get("message_ids") if p is not None else None
            if not isinstance(ids, list):
                continue
            for mid in ids:
                if not positive(mid):
                    continue
                out.append(mid)
                if for_attachments and len(out) == ATTACHMENT_PRIORITY_LIMIT:
                    return out
        return out

    # ---------- notify outbox ----------

    def outbox_add_tx(self, kind: str, project_id: int | None,
                      payload: dict, next_try: float | None = None,
                      route: str | None = None) -> int:
        """outbox_add's INSERT without the commit — the caller must already hold
        an active write transaction so the intent commits or rolls back with the
        artifacts that justify it (spec §18.3). next_try delays first pickup
        (scheduled digests)."""
        return self._outbox_insert(kind, project_id, payload, next_try,
                                   route)

    def outbox_add_once_tx(self, kind: str, project_id: int | None,
                           payload: dict, dedupe_key: str,
                           next_try: float | None = None,
                           route: str | None = None) -> int:
        """In-transaction idempotent insert; returns the new or original event id."""
        return self._outbox_insert_once(kind, project_id, payload, dedupe_key,
                                        next_try, route)

    def outbox_add(self, kind: str, project_id: int | None, payload: dict,
                   next_try: float | None = None, route: str | None = None) -> int:
        """Insert a standalone intent as its own transaction, never committing outer work."""
        if self.db.in_transaction:
            raise ValueError("outbox_transaction_active")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self._outbox_insert(kind, project_id, payload, next_try, route)

    def outbox_add_once(self, kind: str, project_id: int | None, payload: dict,
                        dedupe_key: str, next_try: float | None = None,
                        route: str | None = None) -> int:
        """Insert a standalone intent unless its durable identity already exists."""
        if self.db.in_transaction:
            raise ValueError("outbox_transaction_active")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self._outbox_insert_once(kind, project_id, payload, dedupe_key,
                                            next_try, route)

    def outbox_due(self, limit: int = 20, *, history_fair: bool = False,
                   arrivals_after: int | None = None, interactive_arrivals_only: bool = False) -> list:
        now = time.time()
        sql = ("SELECT event_id,kind,project_id,payload,attempts,progress,route,state,next_try "
               "FROM notify_outbox WHERE state IN ('pending','failed') AND next_try <= ? ")
        if arrivals_after is not None:
            if interactive_arrivals_only:
                sql += "AND route='interactive' "
            return self.db.execute(
                sql + "AND kind='new_messages' AND event_id>? ORDER BY event_id LIMIT ?",
                (now, arrivals_after, limit)).fetchall()
        if not history_fair or limit <= 0:
            return self.db.execute(sql + "ORDER BY event_id LIMIT ?", (now, limit)).fetchall()
        # Nothing produces patient_history any more: this split (and the
        # cancel path in notification_cancel) only drains rows older releases left.
        live_sql = sql + "AND kind!='patient_history' ORDER BY event_id LIMIT ?"
        live = self.db.execute(live_sql, (now, max(1, limit - 2))).fetchall()
        history = self.db.execute(
            sql + "AND kind='patient_history' ORDER BY event_id LIMIT ?",
            (now, limit - len(live))).fetchall()
        if len(history) + len(live) < limit:
            live = self.db.execute(live_sql, (now, limit - len(history))).fetchall()
        # A short flush must reach live work before cleaning up legacy history notices.
        return live + history

    def outbox_progress(self, event_id: int, next_chunk: int,
                        sent_ids: list, fingerprint: str,
                        sending: int | None = None):
        """Partial-send receipt: resume a multi-chunk event where it stopped
        instead of resending already-accepted chunks (Oracle B25).
        `sending` marks the chunk whose send just began but is not yet
        acknowledged — a crash inside that window leaves an uncertain
        delivery the next flush must hold, not resend (F19)."""
        self.db.execute("""
          UPDATE notify_outbox SET progress=?,updated_at=? WHERE event_id=?
        """, (text_progress_json(next_chunk, sent_ids, fingerprint, sending),
              time.time(), event_id))
        self.db.commit()

    def outbox_set_payload(self, event_id: int, payload: str, *, expected=None):
        """Fix an event's payload before its first part is sent, so a resumed send relays it unchanged."""
        if expected is not None and event_id != expected["event_id"]:
            return False
        where = DELIVERY_MATCH_SQL if expected is not None else "event_id=:event_id"
        params = delivery_params(expected) if expected is not None else {"event_id": event_id}
        changed = self.db.execute(
            "UPDATE notify_outbox SET payload=:fixed,updated_at=:now WHERE " + where,
            {**params, "fixed": payload, "now": time.time()}).rowcount
        self.db.commit()
        if expected is not None:
            return bool(changed)

    def outbox_hold(self, event_id: int, reason: str | None = None,
                    detail_code: str | None = None, *, commit: bool = True):
        """Quarantine an event whose partial-send receipt is unsafe;
        `reason` is a stable code recorded as progress.hold_reason.
        `detail_code` is a second fixed machine code, never message text.
        A rescue uses commit=False to keep both intents in one transaction."""
        from mcs_queries import HOLD_PROGRESS_SET
        if detail_code is not None and not (0 < len(detail_code) <= 64 and all(c in 'abcdefghijklmnopqrstuvwxyz0123456789_' for c in detail_code)):
            detail_code = None
        if reason is None:
            self.db.execute(
                "UPDATE notify_outbox SET state='failed',next_try=NULL,"
                "updated_at=? WHERE event_id=?", (time.time(), event_id))
        else:
            self.db.execute(
                "UPDATE notify_outbox SET state='failed',next_try=NULL,"
                f"{HOLD_PROGRESS_SET},updated_at=? WHERE event_id=?",
                (reason, time.time(), event_id))
            if detail_code:
                self.db.execute(
                    "UPDATE notify_outbox SET progress=json_set(progress,'$.hold_detail',?) "
                    "WHERE event_id=?", (detail_code, event_id))
        if commit:
            self.db.commit()

    def outbox_defer(self, event_id: int, delay: float, commit: bool = True):
        """Push a still-pending event's next pickup out by ``delay``
        seconds — no attempt consumed, state unchanged."""
        now = time.time()
        self.db.execute(
            "UPDATE notify_outbox SET next_try=?,updated_at=? "
            "WHERE event_id=?", (now + delay, now, event_id))
        if commit:
            self.db.commit()

    def outbox_suppress_unsealed(self, ev) -> bool:
        """Retire a never-started notice only while its due row and lack of a card batch still match."""
        with self.db:
            changed = self.db.execute(
                "UPDATE notify_outbox SET state='suppressed',next_try=NULL,updated_at=:now WHERE "
                + DELIVERY_MATCH_SQL +
                " AND NOT EXISTS (SELECT 1 FROM notification_intent_batches b"
                " WHERE b.event_id=notify_outbox.event_id)",
                {**delivery_params(ev), "now": time.time()}).rowcount
        return bool(changed)

    def outbox_suppress(self, event_id: int):
        """Terminal drop for events that must never reach Discord —
        e.g. queued before the patient was archived (Oracle F2). Unlike
        outbox_mark it consumes no attempt and leaves no retry timer."""
        self.db.execute(
            "UPDATE notify_outbox SET state='suppressed',next_try=NULL,"
            "updated_at=? WHERE event_id=?", (time.time(), event_id))
        self.db.commit()

    def outbox_mark(self, event_id: int, state: str, accepted_ref: str = "",
                    retry_in: float = 60):
        self.db.execute("""
          UPDATE notify_outbox SET state=?,attempts=attempts+1,
            next_try=?,accepted_ref=?,updated_at=? WHERE event_id=?
        """, (state, time.time() + retry_in, accepted_ref,
              time.time(), event_id))
        self.db.commit()
