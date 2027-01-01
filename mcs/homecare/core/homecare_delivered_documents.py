"""Documents handed to a patient or family: kind, template version, date, method and recipient (#1344).

Counterpart to ``homecare_received_documents`` across all occupations. Each occupation declares its kinds in
``Module.delivered_kinds`` with the ordered methods it offers and an optional ``version_setting`` so redelivery
candidates are computed purely by rule (``current_template_version > latest_delivered_version``), never by inference.
"""
from __future__ import annotations

import json
import time

from homecare_modules import DELIVERY_METHODS
import homecare_records as records
import homecare_settings
from homecare_store import Conflict, audit
from homecare_visits import site_today

# Keep the established export for history and pharmacy status reads; the canonical contract lives with the module declarations.
METHODS = DELIVERY_METHODS
FIELDS = ("patient_id", "doc_kind", "template_version", "delivered_on", "method", "recipient", "note")
RECIPIENT_LIMIT = 100
NOTE_LIMIT = 200

_AUDITED = ("patient_id", "doc_kind", "template_version", "delivered_on", "method", "reverses")
_AUDITED_AS_FILLED = ("recipient", "note")

_REVERSED = "EXISTS(SELECT 1 FROM delivered_documents u WHERE u.reverses=d.delivery_id)"
# Shared by per-patient reads and aggregate checks. Alias delivered_documents as d.
ACTIVE_DELIVERY_SQL = f"d.reverses IS NULL AND NOT {_REVERSED}"


def _require_enabled(registry, doc_kind):
    if doc_kind not in registry.delivered_kinds:
        raise ValueError("module_disabled" if doc_kind in registry.known_delivered_kinds else "bad_request")


def method_labels(declared):
    """The ordered method choices one delivered-document kind currently offers."""
    return {code: METHODS[code] for code in declared.methods}


def current_template_version(db, registry, doc_kind) -> int:
    """The current template version for ``doc_kind`` from its module's setting, or 0 when unversioned."""
    declared = registry.known_delivered_kinds.get(doc_kind) if registry else None
    if declared is None or not declared.version_setting:
        return 0
    if doc_kind not in registry.delivered_kinds:
        return 0
    val = homecare_settings.value(db, registry, declared.version_setting)
    return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else 0


def _clean(db, registry, values, today):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, FIELDS)
    row = {}
    row["patient_id"] = records.optional_positive_id(values, bad, "patient_id")
    if row["patient_id"] is None and "patient_id" not in bad:
        bad.append("patient_id")
    row["doc_kind"] = values.get("doc_kind")
    if not isinstance(row["doc_kind"], str) or not row["doc_kind"]:
        bad.append("doc_kind")
    row["delivered_on"] = values.get("delivered_on") or None
    if row["delivered_on"] is None or not records.calendar_date(row["delivered_on"]):
        bad.append("delivered_on")
    elif row["delivered_on"] > today:
        bad.append("delivered_on")
    method = values.get("method")
    row["method"] = None if method in (None, "") else method
    if row["method"] is not None and (not isinstance(row["method"], str) or row["method"] not in METHODS):
        bad.append("method")
    row["recipient"] = records.text_field(values, bad, "recipient", RECIPIENT_LIMIT)
    row["note"] = records.text_field(values, bad, "note", NOTE_LIMIT)
    raw_version = values.get("template_version")
    if raw_version is None or raw_version == "":
        row["template_version"] = None
    elif type(raw_version) is int and raw_version >= 0:
        row["template_version"] = raw_version
    else:
        bad.append("template_version")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    kind = row["doc_kind"]
    _require_enabled(registry, kind)
    declared = registry.delivered_kinds[kind]
    if row["method"] is None:
        row["method"] = declared.methods[0]
    elif row["method"] not in declared.methods:
        raise records.InvalidFields(["method"])
    current = current_template_version(db, registry, kind)
    if row["template_version"] is None:
        row["template_version"] = current
    # 確認中に版が進んでも、渡した旧版を残す。版0は版管理のない種類と既存の履歴専用。
    minimum = 1 if declared.version_setting else 0
    if not minimum <= row["template_version"] <= current < 2**63:
        raise records.InvalidFields(["template_version"])
    return row


def _insert(db, row, *, reverses, actor):
    full = {**row, "reverses": reverses, "actor": actor, "created_at": time.time()}
    names = tuple(full)
    delivery_id = db.execute(
        f"INSERT INTO delivered_documents({','.join(names)}) VALUES({','.join('?' * len(names))})",
        tuple(full.values()),
    ).lastrowid
    audit(db, actor, "delivered_document.reverse" if reverses else "delivered_document.record", delivery_id, None,
          {**{key: full[key] for key in _AUDITED if full.get(key) is not None},
           "filled": [key for key in _AUDITED_AS_FILLED if full.get(key)]})
    return {"delivery_id": delivery_id, **full, "version": 1}


def record_tx(db, registry, values, *, actor, today=None):
    """Record one document delivered to a patient or family."""
    if not db.in_transaction:
        raise RuntimeError("delivered document write outside transaction")
    records.require_actor(db, actor)
    row = _clean(db, registry, values, today or site_today())
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (row["patient_id"],)).fetchone() is None:
        raise ValueError("not_found")
    return _insert(db, row, reverses=None, actor=actor)


