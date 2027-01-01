"""Documents received from other offices: when, from whom and which version each copy came (#1181).

The kinds are a module's declaration (``Module.received_kinds``). A receipt is never changed: a newer version is a row
that names the one it follows (``supersedes``), a mistake is undone by a row that names it (``reverses``). Only the copy
is recorded here; the original is neither written nor sent.

A kind declared as an order (#1182) also names its physician, in ``received_orders``, and has to have its dates. A module
keeps its own items of an order in its own table that references ``receipt_id``, written in the caller's transaction
of ``record_tx``.
"""
from __future__ import annotations

from datetime import date
import json
import time

import homecare_orders as orders
import homecare_records as records
import homecare_settings
from homecare_store import Conflict, audit, in_values
from homecare_visits import site_today

FIELDS = ("patient_id", "kind", "received_on", "organization_id", "document_version", "issued_on", "valid_from",
          "valid_until", "file_id", "supersedes", "note")
# What only an order has. It is kept beside the receipt, never in it.
ORDER_FIELD = "physician_name"
VERSION_LIMIT, NOTE_LIMIT, PHYSICIAN_LIMIT = 60, 200, 60

# What the audit log, which is read across the office, may hold: ids, codes and dates. Of the free text and the names it
# has only which were filled in (``filled``); the values stay on the patient's record.
_AUDITED = ("patient_id", "kind", "received_on", "organization_id", "issued_on", "valid_from", "valid_until", "file_id",
            "supersedes", "reverses")
_AUDITED_AS_FILLED = ("document_version", "note", ORDER_FIELD)

_REVERSED = "EXISTS(SELECT 1 FROM received_documents u WHERE u.reverses=d.receipt_id)"
_FOLLOWED = ("EXISTS(SELECT 1 FROM received_documents n WHERE n.supersedes=d.receipt_id AND NOT EXISTS("
             "SELECT 1 FROM received_documents u WHERE u.reverses=n.receipt_id))")
# A receipt in force: no reversal row, not reversed, and no newer version that still stands. ``d`` is received_documents.
_CURRENT = f"d.reverses IS NULL AND NOT {_REVERSED} AND NOT {_FOLLOWED}"
# The reversal that last put a receipt back in force, NULL when none did.
_RESTORED_BY = ("(SELECT MAX(u.receipt_id) FROM received_documents n JOIN received_documents u ON u.reverses=n.receipt_id "
                "WHERE n.supersedes=d.receipt_id)")


# ---- writes ----

def _require_enabled(registry, kind):
    if kind not in registry.received_kinds:
        raise ValueError("module_disabled" if kind in registry.known_received_kinds else "bad_request")


def _clean(registry, values, today):
    """The checked fields of one receipt; the rows it names are checked by ``record_tx``."""
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, (*FIELDS, ORDER_FIELD))
    row = {}
    for field in ("patient_id", "organization_id", "file_id", "supersedes"):
        row[field] = records.optional_positive_id(values, bad, field)
    bad += [field for field in ("patient_id", "organization_id") if row[field] is None and field not in bad]
    row["kind"] = values.get("kind")
    if not isinstance(row["kind"], str) or not row["kind"]:
        bad.append("kind")
    declared = registry.known_received_kinds.get(row["kind"]) if "kind" not in bad else None
    order = declared is not None and declared.order
    for field in ("received_on", "issued_on", "valid_from", "valid_until"):
        row[field] = values.get(field) or None
        if row[field] is not None and not records.calendar_date(row[field]):
            bad.append(field)
    row["document_version"] = records.text_field(values, bad, "document_version", VERSION_LIMIT)
    row["note"] = records.text_field(values, bad, "note", NOTE_LIMIT)
    row[ORDER_FIELD] = records.text_field(values, bad, ORDER_FIELD, PHYSICIAN_LIMIT, required=order)
    if order:
        bad += [field for field in orders.REQUIRED if row[field] is None]
    elif declared is not None and row[ORDER_FIELD]:
        bad.append(ORDER_FIELD)
    if not bad:
        # The record says what has arrived, so neither the day nor the document's own date lies ahead of it.
        if row["received_on"] is None or row["received_on"] > today:
            bad.append("received_on")
        elif row["issued_on"] and row["issued_on"] > row["received_on"]:
            bad.append("issued_on")
        bad += orders.period_problems(row["valid_from"], row["valid_until"], max_days=declared and declared.max_days,
                                      max_months=declared and declared.max_months)
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return row


