"""予定の変更の履歴と管理者向け監査ログの読取り: 書込みは一切しない。"""
import datetime
import json

import homecare_records as records

_JST = datetime.timezone(datetime.timedelta(hours=9))

# 画面の語と項目の対応（#583 の語に合わせる）。知らない列は列名のまま出す（設計5）。
FIELD_LABELS = {
    "staff_id": "担当", "visit_date": "日付", "start_time": "時刻", "status": "状態",
    "kind": "種類", "note": "備考", "patient_id": "患者", "round_id": "巡回",
}
KIND_LABELS = {
    "visit.create": "予定の登録", "visit.update": "予定の変更",
    "visit_batch.apply": "まとめての操作", "visit_batch.revert": "まとめての操作の取り消し",
    "staff.create": "職員の登録", "staff.update": "職員の変更",
    "patient.create": "患者の登録", "patient.update": "患者の変更",
    "availability.update": "稼働予定の変更",
    "duty.create": "当番の登録", "duty.end": "当番の終了",
    "identity.create": "外部IDの登録", "identity.end": "外部IDの終了",
    "session.enroll": "端末の初回登録", "session.signout": "サインアウト",
    "session.revoke": "セッションの個別失効", "session.revoke_staff": "全端末サインアウト",
    "passkey.register": "パスキーの登録", "passkey.login": "パスキーでログイン",
    "passkey.revoke": "パスキーの失効",
    "organization.create": "関係機関の登録", "organization.update": "関係機関の変更",
    "organization_contact.create": "機関担当者の登録", "organization_contact.update": "機関担当者の変更",
    "patient_organization.link": "関係機関の紐付け", "patient_organization.end": "関係機関の紐付け終了",
    "settings.update": "設定の変更",
}
BATCH_KIND_LABELS = {
    "core.series": "繰り返しの生成", "core.facility_visit": "施設訪問", "core.absence": "不在のまとめての取り消し",
    "core.proposal": "提案の確定", "core.reassign": "振り直し", "core.revert": "取り消し",
}
SYSTEM_ACTOR_LABEL = "仕組み"


def _row(entry):
    before = json.loads(entry["before_json"]) if entry["before_json"] else None
    after = json.loads(entry["after_json"]) if entry["after_json"] else None
    changed = []
    if before is None and after is not None:
        changed = list(after)
    elif before is not None and after is not None:
        changed = [key for key in set(before) | set(after)
                   if before.get(key) != after.get(key) and not (before.get(key) is None and key not in after)
                   and not (after.get(key) is None and key not in before)]
    fields = []
    for key in sorted(changed):
        if key in ("version", "updated_at"):
            continue
        label = FIELD_LABELS.get(key, key)  # 知らない列は落とさず列名のまま
        if key == "note":
            if before is not None or after.get("note"):
                fields.append({"field": label, "changed": True})
        else:
            fields.append({"field": label, "before": None if before is None else before.get(key),
                           "after": None if after is None else after.get(key)})
    return {"at": entry["at"], "kind": entry["kind"], "kind_label": KIND_LABELS.get(entry["kind"], entry["kind"]),
            "actor": entry["actor_name"] if entry["actor_name"] else SYSTEM_ACTOR_LABEL,
            "entity_id": entry["entity_id"], "fields": fields,
            "version": (after or {}).get("version"), "visit_date": (after or {}).get("visit_date"),
            "start_time": (after or {}).get("start_time")}


def _entries(db, where, params, *, limit=50, offset=0):
    rows = db.execute(
        "SELECT a.*, s.name AS actor_name FROM audit_events a LEFT JOIN staff s ON s.staff_id=a.actor_staff_id "
        f"WHERE {where} ORDER BY a.at DESC, a.rowid DESC LIMIT ? OFFSET ?", (*params, limit + 1, offset)).fetchall()
    page = [_row(row) for row in rows[:limit]]
    return {"items": page, "more": len(rows) > limit, "offset": offset + limit}


