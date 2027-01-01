"""Visits to a patient: planned, done or cancelled, with a module-declared kind, a version check and an audit trail."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from homecare_modules import VISIT_CAUSES
from datetime import date, datetime, timedelta

import homecare_links
from homecare_records import (InvalidFields, calendar_date, clock_minutes, clock_time, get, qualifications, require_actor,
                              require_write_target, text_field, unknown_fields)
from site_time import JST
from homecare_auth import require_level
import homecare_states
from homecare_store import Conflict, audit, in_values, transaction
from mcs_util import positive

# When a done visit actually started and ended, beside the planned start_time; NULL is "not recorded".
ACTUAL_FIELDS = ("actual_start_time", "actual_end_time", "actual_end_next_day")
FIELDS = ("patient_id", "staff_id", "kind", "visit_date", "start_time", "status", "note", "round_id", "series_id",
          "planned_minutes", "time_confirmed", *ACTUAL_FIELDS, "purposes", "purpose_note", "cause", "cause_ref",
          "request_on", "request_note", "outcome")
STATUSES = tuple(homecare_states.VISIT)
# A <module>.task.* appointment uses the same scheduling, scope, history and undo as a visit.
# Keep these errands out of care follow-up and clinical counts, including when a module is disabled.
CARE_KIND = "kind NOT GLOB '*.task.*'"
CARE_VISITS = f"(SELECT * FROM visits WHERE {CARE_KIND})"
# Who is taken up by a visit: a row for its own staff member (NULL while unassigned), and one with ``companion`` set
# for each who goes along. Read a person's time and load from here, and the number of visits from ``visits`` alone.
_ATTENDED = ("visit_id", "patient_id", "kind", "visit_date", "start_time", "status", "version", "created_at",
             "updated_at", "round_id", "planned_minutes", *ACTUAL_FIELDS)
STAFF_VISITS = (f"(SELECT {','.join(_ATTENDED)},staff_id,0 AS companion FROM visits UNION ALL "
                f"SELECT {','.join('own.' + column for column in _ATTENDED)},c.staff_id,1 "
                "FROM visit_staff c JOIN visits own USING(visit_id))")
COMPANION_FIELDS = ("staff_id", "role")
_RECORD_CAUSE_REF = re.compile(
    r"record:([a-z][a-z0-9]{1,30})/([a-z][a-z0-9_]{0,31})/([1-9][0-9]{0,18})/([1-9][0-9]{0,18})")


def cause_target_reference(owner, kind, target_id, version):
    """The unambiguous reference a visit stores for a ledger record of one occupation and kind."""
    return f"record:{owner}/{kind}/{target_id}/{version}"


def parse_cause_target_reference(ref):
    """The owner, kind, ID and version of a new-form cause reference, or None for every legacy or malformed value."""
    match = isinstance(ref, str) and _RECORD_CAUSE_REF.fullmatch(ref)
    if not match:
        return None
    owner, kind, target_id, version = match.groups()
    return {"owner": owner, "kind": kind, "id": int(target_id), "version": int(version)}


def is_errand(kind):
    """Whether a kind is an errand: the rule ``CARE_VISITS`` applies in SQL, for rows already read."""
    return ".task." in kind


# Visit dates and times are wall-clock times at the site, which is in Japan.
SITE_TIME = JST
# Soonest first within a day: timed visits in time order, then untimed ones.
_IN_DAY = "v.start_time IS NULL, v.start_time, v.visit_id"


def kind_allowed(registry, kind, held_kind):
    """An existing visit may retain a kind that is no longer enabled."""
    return isinstance(kind, str) and (kind == held_kind or kind in registry.visit_kinds)


def task_kinds(module):
    """A task provider owns its own visits. Only one provider may also serve the shared catch-all."""
    kinds = set(module.visit_kinds)
    if getattr(module.api.visit_tasks, "INCLUDE_CORE_OTHER", False):
        kinds.add("core.other")
    return kinds


def staff_allowed(db, staff_id, held_staff):
    """An existing visit may retain its assignee after they have left."""
    return staff_id is None or db.execute(
        "SELECT 1 FROM staff WHERE staff_id=? AND (active=1 OR staff_id=?)",
        (staff_id, held_staff)).fetchone() is not None


def _given(requested, field):
    """Whether the caller itself sent a value for ``field``; null and empty are no value, and so is an unset mark.

    Only the next-day mark treats ``False`` and ``0`` as unset: for a time they are a value, refused unless done."""
    empty = (None, "", False, 0) if field == "actual_end_next_day" else (None, "")
    return requested.get(field) not in empty


def _actual_times(values, status, bad, requested):
    """The actual start, end and next-day mark a visit stores, all ``None`` unless it is done.

    The times are the site's wall clock on ``visit_date``. An end needs its start; it is after the start on the
    same day, or before it when the mark says the visit ended on the next day, so a visit lasts under 24 hours.
    A visit that is not done carries no actual times: values kept from when it was done are cleared, while
    times the caller sends for it are refused."""
    if status != "done":
        bad.extend(field for field in ACTUAL_FIELDS if _given(requested, field))
        return None, None, None
    start, end, next_day = (values.get(field) for field in ACTUAL_FIELDS)
    start, end = (None if value == "" else value for value in (start, end))
    for field, value in (("actual_start_time", start), ("actual_end_time", end)):
        if value is not None and not clock_time(value):
            bad.append(field)
    if next_day in (None, ""):
        next_day = None
    elif type(next_day) is bool or type(next_day) is int and next_day in (0, 1):
        next_day = int(next_day)
    else:
        bad.append("actual_end_next_day")
    if end is None:
        # Clearing the end clears its stored mark; a next-day mark sent without an end is refused.
        if _given(requested, "actual_end_next_day"):
            bad.append("actual_end_next_day")
        return start, None, None
    next_day = next_day or 0
    if start is None:
        bad.append("actual_end_time")
    elif clock_time(start) and clock_time(end) and (end >= start if next_day else end <= start):
        bad.append("actual_end_time")
    return start, end, next_day


def visit_row(row):
    """Decode a complete visit row at the storage boundary."""
    return {**row, "purposes": json.loads(row["purposes"]) if "purposes" in row.keys() else []}


def companions_of(db, visit_ids):
    """The staff who go along on these visits, in the order they were entered. A visit without any has no key."""
    marks, args = in_values(visit_ids)
    found = {}
    try:
        rows = db.execute("SELECT c.visit_id,c.staff_id,c.role,s.name FROM visit_staff c JOIN staff s USING(staff_id) "
                          f"WHERE c.visit_id IN ({marks}) ORDER BY c.rowid", args).fetchall()
    except sqlite3.OperationalError as error:
        if "no such table: visit_staff" not in str(error):
            raise
        return found  # a read-only ledger from before the table, like one without purposes
    for row in rows:
        entry = dict(row)
        found.setdefault(entry.pop("visit_id"), []).append(entry)
    return found


def _with_companions(db, rows):
    """Decoded visits, with ``companions`` only on those that have some."""
    out = [visit_row(row) for row in rows]
    if out:
        found = companions_of(db, [row["visit_id"] for row in out])
        for row in out:
            if row["visit_id"] in found:
                row["companions"] = found[row["visit_id"]]
    return out


def companion_values(visit):
    """A visit's companions in the shape a write takes; none for a visit without them or saved before they existed."""
    return [{field: entry[field] for field in COMPANION_FIELDS} for entry in visit.get("companions", ())]