def _insert(db, row, *, reverses, actor, order=None):
    """One receipt and, for an order, what only an order has. Both are in the caller's transaction."""
    order = order or {}
    row = {**row, "reverses": reverses, "actor": actor, "created_at": time.time()}
    names = tuple(row)
    receipt_id = db.execute(f"INSERT INTO received_documents({','.join(names)}) VALUES({','.join('?' * len(names))})",
                            tuple(row.values())).lastrowid
    if order:
        db.execute(f"INSERT INTO received_orders(receipt_id,{ORDER_FIELD}) VALUES(?,?)", (receipt_id, order[ORDER_FIELD]))
    recorded = {**row, **order}
    audit(db, actor, "received_document.reverse" if reverses else "received_document.record", receipt_id, None,
          {**{key: recorded[key] for key in _AUDITED if recorded.get(key) is not None},
           "filled": [key for key in _AUDITED_AS_FILLED if recorded.get(key)]})
    # A receipt never changes, so its version is always the first; the browser asks every saved record for one.
    return {"receipt_id": receipt_id, **row, **order, "version": 1}


def record_tx(db, registry, values, *, actor, today=None):
    """Record one received copy. ``supersedes`` names the version it follows, which has to be the one in force."""
    if not db.in_transaction:
        raise RuntimeError("received document write outside transaction")
    records.require_actor(db, actor)
    row = _clean(registry, values, today or site_today())
    physician = row.pop(ORDER_FIELD)
    _require_enabled(registry, row["kind"])
    patient_id = row["patient_id"]
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")
    # The sender is an office of this patient, present or past: another patient's office is a slip of the choice.
    office = db.execute("SELECT o.name FROM organizations o WHERE o.organization_id=? AND EXISTS(SELECT 1 FROM "
                        "patient_organizations l WHERE l.organization_id=o.organization_id AND l.patient_id=?)",
                        (row["organization_id"], patient_id)).fetchone()
    if office is None:
        raise records.InvalidFields(["organization_id"])
    if row["file_id"] and db.execute("SELECT 1 FROM patient_files WHERE file_id=? AND patient_id=? AND "
                                     "withdrawn_at IS NULL", (row["file_id"], patient_id)).fetchone() is None:
        raise records.InvalidFields(["file_id"])
    if row["supersedes"]:
        if db.execute("SELECT 1 FROM received_documents WHERE receipt_id=? AND patient_id=? AND kind=?",
                      (row["supersedes"], patient_id, row["kind"])).fetchone() is None:
            raise records.InvalidFields(["supersedes"])
        if db.execute(f"SELECT 1 FROM received_documents d WHERE d.receipt_id=? AND {_CURRENT}",
                      (row["supersedes"],)).fetchone() is None:
            raise Conflict("version_conflict")
    return _insert(db, {**row, "organization_name": office["name"]}, reverses=None, actor=actor,
                   order={ORDER_FIELD: physician} if physician else None)


