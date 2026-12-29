"""在宅台帳の範囲指定を患者とMCS部屋の集合へ解く。"""
from calendar import monthrange
from contextlib import ExitStack, nullcontext
from datetime import date
from inspect import Parameter, signature

import homecare_auth
import homecare_facilities as facilities
import homecare_links
import homecare_records
import homecare_registry
import homecare_settings
from homecare_store import read_snapshot, transaction
import homecare_visits as visits
from mcs_util import positive


def ledger_scope(params):
    scope = params.get("scope", "all")
    actor = params.get("actor")
    return scope, None if actor in (None, "") else homecare_records.record_id(actor)


def no_items(_ids):
    """Without an MCS snapshot no follow-up item is known, so marks are neither written nor returned."""
    return ()


def empty_list(*_args, **_kwargs):
    return []


def require_read_level(db, registry, entry, actor_context):
    """Only a read above the lowest level needs the office setting. Dispatch rejects unknown routes."""
    if entry is None or entry["level"] == homecare_auth.LEVELS[0]:
        return
    with homecare_auth.bounded(homecare_settings.launch_level(db, registry, actor_context)):
        homecare_auth.require_level(entry["level"])


def read_core(spec, db, params, *, registry, allowed, actor_context=None, mcs_patients=empty_list,
              identity_candidates=empty_list, followup_items=no_items, mcs_activity=empty_list,
              due_snoozes=None, professional_posts=None, sheet_reader=None, map_downloads=None,
              inference_runs=None, care_events=None):
    """Read a registered core route on one ledger snapshot, for interactive and background callers."""
    require_read_level(db, registry, spec, actor_context)
    with read_snapshot(db):
        if spec["subject"] != "self":
            homecare_links.require_params_in_scope(db, allowed, params)
        ctx = homecare_registry.context(registry=registry, mcs_patients=mcs_patients,
                                        map_downloads=map_downloads, inference_runs=inference_runs,
                                        identity_candidates=identity_candidates, followup_items=followup_items,
                                        mcs_activity=mcs_activity, allowed=allowed, due_snoozes=due_snoozes,
                                        professional_posts=professional_posts, sheet_reader=sheet_reader,
                                        actor_context=actor_context, care_events=care_events)
        return spec["handler"](db, params, ctx)


def read_module(routes: homecare_registry.ModuleRoutes, db, route, params, *, allowed, **values):
    """Check patient ids inside the caller's snapshot, including when the module has no read table."""
    spec = routes.reads.get(route) if routes.reads is not None else None
    if spec is None and (routes.reads is not None or not callable(getattr(routes.api, "read", None))):
        raise ValueError("bad_request")
    homecare_links.require_params_in_scope(db, allowed, params)
    if spec is not None:
        scope = spec.get("scope", homecare_registry.DEFAULT_SCOPE)
        homecare_links.require_references_in_scope(db, allowed, params, scope.row_refs)
    if routes.api is not None:
        return routes.api.read(db, route, params, allowed=allowed, **values)
    return spec["handler"](db, params, homecare_registry.context(allowed=allowed, **values))


def write_module(routes: homecare_registry.ModuleRoutes, db, op, body, *, allowed, actor_context=None, **values):
    """Authorize patient and record references inside the same boundary as the module handler."""
    spec = routes.writes.get(op)
    if spec is None:
        raise ValueError("bad_request")
    ctx = homecare_registry.context(allowed=allowed, actor_context=actor_context, **values)
    scope = spec.get("scope", homecare_registry.DEFAULT_SCOPE)
    # Preview comparisons share a snapshot. For an atomic write, an unlink must not slip between
    # the scope check and the handler's transaction. Never lock across a non-transactional operation.
    if scope.snapshot and not db.in_transaction:
        boundary = read_snapshot(db)
    elif allowed is not None and spec["transactional"]:
        boundary = transaction(db)
    else:
        boundary = nullcontext()
    # No module code runs before the guard. Its completion work must nevertheless run after commit.
    with ExitStack() as completion:
        with boundary:
            if allowed is not None and isinstance(body, dict):
                if scope.office_wide:
                    raise ValueError("project_not_allowed")
                homecare_links.require_write_scope(db, allowed, body, scope.references(body))
                for key in routes.patient_keys:
                    homecare_links.require_params_in_scope(db, allowed, {"patient": body.get(key)})
            if routes.write_context is not None:
                completion.enter_context(routes.write_context(db, op, ctx))
            if routes.api is not None:
                # Older dispatchers may predate the staff session argument.
                write = routes.api.write
                params = signature(write).parameters
                if "actor_context" in params or any(p.kind == Parameter.VAR_KEYWORD for p in params.values()):
                    values["actor_context"] = actor_context
                return write(db, op, body, allowed=allowed, **values)
            return spec["handler"](db, body, op, ctx)


def ledger_version(db):
    """Audit generation used as the ledger version of a scope result."""
    row = db.execute("SELECT COALESCE(max(event_id),0) FROM audit_events").fetchone()
    return row[0]