def _companions(db, given, main, held, bad):
    """The checked companions: active staff, or members already on the visit, each once and never its own staff member."""
    given = [] if given is None else given
    if not isinstance(given, list) or any(
            not isinstance(item, dict) or unknown_fields(item, COMPANION_FIELDS) for item in given):
        bad.append("companions")
        return []
    wrong = []
    chosen = [{"staff_id": item.get("staff_id"), "role": text_field(item, wrong, "role", 50)} for item in given]
    ids = [item["staff_id"] for item in chosen]
    if (wrong or not all(positive(member) for member in ids) or len({main, *ids}) != len(ids) + 1
            or not all(staff_allowed(db, member, member if member in held else None) for member in ids)):
        bad.append("companions")
    return chosen


def going_along(db, visit, main, members=None):
    """Who would go along if ``main`` made this visit: those already on it, or ``members`` in their place.
    Refused like the write it previews, and in the order the write would keep."""
    held = companion_values(visit)
    bad = []
    chosen = _companions(db, held if members is None else [{"staff_id": member} for member in members], main,
                         {entry["staff_id"] for entry in held}, bad)
    if bad:
        raise InvalidFields(bad)
    marks, args = in_values([entry["staff_id"] for entry in chosen])
    names = dict(db.execute(f"SELECT staff_id,name FROM staff WHERE staff_id IN ({marks})", args).fetchall())
    return [{**entry, "name": names[entry["staff_id"]]} for entry in chosen]


def _save_companions(db, visit_id, chosen):
    db.execute("DELETE FROM visit_staff WHERE visit_id=?", (visit_id,))
    db.executemany("INSERT INTO visit_staff(visit_id,staff_id,role) VALUES(?,?,?)",
                   [(visit_id, item["staff_id"], item["role"]) for item in chosen])


