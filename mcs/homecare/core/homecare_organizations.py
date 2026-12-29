"""関係する事業所（医療機関・訪問看護・居宅介護支援など）と担当者の連絡先、患者との関係（#642）。

施設は facilities が正本: 同じ施設を organizations にもう1行作らず、facility_id で結ぶ。
連絡先をファイルとして外へ出す経路は作らない（#724）。電話番号は画面で発信のリンクにする。"""
import time

import homecare_links as links
import homecare_records as records
from homecare_store import Conflict, audit, in_values, transaction
from mcs_util import positive

KINDS = {"medical": "医療機関", "nursing": "訪問看護", "caremanager": "居宅介護支援", "pharmacy": "薬局", "other": "その他"}
RELATIONS = {"physician": "主治医", "nursing": "訪問看護", "caremanager": "ケアマネジャー", "other": "その他"}


def _exists(db, sql, key):
    if db.execute(sql, (key,)).fetchone() is None:
        raise ValueError("not_found")


def _clean_org(values, *, updating=False, unchanged=None):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    unchanged = unchanged or {}
    allowed = ("name", "kana", "kind", "phone", "fax", "address", "note", "active") if updating else (
        "name", "kana", "kind", "phone", "fax", "address", "note", "facility_id")
    bad = records.unknown_fields(values, allowed)
    row = {field: records.text_field(values, bad, field, limit)
           for field, limit in (("name", 100), ("kana", 100), ("phone", 20), ("fax", 20), ("address", 200), ("note", 500))}
    if not row["name"]:
        bad.append("name")
    for field in ("phone", "fax"):
        # 旧版が形式を見ずに保存した番号は、値を変えない更新では拒否しない。新しい値だけ現行形式で検査する。
        if row[field] and row[field] != unchanged.get(field) and not records.reachable_phone(row[field]):
            bad.append(field)
    row["kind"] = values.get("kind")
    if not isinstance(row["kind"], str) or row["kind"] not in KINDS:
        bad.append("kind")
    if updating:
        active = values.get("active", True)
        if type(active) is bool:
            row["active"] = int(active)
        elif active in (0, 1) and type(active) is int:
            row["active"] = active
        else:
            bad.append("active")
    else:
        row["facility_id"] = values.get("facility_id") or None
        if row["facility_id"] is not None and type(row["facility_id"]) is not int:
            bad.append("facility_id")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return row


def _clean_contact(values, *, allowed_fields, unchanged=None):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    unchanged = unchanged or {}
    bad = records.unknown_fields(values, allowed_fields)
    row = {field: records.text_field(values, bad, field, limit)
           for field, limit in (("name", 60), ("role", 60), ("phone", 20), ("hours", 60), ("note", 200))}
    if row["phone"] and row["phone"] != unchanged.get("phone") and not records.reachable_phone(row["phone"]):
        bad.append("phone")
    if not any(row[field] for field in ("name", "role", "phone", "hours")):
        bad.append("name")
    return row, bad


def create_tx(db, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("organization write outside transaction")
    records.require_actor(db, actor)
    row = _clean_org(values)
    if row["facility_id"] is not None:
        _exists(db, "SELECT 1 FROM facilities WHERE facility_id=?", row["facility_id"])
        if db.execute("SELECT 1 FROM organizations WHERE facility_id=?", (row["facility_id"],)).fetchone():
            raise records.InvalidFields(["facility_id"])
    now = time.time()
    cursor = db.execute(
        "INSERT INTO organizations(name,kana,kind,phone,fax,address,note,facility_id,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (row["name"], row["kana"], row["kind"], row["phone"], row["fax"], row["address"], row["note"],
         row["facility_id"], now, now))
    created = {"organization_id": cursor.lastrowid, **row, "active": 1, "version": 1}
    audit(db, actor, "organization.create", cursor.lastrowid, None, created)
    return created


def create(db, values, *, actor):
    with transaction(db):
        return create_tx(db, values, actor=actor)


