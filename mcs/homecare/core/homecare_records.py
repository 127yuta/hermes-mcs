"""Staff and patient register commands with field validation, version checks and an audit trail."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import math
import re
import time
import unicodedata

from patient_name_search import matches_patient, patient_name_key
from homecare_store import Conflict, audit, transaction
from mcs_util import canonical, positive
from site_time import JST

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)
_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])", re.ASCII)
_CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]", re.ASCII)
_WEEKDAYS = re.compile(r"[0-6](,[0-6])*", re.ASCII)
_PHONE = re.compile(r"^[0-9+\-() ]*$")
_POSTAL = re.compile(r"^([0-9]{3}-?[0-9]{4})?$")
# Dashes a Japanese keyboard produces in a number; NFKC alone leaves them as they are.
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u30fc"), "-")
# A birth date before this or after the site's today is a typing mistake, not a patient.
EARLIEST_BIRTH = "1900-01-01"

STAFF_FIELDS = ("name", "kana", "tailscale_login", "admin", "active", "qualifications")
# The legacy keyperson_* columns stay in the table unread; key persons live in patient_keypersons now.
PATIENT_FIELDS = {
    "name": 60, "kana": 60, "birth_date": None, "sex": None, "postal_code": 8, "address": 200, "residence": 100,
    "phone": 20, "preferred_contact": None, "contact_phone": 20, "contact_note": 200, "access_note": 500,
    "caution_note": 500, "status": None, "care_started_on": None, "care_ended_on": None}
CONTACTS = ("patient", "keyperson", "facility", "other")
STATUSES = ("active", "suspended", "ended")
# 性別は男性・女性の2つと、未登録（NULL）。未登録をどちらかに決め込まない。
SEXES = ("male", "female")
SEX_LABELS = {"male": "男性", "female": "女性", None: "未登録"}


def calendar_date(value):
    """True for a ``YYYY-MM-DD`` string naming a real day (so 2026-02-31 is refused, 2028-02-29 kept)."""
    if not isinstance(value, str) or not _DATE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def calendar_month(value):
    """True for a ``YYYY-MM`` string naming a real month."""
    return isinstance(value, str) and bool(_MONTH.fullmatch(value))


def month_bounds(year_month):
    """The first and last ``YYYY-MM-DD`` of a ``YYYY-MM`` month; anything else is a bad request."""
    if not calendar_month(year_month):
        raise ValueError("bad_request")
    first = date.fromisoformat(f"{year_month}-01")
    following = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first.isoformat(), (following - timedelta(days=1)).isoformat()


def week_start(day, first_day=0):
    """The first ``YYYY-MM-DD`` of the week holding ``day`` (a date); ``first_day`` is numbered as ``weekday()``."""
    return date.fromordinal(max(1, day.toordinal() - (day.weekday() - first_day) % 7)).isoformat()


def clock_time(value):
    """True for an ``HH:MM`` wall-clock time from 00:00 to 23:59."""
    return isinstance(value, str) and bool(_CLOCK.fullmatch(value))


def clock_minutes(text):
    """Minutes since midnight for a validated site clock."""
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def visit_ends_after(visit, end):
    """A specified visit must finish by the limit. An unspecified end only warrants a start-time warning."""
    return clock_minutes(visit["start_time"]) + (visit.get("planned_minutes") or 1) > clock_minutes(end)


def half_width_number(value):
    """A phone or postal number typed in full width (０９０ー１２３４, １２３－４５６７) as ASCII.

    Every decimal digit (Unicode Nd, such as ٠٩٠ saved when isdigit() was the check) becomes 0-9, so a number
    stored that way can still be saved again. Anything that is not text is returned unchanged for the caller to refuse."""
    if not isinstance(value, str):
        return value
    text = unicodedata.normalize("NFKC", value).translate(_DASHES)
    return "".join(str(unicodedata.decimal(char)) if not char.isascii() and char.isdecimal() else char for char in text)


def reachable_phone(value):
    """A contact number in the register's format, with at least one digit."""
    return isinstance(value, str) and bool(_PHONE.fullmatch(value)) and any(c.isdigit() for c in value)


