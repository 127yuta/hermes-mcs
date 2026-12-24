"""署名シグナルartifactの保存形式・最新状態の読取り・通知階層を扱う。"""
from __future__ import annotations
import json
import time

ARTIFACT_KIND = "signal_v1"


def _insert(db, key, sig):
    db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,"
        "model,meta,created_at) VALUES(?,?,?,?,?,?,?)",
        (ARTIFACT_KIND, sig["project_id"],
         sig["evidence"].get("message_id")
         or sig["evidence"].get("discharge_message_id"),
         json.dumps(sig, ensure_ascii=False), "mcs_signals",
         json.dumps({"key": key, "type": sig["type"]}), time.time()))


def _document(content_s):
    try:
        content = json.loads(content_s)
    except (ValueError, TypeError, RecursionError):
        return None
    return content if isinstance(content, dict) else None


def signal_content(content_s, stored_pid):
    """Validate a stored lifecycle row before reading or extending it."""
    content = _document(content_s)
    if content is None:
        return None
    pid = content.get("project_id")
    detected = content.get("detected_at", 0)
    if (type(pid) is not int or not 0 < pid <= 2**63 - 1
            or (stored_pid is not None and stored_pid != pid)
            or content.get("state") not in ("open", "resolved", "dismissed")
            or not isinstance(content.get("type"), str)
            or not isinstance(content.get("evidence"), dict)
            or type(detected) not in (int, float) or not 0 <= detected < 1e12):
        return None
    return content


# JSON's null, numeric and container keys cannot identify a transition. Keep such rows
# in filtered reads too: a later unkeyed dismissal must not reveal an older open signal.
_SIGNAL_KEY = """CASE WHEN json_valid(meta) THEN
    CASE WHEN json_type(meta,'$.key')='text' THEN NULLIF(json_extract(meta,'$.key'),'') END END"""


def _transition_scope(raw, stored_pid):
    """Determine which room and detector could be affected, without accepting a lifecycle state."""
    doc = _document(raw) or {}
    pid, kind = doc.get("project_id"), doc.get("type")
    if type(pid) is not int or pid <= 0 or stored_pid is not None and pid != stored_pid:
        return stored_pid, None
    return pid, kind if isinstance(kind, str) and kind else None


def _ambiguous(aid, pid, raw, uncertain):
    if pid is not None and pid not in uncertain:
        return False
    pid, kind = _transition_scope(raw, pid)
    room = uncertain.get(pid)
    if not room:
        return False
    for detector in (None, kind) if kind else room:
        if detector not in room:
            continue
        last, content, distinct = room[detector]
        # Identical unkeyed replays do not change a state. A different transition
        # in between still blocks it, including a dismissal followed by a replay.
        if aid < (distinct if raw == content else last):
            return True
    return False


def _iter_latest_rows(db, keys=None, *, project_id=None, project_ids=None):
    """Keep the last stored transition for each requested key, including unreadable states.

    A transition without a usable key makes *older* states in the same room uncertain.
    When its content still identifies a signal type, only that type is affected. A later
    valid row stands on its own. Never infer a key from evidence, timestamps, or text.
    """
    sql = "SELECT artifact_id, " + _SIGNAL_KEY + " AS signal_key FROM artifacts WHERE kind=?"
    args = [ARTIFACT_KIND]
    selection = ""
    if keys is not None:
        selected = [key for key in keys if isinstance(key, str) and key]
        if not selected:
            return
        # Keep unkeyed rows in the scan without evaluating the JSON expression twice.
        # Only this predicate uses the fallback; a missing key never becomes a stored key.
        selection = " WHERE COALESCE(signal_key, ?) IN (SELECT value FROM json_each(?))"
        args.extend((selected[0], json.dumps(selected)))

    uncertain = {}
    # Read the content only after grouping. Preserve original key order, and do not
    # merge the unkeyed transitions: each can mark a different room or detector.
    # Snapshot exports accept only SELECT and read-only PRAGMA statements.
    rows = f"""SELECT a.artifact_id, a.project_id, a.content, latest.signal_key
               FROM (
                   SELECT signal_key, min(artifact_id) AS first_id, max(artifact_id) AS last_id
                   FROM ({sql}) AS transitions{selection}
                   GROUP BY signal_key, CASE WHEN signal_key IS NULL THEN artifact_id END
               ) AS latest JOIN artifacts a ON a.artifact_id=latest.last_id"""
    if project_id is not None:
        # Resolve the key before scoping the content. A later foreign row is not permission
        # to fall back to an older matching room on the notification screen.
        rows += " WHERE a.project_id=?"
        args.append(project_id)
    elif project_ids is not None:
        # Legacy rows may name their room only inside the document. Check those after decoding.
        rows += " WHERE a.project_id IS NULL OR a.project_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(list(project_ids)))
    # Resolve all unkeyed transitions first, in storage order. Then each keyed row
    # is final as it arrives, even when its first occurrence predates a dismissal.
    for aid, pid, raw, key in db.execute(rows + " ORDER BY latest.signal_key IS NOT NULL, latest.first_id", args):
        if key is not None:
            if uncertain and _ambiguous(aid, pid, raw, uncertain):
                raw = None
            yield key, {"artifact_id": aid, "project_id": pid, "content": raw}
            continue
        pid, kind = _transition_scope(raw, pid)
        if pid is not None:
            room = uncertain.setdefault(pid, {})
            previous, content, distinct = room.get(kind, (0, None, 0))
            room[kind] = (aid, raw, distinct if content == raw else previous)