def progress(db, registry, visit_ids, *, schedule_items=None, schedule_context=None):
    """What the enabled modules recorded about visits under way. No key: the visit's module records none."""
    ids, found = [key for key in visit_ids if key > 0], {}  # a route draft numbers its unsaved visits below zero
    for module in registry.modules:
        # On the day board a module can enrich the scoped rows from the same progress read.
        if schedule_items is not None and ids and (day := getattr(module.api, "schedule_progress", None)):
            found.update(day(db, schedule_items, ctx=schedule_context))
            continue
        read = getattr(module.api, "visit_progress", None)
        if read is not None and ids:
            found.update(read(db, ids))
    return found


def under_way(record):
    """Whether a planned visit's progress forbids moving it automatically. Only no record or "planned" allows it."""
    return record is not None and record["phase"] != "planned"


def under_way_ids(db, registry, visit_ids):
    """Resolve progress once for the visits affected by a scheduling change."""
    return {vid for vid, record in progress(db, registry, visit_ids).items() if under_way(record)}


def purpose_labels(registry, purposes):
    """Ordered report labels from either a stored JSON array or a decoded visit."""
    codes = json.loads(purposes) if isinstance(purposes, str) else purposes
    return [registry.purpose_labels.get(code, code) for code in codes]


def _validated_cause_target(target, db, patient_id, target_id, version, self_id):
    """One module's answer, fail-closed: a defect in that module never makes another module's record acceptable."""
    try:
        return bool(target.validate(db, patient_id, target_id, version, self_id=self_id))
    except Exception:  # the validation belongs to the module; no exception list covers its future code
        return False


def _cause_target(db, registry, ref, row, before, check_post):
    if isinstance(ref, str) and ref.startswith("mcs:"):
        post = re.fullmatch(r"mcs:([1-9][0-9]{0,18}):([1-9][0-9]{0,18})", ref)
        return bool(post and row["cause"] == "core.cause.mcs_post" and positive(row["patient_id"])
                    and max(int(post[1]), int(post[2])) <= 2**63 - 1 and check_post
                    and check_post(row["patient_id"], int(post[1]), int(post[2])))
    if not positive(row["patient_id"]):
        return False
    parsed = parse_cause_target_reference(ref)
    if parsed is not None:
        if max(parsed["id"], parsed["version"]) > 2**63 - 1:
            return False
        target = registry.visit_cause_targets.get(f"{parsed['owner']}/{parsed['kind']}")
        return (target is not None and row["cause"] in target.causes
                and _validated_cause_target(target, db, row["patient_id"], parsed["id"], parsed["version"],
                                            before.get("visit_id")))
    match = isinstance(ref, str) and re.fullmatch(r"(visit|prescription):([1-9][0-9]{0,18})", ref)
    if not match or int(match[2]) > 2**63 - 1:
        return False
    target_id = int(match[2])
    if match[1] == "visit":
        # The legacy form had no version. Keep accepting it exactly as older clients wrote it.
        return target_id != before.get("visit_id") and db.execute(
            "SELECT 1 FROM visits WHERE visit_id=? AND patient_id=?", (target_id, row["patient_id"])).fetchone() is not None
    if row["cause"] != "core.cause.rx_change":
        return False
    # The legacy form names a kind but no owner. Every enabled owner of that kind answers for its own ledger.
    return any(_validated_cause_target(target, db, row["patient_id"], target_id, None, before.get("visit_id"))
               for target in registry.visit_cause_targets.values() if target.kind == "prescription")


def _details(db, registry, row, values, requested, before, bad, check_post):
    codes = values.get("purposes", [])
    if (not isinstance(codes, list) or len(codes) > 3 or
            any(not isinstance(code, str) or code not in registry.visit_purposes and
                code not in before.get("purposes", []) for code in codes) or len(set(codes)) != len(codes)):
        bad.append("purposes")
    else:
        row["purposes"] = json.dumps(codes)
    row["purpose_note"] = text_field(values, bad, "purpose_note", 100)
    cause = values.get("cause")
    row["cause"] = None if cause == "" else cause
    if row["cause"] is not None and (not isinstance(cause, str) or cause not in VISIT_CAUSES):
        bad.append("cause")
    ref = values.get("cause_ref")
    row["cause_ref"] = None if ref == "" else ref
    if row["cause_ref"] is not None and (not cause or (
            (ref, cause) != (before.get("cause_ref"), before.get("cause")) and
            not _cause_target(db, registry, ref, row, before, check_post))):
        bad.append("cause_ref")
    urgent = isinstance(row["kind"], str) and row["kind"] in registry.urgent_kinds
    for field, allowed, limit in (("request_note", urgent, 200), ("outcome", row["status"] == "done", 100)):
        row[field] = text_field(values, bad, field, limit) if allowed else ""
        if not allowed and _given(requested, field):
            bad.append(field)
    for field in ("purpose_note", "outcome"):
        if len(row[field].splitlines()) > 1:
            bad.append(field)
    day = values.get("request_on")
    row["request_on"] = day if urgent and day != "" else None
    if not urgent and _given(requested, "request_on") or row["request_on"] is not None and (
            not calendar_date(day) or "visit_date" not in bad and day > row["visit_date"]):
        bad.append("request_on")