def weekday_list(value):
    """True for comma-separated weekday numbers ``0`` (Monday) to ``6``, such as ``"0,2,4"``."""
    return isinstance(value, str) and bool(_WEEKDAYS.fullmatch(value))


class InvalidFields(ValueError):
    """Input the register rejects; ``fields`` names each field to correct."""

    def __init__(self, fields):
        super().__init__("invalid_fields")
        self.fields = sorted(set(fields))


def unknown_fields(values, fields):
    """``["values"]`` when ``values`` has a key outside ``fields``: an unknown key is never echoed back."""
    return ["values"] if any(key not in fields for key in values) else []


def optional_positive_id(values, bad, field):
    """Accept a positive SQLite ID from JSON. Missing, null and empty mean unset."""
    value = values.get(field)
    if value in (None, ""):
        return None
    if not positive(value):
        bad.append(field)
        return None
    return value


def past_date(values, bad, field, today):
    """``values[field]`` as the day of something that has happened: a calendar day no later than ``today``, the
    site's day (Japan time)."""
    value = values.get(field)
    if not calendar_date(value) or value > today:
        bad.append(field)
    return value


def require_reversible(db, table, key, row):
    """An append-only row is reversed once, and a reversal row itself never is. ``table`` and ``key`` are fixed
    literals at the call sites, never request input."""
    if row["reverses"] is not None:
        raise Conflict("not_reversible")
    if db.execute(f"SELECT 1 FROM {table} WHERE reverses=?", (row[key],)).fetchone():
        raise Conflict("already_reversed")


def text_field(values, bad, field, limit, *, required=False):
    """``values[field]`` stripped, or "" with ``field`` added to ``bad`` when it is not text within ``limit``."""
    value = values.get(field, "")
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value.strip()) > limit or required and not value.strip():
        bad.append(field)
        return ""
    return value.strip()


def _clean_staff(values, registry, held):
    """``held`` keeps qualifications of a module that is not enabled right now from being refused."""
    bad = unknown_fields(values, STAFF_FIELDS)
    row = {"name": text_field(values, bad, "name", 60, required=True), "kana": text_field(values, bad, "kana", 60)}
    login = values.get("tailscale_login")
    if login in (None, ""):
        row["tailscale_login"] = None
    elif not isinstance(login, str) or not 3 <= len(login.strip()) <= 254 or " " in login.strip():
        bad.append("tailscale_login")
    else:
        row["tailscale_login"] = login.strip().lower()
    for flag, default in (("admin", False), ("active", True)):
        row[flag] = values.get(flag, default)
        if type(row[flag]) is not bool:
            bad.append(flag)
    codes = values.get("qualifications", [])
    if not isinstance(codes, list) or len(set(map(str, codes))) != len(codes) \
            or any(not isinstance(code, str) or code not in registry.qualifications and code not in held
                   for code in codes):
        bad.append("qualifications")
    if bad:
        raise InvalidFields(bad)
    return {**row, "admin": int(row["admin"]), "active": int(row["active"])}, sorted(codes)