def _attach_batches(db, result, visit_ids, *, match_version=False):
    """Batch kind labels onto the visits written by a batch, so the history can move across the batch (#693 design 6)."""
    if not visit_ids:
        return result
    marks = ",".join("?" * len(visit_ids))
    rows = db.execute(
        f"SELECT i.visit_id,i.batch_id,i.after_version,b.kind FROM visit_batch_items i JOIN visit_batches b USING(batch_id) "
        f"WHERE i.visit_id IN ({marks})", tuple(visit_ids)).fetchall()
    by_visit = {}
    for row in rows:
        key = (row["visit_id"], row["after_version"] if match_version else None)
        by_visit.setdefault(key, []).append(
            {"batch_id": row["batch_id"], "kind": row["kind"], "kind_label": BATCH_KIND_LABELS.get(row["kind"], row["kind"])})
    for item in result["items"]:
        batches = by_visit.get((item["entity_id"], item["version"] if match_version else None))
        if batches:
            item["batches"] = batches
    return result


def of_visit(db, visit_id, *, limit=50, offset=0):
    """One visit's history, newest first; a fixed number of queries however many visits exist."""
    result = _entries(db, "a.kind IN ('visit.create','visit.update') AND a.entity_id=?", (visit_id,), limit=limit, offset=offset)
    return _attach_batches(db, result, [visit_id])


def of_patient(db, patient_id, *, limit=50, offset=0, through=None):
    """Page through this patient's append-only changes, excluding writes after the first page."""
    scope = ("kind IN ('visit.create','visit.update') AND entity_id IN "
             "(SELECT visit_id FROM visits WHERE patient_id=?)")
    if through is None:
        through = db.execute(f"SELECT MAX(event_id) FROM audit_events WHERE {scope}", (patient_id,)).fetchone()[0]
    if through is None:
        return {"items": [], "more": False, "offset": 0}
    result = _entries(db, f"{scope} AND a.event_id<=?", (patient_id, through), limit=limit, offset=offset)
    result["through"] = through
    visit_ids = {item["entity_id"] for item in result["items"]}
    return _attach_batches(db, result, visit_ids, match_version=True)


def of_day(db, day, *, limit=50, offset=0):
    """Changes to visits scheduled on ``day`` (the visits' own day, not the day of the change), newest first."""
    ids = [row[0] for row in db.execute("SELECT visit_id FROM visits WHERE visit_date=?", (day,))]
    if not ids:
        return {"items": [], "more": False, "offset": 0}
    marks = ",".join("?" * len(ids))
    return _entries(db, f"a.kind IN ('visit.create','visit.update') AND a.entity_id IN ({marks})", tuple(ids),
                    limit=limit, offset=offset)


def of_batch(db, batch_id):
    """The batch's own row plus every visit it wrote, so one can move across the batch's other visits."""
    rows = db.execute(
        "SELECT a.*, s.name AS actor_name FROM audit_events a LEFT JOIN staff s ON s.staff_id=a.actor_staff_id "
        "WHERE (a.kind IN ('visit_batch.apply','visit_batch.revert') AND a.entity_id=?) ORDER BY a.at DESC",
        (batch_id,)).fetchall()
    batch = db.execute("SELECT kind,actor_staff_id,at,reverted_at FROM visit_batches WHERE batch_id=?", (batch_id,)).fetchone()
    visits = db.execute("SELECT visit_id FROM visit_batch_items WHERE batch_id=? ORDER BY item_order", (batch_id,)).fetchall()
    return {"entries": [_row(row) for row in rows],
            "kind": batch["kind"] if batch else None,
            "kind_label": BATCH_KIND_LABELS.get(batch["kind"], batch["kind"]) if batch else None,
            "visits": [row[0] for row in visits]}


