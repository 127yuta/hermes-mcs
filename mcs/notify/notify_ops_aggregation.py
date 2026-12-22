"""運用系通知の重複判定と日次要約のoutbox記録を扱う。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time as day_time, timedelta
import json
import time

from mcs_queries import JST
from mcs_util import loads_dict
from notify_outbox_contract import delivery_route, same_delivery_attempt
import notify_system_text

# 運用通知の分類表。classification は daily_summary（同日の同種を1通へ）、
# immediate（個別に即時）、patient_notice（患者向けで運用集約の対象外）。
# health_watch は既定を強めない: 全理由を immediate とし、未知・将来の理由も同じ扱いにする。
OPERATIONAL_NOTIFICATION_POLICY = (
    {"family": "update_notice", "type": "available", "classification": "daily_summary",
     "delivery": "outbox", "basis": "確認だけでよい更新通知"},
    {"family": "update_notice", "type": "applied", "classification": "daily_summary",
     "delivery": "outbox", "basis": "確認だけでよい更新通知"},
    {"family": "update_notice", "type": "recovery_completed", "classification": "daily_summary",
     "delivery": "outbox", "basis": "確認だけでよい更新通知"},
    {"family": "update_notice", "type": "aborted", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "rolled_back", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "rollback_failed", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "recovery_required", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "care_board_down", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "homecare_attention", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "runtime_rolled_back", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "gateway_restart_failed", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "lineworks_restart_failed", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "standalone_restart_failed", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "delivery_reconcile_held", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "drug_master_changed", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "drug_insert_changed", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "update_notice", "type": "unknown", "classification": "immediate",
     "delivery": "outbox", "basis": "失敗・復旧・人手の確認が必要な更新通知"},
    {"family": "system_alert", "type": "session_expired", "classification": "immediate",
     "delivery": "outbox", "basis": "稼働の継続や監視証跡に関わる警報"},
    {"family": "system_alert", "type": "session_recovered", "classification": "immediate",
     "delivery": "outbox", "basis": "稼働の継続や監視証跡に関わる警報"},
    {"family": "system_alert", "type": "run_failed", "classification": "immediate",
     "delivery": "outbox", "basis": "稼働の継続や監視証跡に関わる警報"},
    {"family": "system_alert", "type": "health_write_failed", "classification": "immediate",
     "delivery": "outbox", "basis": "稼働の継続や監視証跡に関わる警報"},
    {"family": "system_alert", "type": "health_watch_stalled", "classification": "immediate",
     "delivery": "outbox", "basis": "稼働の継続や監視証跡に関わる警報"},
    {"family": "system_alert", "type": "backup_receipt", "classification": "daily_summary",
     "delivery": "outbox", "basis": "確認だけでよい保存完了の控え"},
    {"family": "health_watch", "type": "*", "classification": "immediate",
     "delivery": "direct", "basis": "episode dedup済みでも人の確認が必要な稼働警報"},
    {"family": "card_notice", "type": "daily_digest", "classification": "patient_notice",
     "delivery": "interactive_notice", "basis": "患者向けの日次一覧"},
    {"family": "card_notice", "type": "urgent_notice", "classification": "patient_notice",
     "delivery": "interactive_notice", "basis": "患者の緊急確認の通知"},
)


def _policy_rows(family):
    return tuple(row for row in OPERATIONAL_NOTIFICATION_POLICY if row["family"] == family)


def operational_classification(family, notice_type):
    """The explicit delivery classification for an operational notice type."""
    exact = [row for row in _policy_rows(family) if row["type"] == notice_type]
    wildcard = [row for row in _policy_rows(family) if row["type"] == "*"]
    row = (exact or wildcard or [None])[0]
    if row is not None:
        return row["classification"]
    if family in {"update_notice", "system_alert", "health_watch", "card_notice"}:
        return "immediate"       # an uncatalogued operational type is never summarized by default
    return None


def _classification_set(family, classification):
    return frozenset(row["type"] for row in _policy_rows(family)
                     if row["classification"] == classification and row["type"] != "*")


OPS_NOTICE_POLICY = {
    family: {
        "summary": _classification_set(family, "daily_summary"),
        "immediate": (
            _classification_set(family, "immediate")
            | (frozenset({"*"}) if any(row["type"] == "*" for row in _policy_rows(family)) else frozenset())
        ),
    }
    for family in ("update_notice", "system_alert", "health_watch", "card_notice")
}
ROUTINE_UPDATE_NOTICE_CODES = OPS_NOTICE_POLICY["update_notice"]["summary"]
ACTION_REQUIRED_UPDATE_NOTICE_CODES = OPS_NOTICE_POLICY["update_notice"]["immediate"]


def _same_day_bounds(stamp):
    day = datetime.fromtimestamp(stamp, JST).date()
    start = datetime.combine(day, day_time.min, tzinfo=JST).timestamp()
    return day.isoformat(), start, start + timedelta(days=1).total_seconds()


def _backup_receipt_type(payload):
    """The backup receipt type only while its redacted payload shape is exactly safe."""
    if not isinstance(payload, dict):
        return None
    import backup_receipt_notice
    bare = {key: value for key, value in payload.items() if key != "ops_aggregate"}
    return "backup_receipt" if backup_receipt_notice.valid_payload(bare) else None


def _notice_identity(kind, payload):
    """Only scheduled routine types have a daily repeat identity."""
    if not isinstance(payload, dict):
        return None
    if kind == "update_notice":
        code = notify_system_text._update_event(payload)[0]
        return (code,) if code in ROUTINE_UPDATE_NOTICE_CODES else None
    if kind == "backup_receipt" and kind in OPS_NOTICE_POLICY["system_alert"]["summary"]:
        if _backup_receipt_type(payload) is not None:
            return kind, payload["sha256"]
    return None


def _payload_notice_created_at(kind, payload, row_created_at):
    """The notice's evidence time; backup backlog must not adopt the enqueue day."""
    if kind == "backup_receipt" and isinstance(payload, dict):
        created = payload.get("created_at")
        if type(created) in (int, float):
            return created
    return row_created_at


