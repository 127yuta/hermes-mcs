"""外部の読み手（施設・関係機関）へ伝えた事実と、その人が確かめた事実の記録（#1185）。

外部の読み手は台帳の利用者ではない。確かめた人の氏名・役職は、職員が聞き取って記録する。確認は、この表の伝達のほか、
予定表を渡した記録（homecare_handovers）と文書の提供の記録（homecare_document_delivery）にも付けられる。渡した記録は写さない。

伝える対象の種類と今の版は職種モジュールが返し、core は伝えた版・確かめた版と比べるだけで、中身の意味を持たない。
記録は追記だけで、対象が変わっても確認の行は消さない。電話の結果や折り返しは連絡の記録（homecare_contacts）が持つ。
監査には ID・版・方法・日付だけを入れ、要約と、確かめた人の氏名・役職は入れない。
"""
from __future__ import annotations

import json

import homecare_document_delivery as delivery
import homecare_documents as documents
import homecare_facilities as facilities
import homecare_handovers as handovers
import homecare_links as links
import homecare_organizations as organizations
import homecare_recipient_schedules as recipient_schedules
import homecare_records as records
import homecare_visits as visits
from homecare_document_context import ContextError
from homecare_modules import read_hook
from homecare_store import Conflict, audit
from mcs_util import positive

METHODS = {**delivery.METHODS, "phone": handovers.METHODS["phone"]}
RECIPIENT_TYPES = ("facility", "organization")
SOURCES = {"staff": "職員の聞き取り", "suggestion": "候補の採用"}
FIELDS = ("patient_id", "recipient_type", "recipient_id", "recipient_contact_id", "subject_kind", "subject_id", "method",
          "told_on", "summary")
CONFIRM_FIELDS = ("confirmed_by", "confirmed_role", "recipient_contact_id", "confirmed_on")
SUMMARY_LIMIT, PERSON_LIMIT = 200, 60
SHOWN = 50
_NOT_AUDITED = ("summary", "confirmed_by", "confirmed_role", "subject_digest", "confirmed_digest", "source", "actor",
                "created_at")
# 確認の記録が無いことは、確かめていないことを意味しない。版を読めないときは、どの版への確認かを言わない。
STATES = {"current": "今の版を確認", "previous": "前の版への確認", "none": "確認の記録が見つかりません",
          "unknown": "今の版を確かめられません"}

_SHARED = "t.method,t.reverses,t.actor,t.created_at"
# 渡した記録の3つの表を同じ形で読む。t が渡した記録で、version と digest は渡したときの内容を指す。
_TARGETS = {
    "communication": ("communications", "communication_id", (
        f"SELECT t.communication_id AS id,{_SHARED},t.patient_id,t.recipient_type,t.recipient_id,t.told_on AS done_on,"
        "t.summary AS note,t.subject_kind AS kind,t.subject_id AS subject_id,'' AS month,t.subject_version AS version,"
        "t.subject_digest AS digest,NULL AS current_version,NULL AS current_digest FROM communications t")),
    "handover": ("schedule_handovers", "handover_id", (
        f"SELECT t.handover_id AS id,{_SHARED},CASE t.recipient_type WHEN 'patient' THEN t.recipient_id END AS patient_id,"
        "t.recipient_type,t.recipient_id,t.handed_on AS done_on,t.note,'' AS kind,NULL AS subject_id,t.month,"
        "NULL AS version,t.hash AS digest,NULL AS current_version,NULL AS current_digest FROM schedule_handovers t")),
    "provision": ("document_provisions", "provision_id", (
        f"SELECT t.provision_id AS id,{_SHARED},d.patient_id,'organization' AS recipient_type,"
        "d.recipient_organization_id AS recipient_id,t.provided_on AS done_on,t.note,d.kind,d.document_id AS subject_id,"
        "'' AS month,t.confirmed_version AS version,v.digest,d.confirmed_version AS current_version,"
        "c.digest AS current_digest FROM document_provisions t JOIN documents d USING(document_id) "
        "JOIN document_versions v ON v.document_id=t.document_id AND v.confirmed_version=t.confirmed_version "
        "JOIN document_versions c ON c.document_id=d.document_id AND c.confirmed_version=d.confirmed_version")),
}


