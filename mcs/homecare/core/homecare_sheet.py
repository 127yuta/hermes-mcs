"""訪問前の確認で画面と夜間処理が同じ患者、連携先、前回の指導を参照する。"""
import hashlib
import json

import homecare_links as links
from homecare_records import record_id as _id
import homecare_registry
import homecare_scope
import homecare_store
import homecare_visits as visits
import patient_channels


_SINCE_VISIT = ("visit_id", "visit_date", "kind", "start_time", "actual_start_time")


def patient_channel(db, patient_id, scope, *, allowed=None):
    """Prefer the medical room when visible, otherwise an in-scope secondary room."""
    rows = links.reserved_rows(db, patient_id=patient_id)
    if not rows:
        return None, None, {"patient_name": None}
    projects = [row["project_id"] for row in rows]
    requested = set(projects) if allowed is None else set(projects).intersection(allowed)
    held = links.unavailable_sources(db, rooms=patient_channels.related(scope, requested), allowed=requested)
    visible = [pid for pid in projects if pid in scope and pid not in held]
    paused = any(pid in held and (allowed is None or pid in allowed) for pid in projects)
    restricted = allowed is not None and not set(projects).issubset(allowed)
    if not visible and not paused and (allowed is not None or len(rows) > 1):
        return rows[0], None, {"patient_name": None, "out_of_scope": True}
    project = visible[0] if visible else None if paused else projects[0]
    channel = {"patient_name": scope[project]["patient_name"] if visible else None}
    if len(visible) > 1:
        channel.update(project_ids=visible, patient_name=links.channel_name(scope, visible))
    if paused:
        channel["on_hold"] = True
        if not restricted:
            channel["decision_projects"] = projects
    if restricted:
        channel["restricted"] = True
    return rows[0], project, channel


def link_shape(db, link, *, count_residents=True):
    """The kind of a patient's active link and, for a facility group room, how many residents share it.

    The kind describes the patient's own linkage, but the count aggregates other residents of the room:
    ``count_residents`` is false when the room is outside the viewer's launch scope."""
    if link is None:
        return {"kind": None}
    if link["kind"] != "facility_group":
        return {"kind": link["kind"]}
    shape = {"kind": link["kind"]}
    if count_residents:
        shape["residents"] = len(links.residents_of(db, link["project_id"]))
    return shape


def sources(db, params, ctx, *, workspace=False):
    """Check the currently selected patient filter and look up the possible links on each page.

    The chat deck's columns know the MCS room but not the ledger patient; with only ``project``
    given, the patient is resolved from the room's reserved link. An ambiguous or missing link
    is an error, never a guess."""
    if "patient" in params:
        patient_id = _id(params["patient"])
    elif params.get("project") is not None:
        patient_id = None
    else:
        raise ValueError("bad_request")
    if ctx.sheet_reader is None:
        raise ValueError("bad_request")
    scope, actor = homecare_scope.ledger_scope(params)
    visible = homecare_scope.visit_filter(db, scope, actor=actor)
    project = _id(params.get("project")) if "project" in params else None
    if project is not None and ctx.allowed is not None and project not in ctx.allowed:
        raise ValueError("project_not_allowed")
    if project is not None and (patient_id is None or workspace):
        rows = links.reserved_rows(db, project=project)
        patients = sorted({row["patient_id"] for row in rows})
        if len(patients) > 1:
            raise ValueError("patient_link_ambiguous")
        if not patients:
            raise ValueError("patient_not_linked" if patient_id is None else "project_not_allowed")
        if workspace and (patient_id not in (None, patients[0]) or any(row["kind"] != "patient_room" for row in rows)):
            raise ValueError("project_not_allowed")
        patient_id = patients[0]
    if visible is not None and patient_id not in visible:
        raise ValueError("bad_scope")
    return patient_id, [row["project_id"] for row in links.reserved_rows(db, patient_id=patient_id)]


def page_number(page):
    if not isinstance(page, str) or not page.isascii() or not page.isdigit() or len(page) > 6:
        raise ValueError("bad_request")
    return int(page)


def sheet_channel(db, patient_id, rooms, recent, allowed):
    """Use only the verified rooms and count changes from the last visit that took place."""
    scope = {row["project_id"]: row for row in rooms}
    link, project, channel = patient_channel(db, patient_id, scope, allowed=allowed)
    channel.pop("decision_projects", None)  # Historical IDs are only for the unlink confirmation.
    if project not in scope and not channel.get("on_hold"):
        return {"project_id": None, "patient_name": None, "since": None, "kind": None}
    # The visit ``since`` counts from, so a reader can name it and say whether its time was recorded or only planned.
    since_visit = {"since_visit": {key: recent[0][key] for key in _SINCE_VISIT}} if recent else {}
    return {"project_id": project, "since": visits.started_at(recent[0]) if recent else None, **since_visit,
            **link_shape(db, link), **channel}


