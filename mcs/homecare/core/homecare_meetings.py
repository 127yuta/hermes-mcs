"""患者に結ぶ会議（#796）。退院前カンファレンスを予定と記録に持ち、決まったことを人の確認つきで台帳へ移す。

会議は訪問ではない。visits には入れず、訪問の回数に数えない。出席する職員の時間は予定の読取りで
「訪問に出られない時間」に束ねる。患者に結ばない会議は staff_events に記録する。
"""
import time

from homecare_modules import CORE, read_hook
import homecare_records as records
import homecare_visits as visits
from homecare_store import Conflict, audit, in_values
from mcs_util import positive

LIMITS = {"place": 100, "participants_note": 2000, "discharge_rx_note": 200, "medication_handover": 500, "next_steps": 500,
          "note": 500, "conveyed_note": 500, "decided_note": 500}
FIELDS = ("kind", "meeting_date", "start_time", "end_time", "place", "participants_note",
          "discharge_planned_on", "discharge_rx_note",
          "first_visit_pref_date", "medication_handover", "next_steps", "note",
          "meeting_reason", "caremanager_organization_id", "attendance", "conveyed_note", "decided_note",
          "careplan_received_on", "travel_before", "travel_after")
REASONS = {"new": "新規", "renewal": "更新", "care_level_change": "区分の変更", "service_change": "サービスの変更",
           "other": "その他"}
ATTENDANCE = {"attend": "出席", "absent_with_reply": "欠席して照会に回答", "absent": "欠席"}


def _clean(db, registry, values):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = []

    def text(key):
        value = values.get(key)
        if value is not None and not isinstance(value, str):
            bad.append(key)
            return ""
        return value or ""

    row = {}
    for field, choices in (("kind", registry.meeting_kinds), ("meeting_reason", REASONS), ("attendance", ATTENDANCE)):
        value = text(field)
        if (value or field == "kind") and value not in choices:
            bad.append(field)
        row[field] = value
    for field in ("meeting_date", "discharge_planned_on", "first_visit_pref_date", "careplan_received_on"):
        day = text(field)
        if (day or field == "meeting_date") and not records.calendar_date(day):
            bad.append(field)
        row[field] = day
    for field in ("start_time", "end_time"):
        value = text(field)
        if value and not records.clock_time(value):
            bad.append(field)
        row[field] = value
    if row["start_time"] and row["end_time"] and not {"start_time", "end_time"}.intersection(bad) \
            and row["end_time"] <= row["start_time"]:
        bad.append("end_time")
    for key in ("travel_before", "travel_after"):
        value = values.get(key, 0)
        if type(value) is not int or not 0 <= value < 1440:
            bad.append(key)
        elif value:
            if not all(records.clock_time(row[field]) for field in ("start_time", "end_time")):
                bad.append(key)
            elif value > (records.clock_minutes(row["start_time"]) if key == "travel_before" else
                          1440 - records.clock_minutes(row["end_time"])):
                bad.append(key)
        row[key] = value
    for field, limit in LIMITS.items():
        value = text(field)
        if len(value) > limit:
            bad.append(field)
        row[field] = value
    org = values.get("caremanager_organization_id")
    if org is not None and (not positive(org) or not db.execute(
            "SELECT 1 FROM organizations WHERE organization_id=?", (org,)).fetchone()):
        bad.append("caremanager_organization_id")
    row["caremanager_organization_id"] = org
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return row


def _attendees(db, staff_ids, held=()):
    if not isinstance(staff_ids, list) or any(not positive(sid) for sid in staff_ids) \
            or len(set(staff_ids)) != len(staff_ids):
        raise records.InvalidFields(["staff_ids"])
    if any(sid not in held and not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1",
                                               (sid,)).fetchone() for sid in staff_ids):
        raise records.InvalidFields(["staff_ids"])
    return staff_ids