def latest_signal_rows(db, keys=None, *, project_id=None):
    """Resolve each requested key to its latest row, including unreadable states."""
    return dict(_iter_latest_rows(db, keys, project_id=project_id))


def pinned_signal(db, key, project_id, expected, *, require_pin=True):
    """Check authority before the pin. Older command rows can have state but no other details."""
    row = latest_signal_rows(db, [key]).get(key) if isinstance(key, str) else None
    if row is None:
        return "signal_not_found", None, None
    if row["project_id"] != project_id:
        return "project_mismatch", None, None
    if (require_pin or expected is not None) and row["artifact_id"] != expected:
        return "signal_changed", row, None
    content = _document(row["content"])
    if content is None or content.get("project_id", project_id) != project_id:
        return "signal_corrupt", None, None
    if content.get("state") != "open":
        return "signal_not_open", None, content
    return None, row, content


def iter_latest_signal_states(db, *, project_ids=None):
    """Read one current state at a time, optionally scoped to the visible rooms."""
    if project_ids is not None:
        project_ids = frozenset(project_ids)
        if not project_ids:
            return
    for key, row in _iter_latest_rows(db, project_ids=project_ids):
        state = signal_content(row["content"], row["project_id"])
        if project_ids is None or state is None or state["project_id"] in project_ids:
            yield key, state


def latest_signal_states(db):
    """Keep unreadable keys as None so later evaluation cannot reopen or notify them."""
    return dict(iter_latest_signal_states(db))


def signal_message_ids(sig):
    """Stored message evidence only; never expand it to unrelated room posts."""
    ev = sig.get("evidence") or {}
    values = [ev.get("message_id"), ev.get("discharge_message_id")]
    for field in ("message_ids", "med_change_message_ids"):
        if isinstance(ev.get(field), list):
            values.extend(ev[field])
    return sorted({mid for mid in values if type(mid) is int and mid > 0})


# notification tier per signal type — 'immediate' sends its own intent
# now; 'digest' accumulates into ONE periodic digest intent listing
# every still-open member. urgency:high on the source mention
# escalates any type to immediate. signals.tiers overrides per type;
# signals.digest:false turns batching off (everything immediate);
# signals.digest_interval_h sets the flush delay (default 24h).
SIGNAL_TIERS = {
    "pharmacist_request_unanswered": "immediate",
    "discharge_notice": "immediate",
    "transition_reconciliation": "immediate",
    "med_change_no_followup": "digest",
    "rx_request_visibility": "digest",
    "pharmacist_inquiry_unanswered": "digest",
    "adherence_concern": "digest",
    "symptom_after_med_change": "digest",
    "request_overdue": "digest",
    "request_aging": "digest",
    "comm_concentration": "digest",
    "posting_silence": "digest",
    "rx_period_expiry": "digest",
    "rx_period_lapsed": "digest",
}
DIGEST_INTERVAL_H = 24


def _signal_tier(sig_cfg, stype):
    """Configured signals.tiers override, else SIGNAL_TIERS, else immediate."""
    sc = sig_cfg if isinstance(sig_cfg, dict) else {}
    overrides = sc.get("tiers") if isinstance(sc.get("tiers"), dict) else {}
    return overrides.get(stype, SIGNAL_TIERS.get(stype, "immediate"))


def open_signal_rows(db, keys):
    """Only open members in caller order, for sending and digest recovery."""
    wanted = [key for key in keys if isinstance(key, str) and key]
    latest = latest_signal_rows(db, wanted)
    out = []
    for key in wanted:
        row = latest.get(key)
        if row:
            signal = signal_content(row["content"], row["project_id"])
            if signal is not None and signal["state"] == "open":
                out.append((key, signal))
    return out