def reverse_tx(db, registry, delivery_id, *, actor):
    """Undo a mistaken delivery record with a reversal row of its own."""
    records.require_write_target(db, actor, "delivery", delivery_id)
    row = db.execute(
        f"SELECT d.*,{_REVERSED} AS reversed FROM delivered_documents d WHERE d.delivery_id=?",
        (delivery_id,),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    _require_enabled(registry, row["doc_kind"])
    if row["reversed"]:
        raise Conflict("already_reversed")
    if row["reverses"] is not None:
        raise Conflict("not_reversible")
    copied = {field: row[field] for field in FIELDS if field != "note"}
    return _insert(db, {**copied, "note": f"記録 {delivery_id} の打ち消し"}, reverses=delivery_id, actor=actor)


def latest_for_patient(db, patient_id, doc_kind):
    """Latest non-reversed delivery of ``doc_kind`` for ``patient_id``, or None."""
    row = db.execute(
        f"SELECT d.*,s.name AS staff_name FROM delivered_documents d "
        f"JOIN staff s ON s.staff_id=d.actor "
        f"WHERE d.patient_id=? AND d.doc_kind=? AND {ACTIVE_DELIVERY_SQL} "
        f"ORDER BY d.delivered_on DESC,d.delivery_id DESC LIMIT 1",
        (patient_id, doc_kind),
    ).fetchone()
    return dict(row) if row is not None else None


def for_patient(db, registry, patient_id, *, doc_kind=None):
    """All deliveries for one patient, newest first, plus per-kind version summaries."""
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")
    where = "WHERE d.patient_id=? AND d.reverses IS NULL"
    params = [patient_id]
    if doc_kind:
        where += " AND d.doc_kind=?"
        params.append(doc_kind)
    items = []
    latest_by_kind = {}
    for row in db.execute(
        "SELECT d.*,s.name AS staff_name,u.created_at AS reversed_at,r.name AS reversed_by "
        "FROM delivered_documents d "
        "JOIN staff s ON s.staff_id=d.actor "
        "LEFT JOIN delivered_documents u ON u.reverses=d.delivery_id "
        "LEFT JOIN staff r ON r.staff_id=u.actor "
        f"{where} ORDER BY d.delivered_on DESC,d.delivery_id DESC",
        tuple(params),
    ):
        declared = registry.known_delivered_kinds.get(row["doc_kind"])
        state = "reversed" if row["reversed_at"] is not None else "active"
        enabled = row["doc_kind"] in registry.delivered_kinds
        entry = {
            **{key: row[key] for key in ("delivery_id", "patient_id", "doc_kind", "template_version",
                                         "delivered_on", "method", "recipient", "note",
                                         "staff_name", "created_at", "reversed_at", "reversed_by")},
            "label": declared.label if declared else "今は使っていない種類",
            "method_label": METHODS.get(row["method"], row["method"]),
            "state": state,
            "enabled": enabled,
        }
        items.append(entry)
        if state == "active" and row["doc_kind"] not in latest_by_kind:
            latest_by_kind[row["doc_kind"]] = entry
    kinds = {}
    summary = {}
    methods = {}
    for kind, declared in registry.delivered_kinds.items():
        if doc_kind and kind != doc_kind:
            continue
        cur_ver = current_template_version(db, registry, kind)
        offered = method_labels(declared)
        methods.update(offered)
        kinds[kind] = {"label": declared.label, "current_version": cur_ver, "methods": offered}
        latest = latest_by_kind.get(kind)
        summary[kind] = {
            "label": declared.label,
            "current_version": cur_ver,
            "latest": latest,
            "redelivery_needed": bool(latest is not None and cur_ver > 0 and latest["template_version"] < cur_ver),
        }
    return {"patient_id": patient_id, "items": items, "kinds": kinds, "methods": methods, "summary": summary}


def redelivery_candidates(db, registry, doc_kind, *, patient_ids=None, current_version=None):
    """Active patients whose latest delivery of ``doc_kind`` is older than the current template version.

    Patients with no delivery record at all are omitted here (they are undelivered, not redelivery candidates).
    Purely rule-based comparison: ``current_version > latest_template_version``."""
    _require_enabled(registry, doc_kind)
    version = current_template_version(db, registry, doc_kind) if current_version is None else current_version
    if not isinstance(version, int) or version <= 0:
        return []
    clause, params = ("", ()) if patient_ids is None else (
        " AND p.patient_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(patient_ids)),))
    rows = db.execute(
        "SELECT d.delivery_id,d.patient_id,p.name AS patient_name,d.doc_kind,d.template_version,"
        "d.delivered_on,d.method,d.recipient "
        "FROM delivered_documents d JOIN patients p USING(patient_id) "
        f"WHERE p.status='active' AND d.doc_kind=? AND {ACTIVE_DELIVERY_SQL}{clause} "
        "ORDER BY d.patient_id,d.delivered_on DESC,d.delivery_id DESC",
        (doc_kind, *params),
    ).fetchall()
    seen = set()
    candidates = []
    for row in rows:
        pid = row["patient_id"]
        if pid in seen:
            continue
        seen.add(pid)
        if row["template_version"] < version:
            candidates.append({
                "delivery_id": row["delivery_id"],
                "patient_id": pid,
                "patient_name": row["patient_name"],
                "doc_kind": row["doc_kind"],
                "delivered_on": row["delivered_on"],
                "delivered_version": row["template_version"],
                "current_version": version,
                "method": row["method"],
                "method_label": METHODS.get(row["method"], row["method"]),
                "recipient": row["recipient"],
            })
    return candidates