def _day_bounds(start_day, end_day):
    """Convert optional JST YYYY-MM-DD bounds to (start_ts, end_exclusive_ts)."""
    start_ts = end_ts = None
    if start_day:
        if not records.calendar_date(start_day):
            raise records.InvalidFields(["start_day"])
        d = datetime.date.fromisoformat(start_day)
        start_ts = datetime.datetime(d.year, d.month, d.day, tzinfo=_JST).timestamp()
    if end_day:
        if not records.calendar_date(end_day):
            raise records.InvalidFields(["end_day"])
        d = datetime.date.fromisoformat(end_day)
        # One day is exactly 86400 seconds in the fixed JST offset; adding a day to the date itself
        # would overflow at the calendar maximum (9999-12-31).
        end_ts = datetime.datetime(d.year, d.month, d.day, tzinfo=_JST).timestamp() + 86400
    if start_ts is not None and end_ts is not None and end_ts <= start_ts:
        raise records.InvalidFields(["start_day", "end_day"])
    return start_ts, end_ts


def _audit_summary(entry):
    before = json.loads(entry["before_json"]) if entry["before_json"] else None
    after = json.loads(entry["after_json"]) if entry["after_json"] else None
    parts = []
    if isinstance(after, dict):
        reason = after.get("reason")
        if isinstance(reason, str) and reason.strip():
            parts.append(f"理由: {reason.strip()}")
        if "revoked" in after and isinstance(after["revoked"], int):
            parts.append(f"失効件数: {after['revoked']}")
        if "sessions_revoked" in after and isinstance(after["sessions_revoked"], int) and after["sessions_revoked"]:
            parts.append(f"連動セッション失効: {after['sessions_revoked']}")
    if isinstance(before, dict) and isinstance(after, dict):
        changed = [k for k in sorted(set(before) | set(after))
                   if k not in ("version", "updated_at", "created_at") and before.get(k) != after.get(k)]
        if changed:
            labels = [FIELD_LABELS.get(k, k) for k in changed[:8]]
            suffix = f" ほか{len(changed) - 8}項目" if len(changed) > 8 else ""
            parts.append("変更: " + "・".join(labels) + suffix)
    return " ／ ".join(parts)


