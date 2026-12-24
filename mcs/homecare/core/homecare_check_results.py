"""予定チェックの判定を選択範囲に絞り、確認した予定と現在の予定が同じかを照合する。"""
import hashlib
import json

import homecare_store


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()[:16]


def _fingerprint(rows, dependencies=None):
    # Preserve the original visit-only signatures for findings that depend solely on visits.
    parts = ["|".join(str(row.get(key)) for key in
                      ("visit_id", "patient_id", "staff_id", "kind", "visit_date", "start_time", "status", "version"))
             for row in rows]
    signature = hashlib.sha256(";;".join(sorted(parts)).encode()).hexdigest()[:16]
    return _digest([signature, dependencies]) if dependencies else signature


def _decision(row):
    return {"actor": row["actor"], "note": row["note"], "created_at": row["created_at"]}


def _visit(row):
    return {key: row[key] for key in ("visit_id", "visit_date", "start_time", "status", "kind",
                                     "patient_id", "patient_name", "staff_id", "staff_name")}


def report(db, start, end, visits, findings, patient_ids):
    """Apply the same visibility and review rules to core and profession-specific findings."""
    saved = {(row["rule"], row["target_key"]): row for row in db.execute("SELECT * FROM schedule_check_dismissals")}
    by_id = {row["visit_id"]: row for row in visits}
    visible = {key: row for key, row in by_id.items()
               if patient_ids is None or row["patient_id"] in patient_ids}
    untimed = [key for key, row in visible.items() if row["status"] == "planned" and not row["start_time"]]
    referenced = set(untimed)
    pending, checked = [], []
    for raw in findings:
        rule, key, detail = raw["rule"], raw["target_key"], raw["detail"]
        ids = raw.get("visits") or []
        shown = [visit_id for visit_id in ids if visit_id in visible]
        if patient_ids is not None and not shown and detail.get("patient_id") not in patient_ids:
            continue
        referenced.update(shown)
        item = {"rule": rule, "visits": shown, "detail": detail, "hidden": len(ids) - len(shown)}
        if item["hidden"]:
            # A staff overlap may cross the selection boundary. Never expose the other
            # patient's record, a previous note, or a control to accept an unseen schedule.
            if rule == "staff_time_overlap" and shown:
                item["detail"] = {**detail, "date": visible[shown[0]]["visit_date"]}
            pending.append(item)
            continue
        rows = [by_id[i] for i in ids]
        fingerprint = _fingerprint(rows, raw.get("dependencies"))
        previous = saved.get((rule, key))
        legacy = raw.get("legacy_key")
        if legacy and not previous:
            old = saved.get((rule, legacy))
            if old and old["fingerprint"] == fingerprint:
                key, previous = legacy, old
        item.update(target_key=key, fingerprint=fingerprint)
        if previous and previous["fingerprint"] == fingerprint:
            item["decision"] = _decision(previous)
            checked.append(item)
        else:
            pending.append(item)
        # Include the exact decision the viewer saw, so an older screen cannot undo a newer review.
        item["review_version"] = _digest([item, [_visit(row) for row in rows]])
    # A day link can follow an unchanged visible visit, even if the number of a deleted visit was reused.
    # Keep this navigation metadata out of the decision signature.
    targets = {i: {**_visit(visible[i]), "created_at": visible[i]["created_at"], "version": visible[i]["version"]}
               for i in sorted(referenced)}
    return {"start": start, "end": end, "findings": pending, "dismissed": checked,
            "dismissed_count": len(checked), "undecidable": {"no_start_time": len(untimed), "visits": untimed},
            "visits": targets}


def require_current(report, body, *, restore):
    """Only the still-visible, unchanged finding in the same state can be accepted or restored."""
    items = report["dismissed"] if restore else report["findings"]
    for item in items:
        if (not item["hidden"] and item["rule"] == body.get("rule") and item["target_key"] == body.get("target_key")
                and item["fingerprint"] == body.get("fingerprint") and item["review_version"] == body.get("review_version")):
            return
    raise homecare_store.Conflict("version_conflict")