@dataclass
class _NoticeDay:
    count: int = 1  # includes the current notice
    first_accepted: int | None = None
    already_summarized: bool = False
    unsent: list[int] = field(default_factory=list)


def _notice_day(db, current, identity, start, end, now):
    """Count the whole day, folding only later, due notices with no send evidence."""
    kind, eid = current["kind"], current["event_id"]
    # A backup can arrive days after it was saved. Only update notices
    # may use the indexed outbox creation date to narrow the scan.
    date_filter = "" if kind == "backup_receipt" else " AND created_at>=:start AND created_at<:end"
    rows = db.execute(
        """SELECT event_id,payload,created_at,state,
                  (state IN ('pending','failed') AND event_id>:eid
                   AND next_try<=:now AND progress IS NULL) AS ready
             FROM notify_outbox WHERE kind=:kind AND event_id<>:eid AND project_id IS NULL
              AND (route IS NULL OR route IN ('text',''))
              AND state IN ('pending','in_flight','accepted','failed','suppressed')""" + date_filter,
        {"kind": kind, "eid": eid, "start": start, "end": end, "now": now})
    day = _NoticeDay()
    for row in rows:
        payload = loads_dict(row["payload"])
        if _notice_identity(kind, payload) != identity:
            continue
        created = _payload_notice_created_at(kind, payload, row["created_at"])
        if type(created) not in (int, float) or not start <= created < end:
            continue
        day.count += 1
        if row["state"] == "accepted":
            aggregate = payload.get("ops_aggregate")
            if isinstance(aggregate, dict) and aggregate.get("notice_code") == identity[0]:
                day.already_summarized = True
                break
            if day.first_accepted is None or day.first_accepted > row["event_id"]:
                day.first_accepted = row["event_id"]
        elif row["ready"]:
            day.unsent.append(row["event_id"])
    return day


def prepare_operational_notice(ledger, ev):
    """まとめ対象の運用通知を必要に応じて日次要約へ変える。

    Returns ``(action, event_or_none, suppressed_count)`` where action is
    ``send``, ``suppressed``, ``skip`` or ``ignore`` (already terminal).
    The original row is never deleted: repeats stay in the outbox as ``suppressed`` rows,
    while the summary row records how many same-day rows it folded.
    """
    if (ev["kind"] not in ("update_notice", "backup_receipt") or ev["project_id"] is not None
            or delivery_route(ev) != "text" or ev["progress"]):
        return "send", None, 0
    payload = loads_dict(ev["payload"])
    identity = _notice_identity(ev["kind"], payload)
    if identity is None:
        return "send", None, 0
    if ledger.db.in_transaction:
        raise ValueError("ops_aggregation_transaction_active")
    with ledger.db:
        ledger.db.execute("BEGIN IMMEDIATE")
        row = ledger.db.execute("SELECT * FROM notify_outbox WHERE event_id=?", (ev["event_id"],)).fetchone()
        if (row is not None and row["state"] in ("accepted", "suppressed", "withdrawn")
                and row["payload"] == ev["payload"]):
            return "ignore", None, 0
        if not same_delivery_attempt(row, ev):
            return "skip", None, 0
        row_created = row["created_at"] if type(row["created_at"]) in (int, float) else time.time()
        created = _payload_notice_created_at(ev["kind"], payload, row_created)
        day, start, end = _same_day_bounds(created)
        notices = _notice_day(ledger.db, row, identity, start, end, time.time())
        if notices.already_summarized:
            ledger.db.execute(
                "UPDATE notify_outbox SET state='suppressed',next_try=NULL,updated_at=? WHERE event_id=?",
                (time.time(), row["event_id"]))
            return "suppressed", None, 1
        if notices.first_accepted is None and not notices.unsent:
            return "send", None, 0
        summary_payload = dict(payload)
        summary_payload["ops_aggregate"] = {
            "v": 1, "day": day, "notice_code": identity[0],
            "count": notices.count,
            "first_event_id": notices.first_accepted if notices.first_accepted is not None else row["event_id"],
        }
        frozen = json.dumps(summary_payload, ensure_ascii=False)
        changed = ledger.db.execute(
            "UPDATE notify_outbox SET payload=?,updated_at=? WHERE event_id=? AND state=? AND payload=? "
            "AND next_try IS ? AND progress IS ?",
            (frozen, time.time(), row["event_id"], row["state"], row["payload"],
             row["next_try"], row["progress"])).rowcount
        if changed != 1:
            return "skip", None, 0
        if notices.unsent:
            ledger.db.execute(
                "UPDATE notify_outbox SET state='suppressed',next_try=NULL,updated_at=? "
                "WHERE event_id IN (SELECT value FROM json_each(?)) AND state IN ('pending','failed')",
                (time.time(), json.dumps(notices.unsent)))
        replacement = dict(row)
        replacement["payload"] = frozen
        return "send", replacement, len(notices.unsent)