def _parse(scope):
    if scope in ("all", "mine", "home"):
        return scope, None
    for prefix in ("person:", "facility:", "unit:"):
        if isinstance(scope, str) and scope.startswith(prefix):
            try:
                value = int(scope[len(prefix):])
            except ValueError:
                break
            if positive(value):
                return prefix[:-1], value
    raise ValueError("bad_scope")


def scope_patients(db, scope, *, actor=None, today=None):
    """Resolve one scope to ledger patient ids, with residency as of ``today`` (the site's day by default)."""
    kind, value = _parse(scope)
    today = today or visits.site_today()
    if kind == "mine":
        if not positive(actor):
            raise ValueError("actor_required")
        return {r[0] for r in db.execute(
            "SELECT patient_id FROM care_team WHERE staff_id=? AND ended_at IS NULL", (actor,))}
    if kind == "all":
        return {r[0] for r in db.execute("SELECT patient_id FROM patients")}
    if kind == "home":
        active = {r[0] for r in db.execute("SELECT patient_id FROM patients WHERE status!='ended'")}
        return active - facilities.residents(db, today=today)
    if kind == "person":
        return {value} if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (value,)).fetchone() else set()
    if kind == "facility":
        return facilities.residents(db, today=today, facility_id=value)
    return facilities.residents(db, today=today, unit_id=value)


def visit_filter(db, scope, *, actor, day=None):
    """The patient filter for visits, with residency as of ``day`` (today by default). None means no filter.

    Anything about one visit day passes that day, so its list, counts, output, map and route agree on who is in."""
    return None if scope == "all" else scope_patients(db, scope, actor=actor, today=day)


def visit_counts(db, first_day, *, view, scope, actor, allowed, kind=None):
    """Count the same visits as each day's list, resolving the launch and patient scopes once per period."""
    if not homecare_records.calendar_date(first_day):
        raise ValueError("bad_request")
    start = date.fromisoformat(first_day)
    days = 1 if view == "badge" else 7
    if view == "month":
        if start.day != 1:
            raise ValueError("bad_request")
        days = monthrange(start.year, start.month)[1]
    selected = homecare_links.in_scope_patient_ids(db, allowed)
    group, value = _parse(scope)
    join, condition, args = "", "", ()
    if group in ("facility", "unit", "home"):
        # Choose the stay at the date of each visit before counting. Joining on the resolved stay
        # keeps a transfer on a shared boundary day from counting in both places.
        join = (" JOIN patients p USING(patient_id) LEFT JOIN patient_residencies r "
                "ON r.patient_id=v.patient_id AND " + facilities.RESIDENT_ON_VISIT)
        if group == "home":
            condition = " AND r.residency_id IS NULL AND p.status!='ended'"
        else:
            condition = " AND r.unit_id=?" if group == "unit" else " AND r.facility_id=?"
            args = (value,)
    else:
        selected = homecare_links.compose_scope(selected, visit_filter(db, scope, actor=actor, day=first_day))
    clause, ids = homecare_links.patients_clause(selected, "v.patient_id")
    return visits.week(db, first_day, days=days, by_staff=view in ("staff", "month"), kind=kind,
                       scope_sql=(join, condition + clause, (*args, *ids)))


def rounds_in_scope(rounds, scope, patients):
    """The rounds holding a visit of the scope, each with those visits only.

    A round's operations act on every visit, so one that is not entirely the scope's is ``split``: it carries
    no digest to operate with, and the day list shows its visits one by one."""
    kind, value = _parse(scope)
    if kind == "all":
        return rounds
    place = {"facility": "facility_id", "unit": "unit_id"}.get(kind)
    shown = []
    for row in rounds:
        here = place is not None and row[place] == value
        kept = [visit for visit in row["visits"] if visit["patient_id"] in patients]
        if len(kept) == len(row["visits"]) and (here if place else kept):
            shown.append(row)
        elif kept:
            shown.append({**row, "visits": kept, "suggested_kind": None, "visits_digest": None,
                          "partial": True, "split": True})
    return shown


def scope_projects(db, scope, *, actor=None, mcs_projects=None, today=None, mcs_db=None, rooms=None, allowed=None):
    """Resolve ``scope`` to home-care patients and linked MCS project ids.

    ``unlinked`` counts selected ledger patients with no current MCS link;
    ``unlinked_mcs`` counts supplied MCS projects with no ledger patient. The
    latter are included only for ``all``; for ``home`` they are unknown rather
    than confirmed individual-home patients.
    """
    patients = scope_patients(db, scope, actor=actor, today=today)
    links = homecare_links.current_rows(db, mcs_db=mcs_db, rooms=rooms, allowed=allowed)
    linked_patients = {row["patient_id"] for row in links}
    linked_projects = {row["project_id"] for row in links if row["patient_id"] in patients}
    available = None if mcs_projects is None else {int(p) for p in mcs_projects}
    linked_inverse = {row["project_id"] for row in links}
    unlinked_mcs = available - linked_inverse if available is not None else set()
    projects = set(linked_projects)
    kind, _value = _parse(scope)
    if available is not None:
        projects &= available
        if kind == "all":
            projects |= unlinked_mcs
    return {"projects": frozenset(projects), "patients": frozenset(patients),
            "unlinked": len(patients - linked_patients),
            "unlinked_mcs": len(unlinked_mcs), "as_of": ledger_version(db)}