def _load(db, target, where, params):
    """Rows of one of the three tables in the common shape, the latest day first."""
    table, key, select = _TARGETS[target]
    return [{**dict(row), "target": target, "reversed": bool(row["reversed"])} for row in db.execute(
        f"SELECT x.*,EXISTS(SELECT 1 FROM {table} r WHERE r.reverses=x.id) AS reversed FROM ({select}) x "
        f"WHERE {where} ORDER BY x.done_on DESC,x.id DESC", params)]


def _with_provision_date_state(db, registry, rows, allowed):
    """文書の提供だけに、種別ごとの検査が示す対象日との関係を足す。事実の日付は書き換えない。"""
    editions = {}
    for row in rows:
        if row["target"] != "provision":
            continue
        check = getattr(registry, "document_provision_checks", {}).get(row["kind"])
        if check is None:
            continue
        key = (row["subject_id"], row["version"])
        if key not in editions:
            try:
                editions[key] = documents.version(db, registry, row["subject_id"], row["version"], allowed=allowed)
            except (ContextError, ValueError):
                editions[key] = None
        edition = editions[key]
        target = check.document_target_date(db, edition) if edition is not None else None
        row["provision_target_date"] = target
        row["provided_date_state"] = check.state(target, row["done_on"])
    return rows


# ---- 相手 ----

def _contacts(db, recipient_type, recipient_id):
    """The people of a facility or an office that staff may name, as ``{contact_id: row}``."""
    if recipient_type == "facility":
        rows = db.execute("SELECT * FROM facility_contacts WHERE facility_id=? AND active=1 ORDER BY contact_id",
                          (recipient_id,)).fetchall()
    else:
        rows = organizations.contacts_of(db, recipient_id) if recipient_type == "organization" else ()
    return {row["contact_id"]: {"id": row["contact_id"], "name": row["name"], "role": row["role"]} for row in rows}


def _contact(db, values, bad, recipient_type, recipient_id):
    """The optional reference to a person of the recipient; one of another place is refused."""
    contact_id = records.optional_positive_id(values, bad, "recipient_contact_id")
    if contact_id is not None and contact_id not in _contacts(db, recipient_type, recipient_id):
        bad.append("recipient_contact_id")
    return contact_id


def _recipients_of(db, patient_id):
    """The facilities the patient lives or lived in and the offices linked to them, present or past."""
    return [dict(row) for row in db.execute(
        "SELECT 'facility' AS type,f.facility_id AS id,f.name FROM facilities f WHERE f.facility_id IN "
        "(SELECT facility_id FROM patient_residencies WHERE patient_id=?) UNION ALL "
        "SELECT 'organization',o.organization_id,o.name FROM organizations o WHERE o.organization_id IN "
        "(SELECT organization_id FROM patient_organizations WHERE patient_id=?) ORDER BY 1,3,2", (patient_id, patient_id))]


# ---- 今の版 ----

def _subjects(db, registry, kind, patient_ids):
    """What an enabled module says may be told about these patients: ``{subject_id: {"patient_id", "label", "version",
    "digest"}}``, or None when it cannot be read or breaks the contract. One malformed row drops the whole answer:
    the rest would hide that something is missing."""
    if kind not in registry.communication_subjects:
        return None
    hook = registry.module(kind.split(".", 1)[0]).api.communication_subjects
    found = read_hook(hook, db, kind, tuple(sorted(patient_ids)))
    if not isinstance(found, dict) or not all(
            positive(ident) and isinstance(row, dict) and set(row) == {"patient_id", "label", "version", "digest"}
            and row["patient_id"] in patient_ids and positive(row["version"])
            and isinstance(row["label"], str) and row["label"].strip()
            and isinstance(row["digest"], str) and 1 <= len(row["digest"]) <= 64 for ident, row in found.items()):
        return None
    return found