def audit_log(db, *, tab="audit", kind=None, staff_id=None, start_day=None, end_day=None, limit=50, offset=0,
              through=None):
    """Administrator read view across audit_events, output_events and staff_device_events.

    All three tables are append-only, so paging pins the newest row of the first page in ``through``
    (the same cursor pattern as ``of_patient``): rows appended while the reader pages down never shift
    the boundary, and no row appears twice or is skipped. ``offset`` still pages inside the pinned set."""
    if tab not in ("audit", "output", "device"):
        raise ValueError("bad_request")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("bad_request")
    if type(offset) is not int or not 0 <= offset <= 10**9:
        raise ValueError("bad_request")
    if through is not None and (type(through) is not int or through <= 0):
        raise ValueError("bad_request")
    start_ts, end_ts = _day_bounds(start_day, end_day)

    if tab == "audit":
        clauses, params = [], []
        if kind:
            if not isinstance(kind, str) or len(kind) > 80:
                raise records.InvalidFields(["kind"])
            if kind.endswith("."):
                # A trailing dot asks for the prefix family; the text is literal, never a LIKE pattern.
                clauses.append("substr(a.kind, 1, ?) = ?")
                params.extend((len(kind), kind))
            else:
                clauses.append("a.kind=?")
                params.append(kind)
        if staff_id is not None:
            clauses.append("a.actor_staff_id=?")
            params.append(staff_id)
        if start_ts is not None:
            clauses.append("a.at>=?")
            params.append(start_ts)
        if end_ts is not None:
            clauses.append("a.at<?")
            params.append(end_ts)
        where = " AND ".join(clauses) if clauses else "1=1"
        if through is None:
            through = db.execute(f"SELECT MAX(a.event_id) FROM audit_events a WHERE {where}",
                                 tuple(params)).fetchone()[0]
        rows = []
        if through is not None:
            rows = db.execute(
                "SELECT a.event_id, a.at, a.actor_staff_id, a.kind, a.entity_id, a.before_json, a.after_json, "
                "s.name AS actor_name FROM audit_events a LEFT JOIN staff s ON s.staff_id=a.actor_staff_id "
                f"WHERE {where} AND a.event_id<=? ORDER BY a.at DESC, a.event_id DESC LIMIT ? OFFSET ?",
                (*params, through, limit + 1, offset),
            ).fetchall()
        items = [{
            "event_id": r["event_id"],
            "at": r["at"],
            "kind": r["kind"],
            "kind_label": KIND_LABELS.get(r["kind"], r["kind"]),
            "actor_staff_id": r["actor_staff_id"],
            "actor": r["actor_name"] if r["actor_name"] else SYSTEM_ACTOR_LABEL,
            "entity_id": r["entity_id"],
            "summary": _audit_summary(r),
        } for r in rows[:limit]]
        kinds = [{"kind": r[0], "label": KIND_LABELS.get(r[0], r[0])} for r in db.execute(
            "SELECT DISTINCT kind FROM audit_events ORDER BY kind").fetchall()]
        return {"tab": "audit", "items": items, "more": len(rows) > limit, "offset": offset, "limit": limit,
                "kinds": kinds, "through": through}

    if tab == "output":
        clauses, params = [], []
        if staff_id is not None:
            clauses.append("o.actor_staff_id=?")
            params.append(staff_id)
        if start_ts is not None:
            clauses.append("o.at>=?")
            params.append(start_ts)
        if end_ts is not None:
            clauses.append("o.at<?")
            params.append(end_ts)
        where = " AND ".join(clauses) if clauses else "1=1"
        if through is None:
            through = db.execute(f"SELECT MAX(o.output_id) FROM output_events o WHERE {where}",
                                 tuple(params)).fetchone()[0]
        rows = []
        if through is not None:
            rows = db.execute(
                "SELECT o.output_id, o.at, o.actor_staff_id, s.name AS actor_name, o.report, o.scope_json, "
                "o.format, o.fieldset, o.row_count FROM output_events o "
                "LEFT JOIN staff s ON s.staff_id=o.actor_staff_id "
                f"WHERE {where} AND o.output_id<=? ORDER BY o.at DESC, o.output_id DESC LIMIT ? OFFSET ?",
                (*params, through, limit + 1, offset),
            ).fetchall()
        items = [{
            "output_id": r["output_id"],
            "at": r["at"],
            "actor_staff_id": r["actor_staff_id"],
            "actor": r["actor_name"] if r["actor_name"] else SYSTEM_ACTOR_LABEL,
            "report": r["report"],
            "scope_json": r["scope_json"],
            "format": r["format"],
            "fieldset": r["fieldset"],
            "row_count": r["row_count"],
        } for r in rows[:limit]]
        return {"tab": "output", "items": items, "more": len(rows) > limit, "offset": offset, "limit": limit,
                "through": through}

    clauses, params = [], []
    if staff_id is not None:
        clauses.append("e.staff_id=?")
        params.append(staff_id)
    if start_ts is not None:
        clauses.append("e.at>=?")
        params.append(start_ts)
    if end_ts is not None:
        clauses.append("e.at<?")
        params.append(end_ts)
    where = " AND ".join(clauses) if clauses else "1=1"
    if through is None:
        through = db.execute(f"SELECT MAX(e.event_id) FROM staff_device_events e WHERE {where}",
                             tuple(params)).fetchone()[0]
    rows = []
    if through is not None:
        rows = db.execute(
            "SELECT e.event_id, e.device_key, d.label AS device_label, e.mode, e.staff_id, s.name AS staff_name, "
            "e.source, e.at FROM staff_device_events e "
            "LEFT JOIN staff_devices d ON d.device_key=e.device_key "
            "LEFT JOIN staff s ON s.staff_id=e.staff_id "
            f"WHERE {where} AND e.event_id<=? ORDER BY e.at DESC, e.event_id DESC LIMIT ? OFFSET ?",
            (*params, through, limit + 1, offset),
        ).fetchall()
    items = [{
        "event_id": r["event_id"],
        "at": r["at"],
        "device_key": r["device_key"],
        "device_label": r["device_label"] or "",
        "mode": r["mode"],
        "staff_id": r["staff_id"],
        "staff_name": r["staff_name"] or "",
        "source": r["source"],
    } for r in rows[:limit]]
    return {"tab": "device", "items": items, "more": len(rows) > limit, "offset": offset, "limit": limit,
            "through": through}