def update_tx(db, organization_id, values, *, expected_version, actor):
    """Update an organization's directory fields or active state with optimistic locking."""
    if not db.in_transaction:
        raise RuntimeError("organization write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    before_row = db.execute("SELECT * FROM organizations WHERE organization_id=?", (organization_id,)).fetchone()
    if before_row is None:
        raise ValueError("not_found")
    before = dict(before_row)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    current = {field: before[field] for field in ("name", "kana", "kind", "phone", "fax", "address", "note")}
    current["active"] = bool(before["active"])
    row = _clean_org(current | values, updating=True,
                     unchanged={field: current[field] for field in ("phone", "fax")})
    now = time.time()
    cur = db.execute(
        "UPDATE organizations SET name=?,kana=?,kind=?,phone=?,fax=?,address=?,note=?,active=?,"
        "version=version+1,updated_at=? WHERE organization_id=? AND version=?",
        (row["name"], row["kana"], row["kind"], row["phone"], row["fax"], row["address"], row["note"],
         row["active"], now, organization_id, expected_version),
    )
    if cur.rowcount != 1:
        raise Conflict("version_conflict")
    after = dict(db.execute("SELECT * FROM organizations WHERE organization_id=?", (organization_id,)).fetchone())
    audit(db, actor, "organization.update", organization_id, before, after)
    return after


def update(db, organization_id, values, *, expected_version, actor):
    with transaction(db):
        return update_tx(db, organization_id, values, expected_version=expected_version, actor=actor)


def list_all(db, *, include_inactive=False):
    rows = db.execute("SELECT * FROM organizations WHERE active=1 OR ? ORDER BY kana,name", (1 if include_inactive else 0,))
    return [dict(row) for row in rows]


def available_facilities(db):
    """Offer only facility references without a directory entry, without loading contacts or residents."""
    return [dict(row) for row in db.execute(
        "SELECT f.facility_id,f.name FROM facilities f WHERE NOT EXISTS "
        "(SELECT 1 FROM organizations o WHERE o.facility_id=f.facility_id) ORDER BY f.name,f.facility_id")]


def contacts_of(db, organization_id):
    return [dict(row) for row in db.execute(
        "SELECT * FROM organization_contacts WHERE organization_id=? ORDER BY contact_id", (organization_id,))]


def add_contact_tx(db, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("contact write outside transaction")
    records.require_actor(db, actor)
    row, bad = _clean_contact(values, allowed_fields=("organization_id", "name", "role", "phone", "hours", "note"))
    organization_id = values.get("organization_id")
    if not positive(organization_id):
        bad.append("organization_id")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    _exists(db, "SELECT 1 FROM organizations WHERE organization_id=?", organization_id)
    now = time.time()
    cursor = db.execute(
        "INSERT INTO organization_contacts(organization_id,name,role,phone,hours,note,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (organization_id, row["name"], row["role"], row["phone"], row["hours"], row["note"], now, now))
    audit(db, actor, "organization_contact.create", cursor.lastrowid, None, row)
    return {"contact_id": cursor.lastrowid, "organization_id": organization_id, **row, "version": 1}


def update_contact_tx(db, contact_id, values, *, expected_version, actor):
    """Update an organization contact's fields with optimistic locking."""
    if not db.in_transaction:
        raise RuntimeError("contact write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    before_row = db.execute("SELECT * FROM organization_contacts WHERE contact_id=?", (contact_id,)).fetchone()
    if before_row is None:
        raise ValueError("not_found")
    before = dict(before_row)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    current = {field: before[field] for field in ("name", "role", "phone", "hours", "note")}
    row, bad = _clean_contact(current | values, allowed_fields=("name", "role", "phone", "hours", "note"),
                              unchanged={"phone": current["phone"]})
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    now = time.time()
    cur = db.execute(
        "UPDATE organization_contacts SET name=?,role=?,phone=?,hours=?,note=?,version=version+1,updated_at=? "
        "WHERE contact_id=? AND version=?",
        (row["name"], row["role"], row["phone"], row["hours"], row["note"], now, contact_id, expected_version),
    )
    if cur.rowcount != 1:
        raise Conflict("version_conflict")
    after = dict(db.execute("SELECT * FROM organization_contacts WHERE contact_id=?", (contact_id,)).fetchone())
    audit(db, actor, "organization_contact.update", contact_id, before, after)
    return after


def link_tx(db, values, *, actor):
    """Link a patient to an organization with a relation and a period; overlapping same-relation links are refused."""
    if not db.in_transaction:
        raise RuntimeError("link write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = []
    patient_id, organization_id = values.get("patient_id"), values.get("organization_id")
    if not positive(patient_id):
        bad.append("patient_id")
    if not positive(organization_id):
        bad.append("organization_id")
    relation = values.get("relation")
    if relation not in RELATIONS:
        bad.append("relation")
    contact_id = values.get("contact_id") or None
    if contact_id is not None and not positive(contact_id):
        bad.append("contact_id")
    started_on = values.get("started_on")
    if not records.calendar_date(started_on):
        bad.append("started_on")
    ended_on = values.get("ended_on") or None
    if ended_on is not None and (not records.calendar_date(ended_on)
                                 or records.calendar_date(started_on) and ended_on < started_on):
        bad.append("ended_on")
    note = records.text_field(values, bad, "note", 200)
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    _exists(db, "SELECT 1 FROM patients WHERE patient_id=?", patient_id)
    org = db.execute("SELECT active,version FROM organizations WHERE organization_id=?", (organization_id,)).fetchone()
    if org is None:
        raise ValueError("not_found")
    if not org["active"]:
        raise Conflict("organization_inactive")
    # 旧クライアントは版を送らない。版付きの選択では表示した双方を照合する。
    guarded = "organization_version" in values or "contact_version" in values
    if guarded:
        if not positive(values.get("organization_version")):
            raise records.InvalidFields(["organization_version"])
        if org["version"] != values["organization_version"]:
            raise Conflict("version_conflict")
    if contact_id is not None:
        contact = db.execute(
            "SELECT version FROM organization_contacts WHERE contact_id=? AND organization_id=?",
            (contact_id, organization_id)).fetchone()
        if contact is None:
            if guarded:
                raise Conflict("version_conflict")
            raise records.InvalidFields(["contact_id"])
        if guarded:
            if not positive(values.get("contact_version")):
                raise records.InvalidFields(["contact_version"])
            if contact["version"] != values["contact_version"]:
                raise Conflict("version_conflict")
    elif values.get("contact_version") is not None:
        raise records.InvalidFields(["contact_id"])
    if db.execute(
            "SELECT 1 FROM patient_organizations WHERE patient_id=? AND relation=? AND started_on<=? "
            "AND coalesce(ended_on,'9999-12-31')>=?",
            (patient_id, relation, ended_on or "9999-12-31", started_on)).fetchone():
        raise Conflict("overlapping_period")
    now = time.time()
    cursor = db.execute(
        "INSERT INTO patient_organizations(patient_id,organization_id,contact_id,relation,started_on,ended_on,note,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (patient_id, organization_id, contact_id, relation, started_on, ended_on, note, now, now))
    audit(db, actor, "patient_organization.link", cursor.lastrowid, None,
          {"patient_id": patient_id, "organization_id": organization_id, "relation": relation})
    return {"link_id": cursor.lastrowid, "patient_id": patient_id, "organization_id": organization_id,
            "contact_id": contact_id, "relation": relation, "started_on": started_on, "ended_on": ended_on, "version": 1}


def end_link_tx(db, link_id, ended_on, *, expected_version, actor):
    if not db.in_transaction:
        raise RuntimeError("organization link write outside transaction")
    records.require_actor(db, actor)
    row = db.execute("SELECT * FROM patient_organizations WHERE link_id=?", (link_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["version"] != expected_version:
        raise Conflict("version_conflict")
    if row["ended_on"]:
        raise Conflict("already_ended")
    if not records.calendar_date(ended_on) or ended_on < row["started_on"]:
        raise records.InvalidFields(["ended_on"])
    db.execute("UPDATE patient_organizations SET ended_on=?,version=version+1,updated_at=? WHERE link_id=?",
               (ended_on, time.time(), link_id))
    audit(db, actor, "patient_organization.end", link_id, {"ended_on": None}, {"ended_on": ended_on})


def of_patient(db, patient_id):
    """All of one patient's relations, including scheduled starts and ended periods."""
    rows = [dict(row) for row in db.execute(
        "SELECT l.*,o.version AS organization_version,o.name AS organization_name,"
        "o.kind AS organization_kind,o.phone AS organization_phone "
        "FROM patient_organizations l JOIN organizations o USING(organization_id) "
        "WHERE l.patient_id=? ORDER BY l.ended_on IS NOT NULL,l.relation", (patient_id,))]
    contact_ids = sorted({row["contact_id"] for row in rows if row.get("contact_id")})
    contacts = {}
    if contact_ids:
        # The named contacts of every relation in one read.
        marks, args = in_values(contact_ids)
        contacts = {row["contact_id"]: dict(row) for row in db.execute(
            f"SELECT * FROM organization_contacts WHERE contact_id IN ({marks})", args)}
    for row in rows:
        row["relation_label"] = RELATIONS.get(row["relation"], row["relation"])
        if row.get("contact_id"):
            # Each relation gets its own copy, so changing one row's contact never changes another's.
            contact = contacts.get(row["contact_id"])
            row["contact"] = None if contact is None else dict(contact)
    return rows


def patients_of(db, organization_id, *, patients=None):
    """Patients whose relation has no recorded end date, independent of today's date.

    ``patients`` limits the rows to those patients (None includes all, empty none) (#1206)."""
    clause, scope_values = links.patients_clause(patients, "p.patient_id")
    return [dict(row) for row in db.execute(
        "SELECT l.link_id,l.relation,p.patient_id,p.name FROM patient_organizations l JOIN patients p USING(patient_id) "
        "WHERE l.organization_id=? AND l.ended_on IS NULL" + clause + " ORDER BY p.name",
        (organization_id,) + scope_values)]