def _clean_patient(values, *, awaiting_phone=False, held_birth=None):
    """``held_birth`` is the stored birth date: kept as it is, it is not checked against today again."""
    bad = unknown_fields(values, PATIENT_FIELDS)
    values = values | {field: half_width_number(values[field])
                       for field in ("phone", "contact_phone", "postal_code") if field in values}
    row = {field: text_field(values, bad, field, limit, required=field == "name")
           for field, limit in PATIENT_FIELDS.items() if limit}
    for field in ("phone", "contact_phone"):
        if not _PHONE.match(row[field]):
            bad.append(field)
    if not _POSTAL.match(row["postal_code"]):
        bad.append("postal_code")
    birth = values.get("birth_date") or None
    if birth is not None and (not calendar_date(birth) or birth != held_birth and not (
            EARLIEST_BIRTH <= birth <= datetime.now(JST).date().isoformat())):
        bad.append("birth_date")
    row["birth_date"] = birth
    # 消すのは空文字と None だけ。ほかの値（偽・0・空の並びなど）は未登録として黙って消さず、断る。
    sex = values.get("sex")
    row["sex"] = None if sex is None or sex == "" else sex
    if row["sex"] is not None and (not isinstance(sex, str) or sex not in SEXES):
        bad.append("sex")
    # 開始日が空の患者は、読む側が初回の実施の訪問日を示す。ここでは決め込まない。
    for field in ("care_started_on", "care_ended_on"):
        row[field] = None if values.get(field) in (None, "") else values[field]
        if row[field] is not None and not calendar_date(row[field]):
            bad.append(field)
    if row["care_started_on"] and row["care_ended_on"] and not {"care_started_on", "care_ended_on"} & set(bad) \
            and row["care_ended_on"] < row["care_started_on"]:
        bad.append("care_ended_on")
    row["preferred_contact"] = values.get("preferred_contact", "patient")
    if row["preferred_contact"] not in CONTACTS:
        bad.append("preferred_contact")
    else:
        # The preferred contact must be reachable by phone. For keyperson this means the first active row of
        # patient_keypersons, which a pure field cleaning cannot see; create_tx/update_tx check it on the ledger.
        required = {"patient": ("phone",), "facility": ("contact_phone",), "other": ("contact_phone",)}
        if not (awaiting_phone and row["preferred_contact"] == "patient" and not row["phone"]):
            bad.extend(field for field in required.get(row["preferred_contact"], ()) if not reachable_phone(row[field]))
    row["status"] = values.get("status", "active")
    if row["status"] not in STATUSES:
        bad.append("status")
    if bad:
        raise InvalidFields(bad)
    return row


def page_offset(params):
    """``params["offset"]`` as a checked number of entries to skip: a non-negative integer or digit string, 0 when
    absent; anything else is a bad request."""
    offset = params.get("offset", 0)
    if isinstance(offset, str) and offset.isdecimal():
        try:
            offset = int(offset)
        except ValueError:
            raise ValueError("bad_request") from None
    if type(offset) is not int or not 0 <= offset <= 10**9:
        raise ValueError("bad_request")
    return offset


def page(fetch, params, *, size):
    """One page of a newest-first history as ``{"items", "more"}``; ``params["offset"]`` skips the entries the
    screen already shows, so every stored entry stays in reach however long the history grows."""
    offset = page_offset(params)
    rows = fetch(size + 1, offset)
    return {"items": rows[:size], "more": len(rows) > size}


def record_id(value):
    """A positive integer id from JSON or a query string; anything else is a bad request."""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            value = int(value)
        except ValueError:
            raise ValueError("bad_request") from None
    if not positive(value) or value > 2**63 - 1:
        raise ValueError("bad_request")
    return value


def parse_page_cursor(value, *, secondary):
    """Return a legacy anchor ID or the two list-specific keys, timestamp and ID of the last row."""
    try:
        if isinstance(value, str) and ":" in value:
            rank, key, stamp, row_id = value.split(":")
            updated_at = float(stamp)
            if not math.isfinite(updated_at):
                raise ValueError
            return int(rank), secondary(key), updated_at, record_id(int(row_id))
        if type(value) is bool:
            raise ValueError
        return record_id(int(value))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("bad_request") from None


def encode_page_cursor(rank, secondary, updated_at, row_id):
    """Preserve the exact timestamp and use the row ID to break ties."""
    return f"{int(rank)}:{secondary}:{float(updated_at)!r}:{int(row_id)}"


def actor_is_admin(db, actor) -> bool:
    """Require an active staff identity and return its current administration right."""
    row = db.execute("SELECT admin FROM staff WHERE staff_id=? AND active=1",
                     (actor,)).fetchone() if positive(actor) else None
    if row is None:
        raise ValueError("actor_required")
    return bool(row["admin"])


def require_actor(db, actor, *, admin=False):
    """The actor must be active staff; ``admin`` also needs the core administration right."""
    is_admin = actor_is_admin(db, actor)
    if admin and not is_admin:
        raise ValueError("admin_required")