def brief_comparison(db, ctx, patient_id, channel, compare, *, before=None):
    """Choose the previous confirmed guidance for preparation, preserving the generic last visit."""
    readers = [(module, read) for module in ctx.registry.modules
               if (read := getattr(module.api, "guidance_visit", None)) is not None]
    if not readers or channel["since"] is None:
        if compare not in ("visit", "guidance"):
            raise homecare_store.Conflict("version_conflict")
        return
    candidates = (read(db, patient_id, module, before=before) for module, read in readers)
    visit = max((row for row in candidates if row), key=visits.started_at, default=None)
    # Bind the continuation to both visits, the confirmed record version and the currently visible rooms.
    source = (patient_id, links.history_heads(db, patient_id=patient_id).get(patient_id),
              channel["project_id"], channel.get("project_ids"), channel["kind"], channel["since_visit"], visit,
              channel.get("comparison_visit"))
    key = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
    differs = not visit or visits.started_at(visit) != channel["since"]
    if differs:
        channel["guidance_key"] = key
    if not visit:
        channel["guidance_unavailable"] = True
    if compare == "visit":
        return
    if compare not in ("guidance", key):
        raise homecare_store.Conflict("version_conflict")
    channel["comparison_key"] = key
    # A shared evidence index depends on the prior guidance and rooms, not on the upcoming appointment.
    # Keep the full key above for pagination, return navigation and delayed responses.
    channel["guidance_material_key"] = hashlib.sha256(json.dumps(source[:-1], sort_keys=True).encode()).hexdigest()
    if visit:
        channel.update(from_guidance=True, since=visits.started_at(visit),
                       since_visit={field: visit[field] for field in _SINCE_VISIT})
    else:
        # A delivery with no confirmed guidance cannot silently shorten the first-view window.
        channel.update(guidance_missing=True, since=None)
        channel.pop("since_visit", None)


def read_brief(db, params, ctx):
    """Resolve the link and last visit again, independently of the basic sheet's response."""
    patient_id, projects = sources(db, params, ctx)
    project = _id(params.get("project"))
    if ("section" in params) != ("page" in params):
        raise ValueError("bad_request")
    if project not in projects or ctx.allowed is not None and project not in ctx.allowed:
        raise ValueError("project_not_allowed")
    compare = params.get("compare")
    digest = params.get("digest")
    scope = params.get("scope", "all")
    if "digest" in params and (digest not in ("fixed", "only") or not compare or "page" in params
                               or digest == "only" and scope != "all"):
        raise ValueError("bad_request")
    target = None
    if "visit" in params:
        if not compare or "patient" not in params:
            raise ValueError("bad_request")
        visit_id = _id(params["visit"])
        links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
        target = visits.visit(db, visit_id)
        if target["patient_id"] != patient_id or visits.is_errand(target["kind"]) or target["status"] == "cancelled":
            raise ValueError("not_found")
    before = visits.comparison_limit(target) if compare else None
    with ctx.sheet_reader(projects) as (rooms, render):
        recent = visits.done(db, patient_id, limit=1, before=before)
        channel = sheet_channel(db, patient_id, rooms, recent, ctx.allowed)
        if channel.get("project_id") != project:
            raise ValueError("project_not_allowed")
        if "compare" in params:
            if "patient" not in params or not compare:
                raise ValueError("bad_request")
            if target:
                channel["comparison_visit"] = {field: target[field] for field in ("visit_id", "version")}
            brief_comparison(db, ctx, patient_id, channel, compare, before=before)
        page = page_number(params["page"]) if "page" in params else None
        data = render(channel, section=params.get("section"), page=page)
        # The patient filter was verified by sources. Pass it on so an extension can
        # omit indexes prepared for a different scope while still comparing this patient's records.
        if page is None and compare:
            for module in ctx.registry.modules:
                if (supplement := getattr(module.api, "brief_supplement", None)) is not None:
                    supplement(db, ctx, patient_id, channel, data, scope=scope, digest=digest)
        if digest == "only":
            data = {key: data[key] for key in ("snapshot", "project_ids", "digest", "digest_state", "digest_at")
                    if key in data}
        return {"patient_id": patient_id, "mcs": channel, "data": data, "snapshot": data["snapshot"]}


BRIEF = homecare_registry.read(read_brief, subject="patient")