def _mark_current(db, registry, rows):
    """Add ``current``, the version of what each row handed over as it stands now, or None when nothing tells it.

    Each kind of subject and each month's schedule is read once however many rows name it."""
    asked, digests = {}, {}
    for row in rows:
        if row["target"] == "communication":
            asked.setdefault(row["kind"], set()).add(row["patient_id"])
    known = {kind: _subjects(db, registry, kind, ids) or {} for kind, ids in asked.items()}
    for row in rows:
        if row["target"] == "communication":
            now = known[row["kind"]].get(row["subject_id"])
            row["current"] = (None if now is None or now["patient_id"] != row["patient_id"]
                              else {"version": now["version"], "digest": now["digest"]})
        elif row["target"] == "handover":
            key = (row["recipient_type"], row["recipient_id"], row["month"])
            if key not in digests:
                # 渡したときの要約は全行のものなので、範囲を限った起動でも全行の要約と比べる（行は返さない）。
                digests[key] = recipient_schedules._hash(recipient_schedules.rows(db, registry, *key))
            row["current"] = {"version": None, "digest": digests[key]}
        else:
            row["current"] = {"version": row["current_version"], "digest": row["current_digest"]}
    return rows


# ---- 記録 ----

def _require_expected(current, expected):
    """The version the screen showed must still be the current one; an unreadable one was shown as None."""
    if expected != current:
        raise Conflict("version_conflict")


def _clean(db, registry, values):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, FIELDS)
    row = {field: records.optional_positive_id(values, bad, field) for field in ("patient_id", "recipient_id", "subject_id")}
    bad += [field for field, value in row.items() if value is None]
    row["recipient_type"], row["subject_kind"] = values.get("recipient_type"), values.get("subject_kind")
    if row["recipient_type"] not in RECIPIENT_TYPES:
        bad.append("recipient_type")
    if not isinstance(row["subject_kind"], str) or row["subject_kind"] not in registry.known_communication_subjects:
        bad.append("subject_kind")
    row["method"] = values.get("method")
    if not isinstance(row["method"], str) or row["method"] not in METHODS:
        bad.append("method")
    row["told_on"] = records.past_date(values, bad, "told_on", visits.site_today())
    row["summary"] = records.text_field(values, bad, "summary", SUMMARY_LIMIT, required=True)
    if not bad:
        # 相手は、その患者が入居した施設か、紐付けた関係機関に限る。ほかの相手は選び間違いとして拒む。
        if not any((place["type"], place["id"]) == (row["recipient_type"], row["recipient_id"])
                   for place in _recipients_of(db, row["patient_id"])):
            bad.append("recipient_id")
        else:
            row["recipient_contact_id"] = _contact(db, values, bad, row["recipient_type"], row["recipient_id"])
    if bad:
        raise records.InvalidFields(bad)
    if row["subject_kind"] not in registry.communication_subjects:
        raise ValueError("module_disabled")
    return row


def _require_write(db, actor):
    if not db.in_transaction:
        raise RuntimeError("communication write outside transaction")
    records.require_actor(db, actor)


def _insert(db, table, key, row, *, reverses, actor):
    row = {**row, "reverses": reverses, "actor": actor, "created_at": visits.site_now().timestamp()}
    ident = db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' for _ in row)})",
                       tuple(row.values())).lastrowid
    kind = {"communications": ("communication.record", "communication.reverse"),
            "communication_confirmations": ("communication.confirm", "communication.confirm_reverse")}[table]
    audit(db, actor, kind[reverses is not None], ident, None, {
        field: value for field, value in row.items()
        if value is not None and field not in _NOT_AUDITED})
    # 行は変わらないので版は常に1。画面の共通の保存処理が、保存した記録に版を求める。
    return {key: ident, **row, "version": 1}


def record_tx(db, registry, values, *, actor, expected=None, allowed=None):
    """Record that staff told a facility or an office about one subject as it stands now.

    The stored version and digest are the module's, never the browser's; ``expected`` is what the screen showed."""
    _require_write(db, actor)
    row = _clean(db, registry, values)
    links.require_patient_scope(db, row["patient_id"], allowed)
    found = _subjects(db, registry, row["subject_kind"], {row["patient_id"]})
    now = None if found is None else found.get(row["subject_id"])
    if found is not None and now is None:
        raise records.InvalidFields(["subject_id"])
    if now is None:
        raise Conflict("version_conflict")  # 読めないので、どの版を伝えたかを残せない
    _require_expected({"version": now["version"], "digest": now["digest"]}, expected)
    return _insert(db, "communications", "communication_id", {
        **row, "subject_version": now["version"], "subject_digest": now["digest"]}, reverses=None, actor=actor)