def _clean(db, registry, values, held_kind=None, held_staff=None, requested=None, before=None, check_post=None):
    """``held_kind`` and ``held_staff`` keep an existing visit's disabled kind or since-retired staff member
    from being refused when they are left unchanged; a new choice must be enabled and active. ``requested`` is
    what the caller sent, apart from the stored values an edit starts from. Returns the row and its companions."""
    bad = unknown_fields(values, (*FIELDS, "companions"))
    row = {"note": text_field(values, bad, "note", 500)}
    for field in ("patient_id", "staff_id", "round_id", "series_id"):
        row[field] = values.get(field)
        if row[field] in (None, "") and field in ("staff_id", "round_id", "series_id"):
            row[field] = None
        elif not positive(row[field]):
            bad.append(field)
    row["kind"] = values.get("kind")
    if not kind_allowed(registry, row["kind"], held_kind):
        bad.append("kind")
    elif row["kind"] in registry.manual_destinations and (row["round_id"] or row["series_id"]):
        bad.append("kind")
    row["visit_date"] = values.get("visit_date")
    if not calendar_date(row["visit_date"]):
        bad.append("visit_date")
    row["start_time"] = values.get("start_time")
    if row["start_time"] == "":
        row["start_time"] = None
    if row["start_time"] is not None and not clock_time(row["start_time"]):
        bad.append("start_time")
    confirmed = values.get("time_confirmed", 0)
    if type(confirmed) not in (bool, int) or confirmed not in (0, 1) or confirmed and not row["start_time"]:
        bad.append("time_confirmed")
    else:
        row["time_confirmed"] = int(confirmed)
    minutes = values.get("planned_minutes")
    if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 600):
        bad.append("planned_minutes")
    elif minutes and row["start_time"] and "start_time" not in bad and clock_minutes(row["start_time"]) + minutes > 1440:
        bad.append("planned_minutes")
    row["planned_minutes"] = minutes
    row["status"] = values.get("status", "planned")
    if row["status"] not in STATUSES:
        bad.append("status")
    elif row["status"] == "done" and row["staff_id"] is None:
        # A visit that happened names who made it.
        bad.append("staff_id")
    actual = _actual_times(values, row["status"], bad, values if requested is None else requested)
    row.update(zip(ACTUAL_FIELDS, actual))
    _details(db, registry, row, values, values if requested is None else requested, before or {}, bad, check_post)
    if "patient_id" not in bad and db.execute("SELECT 1 FROM patients WHERE patient_id=?",
                                              (row["patient_id"],)).fetchone() is None:
        bad.append("patient_id")
    if "staff_id" not in bad and not staff_allowed(db, row["staff_id"], held_staff):
        bad.append("staff_id")
    companions = _companions(db, values.get("companions"), row["staff_id"],
                             {entry["staff_id"] for entry in (before or {}).get("companions", ())}, bad)
    if "round_id" not in bad and row["round_id"] is not None and db.execute(
            "SELECT 1 FROM visit_rounds WHERE round_id=?", (row["round_id"],)).fetchone() is None:
        bad.append("round_id")
    # An unrelated edit (including cancellation) must remain possible on a legacy mismatched visit.
    check_link = requested is None or "series_id" in requested
    if check_link and "patient_id" not in bad and "series_id" not in bad and row["series_id"] is not None and db.execute(
            "SELECT 1 FROM visit_series WHERE series_id=? AND patient_id=?",
            (row["series_id"], row["patient_id"])).fetchone() is None:
        bad.append("series_id")
    if bad:
        raise InvalidFields(bad)
    return row, companions


def _require_clinical(db, registry, row, companions, actor, before=None):
    """A done visit of a restricted kind is written by, and names, staff holding the kind's qualification;
    once done, only such staff may change it (cancelling it included). Both need a signed-in session (#452).
    Those who go along need a qualification only on a kind that declares one for them."""
    # A disabled kind may be kept on an existing visit. Its clinical requirements stay with it.
    required = registry.known_done_requires
    if any(record["status"] == "done" and required.get(record["kind"]) for record in (row, before) if record):
        require_level("clinical_confirm")

    def holds(staff, kind, declared=required):
        needed = declared.get(kind)
        return not needed or bool(set(qualifications(db, staff)) & set(needed))

    def in_scope(staff, kind, patient_id):
        needed = registry.known_done_roles.get(kind)
        if not needed or not staff:
            return not needed
        marks, params = in_values(needed)
        return bool(db.execute(
            f"SELECT 1 FROM care_team WHERE patient_id=? AND staff_id=? AND role IN ({marks}) AND ended_at IS NULL",
            (patient_id, staff, *params)).fetchone())

    def scoped(record):
        return record["status"] != "done" or in_scope(actor, record["kind"], record["patient_id"]) \
            and in_scope(record["staff_id"], record["kind"], record["patient_id"])

    if row["status"] == "done" and not (holds(actor, row["kind"]) and holds(row["staff_id"], row["kind"]) and all(
            holds(entry["staff_id"], row["kind"], registry.known_companion_requires) for entry in companions)) \
            or before is not None and before["status"] == "done" and not holds(actor, before["kind"]) \
            or not scoped(row) or before is not None and not scoped(before):
        raise ValueError("visit_not_qualified")


