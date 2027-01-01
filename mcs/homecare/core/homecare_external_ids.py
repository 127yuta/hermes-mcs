"""External-system patient numbers: held records, graded candidates, append-only link decisions (#634).

Nothing is ever linked automatically — even a strong match only appears in the candidate list,
and a number whose link was removed never rebinds itself."""
from __future__ import annotations

import time

from patient_name_search import patient_name_key
from homecare_fields import InvalidFields
from homecare_records import get, record_id, require_actor
from homecare_store import Conflict, audit, transaction


def _now():
    return time.time()


def require_fields(values, *names):
    missing = [name for name in names if not str(values.get(name) or "").strip()]
    if missing:
        raise InvalidFields(missing)


def _active_links(db, *, source=None, number=None, patient=None):
    """Latest decision per (source, number); only rows whose newest action is ``link`` count as bound."""
    filters, params = [], []
    if source is not None:
        filters.append("source=?")
        params.append(source)
    if number is not None:
        filters.append("external_number=?")
        params.append(number)
    if patient is not None:
        filters.append("patient_id=?")
        params.append(patient)
    where = "WHERE " + " AND ".join(filters) if filters else ""
    rows = db.execute(f"""SELECT l.row_id,l.patient_id,l.source,l.external_number,l.action,l.at FROM patient_external_ids l
        JOIN (SELECT source,external_number,max(row_id) AS row_id FROM patient_external_ids
              {where} GROUP BY source,external_number) latest USING(row_id)""", params).fetchall()
    return [dict(row) for row in rows if row["action"] == "link"]


def links_of_patient(db, patient_id):
    """The active bindings of one patient; two numbers in one source mean a double registration outside."""
    rows = _active_links(db, patient=patient_id)
    per_source = {}
    for row in rows:
        per_source.setdefault(row["source"], []).append(row["external_number"])
    for row in rows:
        row["duplicate_in_source"] = len(per_source[row["source"]]) > 1
    return rows


def _intake(db, intake_id):
    row = db.execute("SELECT * FROM external_patient_intakes WHERE intake_id=?", (intake_id,)).fetchone()
    if row is None:
        raise Conflict("not_found")
    return dict(row)


def record_intake(db, values, *, actor):
    """Register one held record of an external number. Idempotent on (source, payload_key) when given:
    a re-sent file returns the row it made before. A number with a confirmed active binding resolves to
    the same patient without any new selection; a number once unlinked never does."""
    require_actor(db, actor)
    require_fields(values, "source", "external_number")
    source = str(values["source"]).strip()
    number = str(values["external_number"]).strip()
    payload_key = str(values.get("payload_key") or "")
    now = _now()
    with transaction(db):
        if payload_key:
            prior = db.execute("SELECT * FROM external_patient_intakes WHERE source=? AND payload_key=?",
                               (source, payload_key)).fetchone()
            if prior is not None:
                return dict(prior)
        bound = _active_links(db, source=source, number=number)
        state, resolved = "open", None
        if bound:
            state, resolved = "resolved", bound[0]["patient_id"]
        cur = db.execute("""INSERT INTO external_patient_intakes
            (source,external_number,payload_key,name,kana,birth_date,state,resolved_patient_id,note,
             version,created_by,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?)""",
            (source, number, payload_key, str(values.get("name") or "")[:60], str(values.get("kana") or "")[:60],
             values.get("birth_date") or None, state, resolved, str(values.get("note") or "")[:200],
             actor, now, now))
        row = dict(db.execute("SELECT * FROM external_patient_intakes WHERE intake_id=?", (cur.lastrowid,)).fetchone())
        audit(db, actor, "external-intake.record", row["intake_id"], None, row)
        return row


def candidates(db, intake):
    """Graded matches for one held record. A differing birth date excludes a patient entirely; even a
    strong match is only listed, and the list carries no preselection."""
    key_name = patient_name_key(intake.get("name") or "") or ""
    key_kana = patient_name_key(intake.get("kana") or "") or ""
    birth = intake.get("birth_date") or None
    out = []
    for row in db.execute("SELECT patient_id,name,kana,birth_date,status FROM patients ORDER BY patient_id"):
        patient_birth = row["birth_date"] or None
        if birth and patient_birth and birth != patient_birth:
            continue
        if birth and not patient_birth:
            birth_match = "unknown"
        elif birth and patient_birth:
            birth_match = "exact"
        else:
            birth_match = "none"
        name_key = patient_name_key(row["name"]) or ""
        kana_key = patient_name_key(row["kana"] or "") or ""
        name_hit = bool(key_name) and key_name == name_key
        kana_hit = bool(key_kana) and key_kana in (kana_key, name_key)
        if not (name_hit or kana_hit):
            continue
        strong = name_hit and kana_hit and birth_match == "exact"
        grade = "strong" if strong else ("medium" if (name_hit and birth_match == "exact") or (name_hit and kana_hit) else "weak")
        out.append({"patient_id": row["patient_id"], "name": row["name"], "kana": row["kana"],
                    "birth_date": row["birth_date"], "status": row["status"], "grade": grade,
                    "birth_match": birth_match, "selected": False})
    order = {"strong": 0, "medium": 1, "weak": 2}
    out.sort(key=lambda one: (order[one["grade"]], one["patient_id"]))
    return out