def _checked_meeting(db, meeting_id, expected_version, actor):
    records.require_actor(db, actor)
    before = db.execute("SELECT * FROM patient_meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
    if before is None:
        raise ValueError("not_found")
    records.require_same_version(before, expected_version)
    return before


def _staff_ids(db, meeting_id):
    return [row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM patient_meeting_staff WHERE meeting_id=? ORDER BY staff_id", (meeting_id,))]


def _with_staff(db, row):
    return {**dict(row), "staff_ids": _staff_ids(db, row["meeting_id"])}


def _load_parts(db, form, meeting_ids):
    """A module's records of these meetings, refused when they do not have the declared items."""
    parts = form.load(db, meeting_ids)
    types = {field.key: bool if field.type == "checkbox" else str for field in form.fields}
    if (not isinstance(parts, dict) or not set(parts) <= set(meeting_ids)
            or any(not isinstance(part, dict) or {key: type(value) for key, value in part.items()} != types
                   for part in parts.values())):
        raise ValueError("malformed meeting form record")
    return parts


def with_module_parts(db, registry, rows):
    """Add ``module_part`` to the meetings that have a record of their module, one read per kind however many rows.

    A meeting without one gets no key. ``module_part_unavailable`` says the read failed, never that nothing is stored."""
    by_kind = {}
    for row in rows:
        if row["kind"] in registry.meeting_forms:
            by_kind.setdefault(row["kind"], {})[row["meeting_id"]] = row
    for kind, held in by_kind.items():
        parts = read_hook(_load_parts, db, registry.meeting_forms[kind], list(held))
        for meeting_id, row in held.items():
            if parts is None:
                row["module_part_unavailable"] = True
            elif meeting_id in parts:
                row["module_part"] = parts[meeting_id]
    return rows


def _held_part(db, form, meeting_id, field):
    """The stored items of one meeting, None without a record; a failed read refuses the write, naming ``field``."""
    parts = read_hook(_load_parts, db, form, [meeting_id])
    if parts is None:
        raise records.InvalidFields([field])
    return parts.get(meeting_id)


def _module_row(db, registry, kind, values, meeting_id=None):
    """The checked items for the kind's module, or None when the request does not touch them.

    ``meeting_id`` names the meeting whose stored items keep the values the request leaves out. A refused item is
    named ``<kind>.<key>``, as the form names its input."""
    if "module_values" not in values:
        return None
    given, form = values["module_values"], registry.meeting_forms.get(kind)
    if form is None or not isinstance(given, dict) or not set(given) <= {field.key for field in form.fields}:
        raise records.InvalidFields(["module_values"])
    held = _held_part(db, form, meeting_id, "module_values") or {} if meeting_id else {}
    row, bad = {}, []
    checks = {"date": records.calendar_date, "time": records.clock_time}
    for field in form.fields:
        empty = False if field.type == "checkbox" else ""
        value = row[field.key] = given.get(field.key, held.get(field.key, empty))
        if type(value) is not type(empty):
            bad.append(field.key)
        elif field.type == "checkbox":
            continue
        elif not value.strip():
            if field.required or value and field.type not in ("text", "textarea"):
                bad.append(field.key)
        elif (field.type == "select" and value not in field.options
              or field.limit is not None and len(value) > field.limit
              or field.type in checks and not checks[field.type](value)):
            bad.append(field.key)
    if not bad:
        try:
            cleaned = form.clean(db, row)
        except records.InvalidFields as refused:
            bad = refused.fields
        else:
            # None would read as "not touched", and the meeting would be saved without the items.
            if not isinstance(cleaned, dict):
                raise ValueError("malformed meeting form row")
            return cleaned
    raise records.InvalidFields([f"{kind}.{key}" for key in bad])


def create_tx(db, registry, patient_id, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("meeting write outside transaction")
    records.require_actor(db, actor)
    if not db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone():
        raise ValueError("not_found")
    row = _clean(db, registry, values)
    module_row = _module_row(db, registry, row["kind"], values)
    staff_ids = _attendees(db, values.get("staff_ids", []))
    now = time.time()
    db.execute(f"INSERT INTO patient_meetings(patient_id,{','.join(FIELDS)},created_at,updated_at) "
               f"VALUES(?,{','.join('?' * len(FIELDS))},?,?)",
               (patient_id, *(row[key] for key in FIELDS), now, now))
    meeting_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    for staff_id in staff_ids:
        db.execute("INSERT INTO patient_meeting_staff(meeting_id,staff_id) VALUES(?,?)", (meeting_id, staff_id))
    audit(db, actor, "meeting.create", meeting_id, None,
          {"kind": row["kind"], "meeting_date": row["meeting_date"]})
    return _saved(db, registry, meeting_id, row["kind"], module_row, actor)


def _saved(db, registry, meeting_id, kind, module_row, actor):
    """Store the module's items in the same transaction as the meeting, then read both back."""
    if module_row is not None:
        registry.meeting_forms[kind].save_tx(db, meeting_id, module_row, actor=actor)
    row = db.execute("SELECT * FROM patient_meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
    return with_module_parts(db, registry, [_with_staff(db, row)])[0]


def update_tx(db, registry, meeting_id, values, *, expected_version, actor):
    if not db.in_transaction:
        raise RuntimeError("meeting write outside transaction")
    before = _checked_meeting(db, meeting_id, expected_version, actor)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    if "staff_ids" in values:
        staff_ids = _attendees(db, values["staff_ids"], _staff_ids(db, meeting_id))
    merged = {field: values.get(field, before[field]) for field in FIELDS}
    row = _clean(db, registry, merged)
    form = registry.known_meeting_forms.get(before["kind"])
    # The record belongs to the kind it was entered for: neither drop it nor leave it where no screen shows it.
    if form and row["kind"] != before["kind"] and _held_part(db, form, meeting_id, "kind") is not None:
        raise records.InvalidFields(["kind"])
    module_row = _module_row(db, registry, row["kind"], values, meeting_id)
    db.execute(f"UPDATE patient_meetings SET {','.join(key + '=?' for key in FIELDS)},"
               "version=version+1,updated_at=? WHERE meeting_id=?",
               (*(row[key] for key in FIELDS), time.time(), meeting_id))
    if "staff_ids" in values:
        db.execute("DELETE FROM patient_meeting_staff WHERE meeting_id=?", (meeting_id,))
        for staff_id in staff_ids:
            db.execute("INSERT INTO patient_meeting_staff(meeting_id,staff_id) VALUES(?,?)", (meeting_id, staff_id))
    audit(db, actor, "meeting.update", meeting_id, dict(before), None)
    return _saved(db, registry, meeting_id, row["kind"], module_row, actor)


def _list_with_staff(db, rows):
    """Attach attendees only to the selected meetings, preserving the caller's meeting order."""
    by_id = {row["meeting_id"]: dict(row, staff_ids=[]) for row in rows}
    if not by_id:
        return []
    marks, params = in_values(by_id)
    for attendee in db.execute(
            "SELECT meeting_id,staff_id FROM patient_meeting_staff "
            f"WHERE meeting_id IN ({marks}) ORDER BY meeting_id,staff_id", params):
        by_id[attendee["meeting_id"]]["staff_ids"].append(attendee["staff_id"])
    return list(by_id.values())


def of_patient(db, patient_id):
    rows = db.execute(
        "SELECT m.*,o.name AS organization_name FROM patient_meetings m "
        "LEFT JOIN organizations o ON o.organization_id=m.caremanager_organization_id "
        "WHERE m.patient_id=? ORDER BY m.meeting_date DESC,m.start_time DESC,m.meeting_id DESC", (patient_id,))
    return _list_with_staff(db, rows)


def on_day(db, day, *, patients=None):
    """Meetings on one day. ``patients`` limits the rows to those patients (None includes all, empty none) (#1206)."""
    rows = db.execute(
        "SELECT m.*,p.name AS patient_name FROM patient_meetings m JOIN patients p USING(patient_id) "
        "WHERE meeting_date=? ORDER BY m.start_time='',m.start_time,m.meeting_id", (day,))
    visible = (row for row in rows if patients is None or row["patient_id"] in patients)
    return _list_with_staff(db, visible)


def staff_busy_rows(db, staff_id, day):
    """Meeting rows one staff member attends on a day — fed into the schedule's busy time as visit-blocking."""
    return [dict(row) for row in db.execute(
        "SELECT m.* FROM patient_meetings m JOIN patient_meeting_staff ms ON ms.meeting_id=m.meeting_id "
        "WHERE ms.staff_id=? AND m.meeting_date=?", (staff_id, day))]


def staff_busy_times(db, staff_ids, first, last):
    """Read only occupied times, without the patient, meeting notes or location."""
    marks, params = in_values(staff_ids)
    return db.execute(
        "SELECT ms.staff_id,m.meeting_date,m.start_time,m.end_time,m.travel_before,m.travel_after "
        "FROM patient_meetings m JOIN patient_meeting_staff ms ON ms.meeting_id=m.meeting_id "
        f"WHERE ms.staff_id IN ({marks}) AND m.meeting_date BETWEEN ? AND ?", (*params, first, last))


def _open_hospital(db, patient_id):
    row = db.execute("SELECT absence_id,version,started_on FROM patient_absences "
                     "WHERE patient_id=? AND kind='hospital' AND ended_on IS NULL "
                     "ORDER BY started_on DESC LIMIT 1", (patient_id,)).fetchone()
    return dict(row) if row else None


def meeting_list(db, registry, patient_id):
    """Bind the actions offered on the meeting list to the records the operator actually saw."""
    items = with_module_parts(db, registry, of_patient(db, patient_id))
    dates = {row["first_visit_pref_date"] for row in items if row["first_visit_pref_date"]}
    return {"items": items, "hospital": _open_hospital(db, patient_id) if items else None,
            "day_visits": visits.for_dates(db, patient_id, sorted(dates))}


def transfer_discharge_tx(db, meeting_id, *, expected_version, actor, expected_hospital=None):
    """Move the decided discharge day onto the patient's open hospital stay — a person's confirm, never automatic."""
    if not db.in_transaction:
        raise RuntimeError("meeting write outside transaction")
    meeting = _checked_meeting(db, meeting_id, expected_version, actor)
    day = meeting["discharge_planned_on"]
    if not day:
        raise records.InvalidFields(["discharge_planned_on"])
    absence = _open_hospital(db, meeting["patient_id"])
    if expected_hospital is not None and expected_hospital != absence:
        raise Conflict("version_conflict")
    if absence is None:
        raise Conflict("no_open_absence")
    import homecare_absences as absences
    updated = absences.end(db, absence["absence_id"], day, expected_version=absence["version"], actor=actor)
    audit(db, actor, "meeting.transfer_discharge", meeting_id, None,
          {"absence_id": absence["absence_id"], "ended_on": day})
    return {"absence": updated}


def transfer_first_visit_tx(db, registry, meeting_id, values, *, expected_version, actor, expected_visits=None):
    """Create the first visit decided at the conference through the visit write path, inside the caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("meeting write outside transaction")
    meeting = _checked_meeting(db, meeting_id, expected_version, actor)
    day = meeting["first_visit_pref_date"]
    if not day:
        raise records.InvalidFields(["first_visit_pref_date"])
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    if not isinstance(values.get("kind"), str) or values["kind"] in registry.manual_destinations:
        raise records.InvalidFields(["kind"])
    if expected_visits is not None and expected_visits != visits.for_dates(db, meeting["patient_id"], [day])[day]:
        raise Conflict("version_conflict")
    origin = registry.meeting_kinds.get(meeting["kind"], "会議")
    created = visits.create_tx(db, registry,
                               {"patient_id": meeting["patient_id"], "visit_date": day,
                                "kind": values.get("kind") or "", "staff_id": values.get("staff_id"),
                                "start_time": values.get("start_time") or "",
                                "note": f"{origin}で決まった最初の訪問"}, actor=actor)
    audit(db, actor, "meeting.transfer_first_visit", meeting_id, None, {"visit_id": created["visit_id"]})
    return {"visit": created}


def render_answer_html(db, meeting_id, *, registry=CORE):
    """照会への回答の書類（#797）: 会議の記録だけから作る。推論は使わない。読取りだけで何も書かない。"""
    import html
    meeting = db.execute("SELECT * FROM patient_meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
    if meeting is None:
        raise ValueError("not_found")
    patient = db.execute("SELECT name FROM patients WHERE patient_id=?", (meeting["patient_id"],)).fetchone()
    org = None
    if meeting["caremanager_organization_id"]:
        org = db.execute("SELECT name FROM organizations WHERE organization_id=?",
                         (meeting["caremanager_organization_id"],)).fetchone()

    fields = [
        ("患者", patient["name"] if patient else ""),
        ("会議の日", meeting["meeting_date"]),
        ("開催の理由", REASONS.get(meeting["meeting_reason"], meeting["meeting_reason"])),
        ("主催の事業所", org["name"] if org else ""),
        ("参加者", meeting["participants_note"]),
        ("出欠", ATTENDANCE.get(meeting["attendance"], meeting["attendance"])),
        ("伝えたことの要点", meeting["conveyed_note"]),
        ("決まったことの要点", meeting["decided_note"]),
    ]

    def cell(value):
        return html.escape(str(value)) if value else '<span class="missing">未記入</span>'

    body = "".join(f'<tr><th scope="row">{html.escape(label)}</th><td>{cell(value)}</td></tr>'
                   for label, value in fields)
    title = registry.meeting_kinds.get(meeting["kind"], "会議") + " 照会回答書"
    heading = html.escape(title)
    doc = f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{heading}</title>
<style>body{{font-family:sans-serif;margin:1em auto;max-width:54em;padding:0 1em;line-height:1.6}}h1{{font-size:1.35em}}
table{{border-collapse:collapse;width:100%;table-layout:fixed}}th{{width:30%;background:#f3f7f8}}
td,th{{border:1px solid #789;padding:.6em;text-align:left;vertical-align:top;overflow-wrap:anywhere;white-space:pre-wrap}}
.missing{{color:#654400}}tr{{break-inside:avoid}}@media print{{body{{padding:0;margin:0}}}}</style>
</head><body><h1>{heading}</h1><table>{body}</table></body></html>"""
    return {"html": doc, "confirmed": True, "watermark": "", "title": title, "fields": fields}


def issue_answer_document(db, meeting_id, *, actor, expected_version=None, registry=CORE):
    """回答の書類を出し、その出力を記録する。記録が書けないときは書類を返さない。"""
    import homecare_outputs as outputs
    from homecare_store import transaction
    with transaction(db):
        records.require_actor(db, actor)
        meeting = db.execute("SELECT patient_id,version FROM patient_meetings WHERE meeting_id=?",
                             (meeting_id,)).fetchone()
        if meeting is None:
            raise ValueError("not_found")
        records.require_same_version(meeting, expected_version, optional=True)
        rendered = render_answer_html(db, meeting_id, registry=registry)
        outputs.record_output(db, actor, "meeting-answer-document",
                              {"meeting_id": meeting_id, "patient_id": meeting["patient_id"]}, "print", "document", 1)
        audit(db, actor, "meeting.answer_document", meeting_id, None, {"patient_id": meeting["patient_id"]})
    return rendered