def visit(db, visit_id):
    row = db.execute("SELECT v.*, s.name AS staff_name FROM visits v LEFT JOIN staff s USING(staff_id) "
                     "WHERE v.visit_id=?", (visit_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return _with_companions(db, [row])[0]


def touch_tx(db, visit_id, expected_version, now):
    """An edit to a visit's attached tasks invalidates outstanding reviews, including batch reversals."""
    if not db.in_transaction:
        raise RuntimeError("visit write outside transaction")
    changed = db.execute("UPDATE visits SET version=version+1,updated_at=? WHERE visit_id=? AND version=?",
                         (now, visit_id, expected_version)).rowcount
    if not changed:
        raise Conflict("version_conflict")


def create_tx(db, registry, values, *, actor, check_post=None):
    """The checked visit write inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("visit write outside transaction")
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    require_actor(db, actor)
    row, companions = _clean(db, registry, values, check_post=check_post)
    _require_clinical(db, registry, row, companions, actor)
    now = time.time()
    visit_id = db.execute(f"INSERT INTO visits({','.join(row)},created_at,updated_at) VALUES"
                          f"({','.join('?' * len(row))},?,?)", (*row.values(), now, now)).lastrowid
    _save_companions(db, visit_id, companions)
    created = visit(db, visit_id)
    audit(db, actor, "visit.create", visit_id, None, created)
    return created


def create(db, registry, values, *, actor, check_post=None):
    if not isinstance(values, dict) or "round_id" in values:
        raise InvalidFields(["values"])
    with transaction(db):
        return create_tx(db, registry, values, actor=actor, check_post=check_post)


def matches_round(visit, parent):
    """The appointment a round's confirmation describes. Actual times belong to each visit."""
    return (visit["visit_date"], visit["staff_id"], visit["start_time"]) == (
        parent["round_date"], parent["staff_id"], parent["start_time"])


def leaves_round(db, before, after):
    """A moved visit leaves its round. A restored plan can only rejoin a matching, open round."""
    if before["round_id"] is None:
        return False
    if any(after[field] != before[field] for field in ("visit_date", "staff_id", "start_time")):
        return True
    restoring = after["status"] == "planned" and before["status"] != "planned"
    if not restoring and not (before["status"] == "cancelled" and after["status"] == "done"):
        return False
    # Round edits deliberately skip completed and cancelled members. Import locally: rounds write visits.
    import homecare_rounds
    return not homecare_rounds.can_rejoin(db, before["visit_id"], after)


def update_tx(db, registry, visit_id, values, *, expected_version, actor, in_round=False, expected_leaves_round=None,
              check_post=None, progress_holds=None):
    """The checked visit edit inside a caller's transaction."""
    require_write_target(db, actor, "visit", visit_id)
    if not isinstance(values, dict) or type(expected_version) is not int or "patient_id" in values or "round_id" in values:
        raise InvalidFields(["values"])
    before = visit(db, visit_id)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    held = companion_values(before)
    merged = {field: before[field] for field in FIELDS} | {"companions": held} | values
    # Contact was about the old date and time. A manual move cannot confirm a different appointment.
    if "time_confirmed" not in values and any(before[k] != merged[k] for k in ("visit_date", "start_time")):
        merged["time_confirmed"] = 0
    row, companions = _clean(db, registry, merged, before["kind"], before["staff_id"], requested=values, before=before,
                             check_post=check_post)
    if row["status"] != before["status"] and not homecare_states.allows(
            homecare_states.VISIT, before["status"], row["status"]):
        raise InvalidFields(["status"])
    _require_clinical(db, registry, row, companions, actor, before)
    # Starting a visit advances its episode, not necessarily the visit version. Check inside the write lock.
    # An operator can still supply a missing time or assignee. Rounds checked moving members together.
    # On completion, staff_id records who actually visited. The scheduled date/time still belong to the plan.
    fixed = ("visit_date", "start_time") if row["status"] == "done" else ("visit_date", "start_time", "staff_id")
    if not in_round and before["status"] == "planned" and any(
            before[key] != row[key] and (before[key] is not None or progress_holds is not None) for key in fixed):
        if progress_holds is None:
            progress_holds = under_way_ids(db, registry, [visit_id])
        if visit_id in progress_holds:
            raise Conflict("version_conflict")
    # A payment already on file remains bound to its visit even if the editor was disabled.
    for module in registry.bundled:
        tasks = getattr(module.api, "visit_tasks", None)
        if tasks is not None:
            tasks.before_change(db, before, row, enabled=module in registry.modules)
    detached = not in_round and leaves_round(db, before, row)
    if expected_leaves_round is not None:
        if type(expected_leaves_round) is not bool:
            raise InvalidFields(["expected_leaves_round"])
        if expected_leaves_round != detached:
            raise Conflict("version_conflict")
    if detached:
        # A visit whose day, staff, or time no longer matches leaves its round; the round version refuses stale cards.
        row["round_id"] = None
        db.execute("UPDATE visit_rounds SET version=version+1,updated_at=? WHERE round_id=?", (time.time(), before["round_id"]))
    db.execute(f"UPDATE visits SET {','.join(f'{field}=?' for field in row)},version=version+1,updated_at=? "
               "WHERE visit_id=? AND version=?", (*row.values(), time.time(), visit_id, expected_version))
    if companions != held:
        _save_companions(db, visit_id, companions)
    if before["status"] == "planned" and row["status"] != "planned":
        # Done or cancelled: a recording still running ends here, in the same transaction, with a gap. Its sound is
        # kept for its period; undoing a cancellation starts a new segment, never this one.
        import homecare_audio  # the visit owns no recording; imported here to keep the two apart
        homecare_audio.close_for_visit_tx(db, visit_id)
    if before["status"] != "cancelled" and row["status"] == "cancelled":
        import homecare_audio_diarization_store as diarization_store
        diarization_store.discard_diarization_tx(db, reason="visit_cancelled", visit_id=visit_id, actor=actor)
    after = visit(db, visit_id)
    audit(db, actor, "visit.update", visit_id, before, after)
    return after


def update(db, registry, visit_id, values, *, expected_version, actor, expected_leaves_round=None, check_post=None):
    """Edit a visit; the patient stays fixed, so a visit never moves to another patient's history."""
    with transaction(db):
        return update_tx(db, registry, visit_id, values, expected_version=expected_version, actor=actor,
                         expected_leaves_round=expected_leaves_round, check_post=check_post)


def history_revision(db, patient_id):
    """Read after for_patient in the same snapshot. Visits never move between patients or get deleted."""
    return str(db.execute(
        "SELECT COALESCE(SUM(version),0) FROM visits WHERE patient_id=?", (patient_id,)).fetchone()[0])


def for_patient(db, patient_id, *, limit=50, offset=0, visit_id=None, on=None):
    """A patient's visits, newest date first."""
    get(db, "patient", patient_id)
    if on is not None and (visit_id is not None or not calendar_date(on)):
        raise ValueError("bad_request")
    if visit_id is not None:
        row = db.execute(_LISTED + "AND v.visit_id=?", (patient_id, visit_id)).fetchone()
        return _with_companions(db, [row]) if row is not None and not offset else []
    where, args = ("AND v.visit_date=? ", (patient_id, on)) if on is not None else ("", (patient_id,))
    return _with_companions(db, db.execute(
        _LISTED + where + "ORDER BY v.visit_date DESC, v.start_time IS NULL, v.start_time DESC, v.visit_id DESC "
        "LIMIT ? OFFSET ?", (*args, limit, offset)))


_PATIENT_LIST = "SELECT v.*, s.name AS staff_name FROM {} v LEFT JOIN staff s USING(staff_id) WHERE v.patient_id=? "
_LISTED = _PATIENT_LIST.format("visits")
_CARE_LISTED = _PATIENT_LIST.format(CARE_VISITS)


def for_dates(db, patient_id, days):
    """Non-cancelled visits the operator should see before scheduling. Preserve the order for confirmation."""
    by_day = {day: [] for day in days}
    dates = list(by_day)
    for start in range(0, len(dates), 500):
        part = dates[start:start + 500]
        rows = db.execute(
            "SELECT visit_date,visit_id,version,kind,status,staff_id,start_time FROM visits "
            "WHERE patient_id=? AND status!='cancelled' AND visit_date IN (%s) ORDER BY visit_id"
            % ",".join("?" * len(part)), (patient_id, *part))
        for row in rows:
            entry = dict(row)
            day = entry.pop("visit_date")
            by_day[day].append(entry)
    return by_day


def between(db, patient_id, start, end):
    """A patient's visits from ``start`` to ``end`` in every status, in the order of the days, for the month calendar."""
    return [dict(row) for row in db.execute(
        "SELECT v.visit_date,v.start_time,v.kind,v.status FROM visits v WHERE v.patient_id=? "
        f"AND v.visit_date BETWEEN ? AND ? ORDER BY v.visit_date, {_IN_DAY}", (patient_id, start, end))]


def site_now():
    """The current site datetime, whatever time zone this Mac is set to. One observation whose
    date and time never straddle midnight, so deadlines measured from it stay consistent."""
    return datetime.now(SITE_TIME)


def site_today():
    """Today's date at the site, whatever time zone this Mac is set to."""
    return site_now().date().isoformat()


def upcoming(db, patient_id, today, *, limit=3):
    """The next planned visits from ``today`` on, soonest first; an overdue plan is not a next visit."""
    return _with_companions(db, db.execute(
        _CARE_LISTED + f"AND v.status='planned' AND v.visit_date>=? ORDER BY v.visit_date, {_IN_DAY} LIMIT ?",
        (patient_id, today, limit)))


def next_planned_dates(db, today, patient_ids):
    """Look up only the directory's dates via visits_patient, using one bind for all IDs."""
    if not patient_ids:
        return {}
    rows = db.execute(
        f"SELECT ids.value, (SELECT MIN(v.visit_date) FROM {CARE_VISITS} v "
        "WHERE v.patient_id=ids.value AND v.status='planned' AND v.visit_date>=?) "
        "FROM json_each(?) ids", (today, json.dumps(patient_ids)))
    return {pid: day for pid, day in rows if day is not None}


def next_planned(db, today):
    """Each patient's next planned visit from ``today`` on, as ``{patient_id: {"visit_date", "start_time"}}``."""
    return {row["patient_id"]: {"visit_date": row["visit_date"], "start_time": row["start_time"]} for row in db.execute(
        "SELECT patient_id, visit_date, start_time FROM (SELECT v.patient_id, v.visit_date, v.start_time, "
        f"ROW_NUMBER() OVER (PARTITION BY v.patient_id ORDER BY v.visit_date, {_IN_DAY}) AS n FROM {CARE_VISITS} v "
        "WHERE v.status='planned' AND v.visit_date>=?) WHERE n=1", (today,))}


def comparison_limit(target=None):
    """Exclusive local minute boundary for visit preparation. A day alone starts at midnight."""
    now = site_now()
    # Stored times are HH:MM. Include the minute in progress, never a future visit.
    until = (now.date().isoformat(), now.strftime("%H:%M:%S"))
    if target is not None:
        until = min(until, (target["visit_date"], target.get("actual_start_time") or target["start_time"] or "00:00"))
    return until


BEFORE_VISIT = " AND (v.visit_date,COALESCE(v.actual_start_time,v.start_time,'00:00')) < (?,?) "


def done(db, patient_id, *, limit=3, before=None):
    """The latest visits that took place, newest first."""
    return [visit_row(row) for row in db.execute(
        _CARE_LISTED + "AND v.status='done' " + (BEFORE_VISIT if before else "") +
        "ORDER BY v.visit_date DESC, COALESCE(v.actual_start_time, v.start_time) DESC, v.visit_id DESC LIMIT ?",
        (patient_id, *(before or ()), limit))]


def first_done_date(db, patient_id):
    """The day of the first visit that took place, None before one: the start of care unless the register names another."""
    return db.execute(f"SELECT MIN(v.visit_date) FROM {CARE_VISITS} v WHERE v.patient_id=? AND v.status='done'",
                      (patient_id,)).fetchone()[0]


def started_at(visit) -> int:
    """Match done()'s start: actual when recorded, otherwise planned, then the start of the day."""
    start = visit.get("actual_start_time") or visit["start_time"] or "00:00"
    return int(datetime.fromisoformat(f"{visit['visit_date']}T{start}").replace(
        tzinfo=SITE_TIME).timestamp())


def _day(value):
    if not calendar_date(value):
        raise ValueError("bad_request")
    return value


def for_day(db, visit_date):
    """Every visit on one date, in time order, with the patient's name, place and caution note."""
    return _with_companions(db, db.execute(
        "SELECT v.*, s.name AS staff_name, p.name AS patient_name, p.version AS patient_version, "
        "p.address, p.residence, p.caution_note "
        "FROM visits v JOIN patients p USING(patient_id) LEFT JOIN staff s USING(staff_id) WHERE v.visit_date=? "
        f"ORDER BY {_IN_DAY}", (_day(visit_date),)))


def chat_step(db, visit_date, patient_id, visit_id, *, patients):
    """Recheck one chosen schedule row, including errands, cancellations and round membership."""
    day = _day(visit_date)
    if patients is not None and patient_id not in patients:
        return []
    return [dict(row) for row in db.execute(
        "SELECT v.visit_id, v.patient_id, p.name AS patient_name, v.staff_id, s.name AS staff_name, "
        "v.visit_date, v.start_time, v.kind, v.status, v.round_id, v.version, v.created_at "
        "FROM visits v JOIN patients p USING(patient_id) LEFT JOIN staff s USING(staff_id) "
        "WHERE v.visit_id=? AND v.patient_id=? AND v.visit_date=?", (visit_id, patient_id, day))]


def day_overview(db, visit_date, *, patients):
    """Only the visits, names and identities needed by the ticking next-visit shortcut."""
    clause, ids = homecare_links.patients_clause(patients, "v.patient_id")
    return [dict(row) for row in db.execute(
        "SELECT v.visit_date, v.visit_id, v.patient_id, v.staff_id, v.start_time, v.kind, v.status, v.version, v.created_at, "
        "CASE WHEN v.status='planned' THEN p.name END AS patient_name "
        f"FROM {CARE_VISITS} v JOIN patients p USING(patient_id) WHERE v.visit_date=? AND v.status!='cancelled'"
        f"{clause} ORDER BY {_IN_DAY}", (_day(visit_date), *ids))]


def day_board(db, registry, visit_date, *, patients):
    """The day's visits for the today screen: the shortcut's fields, every name, and how far each visit has got."""
    clause, ids = homecare_links.patients_clause(patients, "v.patient_id")
    rows = [dict(row) for row in db.execute(
        "SELECT v.visit_date, v.visit_id, v.patient_id, v.staff_id, v.start_time, v.kind, v.status, v.version, v.created_at, "
        "v.time_confirmed, p.name AS patient_name, p.version AS patient_version, s.name AS staff_name "
        f"FROM {CARE_VISITS} v JOIN patients p USING(patient_id) LEFT JOIN staff s USING(staff_id) "
        f"WHERE v.visit_date=? AND v.status!='cancelled'{clause} ORDER BY {_IN_DAY}", (_day(visit_date), *ids))]
    reached = progress(db, registry, [row["visit_id"] for row in rows])
    for row in rows:
        if row["visit_id"] in reached:
            row["progress"] = reached[row["visit_id"]]
    return rows


def week(db, first_day, *, days=7, patients_on=None, by_staff=False, kind=None, scope_sql=("", "", ())):
    """Visit counts by day and status, optionally split by staff. ``patients_on(day)`` is that day's patient set, None for all."""
    start = date.fromisoformat(_day(first_day))
    if (date.max - start).days < days - 1:
        raise ValueError("bad_request")
    dates = [(start + timedelta(days=n)).isoformat() for n in range(days)]
    counts = {day: dict.fromkeys(STATUSES, 0) for day in dates}
    inside = {day: patients_on(day) if patients_on else None for day in dates}
    scoped = any(patients is not None for patients in inside.values())
    # A single ID shared by every day can use visits_patient. Keep Python membership for other types (SQLite coerces
    # strings). Larger or day-dependent scopes group by patient before staff to preserve key order without binding every ID.
    shared = inside[dates[0]]
    filter_in_sql = ((type(shared) is set or type(shared) is frozenset) and len(shared) <= 1
                     and all(positive(pid) for pid in shared)
                     and all(type(patients) is type(shared) and patients == shared for patients in inside.values()))
    clause, ids = homecare_links.patients_clause(shared if filter_in_sql else None, "patient_id")
    # The ledger can supply its scope directly in SQL, before crossing into Python. Other callers
    # may still provide arbitrary per-day Python membership predicates.
    join, where, params = scope_sql
    if kind is not None:
        clause += " AND v.kind=?"
        ids = (*ids, kind)
    group_by_patient = scoped and not filter_in_sql
    columns = "v.visit_date, v.status"
    if group_by_patient:
        columns += ", v.patient_id"
    if by_staff:
        columns += ", v.staff_id"
        for day in counts.values():
            day["by_staff"] = {}
    for row in db.execute(f"SELECT {columns}, COUNT(*) AS n FROM visits v{join} WHERE v.visit_date BETWEEN ? AND ?"
                          f"{where}{clause} GROUP BY {columns}", (dates[0], dates[-1], *params, *ids)):
        if group_by_patient and inside[row["visit_date"]] is not None and row["patient_id"] not in inside[row["visit_date"]]:
            continue
        day = counts[row["visit_date"]]
        status = row["status"]
        day[status] += row["n"]
        if by_staff:
            key = "none" if row["staff_id"] is None else str(row["staff_id"])
            own = day["by_staff"].setdefault(key, {})
            own[status] = own.get(status, 0) + row["n"]
    return [{"date": day, **counts[day]} for day in dates]