def pending(db, *, include_resolved=False):
    """Open held records with their candidates and any active binding of the same number."""
    if include_resolved:
        rows = db.execute("SELECT * FROM external_patient_intakes ORDER BY intake_id").fetchall()
    else:
        rows = db.execute("SELECT * FROM external_patient_intakes WHERE state='open' ORDER BY intake_id").fetchall()
    out = []
    for row in rows:
        one = dict(row)
        one["candidates"] = candidates(db, one) if one["state"] == "open" else []
        one["bound"] = _active_links(db, source=one["source"], number=one["external_number"])
        one["ambiguous"] = len(one["candidates"]) != 1
        out.append(one)
    return out


def confirm(db, intake_id, patient_id, *, expected_version, actor, reason=""):
    """A staff member binds the held record's number to one patient: append the link decision, resolve the
    hold exactly once. A number bound to another patient is a conflict until that link is removed."""
    require_actor(db, actor)
    patient_id = record_id(patient_id)
    get(db, "patients", patient_id)
    now = _now()
    with transaction(db):
        row = _intake(db, intake_id)
        if row["state"] != "open":
            raise Conflict("version_conflict")
        if row["version"] != record_id(expected_version):
            raise Conflict("version_conflict")
        bound = _active_links(db, source=row["source"], number=row["external_number"])
        if bound and any(one["patient_id"] != patient_id for one in bound):
            raise Conflict("external_number_bound_elsewhere")
        if not bound:
            cur = db.execute("""INSERT INTO patient_external_ids(patient_id,source,external_number,action,reason,actor_staff_id,at)
                VALUES(?,?,?,'link',?,?,?)""", (patient_id, row["source"], row["external_number"],
                                                str(reason or "")[:200], actor, now))
            audit(db, actor, "external-id.link", cur.lastrowid, None,
                  {"patient_id": patient_id, "source": row["source"], "external_number": row["external_number"]})
        before = dict(row)
        db.execute("UPDATE external_patient_intakes SET state='resolved',resolved_patient_id=?,version=version+1,updated_at=? WHERE intake_id=?",
                   (patient_id, now, intake_id))
        after = _intake(db, intake_id)
        audit(db, actor, "external-intake.resolve", intake_id, before, after)
        # Records held for this number become ready exactly here (#632); never automatic before a human bound it.
        import homecare_imports
        homecare_imports.on_link_resolved(db, patient_id, row["source"], row["external_number"], actor=actor)
        return after


def unlink(db, patient_id, source, external_number, *, actor, reason=""):
    """Remove a binding, keeping the whole history. The records reflected under the wrong patient are never
    moved automatically; the caller lists them for a separate human decision."""
    require_actor(db, actor)
    patient_id = record_id(patient_id)
    now = _now()
    with transaction(db):
        bound = [row for row in _active_links(db, source=source, number=external_number) if row["patient_id"] == patient_id]
        if not bound:
            raise Conflict("not_found")
        cur = db.execute("""INSERT INTO patient_external_ids(patient_id,source,external_number,action,reason,actor_staff_id,at)
            VALUES(?,?,?,'unlink',?,?,?)""", (patient_id, source, external_number, str(reason or "")[:200], actor, now))
        audit(db, actor, "external-id.unlink", cur.lastrowid, dict(bound[0]), None)
        affected = [dict(row) for row in db.execute(
            "SELECT intake_id,payload_key,state FROM external_patient_intakes WHERE source=? AND external_number=? AND resolved_patient_id=?",
            (source, external_number, patient_id))]
        return {"affected_intakes": affected}


def dismiss(db, intake_id, *, expected_version, actor, reason=""):
    """Set a held record aside without binding it; it stays readable and never becomes a patient by itself."""
    require_actor(db, actor)
    now = _now()
    with transaction(db):
        row = _intake(db, intake_id)
        if row["state"] != "open" or row["version"] != record_id(expected_version):
            raise Conflict("version_conflict")
        before = dict(row)
        db.execute("UPDATE external_patient_intakes SET state='dismissed',note=?,version=version+1,updated_at=? WHERE intake_id=?",
                   (str(reason or row["note"] or "")[:200], now, intake_id))
        after = _intake(db, intake_id)
        audit(db, actor, "external-intake.dismiss", intake_id, before, after)
        return after


def history(db, *, source=None, number=None, patient=None):
    filters, params = [], []
    if source is not None:
        filters.append("source=?")
        params.append(source)
    if number is not None:
        filters.append("external_number=?")
        params.append(number)
    if patient is not None:
        filters.append("patient_id=?")
        params.append(patient)
    where = "WHERE " + " AND ".join(filters) if filters else ""
    return [dict(row) for row in db.execute(
        f"SELECT * FROM patient_external_ids {where} ORDER BY row_id", params)]