def reverse_tx(db, registry, receipt_id, *, actor):
    """Undo a mistaken receipt with a row of its own; the version before it is in force again.

    A version that a newer one follows is undone only after the newer one: otherwise the versions on both sides of it
    would be in force at once."""
    records.require_write_target(db, actor, "receipt", receipt_id)
    row = db.execute(f"SELECT d.*,{_REVERSED} AS reversed,{_FOLLOWED} AS followed FROM received_documents d "
                     "WHERE d.receipt_id=?", (receipt_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    _require_enabled(registry, row["kind"])
    if row["reversed"]:
        raise Conflict("already_reversed")
    if row["reverses"] is not None or row["followed"]:
        raise Conflict("not_reversible")
    copied = {field: row[field] for field in (*FIELDS, "organization_name") if field not in ("supersedes", "note")}
    return _insert(db, {**copied, "note": f"記録 {receipt_id} の打ち消し"}, reverses=receipt_id, actor=actor)


# ---- office statistics ----

def current_order_periods(db, kinds, patient_ids):
    """Current order receipts of ``kinds`` for the report, including ones whose dates cannot be read.

    Rows are the append-only receipts in force, never reversed or superseded history. ``valid_until`` is the inclusive
    last valid day exactly as the period type stores it; no next-day conversion belongs in the shared report."""
    ids = sorted({int(patient_id) for patient_id in patient_ids})
    kinds = sorted(kinds)
    if not ids or not kinds:
        return []
    patient_marks, patient_args = in_values(ids)
    kind_marks, kind_args = in_values(kinds)
    return [dict(row) for row in db.execute(
        "SELECT d.receipt_id,d.patient_id,d.kind,d.issued_on,d.valid_from,d.valid_until,d.received_on "
        "FROM received_documents d JOIN patients p USING(patient_id) "
        f"WHERE p.status='active' AND {_CURRENT} AND d.patient_id IN ({patient_marks}) AND d.kind IN ({kind_marks}) "
        "ORDER BY d.patient_id,d.valid_until,d.receipt_id", (*patient_args, *kind_args))]


# ---- how near the end of a period is ----

def _warnings(db, registry):
    """``{kind: days before the end that it is called near, or None}`` for the kinds of the enabled modules."""
    keys = {declared.warn_days for declared in registry.received_kinds.values() if declared.warn_days}
    days = {key: homecare_settings.value(db, registry, key) for key in sorted(keys)}
    return {kind: days.get(declared.warn_days) for kind, declared in registry.received_kinds.items()}


def _ending(db, registry, patient_ids=None):
    """Receipts in force of active patients that have an end, of the enabled modules' kinds, earliest end first."""
    clause, params = ("", ()) if patient_ids is None else (
        " AND d.patient_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(patient_ids)),))
    return [row for row in db.execute(
        f"SELECT d.*,{_RESTORED_BY} AS restored_by FROM received_documents d JOIN patients p USING(patient_id) WHERE p.status='active' "
        f"AND d.valid_until IS NOT NULL AND {_CURRENT}{clause} ORDER BY d.valid_until,d.receipt_id", params)
        if row["kind"] in registry.received_kinds]


def alerts(db, registry, today):
    """The receipts whose period has ended or is near its end, each with the one sentence a notice shows.

    ``restored_by`` is the reversal that put the receipt back in force, or None.

    The number of queries does not depend on the number of patients, and nothing is read when no kind is declared."""
    if not getattr(registry, "received_kinds", None):
        return []
    warnings, out = _warnings(db, registry), []
    for row in _ending(db, registry):
        standing = orders.standing(row["valid_until"], warnings[row["kind"]], today)
        if standing:
            end = date.fromisoformat(row["valid_until"])
            said = (f"{registry.received_kinds[row['kind']].label}（{row['organization_name']}）の有効期間は"
                    f"{end.year}年{end.month}月{end.day}日まで")
            said += "でした。新しい版の記録が見つかりません。" if standing == "expired" else "です。"
            out.append({"receipt_id": row["receipt_id"], "patient_id": row["patient_id"], "standing": standing,
                        "restored_by": row["restored_by"], "text": said})
    return out


def outlook(db, registry, patient_ids, today):
    """One date per patient, the earliest end of a period, in the shape a module's ``api.outlook`` returns."""
    ends = {}
    for row in _ending(db, registry, patient_ids):
        ends.setdefault(row["patient_id"], []).append(row["valid_until"])
    return [{"patient_id": patient, "kind": "core.received_until", "date": days[0], "more": len(days) - 1,
             **({"mark": "期限切れ"} if days[0] < today else {})} for patient, days in ends.items()]


# ---- the patient's screen ----

def for_patient(db, registry, patient_id, *, today=None):
    """What one patient's screen shows: every receipt, newest first, and what a new one may name.

    A reversal is told on the receipt it undoes. A disabled module's receipts stay readable and offer nothing,
    and their periods are no longer told, as in the notices."""
    today, warnings = today or site_today(), _warnings(db, registry)
    items = []
    for row in db.execute(
            f"SELECT d.*,o.physician_name,s.name AS staff_name,f.title,f.format,f.orientation,f.withdrawn_at,{_FOLLOWED} AS followed,"
            "u.created_at AS reversed_at,r.name AS reversed_by FROM received_documents d "
            "JOIN staff s ON s.staff_id=d.actor LEFT JOIN received_orders o ON o.receipt_id=d.receipt_id LEFT JOIN patient_files f ON f.file_id=d.file_id "
            "LEFT JOIN received_documents u ON u.reverses=d.receipt_id LEFT JOIN staff r ON r.staff_id=u.actor "
            "WHERE d.patient_id=? AND d.reverses IS NULL ORDER BY d.received_on DESC,d.receipt_id DESC", (patient_id,)):
        declared = registry.known_received_kinds.get(row["kind"])
        state = "reversed" if row["reversed_at"] is not None else "superseded" if row["followed"] else "current"
        enabled = row["kind"] in registry.received_kinds
        items.append({
            **{key: row[key] for key in ("receipt_id", "patient_id", "kind", "received_on", "organization_id",
                                         "organization_name", "document_version", "issued_on", "valid_from",
                                         "valid_until", "physician_name", "supersedes", "note", "staff_name", "created_at",
                                         "reversed_at", "reversed_by")},
            "label": declared.label if declared else "今は使っていない種類", "state": state,
            "enabled": enabled,
            "standing": orders.standing(row["valid_until"], warnings[row["kind"]], today)
            if enabled and state == "current" else "",
            "file": {"file_id": row["file_id"], "title": row["title"], "format": row["format"],
                     "orientation": row["orientation"], "withdrawn": row["withdrawn_at"] is not None}
            if row["file_id"] else None})
    return {"items": items, "kinds": {kind: declared.label for kind, declared in registry.received_kinds.items()},
            "orders": {kind: {"max_days": declared.max_days, "max_months": declared.max_months}
                       for kind, declared in registry.received_kinds.items() if declared.order},
            "organizations": [dict(row) for row in db.execute(
                "SELECT organization_id,name FROM organizations WHERE organization_id IN (SELECT organization_id FROM "
                "patient_organizations WHERE patient_id=?) ORDER BY kana,name,organization_id", (patient_id,))],
            "files": [dict(row) for row in db.execute(
                "SELECT file_id,title,taken_on FROM patient_files WHERE patient_id=? AND withdrawn_at IS NULL "
                "ORDER BY file_id DESC", (patient_id,))]}
