"""在宅台帳の範囲指定を患者とMCS部屋の集合へ解く。"""
import homecare_facilities as facilities
import homecare_links
import homecare_visits as visits
from mcs_util import positive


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