def _reversal(db, table, key, ident):
    """The row to undo without the columns the new row sets itself."""
    row = db.execute(f"SELECT * FROM {table} WHERE {key}=?", (ident,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    records.require_reversible(db, table, key, row)
    return {field: row[field] for field in row.keys() if field not in (key, "reverses", "actor", "created_at")}


def reverse_tx(db, communication_id, *, actor, allowed=None):
    """Correct a mistaken communication with a reversal row; the original and its confirmations stay."""
    _require_write(db, actor)
    links.require_row_patient_scope(db, "communications", "communication_id", communication_id, allowed)
    row = _reversal(db, "communications", "communication_id", communication_id)
    return _insert(db, "communications", "communication_id", {**row, "summary": f"記録 {communication_id} の打ち消し"},
                   reverses=communication_id, actor=actor)


def _whole(db, registry, row, allowed):
    """Whether this launch sees every patient whose information the row handed over."""
    try:
        if row["target"] == "handover":
            recipient_schedules.require_full_view(db, registry, row["recipient_type"], row["recipient_id"], row["month"],
                                                  allowed)
        else:
            links.require_patient_scope(db, row["patient_id"], allowed)
    except ValueError:
        return False
    return True


def _require_target(db, registry, target, ident, allowed):
    """The record a confirmation is about. A restricted launch gets one answer for a missing row and for one it does
    not see in full, so that it cannot confirm a part of what covers several patients."""
    if not isinstance(target, str) or target not in _TARGETS:
        raise ValueError("bad_request")
    row = next(iter(_load(db, target, "x.id=?", (ident,))), None)
    if row is None or not _whole(db, registry, row, allowed):
        raise ValueError("not_found" if allowed is None else "project_not_allowed")
    return _with_provision_date_state(db, registry, [row], allowed)[0]


def _enabled(registry, row):
    """Whether the module whose subject or document this is may still be written to."""
    if row["target"] == "communication":
        return row["kind"] in registry.communication_subjects
    return row["target"] == "handover" or any(schema.kind == row["kind"] for module in registry.modules
                                              for schema in module.documents)


def confirm_tx(db, registry, target, target_id, values, *, actor, expected=None, allowed=None, suggestion_id=None):
    """Record that someone outside confirmed what was handed over: the version of that record, whatever is current.

    ``expected`` is the current version the screen showed, so staff never call an old version the current one by
    mistake. ``suggestion_id`` is set only when staff adopted a suggestion."""
    _require_write(db, actor)
    row = _require_target(db, registry, target, target_id, allowed)
    if not _enabled(registry, row):
        raise ValueError("module_disabled")
    if row["reverses"] is not None or row["reversed"]:
        raise Conflict("already_reversed")
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, CONFIRM_FIELDS)
    person: dict = {field: records.text_field(values, bad, field, PERSON_LIMIT)
                    for field in ("confirmed_by", "confirmed_role")}
    if not bad and not any(person.values()):
        bad.append("confirmed_by")
    person["recipient_contact_id"] = _contact(db, values, bad, row["recipient_type"], row["recipient_id"])
    person["confirmed_on"] = records.past_date(values, bad, "confirmed_on", visits.site_today())
    if not bad and person["confirmed_on"] < row["done_on"]:
        bad.append("confirmed_on")  # 渡す前に確かめることはできない
    if bad:
        raise records.InvalidFields(bad)
    _require_expected(_mark_current(db, registry, [row])[0]["current"], expected)
    saved = _insert(db, "communication_confirmations", "confirmation_id", {
        **{key: target_id if name == target else None for name, (_table, key, _select) in _TARGETS.items()}, **person,
        "confirmed_version": row["version"], "confirmed_digest": row["digest"],
        "source": "staff" if suggestion_id is None else "suggestion", "suggestion_id": suggestion_id},
        reverses=None, actor=actor)
    return {**saved, "patient_id": row["patient_id"]}  # 再送への答えも、この患者の範囲で確かめ直される


def reverse_confirmation_tx(db, registry, confirmation_id, *, actor, allowed=None):
    """Correct a mistaken confirmation with a reversal row; the original stays."""
    _require_write(db, actor)
    held = db.execute("SELECT * FROM communication_confirmations WHERE confirmation_id=?", (confirmation_id,)).fetchone()
    if held is None:
        raise ValueError("not_found" if allowed is None else "project_not_allowed")
    target, ident = next((name, held[key]) for name, (_table, key, _select) in _TARGETS.items() if held[key] is not None)
    patient_id = _require_target(db, registry, target, ident, allowed)["patient_id"]
    row = _reversal(db, "communication_confirmations", "confirmation_id", confirmation_id)
    saved = _insert(db, "communication_confirmations", "confirmation_id", row, reverses=confirmation_id, actor=actor)
    return {**saved, "patient_id": patient_id}


# ---- 読取り ----

def _confirmations(db, rows):
    """The confirmations of each row, oldest first, without the reversal rows themselves."""
    out = {(row["target"], row["id"]): [] for row in rows}
    for target, (_table, key, _select) in _TARGETS.items():
        ids = [row["id"] for row in rows if row["target"] == target]
        for held in db.execute(
                f"SELECT c.*,c.{key} AS target_id,s.name AS staff_name,EXISTS(SELECT 1 FROM communication_confirmations r "
                "WHERE r.reverses=c.confirmation_id) AS reversed FROM communication_confirmations c "
                f"JOIN staff s ON s.staff_id=c.actor WHERE c.reverses IS NULL AND c.{key} IN "
                "(SELECT value FROM json_each(?)) ORDER BY c.confirmation_id", (json.dumps(ids),)):
            out[target, held["target_id"]].append({
                **{field: held[field] for field in ("confirmation_id", "confirmed_by", "confirmed_role", "confirmed_on",
                                                    "confirmed_version", "confirmed_digest", "staff_name", "created_at")},
                "source_label": SOURCES[held["source"]], "reversed": bool(held["reversed"])})
    return out


def _state(current, confirmations):
    held = [row for row in confirmations if not row["reversed"]]
    if not held:
        return "none"
    if current is None:
        return "unknown"
    return "current" if any({"version": row["confirmed_version"], "digest": row["confirmed_digest"]} == current
                            for row in held) else "previous"


def _label(registry, row):
    if row["target"] == "handover":
        return f"{int(row['month'][:4])}年{int(row['month'][5:])}月の予定表"
    if row["target"] == "communication":
        return registry.known_communication_subjects.get(row["kind"], "今は使っていない種類")
    name = next((module.drafters[row["kind"]] for module in registry.bundled if row["kind"] in module.drafters), "文書")
    return f"{name}　確定 第{row['version']}版"


def _method_label(row):
    known = {"communication": METHODS, "handover": handovers.METHODS, "provision": delivery.METHODS}[row["target"]]
    return known.get(row["method"], "")


def _listed(db, registry, rows, allowed):
    """The answer both reads share: the latest rows with their state, and who may be named as having confirmed.

    A schedule covering a patient outside the launch scope answers only the day it was handed over and its state."""
    rows = sorted(rows, key=lambda row: (row["done_on"], row["created_at"]), reverse=True)
    shown = _with_provision_date_state(db, registry, rows[:SHOWN], allowed)
    shown = _mark_current(db, registry, shown)
    held = _confirmations(db, shown)
    staff = {row["staff_id"]: row["name"] for row in db.execute("SELECT staff_id,name FROM staff")}
    patients = {row["patient_id"]: row["name"] for row in db.execute(
        "SELECT patient_id,name FROM patients WHERE patient_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({row["patient_id"] for row in shown if row["patient_id"]})),))}
    seen = [_whole(db, registry, row, allowed) for row in shown]
    places = {(row["recipient_type"], row["recipient_id"]) for row, whole in zip(shown, seen) if whole and row["recipient_id"]}
    names = {place: recipient_schedules.recipient(db, *place)["name"] for place in places}
    items = []
    for row, whole in zip(shown, seen):
        confirmations, place = held[row["target"], row["id"]], (row["recipient_type"], row["recipient_id"])
        state = _state(row["current"], confirmations)
        item = {**{field: row[field] for field in ("target", "id", "done_on", "reversed")}, "partial": not whole,
                "label": _label(registry, row), "state": state, "state_label": STATES[state],
                "writable": whole and not row["reversed"] and _enabled(registry, row)}
        items.append(item)
        if not whole:
            continue
        # 施設・関係機関の予定表のメモには、予定表に行の無い範囲外の人のことも書けるため、全体が見える起動だけに返す。
        withheld = allowed is not None and row["patient_id"] is None
        item.update({
            **{field: row[field] for field in ("patient_id", "recipient_type", "recipient_id", "version", "created_at", "current")},
            # 伏せたことは、メモの有無にかかわらず同じ答えで伝える。
            "note": "" if withheld else row["note"], "note_withheld": withheld,
            "patient": patients.get(row["patient_id"]), "recipient": names.get(place),
            "method_label": _method_label(row), "staff_name": staff.get(row["actor"], ""),
            "changed": None if row["current"] is None else
            row["current"] != {"version": row["version"], "digest": row["digest"]},
            "confirmations": confirmations,
            **({key: row[key] for key in ("provision_target_date", "provided_date_state") if key in row})})
    return {"items": items, "omitted": max(0, len(rows) - SHOWN), "limits": {"summary": SUMMARY_LIMIT, "person": PERSON_LIMIT},
            "contacts": {f"{kind}/{ident}": list(_contacts(db, kind, ident).values()) for kind, ident in sorted(places)}}


def _choices(db, registry, patients, recipients):
    """What may be told about ``patients`` (``{patient_id: name}``) now, and to whom."""
    subjects, unavailable = [], []
    for kind, label in registry.communication_subjects.items():
        found = _subjects(db, registry, kind, set(patients))
        if found is None:
            unavailable.append(label)
            continue
        subjects += [{"kind": kind, "kind_label": label, "subject_id": ident, **row, "patient": patients[row["patient_id"]]}
                     for ident, row in sorted(found.items())]
    # 種類を宣言したモジュールがなければ、伝達を記録する入口そのものを出さない。
    return {"offered": bool(registry.communication_subjects), "subjects": subjects, "unavailable": unavailable,
            "recipients": recipients, "methods": METHODS}


def for_patient(db, registry, patient_id, *, allowed=None):
    """What was handed over about one patient: communications, their own schedule and their documents."""
    links.require_patient_scope(db, patient_id, allowed)
    name = records.get(db, "patient", patient_id)["name"]
    rows = [row for target in _TARGETS for row in _load(db, target, "x.reverses IS NULL AND x.patient_id=?", (patient_id,))]
    return {**_listed(db, registry, rows, allowed),
            "choices": _choices(db, registry, {patient_id: name}, _recipients_of(db, patient_id))}


def for_recipient(db, registry, recipient_type, recipient_id, *, month=None, allowed=None):
    """What was handed to one recipient, limited to the launch scope: a facility's communications and schedules, or,
    with ``month``, only the schedule of that month handed to any kind of recipient."""
    if recipient_type not in (recipient_schedules.FIELDS if month else ("facility",)):
        raise ValueError("bad_request")
    if recipient_type == "patient":
        links.require_patient_scope(db, recipient_id, allowed)
    place = recipient_schedules.recipient(db, recipient_type, recipient_id)
    inside = links.in_scope_patient_ids(db, allowed)
    where, params = "x.reverses IS NULL AND x.recipient_type=? AND x.recipient_id=?", (recipient_type, recipient_id)
    if month:
        return _listed(db, registry, _load(db, "handover", where + " AND x.month=?", (*params, month)), allowed)
    clause, scope = links.patients_clause(inside, "x.patient_id")
    rows = [*_load(db, "handover", where, params), *_load(db, "communication", where + clause, (*params, *scope))]
    residents = facilities.resident_rows(db, today=visits.site_today(), facility_id=recipient_id)
    return {**_listed(db, registry, rows, allowed), "choices": _choices(
        db, registry, {row["patient_id"]: row["name"] for row in residents if inside is None or row["patient_id"] in inside},
        [{"type": recipient_type, "id": recipient_id, "name": place["name"]}])}