def require_write_target(db, actor, kind, target_id) -> bool:
    """Require a transaction, an active actor and a valid target ID. Return the actor's admin right."""
    if not db.in_transaction:
        raise RuntimeError(f"{kind} write outside transaction")
    admin = actor_is_admin(db, actor)
    if not positive(target_id):
        raise InvalidFields([f"{kind}_id"])
    return admin


def require_version(row, version):
    """Check the submitted version after the caller has authorized access to the row."""
    if type(version) is not int:
        raise InvalidFields(["version"])
    if row["version"] != version:
        raise Conflict("version_conflict")


def require_same_version(row, expected, *, optional=False):
    """Compare the version the screen showed. Unlike ``require_version`` a missing or non-integer version is a
    conflict, not a field error; ``optional`` lets callers that showed no version through."""
    if optional and expected is None:
        return
    if type(expected) is not int or row["version"] != expected:
        raise Conflict("version_conflict")


def require_reviewed_staff(db, staff_id, expected_version, *, active=False):
    """Check the person shown for review inside an authorized writer's transaction."""
    if not active and expected_version is None:
        return
    row = db.execute("SELECT version,active FROM staff WHERE staff_id=?", (staff_id,)).fetchone()
    if row is None or active and not row["active"]:
        raise ValueError("not_found")
    require_same_version(row, expected_version, optional=True)


