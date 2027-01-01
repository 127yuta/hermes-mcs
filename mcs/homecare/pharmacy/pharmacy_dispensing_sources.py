"""自局の調剤資料と照合時点の対応。処方・作業を作らず、呼出元の書込取引にだけ参加する。"""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import re
import time

from homecare_auth import require_level
import homecare_links
from homecare_records import InvalidFields, calendar_date, get, require_actor, require_same_version, require_write_target
from homecare_store import Conflict, audit, in_values, read_snapshot
import pharmacy_dispensing as dispensing
import pharmacy_instruction_store as instruction_store
import pharmacy_instructions as instruction_rules
import pharmacy_prescriptions as prescriptions
import pharmacy_read_context as context
import pharmacy_read_draft as drafts
import pharmacy_read_session as session
import pharmacy_read_sources as origins
import pharmacy_staff
import pharmacy_techo as techo

# Adding a member to the short-lived Read or SourceLine must never extend the saved data.
_HEADER = ("dispensed_on", "dispensing_no", "source_position", "source_institution", "source_department",
           "source_institution_code")
_LINE = ("position", "rp_no", "drug_name", "code_type", "drug_code", "generic_name", "strength", "form",
         "amount", "amount_basis", "unit", "potency", "usage", "usage_code_type", "usage_code", "quantity",
         "quantity_unit", "unknown_reasons")
_REASONS = ("drug", "drug_name", "drug_conflict", "drug_candidate", "material", "usage", "form", "quantity",
            "amount", "amount_basis", "comment")
_UNMATCHED = ("unmatched", "ambiguous", "added", "missing", "incomparable", "unlisted", "partial")
_EDGE = {"source_position", "prescription_position", "unmatched_reason"}
_TRANSITIONS = {"pending": ("linked", "voided"), "linked": ("pending", "stale", "voided"),
                "stale": ("linked", "pending", "voided"), "voided": ("pending",)}
VOID_REASONS = ("entry_error", "duplicate", "wrong_patient")
_AUDIT_REASONS = {"pending": ("held", "patient_confirmed", "wrong_link", "voided_in_error"),
                  "linked": ("linked", "relinked"), "stale": ("prescription_changed", "prescription_voided"),
                  "voided": VOID_REASONS}
_HEADERS = """
    SELECT d.*,s.read_source_kind,s.read_source_version FROM pharmacy_dispensing_sources d
    JOIN pharmacy_read_sources s USING(read_source_id,patient_id) WHERE d.patient_id=?"""


def _number(value, limit=2**63 - 1):
    return type(value) is int and 1 <= value <= limit


def _text(value, limit, *, optional=False):
    if value is None:
        return optional
    if not isinstance(value, str) or not value or value.strip() != value or re.search(r"[\x00-\x1f\x7f,]", value):
        return False
    try:
        return len(value.encode("cp932")) <= limit
    except UnicodeEncodeError:
        return False


def line_digest(line):
    """Fingerprint a single original or decoded prescription row, excluding any later state."""
    return hashlib.sha256(json.dumps(line, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _product(row, edition):
    return (_text(row.drug_name, 120) and row.code_type in techo.DRUG_CODE_TYPES.values()
            and (row.drug_code is None or row.code_type != "none" and isinstance(row.drug_code, str)
                 and re.fullmatch(r"[0-9A-Za-z.-]{1,13}", row.drug_code))
            and (row.generic_name is None or edition == "08" and _text(row.generic_name, 120))
            and _text(row.strength, 120, optional=True) and _text(row.unit, 12)
            and isinstance(row.amount, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,5})?", row.amount)
            and (row.potency is None or type(row.potency) is bool))


def _usage(row):
    return (isinstance(row.form, str) and row.form in techo.FORMS
            and _text(row.usage, 100, optional=row.form in ("9", "10"))
            and (row.usage_code_type == "1" and row.usage_code is None or row.usage_code_type == "2"
                 and isinstance(row.usage_code, str) and re.fullmatch(r"[0-9A-Za-z.-]{1,16}", row.usage_code))
            and _number(row.quantity, 999) and _text(row.quantity_unit, 100)
            and row.amount_basis == context._basis({"form": row.form, "quantity": row.quantity, "unit": row.quantity_unit}))


def _line(row, position, edition):
    # A missing optional code, an unknown quantity basis and a malformed required row are distinct.
    if (type(row) is not context.SourceLine or not _number(row.position) or row.position != position
            or not _number(row.rp_no, 999) or not _product(row, edition) or not _usage(row)
            or not isinstance(row.unknown_reasons, tuple) or any(reason not in _REASONS for reason in row.unknown_reasons)
            or len(set(row.unknown_reasons)) != len(row.unknown_reasons)
            or (row.amount_basis == "unknown") != ("amount_basis" in row.unknown_reasons)):
        raise InvalidFields(["source_lines"])
    values = {name: getattr(row, name) for name in _LINE}
    values["line_digest"] = line_digest(values)
    return values


def _section(read, *, patient_confirmed=False):
    code = read.source_institution_code
    identified = (read.patient_match == "match" and patient_confirmed is False
                  or read.patient_match == "unknown" and patient_confirmed is True)
    if (read.source_kind != "techo" or read.own_pharmacy is not True or not drafts.own_code(read.institution_code)
            or not identified or read.source_version not in techo.VERSIONS
            or not calendar_date(read.dispensed_on) or not _number(read.dispensing_no, techo.MAX_LINES)
            or not _number(read.source_position, techo.MAX_LINES) or not _text(read.source_institution, 120)
            or not _text(read.source_department, 80, optional=True)
            or code is not None and (not isinstance(code, str) or code[:2] not in techo.PREFECTURES
                                     or not re.fullmatch(r"[0-9]{2}[13][0-9]{7}", code))
            or not isinstance(read.source_lines, tuple) or not 1 <= len(read.source_lines) <= prescriptions.MAX_LINES):
        raise InvalidFields(["read"])
    rows = []
    for index, row in enumerate(read.source_lines, 1):
        values = _line(row, index, read.source_version)
        if rows and row.rp_no not in (rows[-1]["rp_no"], rows[-1]["rp_no"] + 1):
            raise InvalidFields(["source_lines"])
        rows.append(values)
    return rows


def _origin_tx(db, read, source_id, now):
    fields = origins.source_fields({"source_kind": read.source_kind, "source_version": read.source_version,
                                    "read_key": read.read_key})
    if source_id is None:
        return origins.acquire_tx(db, read.patient_id, fields, now=now)
    # Sharing requires an explicit reference to the very same original prescription, never a key lookup
    # that silently reuses someone else's reservation.
    if not _number(source_id) or not db.execute("""
            SELECT 1 FROM pharmacy_read_sources s JOIN pharmacy_read_prescriptions b USING(read_source_id)
            JOIN pharmacy_prescriptions p ON p.prescription_id=b.prescription_id AND p.patient_id=s.patient_id
            WHERE s.read_source_id=? AND s.patient_id=? AND s.read_key=? AND s.read_source_kind='techo'
              AND s.read_source_version=? AND s.released_at IS NULL AND p.voided_at IS NULL
              AND p.dispensed_on=? AND NOT EXISTS (
                SELECT 1 FROM pharmacy_dispensing_sources d WHERE d.read_source_id=s.read_source_id)""",
            (source_id, read.patient_id, read.read_key, read.source_version, read.dispensed_on)).fetchone():
        raise Conflict("read_registered")
    return source_id


def _seal_tx(db, source_id, patient_id, version, state, actor, now, *, before=None, rx=None, reason=None):
    """A version closes its edges. Audit only the owner and version references, never the read or drug text."""
    target = (rx["prescription_id"], rx["version"], dispensing.content_digest(rx)) if rx else (None, None, None)
    db.execute("""
        INSERT INTO pharmacy_dispensing_source_versions(read_source_id,version,state,prescription_id,
            prescription_version,content_digest,actor_staff_id,created_at) VALUES(?,?,?,?,?,?,?,?)""",
               (source_id, version, state, *target, actor, now))
    result = {"read_source_id": source_id, "patient_id": patient_id, "version": version, "state": state}
    if rx:
        result.update(prescription_id=target[0], prescription_version=target[1])
    audit(db, actor, f"pharmacy.dispensing-source.{state}", source_id, before, {**result, "reason": reason})
    return result


def verified_section(db, registry, patient_id, read_id, *, actor, allowed, expected_patient_version,
                     store=None, start=False, patient_confirmed=False):
    """Check the same server-held section for review and storage. Looking at it need not end the scan."""
    if not _number(patient_id):
        raise InvalidFields(["patient_id"])
    scope = None if allowed is None else frozenset(allowed)
    patient, generation = session.gate(db, registry, actor=actor, patient_id=patient_id, allowed=scope)
    require_same_version(patient, expected_patient_version)
    store = session.STORE if store is None else store
    read = store.read(session.token(read_id), staff_id=actor, patient_id=patient_id, allowed=scope, start=start)
    if (type(read) is not context.Read or read.patient_id != patient_id or read.staff_id != actor
            or read.allowed != scope or read.generation != generation):
        raise Conflict("version_conflict")
    return read, _section(read, patient_confirmed=patient_confirmed)


def _instruction_lines(rows):
    """Map dispensing source lines into the minimal line shape required by pharmacy_instructions.clean."""
    kind_map = {"1": "regular", "2": "prn", "3": "topical", "5": "injection"}
    return [{"rp_no": row["rp_no"],
             "line_kind": kind_map.get(drafts.FORMS.get(row["form"], ""), "other"),
             "one_pack": None, "pack_exclusion": ""}
            for row in rows]


def _clean_instructions(db, patient_id, rows, raw_instructions):
    if raw_instructions is None:
        return None
    return instruction_rules.clean(db, raw_instructions, patient_id, _instruction_lines(rows), [], [])


def create_tx(db, registry, patient_id, read_id, *, actor, allowed, expected_patient_version,
              read_source_id=None, store=None, patient_confirmed=False, instructions=None):
    """Retain one verified section. The caller consumes the read only after the outer transaction commits."""
    require_write_target(db, actor, "patient", patient_id)
    require_level("nonclinical_write")
    read, rows = verified_section(db, registry, patient_id, read_id, actor=actor, allowed=allowed,
                                  expected_patient_version=expected_patient_version, store=store, start=True,
                                  patient_confirmed=patient_confirmed)
    cleaned_instructions = _clean_instructions(db, patient_id, rows, instructions)
    for row in rows:
        row["unknown_reasons"] = json.dumps(row["unknown_reasons"])
    now = time.time()
    source_id = _origin_tx(db, read, read_source_id, now)
    db.execute(f"""
        INSERT INTO pharmacy_dispensing_sources(read_source_id,patient_id,{','.join(_HEADER)},state,version,
            created_by,created_at,updated_by,updated_at) VALUES(?,?,{','.join('?' * len(_HEADER))},'pending',1,?,?,?,?)""",
               (source_id, patient_id, *(getattr(read, key) for key in _HEADER), actor, now, actor, now))
    db.executemany(f"""
        INSERT INTO pharmacy_dispensing_source_lines(read_source_id,{','.join(_LINE)},line_digest)
        VALUES(?,{','.join('?' * len(_LINE))},?)""", [(source_id, *values.values()) for values in rows])
    if cleaned_instructions:
        instruction_store.append_tx(db, "dispensing", source_id, 1, patient_id, actor, cleaned_instructions)
    return _seal_tx(db, source_id, patient_id, 1, "pending", actor, now,
                    reason="patient_confirmed" if patient_confirmed else "held")


def checked_edges(pairs, source_positions, target):
    """Require an explicit edge or an explicit unmatched reason for every row on both sides."""
    if not isinstance(pairs, (list, tuple)) or not 1 <= len(pairs) <= prescriptions.MAX_LINES ** 2:
        raise InvalidFields(["pairs"])
    seen, matched, unmatched = set(), set(), set()
    rows = []
    for pair in pairs:
        if not isinstance(pair, dict) or set(pair) - _EDGE:
            raise InvalidFields(["pairs"])
        left, right, reason = (pair.get(k) for k in ("source_position", "prescription_position", "unmatched_reason"))
        if (left is not None and (not _number(left) or left not in source_positions)
                or right is not None and (not _number(right) or right not in target)
                or left is None and right is None or (left, right) in seen
                or (reason not in _UNMATCHED if left is None or right is None else reason is not None)):
            raise InvalidFields(["pairs"])
        seen.add((left, right))
        group = unmatched if reason is not None else matched
        if left is not None:
            group.add(("source", left))
        if right is not None:
            group.add(("rx", right))
        rows.append((left, right, target.get(right), reason))
    if matched & unmatched or len(matched | unmatched) != len(source_positions) + len(target):
        raise InvalidFields(["pairs"])
    return rows


def comparison_target(db, patient_id, dispensed_on, prescription_id, version):
    """Read the reviewed patient's effective prescription and its actual positions in the same snapshot."""
    if not _number(prescription_id):
        raise InvalidFields(["prescription_id"])
    current = db.execute("""SELECT version FROM pharmacy_prescriptions
        WHERE prescription_id=? AND patient_id=? AND voided_at IS NULL AND issued_on<=?""",
                         (prescription_id, patient_id, dispensed_on)).fetchone()
    if current is None:
        raise Conflict("version_conflict")
    require_same_version(current, version)
    rx = prescriptions.for_ids(db, [prescription_id])[prescription_id]
    return rx, prescription_lines(db, rx)


def prescription_lines(db, rx):
    """Bind an unmodified decoded line to its stored position, also when rechecking an existing link."""
    key = rx["prescription_id"]
    return _line_targets(db, {key: rx})[key]


def _line_targets(db, records):
    positions = {key: [] for key in records}
    marks, args = in_values(tuple(records))
    for key, position in db.execute(f"""SELECT prescription_id,position FROM pharmacy_prescription_lines
            WHERE prescription_id IN ({marks}) ORDER BY prescription_id,position""", args):
        positions[key].append(position)
    return {key: {pos: line_digest(line) for pos, line in zip(positions[key], rx["lines"], strict=True)}
            for key, rx in records.items()}


def linked_editions(db, patient_id, *, source_ids=None, prescription_ids=None):
    """Read the sealed references for one patient's documents or prescriptions, without changing history."""
    if (source_ids is None) == (prescription_ids is None):
        raise ValueError("linked_editions requires one selection")
    field, ids = (("d.read_source_id", source_ids) if source_ids is not None
                  else ("v.prescription_id", prescription_ids))
    if not ids:
        return {}
    marks, args = in_values(ids)
    rows = db.execute(f"""
        SELECT DISTINCT d.patient_id,d.read_source_id,d.state,d.version,v.prescription_id,v.prescription_version,
               v.content_digest,p.version AS current_version,
               p.voided_at IS NULL AND p.issued_on<=d.dispensed_on AND v.prescription_version<=p.version AS eligible,
               e.prescription_position,e.prescription_line_digest
        FROM pharmacy_dispensing_sources d
        JOIN pharmacy_read_sources r USING(read_source_id,patient_id)
        JOIN pharmacy_dispensing_source_versions v USING(read_source_id,version,state)
        JOIN pharmacy_prescriptions p ON p.prescription_id=v.prescription_id AND p.patient_id=d.patient_id
        JOIN pharmacy_dispensing_source_pairs e ON e.read_source_id=d.read_source_id AND e.version=d.version
        WHERE d.patient_id=? AND d.state='linked' AND r.released_at IS NULL AND r.read_source_kind='techo'
          AND {field} IN ({marks}) ORDER BY d.read_source_id""", (patient_id, *args))
    links = {}
    for row in rows:
        key = row["read_source_id"]
        if key not in links:
            links[key] = {name: row[name] for name in row.keys() if name not in
                          ("prescription_position", "prescription_line_digest")}
            links[key]["pairs"] = []
        links[key]["pairs"].append(row)
    return links


def work_reference(link):
    return link["prescription_id"], link["prescription_version"], link["content_digest"]


def matches_link(link, changed, target):
    """A matching work edition still needs the exact rows at the reviewed positions."""
    return (link["content_digest"] and work_reference(link) not in changed
            and all(edge["prescription_line_digest"] == target.get(edge["prescription_position"])
                    for edge in link["pairs"]))


def stale_links(db, links, records, *, editing=False):
    """Use each link's own paper edition. A correction will rewrite positions starting at one."""
    if not links:
        return set()
    records = {link["prescription_id"]: records[link["prescription_id"]] for link in links.values()}
    _, changed = dispensing.compare_work(db, records, map(work_reference, links.values()))
    if editing:
        targets = {key: {pos: line_digest(line) for pos, line in enumerate(rx["lines"], 1)}
                   for key, rx in records.items()}
    else:
        targets = _line_targets(db, records)
    return {key for key, link in links.items()
            if not link["eligible"]
            or not matches_link(link, changed, targets[link["prescription_id"]])}


def outdated_sources(db, patient_id, headers):
    """Project a stale link left by an older writer. Neither the stored header nor its seals are rewritten."""
    ids = [row["read_source_id"] for row in headers if row["state"] == "linked"]
    if not ids:
        return set()
    links = linked_editions(db, patient_id, source_ids=ids)
    if len(links) != len(ids):
        raise Conflict("version_conflict")
    records = prescriptions.for_ids(db, list({link["prescription_id"] for link in links.values()}))
    return stale_links(db, links, records)


def _reviewed_for_prescription(db, patient_id, prescription_id):
    """Read explicit pairs in the caller's scoped snapshot, including the seal just before a forced recheck."""
    rows = db.execute("""
        SELECT d.patient_id,d.read_source_id,d.dispensed_on,d.state,d.version,v.version AS linked_version,
               r.created_at AS read_at,
               v.prescription_version,e.prescription_position,e.prescription_line_digest,e.source_position,
               e.unmatched_reason
        FROM pharmacy_dispensing_sources d
        JOIN pharmacy_read_sources r USING(read_source_id,patient_id)
        JOIN pharmacy_dispensing_source_versions seal USING(read_source_id,version,state)
        JOIN pharmacy_dispensing_source_versions v ON v.read_source_id=d.read_source_id AND v.state='linked'
            AND v.version=CASE WHEN d.state='stale' THEN d.version-1 ELSE d.version END
        JOIN pharmacy_dispensing_source_pairs e ON e.read_source_id=v.read_source_id AND e.version=v.version
        JOIN pharmacy_prescriptions p ON p.prescription_id=v.prescription_id AND p.patient_id=d.patient_id
        WHERE d.patient_id=? AND v.prescription_id=? AND p.voided_at IS NULL AND d.state IN ('linked','stale')
            AND r.released_at IS NULL AND r.read_source_kind='techo'
        ORDER BY d.dispensed_on,d.read_source_id,e.prescription_position,e.source_position""",
        (patient_id, prescription_id))
    documents = {}
    for row in rows:
        key = row["read_source_id"]
        if key not in documents:
            documents[key] = {name: row[name] for name in (
                "patient_id", "read_source_id", "read_at", "dispensed_on", "state", "version", "linked_version", "prescription_version")}
            documents[key]["pairs"] = []
        documents[key]["pairs"].append({name: row[name] for name in (
            "prescription_position", "prescription_line_digest", "source_position", "unmatched_reason")})
    outdated = outdated_sources(db, patient_id, documents.values())
    for key in outdated:
        documents[key]["state"] = "stale"
    return _with_lines(db, documents.values())


def _link(db, header, prescription_id, version, pairs):
    rx, target = comparison_target(db, header["patient_id"], header["dispensed_on"], prescription_id, version)
    source = {row[0] for row in db.execute("SELECT position FROM pharmacy_dispensing_source_lines WHERE read_source_id=?",
                                           (header["read_source_id"],))}
    return rx, checked_edges(pairs, source, target)


def review_version(db, registry, patient_id, read_source_id, *, actor, allowed, expected_patient_version,
                   expected_version, state, prescription_id=None, prescription_version=None, pairs=()):
    """The same checks before review and under the writer's lock."""
    pharmacy_staff.require_pharmacist(db, actor, registry)
    if not _number(patient_id):
        raise InvalidFields(["patient_id"])
    if state == "linked":
        patient, _ = session.gate(db, registry, actor=actor, patient_id=patient_id, allowed=allowed)
    else:
        homecare_links.require_patient_scope(db, patient_id, allowed)
        patient = get(db, "patient", patient_id)
    require_same_version(patient, expected_patient_version)
    header = _header(db, patient_id, read_source_id)
    require_same_version(header, expected_version)
    header["effective_state"] = "stale" if outdated_sources(db, patient_id, [header]) else header["state"]
    if state not in _TRANSITIONS[header["effective_state"]]:
        raise Conflict("version_conflict")
    rx, edges = None, ()
    if state == "linked":
        rx, edges = _link(db, header, prescription_id, prescription_version, pairs)
    elif prescription_id is not None or prescription_version is not None or pairs not in ((), []):
        raise InvalidFields(["pairs"])
    return header, rx, edges


def append_version_tx(db, registry, patient_id, read_source_id, *, actor, allowed, expected_patient_version,
                      expected_version, state, prescription_id=None, prescription_version=None, pairs=(),
                      instructions=None):
    """Store a reviewed edition. The lifecycle caller owns the reason, key release/reclaim and retry policy."""
    require_write_target(db, actor, "patient", patient_id)
    header, rx, edges = review_version(db, registry, patient_id, read_source_id, actor=actor, allowed=allowed,
                                       expected_patient_version=expected_patient_version, expected_version=expected_version,
                                       state=state, prescription_id=prescription_id,
                                       prescription_version=prescription_version, pairs=pairs)
    cleaned_instructions = None
    if instructions is not None:
        # Notebook edits have no minute-capable writer. Linking without replacing the edition stays possible.
        instruction_store.attach(db, "dispensing", [header])
        if instruction_rules.has_prn_interval_minutes(header.get("instructions")):
            raise ValueError("stale_client")
        source_rows = [dict(row) for row in db.execute(
            "SELECT rp_no,form FROM pharmacy_dispensing_source_lines WHERE read_source_id=? ORDER BY position",
            (read_source_id,))]
        cleaned_instructions = _clean_instructions(db, patient_id, source_rows, instructions)
    return _append_tx(db, header, state, actor, rx=rx, edges=edges, instructions=cleaned_instructions)


def _append_tx(db, header, state, actor, *, rx=None, edges=(), reason=None, instructions=None):
    """Seal one validated transition, including a forced recheck after a prescription correction."""
    patient_id, read_source_id = header["patient_id"], header["read_source_id"]
    now, version = time.time(), header["version"] + 1
    changed = db.execute("""UPDATE pharmacy_dispensing_sources SET version=?,state=?,updated_by=?,updated_at=?
        WHERE read_source_id=? AND patient_id=? AND version=? AND state=?""",
                         (version, state, actor, now, read_source_id, patient_id, header["version"], header["state"]))
    if changed.rowcount != 1:
        raise Conflict("version_conflict")
    db.executemany("""INSERT INTO pharmacy_dispensing_source_pairs(read_source_id,version,source_position,
        prescription_position,prescription_line_digest,unmatched_reason) VALUES(?,?,?,?,?,?)""",
                   [(read_source_id, version, *row) for row in edges])
    if instructions is not None:
        has_prior = db.execute(
            "SELECT 1 FROM pharmacy_instruction_versions WHERE owner_kind='dispensing' AND owner_id=? LIMIT 1",
            (read_source_id,)).fetchone() is not None
        if instructions or has_prior:
            instruction_store.append_tx(db, "dispensing", read_source_id, version, patient_id, actor, instructions)
    before = {k: header[k] for k in ("read_source_id", "patient_id", "version", "state")}
    return _seal_tx(db, read_source_id, patient_id, version, state, actor, now, before=before, rx=rx, reason=reason)


def _header(db, patient_id, source_id):
    if not _number(source_id):
        raise InvalidFields(["read_source_id"])
    row = db.execute(_HEADERS + " AND d.read_source_id=?", (patient_id, source_id)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _with_lines(db, headers):
    by_id = {row["read_source_id"]: {**row, "lines": []} for row in headers}
    if by_id:
        for row in db.execute("""
                SELECT * FROM pharmacy_dispensing_source_lines WHERE read_source_id IN (SELECT value FROM json_each(?))
                ORDER BY read_source_id,position""", (json.dumps(list(by_id)),)):
            line = dict(row)
            line["unknown_reasons"] = tuple(json.loads(line["unknown_reasons"]))
            if line["potency"] is not None:
                line["potency"] = bool(line["potency"])
            by_id[line.pop("read_source_id")]["lines"].append(line)
    records = list(by_id.values())
    if records:
        instruction_store.attach(db, "dispensing", records)
    return records


def _access(db, patient_id, actor, allowed):
    require_actor(db, actor)
    if not _number(patient_id):
        raise InvalidFields(["patient_id"])
    homecare_links.require_patient_scope(db, patient_id, allowed)


def active_for_patient(db, patient_id, *, actor, allowed, dispensed_on=None):
    """Read all active candidates and lines for one scoped patient in two queries, with no display cap."""
    days = None if dispensed_on is None else (dispensed_on,)
    return active_for_days(db, patient_id, days, actor=actor, allowed=allowed)


def active_for_days(db, patient_id, days, *, actor, allowed):
    """Restrict a batch of readings to their dispensing dates. No records are needed for paper-only scans."""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        _access(db, patient_id, actor, allowed)
        query = _HEADERS + " AND d.state!='voided' AND s.released_at IS NULL"
        args = [patient_id]
        if days is not None:
            if not days:
                return []
            if not all(calendar_date(day) for day in days):
                raise InvalidFields(["dispensed_on"])
            marks, params = in_values(days)
            query += f" AND d.dispensed_on IN ({marks})"
            args.extend(params)
        return _with_lines(db, db.execute(query + " ORDER BY d.dispensed_on DESC,d.read_source_id DESC", args))


def history(db, patient_id, read_source_id, *, actor, allowed):
    """The original lines and explicit correspondences, independent of the current prescription and scan setting."""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        _access(db, patient_id, actor, allowed)
        header, = _with_lines(db, [_header(db, patient_id, read_source_id)])
        versions = {row["version"]: {**row, "pairs": [], "reason": None} for row in db.execute(
            "SELECT * FROM pharmacy_dispensing_source_versions WHERE read_source_id=? ORDER BY version", (read_source_id,))}
        # Earlier editions have no reason. The append-only audit identifies each edition by owner and version.
        for event in db.execute("""SELECT kind,actor_staff_id,json_extract(after_json,'$.patient_id') AS patient,
                json_extract(after_json,'$.version') AS edition,json_extract(after_json,'$.reason') AS reason
                FROM audit_events WHERE entity_id=? AND json_valid(after_json) AND kind IN
                ('pharmacy.dispensing-source.pending','pharmacy.dispensing-source.linked',
                 'pharmacy.dispensing-source.stale','pharmacy.dispensing-source.voided')""", (read_source_id,)):
            entry = versions.get(event["edition"])
            if (entry and event["patient"] == patient_id and event["actor_staff_id"] == entry["actor_staff_id"]
                    and event["kind"] == "pharmacy.dispensing-source." + entry["state"]
                    and event["reason"] in _AUDIT_REASONS[entry["state"]]):
                entry["reason"] = event["reason"]
        for row in db.execute("""SELECT version,source_position,prescription_position,prescription_line_digest,unmatched_reason
                FROM pharmacy_dispensing_source_pairs WHERE read_source_id=?
                ORDER BY version,source_position,prescription_position""", (read_source_id,)):
            pair = dict(row)
            versions[pair.pop("version")]["pairs"].append(pair)
        return {**header, "versions": list(versions.values())}