def get(db, kind, record_id):
    table, key = ("staff", "staff_id") if kind == "staff" else ("patients", "patient_id")
    row = db.execute(f"SELECT * FROM {table} WHERE {key}=?", (record_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    row = dict(row)
    if kind == "staff":
        row["qualifications"] = qualifications(db, record_id)
    else:
        strip_legacy_keyperson(row)
        if (row["preferred_contact"] == "patient" and not row["phone"]
                and db.execute("SELECT 1 FROM sqlite_master WHERE name='mcs_patient_channels'").fetchone()
                and db.execute("SELECT 1 FROM mcs_patient_channels WHERE registered_patient_id=?",
                               (record_id,)).fetchone()):
            row["awaiting_phone"] = True
    return row


def strip_legacy_keyperson(row):
    """Drop the legacy keyperson_* columns in place: key persons are read from patient_keypersons only."""
    for field in ("keyperson_name", "keyperson_relation", "keyperson_phone"):
        row.pop(field, None)
    return row


def qualifications(db, staff_id):
    return [row["code"] for row in db.execute(
        "SELECT code FROM staff_qualifications WHERE staff_id=? ORDER BY code", (staff_id,))]


def register_mcs_patient_tx(db, name, *, registry, source):
    """Import a chart name without inventing a contact number, clinician or diagnosis."""
    from homecare_store import system_audit
    if not db.in_transaction:
        raise RuntimeError("record write outside transaction")
    row = _clean_patient({"name": name}, awaiting_phone=True)
    patient_id = _insert(db, "patients", row, time.time())
    system_audit(db, registry, "core.import", "import.mcs_patient.create", patient_id, None,
                 get(db, "patient", patient_id), source=source)
    return patient_id


def create_tx(db, kind, values, *, actor, registry):
    """The checked patient or staff creation inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("record write outside transaction")
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    first = kind == "staff" and db.execute("SELECT 1 FROM staff").fetchone() is None
    if not first:
        # Only the very first staff member is registered without an actor, and becomes the administrator.
        require_actor(db, actor, admin=kind == "staff")
    now = time.time()
    if kind == "staff":
        row, codes = _clean_staff(values | ({"admin": True, "active": True} if first else {}), registry, ())
        _unique_login(db, row, None)
        created_id = _insert(db, "staff", row, now)
        _set_qualifications(db, created_id, codes)
    else:
        values = dict(values)
        keypersons = values.pop("keypersons", None)
        profile = values.pop("profile", {})
        if not isinstance(profile, dict):
            raise InvalidFields(["profile"])
        initial_conditions = values.pop("initial_conditions", [])
        if not isinstance(initial_conditions, list):
            raise InvalidFields(["initial_conditions"])
        if keypersons is not None and not isinstance(keypersons, list):
            raise InvalidFields(["keypersons"])
        row = _clean_patient(values)
        if keypersons is not None and len(keypersons) > 10:
            raise InvalidFields(["keypersons"])
        created_id = _insert(db, "patients", row, now)
        import homecare_keypersons
        if keypersons is not None:
            if any(not isinstance(entry, dict) for entry in keypersons):
                raise InvalidFields(["keypersons"])
            for index, entry in enumerate(keypersons, start=1):
                try:
                    homecare_keypersons.create_tx(db, created_id, entry, actor=actor)
                except InvalidFields as error:
                    error.batch_index = index
                    raise
        if row["preferred_contact"] == "keyperson" \
                and not homecare_keypersons.contact_invariant_holds(homecare_keypersons.active_ordered(db, created_id)):
            raise InvalidFields(["preferred_contact"])
        if initial_conditions:
            import homecare_conditions
            homecare_conditions.register_initial_tx(db, created_id, initial_conditions, actor=actor)
        if profile:
            import homecare_profiles
            homecare_profiles.save_tx(db, created_id, profile, actor=actor)
    created = get(db, kind, created_id)
    audit(db, created_id if first else actor, f"{kind}.create", created_id, None, created)
    return created


def create(db, kind, values, *, actor, registry):
    with transaction(db):
        return create_tx(db, kind, values, actor=actor, registry=registry)


def update_tx(db, kind, record_id, values, *, expected_version, actor, registry):
    """The checked patient or staff update inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("record write outside transaction")
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise InvalidFields(["values"])
    require_actor(db, actor, admin=kind == "staff")
    before = get(db, kind, record_id)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    if kind == "staff":
        values = dict(values)
        # Staff versions do not change when another person assigns a visit or a task.
        if "expected_offboarding" in values:
            expected = values.pop("expected_offboarding")
            if not before["active"] or values.get("active") is not False or not isinstance(expected, dict):
                raise InvalidFields(["expected_offboarding"])
            current_summary = staff_offboarding_summary(db, record_id, registry=registry)
            if canonical(expected) != canonical(current_summary):
                raise Conflict("offboarding_changed")
        end_duties = values.pop("end_duties", False)
        end_identities = values.pop("end_identities", False)
        if type(end_duties) is not bool:
            raise InvalidFields(["end_duties"])
        if type(end_identities) is not bool:
            raise InvalidFields(["end_identities"])
        current = {field: before[field] for field in STAFF_FIELDS} | {
            "admin": bool(before["admin"]), "active": bool(before["active"])}
        row, codes = _clean_staff(current | values, registry, before["qualifications"])
        _unique_login(db, row, record_id)
        if record_id == actor:
            # Nobody locks themselves out of the register, by role or by the login that identifies them.
            locked = [field for field in ("active", "admin") if not row[field]]
            # A first login may be added (that is how an existing administrator prepares for resident mode);
            # one already set is changed by another administrator.
            if before["tailscale_login"] and row["tailscale_login"] != before["tailscale_login"]:
                locked.append("tailscale_login")
            if locked:
                raise InvalidFields(locked)
        _require_assignments_still_valid(db, registry, record_id, row["active"], codes)
        _set_qualifications(db, record_id, codes)
        if not row["active"]:
            now_end = time.time()
            if end_duties:
                duties = db.execute("SELECT * FROM staff_duties WHERE staff_id=? AND ended_at IS NULL",
                                    (record_id,)).fetchall()
                for duty in duties:
                    db.execute("UPDATE staff_duties SET ended_at=?,ended_by=? WHERE duty_id=? AND ended_at IS NULL",
                               (now_end, actor, duty["duty_id"]))
                    audit(db, actor, "duty.end", duty["duty_id"], dict(duty),
                          {**dict(duty), "ended_at": now_end, "ended_by": actor})
            if end_identities:
                identities = db.execute("SELECT * FROM staff_identities WHERE staff_id=? AND ended_at IS NULL",
                                        (record_id,)).fetchall()
                for ident in identities:
                    db.execute("UPDATE staff_identities SET ended_at=?,ended_by=? WHERE identity_id=? AND ended_at IS NULL",
                               (now_end, actor, ident["identity_id"]))
                    audit(db, actor, "identity.end", ident["identity_id"], dict(ident),
                          {**dict(ident), "ended_at": now_end, "ended_by": actor})
        table, key = "staff", "staff_id"
    else:
        values = dict(values)
        changes = values.pop("condition_changes", [])
        profile = values.pop("profile", {})
        expected_contacts = values.pop("expected_contacts", None)
        if not isinstance(changes, list):
            raise InvalidFields(["condition_changes"])
        if not isinstance(profile, dict):
            raise InvalidFields(["profile"])
        # Only an imported patient still awaiting their first contact number may remain without one.
        row = _clean_patient({field: before[field] for field in PATIENT_FIELDS} | values,
                             awaiting_phone=before.get("awaiting_phone") is True, held_birth=before["birth_date"])
        table, key = "patients", "patient_id"
        if row["care_ended_on"] and not row["care_started_on"] and any(
                row[field] != before[field] for field in ("care_started_on", "care_ended_on")):
            import homecare_visits
            first = homecare_visits.first_done_date(db, record_id)
            if first is not None and row["care_ended_on"] < first:
                raise InvalidFields(["care_ended_on"])
        if row["preferred_contact"] == "keyperson":
            import homecare_keypersons
            active = homecare_keypersons.active_ordered(db, record_id)
            homecare_keypersons.check_contacts(db, record_id, active, expected_contacts)
            if not homecare_keypersons.contact_invariant_holds(active):
                raise InvalidFields(["preferred_contact"])
            if before["preferred_contact"] != "keyperson" and expected_contacts is None:
                raise Conflict("version_conflict")
        if changes:
            import homecare_conditions
            homecare_conditions.edit_patient_tx(db, record_id, changes, actor=actor)
        if profile:
            import homecare_profiles
            homecare_profiles.save_tx(db, record_id, profile, actor=actor)
    db.execute(f"UPDATE {table} SET {','.join(f'{field}=?' for field in row)},version=version+1,updated_at=? "
               f"WHERE {key}=? AND version=?", (*row.values(), time.time(), record_id, expected_version))
    if kind == "staff":
        import homecare_sessions
        homecare_sessions.revoke_on_staff_change(
            db, record_id, active=bool(row["active"]),
            login_changed=(before["tailscale_login"] or "") != (row["tailscale_login"] or ""),
            admin_changed=bool(before["admin"]) != bool(row["admin"]), actor=actor)
    after = get(db, kind, record_id)
    audit(db, actor, f"{kind}.update", record_id, before, after)
    return after


def update(db, kind, record_id, values, *, expected_version, actor, registry):
    with transaction(db):
        return update_tx(db, kind, record_id, values, expected_version=expected_version, actor=actor,
                         registry=registry)


def _require_assignments_still_valid(db, registry, staff_id, active, codes):
    """Hand a patient over first: leaving, or losing the qualification a held role needs, is refused."""
    for row in db.execute("SELECT DISTINCT role FROM care_team WHERE staff_id=? AND ended_at IS NULL", (staff_id,)):
        spec = registry.roles.get(row["role"])
        # A disabled module's roles cannot be checked and stay as they are, like its qualifications.
        if spec is not None and not (active and set(spec.requires) & set(codes)):
            raise ValueError("still_assigned")


def _insert(db, table, row, now):
    return db.execute(f"INSERT INTO {table}({','.join(row)},created_at,updated_at) VALUES"
                      f"({','.join('?' * len(row))},?,?)", (*row.values(), now, now)).lastrowid


def _set_qualifications(db, staff_id, codes):
    db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (staff_id,))
    db.executemany("INSERT INTO staff_qualifications(staff_id,code) VALUES(?,?)", [(staff_id, code) for code in codes])


def _unique_login(db, row, record_id):
    if row["tailscale_login"] and db.execute(
            "SELECT 1 FROM staff WHERE tailscale_login=? AND staff_id IS NOT ?",
            (row["tailscale_login"], record_id)).fetchone():
        raise InvalidFields(["tailscale_login"])


def staff_list(db):
    """Read each part of the register once, without multiplying a member's unrelated lists in a join."""
    staff = {row["staff_id"]: {**dict(row), "qualifications": [], "identities": [], "duties": []}
             for row in db.execute("SELECT * FROM staff ORDER BY active DESC, kana, name, staff_id")}
    if not staff:
        return []
    for member, code in db.execute("SELECT staff_id, code FROM staff_qualifications ORDER BY staff_id, code"):
        staff[member]["qualifications"].append(code)
    # The register shows the full identity history, but only the current on-call windows.
    for row in db.execute("SELECT * FROM staff_identities ORDER BY identity_id DESC"):
        staff[row["staff_id"]]["identities"].append(dict(row))
    for row in db.execute("SELECT * FROM staff_duties WHERE ended_at IS NULL ORDER BY duty_id"):
        staff[row["staff_id"]]["duties"].append(dict(row))
    return list(staff.values())


def staff_offboarding_summary(db, staff_id, *, today=None, registry=None):
    """Counts of remaining visits (going along included), open tasks, care-team roles, duties and identities before deactivation."""
    if not db.execute("SELECT 1 FROM staff WHERE staff_id=?", (staff_id,)).fetchone():
        raise ValueError("not_found")
    from homecare_visits import STAFF_VISITS, site_today
    if today is None:
        today = site_today()
    upcoming_visits = db.execute(
        f"SELECT COUNT(*) FROM {STAFF_VISITS} WHERE staff_id=? AND status='planned' AND visit_date>=?",
        (staff_id, today),
    ).fetchone()[0]
    has_tasks = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tenant_tasks'").fetchone()
    open_tasks = db.execute(
        "SELECT COUNT(*) FROM tenant_tasks WHERE assignee_staff_id=? AND status IN ('open','in_progress')",
        (staff_id,),
    ).fetchone()[0] if has_tasks else 0
    active_duties = db.execute(
        "SELECT COUNT(*) FROM staff_duties WHERE staff_id=? AND ended_at IS NULL", (staff_id,),
    ).fetchone()[0]
    active_identities = db.execute(
        "SELECT COUNT(*) FROM staff_identities WHERE staff_id=? AND ended_at IS NULL", (staff_id,),
    ).fetchone()[0]
    active_care_team = db.execute(
        "SELECT COUNT(*) FROM care_team WHERE staff_id=? AND ended_at IS NULL", (staff_id,),
    ).fetchone()[0]
    summary = {
        "staff_id": staff_id,
        "upcoming_visits": upcoming_visits,
        "open_tasks": open_tasks,
        "active_duties": active_duties,
        "active_identities": active_identities,
        "active_care_team": active_care_team,
    }
    for module in registry.modules if registry is not None else ():
        count = getattr(module.api, "offboarding_work_items", None)
        if count:
            counts = count(db, staff_id)
            if counts is not None:
                summary.setdefault("module_work_items", []).append({"label": module.label, **counts})
    return summary


# Who a patient is: all a picker or a patient outside the launch scope ever gets.
IDENTITY_FIELDS = ("patient_id", "name", "kana", "status")
# The directory adds the version a screen compares with the one a visit proposal was made from.
DIRECTORY_FIELDS = (*IDENTITY_FIELDS, "version")


def patient_rows(db, *, query="", fields=None, patient_id=None, partial_id=False):
    """Iterate in directory order, with ``fields`` alone or the full record.

    A picker never needs contact or clinical details."""
    if not isinstance(query, str) or len(query) > 100:
        raise ValueError("bad_query")
    if patient_id is not None and patient_id >= 2**63:
        raise ValueError("bad_request")
    columns = ", ".join(fields) if fields else "*"
    clause = " WHERE patient_id=?" if patient_id is not None else ""
    rows = db.execute(f"SELECT {columns} FROM patients{clause} ORDER BY status='ended', kana, name, patient_id",
                      (patient_id,) if patient_id is not None else ())
    terms = [patient_name_key(term) for term in query.split()]
    for row in rows:
        if matches_patient(row, terms, partial_id=partial_id):
            yield strip_legacy_keyperson(dict(row))


def patient_list(db, *, query=""):
    return list(patient_rows(db, query=query))
